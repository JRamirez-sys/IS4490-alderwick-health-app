from datetime import date
from importlib.metadata import version as package_version
from io import BytesIO

from django.db.models import Avg, Count, Min, Q
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from xml.sax.saxutils import escape

from audit.models import AuditLog
from public.summary_cache import get_public_summary_cache_analytics
from .models import AIOperation
from .observability import get_langsmith_observability_data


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


def _duration_label(duration):
    return f"{duration:.0f} ms" if duration is not None else "—"


def _paragraph(value, style):
    return Paragraph(escape(str(value)), style)


def _usage_table(rows, widths, styles):
    if len(rows) == 1:
        rows.append(["No AI operations recorded for this month."] + [""] * (len(rows[0]) - 1))
    rows = [
        [_paragraph(cell, styles["table_header"] if row_index == 0 else styles["table_cell"]) for cell in row]
        for row_index, row in enumerate(rows)
    ]
    table = Table(rows, colWidths=widths, repeatRows=1 if len(rows) > 1 else 0, hAlign="LEFT")
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eaf0f6")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#16324f")),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d5dde5")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    return table


def get_monthly_ai_usage_data(month):
    start, end = _month_bounds(month)
    operations = AIOperation.objects.filter(created_at__gte=start, created_at__lt=end)
    summary = operations.aggregate(
        calls=Count("id"),
        failures=Count("id", filter=Q(status=AIOperation.Status.FAILED)),
        average_duration_ms=Avg("duration_ms"),
    )
    operation_rows = [
        ["AI operation", "Calls", "Failed", "Success rate", "Avg duration"],
    ]
    for row in operations.values("operation").annotate(
        calls=Count("id"),
        failures=Count("id", filter=Q(status=AIOperation.Status.FAILED)),
        average_duration_ms=Avg("duration_ms"),
    ).order_by("operation"):
        success_rate = (row["calls"] - row["failures"]) * 100 / row["calls"]
        operation_label = dict(AIOperation.Operation.choices).get(row["operation"], row["operation"])
        operation_rows.append(
            [
                operation_label,
                str(row["calls"]),
                str(row["failures"]),
                f"{success_rate:.1f}%",
                _duration_label(row["average_duration_ms"]),
            ]
        )

    first_usage_by_model = {
        row["model"]: row["first_used"]
        for row in AIOperation.objects.values("model").annotate(first_used=Min("created_at"))
    }
    model_rows = [["Gemini model ID", "Calls", "Failed", "First recorded use"]]
    for row in operations.values("model").annotate(
        calls=Count("id"),
        failures=Count("id", filter=Q(status=AIOperation.Status.FAILED)),
    ).order_by("model"):
        first_used = first_usage_by_model.get(row["model"])
        first_used_date = timezone.localtime(first_used).date().isoformat() if first_used else "Not recorded"
        model_rows.append(
            [row["model"], str(row["calls"]), str(row["failures"]), first_used_date]
        )

    model_change_rows = [["Effective date", "Model ID", "Change"]]
    previous_model = None
    model_events = AuditLog.objects.filter(
        action=AuditLog.Action.PUBLISH_AI_SETTINGS,
        timestamp__lt=end,
    ).order_by("timestamp", "pk").values("timestamp", "details")
    for event in model_events:
        details = event["details"] or {}
        selected_model = details.get("selected_model") if isinstance(details, dict) else None
        if not selected_model or selected_model == previous_model:
            continue
        change_label = "First recorded selection" if previous_model is None else "Model changed"
        previous_model = selected_model
        if event["timestamp"] >= start:
            changed_date = timezone.localtime(event["timestamp"]).date().isoformat()
            model_change_rows.append([changed_date, selected_model, change_label])

    return {
        "summary": summary,
        "operation_rows": operation_rows,
        "model_rows": model_rows,
        "model_change_rows": model_change_rows,
        "gemini_sdk_version": package_version("google-genai"),
        "langsmith_observability": get_langsmith_observability_data(start, end),
        "public_summary_cache": get_public_summary_cache_analytics(start, end),
    }


def get_ai_tool_report_rows(ai_features):
    rows = [["AI feature / tool", "What it does"]]
    for feature in ai_features:
        rows.extend(
            [
                f"{feature['name']} / {tool['name']}",
                tool["description"],
            ]
            for tool in feature["tools"]
        )
    return rows


def _format_observability_count(value):
    return f"{value:,}" if value is not None else "Not reported"


def _langsmith_report_rows(observability):
    status_labels = {
        "connected": "Connected",
        "not_configured": "Not configured",
        "unavailable": "Unavailable",
    }
    rows = [["LangSmith metric", "Value"]]
    rows.extend(
        [
            ["Connection status", status_labels.get(observability.get("status"), "Unavailable")],
            ["Project", observability.get("project_name") or "Not specified"],
            [
                "Root runs / traces",
                f"{_format_observability_count(observability.get('root_run_count'))} / "
                f"{_format_observability_count(observability.get('trace_count'))}",
            ],
            ["Child spans", _format_observability_count(observability.get("span_count"))],
            [
                "Failed root runs / spans",
                f"{_format_observability_count(observability.get('failed_root_runs'))} / "
                f"{_format_observability_count(observability.get('failed_spans'))}",
            ],
            [
                "Average root-run duration",
                _duration_label(observability.get("average_root_duration_ms")),
            ],
            [
                "Prompt / completion / total tokens",
                " / ".join(
                    _format_observability_count(observability.get(key))
                    for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                ),
            ],
            [
                "LangSmith-reported cost",
                (
                    f"${observability['total_cost']:,.6f}"
                    if observability.get("total_cost") is not None
                    else "Not reported"
                ),
            ],
        ]
    )
    if observability.get("truncated"):
        rows.append(["Query limit", "At least 5,000 roots or spans; counts are lower bounds."])
    if observability.get("status") != "connected":
        rows.append(["Availability", observability.get("message", "LangSmith data is unavailable.")])
    return rows


def _langsmith_trace_rows(observability):
    rows = [["Trace ID", "Root type", "Status", "Spans", "Started", "Duration"]]
    traces = observability.get("recent_traces", [])
    for trace in traces[:5]:
        start_time = trace.get("start_time", "")
        rows.append(
            [
                trace.get("trace_id", ""),
                trace.get("run_type", "unknown"),
                trace.get("status", "unknown"),
                _format_observability_count(trace.get("span_count")),
                start_time[:16].replace("T", " ") if start_time else "Not recorded",
                _duration_label(trace.get("duration_ms")),
            ]
        )
    if len(rows) == 1:
        rows.append(["No LangSmith root traces were available for this month."] + [""] * 5)
    return rows


def _summary_cache_report_rows(cache_analytics):
    rows = [
        ["Cache metric", "Value"],
        ["Summary requests", str(cache_analytics.get("requests", 0))],
        ["Cache hits", str(cache_analytics.get("hits", 0))],
        ["Cache misses", str(cache_analytics.get("misses", 0))],
        [
            "Cache hit rate",
            (
                f"{cache_analytics['hit_rate']:.1f}%"
                if cache_analytics.get("hit_rate") is not None
                else "—"
            ),
        ],
        ["Stale entries discarded", str(cache_analytics.get("invalidations", 0))],
    ]
    return rows


def _summary_cache_type_rows(cache_analytics):
    rows = [["Summary type", "Requests", "Hits", "Misses", "Hit rate", "Discarded"]]
    for item in cache_analytics.get("by_type", []):
        rows.append(
            [
                item["label"],
                str(item["requests"]),
                str(item["hits"]),
                str(item["misses"]),
                f"{item['hit_rate']:.1f}%" if item["hit_rate"] is not None else "—",
                str(item["invalidations"]),
            ]
        )
    if len(rows) == 1:
        rows.append(["No cache activity recorded for this month."] + [""] * 5)
    return rows


def build_monthly_ai_usage_pdf(month, ai_features, report_data=None):
    report_data = report_data or get_monthly_ai_usage_data(month)
    summary = report_data["summary"]
    langsmith_observability = report_data.get("langsmith_observability") or {}
    summary_cache = report_data.get("public_summary_cache") or {}
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=0.65 * inch,
        leftMargin=0.65 * inch,
        topMargin=0.65 * inch,
        bottomMargin=0.65 * inch,
        title=f"Monthly AI usage report - {month:%B %Y}",
        author="Alderwick Health",
    )
    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="ReportTitle",
            parent=styles["Title"],
            alignment=TA_CENTER,
            textColor=colors.HexColor("#16324f"),
        )
    )
    styles.add(
        ParagraphStyle(
            name="ReportSubtitle",
            parent=styles["Normal"],
            alignment=TA_CENTER,
            textColor=colors.HexColor("#536273"),
            spaceAfter=12,
        )
    )
    styles.add(
        ParagraphStyle(
            name="SectionTitle",
            parent=styles["Heading2"],
            textColor=colors.HexColor("#16324f"),
            spaceBefore=14,
            spaceAfter=7,
        )
    )
    styles.add(ParagraphStyle(name="table_header", parent=styles["BodyText"], fontName="Helvetica-Bold", fontSize=8, leading=10))
    styles.add(ParagraphStyle(name="table_cell", parent=styles["BodyText"], fontSize=8, leading=10))
    styles.add(ParagraphStyle(name="note", parent=styles["BodyText"], fontSize=8, leading=11, textColor=colors.HexColor("#536273")))

    feature_rows = [["AI feature", "Available to roles", "Data access and boundary"]]
    feature_rows.extend(
        [feature["name"], feature["available_to"], feature["data_access"]]
        for feature in ai_features
    )
    feature_rows.append(
        [
            "AI operations dashboard and reports",
            "AI engineer",
            "Aggregate operation metadata; prompts, responses, and patient identifiers are excluded.",
        ]
    )

    calls = summary["calls"] or 0
    failures = summary["failures"] or 0
    success_rate = f"{(calls - failures) * 100 / calls:.1f}%" if calls else "—"
    content = [
        Paragraph("Monthly AI Usage Report", styles["ReportTitle"]),
        Paragraph(f"{month:%B %Y} - Alderwick Health", styles["ReportSubtitle"]),
        Paragraph(
            f"Gemini SDK version at report generation: {report_data['gemini_sdk_version']}",
            styles["note"],
        ),
        Paragraph("Executive summary", styles["SectionTitle"]),
        _usage_table(
            [
                ["Total calls", "Failed calls", "Success rate", "Average duration"],
                [
                    str(calls),
                    str(failures),
                    success_rate,
                    _duration_label(summary["average_duration_ms"]),
                ],
            ],
            [1.7 * inch, 1.7 * inch, 1.7 * inch, 2.0 * inch],
            styles,
        ),
        Paragraph("Usage by AI operation", styles["SectionTitle"]),
        _usage_table(
            report_data["operation_rows"],
            [2.4 * inch, 0.8 * inch, 0.8 * inch, 1.2 * inch, 1.9 * inch],
            styles,
        ),
        Paragraph("LangSmith root runs, traces, and spans", styles["SectionTitle"]),
        _usage_table(
            _langsmith_report_rows(langsmith_observability),
            [2.5 * inch, 4.6 * inch],
            styles,
        ),
        Paragraph("Recent LangSmith root traces (up to 5)", styles["SectionTitle"]),
        _usage_table(
            _langsmith_trace_rows(langsmith_observability),
            [1.65 * inch, 0.85 * inch, 0.75 * inch, 0.55 * inch, 1.45 * inch, 1.0 * inch],
            styles,
        ),
        Paragraph("Public summary cache usage", styles["SectionTitle"]),
        _usage_table(
            _summary_cache_report_rows(summary_cache),
            [2.4 * inch, 4.7 * inch],
            styles,
        ),
        _usage_table(
            _summary_cache_type_rows(summary_cache),
            [1.45 * inch, 1.0 * inch, 0.8 * inch, 0.9 * inch, 1.0 * inch, 1.2 * inch],
            styles,
        ),
        Paragraph("Gemini models used and first recorded use", styles["SectionTitle"]),
        _usage_table(
            report_data["model_rows"],
            [2.4 * inch, 0.8 * inch, 0.8 * inch, 2.9 * inch],
            styles,
        ),
        Paragraph("Published model changes during this month", styles["SectionTitle"]),
        _usage_table(report_data["model_change_rows"], [1.5 * inch, 2.6 * inch, 2.8 * inch], styles),
        Paragraph("AI feature access by role (current)", styles["SectionTitle"]),
        _usage_table(feature_rows, [1.7 * inch, 1.8 * inch, 3.6 * inch], styles),
        Paragraph("AI tools and their purpose", styles["SectionTitle"]),
        _usage_table(
            get_ai_tool_report_rows(ai_features),
            [2.6 * inch, 4.5 * inch],
            styles,
        ),
        Spacer(1, 12),
        Paragraph(
            "This report contains aggregate operation metadata only. Prompts, responses, and patient identifiers are not included. "
            "Gemini token usage and cost are not currently retained in application operation records, so spend is not reported. "
            "Model first-use dates reflect the earliest retained operation record. Published model changes are shown only where "
            "a settings-publish audit event exists; earlier model history may not be available. The feature-access table shows "
            "current role policy, not historical permissions. Public summary-cache hits and misses are request metrics, "
            "separate from actual Gemini calls. LangSmith data is queried separately by project and time range; "
            "it is not correlated to individual application operation rows. Tokens and costs are included only when LangSmith "
            "reports them. Prompts and outputs are never included in the dashboard or PDF.",
            styles["note"],
        ),
    ]
    document.build(content)
    return buffer.getvalue()
