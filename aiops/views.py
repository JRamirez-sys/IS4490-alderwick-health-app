from django.contrib import messages
import json
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Max, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.decorators import role_required
from accounts.models import User
from audit.models import AuditLog
from audit.utils import log_event
from clinic import gemini

from public.summary_cache import get_public_summary_cache_analytics

from .forms import AIConfigurationDraftForm, MonthlyAIUsageReportForm
from .models import AIConfiguration, AIOperation, AIMonthlyReport
from .observability import get_langsmith_observability_data
from .reporting import build_monthly_ai_usage_pdf, get_monthly_ai_usage_data

ai_engineer_required = role_required(User.Role.AI_ENGINEER)
AI_AGENT_ANALYTICS_DAYS = 30
AI_AGENT_CATALOG = (
    {
        "slug": "staff-policy-assistant",
        "name": "Employee assistant",
        "description": "Answers policy and procedure questions from published documents, routes general medicine questions to grounded lookup, and drafts staff replies.",
        "available_to": "Front office, Doctor",
        "operation_codes": (AIOperation.Operation.STAFF_POLICY_ASSISTANT,),
        "tools": (
            {
                "name": "Published policy retrieval",
                "description": "Loads published policy documents from the practice library for the current request.",
            },
            {
                "name": "Gemini text generation",
                "description": "Answers policy questions or drafts text; it cannot send messages or change records.",
            },
            {
                "name": "Web-grounded medicine lookup",
                "description": "Uses public-source citations for general medicine questions; it does not access patient charts.",
            },
        ),
        "data_access": "Published practice documents or one general medicine question; no patient-chart retrieval or patient-specific medical advice.",
    },
    {
        "slug": "patient-record-lookup",
        "name": "Patient record lookup",
        "description": "A deterministic employee workflow that finds an authorized patient by exact full name or MRN before opening their record.",
        "available_to": "Front office, Doctor",
        "operation_codes": (AIOperation.Operation.PATIENT_RECORD_LOOKUP,),
        "tools": (
            {
                "name": "Authorized patient SQL lookup",
                "description": "Runs a fixed, parameterized local database query only within the signed-in employee's patient scope.",
            },
        ),
        "data_access": "Local, read-only, role-scoped patient records. Gemini is not called and no patient name, MRN, record contents, or identifiers are included in AI observability metadata.",
    },
    {
        "slug": "public-website-assistant",
        "name": "Public website assistant",
        "description": "Answers employee questions about public hours, locations, providers, insurance, booking, and practice resources.",
        "available_to": "Front office, Doctor",
        "operation_codes": (AIOperation.Operation.PUBLIC_WEBSITE_ASSISTANT,),
        "tools": (
            {
                "name": "Public website search",
                "description": "Searches indexed public office, provider, insurance, and policy records used by the public pages.",
            },
            {
                "name": "Public source citation filter",
                "description": "Returns citations only for public location, provider, insurance, and patient-resource pages.",
            },
        ),
        "data_access": "Receives only the employee's public information question and conversation context. It cannot retrieve patient or staff records.",
    },
    {
        "slug": "public-visitor-chat-rag",
        "name": "Public visitor chatbot RAG",
        "description": "Uses live public directory records and published policy pages to answer visitor questions in natural language.",
        "available_to": "Public visitors",
        "operation_codes": (AIOperation.Operation.PUBLIC_VISITOR_CHAT_RAG,),
        "tools": (
            {
                "name": "Public website retrieval",
                "description": "Retrieves active provider listings and relevant published policy excerpts from the local database.",
            },
            {
                "name": "Gemini response generation",
                "description": "Uses only the retrieved public facts and a canonical topic/filter, not the visitor's original message.",
            },
            {
                "name": "Usage guardrails",
                "description": "Prompts and outputs are bounded.",
            },
        ),
        "data_access": "Gemini receives retrieved public website facts and a canonical topic with limited filters. The original visitor message and patient records are excluded.",
    },
    {
        "slug": "daily-operations-brief",
        "name": "Daily operations brief",
        "description": "Prioritizes staff work queues by aggregate task counts and age.",
        "available_to": "Front office, Doctor",
        "operation_codes": (AIOperation.Operation.DAILY_OPERATIONS_BRIEF,),
        "tools": (
            {
                "name": "Role-scoped queue aggregation",
                "description": "Reads queue status and age counts; does not send task, note, or message contents.",
            },
            {
                "name": "Gemini text generation",
                "description": "Ranks the supplied aggregate queues; it cannot modify or complete tasks.",
            },
        ),
        "data_access": "Aggregate queue counts and ages only; no patient names or clinical content.",
    },
    {
        "slug": "medicine-lookup",
        "name": "Medicine lookup",
        "description": "Summarizes general medicine information with web-grounded public-source citations.",
        "available_to": "Front office, Doctor (allergy matching is Doctor-only)",
        "operation_codes": (AIOperation.Operation.MEDICINE_LOOKUP,),
        "tools": (
            {
                "name": "Google Search grounding",
                "description": "Searches public web sources and returns grounding metadata for citations.",
            },
            {
                "name": "Citation domain filter",
                "description": "Displays HTTPS citations only from FDA, DailyMed, MedlinePlus, or NIH domains.",
            },
            {
                "name": "Authorized patient allergy match",
                "description": "Performs an exact local allergy-name match only within a doctor's authorized patient panel.",
            },
        ),
        "data_access": "Web search receives the medicine name only. The optional allergy check is clinician-only, read-only, audited, and never sends patient data to Gemini.",
    },
    {
        "slug": "translation",
        "name": "Translation assistant",
        "description": "Translates messages, appointment requests, and patient-portal page text.",
        "available_to": (
            "Patient (messages and portal pages); Front office (messages and appointment requests); "
            "Doctor (messages)"
        ),
        "operation_codes": (
            AIOperation.Operation.MESSAGE_TRANSLATION,
            AIOperation.Operation.APPOINTMENT_REQUEST_TRANSLATION,
            AIOperation.Operation.PORTAL_PAGE_TRANSLATION,
        ),
        "tools": (
            {
                "name": "Gemini text generation",
                "description": "Translates the selected message, request, or page text into an enabled language.",
            },
            {
                "name": "Published translation settings",
                "description": "Applies the enabled-language list and approved model configuration.",
            },
        ),
        "data_access": "Receives the text selected for translation; portal page text may include patient-specific content. No web-search or chart-search tool.",
    },
    {
        "slug": "public-provider-concierge",
        "name": "Public provider concierge",
        "description": "Guides a visitor through structured provider filters and summarizes matching public directory listings.",
        "available_to": "Public visitors",
        "operation_codes": (AIOperation.Operation.PUBLIC_PROVIDER_CONCIERGE,),
        "tools": (
            {
                "name": "Public provider directory search",
                "description": "Finds active public provider listings using selected specialty, location, insurance, language, and visit options.",
            },
            {
                "name": "Gemini summary",
                "description": "Summarizes verified directory matches; it does not assess symptoms, access charts, or book visits.",
            },
        ),
        "data_access": "Structured search choices and public provider directory fields only; no free-text health details, patient records, or account data.",
    },
    {
        "slug": "public-specialty-search",
        "name": "Public specialty explainer",
        "description": "Answers narrowly scoped questions defining an active specialty in the public directory using Gemini Google Search grounding.",
        "available_to": "Public visitors",
        "operation_codes": (AIOperation.Operation.PUBLIC_SPECIALTY_SEARCH,),
        "tools": (
            {
                "name": "Public specialty directory match",
                "description": "Limits searches to an exact definition question about an active listed specialty.",
            },
            {
                "name": "Google Search grounding",
                "description": "Finds general specialty information from public web sources.",
            },
            {
                "name": "Trusted-source citation filter",
                "description": "Displays HTTPS citations only from approved medical organizations or government health sources.",
            },
        ),
        "data_access": "Sends only the matched public specialty name to Gemini; does not send the visitor's message or access patient records.",
    },
    {
        "slug": "public-summaries",
        "name": "Public document summaries",
        "description": "Creates optional PDF summaries of public policies, insurance acceptance, and submitted appointment preferences.",
        "available_to": "Public visitors",
        "operation_codes": (
            AIOperation.Operation.PUBLIC_POLICY_SUMMARY,
            AIOperation.Operation.PUBLIC_INSURANCE_SUMMARY,
            AIOperation.Operation.PUBLIC_APPOINTMENT_SUMMARY,
        ),
        "tools": (
            {
                "name": "Public policy retrieval",
                "description": "Reads only the published policy currently being viewed.",
            },
            {
                "name": "Public insurance acceptance matrix",
                "description": "Reads active public plan, carrier, plan type, and accepted-specialty information shown on the insurance page.",
            },
            {
                "name": "Appointment field allowlist",
                "description": "Sends only selected specialty, provider, and clinic names; excludes identity, contact, insurance, and free text.",
            },
            {
                "name": "Gemini summary and PDF generation",
                "description": "Generates a concise summary document from the allowed source information.",
            },
            {
                "name": "Visitor-directed email",
                "description": "Emails a PDF only to the address the visitor explicitly enters.",
            },
        ),
        "data_access": "Public policy and insurance summary text is stored in a shared content-keyed cache; appointment summaries use only selected specialty/provider/clinic fields and are not cached. Appointment reason, name, date of birth, contact information, and insurance are excluded.",
    },
    {
        "slug": "ai-observability-review",
        "name": "AI observability review",
        "description": "Reviews application usage metadata alongside LangSmith root runs, traces, and spans.",
        "available_to": "AI engineer",
        "operation_codes": (AIOperation.Operation.AI_OBSERVABILITY_REVIEW,),
        "tools": (
            {
                "name": "Monthly usage snapshot",
                "description": "Reads aggregate operation counts, durations, model IDs, and published model-change dates.",
            },
            {
                "name": "LangSmith trace analytics",
                "description": "Reads root-run and span counts, statuses, durations, token usage, and reported cost without prompts or responses.",
            },
            {
                "name": "Public summary-cache analytics",
                "description": "Reads aggregate cache hits, misses, and stale-entry invalidations for public policy and insurance summaries.",
            },
            {
                "name": "Gemini text generation",
                "description": "Summarizes supported reliability and usage trends; it cannot change settings or reports.",
            },
        ),
        "data_access": "Aggregate application, LangSmith, and public summary-cache metrics only; trace IDs are not sent to Gemini. Prompts, responses, and patient identifiers are excluded.",
    },
    {
        "slug": "ai-audit-review",
        "name": "AI audit review",
        "description": "Generates an administrator-facing advisory from monthly audit totals.",
        "available_to": "Administrator",
        "operation_codes": (AIOperation.Operation.AI_AUDIT_REVIEW,),
        "tools": (
            {
                "name": "Audit count aggregation",
                "description": "Groups event counts by action and role without selecting audit event details.",
            },
            {
                "name": "Gemini text generation",
                "description": "Highlights count patterns to verify against source audit events; it does not create findings.",
            },
        ),
        "data_access": "Monthly aggregate counts only; usernames, patient identifiers, IP addresses, paths, request IDs, and raw details are excluded.",
    },
)


def _agent_usage_metrics(operation_codes, operation_metrics):
    metrics = [operation_metrics[code] for code in operation_codes if code in operation_metrics]
    calls = sum(item["calls"] for item in metrics)
    failures = sum(item["failures"] for item in metrics)
    duration_total = sum(item["duration_total"] for item in metrics)
    last_used_values = [item["last_used"] for item in metrics if item["last_used"]]
    return {
        "calls": calls,
        "failures": failures,
        "success_rate": round((calls - failures) * 100 / calls, 1) if calls else None,
        "average_duration_ms": round(duration_total / calls) if calls else None,
        "last_used": max(last_used_values) if last_used_values else None,
    }


def _ai_agent_analytics():
    period_start = timezone.now() - timedelta(days=AI_AGENT_ANALYTICS_DAYS)
    recent_operations = AIOperation.objects.filter(created_at__gte=period_start)
    allergy_searches = AuditLog.objects.filter(
        action=AuditLog.Action.SEARCH_ALLERGY_RECORDS,
        timestamp__gte=period_start,
    )
    allergy_summary = allergy_searches.aggregate(
        checks=Count("id"),
        checks_with_matches=Count("id", filter=Q(details__matches_found=True)),
    )
    allergy_checks = allergy_summary["checks"]
    summary = recent_operations.aggregate(
        calls=Count("id"),
        failures=Count("id", filter=Q(status=AIOperation.Status.FAILED)),
        duration_total=Sum("duration_ms"),
    )
    operation_metrics = {
        item["operation"]: item
        for item in recent_operations.values("operation").annotate(
            calls=Count("id"),
            failures=Count("id", filter=Q(status=AIOperation.Status.FAILED)),
            duration_total=Sum("duration_ms"),
            last_used=Max("created_at"),
        )
    }

    agents = []
    mapped_operations = set()
    for agent in AI_AGENT_CATALOG:
        mapped_operations.update(agent["operation_codes"])
        agents.append({**agent, **_agent_usage_metrics(agent["operation_codes"], operation_metrics)})

    other_operations = tuple(
        operation
        for operation, _ in AIOperation.Operation.choices
        if operation not in mapped_operations and operation in operation_metrics
    )
    if other_operations:
        agents.append(
            {
                "slug": "other-ai-operations",
                "name": "Other AI operations",
                "description": "Logged model calls not associated with a named staff-facing agent.",
                "tools": (
                    {
                        "name": "Gemini text generation",
                        "description": "Uses the shared Gemini text-generation helper.",
                    },
                ),
                "data_access": "Varies by caller; prompts and responses are not stored in operation logs.",
                "operation_labels": ", ".join(
                    label for code, label in AIOperation.Operation.choices if code in other_operations
                ),
                **_agent_usage_metrics(other_operations, operation_metrics),
            }
        )

    calls = summary["calls"]
    failures = summary["failures"]
    return {
        "period_start": period_start,
        "calls": calls,
        "failures": failures,
        "success_rate": round((calls - failures) * 100 / calls, 1) if calls else None,
        "average_duration_ms": round(summary["duration_total"] / calls) if calls else None,
        "allergy_tool_analytics": {
            "checks": allergy_checks,
            "checks_with_matches": allergy_summary["checks_with_matches"],
            "match_rate": (
                round(allergy_summary["checks_with_matches"] * 100 / allergy_checks, 1)
                if allergy_checks
                else None
            ),
        },
        "agents": agents,
    }


def _configuration_form(configuration):
    model_names = gemini.approved_model_names()
    initial = {
        "translation_enabled": (
            configuration.draft_translation_enabled
            if configuration.has_draft
            else configuration.translation_enabled
        ),
        "selected_model": (
            configuration.draft_selected_model
            if configuration.has_draft
            else configuration.selected_model or gemini.model_name()
        ),
        "target_languages": (
            configuration.draft_target_languages
            if configuration.has_draft
            else configuration.target_languages
        ),
        "supplemental_instruction": (
            configuration.draft_supplemental_instruction
            if configuration.has_draft
            else configuration.supplemental_instruction
        ),
    }
    if initial["selected_model"] not in model_names:
        initial["selected_model"] = model_names[0]
    return AIConfigurationDraftForm(initial=initial, model_names=model_names)


@ai_engineer_required
def index(request):
    """Manage pending AI settings and show activity without prompt or patient data."""
    configuration, _ = AIConfiguration.objects.get_or_create(
        pk=1,
        defaults={"selected_model": gemini.model_name()},
    )
    now = timezone.now()
    analytics_period_start = now - timedelta(days=AI_AGENT_ANALYTICS_DAYS)
    analytics = _ai_agent_analytics()
    langsmith_observability = get_langsmith_observability_data(
        analytics_period_start,
        now,
        use_cache=True,
    )
    summary_cache_analytics = get_public_summary_cache_analytics(
        analytics_period_start,
        now,
    )
    operations = AIOperation.objects.all()[:100]
    context = {
        "operations": operations,
        "total_operations": AIOperation.objects.count(),
        "failed_operations": AIOperation.objects.filter(status=AIOperation.Status.FAILED).count(),
        "agent_analytics": analytics,
        "langsmith_observability": langsmith_observability,
        "summary_cache_analytics": summary_cache_analytics,
        "report_form": MonthlyAIUsageReportForm(
            initial={
                "month": (
                    timezone.localdate().replace(day=1) - timedelta(days=1)
                ).replace(day=1)
            }
        ),
        "configuration": configuration,
        "active_model": configuration.selected_model or gemini.model_name(),
        "settings_form": _configuration_form(configuration),
        "approved_models": gemini.approved_model_names(),
    }
    return render(request, "aiops/index.html", context)


@ai_engineer_required
@require_POST
def monthly_usage_report(request):
    form = MonthlyAIUsageReportForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Select a completed month to generate an AI usage report.")
        return redirect("aiops:index")

    month = form.cleaned_data["month"]
    report = AIMonthlyReport.objects.filter(report_month=month).first()
    if report is None:
        report_data = get_monthly_ai_usage_data(month)
        pdf_content = build_monthly_ai_usage_pdf(month, AI_AGENT_CATALOG, report_data)
        report, created = AIMonthlyReport.objects.get_or_create(
            report_month=month,
            defaults={
                "pdf_content": pdf_content,
                "report_data": report_data,
                "generated_by": request.user,
            },
        )
        if created:
            messages.success(request, "The monthly report was generated and saved.")
        else:
            messages.info(request, "A saved report already exists for that month.")
    else:
        messages.info(request, "A saved report already exists for that month.")

    return _monthly_report_response(report)


@ai_engineer_required
@require_GET
def saved_reports(request):
    reports = AIMonthlyReport.objects.select_related("generated_by", "ai_reviewed_by").all()
    return render(request, "aiops/reports.html", {"reports": reports})


@ai_engineer_required
@require_POST
def generate_observability_review(request, report_id):
    report = get_object_or_404(AIMonthlyReport, pk=report_id)
    if not report.report_data:
        report.report_data = get_monthly_ai_usage_data(report.report_month)
        report.save(update_fields=["report_data"])

    review_data = {
        "report_month": report.report_month.isoformat(),
        "summary": report.report_data["summary"],
        "operation_rows": report.report_data["operation_rows"],
        "model_rows": report.report_data["model_rows"],
        "model_change_rows": report.report_data["model_change_rows"],
        "gemini_sdk_version": report.report_data["gemini_sdk_version"],
        "langsmith_observability": {
            key: report.report_data.get("langsmith_observability", {}).get(key)
            for key in (
                "status",
                "root_run_count",
                "trace_count",
                "span_count",
                "failed_root_runs",
                "failed_spans",
                "average_root_duration_ms",
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
                "total_cost",
                "truncated",
            )
        },
        "public_summary_cache": {
            key: report.report_data.get("public_summary_cache", {}).get(key)
            for key in ("requests", "hits", "misses", "hit_rate", "invalidations", "by_type")
        },
    }
    try:
        review = gemini.generate_text(
            json.dumps(review_data, ensure_ascii=True, sort_keys=True),
            system_instruction=(
                "Review this monthly AI observability snapshot for an engineering manager. "
                "It contains aggregate operation counts, durations, model identifiers, and model-change dates only. "
                "It may also contain aggregate LangSmith root-run, trace, span, duration, token, and reported cost metrics, "
                "plus public policy and insurance summary-cache hits, misses, and invalidations. "
                "Describe supported trends, reliability concerns, and follow-up checks. Do not infer patient or user "
                "identities or clinical outcomes; treat missing token or cost data as unavailable. Clearly state that this "
                "is an advisory review and not a substitute for source traces or logs."
            ),
            model=gemini.configured_model_name(),
            operation=AIOperation.Operation.AI_OBSERVABILITY_REVIEW,
            actor_role=request.user.role,
        )
    except gemini.GeminiError as exc:
        messages.error(request, f"The observability review could not be generated: {exc}")
        return redirect("aiops:saved_reports")

    if not review.strip():
        messages.error(request, "The observability review returned no content; no review was saved.")
        return redirect("aiops:saved_reports")

    report.ai_review = review.strip()
    report.ai_reviewed_at = timezone.now()
    report.ai_reviewed_by = request.user
    report.save(update_fields=["ai_review", "ai_reviewed_at", "ai_reviewed_by"])
    messages.success(request, "The advisory observability review was generated and saved.")
    return redirect("aiops:saved_reports")


@ai_engineer_required
@require_GET
def download_saved_report(request, report_id):
    report = get_object_or_404(AIMonthlyReport, pk=report_id)
    return _monthly_report_response(report)


def _monthly_report_response(report):
    response = HttpResponse(bytes(report.pdf_content), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="ai-usage-{report.report_month:%Y-%m}.pdf"'
    response["Cache-Control"] = "private, no-store"
    return response


@ai_engineer_required
@require_POST
def save_settings_draft(request):
    configuration, _ = AIConfiguration.objects.get_or_create(
        pk=1,
        defaults={"selected_model": gemini.model_name()},
    )
    form = AIConfigurationDraftForm(request.POST, model_names=gemini.approved_model_names())
    if not form.is_valid():
        errors = "; ".join(
            f"{field}: {', '.join(error_list)}"
            for field, error_list in form.errors.items()
        )
        messages.error(request, f"Settings were not saved: {errors}")
        return redirect("aiops:index")

    configuration.draft_translation_enabled = form.cleaned_data["translation_enabled"]
    configuration.draft_selected_model = form.cleaned_data["selected_model"]
    configuration.draft_target_languages = form.cleaned_data["target_languages"]
    configuration.draft_supplemental_instruction = form.cleaned_data["supplemental_instruction"].strip()
    configuration.draft_updated_at = timezone.now()
    configuration.draft_updated_by = request.user
    configuration.save()
    log_event(
        request,
        AuditLog.Action.UPDATE_AI_SETTINGS,
        target=configuration,
        changed_fields=["translation_enabled", "selected_model", "target_languages", "supplemental_instruction"],
    )
    messages.success(request, "Draft AI settings saved. Publish them to make them active.")
    return redirect("aiops:index")


@ai_engineer_required
@require_POST
@transaction.atomic
def publish_settings(request):
    configuration, _ = AIConfiguration.objects.select_for_update().get_or_create(
        pk=1,
        defaults={"selected_model": gemini.model_name()},
    )
    if not configuration.has_draft:
        messages.error(request, "There are no draft settings to publish.")
        return redirect("aiops:index")

    draft_data = {
        "translation_enabled": configuration.draft_translation_enabled,
        "selected_model": configuration.draft_selected_model,
        "target_languages": configuration.draft_target_languages,
        "supplemental_instruction": configuration.draft_supplemental_instruction,
    }
    form = AIConfigurationDraftForm(draft_data, model_names=gemini.approved_model_names())
    if not form.is_valid():
        messages.error(request, "The saved draft is no longer valid. Save a corrected draft before publishing.")
        return redirect("aiops:index")

    configuration.translation_enabled = form.cleaned_data["translation_enabled"]
    configuration.selected_model = form.cleaned_data["selected_model"]
    configuration.target_languages = form.cleaned_data["target_languages"]
    configuration.supplemental_instruction = form.cleaned_data["supplemental_instruction"].strip()
    configuration.updated_by = request.user
    configuration.draft_translation_enabled = None
    configuration.draft_selected_model = ""
    configuration.draft_target_languages = None
    configuration.draft_supplemental_instruction = ""
    configuration.draft_updated_at = None
    configuration.draft_updated_by = None
    configuration.save()
    log_event(
        request,
        AuditLog.Action.PUBLISH_AI_SETTINGS,
        target=configuration,
        translation_enabled=configuration.translation_enabled,
        selected_model=configuration.selected_model,
        target_languages=configuration.target_languages,
    )
    messages.success(request, "Draft AI settings published and are now active.")
    return redirect("aiops:index")
