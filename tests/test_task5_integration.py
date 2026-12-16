"""Task 5 integration: real Member 2 pipeline + Member 3 read boundary + Member 5 plan/schedule engine."""
from datetime import datetime, timezone

import pytest

from src.composition import build_secured_application
from src.integration.service import LearningPlanService
from src.integration.silver_adapter import PlanningNotApplicable
from src.quality_governance.secure_access import AccessDenied, Identity
from tests.conftest import build_project

AS_OF = datetime(2026, 12, 4, 3, 30, tzinfo=timezone.utc)
PLANNER = Identity("LD_PARTNER", "LD-PLAN-ENGINE")
ADMIN = Identity("ADMIN", "ADMIN-1")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = build_secured_application(build_project(tmp_path_factory.mktemp("t5_integration")))
    app.run(as_of=AS_OF)
    service = LearningPlanService(app.access, app.pipeline.oltp, PLANNER)
    return app, service


def _active_plan(service, employee_id):
    plan = service.create_draft_plan(employee_id, AS_OF).plan
    if plan.approval_status == "draft":
        service.submit_for_review(plan, "LD-1", "submit")
        service.activate_plan(plan, "MGR-1", "approve")
    return plan


def test_plans_exist_for_valid_employees_and_are_drafts_in_m2(world):
    app, service = world
    for employee_id, track in [("EMP101", "ONBOARDING"), ("EMP102", "PROMOTION"), ("EMP103", "POC_SHIFT")]:
        plan = service.create_draft_plan(employee_id, AS_OF).plan
        stored = app.access.get_plan(ADMIN, plan.plan_id)
        assert stored["plan"]["track"] == track
        assert stored["items"] and stored["plan"]["status"] in {"DRAFT_PENDING_APPROVAL", "APPROVED_ACTIVE"}


def test_quarantined_employee_gets_no_plan(world):
    _, service = world
    with pytest.raises(PlanningNotApplicable) as exc:
        service.create_draft_plan("EMP104", AS_OF)
    assert exc.value.reason == "NO_VALIDATED_PROFILE"


def test_creating_the_same_plan_twice_is_idempotent(world):
    _, service = world
    first = service.create_draft_plan("EMP102", AS_OF)
    second = service.create_draft_plan("EMP102", AS_OF)
    assert second.created is False and second.plan.plan_id == first.plan.plan_id


def test_plan_follows_the_competency_gap_and_prerequisites(world):
    _, service = world
    plan = service.create_draft_plan("EMP101", AS_OF).plan
    ids = [m.module_id for m in sorted(plan.modules, key=lambda m: m.order)]
    assert ids == ["MOD-GIT-101", "MOD-DOCKER-102", "MOD-ML-103"]
    assert all(m.rubric is not None for m in plan.modules)


def test_unauthorised_or_missing_identity_cannot_plan(world):
    app, _ = world
    with pytest.raises(AccessDenied):
        LearningPlanService(app.access, app.pipeline.oltp, Identity("EMPLOYEE", "EMP101")).create_draft_plan(
            "EMP102", AS_OF
        )
    with pytest.raises(AccessDenied):
        LearningPlanService(app.access, app.pipeline.oltp, None).create_draft_plan("EMP101", AS_OF)


def test_humans_must_approve_in_order(world):
    _, service = world
    plan = service.create_draft_plan("EMP103", AS_OF).plan
    if plan.approval_status == "draft":
        with pytest.raises(ValueError):
            service.activate_plan(plan, "MGR-1", "skipping review")
        service.submit_for_review(plan, "LD-1", "submit")
    with pytest.raises(ValueError):
        service.activate_plan(plan, "  ", "no named approver")


def test_pending_event_creates_revision_that_only_applies_after_human_approval(world):
    app, service = world
    plan = _active_plan(service, "EMP101")
    events = service.pending_events("EMP101", AS_OF)
    assert [e.event_id for e in events] == ["EVT-SCH-EMP101"]

    outcome = service.process_event(events[0])
    assert outcome.status == "processed" and outcome.revision.status == "pending_review"
    assert app.access.get_plan(ADMIN, plan.plan_id)["plan"]["plan_version"] == plan.plan_version

    again = service.process_event(events[0])
    assert again.status == "duplicate"

    revision = service.approve_revision(events[0].event_id, "MGR-501", "approved")
    assert revision.status == "active"
    stored = app.access.get_plan(ADMIN, plan.plan_id)
    assert stored["plan"]["plan_version"] == revision.schedule_version
    assert len(stored["timeline_diffs"]) == 1


def test_integration_code_does_not_read_stores_directly():
    from tests.test_member3_read_boundary import test_no_application_module_reads_stores_directly as arch

    arch()
