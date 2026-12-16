"""
Member 5 stage functions: what the end-to-end flow (``src/run_pipeline.py``) calls after the feature store.

    plan_generation          features (M4, governed) + catalogue/rubrics/availability (Silver, RBAC)
                             -> draft plan with evaluation criteria and a dated schedule -> M2 operational store
    schedule_event_listener  DS23 schedule-change events -> recalculated timeline, held for human approval

Like ``src/feature_engineering/stage.py`` this module never imports the runner; it takes the objects produced by
earlier stages and returns JSON-safe results. Humans approve: nothing here activates a plan or applies a revision.
The engine's ledger is persisted (``storage/plan_engine/plan_state.db``) so re-running the flow is idempotent and
an approval given between runs is respected.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from src.data_governance.composition import SecuredApplication
from src.data_governance.secure_access import Identity
from src.feature_engineering import GovernedFeatureAccess
from src.plan_engine.integration.service import LearningPlanService
from src.plan_engine.integration.silver_adapter import PlanningNotApplicable
from src.plan_engine.scheduling.state_store import PlanStateStore

PLANNER_IDENTITY = Identity("LD_PARTNER", "LD-PLAN-ENGINE")
LEDGER_RELATIVE_PATH = Path("storage") / "plan_engine" / "plan_state.db"


def build_plan_service(
    app: SecuredApplication, project_root: Path, *, ledger_path: Optional[Path] = None
) -> LearningPlanService:
    """Wire governed reads (Silver + feature store), the persisted ledger and Member 2's operational store."""
    path = Path(ledger_path) if ledger_path is not None else Path(project_root) / LEDGER_RELATIVE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    return LearningPlanService(
        app.access,
        app.pipeline.oltp,
        PLANNER_IDENTITY,
        GovernedFeatureAccess.for_project(app.access, project_root),
        PlanStateStore(str(path)),
    )


def _evaluation_row(module: Any) -> Dict[str, Any]:
    """One module's post-training evaluation criteria, as recorded in the flow report."""
    rubric = module.rubric
    return {
        "module_id": module.module_id,
        "order": module.order,
        "evaluation_date": module.evaluation_date,
        "rubric_id": rubric.rubric_id if rubric else None,
        "rubric_version": rubric.rubric_version if rubric else None,
        "task": rubric.task if rubric else None,
        "deliverable": rubric.deliverable if rubric else None,
        "pass_threshold": rubric.pass_threshold if rubric else None,
        "reviewer_role": rubric.reviewer_role if rubric else None,
        "reviewer_id": (rubric.reviewer_id or "NO_AUTHORISED_REVIEWER") if rubric else None,
    }


def generate_plans(
    service: LearningPlanService, employee_ids: Sequence[str], as_of: datetime, *, latency_max_seconds: float = 30.0
) -> Dict[str, Any]:
    """Draft a plan for every employee that may receive one; report who may not, and why (stable reason codes)."""
    plans: Dict[str, Dict[str, Any]] = {}
    not_applicable: Dict[str, str] = {}
    for employee_id in sorted(employee_ids):
        started = datetime.now()
        try:
            result = service.create_draft_plan(employee_id, as_of)
        except PlanningNotApplicable as exc:
            not_applicable[employee_id] = exc.reason
            continue
        plan = result.plan
        elapsed = (datetime.now() - started).total_seconds()
        plans[employee_id] = {
            "plan_id": plan.plan_id,
            "scenario_type": plan.scenario_type,
            "approval_status": plan.approval_status,
            "created": result.created,
            "feasible": plan.feasible,
            "modules": [m.module_id for m in sorted(plan.modules, key=lambda m: m.order)],
            "evaluation": [_evaluation_row(m) for m in sorted(plan.modules, key=lambda m: m.order)],
            "warnings": list(plan.warnings),
            "schedule_start": plan.schedule_start,
            "target_end": max((m.planned_end for m in plan.modules if m.planned_end), default=None),
            "feature_id": plan.feature_id,
            "feature_version": result.inputs.feature_version,
            "rule_version": plan.rule_version,
            "lineage_id": plan.lineage_id,
            "schedule_version": plan.schedule_version,
            "generation_seconds": round(elapsed, 3),
            "within_latency_target": elapsed <= latency_max_seconds,
        }
    return {"plans": plans, "not_applicable": not_applicable}


def listen_for_schedule_events(
    service: LearningPlanService, employee_ids: Sequence[str], as_of: datetime, *, latency_max_seconds: float = 5.0
) -> Dict[str, Any]:
    """Deliver each live schedule event to the engine; events for a plan nobody has approved yet are held back.

    Holding (instead of delivering) matters: the engine records every delivered event, so an event delivered
    while the plan is still a draft would be recorded as deferred and could not be replayed after approval.
    """
    events: List[Dict[str, Any]] = []
    for employee_id in sorted(employee_ids):
        try:
            pending = service.pending_events(employee_id, as_of)
        except PlanningNotApplicable:
            continue
        for event in pending:
            row: Dict[str, Any] = {"employee_id": employee_id, "event_id": event.event_id,
                                   "event_type": event.event_type}
            if service.state.get_active_plan(employee_id) is None and service.state.get_event_outcome(event.event_id) is None:
                row["status"] = "awaiting_plan_approval"
            else:
                outcome = service.process_event(event)
                row.update(
                    status=outcome.status,
                    errors=list(outcome.errors),
                    revision_status=outcome.revision.status if outcome.revision is not None else None,
                    latency_ms=round(outcome.latency_ms, 2),
                    within_latency_target=outcome.latency_ms <= latency_max_seconds * 1000,
                )
            events.append(row)
    return {"events": events}
