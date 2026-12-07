import logging
import smtplib

from django.conf import settings
from django.contrib import messages
from django.core.mail import EmailMessage
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.decorators import role_required
from accounts.models import User
from audit.models import AuditLog
from audit.utils import log_event
from clinic import gemini
from clinic.models import AppointmentRequest, InsurancePlan, Office, Patient, PolicyDocument, Provider, Specialty
from clinic.services import available_slots, next_available_slot

from . import ai_summaries
from .forms import AISummaryDeliveryForm, AppointmentRequestForm

logger = logging.getLogger("alderwick.public")

SUMMARY_RATE_KEY = "public_ai_summary_requests"
SUMMARY_RATE_WINDOW_SECONDS = 15 * 60
SUMMARY_MAX_REQUESTS_PER_WINDOW = 5


def home(request):
    specialties = Specialty.objects.annotate(provider_count=Count("providers")).order_by("name")
    offices = Office.objects.prefetch_related("hours")
    context = {
        "specialties": specialties,
        "offices": offices,
        "resources": PolicyDocument.objects.filter(is_public=True)[:4],
        "provider_count": Provider.objects.filter(is_active=True).count(),
        "accepting_count": Provider.objects.filter(is_active=True, accepting_new_patients=True).count(),
    }
    return render(request, "public/home.html", context)


def _all_languages():
    languages = set()
    for value in Provider.objects.filter(is_active=True).values_list("languages", flat=True):
        languages.update(lang.strip() for lang in value.split(",") if lang.strip())
    return sorted(languages)


def provider_list(request):
    params = request.GET
    providers = Provider.objects.filter(is_active=True).select_related("specialty").prefetch_related("offices")
    query = params.get("q", "").strip()
    if query:
        providers = providers.filter(
            Q(first_name__icontains=query) | Q(last_name__icontains=query) | Q(specialty__name__icontains=query)
        )
    if params.get("specialty"):
        providers = providers.filter(specialty__slug=params["specialty"])
    if params.get("office"):
        providers = providers.filter(offices__slug=params["office"])
    if params.get("insurance"):
        providers = providers.filter(insurance_plans__code=params["insurance"])
    if params.get("language"):
        providers = providers.filter(languages__icontains=params["language"])
    if params.get("gender"):
        providers = providers.filter(gender=params["gender"])
    if params.get("accepting"):
        providers = providers.filter(accepting_new_patients=True)
    if params.get("telehealth"):
        providers = providers.filter(offers_telehealth=True)
    providers = providers.distinct().order_by("last_name", "first_name")

    page = Paginator(providers, 10).get_page(params.get("page"))
    now = timezone.now()
    results = [(provider, next_available_slot(provider, now=now)) for provider in page]
    context = {
        "page": page,
        "results": results,
        "total": providers.count(),
        "filters": params,
        "specialties": Specialty.objects.all(),
        "offices": Office.objects.all(),
        "plans": InsurancePlan.objects.filter(is_active=True),
        "languages": _all_languages(),
        "gender_choices": Provider.Gender.choices,
    }
    return render(request, "public/provider_list.html", context)


def provider_detail(request, slug):
    provider = get_object_or_404(
        Provider.objects.select_related("specialty").prefetch_related("offices", "insurance_plans"),
        slug=slug,
        is_active=True,
    )
    now = timezone.now()
    slots = available_slots(provider, timezone.localdate(), days=21, now=now, limit=8)
    schedule = provider.schedule_blocks.select_related("office").order_by("weekday", "start_time")
    days = {}
    for block in schedule:
        days.setdefault(block.get_weekday_display(), set()).add(block.office.name)
    context = {
        "provider": provider,
        "slots": slots,
        "schedule_days": [(day, sorted(offices)) for day, offices in days.items()],
    }
    return render(request, "public/provider_detail.html", context)


def location_list(request):
    offices = Office.objects.prefetch_related("hours").annotate(provider_count=Count("providers"))
    return render(request, "public/location_list.html", {"offices": offices})


def location_detail(request, slug):
    office = get_object_or_404(Office.objects.prefetch_related("hours"), slug=slug)
    providers = office.providers.filter(is_active=True).select_related("specialty")
    return render(request, "public/location_detail.html", {"office": office, "providers": providers})


def _insurance_matrix():
    plans = InsurancePlan.objects.filter(is_active=True).annotate(provider_count=Count("providers"))
    specialties = Specialty.objects.all()
    matrix = []
    for plan in plans:
        accepted = set(
            plan.providers.filter(is_active=True).values_list("specialty__name", flat=True).distinct()
        )
        matrix.append((plan, [(s, s.name in accepted) for s in specialties]))
    return matrix, specialties


def _insurance_page_context(summary_form=None):
    matrix, specialties = _insurance_matrix()
    return {
        "matrix": matrix,
        "specialties": specialties,
        "summary_form": summary_form or AISummaryDeliveryForm(),
        "summary_url": reverse("public:insurance_summary"),
    }


def _insurance_summary_plan_data(matrix):
    return [
        {
            "plan": plan.name,
            "carrier": plan.carrier,
            "plan_type": plan.get_plan_type_display(),
            "accepted_specialties": [specialty.name for specialty, accepted in row if accepted],
        }
        for plan, row in matrix
    ]


def insurance_list(request):
    return render(request, "public/insurance.html", _insurance_page_context())


def resource_list(request):
    documents = PolicyDocument.objects.filter(is_public=True)
    groups = {}
    for doc in documents:
        groups.setdefault(doc.get_category_display(), []).append(doc)
    return render(request, "public/resource_list.html", {"groups": groups.items()})


def resource_detail(request, slug):
    document = get_object_or_404(PolicyDocument, slug=slug, is_public=True)
    others = PolicyDocument.objects.filter(is_public=True).exclude(pk=document.pk)
    return render(
        request,
        "public/resource_detail.html",
        {
            "document": document,
            "others": others,
            "summary_available": True,
            "summary_form": AISummaryDeliveryForm(),
            "summary_url": reverse("public:resource_summary", args=[slug]),
        },
    )


def _summary_rate_limit_allows(request):
    now = timezone.now().timestamp()
    recent_requests = [
        timestamp
        for timestamp in request.session.get(SUMMARY_RATE_KEY, [])
        if isinstance(timestamp, (int, float))
        and 0 <= now - timestamp < SUMMARY_RATE_WINDOW_SECONDS
    ]
    if len(recent_requests) >= SUMMARY_MAX_REQUESTS_PER_WINDOW:
        request.session[SUMMARY_RATE_KEY] = recent_requests
        return False
    recent_requests.append(now)
    request.session[SUMMARY_RATE_KEY] = recent_requests
    return True


def _send_summary_email(request, form, *, pdf, return_url, template, context):
    if form.cleaned_data["delivery"] != "email":
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = 'attachment; filename="alderwick-summary.pdf"'
        return response

    email = EmailMessage(
        subject="Your Alderwick summary PDF",
        body="Attached is the AI-generated summary PDF you requested.",
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[form.cleaned_data["email"]],
    )
    email.attach("alderwick-summary.pdf", pdf, "application/pdf")
    try:
        sent = email.send(fail_silently=False)
    except (OSError, smtplib.SMTPException) as exc:
        logger.warning("public_summary_email_failed error=%s", type(exc).__name__)
        form.add_error(None, "We couldn't send the email. You can try again or choose PDF download instead.")
        return render(request, template, {**context, "summary_form": form}, status=503)
    if sent != 1:
        form.add_error(None, "We couldn't send the email. You can try again or choose PDF download instead.")
        return render(request, template, {**context, "summary_form": form}, status=503)

    messages.success(request, "Your summary PDF was emailed to the address you entered.")
    return redirect(return_url)


@require_POST
def insurance_summary(request):
    form = AISummaryDeliveryForm(request.POST)
    context = _insurance_page_context(form)
    if not form.is_valid():
        return render(request, "public/insurance.html", context, status=400)
    if not _summary_rate_limit_allows(request):
        form.add_error(None, "You've reached the short-term summary limit. Please wait and try again.")
        return render(request, "public/insurance.html", context, status=429)

    try:
        summary = ai_summaries.summarize_insurance_matrix(
            _insurance_summary_plan_data(context["matrix"])
        )
    except gemini.GeminiError:
        form.add_error(None, "The AI summary is temporarily unavailable. Please try again later.")
        return render(request, "public/insurance.html", context, status=503)

    pdf = ai_summaries.build_summary_pdf(
        "Insurance We Accept Summary",
        summary,
        "AI-generated summary of the public insurance acceptance matrix. Acceptance may vary by specialty; "
        "confirm network participation and benefits with your insurer and provider.",
    )
    result = _send_summary_email(
        request,
        form,
        pdf=pdf,
        return_url=reverse("public:insurance"),
        template="public/insurance.html",
        context=context,
    )
    if isinstance(result, HttpResponse) and result.get("Content-Type") == "application/pdf":
        result["Content-Disposition"] = 'attachment; filename="insurance-we-accept-ai-summary.pdf"'
    return result


@require_POST
def resource_summary(request, slug):
    document = get_object_or_404(
        PolicyDocument,
        slug=slug,
        is_public=True,
    )
    others = PolicyDocument.objects.filter(is_public=True).exclude(pk=document.pk)
    form = AISummaryDeliveryForm(request.POST)
    context = {
        "document": document,
        "others": others,
        "summary_available": True,
        "summary_form": form,
        "summary_url": reverse("public:resource_summary", args=[slug]),
    }
    if not form.is_valid():
        return render(request, "public/resource_detail.html", context, status=400)
    if not _summary_rate_limit_allows(request):
        form.add_error(None, "You've reached the short-term summary limit. Please wait and try again.")
        return render(request, "public/resource_detail.html", context, status=429)

    try:
        summary = ai_summaries.summarize_policy_document(document)
    except gemini.GeminiError:
        form.add_error(None, "The AI summary is temporarily unavailable. Please try again later.")
        return render(request, "public/resource_detail.html", context, status=503)

    pdf = ai_summaries.build_summary_pdf(
        document.title,
        summary,
        "AI-generated reading aid based only on this published policy. It does not replace the complete policy.",
    )
    result = _send_summary_email(
        request,
        form,
        pdf=pdf,
        return_url=reverse("public:resource_detail", args=[slug]),
        template="public/resource_detail.html",
        context=context,
    )
    if isinstance(result, HttpResponse) and result.get("Content-Type") == "application/pdf":
        result["Content-Disposition"] = f'attachment; filename="{slug}-ai-summary.pdf"'
    return result


@role_required(User.Role.PATIENT)
@require_POST
def resource_translated_download(request, slug):
    document = get_object_or_404(PolicyDocument, slug=slug, is_public=True)
    try:
        patient = request.user.patient
    except Patient.DoesNotExist as exc:
        raise Http404("No patient record is linked to this account.") from exc

    target_language = patient.preferred_language.strip()
    if not target_language or patient.prefers_english:
        return HttpResponse("Translation is unavailable for an English preference.", status=400)
    source_text = [document.title, document.summary, document.body]
    if sum(len(value) for value in source_text) > ai_summaries.MAX_POLICY_LENGTH:
        return HttpResponse("This document is too long to translate.", status=413)

    try:
        translated_title, translated_summary, translated_body = gemini.translate_text_batch(
            source_text,
            target_language,
            actor_role=request.user.role,
            operation="portal_page_translation",
        )
    except gemini.GeminiError:
        return HttpResponse("The translation service is temporarily unavailable. Please try again.", status=503)

    pdf = ai_summaries.build_summary_pdf(
        translated_title,
        f"{translated_summary}\n\n{translated_body}",
        f"AI-generated {target_language} translation of this published policy. Review the original English policy for the authoritative version.",
    )
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{slug}-{target_language.lower().replace(" ", "-")}.pdf"'
    return response


def request_appointment(request):
    if request.user.is_authenticated and getattr(request.user, "is_patient", False):
        return redirect("portal:request_appointment")
    initial = {}
    for field, model, lookup in (
        ("preferred_provider", Provider, "slug"),
        ("preferred_specialty", Specialty, "slug"),
        ("preferred_office", Office, "slug"),
    ):
        key = field.replace("preferred_", "")
        if request.GET.get(key):
            initial[field] = model.objects.filter(**{lookup: request.GET[key]}).first()
    if initial.get("preferred_provider") and not initial.get("preferred_specialty"):
        initial["preferred_specialty"] = initial["preferred_provider"].specialty

    form = AppointmentRequestForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        appointment_request = form.save()
        log_event(request, AuditLog.Action.CREATE_APPOINTMENT_REQUEST, target=appointment_request, source="website")
        request.session["last_request_reference"] = appointment_request.reference
        request.session["last_appointment_summary_fields"] = ai_summaries.appointment_summary_fields(
            appointment_request
        )
        return redirect("public:request_thanks")
    return render(request, "public/request_appointment.html", {"form": form})


def _appointment_summary_fields_for_session(request, reference):
    fields = request.session.get("last_appointment_summary_fields")
    if isinstance(fields, dict):
        return fields

    appointment_request = (
        AppointmentRequest.objects.filter(
            reference=reference,
            source=AppointmentRequest.Source.WEBSITE,
        )
        .select_related("preferred_specialty", "preferred_provider", "preferred_office")
        .first()
    )
    if appointment_request is None:
        return None

    fields = ai_summaries.appointment_summary_fields(appointment_request)
    request.session["last_appointment_summary_fields"] = fields
    return fields


def request_thanks(request):
    reference = request.session.get("last_request_reference")
    if not reference:
        return redirect("public:request_appointment")
    summary_available = _appointment_summary_fields_for_session(request, reference) is not None
    return render(
        request,
        "public/request_thanks.html",
        {
            "reference": reference,
            "appointment_summary_available": summary_available,
            "summary_form": AISummaryDeliveryForm() if summary_available else None,
            "summary_url": reverse("public:appointment_summary"),
        },
    )


@require_POST
def appointment_summary(request):
    reference = request.session.get("last_request_reference")
    fields = _appointment_summary_fields_for_session(request, reference) if reference else None
    if not reference or not isinstance(fields, dict):
        return redirect("public:request_appointment")

    form = AISummaryDeliveryForm(request.POST)
    context = {
        "reference": reference,
        "appointment_summary_available": True,
        "summary_form": form,
        "summary_url": reverse("public:appointment_summary"),
    }
    if not form.is_valid():
        return render(request, "public/request_thanks.html", context, status=400)
    if not _summary_rate_limit_allows(request):
        form.add_error(None, "You've reached the short-term summary limit. Please wait and try again.")
        return render(request, "public/request_thanks.html", context, status=429)

    try:
        summary = ai_summaries.summarize_appointment_request(fields)
    except gemini.GeminiError:
        form.add_error(None, "The AI summary is temporarily unavailable. Please try again later.")
        return render(request, "public/request_thanks.html", context, status=503)

    pdf = ai_summaries.build_summary_pdf(
        "Appointment request summary",
        summary,
        "This is a summary of selected preferences only, not a confirmed appointment. The clinic will contact you.",
    )
    result = _send_summary_email(
        request,
        form,
        pdf=pdf,
        return_url=reverse("public:request_thanks"),
        template="public/request_thanks.html",
        context=context,
    )
    if isinstance(result, HttpResponse) and result.get("Content-Type") == "application/pdf":
        result["Content-Disposition"] = 'attachment; filename="appointment-request-summary.pdf"'
    return result


def permission_denied(request, exception=None):
    return render(request, "403.html", status=403)


def page_not_found(request, exception=None):
    return render(request, "404.html", status=404)
