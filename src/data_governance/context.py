"""
Builds the batch-level validation context consumed by ``Member3QualityGate``.

This is the single source of truth for context construction: the ingestion pipeline and the
quarantine-recovery service both call ``build_validation_context`` so a recovered record is
revalidated under exactly the same rules as the original run.
"""
from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any, Dict, Iterable, Mapping, Optional

from src.data_governance.feedback_conflicts import detect_feedback_conflicts
from src.data_governance.schema_rules import duplicate_identifiers
from src.data_governance.versioning import JDVersionRegistry, RubricRegistry
from src.data_ingestion.storage.validation_contract import BronzeRecord

CRITICAL_PROFILE_FIELDS = (
    "employee_id", "display_name", "scenario_type", "current_role",
    "target_role", "existing_skills", "department", "shift_pattern",
    "event_timestamp",
)


def _quarantined_employee_ids(records: list[BronzeRecord]) -> set[str]:
    """Entity-level isolation derived from profile content, never from a fixture employee ID."""
    quarantined: set[str] = set()
    for profile in records:
        if profile.source_id != "DS01" or not isinstance(profile.payload, dict):
            continue
        payload = profile.payload
        employee_id = payload.get("employee_id") or profile.employee_id
        missing_critical = any(
            payload.get(field) is None
            or (isinstance(payload.get(field), str) and not payload.get(field).strip())
            for field in CRITICAL_PROFILE_FIELDS
        )
        hours = payload.get("weekly_learning_hours")
        invalid_hours = isinstance(hours, bool)
        try:
            numeric_hours = float(hours)
            invalid_hours = invalid_hours or not math.isfinite(numeric_hours) or not 0 <= numeric_hours <= 168
        except (TypeError, ValueError, OverflowError):
            invalid_hours = True
        if employee_id and (missing_critical or invalid_hours):
            quarantined.add(str(employee_id))
    return quarantined


def build_validation_context(
    records: Iterable[BronzeRecord],
    *,
    rubric_registry: Optional[RubricRegistry] = None,
    rubric_registry_required: bool = False,
    source_completeness: Optional[Mapping[str, Any]] = None,
    as_of: Optional[date] = None,
) -> Dict[str, Any]:
    records = list(records)
    ds03_payloads = [
        r.payload for r in records
        if r.source_id == "DS03" and isinstance(r.payload, dict)
    ]
    jd_registry = JDVersionRegistry.from_payloads(ds03_payloads)
    # Legacy key retained for backward compatibility with existing gate tests/consumers.
    active_jd_versions = {
        (p.get("jd_id"), p.get("jd_version"))
        for p in ds03_payloads
        if p.get("is_active", True) and p.get("jd_id") and p.get("jd_version")
    }

    module_catalogue_available = any(r.source_id == "DS13" for r in records)
    module_ids = {
        r.payload.get("module_id") for r in records
        if r.source_id == "DS13" and isinstance(r.payload, dict) and r.payload.get("module_id")
    }
    rubric_id_counts: Dict[str, int] = {}
    for r in records:
        if r.source_id == "DS15" and isinstance(r.payload, dict) and r.payload.get("rubric_id"):
            rid = r.payload["rubric_id"]
            rubric_id_counts[rid] = rubric_id_counts.get(rid, 0) + 1

    # PoC / assignment identifiers a POC_SHIFT profile may point at: DS11 brief doc ids and DS12 assignment ids.
    poc_assignment_ids = {
        str(r.payload.get("doc_id") or r.record_id) for r in records
        if r.source_id == "DS11" and isinstance(r.payload, dict)
    } | {
        str(r.payload.get("stack_assignment_id")) for r in records
        if r.source_id == "DS12" and isinstance(r.payload, dict) and r.payload.get("stack_assignment_id")
    }

    context: Dict[str, Any] = {
        "poc_assignment_ids": poc_assignment_ids,
        "poc_assignment_ids_available": any(r.source_id in ("DS11", "DS12") for r in records),
        "active_jd_versions": active_jd_versions,
        "jd_registry": jd_registry,
        "module_ids": module_ids,
        "module_catalogue_available": module_catalogue_available,
        "rubric_id_counts": rubric_id_counts,
        "rubric_registry": rubric_registry,
        "rubric_registry_required": rubric_registry_required,
        "enforce_silver_contract": True,
        "quarantined_employee_ids": _quarantined_employee_ids(records),
        "duplicate_identifiers": duplicate_identifiers((r.source_id, r.payload) for r in records),
        "feedback_conflicts": detect_feedback_conflicts(records),
        "source_completeness": dict(source_completeness) if source_completeness else None,
        # Used only to mask each owner's own name in free text; never logged.
        "employee_names": {
            str(r.payload["employee_id"]): r.payload["display_name"]
            for r in records
            if r.source_id == "DS01" and isinstance(r.payload, dict)
            and r.payload.get("employee_id") and isinstance(r.payload.get("display_name"), str)
        },
    }
    if as_of is not None:
        context["as_of"] = as_of
    return context


def completeness_inputs(
    records: Iterable[BronzeRecord],
) -> tuple[Dict[str, int], Dict[str, Optional[str]]]:
    """Per-source record counts and newest event_timestamp, used for completeness/freshness."""
    counts: Dict[str, int] = {}
    latest: Dict[str, Optional[str]] = {}
    for r in records:
        counts[r.source_id] = counts.get(r.source_id, 0) + 1
        ts = str(r.event_timestamp)
        try:
            datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            continue
        if latest.get(r.source_id) is None or ts > str(latest[r.source_id]):
            latest[r.source_id] = ts
    return counts, latest
