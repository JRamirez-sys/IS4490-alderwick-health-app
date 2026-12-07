import datetime

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from accounts.decorators import role_required
from accounts.models import User
from audit.models import AuditLog
from audit.utils import log_event
from clinic import gemini
from clinic.operations_brief import (
    generate_operations_summary,
    get_operations_calendar,
    get_recent_operations_changes,
    get_operations_tasks,
    operations_brief_session_key,
    prioritize_operations_tasks,
)
from clinic.models import Allergy, Appointment, LabResult, Message, MessageThread, Patient, Provider, Visit
from clinic.services import active_patients, patients_for_provider, provider_can_view_patient, reply_to_thread

from .documents import build_absence_note_pdf, build_medication_template_pdf, generate_absence_note_draft
from .forms import AllergyForm, AbsenceDocumentForm, MedicationTemplateForm, ReplyForm, VisitNoteForm

doctor_required = role_required(User.Role.DOCTOR)
DOCUMENT_DRAFT_RATE_KEY = "clinician_absence_note_drafts"
DOCUMENT_DRAFT_RATE_WINDOW_SECONDS = 15 * 60
DOCUMENT_DRAFT_MAX_REQUESTS_PER_WINDOW = 5
DOCUMENT_DRAFT_MAX_REQUEST_BYTES = 1_000


def current_provider(request):
    try:
        return request.user.provider
    except Provider.DoesNotExist as exc:
        raise Http404("No provider profile is linked to this account.") from exc


def _require_chart_access(request, provider, patient):
    if not provider_can_view_patient(provider, patient):
        log_event(request, AuditLog.Action.ACCESS_DENIED, patient=patient, reason="no care relationship")
        raise PermissionDenied


def _day_bounds(day):
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min), tz)
    return start, start + datetime.timedelta(days=1)


def _document_draft_rate_limit_allows(request):
    now = timezone.now().timestamp()
    recent_requests = [
        timestamp
        for timestamp in request.session.get(DOCUMENT_DRAFT_RATE_KEY, [])
        if isinstance(timestamp, (int, float))
        and 0 <= now - timestamp < DOCUMENT_DRAFT_RATE_WINDOW_SECONDS
    ]
    if len(recent_requests) >= DOCUMENT_DRAFT_MAX_REQUESTS_PER_WINDOW:
        request.session[DOCUMENT_DRAFT_RATE_KEY] = recent_requests
        return False
    recent_requests.append(now)
    request.session[DOCUMENT_DRAFT_RATE_KEY] = recent_requests
    return True


def _document_generator_context(provider, absence_form=None, prescription_form=None):
    return {
        "provider": provider,
        "absence_form": absence_form or AbsenceDocumentForm(),
        "prescription_form": prescription_form or MedicationTemplateForm(),
    }


@doctor_required
def document_generator(request):
    provider = current_provider(request)
    return render(
        request,
        "clinician/document_generator.html",
        _document_generator_context(provider),
    )


@doctor_required
@require_POST
def absence_note_draft(request):
    current_provider(request)
    if len(request.body) > DOCUMENT_DRAFT_MAX_REQUEST_BYTES:
        return JsonResponse({"error": "This request is too long."}, status=413)
    if not _document_draft_rate_limit_allows(request):
        return JsonResponse(
            {"error": "You've reached the short-term draft limit. Please wait and try again."},
            status=429,
        )
    try:
        draft = generate_absence_note_draft(request.user.role)
    except gemini.GeminiError:
        return JsonResponse(
            {"error": "AI drafting is unavailable right now. You can enter the note wording manually."},
            status=503,
        )
    return JsonResponse({"draft": draft})


@doctor_required
@require_POST
def download_document(request):
    provider = current_provider(request)
    document_type = request.POST.get("document_type")

    if document_type == "absence_note":
        form = AbsenceDocumentForm(request.POST)
        if not form.is_valid():
            return render(
                request,
                "clinician/document_generator.html",
                _document_generator_context(provider, absence_form=form),
                status=400,
            )
        data = form.cleaned_data
        pdf = build_absence_note_pdf(
            patient_name=data["patient_name"],
            absence_start=data["absence_start"],
            absence_end=data["absence_end"],
            return_date=data["return_date"],
            draft_text=data["draft_text"],
            provider_name=provider.display_name,
        )
        filename = "work-school-absence-note-draft.pdf"
    elif document_type == "medication_template":
        form = MedicationTemplateForm(request.POST)
        if not form.is_valid():
            return render(
                request,
                "clinician/document_generator.html",
                _document_generator_context(provider, prescription_form=form),
                status=400,
            )
        pdf = build_medication_template_pdf(
            form_data={
                **form.cleaned_data,
                "date": timezone.localdate(),
            },
            provider_name=provider.display_name,
        )
        filename = "medication-order-template.pdf"
    else:
        return HttpResponseBadRequest("Choose a supported document type.")

    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@doctor_required
@require_http_methods(["GET", "POST"])
def dashboard(request):
    provider = current_provider(request)
    session_key = operations_brief_session_key(request.user)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "clear_operations_brief":
            request.session.pop(session_key, None)
            return redirect("clinician:dashboard")
        if action != "generate_operations_brief":
            return HttpResponseBadRequest("Unsupported dashboard action.")
        operations_brief = get_operations_tasks(request.user.role, provider=provider)
        operations_brief_error = ""
        try:
            operations_brief = prioritize_operations_tasks(operations_brief, request.user.role)
            operations_brief_ai_prioritized = bool(operations_brief)
        except gemini.GeminiError:
            operations_brief_ai_prioritized = False
            operations_brief_error = (
                "AI prioritization is unavailable. Showing current queue counts without AI ranking."
            )
        calendar = get_operations_calendar(provider=provider)
        changes = get_recent_operations_changes()
        operations_brief_summary = ""
        operations_summary_error = ""
        try:
            operations_brief_summary = generate_operations_summary(
                operations_brief,
                calendar["summary"],
                changes["counts"],
                request.user.role,
            )
        except gemini.GeminiError:
            operations_summary_error = (
                "AI summary is unavailable. The appointment calendar and recorded changes are still shown."
            )
        for item in operations_brief:
            item["url"] = {
                "unsigned_notes": "#notes",
                "clinical_replies": reverse("clinician:inbox") + "?status=open",
            }[item["key"]]
        request.session[session_key] = {
            "items": operations_brief,
            "error": operations_brief_error,
            "ai_prioritized": operations_brief_ai_prioritized,
            "summary": operations_brief_summary,
            "summary_error": operations_summary_error,
            "changes": changes["events"],
            "changes_truncated": changes["truncated"],
        }
        return redirect("clinician:dashboard")

    saved_brief = request.session.get(session_key)
    operations_brief = saved_brief.get("items") if saved_brief is not None else None
    today = timezone.localdate()
    calendar = get_operations_calendar(provider=provider)
    for day in calendar["days"]:
        for appointment in day["appointments"]:
            appointment.patient_url = reverse("clinician:chart", args=[appointment.patient_id])
    start, end = _day_bounds(today)
    todays = (
        provider.appointments.filter(start__gte=start, start__lt=end)
        .exclude(status=Appointment.Status.CANCELLED)
        .select_related("patient", "office", "appointment_type")
        .order_by("start")
    )
    drafts = provider.visits.filter(status=Visit.Status.DRAFT).select_related("patient").order_by("visit_date")
    inbox = MessageThread.objects.filter(
        queue=MessageThread.Queue.CLINICAL, assigned_provider=provider, status=MessageThread.Status.OPEN
    ).select_related("patient")
    my_patients = active_patients(patients_for_provider(provider))
    abnormal_labs = (
        LabResult.objects.filter(
            patient__in=my_patients,
            ordered_by=provider,
            collected_on__gte=today - datetime.timedelta(days=60),
        )
        .exclude(flag=LabResult.Flag.NORMAL)
        .select_related("patient")[:8]
    )
    context = {
        "provider": provider,
        "today": today,
        "todays": todays,
        "drafts": drafts,
        "inbox": inbox[:6],
        "inbox_count": inbox.count(),
        "awaiting_count": sum(1 for t in inbox if t.awaiting_practice_reply),
        "abnormal_labs": abnormal_labs,
        "panel_size": my_patients.count(),
        "now": timezone.now(),
        "operations_brief": operations_brief,
        "operations_brief_error": saved_brief.get("error", "") if saved_brief is not None else "",
        "operations_brief_ai_prioritized": (
            saved_brief.get("ai_prioritized", False) if saved_brief is not None else False
        ),
        "operations_brief_saved": saved_brief is not None,
        "operations_brief_summary": saved_brief.get("summary", "") if saved_brief is not None else "",
        "operations_summary_error": (
            saved_brief.get("summary_error", "") if saved_brief is not None else ""
        ),
        "operations_changes": saved_brief.get("changes", []) if saved_brief is not None else [],
        "operations_changes_truncated": (
            saved_brief.get("changes_truncated", False) if saved_brief is not None else False
        ),
        "operations_calendar_days": calendar["days"],
    }
    return render(request, "clinician/dashboard.html", context)


@doctor_required
def schedule(request):
    provider = current_provider(request)
    try:
        day = datetime.date.fromisoformat(request.GET.get("date", ""))
    except ValueError:
        day = timezone.localdate()
    start, end = _day_bounds(day)
    appointments = (
        provider.appointments.filter(start__gte=start, start__lt=end)
        .select_related("patient", "office", "appointment_type")
        .order_by("start")
    )
    blocks = provider.schedule_blocks.filter(weekday=day.weekday()).select_related("office")
    context = {
        "provider": provider,
        "day": day,
        "prev_day": day - datetime.timedelta(days=1),
        "next_day": day + datetime.timedelta(days=1),
        "appointments": appointments,
        "blocks": blocks,
    }
    return render(request, "clinician/schedule.html", context)


@doctor_required
def patient_list(request):
    provider = current_provider(request)
    patients = active_patients(patients_for_provider(provider)).select_related("primary_provider", "insurance_plan")
    query = request.GET.get("q", "").strip()
    if query:
        patients = patients.filter(
            Q(first_name__icontains=query) | Q(last_name__icontains=query) | Q(mrn__icontains=query)
        )
    return render(
        request, "clinician/patient_list.html", {"provider": provider, "patients": patients, "query": query}
    )


@doctor_required
@require_http_methods(["GET", "POST"])
def chart(request, pk):
    provider = current_provider(request)
    patient = get_object_or_404(
        Patient.objects.select_related("primary_provider", "primary_office", "insurance_plan"), pk=pk
    )
    _require_chart_access(request, provider, patient)
    if request.method == "POST":
        allergy_form = AllergyForm(request.POST, patient=patient)
        if allergy_form.is_valid():
            allergy = allergy_form.save(commit=False)
            allergy.patient = patient
            allergy.save()
            log_event(request, AuditLog.Action.RECORD_ALLERGY, patient=patient, target=allergy)
            messages.success(request, "Allergy recorded.")
            return redirect("clinician:chart", pk=patient.pk)
    else:
        allergy_form = AllergyForm(patient=patient)

    log_event(request, AuditLog.Action.VIEW_CHART, patient=patient, target=patient)
    now = timezone.now()
    labs = patient.lab_results.select_related("ordered_by")[:30]
    context = {
        "provider": provider,
        "patient": patient,
        "allergies": patient.allergies.all(),
        "allergy_form": allergy_form,
        "problems": patient.problems.all(),
        "medications": patient.medications.select_related("prescriber"),
        "visits": patient.visits.select_related("provider", "office")[:20],
        "labs": labs,
        "upcoming": patient.appointments.filter(start__gt=now)
        .exclude(status=Appointment.Status.CANCELLED)
        .select_related("provider", "office")
        .order_by("start"),
        "threads": patient.message_threads.filter(queue=MessageThread.Queue.CLINICAL)[:5],
        "latest_vitals": patient.visits.exclude(blood_pressure="").first(),
    }
    return render(request, "clinician/chart.html", context, status=400 if request.method == "POST" else 200)


@doctor_required
def visit_detail(request, pk):
    provider = current_provider(request)
    visit = get_object_or_404(Visit.objects.select_related("patient", "provider", "office", "signed_by"), pk=pk)
    _require_chart_access(request, provider, visit.patient)
    log_event(request, AuditLog.Action.VIEW_VISIT, patient=visit.patient, target=visit)
    can_edit = visit.provider_id == provider.pk and not visit.is_signed
    return render(
        request, "clinician/visit_detail.html", {"provider": provider, "visit": visit, "can_edit": can_edit}
    )


@doctor_required
def start_note(request, appointment_pk):
    provider = current_provider(request)
    appointment = get_object_or_404(Appointment, pk=appointment_pk, provider=provider)
    if appointment.status in (Appointment.Status.CANCELLED, Appointment.Status.NO_SHOW):
        messages.error(request, "Notes can't be started for cancelled or no-show appointments.")
        return redirect("clinician:schedule")
    visit, created = Visit.objects.get_or_create(
        appointment=appointment,
        defaults={
            "patient": appointment.patient,
            "provider": provider,
            "office": appointment.office,
            "visit_date": appointment.start,
            "visit_type": appointment.appointment_type.name,
            "chief_complaint": appointment.reason,
        },
    )
    if created:
        log_event(request, AuditLog.Action.SAVE_VISIT_NOTE, patient=visit.patient, target=visit, created=True)
    return redirect("clinician:edit_note", pk=visit.pk)


@doctor_required
def edit_note(request, pk):
    provider = current_provider(request)
    visit = get_object_or_404(Visit.objects.select_related("patient", "appointment"), pk=pk)
    if visit.provider_id != provider.pk:
        log_event(request, AuditLog.Action.ACCESS_DENIED, patient=visit.patient, reason="not author of note")
        raise PermissionDenied
    if visit.is_signed:
        messages.info(request, "This note is signed and can no longer be edited.")
        return redirect("clinician:visit_detail", pk=visit.pk)

    _require_chart_access(request, provider, visit.patient)
    form = VisitNoteForm(request.POST or None, instance=visit)
    if request.method == "POST" and form.is_valid():
        signing = "sign" in request.POST
        if signing and (not form.cleaned_data.get("assessment") or not form.cleaned_data.get("plan")):
            form.add_error(None, "Assessment and plan are required before signing.")
        else:
            visit = form.save()
            log_event(request, AuditLog.Action.SAVE_VISIT_NOTE, patient=visit.patient, target=visit)
            if signing:
                visit.sign(request.user)
                if visit.appointment and visit.appointment.status != Appointment.Status.COMPLETED:
                    visit.appointment.status = Appointment.Status.COMPLETED
                    visit.appointment.save(update_fields=["status", "updated_at"])
                log_event(request, AuditLog.Action.SIGN_VISIT_NOTE, patient=visit.patient, target=visit)
                messages.success(request, "Note signed. The after-visit summary is now visible to the patient.")
                return redirect("clinician:visit_detail", pk=visit.pk)
            messages.success(request, "Draft saved.")
            return redirect("clinician:edit_note", pk=visit.pk)
    context = {
        "provider": provider,
        "visit": visit,
        "patient": visit.patient,
        "form": form,
        "allergies": visit.patient.allergies.all(),
        "problems": visit.patient.problems.filter(status="active"),
        "medications": visit.patient.medications.filter(is_active=True),
    }
    return render(request, "clinician/note_form.html", context)


@doctor_required
def inbox(request):
    provider = current_provider(request)
    status = request.GET.get("status", "open")
    threads = MessageThread.objects.filter(
        queue=MessageThread.Queue.CLINICAL, assigned_provider=provider
    ).select_related("patient")
    if status in MessageThread.Status.values:
        threads = threads.filter(status=status)
    return render(
        request,
        "clinician/inbox.html",
        {"provider": provider, "threads": threads.prefetch_related("messages"), "status": status},
    )


@doctor_required
def thread_detail(request, pk):
    provider = current_provider(request)
    thread = get_object_or_404(
        MessageThread.objects.select_related("patient"),
        pk=pk,
        queue=MessageThread.Queue.CLINICAL,
        assigned_provider=provider,
    )
    form = ReplyForm(request.POST or None)
    if request.method == "POST":
        if request.POST.get("action") == "close":
            thread.status = MessageThread.Status.CLOSED
            thread.staff_has_unread = False
            thread.save(update_fields=["status", "staff_has_unread"])
            log_event(request, AuditLog.Action.CLOSE_THREAD, patient=thread.patient, target=thread)
            messages.success(request, "Conversation closed.")
            return redirect("clinician:inbox")
        if form.is_valid():
            reply_to_thread(
                thread=thread,
                body=form.cleaned_data["body"],
                sender=request.user,
                from_patient=False,
                sender_name=provider.display_name,
            )
            log_event(request, AuditLog.Action.SEND_MESSAGE, patient=thread.patient, target=thread, by="clinician")
            messages.success(request, "Reply sent to patient.")
            return redirect("clinician:thread", pk=thread.pk)
    elif thread.staff_has_unread:
        thread.staff_has_unread = False
        thread.save(update_fields=["staff_has_unread"])
    context = {
        "provider": provider,
        "thread": thread,
        "thread_messages": thread.messages.all(),
        "form": form,
        "patient": thread.patient,
        "medications": thread.patient.medications.filter(is_active=True),
        "problems": thread.patient.problems.filter(status="active"),
        "recent_labs": thread.patient.lab_results.all()[:6],
        "translation_url_name": "clinician:translate_message",
    }
    return render(request, "clinician/thread.html", context)


@doctor_required
@require_POST
def translate_message(request, pk, message_pk):
    provider = current_provider(request)
    thread = get_object_or_404(
        MessageThread.objects.select_related("patient"),
        pk=pk,
        queue=MessageThread.Queue.CLINICAL,
        assigned_provider=provider,
    )
    message = get_object_or_404(Message, pk=message_pk, thread=thread, from_patient=True)
    if message.is_likely_english:
        messages.info(request, "This message is already in English.")
        return redirect("clinician:thread", pk=thread.pk)

    try:
        translation = gemini.translate_to_english(message.body, actor_role=request.user.role)
    except gemini.TranslationUnavailableError as exc:
        messages.error(request, str(exc))
        return redirect("clinician:thread", pk=thread.pk)
    except gemini.GeminiError:
        messages.error(request, "The translation service is unavailable. The original message is unchanged.")
        return redirect("clinician:thread", pk=thread.pk)

    if not translation:
        messages.error(request, "No translation was returned. The original message is unchanged.")
        return redirect("clinician:thread", pk=thread.pk)

    log_event(
        request,
        AuditLog.Action.TRANSLATE_MESSAGE,
        patient=thread.patient,
        target=message,
    )
    return render(
        request,
        "clinician/thread.html",
        {
            "provider": provider,
            "thread": thread,
            "thread_messages": thread.messages.all(),
            "form": ReplyForm(),
            "patient": thread.patient,
            "medications": thread.patient.medications.filter(is_active=True),
            "problems": thread.patient.problems.filter(status="active"),
            "recent_labs": thread.patient.lab_results.all()[:6],
            "translation": translation,
            "translated_message_id": message.pk,
            "translation_url_name": "clinician:translate_message",
        },
    )
