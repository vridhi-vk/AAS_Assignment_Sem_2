"""Shared constants (LLD sections 03, 09, 10)."""

from datetime import timedelta, timezone

SCHEMA_VERSION = "0.1.0"
RULE_VERSION = "1.0"

# India observes no DST, so a fixed offset is equivalent to Asia/Kolkata.
IST = timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")

SCENARIO_TYPES = ("onboarding", "promotion", "poc_shift")
PRIORITY_RANK = {"critical": 0, "high": 1, "normal": 2}
EVENT_TYPES = (
    "workload_change",
    "leave",
    "shift_change",
    "deadline_change",
    "availability_change",
)

APPROVAL_STATUSES = (
    "draft",
    "under_review",
    "approved",
    "active",
    "completed",
    "superseded",
)
REVISION_STATUSES = ("pending_review", "active", "deferred", "infeasible")

WORKING_DAYS_PER_WEEK = 5
SCHEDULE_HORIZON_DAYS = 366
EVALUATION_SEARCH_DAYS = 60
EPSILON = 1e-9

# Warning code prefixes. Schedule warnings are regenerated on every recalculation.
SCHEDULE_WARNING_PREFIX = "SCHEDULE_"
RUBRIC_WARNING_PREFIXES = ("RUBRIC_", "NO_AUTHORISED_REVIEWER")
