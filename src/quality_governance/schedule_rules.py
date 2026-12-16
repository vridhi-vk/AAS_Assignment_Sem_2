"""
Schedule / availability validation and feed-state semantics.

Key rule: a missing, failed or empty schedule feed is NEVER interpreted as
"zero availability" nor as "unrestricted availability". Valid zero availability
(e.g. approved leave, explicit 0.0 hours) is a distinct, explicit state.
"""
from __future__ import annotations

import math
from datetime import date
from typing import Any, Dict, Iterable, Mapping, Optional

from src.quality_governance.schema_rules import is_missing, valid_iso_date

SCHEDULE_SOURCES = ("DS18", "DS19", "DS20", "DS21", "DS22", "DS23")
MAX_WEEKLY_HOURS = 168.0
IMPLAUSIBLE_LEARNING_HOURS = 60.0
MAX_PERIOD_DAYS = 366

# Feed-level and employee-level availability states.
AVAILABLE = "AVAILABLE"
VALID_ZERO_AVAILABILITY = "VALID_ZERO_AVAILABILITY"
FEED_MISSING = "FEED_MISSING"
FEED_FAILED = "FEED_FAILED"
FEED_EMPTY = "FEED_EMPTY"
NO_RECORD_FOR_EMPLOYEE = "NO_RECORD_FOR_EMPLOYEE"
INVALID_RECORD = "INVALID_RECORD"


def validate_schedule_record(source_id: str, payload: Dict[str, Any]) -> tuple[list[str], list[str]]:
    """
    Validate a DS18-DS23 record. Returns (blocking_violations, review_warnings).
    Existing DS18/DS19 violation codes are preserved.
    """
    blocking: list[str] = []
    review: list[str] = []
    start, end = payload.get("start_date"), payload.get("end_date")
    if not valid_iso_date(start) or not valid_iso_date(end):
        blocking.append("INVALID_SCHEDULE_DATE")
    elif end < start:
        blocking.append("SCHEDULE_END_BEFORE_START")
    elif (date.fromisoformat(end[:10]) - date.fromisoformat(start[:10])).days > MAX_PERIOD_DAYS:
        blocking.append("SCHEDULE_PERIOD_TOO_LONG")

    try:
        raw_hours = payload.get("weekly_available_hours")
        if isinstance(raw_hours, bool):
            raise ValueError("boolean is not an hours value")
        hours = float(raw_hours)
        if not math.isfinite(hours) or not 0 <= hours <= MAX_WEEKLY_HOURS:
            blocking.append("INVALID_AVAILABLE_HOURS")
        else:
            if payload.get("event_type") == "APPROVED_LEAVE" and hours != 0:
                blocking.append("APPROVED_LEAVE_HAS_NONZERO_CAPACITY")
            if hours > IMPLAUSIBLE_LEARNING_HOURS:
                review.append("REVIEW_REQUIRED:IMPLAUSIBLE_WEEKLY_AVAILABLE_HOURS")
    except (TypeError, ValueError, OverflowError):
        blocking.append("INVALID_AVAILABLE_HOURS")
    return blocking, review


def validate_learning_hours(value: Any) -> tuple[list[str], list[str]]:
    """Validate DS01 weekly_learning_hours. Returns (blocking, review) using the original codes."""
    if value is None or is_missing(value):
        return ["MISSING_WEEKLY_LEARNING_CAPACITY"], []
    try:
        if isinstance(value, bool):
            raise ValueError("boolean is not a learning-hour value")
        hours = float(value)
    except (TypeError, ValueError, OverflowError):
        return ["NON_NUMERIC_WEEKLY_LEARNING_CAPACITY"], []
    if not math.isfinite(hours) or hours < 0 or hours > MAX_WEEKLY_HOURS:
        return ["INVALID_WEEKLY_LEARNING_CAPACITY"], []
    if hours > IMPLAUSIBLE_LEARNING_HOURS:
        return [], ["REVIEW_REQUIRED:IMPLAUSIBLE_WEEKLY_LEARNING_HOURS"]
    return [], []


def classify_schedule_state(
    employee_id: str,
    schedule_records: Iterable[Mapping[str, Any]],
    feed_status: Optional[str],
) -> dict[str, Any]:
    """
    Resolve an employee's availability state without guessing.

    ``feed_status`` is the source-completeness status of the schedule feed
    (PRESENT / EMPTY / INGESTION_FAILED / NOT_REGISTERED / STALE / None).
    ``schedule_records`` are validated records for the feed (already past the gate).
    """
    if feed_status == "NOT_REGISTERED" or feed_status is None:
        return {"state": FEED_MISSING, "weekly_available_hours": None, "usable": False}
    if feed_status == "INGESTION_FAILED":
        return {"state": FEED_FAILED, "weekly_available_hours": None, "usable": False}
    if feed_status == "EMPTY":
        return {"state": FEED_EMPTY, "weekly_available_hours": None, "usable": False}

    own = [r for r in schedule_records if str(r.get("employee_id")) == str(employee_id)]
    if not own:
        return {"state": NO_RECORD_FOR_EMPLOYEE, "weekly_available_hours": None, "usable": False}
    hours: list[float] = []
    for record in own:
        try:
            hours.append(float(record.get("weekly_available_hours")))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return {"state": INVALID_RECORD, "weekly_available_hours": None, "usable": False}
    minimum = min(hours)
    if minimum < 0 or not math.isfinite(minimum):
        return {"state": INVALID_RECORD, "weekly_available_hours": None, "usable": False}
    if all(h == 0 for h in hours):
        return {"state": VALID_ZERO_AVAILABILITY, "weekly_available_hours": 0.0, "usable": True,
                "stale": feed_status == "STALE"}
    return {"state": AVAILABLE, "weekly_available_hours": minimum, "usable": True,
            "stale": feed_status == "STALE"}
