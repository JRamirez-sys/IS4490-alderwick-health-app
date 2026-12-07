"""Deterministic, read-only patient lookup for the employee assistant.

This is intentionally a local database tool, not a Gemini capability.  It
uses the authenticated employee's existing patient scope and records only
metadata about the lookup for AI observability.
"""

import re
import time

from aiops.models import AIOperation
from clinic import gemini
from staff_profiles.permissions import patient_scope, require


_MRN = re.compile(r"^[A-Za-z][A-Za-z0-9-]{2,19}$")


def _normalized_query(query):
    value = (query or "").strip().strip('"\'').strip()
    value = re.sub(
        r"^(?:please\s+)?(?:open|find|look\s+up|select|pull\s+up|switch\s+to)\s+(?:the\s+)?(?:patient\s+)?",
        "",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(r"(?:'s\s+|\s+)(?:profile|chart|record|records)\.?$", "", value, flags=re.IGNORECASE)
    return value.strip()


def _query_type(query):
    return "mrn" if _MRN.fullmatch(query) else "full_name"


def is_exact_patient_lookup(query):
    """Whether the input is an exact MRN or full-name lookup request."""
    normalized = _normalized_query(query)
    if _MRN.fullmatch(normalized):
        return True
    return bool(re.fullmatch(r"[A-Za-z][A-Za-z' -]+\s+[A-Za-z][A-Za-z' -]+", normalized))


def _database_lookup(request, query):
    """Run the fixed, parameterized patient query within the user's scope."""
    normalized = _normalized_query(query)
    if not normalized:
        return []

    scope = patient_scope(request)
    if _query_type(normalized) == "mrn":
        return list(scope.filter(mrn__iexact=normalized)[:2])

    name_parts = normalized.split()
    if len(name_parts) < 2:
        return []
    return list(
        scope.filter(
            first_name__iexact=name_parts[0],
            last_name__iexact=" ".join(name_parts[1:]),
        )[:6]
    )


def authorized_patient_sql_lookup(request, query):
    """Use the local, scoped SQL lookup tool and log no patient content."""
    user = require(request, "patient.read")
    started = time.monotonic()
    normalized = _normalized_query(query)
    try:
        patients = gemini.run_tool_call(
            "authorized_patient_sql_lookup",
            _database_lookup,
            operation=AIOperation.Operation.PATIENT_RECORD_LOOKUP,
            actor_role=user.role,
            input_metadata={"scope": "authorized_patient_records", "query_type": _query_type(normalized)},
            tool_output_metadata=lambda result: {"match_count": len(result)},
            tool_args=(request, query),
        )
    except Exception as exc:
        AIOperation.objects.create(
            operation=AIOperation.Operation.PATIENT_RECORD_LOOKUP,
            status=AIOperation.Status.FAILED,
            model="local-sql",
            actor_role=user.role,
            duration_ms=round((time.monotonic() - started) * 1000),
            error_type=type(exc).__name__,
        )
        raise

    AIOperation.objects.create(
        operation=AIOperation.Operation.PATIENT_RECORD_LOOKUP,
        status=AIOperation.Status.SUCCEEDED,
        model="local-sql",
        actor_role=user.role,
        duration_ms=round((time.monotonic() - started) * 1000),
    )
    return patients
