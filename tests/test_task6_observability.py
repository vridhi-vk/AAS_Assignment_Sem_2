"""Task 6: run manifests, rollback evidence and drift triggers."""
import shutil

import pytest
from conftest import REPO_ROOT, build_project

from src.data_governance.composition import build_secured_application
from src.data_governance.secure_access import Identity
from src.feature_engineering.common import DEFAULT_DEMO_AS_OF, parse_utc_timestamp
from src.observability import DriftThresholds, compare_manifests, evaluate_drift, load_manifests
from src.plan_engine.stage import build_plan_service
from src.run_pipeline import run_flow

AS_OF = parse_utc_timestamp(DEFAULT_DEMO_AS_OF)
PLAN = {"EMP101": {"warnings": []}, "EMP102": {"warnings": []}, "EMP103": {"warnings": []}}


def _stage(report, name):
    return next(s for s in report["stages"] if s["stage"] == name)["output"]


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    root = build_project(tmp_path_factory.mktemp("t6"))
    shutil.copytree(REPO_ROOT / "config", root / "config")
    return root


def test_same_inputs_give_the_same_reproducibility_hash_and_no_drift(project):
    first, second = run_flow(project), run_flow(project)
    assert first["success"] and second["success"]
    a, b = _stage(first, "observability"), _stage(second, "observability")
    assert a["reproducibility_hash"] == b["reproducibility_hash"]
    assert b["compared_with_previous_run"]["reproducible"] is True
    assert b["drift_triggers"] == [] and b["manifest_count"] == 2
    assert len(load_manifests(project)) == 2


def test_manifest_pins_versions_and_plan_versions(project):
    manifests = load_manifests(project)
    manifest = manifests[-1]
    assert manifest["versions"]["dataset_version"] == "v2.0.0"
    assert manifest["versions"]["feature_version"] == ["1.0.0"]
    assert set(manifest["plans"]) == {"EMP101", "EMP102", "EMP103"}
    assert manifest["plans"]["EMP101"]["schedule_version"] == 1
    assert manifest["not_applicable"] == {"EMP104": "NO_VALIDATED_PROFILE"}
    assert set(manifest["stage_statuses"]) >= {"feature_store", "plan_generation", "schedule_event_listener"}


def test_a_changed_rule_version_is_detected_and_flagged_for_approval(project):
    previous = load_manifests(project)[-1]
    current = {**previous, "versions": {**previous["versions"], "rule_version": ["9.9"]},
               "reproducibility_hash": "different"}
    diff = compare_manifests(previous, current)
    assert diff["reproducible"] is False and set(diff["changed_versions"]) == {"rule_version"}
    triggers = evaluate_drift(DriftThresholds(), plans=PLAN, events=[], version_changes=diff["changed_versions"])
    assert [t["trigger"] for t in triggers] == ["DEFINITION_VERSION_CHANGE"]
    assert triggers[0]["auto_release"] is False


def test_rollback_restores_an_earlier_plan_version_as_a_new_audited_version(project):
    app = build_secured_application(project)
    service = build_plan_service(app, project)
    plan = service.create_draft_plan("EMP101", AS_OF).plan
    service.submit_for_review(plan, "LD-1", "submit")
    service.activate_plan(plan, "MGR-1", "approve")
    event = service.pending_events("EMP101", AS_OF)[0]
    service.process_event(event)
    service.approve_revision(event.event_id, "MGR-501", "approved")
    admin = Identity("ADMIN", "ADMIN-1")
    assert [h["plan_version"] for h in app.access.get_plan_history(admin, plan.plan_id)] == [1, 2]
    new_version = app.pipeline.oltp.restore_plan_version(plan.plan_id, 1, "MGR-501")
    assert new_version == 3
    assert [h["plan_version"] for h in app.access.get_plan_history(admin, plan.plan_id)] == [1, 2, 3]


def test_slippage_unverified_skills_and_relevance_triggers():
    thresholds = DriftThresholds(new_unverified_skills_max=1)
    plans = {
        "EMP101": {"warnings": ["UNVERIFIED_SKILL_REVIEW_REQUIRED:SK-A", "UNVERIFIED_SKILL_REVIEW_REQUIRED:SK-B"]},
        "EMP102": {"warnings": []},
    }
    events = [{"employee_id": "EMP101", "revision_status": "pending_review"}]
    fired = evaluate_drift(thresholds, plans=plans, events=events,
                           revisions_per_employee={"EMP101": 3}, observed_relevance=0.8)
    assert {t["trigger"] for t in fired} == {
        "NEW_TECH_STACK_SKILLS", "SCHEDULE_SLIPPAGE", "RECURRENT_SLIPPAGE", "PLAN_RELEVANCE_DROP"}
    assert all(t["auto_release"] is False for t in fired)


def test_no_triggers_when_everything_is_within_limits():
    assert evaluate_drift(DriftThresholds(), plans=PLAN, events=[], observed_relevance=0.95) == []


def test_thresholds_load_from_config():
    from src.observability.drift import DriftThresholds as T
    t = T.from_config({"drift": {"new_unverified_skills_max": 7, "plan_relevance_floor": 0.8}})
    assert t.new_unverified_skills_max == 7 and t.plan_relevance_floor == 0.8
    assert T.from_config({}) == T()
