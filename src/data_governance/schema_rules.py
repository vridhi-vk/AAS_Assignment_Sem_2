"""
Member 3 schema / mandatory-field / type / format / enum contracts per source.

Single, explicit contract used by the gate (and documented in docs/member3_README.md).
Rules are intentionally source-specific and conservative: they only encode what the
DS01-DS27 feeds and the Silver loaders genuinely require.
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime
from typing import Any, Dict, Iterable

# Mandatory fields by source (Silver loaders index these keys directly).
REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "DS01": (
        "record_id", "employee_id", "display_name", "scenario_type",
        "current_role", "target_role", "existing_skills", "department",
        "shift_pattern", "event_timestamp",
    ),
    "DS03": ("record_id", "jd_id", "jd_version", "role_title", "required_skills", "effective_from"),
    "DS04": ("matrix_id", "jd_id", "jd_version", "competency_name", "required_level", "weight"),
    "DS05": ("record_id", "employee_id", "feedback_type", "author_role", "raw_notes", "event_timestamp"),
    "DS07": ("record_id", "employee_id", "cycle_name", "appraisal_rating", "event_timestamp"),
    "DS08": ("record_id", "employee_id", "feedback_type", "author_role", "raw_notes", "event_timestamp"),
    "DS09": ("delivery_id", "employee_id", "project_name", "role_in_project", "delivery_outcome", "completed_date"),
    "DS12": ("stack_assignment_id", "employee_id", "current_stack", "target_stack", "target_delivery_date"),
    "DS13": ("module_id", "module_title", "catalog_version", "skills_covered", "estimated_hours", "modality"),
    "DS15": ("rubric_id", "module_id", "rubric_version", "practical_task_title", "pass_threshold_score", "criteria"),
    "DS16": ("sme_id", "display_name", "specialty_domain", "department"),
    "DS17": ("assessment_id", "employee_id", "module_id", "pre_score", "post_score", "passed", "sme_id",
             "assessed_at"),
    "DS18": ("record_id", "employee_id", "event_type", "start_date", "end_date", "weekly_available_hours"),
    "DS19": ("record_id", "employee_id", "event_type", "start_date", "end_date", "weekly_available_hours"),
    "DS20": ("record_id", "employee_id", "event_type", "start_date", "end_date", "weekly_available_hours"),
    "DS21": ("record_id", "employee_id", "event_type", "start_date", "end_date", "weekly_available_hours"),
    "DS22": ("record_id", "employee_id", "event_type", "start_date", "end_date", "weekly_available_hours"),
    "DS23": ("record_id", "employee_id", "event_type", "start_date", "end_date", "weekly_available_hours"),
}
for _doc_source in ("DS02", "DS06", "DS10", "DS11", "DS24", "DS25", "DS26", "DS27"):
    REQUIRED_FIELDS[_doc_source] = ("doc_id", "title", "raw_content")

# Fields the Silver loaders index directly. Enforced when the batch context sets
# ``enforce_silver_contract`` (always true for the ingestion pipeline and recovery) so a record that
# would crash or silently corrupt Silver is quarantined instead of loaded.
SILVER_REQUIRED_EXTRA: dict[str, tuple[str, ...]] = {
    "DS03": ("role_level", "department"),
    "DS05": ("visibility_scope",),
    "DS08": ("visibility_scope",),
    "DS09": ("tech_stack_used",),
    "DS12": ("assignment_name", "ramp_up_urgency"),
    "DS13": ("domain",),
    "DS14": ("module_id",),
    "DS15": ("practical_task_spec", "designated_reviewer_role"),
    **{sid: ("load_severity",) for sid in ("DS18", "DS19", "DS20", "DS21", "DS22", "DS23")},
}

SEVERITY_VALUES = frozenset({"LOW", "MODERATE", "MEDIUM", "HIGH", "CRITICAL"})
# "MALFORMED" is a test condition, not a journey (LLD section 03): a record that labels itself malformed would skip
# every journey rule, so it is rejected as an invalid scenario instead of accepted.
SCENARIO_TYPES = frozenset({"ONBOARDING", "PROMOTION", "POC_SHIFT", "HISTORICAL"})

# (source, field) -> allowed values
ENUM_RULES: dict[tuple[str, str], frozenset[str]] = {
    ("DS05", "feedback_type"): frozenset({"INTERVIEW"}),
    ("DS08", "feedback_type"): frozenset({"FEEDBACK_360"}),
    ("DS05", "visibility_scope"): frozenset({"HR_RESTRICTED", "MANAGER_AND_LND"}),
    ("DS08", "visibility_scope"): frozenset({"HR_RESTRICTED", "MANAGER_AND_LND"}),
    ("DS12", "ramp_up_urgency"): SEVERITY_VALUES,
    **{(sid, "load_severity"): SEVERITY_VALUES for sid in ("DS18", "DS19", "DS20", "DS21", "DS22", "DS23")},
    ("DS16", "reviewer_role"): frozenset({"SME_ASSESSOR", "POC_LEAD"}),
}

# Identifier fields: letters/digits plus . _ - (no whitespace or markup), max 64 chars.
IDENTIFIER_FIELDS = (
    "record_id", "employee_id", "jd_id", "module_id", "rubric_id", "matrix_id",
    "sme_id", "assessment_id", "delivery_id", "stack_assignment_id", "doc_id", "manager_id",
)
IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$")

# Fields that must be plain text scalars (not objects/lists/booleans).
TEXT_FIELDS: dict[str, tuple[str, ...]] = {
    "DS01": ("display_name", "current_role", "target_role", "department", "shift_pattern"),
    "DS03": ("role_title", "department"),
    "DS04": ("competency_name",),
    "DS05": ("author_role",), "DS08": ("author_role",),
    "DS07": ("cycle_name",),
    "DS09": ("project_name", "role_in_project", "delivery_outcome"),
    "DS13": ("module_title", "modality"),
    "DS16": ("display_name", "specialty_domain", "department"),
}

DATE_FIELDS: dict[str, tuple[str, ...]] = {
    "DS01": ("hire_date",), "DS09": ("completed_date",), "DS12": ("target_delivery_date",),
    "DS03": ("effective_from",),
}
OPTIONAL_DATE_FIELDS: dict[str, tuple[str, ...]] = {"DS03": ("effective_to",)}
TIMESTAMP_FIELDS: dict[str, tuple[str, ...]] = {"DS17": ("assessed_at",)}


def is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def valid_iso_date(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        date.fromisoformat(value[:10])
        return len(value) >= 10
    except ValueError:
        return False


def valid_timestamp(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def _as_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def missing_required_fields(source_id: str, payload: Dict[str, Any], include_silver_contract: bool = False) -> list[str]:
    """Return the mandatory fields that are absent, null or blank."""
    required = REQUIRED_FIELDS.get(source_id, ())
    if include_silver_contract:
        required = required + SILVER_REQUIRED_EXTRA.get(source_id, ())
    return [f for f in required if f not in payload or is_missing(payload.get(f))]


def validate_schema(source_id: str, payload: Dict[str, Any]) -> list[str]:
    """
    Type / format / enum / cross-field checks for non-missing values.

    Missing values are reported by ``missing_required_fields`` and are skipped here so a single
    absent field yields exactly one violation. All returned codes are blocking.
    """
    violations: list[str] = []

    for field in IDENTIFIER_FIELDS:
        value = payload.get(field)
        if is_missing(value):
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int)) or not IDENTIFIER_RE.match(str(value)):
            violations.append(f"INVALID_IDENTIFIER_FORMAT:{field}")

    for field in TEXT_FIELDS.get(source_id, ()):
        value = payload.get(field)
        if not is_missing(value) and not isinstance(value, str):
            violations.append(f"INVALID_FIELD_TYPE:{field}")

    for (sid, field), allowed in ENUM_RULES.items():
        if sid != source_id:
            continue
        value = payload.get(field)
        if not is_missing(value) and value not in allowed:
            violations.append(f"INVALID_ENUM_VALUE:{field}")

    for field in DATE_FIELDS.get(source_id, ()):
        value = payload.get(field)
        if not is_missing(value) and not valid_iso_date(value):
            violations.append(f"INVALID_DATE_FORMAT:{field}")
    for field in OPTIONAL_DATE_FIELDS.get(source_id, ()):
        value = payload.get(field)
        if not is_missing(value) and not valid_iso_date(value):
            violations.append(f"INVALID_DATE_FORMAT:{field}")
    for field in TIMESTAMP_FIELDS.get(source_id, ()):
        value = payload.get(field)
        if not is_missing(value) and not valid_timestamp(value):
            violations.append(f"INVALID_TIMESTAMP_FORMAT:{field}")
    if not is_missing(payload.get("event_timestamp")) and not valid_timestamp(payload.get("event_timestamp")):
        violations.append("INVALID_TIMESTAMP_FORMAT:event_timestamp")

    # Source-specific type and cross-field rules.
    if source_id == "DS01":
        if payload.get("scenario_type") == "PROMOTION":
            cur, tgt = payload.get("current_role_id"), payload.get("target_role_id")
            if not is_missing(cur) and cur == tgt:
                violations.append("PROMOTION_CURRENT_EQUALS_TARGET")
    elif source_id == "DS03":
        start, end = payload.get("effective_from"), payload.get("effective_to")
        if valid_iso_date(start) and valid_iso_date(end) and str(end)[:10] < str(start)[:10]:
            violations.append("INVALID_JD_EFFECTIVE_RANGE")
    elif source_id == "DS07":
        nominated = payload.get("promotion_nominated")
        if nominated is not None and not (isinstance(nominated, bool) or nominated in (0, 1)):
            violations.append("INVALID_FIELD_TYPE:promotion_nominated")
    elif source_id == "DS13":
        if "estimated_hours" in payload and not is_missing(payload.get("estimated_hours")):
            hours = _as_number(payload.get("estimated_hours"))
            if hours is None or not 0 < hours <= 200:
                violations.append("INVALID_ESTIMATED_HOURS")
    elif source_id == "DS17":
        for field in ("pre_score", "post_score"):
            if not is_missing(payload.get(field)):
                score = _as_number(payload.get(field))
                if score is None or not 0 <= score <= 100:
                    violations.append(f"INVALID_ASSESSMENT_SCORE:{field}")
        passed = payload.get("passed")
        if not is_missing(passed) and not (isinstance(passed, bool) or passed in (0, 1)):
            violations.append("INVALID_FIELD_TYPE:passed")
    elif source_id in ("DS12",):
        for field in ("current_stack", "target_stack"):
            value = payload.get(field)
            if not is_missing(value) and not isinstance(value, (list, str)):
                violations.append(f"INVALID_FIELD_TYPE:{field}")
    elif source_id in ("DS02", "DS06", "DS10", "DS11", "DS24", "DS25", "DS26", "DS27"):
        if not is_missing(payload.get("raw_content")) and not isinstance(payload.get("raw_content"), str):
            violations.append("INVALID_FIELD_TYPE:raw_content")
    return violations


def duplicate_identifiers(records: Iterable[tuple[str, Dict[str, Any]]]) -> dict[str, dict[str, set[str]]]:
    """
    Batch-level duplicate detection. ``records`` yields (source_id, payload).
    Returns {source_id: {key_label: {duplicated key values}}}.
    """
    keys: dict[str, tuple[tuple[str, ...], ...]] = {
        "DS01": (("employee_id",),), "DS03": (("jd_id", "jd_version"),), "DS04": (("matrix_id",),),
        "DS09": (("delivery_id",),), "DS13": (("module_id",),), "DS16": (("sme_id",),),
        "DS17": (("assessment_id",),), "DS12": (("stack_assignment_id",),),
    }
    seen: dict[tuple[str, str, str], int] = {}
    for source_id, payload in records:
        if not isinstance(payload, dict):
            continue
        spec = keys.get(source_id, ()) + (("record_id",),)
        for cols in spec:
            if any(is_missing(payload.get(c)) for c in cols):
                continue
            label = "+".join(cols)
            value = "|".join(str(payload.get(c)) for c in cols)
            seen[(source_id, label, value)] = seen.get((source_id, label, value), 0) + 1
    result: dict[str, dict[str, set[str]]] = {}
    for (source_id, label, value), count in seen.items():
        if count > 1:
            result.setdefault(source_id, {}).setdefault(label, set()).add(value)
    return result
