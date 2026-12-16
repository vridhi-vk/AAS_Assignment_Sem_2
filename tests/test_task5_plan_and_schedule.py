import copy
from datetime import date, timedelta

import pytest

from src.plan_engine.common.contracts import ScheduleEvent, to_dict
from src.plan_engine.common.fixtures import load_clean_bundle, load_event, load_features
from src.plan_engine.learning_plan import build_draft_plan, generate_plan, generate_rubrics
from src.plan_engine.scheduling.event_processor import ScheduleEventProcessor, validate_event
from src.plan_engine.scheduling.scheduler import (
    check_prerequisite_compliance,
    daily_capacity,
    generate_schedule,
    recalculate_schedule,
)
from src.plan_engine.scheduling.state_store import PlanStateStore

CASES = {
    "EMP101": ["MOD-STATS", "MOD-ML", "MOD-GIT", "MOD-DOCKER"],
    "EMP102": ["MOD-CLOUD", "MOD-SYSDESIGN", "MOD-LEADERSHIP"],
    "EMP103": ["MOD-PY-BRIDGE", "MOD-LANGCHAIN", "MOD-GCP"],
}
EVENTS = {"EMP101": "EVT-001", "EMP102": "EVT-002", "EMP103": "EVT-003"}


def _plan(employee_id):
    return build_draft_plan(load_features(employee_id), load_clean_bundle(employee_id))


def _store_with_active_plan(employee_id):
    clean = load_clean_bundle(employee_id)
    plan = _plan(employee_id)
    store = PlanStateStore()
    store.save_plan(plan)
    store.save_availability(clean.availability)
    store.set_approval(plan.plan_id, plan.plan_version, "active", "MANAGER001", "test")
    return store, plan, ScheduleEventProcessor(store, clean.reviewers)


@pytest.mark.parametrize("employee_id,expected", CASES.items())
def test_plan_is_ordered_prerequisite_aware_draft(employee_id, expected):
    plan = _plan(employee_id)
    assert [m.module_id for m in plan.modules] == expected
    assert plan.approval_status == "draft"
    assert check_prerequisite_compliance(plan)
    assert plan.feasible and not plan.warnings
    assert all(m.source_record_ids for m in plan.modules)


def test_unmet_prerequisite_added_but_not_a_gap():
    plan = _plan("EMP101")
    stats = next(m for m in plan.modules if m.module_id == "MOD-STATS")
    assert stats.selection_reason == "prerequisite_of:MOD-ML"


@pytest.mark.parametrize("employee_id", CASES)
def test_every_module_has_rubric_reviewer_and_threshold(employee_id):
    for module in _plan(employee_id).modules:
        rubric = module.rubric
        assert rubric is not None
        assert rubric.task and rubric.deliverable and rubric.reviewer_id
        assert abs(sum(c.weight for c in rubric.criteria) - 1.0) < 1e-6
        assert 0 <= rubric.pass_threshold <= 100
        assert module.evaluation_date >= module.planned_end


def test_manager_reviews_leadership_and_sme_reviews_technical():
    modules = {m.module_id: m for m in _plan("EMP102").modules}
    assert modules["MOD-LEADERSHIP"].rubric.reviewer_id == "MGR-001"
    assert modules["MOD-SYSDESIGN"].rubric.reviewer_id == "SME-02"


def test_plan_generation_is_deterministic():
    assert to_dict(_plan("EMP103")) == to_dict(_plan("EMP103"))


def test_missing_catalogue_coverage_is_flagged_not_fabricated():
    clean = load_clean_bundle("EMP101")
    clean.learning_modules = [m for m in clean.learning_modules if m.module_id != "MOD-DOCKER"]
    plan = generate_plan(load_features("EMP101"), clean)
    assert "NO_CATALOGUE_COVERAGE:SK-DOCKER" in plan.warnings
    assert "MOD-DOCKER" not in [m.module_id for m in plan.modules]


def test_unknown_skills_are_flagged_not_planned():
    features = load_features("EMP101")
    features.unknown_skill_ids = ["SK-KUBERNETES"]
    plan = generate_plan(features, load_clean_bundle("EMP101"))
    assert "UNVERIFIED_SKILL_REVIEW_REQUIRED:SK-KUBERNETES" in plan.warnings


def test_missing_reviewer_is_flagged():
    clean = load_clean_bundle("EMP102")
    clean.reviewers = [r for r in clean.reviewers if r.role != "manager"]
    plan = generate_rubrics(generate_plan(load_features("EMP102"), clean), clean)
    assert "NO_AUTHORISED_REVIEWER:MOD-LEADERSHIP" in plan.warnings


def test_prerequisite_cycle_is_rejected():
    clean = load_clean_bundle("EMP101")
    for m in clean.learning_modules:
        if m.module_id == "MOD-STATS":
            m.prerequisite_module_ids = ["MOD-ML"]
    with pytest.raises(ValueError, match="PREREQUISITE_CYCLE"):
        generate_plan(load_features("EMP101"), clean)


@pytest.mark.parametrize("employee_id", CASES)
def test_disruption_keeps_prerequisites_and_rubrics_and_produces_diff(employee_id):
    clean = load_clean_bundle(employee_id)
    plan = _plan(employee_id)
    original = copy.deepcopy(plan)
    revision = recalculate_schedule(plan, load_event(EVENTS[employee_id]), clean.availability, clean.reviewers)

    assert plan == original  # input not mutated
    assert revision.schedule_version == plan.schedule_version + 1
    assert revision.previous_schedule_version == plan.schedule_version
    assert revision.timeline_diff
    assert check_prerequisite_compliance(revision.revised_plan)
    for old, new in zip(plan.modules, revision.revised_plan.modules):
        assert old.rubric == new.rubric
        assert old.skill_ids == new.skill_ids
        assert old.prerequisite_module_ids == new.prerequisite_module_ids
        assert new.planned_end >= old.planned_end


def test_capacity_drop_extends_timeline():
    clean = load_clean_bundle("EMP101")
    plan = _plan("EMP101")
    revision = recalculate_schedule(plan, load_event("EVT-001"), clean.availability, clean.reviewers)
    assert revision.revised_plan.modules[-1].planned_end > plan.modules[-1].planned_end
    assert daily_capacity(clean.availability, date(2026, 12, 8)) == pytest.approx(1.2)


def test_capacity_resumes_after_temporary_event():
    from src.plan_engine.scheduling.scheduler import apply_event_to_availability

    clean = load_clean_bundle("EMP101")
    updated = apply_event_to_availability(clean.availability, load_event("EVT-001"))
    assert daily_capacity(updated, date(2026, 12, 8)) == pytest.approx(0.3)  # 1.5 h / 5 days
    assert daily_capacity(updated, date(2026, 12, 21)) == pytest.approx(1.2)  # back to 6 h/week


def test_no_learning_during_leave():
    clean = load_clean_bundle("EMP102")
    revision = recalculate_schedule(_plan("EMP102"), load_event("EVT-002"), clean.availability, clean.reviewers)
    leave_days = {date(2026, 12, 14) + timedelta(days=i) for i in range(12)}
    for m in revision.revised_plan.modules:
        for value in (m.planned_start, m.planned_end, m.evaluation_date):
            assert date.fromisoformat(value) not in leave_days


def test_deadline_exceeded_is_flagged_infeasible():
    clean = load_clean_bundle("EMP103")
    revision = recalculate_schedule(_plan("EMP103"), load_event("EVT-003"), clean.availability, clean.reviewers)
    assert revision.status == "infeasible" and not revision.feasible
    assert any(w.startswith("SCHEDULE_DEADLINE_EXCEEDED") for w in revision.warnings)


def test_deadline_change_event_updates_deadline():
    clean = load_clean_bundle("EMP103")
    plan = _plan("EMP103")
    event = ScheduleEvent(
        event_id="EVT-DL", employee_id="EMP103", event_type="deadline_change",
        event_timestamp="2026-12-06T10:00:00Z", effective_from="2026-12-07", effective_to=None,
        weekly_available_learning_hours=None, reason_code="poc_deadline_shift",
        source_record_id="REC-X", revised_deadline="2026-12-31",
    )
    revision = recalculate_schedule(plan, event, clean.availability, clean.reviewers)
    assert revision.revised_plan.target_deadline == "2026-12-31"
    assert not revision.feasible


def test_completed_modules_are_frozen():
    clean = load_clean_bundle("EMP101")
    plan = _plan("EMP101")
    plan.modules[0].completion_status = "completed"
    plan.modules[0].hours_completed = plan.modules[0].duration_hours
    revision = recalculate_schedule(plan, load_event("EVT-001"), clean.availability, clean.reviewers)
    frozen = revision.revised_plan.modules[0]
    assert (frozen.planned_start, frozen.planned_end) == (plan.modules[0].planned_start, plan.modules[0].planned_end)


def test_zero_capacity_beyond_horizon_leaves_dates_null():
    clean = load_clean_bundle("EMP101")
    clean.availability.weekly_available_learning_hours = 0
    scheduled = generate_schedule(generate_plan(load_features("EMP101"), clean), clean.availability)
    assert not scheduled.feasible
    assert all(m.planned_start is None for m in scheduled.modules)


# --------------------------- event-driven flow ------------------------------ #
def test_event_flow_persists_versioned_revision_within_latency_target():
    store, plan, processor = _store_with_active_plan("EMP101")
    outcome = processor.process(load_event("EVT-001"))
    assert outcome.status == "processed"
    assert outcome.latency_ms <= 5000
    revisions = store.list_revisions(plan.plan_id)
    assert [r.schedule_version for r in revisions] == [2]
    assert revisions[0].status == "pending_review"  # active schedule not replaced before approval


def test_duplicate_event_returns_same_revision_without_duplicate():
    store, plan, processor = _store_with_active_plan("EMP101")
    first = processor.process(load_event("EVT-001"))
    second = processor.process(load_event("EVT-001"))
    assert second.status == "duplicate"
    assert second.revision.lineage_id == first.revision.lineage_id
    assert len(store.list_revisions(plan.plan_id)) == 1


def test_same_event_id_with_different_payload_is_conflict():
    _, _, processor = _store_with_active_plan("EMP101")
    processor.process(load_event("EVT-001"))
    changed = load_event("EVT-001")
    changed.weekly_available_learning_hours = 3
    assert processor.process(changed).status == "conflict"


def test_invalid_event_is_rejected_and_not_retryable():
    store, plan, processor = _store_with_active_plan("EMP101")
    bad = load_event("EVT-001")
    bad.event_id = "EVT-BAD"
    bad.weekly_available_learning_hours = -1
    outcome = processor.process(bad)
    assert outcome.status == "rejected" and not outcome.retryable
    assert "EVENT_INVALID_HOURS" in outcome.errors
    assert store.list_revisions(plan.plan_id) == []


def test_event_without_active_plan_is_deferred():
    store = PlanStateStore()
    outcome = ScheduleEventProcessor(store).process(load_event("EVT-001"))
    assert outcome.status == "deferred"


def test_stale_event_is_flagged_for_review():
    _, _, processor = _store_with_active_plan("EMP101")
    processor.process(load_event("EVT-001"))
    older = load_event("EVT-001")
    older.event_id = "EVT-OLD"
    older.event_timestamp = "2026-12-04T10:00:00Z"
    assert processor.process(older).status == "stale"


def test_infeasible_revision_cannot_be_activated():
    store, _, processor = _store_with_active_plan("EMP103")
    processor.process(load_event("EVT-003"))
    with pytest.raises(ValueError):
        store.approve_revision("EVT-003", "MANAGER001", "try")


def test_feasible_revision_can_be_approved_by_human():
    store, _, processor = _store_with_active_plan("EMP101")
    processor.process(load_event("EVT-001"))
    assert store.approve_revision("EVT-001", "MANAGER001", "ok").status == "active"


def test_validate_event_requires_leave_windows_and_deadline():
    leave = load_event("EVT-002")
    leave.leave_windows = []
    assert "EVENT_MISSING_LEAVE_WINDOWS" in validate_event(leave)
    deadline = load_event("EVT-001")
    deadline.event_type = "deadline_change"
    assert "EVENT_MISSING_REVISED_DEADLINE" in validate_event(deadline)
    assert validate_event(load_event("EVT-001")) == []
