import json
import logging

from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from accounts.decorators import role_required
from accounts.models import User
from clinic import gemini
from clinic.context_processors import PRACTICE
from frontdesk.forms import StaffNotesForm

from . import concierge, engine
from .forms import ChatContactForm, PublicProviderConciergeForm
from .models import ChatContactRequest

logger = logging.getLogger("alderwick.chatbot")

SESSION_TOPIC_KEY = "chatbot_last_topic"
SESSION_CONTACT_COUNT_KEY = "chatbot_contact_count"
MAX_CONTACTS_PER_SESSION = 3
CONCIERGE_RATE_KEY = "provider_concierge_request_times"
CONCIERGE_RATE_WINDOW_SECONDS = 15 * 60
CONCIERGE_MAX_REQUESTS_PER_WINDOW = 5
SPECIALTY_SEARCH_RATE_KEY = "chatbot_specialty_search_times"
PUBLIC_GEMINI_RATE_KEY = "chatbot_public_gemini_request_times"
PUBLIC_GEMINI_RATE_WINDOW_SECONDS = 15 * 60
PUBLIC_GEMINI_MAX_REQUESTS_PER_WINDOW = 5
PUBLIC_GEMINI_DAILY_CACHE_SECONDS = 24 * 60 * 60

front_office_required = role_required(User.Role.FRONT_OFFICE)


# ---------------------------------------------------------------------------
# Public endpoints used by the homepage chat widget
# ---------------------------------------------------------------------------

@require_POST
def message(request):
    try:
        data = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid request."}, status=400)
    text = str(data.get("message", "") if isinstance(data, dict) else "").strip()
    if not text:
        return JsonResponse({"error": "Please type a question."}, status=400)

    message_text = text[: engine.MAX_MESSAGE_LENGTH]
    specialty_search = engine.is_public_specialty_definition_question(message_text)
    allow_web_search = (
        _session_rate_limit_allows(
            request,
            SPECIALTY_SEARCH_RATE_KEY,
            CONCIERGE_MAX_REQUESTS_PER_WINDOW,
            CONCIERGE_RATE_WINDOW_SECONDS,
        )
        if specialty_search
        else True
    )
    public_rag_question = engine.is_public_rag_question(message_text)
    allow_gemini = False
    if public_rag_question:
        allow_gemini = _session_rate_limit_allows(
            request,
            PUBLIC_GEMINI_RATE_KEY,
            PUBLIC_GEMINI_MAX_REQUESTS_PER_WINDOW,
            PUBLIC_GEMINI_RATE_WINDOW_SECONDS,
        ) and _public_gemini_daily_limit_allows()
    reply = engine.respond(
        message_text,
        allow_web_search=allow_web_search,
        allow_gemini=allow_gemini,
    )
    if public_rag_question and not allow_gemini:
        reply.text = (
            "The AI chat usage limit has been reached for now. Here's the information available on our website.\n\n"
            + reply.text
        )
    if specialty_search and not allow_web_search:
        reply.text = (
            "You've reached the short-term web search limit. Here's information from our directory instead.\n\n"
            + reply.text
        )
    request.session[SESSION_TOPIC_KEY] = engine.INTENT_LABELS.get(reply.intent, "")
    # Never log what the visitor typed: it may contain health information.
    logger.info("chatbot reply intent=%s chars=%d", reply.intent, len(text))
    return JsonResponse(reply.as_dict())


@require_POST
def contact(request):
    sent = request.session.get(SESSION_CONTACT_COUNT_KEY, 0)
    if sent >= MAX_CONTACTS_PER_SESSION:
        return JsonResponse(
            {"error": f"We've received your messages. For anything else, please call {PRACTICE['main_phone']}."},
            status=429,
        )
    form = ChatContactForm(request.POST)
    if not form.is_valid():
        errors = [e for field_errors in form.errors.values() for e in field_errors]
        return JsonResponse({"error": " ".join(errors)}, status=400)

    reference = ""
    if not form.is_spam:
        contact_request = form.save(commit=False)
        contact_request.topic = request.session.get(SESSION_TOPIC_KEY, "")[:60]
        contact_request.save()
        reference = contact_request.reference
        logger.info("chatbot contact request created reference=%s", reference)
    request.session[SESSION_CONTACT_COUNT_KEY] = sent + 1
    return JsonResponse({
        "ok": True,
        "reference": reference,
        "reply": (
            "Thanks! Your question has been sent to our front office team"
            + (f" (reference {reference})" if reference else "")
            + ". Someone will contact you during business hours. "
            f"If it's urgent, call {PRACTICE['main_phone']}, or 911 for an emergency."
        ),
    })


def _session_rate_limit_allows(request, key, max_requests, window_seconds):
    now = timezone.now().timestamp()
    recent_requests = [
        timestamp
        for timestamp in request.session.get(key, [])
        if isinstance(timestamp, (int, float))
        and 0 <= now - timestamp < window_seconds
    ]
    if len(recent_requests) >= max_requests:
        request.session[key] = recent_requests
        return False
    recent_requests.append(now)
    request.session[key] = recent_requests
    return True


def _public_gemini_daily_limit_allows():
    daily_limit = settings.PUBLIC_CHAT_GEMINI_DAILY_LIMIT
    if daily_limit <= 0:
        return False

    cache_key = f"chatbot:public-gemini:{timezone.localdate().isoformat()}"
    if cache.add(cache_key, 1, timeout=PUBLIC_GEMINI_DAILY_CACHE_SECONDS):
        return True
    try:
        request_count = cache.incr(cache_key)
    except ValueError:
        return cache.add(cache_key, 1, timeout=PUBLIC_GEMINI_DAILY_CACHE_SECONDS)
    if request_count > daily_limit:
        cache.decr(cache_key)
        return False
    return True


def _concierge_rate_limit_allows(request):
    return _session_rate_limit_allows(
        request,
        CONCIERGE_RATE_KEY,
        CONCIERGE_MAX_REQUESTS_PER_WINDOW,
        CONCIERGE_RATE_WINDOW_SECONDS,
    )


@require_http_methods(["GET", "POST"])
def provider_concierge(request):
    form = PublicProviderConciergeForm(
        request.POST if request.method == "POST" else None
    )
    results = None
    summary = ""
    error = ""
    selected_filters = {}
    if request.method == "POST" and form.is_valid():
        if not _concierge_rate_limit_allows(request):
            error = "You have reached the short-term search limit. Please wait a few minutes or use the provider directory."
        else:
            selected_filters = form.selected_filter_labels()
            filters = {
                field: form.cleaned_data[field]
                for field in (
                    "specialty",
                    "office",
                    "insurance",
                    "language",
                    "telehealth",
                    "accepting_new_patients",
                )
            }
            results = concierge.search_public_provider_directory(filters)
            if results["total_matches"]:
                try:
                    summary = concierge.summarize_provider_results(
                        selected_filters,
                        results,
                    )
                except gemini.GeminiError:
                    error = (
                        "The AI summary is temporarily unavailable. The matching public provider listings "
                        "are still shown below."
                    )

    return render(
        request,
        "chatbot/provider_concierge.html",
        {
            "form": form,
            "results": results,
            "summary": summary,
            "error": error,
            "selected_filters": selected_filters,
        },
    )


# ---------------------------------------------------------------------------
# Front-office queue
# ---------------------------------------------------------------------------

@front_office_required
def chat_request_list(request):
    status = request.GET.get("status", ChatContactRequest.Status.OPEN)
    items = ChatContactRequest.objects.select_related("handled_by")
    if status in ChatContactRequest.Status.values:
        items = items.filter(status=status)
    page = Paginator(items, 20).get_page(request.GET.get("page"))
    context = {"page": page, "status": status, "status_choices": ChatContactRequest.Status.choices}
    return render(request, "chatbot/chat_request_list.html", context)


@front_office_required
def chat_request_detail(request, pk):
    item = get_object_or_404(ChatContactRequest.objects.select_related("handled_by"), pk=pk)
    form = StaffNotesForm(request.POST or None, initial={"staff_notes": item.staff_notes})
    if request.method == "POST" and form.is_valid():
        item.staff_notes = form.cleaned_data["staff_notes"]
        action = request.POST.get("action")
        if action == "close":
            item.status = ChatContactRequest.Status.CLOSED
            item.handled_by = request.user
            item.handled_at = timezone.now()
            messages.success(request, f"{item.reference} marked as handled.")
        elif action == "reopen":
            item.status = ChatContactRequest.Status.OPEN
            item.handled_by = None
            item.handled_at = None
            messages.success(request, f"{item.reference} reopened.")
        else:
            messages.success(request, "Notes saved.")
        item.save()
        return redirect("chatbot_staff:chat_request_detail", pk=item.pk)
    return render(request, "chatbot/chat_request_detail.html", {"item": item, "form": form})
