import logging
from datetime import timezone as datetime_timezone
from urllib.parse import urlsplit

import httpx
from django.core.cache import cache
from django.utils import timezone
from langsmith.utils import LangSmithError

from clinic import gemini

logger = logging.getLogger("alderwick.ai")

LANGSMITH_RUN_LIMIT = 5000
LANGSMITH_CACHE_SECONDS = 300
ALDERWICK_RUN_NAMES = (
    "Alderwick application tool",
    "Alderwick employee agent turn",
    "Gemini generate content",
)
LANGSMITH_SELECT_FIELDS = [
    "app_path",
    "completion_cost",
    "completion_tokens",
    "end_time",
    "error",
    "id",
    "name",
    "outputs",
    "parent_run_id",
    "prompt_cost",
    "prompt_tokens",
    "run_type",
    "session_id",
    "start_time",
    "total_cost",
    "total_tokens",
    "trace_id",
]


def _empty_result(status, message, project_name):
    return {
        "status": status,
        "message": message,
        "project_name": project_name,
        "root_run_count": None,
        "trace_count": None,
        "span_count": None,
        "failed_root_runs": None,
        "failed_spans": None,
        "average_root_duration_ms": None,
        "prompt_tokens": None,
        "completion_tokens": None,
        "total_tokens": None,
        "total_cost": None,
        "truncated": False,
        "recent_traces": [],
    }


def _metric_value(run, field, output_fields=()):
    value = getattr(run, field, None)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value

    outputs = getattr(run, "outputs", None)
    if isinstance(outputs, dict):
        for output_field in output_fields:
            value = outputs.get(output_field)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return value
    return None


def _sum_metric(runs, field, output_fields=()):
    values = [_metric_value(run, field, output_fields) for run in runs]
    available_values = [value for value in values if value is not None]
    return round(sum(available_values), 6) if available_values else None


def _duration_ms(run):
    start_time = getattr(run, "start_time", None)
    end_time = getattr(run, "end_time", None)
    if start_time is None or end_time is None:
        return None
    return max(0, round((end_time - start_time).total_seconds() * 1000))


def _run_status(run):
    return "failed" if getattr(run, "error", None) else "succeeded"


def _safe_trace_url(client, run, project_name):
    url = client.get_run_url(run=run, project_name=project_name)
    if not isinstance(url, str) or urlsplit(url).scheme not in {"https", "http"}:
        return ""
    return url


def _query_runs(client, project_name, start, end, *, is_root):
    end_utc = end.astimezone(datetime_timezone.utc).isoformat().replace("+00:00", "Z")
    app_run_filter = "or(" + ",".join(
        f'eq(name, "{run_name}")' for run_name in ALDERWICK_RUN_NAMES
    ) + ")"
    runs = list(
        client.list_runs(
            project_name=project_name,
            start_time=start,
            filter=f'and(lt(start_time, "{end_utc}"),{app_run_filter})',
            is_root=is_root,
            limit=LANGSMITH_RUN_LIMIT + 1,
            select=LANGSMITH_SELECT_FIELDS,
        )
    )
    return runs[:LANGSMITH_RUN_LIMIT], len(runs) > LANGSMITH_RUN_LIMIT


def _observability_result(client, project_name, roots, spans, truncated):
    spans_by_trace = {}
    for span in spans:
        trace_id = str(getattr(span, "trace_id", None) or getattr(span, "id", ""))
        spans_by_trace[trace_id] = spans_by_trace.get(trace_id, 0) + 1

    roots_by_time = sorted(
        roots,
        key=lambda run: getattr(run, "start_time", None) or timezone.now(),
        reverse=True,
    )
    llm_runs = [run for run in roots + spans if getattr(run, "run_type", None) == "llm"]
    durations = []
    for run in roots:
        duration = _duration_ms(run)
        if duration is not None:
            durations.append(duration)
    trace_ids = {
        str(getattr(run, "trace_id", None) or getattr(run, "id", ""))
        for run in roots
    }
    recent_traces = []
    for run in roots_by_time[:10]:
        run_id = str(getattr(run, "id", ""))
        trace_id = str(getattr(run, "trace_id", None) or run_id)
        recent_traces.append(
            {
                "run_id": run_id,
                "trace_id": trace_id,
                "run_type": str(getattr(run, "run_type", "unknown")),
                "status": _run_status(run),
                "start_time": (
                    timezone.localtime(run.start_time).isoformat()
                    if getattr(run, "start_time", None)
                    else ""
                ),
                "duration_ms": _duration_ms(run),
                "span_count": spans_by_trace.get(trace_id, 0),
                "url": _safe_trace_url(client, run, project_name),
            }
        )

    prompt_tokens = _sum_metric(llm_runs, "prompt_tokens", ("prompt_token_count",))
    completion_tokens = _sum_metric(
        llm_runs,
        "completion_tokens",
        ("candidates_token_count", "completion_token_count"),
    )
    total_tokens = _sum_metric(llm_runs, "total_tokens", ("total_token_count",))
    if total_tokens is None and prompt_tokens is not None and completion_tokens is not None:
        total_tokens = prompt_tokens + completion_tokens

    return {
        "status": "connected",
        "message": "Live metadata from the configured LangSmith project.",
        "project_name": project_name,
        "root_run_count": len(roots),
        "trace_count": len(trace_ids),
        "span_count": len(spans),
        "failed_root_runs": sum(_run_status(run) == "failed" for run in roots),
        "failed_spans": sum(_run_status(run) == "failed" for run in spans),
        "average_root_duration_ms": (
            round(sum(durations) / len(durations)) if durations else None
        ),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "total_cost": _sum_metric(llm_runs, "total_cost"),
        "truncated": truncated,
        "recent_traces": recent_traces,
    }


def get_langsmith_observability_data(start, end, *, use_cache=False):
    if not timezone.is_aware(start) or not timezone.is_aware(end) or start >= end:
        raise ValueError("LangSmith observability requires an aware, increasing time range.")

    project_name = gemini.langsmith_project_name()
    api_key = gemini.langsmith_api_key()
    if not api_key:
        return _empty_result(
            "not_configured",
            "LangSmith is not configured. Set LANGSMITH_API_KEY to enable trace analytics.",
            project_name,
        )

    cache_key = f"aiops:langsmith:{project_name}:{start.isoformat()}:{end.isoformat()}"
    if use_cache:
        cached_result = cache.get(cache_key)
        if cached_result is not None:
            return cached_result

    try:
        client = gemini._get_langsmith_client(api_key)
        roots, roots_truncated = _query_runs(
            client,
            project_name,
            start,
            end,
            is_root=True,
        )
        spans, spans_truncated = _query_runs(
            client,
            project_name,
            start,
            end,
            is_root=False,
        )
        result = _observability_result(
            client,
            project_name,
            roots,
            spans,
            roots_truncated or spans_truncated,
        )
    except (LangSmithError, httpx.HTTPError) as exc:
        logger.warning("langsmith_observability_query_failed error=%s", type(exc).__name__)
        result = _empty_result(
            "unavailable",
            f"LangSmith could not be queried ({type(exc).__name__}).",
            project_name,
        )

    if use_cache:
        cache.set(cache_key, result, LANGSMITH_CACHE_SECONDS)
    return result
