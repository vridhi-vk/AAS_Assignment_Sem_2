"""Prerequisite-aware scheduling and event-driven recalculation (LLD 09-10).

Capacity model
--------------
* Weekly net learning hours are spread evenly over Mon-Fri.
* Approved leave days have zero capacity (no study during leave).
* A schedule event supplies *revised* weekly capacity for its effective window;
  when it ends the previously applicable capacity resumes.
* Modules are studied sequentially in plan order, so a module never starts
  before its prerequisites have finished. Evaluation checkpoints are placed on
  the module end date, moved forward to the next day when both the learner and
  the designated reviewer are available.
"""

from __future__ import annotations

import copy
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from src.plan_engine.common.constants import (
    EPSILON,
    EVALUATION_SEARCH_DAYS,
    IST,
    SCHEDULE_HORIZON_DAYS,
    SCHEDULE_WARNING_PREFIX,
    WORKING_DAYS_PER_WEEK,
)
from src.plan_engine.common.contracts import (
    Availability,
    CapacityOverride,
    Plan,
    PlanModule,
    Reviewer,
    ScheduleEvent,
    ScheduleRevision,
    TimelineDiffEntry,
    TimeWindow,
)

_NAMESPACE = uuid.UUID("6f1d3b6e-5a7e-4a52-9c0e-3c1f5d2a9b10")


# --------------------------------------------------------------------------- #
# Date helpers
# --------------------------------------------------------------------------- #
def parse_timestamp(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:  # LLD requires timezone-aware values; treat naive as UTC
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def ist_date(timestamp: str) -> date:
    return parse_timestamp(timestamp).astimezone(IST).date()


def _day_overlaps(window: TimeWindow, day: date) -> bool:
    day_start = datetime(day.year, day.month, day.day, tzinfo=IST)
    day_end = day_start + timedelta(days=1)
    return parse_timestamp(window.start_at) < day_end and parse_timestamp(window.end_at) > day_start


def _next_working_day(day: date) -> date:
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def first_working_day_after(timestamp: str) -> date:
    return _next_working_day(ist_date(timestamp) + timedelta(days=1))


# --------------------------------------------------------------------------- #
# Capacity
# --------------------------------------------------------------------------- #
def on_leave(availability: Availability, day: date) -> bool:
    return any(_day_overlaps(w, day) for w in availability.leave_windows)


def daily_capacity(availability: Availability, day: date) -> float:
    """Net learning hours available on ``day``."""
    if day.weekday() >= 5:
        return 0.0
    if day < date.fromisoformat(availability.effective_from):
        return 0.0
    if availability.effective_to and day > date.fromisoformat(availability.effective_to):
        return 0.0
    if on_leave(availability, day):
        return 0.0
    weekly = availability.weekly_available_learning_hours
    for override in availability.capacity_overrides:  # sorted by event_timestamp
        if override.weekly_hours is None:
            continue
        if day < date.fromisoformat(override.effective_from):
            continue
        if override.effective_to and day > date.fromisoformat(override.effective_to):
            continue
        weekly = override.weekly_hours
    return weekly / WORKING_DAYS_PER_WEEK


def apply_event_to_availability(availability: Availability, event: ScheduleEvent) -> Availability:
    """Capacity update step: return a new Availability reflecting ``event``."""
    updated = copy.deepcopy(availability)

    if event.weekly_available_learning_hours is not None and event.event_type != "deadline_change":
        updated.capacity_overrides = [
            o for o in updated.capacity_overrides if o.event_id != event.event_id
        ]
        updated.capacity_overrides.append(
            CapacityOverride(
                event_id=event.event_id,
                event_timestamp=event.event_timestamp,
                effective_from=event.effective_from,
                effective_to=event.effective_to,
                weekly_hours=event.weekly_available_learning_hours,
            )
        )
        updated.capacity_overrides.sort(key=lambda o: (parse_timestamp(o.event_timestamp), o.event_id))

    known = {(w.start_at, w.end_at) for w in updated.leave_windows}
    for window in event.leave_windows:
        if (window.start_at, window.end_at) not in known:
            updated.leave_windows.append(copy.deepcopy(window))
    return updated


# --------------------------------------------------------------------------- #
# Evaluation checkpoint placement
# --------------------------------------------------------------------------- #
def _reviewer_available(reviewer: Optional[Reviewer], day: date) -> bool:
    if reviewer is None or not reviewer.available_windows:
        return True
    return any(_day_overlaps(w, day) for w in reviewer.available_windows)


def _evaluation_date(
    end: date, reviewer: Optional[Reviewer], availability: Availability
) -> Optional[date]:
    day = end
    for _ in range(EVALUATION_SEARCH_DAYS):
        if (
            day.weekday() < 5
            and not on_leave(availability, day)
            and _reviewer_available(reviewer, day)
        ):
            return day
        day += timedelta(days=1)
    return None


# --------------------------------------------------------------------------- #
# Core allocation
# --------------------------------------------------------------------------- #
def _schedule_modules(
    plan: Plan,
    availability: Availability,
    reviewers: Optional[list[Reviewer]],
    start: date,
) -> list[str]:
    """Assign dates to every non-completed module in ``plan`` (in place).

    Completed modules keep their existing dates. Returns schedule warnings.
    """
    reviewer_by_id = {r.reviewer_id: r for r in reviewers or []}
    warnings: list[str] = []
    horizon_end = start + timedelta(days=SCHEDULE_HORIZON_DAYS)

    day = _next_working_day(start)
    used_today = 0.0
    exhausted = False

    for module in sorted(plan.modules, key=lambda m: m.order):
        if module.completion_status == "completed":
            continue
        remaining = module.duration_hours - module.hours_completed
        first_day: Optional[date] = None
        last_day: Optional[date] = None

        while remaining > EPSILON and not exhausted:
            if day > horizon_end:
                exhausted = True
                break
            free = daily_capacity(availability, day) - used_today
            if free <= EPSILON:
                day += timedelta(days=1)
                used_today = 0.0
                continue
            if first_day is None:
                first_day = day
            take = min(free, remaining)
            remaining -= take
            used_today += take
            last_day = day

        if remaining > EPSILON:  # no capacity left within the planning horizon
            module.planned_end = None
            module.evaluation_date = None
            if module.completion_status == "pending":
                module.planned_start = None
            warnings.append(f"{SCHEDULE_WARNING_PREFIX}NO_CAPACITY:{module.module_id}")
            continue

        if module.completion_status == "pending" or module.planned_start is None:
            module.planned_start = (first_day or last_day or day).isoformat()
        module.planned_end = (last_day or day).isoformat()

        reviewer = reviewer_by_id.get(module.rubric.reviewer_id) if module.rubric else None
        evaluation = _evaluation_date(last_day or day, reviewer, availability)
        module.evaluation_date = evaluation.isoformat() if evaluation else None
        if evaluation is None:
            warnings.append(f"{SCHEDULE_WARNING_PREFIX}NO_EVALUATION_SLOT:{module.module_id}")

    if plan.target_deadline:
        deadline = date.fromisoformat(plan.target_deadline)
        late = [
            m.module_id
            for m in plan.modules
            if (m.evaluation_date or m.planned_end)
            and date.fromisoformat(m.evaluation_date or m.planned_end) > deadline
        ]
        if late:
            warnings.append(
                f"{SCHEDULE_WARNING_PREFIX}DEADLINE_EXCEEDED:{plan.target_deadline}:{','.join(late)}"
            )
    return warnings


def _apply_schedule_state(plan: Plan, warnings: list[str]) -> None:
    kept = [w for w in plan.warnings if not w.startswith(SCHEDULE_WARNING_PREFIX)]
    plan.warnings = kept + warnings
    plan.feasible = not warnings


def check_prerequisite_compliance(plan: Plan) -> bool:
    """True when every scheduled module starts on/after all its prerequisites end."""
    by_id = {m.module_id: m for m in plan.modules}
    for module in plan.modules:
        for pre_id in module.prerequisite_module_ids:
            pre = by_id.get(pre_id)
            if pre is None:
                continue
            if module.planned_start and (pre.planned_end is None or pre.planned_end > module.planned_start):
                return False
    return True


# --------------------------------------------------------------------------- #
# Public interface
# --------------------------------------------------------------------------- #
def generate_schedule(
    plan: Plan,
    availability: Availability,
    reviewers: Optional[list[Reviewer]] = None,
) -> Plan:
    """Return a copy of ``plan`` with module dates and evaluation checkpoints."""
    scheduled = copy.deepcopy(plan)
    start = date.fromisoformat(scheduled.schedule_start) if scheduled.schedule_start else date.today()
    start = max(start, date.fromisoformat(availability.effective_from))
    warnings = _schedule_modules(scheduled, availability, reviewers, start)
    _apply_schedule_state(scheduled, warnings)
    return scheduled


def recalculate_schedule(
    plan: Plan,
    event: ScheduleEvent,
    availability: Availability,
    reviewers: Optional[list[Reviewer]] = None,
) -> ScheduleRevision:
    """Recalculate dates after a schedule event and return a versioned diff.

    Only capacity (and, for ``deadline_change``, the target deadline) changes.
    Completed modules, prerequisites, rubric thresholds and skill requirements
    are preserved. The input plan is not modified.
    """
    updated_availability = apply_event_to_availability(availability, event)

    revised = copy.deepcopy(plan)
    revised.schedule_version = plan.schedule_version + 1
    if event.event_type == "deadline_change" and event.revised_deadline:
        revised.target_deadline = event.revised_deadline

    anchor = ist_date(event.event_timestamp)
    if plan.schedule_start:
        anchor = max(anchor, date.fromisoformat(plan.schedule_start))
    warnings = _schedule_modules(revised, updated_availability, reviewers, anchor)
    _apply_schedule_state(revised, warnings)

    diff = _timeline_diff(plan, revised)
    lineage_id = "LIN-" + str(
        uuid.uuid5(_NAMESPACE, f"{plan.plan_id}:{revised.schedule_version}:{event.event_id}")
    )
    return ScheduleRevision(
        event_id=event.event_id,
        plan_id=plan.plan_id,
        plan_version=plan.plan_version,
        previous_schedule_version=plan.schedule_version,
        schedule_version=revised.schedule_version,
        status="pending_review" if revised.feasible else "infeasible",
        feasible=revised.feasible,
        warnings=[w for w in revised.warnings if w.startswith(SCHEDULE_WARNING_PREFIX)],
        timeline_diff=diff,
        lineage_id=lineage_id,
        revised_plan=revised,
    )


def _timeline_diff(old: Plan, new: Plan) -> list[TimelineDiffEntry]:
    old_by_id = {m.module_id: m for m in old.modules}
    diff: list[TimelineDiffEntry] = []
    for module in sorted(new.modules, key=lambda m: m.order):
        before = old_by_id.get(module.module_id)
        if before is None:
            continue
        if (before.planned_start, before.planned_end, before.evaluation_date) == (
            module.planned_start,
            module.planned_end,
            module.evaluation_date,
        ):
            continue
        diff.append(
            TimelineDiffEntry(
                module_id=module.module_id,
                old_start=before.planned_start,
                old_end=before.planned_end,
                new_start=module.planned_start,
                new_end=module.planned_end,
                old_evaluation=before.evaluation_date,
                new_evaluation=module.evaluation_date,
            )
        )
    return diff
