"""Mirrors Task 5 state changes into Member 2's operational store (the platform's system of record).

Uses only Member 2's public write APIs (``save_plan``, ``update_plan_approval``, ``save_schedule_event``,
``save_recalculated_timeline``). Reads of that store are sealed by Member 3's read boundary and are not needed:
the engine's own ledger (``PlanStateStore``) is the source for idempotency and ordering decisions.

Vocabulary mapping (Member 5 -> Member 2):
  approval_status  draft, under_review -> DRAFT_PENDING_APPROVAL | approved, active -> APPROVED_ACTIVE
                   completed -> COMPLETED | superseded -> PAUSED (closest M2 state)
  module status    pending -> NOT_STARTED | in_progress -> IN_PROGRESS | completed -> PASSED
  event status     accepted but not yet human-approved (also deferred, stale) -> RECEIVED
                   invalid -> REJECTED | revision approved -> APPLIED (via ``save_recalculated_timeline``)
  M2 ``plan_version`` carries the engine's *schedule* version: a new plan is saved as version 1 and every approved
  revision is applied as the next consecutive version (``save_recalculated_timeline`` enforces from == current).
  Earlier versions stay in M2's ``plan_version_snapshots`` and can be restored with ``restore_plan_version``.
M2's ``schedule_change_events.effective_end_date`` is NOT NULL, so open-ended events use ``OPEN_ENDED``.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
from typing import Any

from src.data_ingestion.storage.oltp_store import ScheduleEventConflict
from src.plan_engine.common.contracts import Plan, PlanModule, ScheduleEvent, ScheduleRevision

OPEN_ENDED = "9999-12-31"

PLAN_STATUS = {
    "draft": "DRAFT_PENDING_APPROVAL",
    "under_review": "DRAFT_PENDING_APPROVAL",
    "approved": "APPROVED_ACTIVE",
    "active": "APPROVED_ACTIVE",
    "completed": "COMPLETED",
    "superseded": "PAUSED",
}
ITEM_STATUS = {"pending": "NOT_STARTED", "in_progress": "IN_PROGRESS", "completed": "PASSED"}
EVENT_TYPE = {"leave": "APPROVED_LEAVE", "deadline_change": "POC_DEADLINE_SHIFT"}


def item_id(plan_id: str, module: PlanModule) -> str:
    return f"{plan_id}-M{module.order:02d}"


def _dates(module: PlanModule, fallback: str) -> tuple[str, str, str]:
    start = module.planned_start or fallback
    end = module.planned_end or start
    return start, end, module.evaluation_date or end


def _target_end(plan: Plan) -> str:
    ends = [m.planned_end for m in plan.modules if m.planned_end]
    return max(ends) if ends else (plan.target_deadline or plan.schedule_start or OPEN_ENDED)


class OperationalSink:
    def __init__(self, oltp: Any) -> None:
        """``oltp`` is Member 2's ``OLTPOperationalStore``; only its public write APIs are used."""
        self._oltp = oltp

    def publish_plan(
        self,
        plan: Plan,
        *,
        target_role_or_poc: str,
        weekly_bandwidth_hours: float,
        dataset_version: str,
        rubric_roles: dict[str, str],
        feature_version: str = "",
        created_by: str = "",
    ) -> None:
        fallback = plan.schedule_start or OPEN_ENDED
        items, criteria = [], []
        for module in sorted(plan.modules, key=lambda m: m.order):
            start, end, evaluation = _dates(module, fallback)
            pid = item_id(plan.plan_id, module)
            scheduled = module.planned_start is not None
            items.append(
                {
                    "plan_item_id": pid,
                    "module_id": module.module_id,
                    "sequence_order": module.order,
                    "prerequisites": list(module.prerequisite_module_ids),
                    "estimated_hours": module.duration_hours,
                    "scheduled_start_date": start,
                    "scheduled_end_date": end,
                    "evaluation_checkpoint_date": evaluation,
                    "item_status": ITEM_STATUS.get(module.completion_status, "NOT_STARTED")
                    if scheduled
                    else "DEFERRED",
                }
            )
            if module.rubric is not None:
                criteria.append(
                    {
                        "eval_criteria_id": f"EVAL-{pid}",
                        "plan_item_id": pid,
                        "rubric_id": module.rubric.rubric_id,
                        "practical_task_spec": f"{module.rubric.task}: {module.rubric.deliverable}",
                        "pass_threshold": module.rubric.pass_threshold,
                        "designated_reviewer_role": rubric_roles.get(module.rubric.rubric_id, "UNSPECIFIED"),
                        "designated_reviewer_id": module.rubric.reviewer_id,
                    }
                )
        self._oltp.save_plan(
            {
                "plan_id": plan.plan_id,
                "employee_id": plan.employee_id,
                "track": plan.scenario_type.upper(),
                "target_role_or_poc": target_role_or_poc,
                "plan_version": plan.schedule_version,
                "feature_id": plan.feature_id,
                "feature_version": feature_version or None,
                "rule_version": plan.rule_version,
                "lineage_id": plan.lineage_id,
                "created_by": created_by or None,
                "status": PLAN_STATUS[plan.approval_status],
                "weekly_bandwidth_hours": weekly_bandwidth_hours,
                "total_estimated_hours": sum(m.duration_hours for m in plan.modules),
                "start_date": fallback,
                "target_end_date": _target_end(plan),
                "dataset_version": dataset_version,
            },
            items,
            criteria,
        )

    def sync_approval(self, plan: Plan, approver_id: str) -> None:
        """Mirror a human approval state. Draft states carry no approver and are written by ``publish_plan``."""
        self._oltp.update_plan_approval(plan.plan_id, approver_id, PLAN_STATUS[plan.approval_status])

    def record_event(
        self, event: ScheduleEvent, old_weekly_hours: float, status: str, source_system: str = "DS23"
    ) -> bool:
        """Mirror a received event. Returns False (and writes nothing) when its fields cannot form an M2 row."""
        try:
            date.fromisoformat(event.effective_from)
            if event.effective_to:
                date.fromisoformat(event.effective_to)
        except (TypeError, ValueError):
            return False
        if not (event.event_id and event.employee_id and event.event_type):
            return False
        if event.event_type == "leave":
            new_hours = 0.0
        elif event.weekly_available_learning_hours is None:
            new_hours = old_weekly_hours
        else:
            new_hours = float(event.weekly_available_learning_hours)
        try:
            self._oltp.save_schedule_event(
                {
                    "event_id": event.event_id,
                    "employee_id": event.employee_id,
                    "event_type": EVENT_TYPE.get(event.event_type, event.reason_code.upper()),
                    "old_weekly_hours": old_weekly_hours,
                    "new_weekly_hours": new_hours,
                    "effective_start_date": event.effective_from,
                    "effective_end_date": event.effective_to or OPEN_ENDED,
                    "source_system": source_system,
                    "processed_status": status,
                }
            )
        except ScheduleEventConflict:
            return False  # M2 already holds this id with a different payload; it is never overwritten
        return True

    def apply_revision(self, revision: ScheduleRevision, weekly_bandwidth_hours: float) -> str:
        """Write an approved revision (dates, plan version, diff) atomically; marks the event APPLIED."""
        plan = revision.revised_plan
        if plan is None:
            raise ValueError("Revision carries no revised plan")
        fallback = plan.schedule_start or OPEN_ENDED
        updated: list[dict[str, Any]] = []
        for module in plan.modules:
            start, end, evaluation = _dates(module, fallback)
            updated.append(
                {
                    "plan_item_id": item_id(plan.plan_id, module),
                    "scheduled_start_date": start,
                    "scheduled_end_date": end,
                    "evaluation_checkpoint_date": evaluation,
                }
            )
        return self._oltp.save_recalculated_timeline(
            plan_id=revision.plan_id,
            event_id=revision.event_id,
            from_version=revision.previous_schedule_version,
            to_version=revision.schedule_version,
            new_weekly_hours=weekly_bandwidth_hours,
            new_target_end_date=_target_end(plan),
            updated_items=updated,
            diff_payload=[asdict(d) for d in revision.timeline_diff],
        )
