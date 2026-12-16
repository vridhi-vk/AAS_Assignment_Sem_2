"""Event-driven schedule recalculation flow (LLD 10 processing rules).

validate -> deduplicate -> locate active plan -> capacity update -> reschedule ->
atomically persist revision, diff and event outcome.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

from src.plan_engine.common.constants import EVENT_TYPES
from src.plan_engine.common.contracts import Reviewer, ScheduleEvent, ScheduleRevision, to_dict
from src.plan_engine.scheduling.scheduler import (
    apply_event_to_availability,
    parse_timestamp,
    recalculate_schedule,
)
from src.plan_engine.scheduling.state_store import PlanStateStore


@dataclass
class EventOutcome:
    event_id: str
    status: str  # processed | duplicate | conflict | rejected | deferred | stale | failed
    revision: Optional[ScheduleRevision] = None
    errors: list[str] = field(default_factory=list)
    latency_ms: float = 0.0
    retryable: bool = False  # only technical failures may be retried


def _payload_hash(event: ScheduleEvent) -> str:
    return hashlib.sha256(json.dumps(to_dict(event), sort_keys=True).encode()).hexdigest()


def validate_event(event: ScheduleEvent) -> list[str]:
    """Return sanitised error codes; an empty list means the event is valid."""
    errors: list[str] = []
    for name in (
        "event_id",
        "employee_id",
        "event_type",
        "event_timestamp",
        "effective_from",
        "reason_code",
        "source_record_id",
    ):
        if not getattr(event, name, None):
            errors.append(f"EVENT_MISSING_FIELD:{name}")
    if errors:
        return errors

    if event.event_type not in EVENT_TYPES:
        errors.append("EVENT_INVALID_TYPE")

    try:
        parse_timestamp(event.event_timestamp)
    except ValueError:
        errors.append("EVENT_INVALID_TIMESTAMP")

    start = end = None
    try:
        start = date.fromisoformat(event.effective_from)
        if event.effective_to:
            end = date.fromisoformat(event.effective_to)
    except ValueError:
        errors.append("EVENT_INVALID_DATE")
    if start and end and end < start:
        errors.append("EVENT_INVALID_RANGE")

    hours = event.weekly_available_learning_hours
    needs_hours = event.event_type in ("workload_change", "shift_change", "availability_change")
    if hours is None and needs_hours:
        errors.append("EVENT_MISSING_HOURS")
    if hours is not None and (not isinstance(hours, (int, float)) or hours < 0):
        errors.append("EVENT_INVALID_HOURS")

    if event.event_type == "deadline_change":
        try:
            date.fromisoformat(event.revised_deadline or "")
        except ValueError:
            errors.append("EVENT_MISSING_REVISED_DEADLINE")
    if event.event_type == "leave":
        if not event.leave_windows:
            errors.append("EVENT_MISSING_LEAVE_WINDOWS")
        else:
            try:
                if any(
                    parse_timestamp(w.end_at) <= parse_timestamp(w.start_at)
                    for w in event.leave_windows
                ):
                    errors.append("EVENT_INVALID_LEAVE_WINDOW")
            except ValueError:
                errors.append("EVENT_INVALID_LEAVE_WINDOW")
    return errors


class ScheduleEventProcessor:
    def __init__(self, store: PlanStateStore, reviewers: Optional[list[Reviewer]] = None) -> None:
        self._store = store
        self._reviewers = reviewers or []

    def process(self, event: ScheduleEvent) -> EventOutcome:
        started = time.perf_counter()
        outcome = self._process(event)
        outcome.latency_ms = (time.perf_counter() - started) * 1000
        return outcome

    def _process(self, event: ScheduleEvent) -> EventOutcome:
        event_id = event.event_id
        digest = _payload_hash(event)

        existing = self._store.get_event_outcome(event_id) if event_id else None
        if existing is not None:
            if existing["payload_hash"] != digest:
                return EventOutcome(event_id, "conflict", errors=["EVENT_ID_PAYLOAD_CONFLICT"])
            return EventOutcome(
                event_id,
                "duplicate",
                revision=self._store.get_revision_for_event(event_id),
                errors=existing["errors"],
            )

        errors = validate_event(event)
        if errors:
            if event_id:
                self._record(event, digest, "rejected", errors)
            return EventOutcome(event_id or "", "rejected", errors=errors)

        plan = self._store.get_active_plan(event.employee_id)
        if plan is None:
            self._record(event, digest, "deferred", ["NO_ACTIVE_PLAN"])
            return EventOutcome(event_id, "deferred", errors=["NO_ACTIVE_PLAN"])

        availability = self._store.get_availability(event.employee_id)
        if availability is None:
            self._record(event, digest, "rejected", ["MISSING_AVAILABILITY"])
            return EventOutcome(event_id, "rejected", errors=["MISSING_AVAILABILITY"])

        latest = self._store.latest_event_timestamp(event.employee_id)
        if latest and parse_timestamp(event.event_timestamp) < parse_timestamp(latest):
            self._record(event, digest, "stale", ["STALE_EVENT_REVIEW_REQUIRED"])
            return EventOutcome(event_id, "stale", errors=["STALE_EVENT_REVIEW_REQUIRED"])

        try:
            current = self._store.get_current_schedule(plan)
            revision = recalculate_schedule(current, event, availability, self._reviewers)
            new_availability = apply_event_to_availability(availability, event)
            self._record(event, digest, "processed", [], revision, new_availability)
        except sqlite3.OperationalError as exc:
            return EventOutcome(event_id, "failed", errors=[type(exc).__name__], retryable=True)
        return EventOutcome(event_id, "processed", revision=revision)

    def _record(
        self,
        event: ScheduleEvent,
        digest: str,
        status: str,
        errors: list[str],
        revision: Optional[ScheduleRevision] = None,
        availability=None,
    ) -> None:
        self._store.record_event_outcome(
            event_id=event.event_id,
            employee_id=event.employee_id or None,
            payload_hash=digest,
            event_timestamp=event.event_timestamp or None,
            status=status,
            errors=errors,
            raw_event=to_dict(event),
            revision=revision,
            availability=availability,
        )
