import json
from datetime import date, timedelta

from django.contrib import messages
from django.db.models import Count
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from accounts.decorators import role_required
from accounts.models import User
from aiops.models import AIOperation
from audit.models import AuditLog
from clinic import gemini

from .forms import AuditReviewMonthForm


admin_required = role_required(User.Role.ADMIN)


def _month_bounds(month):
    start = timezone.make_aware(
        timezone.datetime(month.year, month.month, 1),
        timezone.get_current_timezone(),
    )
    if month.month == 12:
        next_month = date(month.year + 1, 1, 1)
    else:
        next_month = date(month.year, month.month + 1, 1)
    end = timezone.make_aware(
        timezone.datetime(next_month.year, next_month.month, 1),
        timezone.get_current_timezone(),
    )
    return start, end


def _audit_metadata(month):
    start, end = _month_bounds(month)
    events = AuditLog.objects.filter(timestamp__gte=start, timestamp__lt=end)
    actions = {action: label for action, label in AuditLog.Action.choices}
    roles = {role: label for role, label in User.Role.choices}
    action_counts = [
        {
            "label": actions.get(row["action"], "Other action"),
            "count": row["count"],
        }
        for row in events.values("action").annotate(count=Count("id")).order_by("action")
    ]
    role_counts = [
        {
            "label": roles.get(row["role"], "Other / anonymous"),
            "count": row["count"],
        }
        for row in events.values("role").annotate(count=Count("id")).order_by("role")
    ]
    counts_by_action = {
        row["action"]: row["count"]
        for row in events.values("action").annotate(count=Count("id"))
    }
    return {
        "month": month.isoformat(),
        "total_events": sum(item["count"] for item in action_counts),
        "access_denied_events": counts_by_action.get(AuditLog.Action.ACCESS_DENIED, 0),
        "ai_settings_events": sum(
            counts_by_action.get(action, 0)
            for action in (AuditLog.Action.UPDATE_AI_SETTINGS, AuditLog.Action.PUBLISH_AI_SETTINGS)
        ),
        "action_counts": action_counts,
        "role_counts": role_counts,
    }


@admin_required
@require_http_methods(["GET", "POST"])
def ai_audit_review(request):
    form = AuditReviewMonthForm(
        request.POST if request.method == "POST" else None,
        initial={
            "month": (timezone.localdate().replace(day=1) - timedelta(days=1)).replace(day=1)
        },
    )
    audit_data = None
    ai_review = ""

    if request.method == "POST" and form.is_valid():
        audit_data = _audit_metadata(form.cleaned_data["month"])
        try:
            ai_review = gemini.generate_text(
                json.dumps(audit_data, ensure_ascii=True, sort_keys=True),
                system_instruction=(
                    "Review only these aggregate, de-identified audit counts for an administrator. "
                    "Identify supported changes or areas to verify against source audit events. Do not infer individual "
                    "users, patients, intent, or incidents from counts. This advisory is not an audit finding and must "
                    "not replace review of the original audit records."
                ),
                model=gemini.configured_model_name(),
                operation=AIOperation.Operation.AI_AUDIT_REVIEW,
                actor_role=request.user.role,
            )
        except gemini.GeminiError as exc:
            messages.error(request, f"The AI audit summary could not be generated: {exc}")
        else:
            if not ai_review.strip():
                messages.error(request, "The AI audit summary returned no content.")
            else:
                ai_review = ai_review.strip()

    return render(
        request,
        "audit/ai_audit_review.html",
        {"form": form, "audit_data": audit_data, "ai_review": ai_review},
    )
