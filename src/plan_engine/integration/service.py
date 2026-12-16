"""Member 5 application service: real Silver data in, plans and schedule revisions out.

Flow (humans approve, the system never does):
  create_draft_plan     Silver (via RBAC) -> features/clean bundle -> draft plan + criteria + schedule
                        -> ledger + Member 2 OLTP (status DRAFT_PENDING_APPROVAL)
  submit_for_review / activate_plan   human approval gates, mirrored to Member 2
  process_event         validate, dedupe, order-check, recalculate (<= 5 s target); the revision waits for a human
  approve_revision      human approves; only then are the new dates written to Member 2 and the event marked APPLIED
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Optional

from src.plan_engine.common.constants import WORKING_DAYS_PER_WEEK
from src.plan_engine.common.contracts import Plan, Reviewer, ScheduleEvent, ScheduleRevision, from_dict
from src.plan_engine.integration.operational_sink import OperationalSink
from src.plan_engine.integration.silver_adapter import (
    PlanningInputs,
    PlanningNotApplicable,
    SilverPlanningAdapter,
)
from src.plan_engine.learning_plan import build_draft_plan
from src.data_governance.secure_access import Identity, SecureDataAccessService
from src.feature_engineering import GovernedFeatureAccess
from src.plan_engine.scheduling.event_processor import EventOutcome, ScheduleEventProcessor
from src.plan_engine.scheduling.scheduler import daily_capacity
from src.plan_engine.scheduling.state_store import PlanStateStore

# Outcomes mirrored to Member 2 and the M2 status they are stored with. Duplicates, conflicts and technical
# failures are deliberately not mirrored: re-writing would clobber the original row (INSERT OR REPLACE).
_MIRROR_STATUS = {"processed": "RECEIVED", "deferred": "RECEIVED", "stale": "RECEIVED", "rejected": "REJECTED"}


@dataclass
class DraftResult:
    plan: Plan
    inputs: PlanningInputs
    created: bool  # False when the same plan already existed (idempotent re-run)


class LearningPlanService:
    def __init__(
        self,
        access: SecureDataAccessService,
        oltp: Any,  # Member 2 ``OLTPOperationalStore`` (write API only)
        identity: Identity,
        feature_access: GovernedFeatureAccess,
        state: Optional[PlanStateStore] = None,
    ) -> None:
        self._adapter = SilverPlanningAdapter(access, identity, feature_access)
        self._sink = OperationalSink(oltp)
        self._actor_id = getattr(identity, "actor_id", "")
        self.state = state or PlanStateStore()
        self._reviewers: dict[str, list[Reviewer]] = {}

    # ------------------------------------------------------------------ plans
    def create_draft_plan(self, employee_id: str, as_of: datetime) -> DraftResult:
        """Raises ``PlanningNotApplicable`` (stable reason code) when the employee must not get a plan."""
        inputs = self._adapter.build(employee_id, as_of)
        plan = build_draft_plan(inputs.features, inputs.clean)
        self._reviewers[employee_id] = inputs.clean.reviewers
        existing = self.state.get_plan(plan.plan_id, plan.plan_version)
        if existing is not None:
            return DraftResult(existing, inputs, created=False)
        self.state.save_plan(plan)
        self.state.save_availability(inputs.clean.availability)
        self._sink.publish_plan(
            plan,
            target_role_or_poc=inputs.target_role_or_poc,
            weekly_bandwidth_hours=inputs.clean.availability.weekly_available_learning_hours,
            dataset_version=inputs.clean.dataset_version,
            rubric_roles=inputs.rubric_roles,
            feature_version=inputs.feature_version,
            created_by=self._actor_id,
        )
        return DraftResult(plan, inputs, created=True)

    def submit_for_review(self, plan: Plan, actor: str, reason: str) -> None:
        self._require_status(plan, "draft")
        self.state.set_approval(plan.plan_id, plan.plan_version, "under_review", actor, reason)
        plan.approval_status = "under_review"

    def activate_plan(self, plan: Plan, approver_id: str, reason: str) -> None:
        """Human approval. Only a plan that is under review can be activated."""
        if not approver_id or not approver_id.strip():
            raise ValueError("A named human approver is required")
        self._require_status(plan, "under_review")
        self.state.set_approval(plan.plan_id, plan.plan_version, "active", approver_id, reason)
        plan.approval_status = "active"
        self._sink.sync_approval(plan, approver_id)

    def _require_status(self, plan: Plan, expected: str) -> None:
        stored = self.state.get_plan(plan.plan_id, plan.plan_version)
        if stored is None or stored.approval_status != expected:
            raise ValueError(f"Plan must be '{expected}' for this action")

    # ------------------------------------------------------------------ events
    def pending_events(self, employee_id: str, as_of: datetime) -> list[ScheduleEvent]:
        """Schedule signals in Silver that are newer than ``as_of`` (candidate live events)."""
        return self._adapter.build(employee_id, as_of).pending_events

    def process_event(self, event: ScheduleEvent) -> EventOutcome:
        before = self.state.get_availability(event.employee_id) if event.employee_id else None
        outcome = ScheduleEventProcessor(self.state, self._reviewers_for(event.employee_id)).process(event)
        status = _MIRROR_STATUS.get(outcome.status)
        if status is not None:
            self._sink.record_event(event, self._weekly_hours_on(before, event.effective_from), status)
        return outcome

    def approve_revision(self, event_id: str, actor: str, reason: str) -> ScheduleRevision:
        if not actor or not actor.strip():
            raise ValueError("A named human approver is required")
        revision = self.state.approve_revision(event_id, actor, reason)
        availability = self.state.get_availability(self._employee_of(event_id))
        baseline = availability.weekly_available_learning_hours if availability else 0.0
        self._sink.apply_revision(revision, baseline)
        return revision

    # ------------------------------------------------------------------ helpers
    def _employee_of(self, event_id: str) -> str:
        raw = self.state.get_raw_event(event_id)
        if raw is None:
            raise KeyError(f"Unknown event {event_id}")
        return from_dict(ScheduleEvent, raw).employee_id

    def _reviewers_for(self, employee_id: str) -> list[Reviewer]:
        if employee_id and employee_id not in self._reviewers:
            self._reviewers[employee_id] = self._adapter.reviewers_for(employee_id)
        return self._reviewers.get(employee_id, [])

    @staticmethod
    def _weekly_hours_on(availability, day_iso: str) -> float:
        """Weekly hours in effect on the first working day on/after ``day_iso`` (leave ignored)."""
        if availability is None:
            return 0.0
        try:
            day = date.fromisoformat(day_iso)
        except (TypeError, ValueError):
            return availability.weekly_available_learning_hours
        while day.weekday() >= 5:
            day += timedelta(days=1)
        no_leave = copy.deepcopy(availability)
        no_leave.leave_windows = []
        return round(daily_capacity(no_leave, day) * WORKING_DAYS_PER_WEEK, 6)
