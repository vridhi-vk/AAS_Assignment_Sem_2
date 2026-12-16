"""Task 5 integration: the real flow (M2 ingestion -> M3 gate -> M4 features) feeds the M5 plan and schedule engine."""
import shutil

import pytest
from conftest import REPO_ROOT, build_project

from src.data_governance.composition import build_secured_application
from src.data_governance.secure_access import AccessDenied, Identity
from src.feature_engineering import GovernedFeatureAccess
from src.feature_engineering.common import DEFAULT_DEMO_AS_OF, parse_utc_timestamp
from src.plan_engine.integration.service import LearningPlanService
from src.plan_engine.integration.silver_adapter import PlanningNotApplicable
from src.plan_engine.stage import PLANNER_IDENTITY, build_plan_service
from src.run_pipeline import run_flow

AS_OF = parse_utc_timestamp(DEFAULT_DEMO_AS_OF)
ADMIN = Identity("ADMIN", "ADMIN-1")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = build_project(tmp_path_factory.mktemp("t5_integration"))
    shutil.copytree(REPO_ROOT / "config", root / "config")
    report = run_flow(root, as_of=DEFAULT_DEMO_AS_OF)
    app = build_secured_application(root)
    return root, report, app, build_plan_service(app, root)


def _active_plan(service, employee_id):
    plan = service.create_draft_plan(employee_id, AS_OF).plan
    if plan.approval_status == "draft":
        service.submit_for_review(plan, "LD-1", "submit")
        service.activate_plan(plan, "MGR-1", "approve")
    return plan


def test_flow_runs_all_stages_and_holds_the_event_for_human_approval(world):
    _, report, _, _ = world
    assert report["success"], report
    by_stage = {s["stage"]: s["output"] for s in report["stages"]}
    assert list(by_stage)[-3:] == ["plan_generation", "schedule_event_listener", "observability"]
    plans = by_stage["plan_generation"]
    assert plans["plans_generated"] == 3
    assert plans["not_applicable"] == {"EMP104": "NO_VALIDATED_PROFILE"}
    # Nobody has approved the plan yet, so the event is held (not consumed) until a human activates it.
    assert by_stage["schedule_event_listener"]["awaiting_plan_approval"] == ["EVT-SCH-EMP101"]


def test_plans_exist_for_valid_employees_and_are_drafts_in_m2(world):
    _, _, app, service = world
    for employee_id, track in [("EMP101", "ONBOARDING"), ("EMP102", "PROMOTION"), ("EMP103", "POC_SHIFT")]:
        plan = service.create_draft_plan(employee_id, AS_OF).plan
        stored = app.access.get_plan(ADMIN, plan.plan_id)
        assert stored["plan"]["track"] == track
        assert stored["items"] and stored["plan"]["status"] in {"DRAFT_PENDING_APPROVAL", "APPROVED_ACTIVE"}


def test_m2_plan_carries_feature_and_rule_lineage(world):
    _, _, app, service = world
    plan = service.create_draft_plan("EMP101", AS_OF).plan
    stored = app.access.get_plan(ADMIN, plan.plan_id)["plan"]
    assert stored["feature_id"] == plan.feature_id and stored["feature_id"].startswith("FEAT-EMP101")
    assert stored["rule_version"] == plan.rule_version and stored["lineage_id"] == plan.lineage_id
    assert stored["feature_version"]


def test_quarantined_employee_gets_no_plan(world):
    _, _, _, service = world
    with pytest.raises(PlanningNotApplicable) as exc:
        service.create_draft_plan("EMP104", AS_OF)
    assert exc.value.reason == "NO_VALIDATED_PROFILE"


def test_no_features_means_no_plan(world, tmp_path):
    """The feature store, not Silver, decides who is plannable: an empty store yields no plan."""
    _, _, app, _ = world
    empty = LearningPlanService(
        app.access, app.pipeline.oltp, PLANNER_IDENTITY,
        GovernedFeatureAccess.for_project(app.access, tmp_path),
    )
    with pytest.raises(PlanningNotApplicable) as exc:
        empty.create_draft_plan("EMP101", AS_OF)
    assert exc.value.reason == "NO_FEATURES_AT_AS_OF"


def test_creating_the_same_plan_twice_is_idempotent(world):
    _, _, _, service = world
    first = service.create_draft_plan("EMP102", AS_OF)
    second = service.create_draft_plan("EMP102", AS_OF)
    assert second.created is False and second.plan.plan_id == first.plan.plan_id


def test_plan_follows_the_m4_gaps_and_prerequisite_order(world):
    _, _, _, service = world
    plan = service.create_draft_plan("EMP101", AS_OF).plan
    ids = [m.module_id for m in sorted(plan.modules, key=lambda m: m.order)]
    assert ids == ["MOD-GIT-101", "MOD-DOCKER-102", "MOD-ML-103"]
    assert all(m.rubric is not None for m in plan.modules)
    # M4 flagged skills it could not verify; the plan asks a human to review them rather than guessing a level.
    assert any(w.startswith("UNVERIFIED_SKILL_REVIEW_REQUIRED") for w in plan.warnings)


def test_poc_plan_orders_modules_by_m4_prerequisite_hint(world):
    _, _, _, service = world
    plan = service.create_draft_plan("EMP103", AS_OF).plan
    assert [m.module_id for m in sorted(plan.modules, key=lambda m: m.order)] == [
        "MOD-PY-301", "MOD-LANG-302", "MOD-GCP-303"]


def test_unauthorised_or_missing_identity_cannot_plan(world):
    root, _, app, _ = world
    features = GovernedFeatureAccess.for_project(app.access, root)
    with pytest.raises(AccessDenied):
        LearningPlanService(app.access, app.pipeline.oltp, Identity("EMPLOYEE", "EMP101"), features).create_draft_plan(
            "EMP102", AS_OF)
    with pytest.raises(AccessDenied):
        LearningPlanService(app.access, app.pipeline.oltp, None, features).create_draft_plan("EMP101", AS_OF)


def test_planner_does_not_receive_restricted_feature_fields(world):
    root, _, app, _ = world
    record = GovernedFeatureAccess.for_project(app.access, root).get_features(PLANNER_IDENTITY, "EMP102")
    assert record.promotion_readiness_gap_score is None
    assert "WITHHELD_FOR_ROLE:promotion_readiness_gap_score" in record.readiness_flags


def test_humans_must_approve_in_order(world):
    _, _, _, service = world
    plan = service.create_draft_plan("EMP103", AS_OF).plan
    if plan.approval_status == "draft":
        with pytest.raises(ValueError):
            service.activate_plan(plan, "MGR-1", "skipping review")
        service.submit_for_review(plan, "LD-1", "submit")
    with pytest.raises(ValueError):
        service.activate_plan(plan, "  ", "no named approver")


def test_pending_event_creates_revision_that_only_applies_after_human_approval(world):
    _, _, app, service = world
    plan = _active_plan(service, "EMP101")
    events = service.pending_events("EMP101", AS_OF)
    assert [e.event_id for e in events] == ["EVT-SCH-EMP101"]

    outcome = service.process_event(events[0])
    assert outcome.status == "processed" and outcome.revision.status == "pending_review"
    assert app.access.get_plan(ADMIN, plan.plan_id)["plan"]["plan_version"] == plan.schedule_version

    again = service.process_event(events[0])
    assert again.status == "duplicate"

    revision = service.approve_revision(events[0].event_id, "MGR-501", "approved")
    assert revision.status == "active"
    stored = app.access.get_plan(ADMIN, plan.plan_id)
    assert stored["plan"]["plan_version"] == revision.schedule_version == plan.schedule_version + 1
    assert len(stored["timeline_diffs"]) == 1
    # Versioning: the pre-event plan is still stored and can be restored as a new version (rollback).
    history = app.access.get_plan_history(ADMIN, plan.plan_id)
    assert [h["plan_version"] for h in history] == [1, 2]


def test_flow_rerun_after_approval_is_a_clean_no_op(world):
    root, _, _, _ = world
    report = run_flow(root, as_of=DEFAULT_DEMO_AS_OF)  # EMP101's plan was approved and its event applied above
    assert report["success"], report
    listener = next(s for s in report["stages"] if s["stage"] == "schedule_event_listener")["output"]
    assert listener["awaiting_plan_approval"] == []
    assert [e["status"] for e in listener["events"]] == ["duplicate"]
