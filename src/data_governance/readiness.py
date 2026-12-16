"""
Downstream readiness contract for Member 4 (features) and Member 5 (plans / schedules).

These helpers do NOT implement feature or planning logic. They give downstream members a stable,
documented way to refuse to proceed on invalid or incomplete data instead of silently using it.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional

from src.data_governance.schedule_rules import classify_schedule_state
from src.data_governance.source_completeness import unavailable_mandatory_feeds
from src.data_ingestion.storage.validation_contract import ValidationDecision

READY = "READY"
READY_WITH_FLAGS = "READY_WITH_FLAGS"
NOT_READY = "NOT_READY"


class EmployeeNotReady(RuntimeError):
    """Raised when plan generation / schedule recalculation is attempted on unready data."""


def is_feature_eligible(decision: ValidationDecision) -> bool:
    """Only PASS/WARN (scrubbed) records may reach feature engineering; QUARANTINE never does."""
    return decision.status in {"PASS", "WARN"}


def evaluate_employee_readiness(
    employee_id: str,
    *,
    quarantined_employee_ids: Iterable[str],
    completeness_report: Optional[Mapping[str, Any]],
    schedule_records: Iterable[Mapping[str, Any]],
    schedule_feed: str = "DS20",
    pending_review_employee_ids: Iterable[str] = (),
) -> dict[str, Any]:
    """Decide whether an employee's data may drive recommendations/schedules, and why not."""
    reasons: list[str] = []
    flags: list[str] = []
    if str(employee_id) in {str(e) for e in pending_review_employee_ids}:
        # A pending human review never auto-rejects the employee, but consumers must see it.
        flags.append("HUMAN_REVIEW_PENDING:FEEDBACK_CONFLICT")
    if str(employee_id) in {str(e) for e in quarantined_employee_ids}:
        reasons.append("EMPLOYEE_PROFILE_QUARANTINED")

    if not completeness_report:
        reasons.append("SOURCE_COMPLETENESS_UNAVAILABLE")
        feed_status = None
    else:
        blocking = completeness_report.get("blocking_sources", [])
        if blocking:
            reasons.append("MANDATORY_SOURCE_UNAVAILABLE:" + ",".join(blocking))
        feed_status = completeness_report.get("sources", {}).get(schedule_feed, {}).get("status")
        for feed in completeness_report.get("degraded_sources", []):
            flags.append(f"SOURCE_{completeness_report['sources'][feed]['status']}:{feed}")
        unavailable_schedule = unavailable_mandatory_feeds(completeness_report, ("DS18", "DS19", "DS20"))
        if unavailable_schedule and not blocking:
            reasons.append("MANDATORY_SOURCE_UNAVAILABLE:" + ",".join(unavailable_schedule))

    schedule = classify_schedule_state(employee_id, schedule_records, feed_status)
    if not schedule["usable"]:
        reasons.append(f"SCHEDULE_{schedule['state']}")
    elif schedule.get("stale"):
        flags.append("SCHEDULE_STALE")

    status = NOT_READY if reasons else (READY_WITH_FLAGS if flags else READY)
    return {"employee_id": employee_id, "status": status, "ready": status != NOT_READY,
            "reasons": reasons, "flags": flags, "schedule": schedule}


def assert_employee_ready(readiness: Mapping[str, Any]) -> None:
    if not readiness.get("ready"):
        raise EmployeeNotReady("Employee data not ready: " + ", ".join(readiness.get("reasons", [])))
