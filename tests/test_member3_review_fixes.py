"""Regression tests for the Member 3 / governance issues found in the code review."""
from __future__ import annotations

import copy
import json
import shutil
from datetime import date, datetime, timedelta, timezone

import pytest
from conftest import REPO_ROOT, build_project

from src.data_governance import Member3QualityGate
from src.data_governance.checkpoint import build_readiness_context, run_governance_checkpoint
from src.data_governance.composition import build_secured_application
from src.data_governance.context import build_validation_context
from src.data_governance.feedback_conflicts import ReviewQueue
from src.data_governance.lifecycle import DataLifecycleService
from src.data_governance.secure_access import AccessDenied, Identity
from src.data_governance.source_completeness import DEFAULT_SOURCE_EXPECTATIONS
from src.data_governance.versioning import RubricRegistry
from src.feature_engineering import GovernedFeatureAccess, UnifiedFeatureStore
from src.run_pipeline import run_flow

ADMIN = Identity("ADMIN", "DPO-1")


def _flow_project(base):
    project = build_project(base)
    shutil.copytree(REPO_ROOT / "config", project / "config")
    return project


@pytest.fixture(scope="module")
def flowed(tmp_path_factory):
    """A full flow run (ingestion -> governance -> features) on a private copy of the project."""
    project = _flow_project(tmp_path_factory.mktemp("m3_review_flow"))
    report = run_flow(project)
    assert report["success"], report["failed_stage"]
    app = build_secured_application(project)
    summary = json.loads((project / "logs" / "latest_run_summary.json").read_text(encoding="utf-8"))
    return {"project": project, "app": app, "summary": summary}


def _gate_decision(records, target, patch):
    """Validate ``target`` (a Bronze record) after applying ``patch``, in the context of the whole batch."""
    records, gate = records
    payload = {**copy.deepcopy(target.payload), **patch}
    patched = target.__class__(**{**target.__dict__, "payload": payload})
    batch = [r for r in records if r.bronze_record_id != target.bronze_record_id] + [patched]
    ctx = build_validation_context(
        batch, rubric_registry=RubricRegistry.from_file(REPO_ROOT / "schemas" / "rubric_registry.json"),
        rubric_registry_required=True, as_of=date(2026, 12, 7))
    return gate.validate_and_scrub(patched, ctx)


@pytest.fixture(scope="module")
def bronze_records(flowed):
    """(Bronze records of the flow's run, a gate that audits into the flow project's own logs)."""
    records = flowed["app"].pipeline.bronze.read_records("v2.0.0", run_id=flowed["summary"]["run_id"])
    return records, Member3QualityGate(flowed["project"] / "logs" / "review_probe_gate.jsonl")


def _ds01(records, employee_id):
    return next(r for r in records[0] if r.source_id == "DS01" and r.employee_id == employee_id)


# ------------------------------------------------------------------ Case 2 / Case 4 rules
def test_case4_missing_jd_version_is_detected_on_its_own(bronze_records):
    """EMP104 used to be quarantined only for missing hours: fixing the hours made it PASS with no JD version."""
    emp104 = _ds01(bronze_records, "EMP104")
    assert emp104.payload["scenario_type"] == "ONBOARDING"
    original = _gate_decision(bronze_records, emp104, {})
    assert {"MISSING_SOURCE_VERSION", "MISSING_WEEKLY_LEARNING_CAPACITY"} <= set(original.violations)
    hours_fixed = _gate_decision(bronze_records, emp104, {"weekly_learning_hours": 6.0})
    assert hours_fixed.status == "QUARANTINE" and "MISSING_SOURCE_VERSION" in hours_fixed.violations


def test_a_record_cannot_label_itself_malformed_to_skip_journey_rules(bronze_records):
    emp104 = _ds01(bronze_records, "EMP104")
    decision = _gate_decision(bronze_records, emp104, {"scenario_type": "MALFORMED", "weekly_learning_hours": 6.0})
    assert decision.status == "QUARANTINE" and "INVALID_SCENARIO_TYPE" in decision.violations


def test_promotion_current_role_must_exist_in_the_jd_catalogue(bronze_records):
    emp102 = _ds01(bronze_records, "EMP102")
    assert _gate_decision(bronze_records, emp102, {}).status in {"PASS", "WARN"}      # JD-SWE-L2 now exists
    dangling = _gate_decision(bronze_records, emp102, {"current_role_id": "JD-DOES-NOT-EXIST"})
    assert dangling.status == "QUARANTINE" and "CURRENT_ROLE_JD_NOT_FOUND" in dangling.violations


def test_poc_target_must_reference_a_known_brief_or_assignment(bronze_records):
    emp103 = _ds01(bronze_records, "EMP103")
    assert _gate_decision(bronze_records, emp103, {}).status in {"PASS", "WARN"}
    dangling = _gate_decision(bronze_records, emp103, {"target_role_id": "POC-NOPE-99"})
    assert dangling.status == "QUARANTINE" and "POC_TARGET_ASSIGNMENT_NOT_FOUND" in dangling.violations


# ------------------------------------------------------------------ catalogue integrity
def test_prerequisite_feed_is_a_mandatory_source():
    assert DEFAULT_SOURCE_EXPECTATIONS["DS14"]["required"] is True


def test_a_quarantined_prerequisite_row_stops_the_flow_before_features(tmp_path):
    """A duplicated DS14 record id used to drop two prerequisite edges silently and reorder EMP101's plan."""
    project = _flow_project(tmp_path)
    path = project / "data" / "raw_sources" / "DS14_module_prerequisites.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    for row in rows:
        if row["record_id"] == "PRE-003":
            row["record_id"] = "PRE-002"
    path.write_text(json.dumps(rows), encoding="utf-8")
    report = run_flow(project)
    stages = {s["stage"]: s for s in report["stages"]}
    assert report["failed_stage"] == "governance_checkpoint"
    assert "'DS14': 2" in stages["governance_checkpoint"]["error"]
    assert stages["feature_store"]["status"] == "SKIPPED"
    assert not (project / "storage" / "feature_store").exists()


# ------------------------------------------------------------------ document-level RBAC
@pytest.mark.parametrize("identity", [Identity("LD_PARTNER", "LD-1"), Identity("EMPLOYEE", "EMP102")])
def test_promotion_notes_do_not_leak_through_search_or_reconciliations(flowed, identity):
    access = flowed["app"].access
    hits = access.search_documents(identity, "promotion readiness mentor notes resume", employee_id="EMP102", top_k=20)
    recons = access.get_reconciliations(identity, "EMP102")
    leaked = {h["source_id"] for h in hits} | {r["source_id"] for r in recons}
    assert not leaked & {"DS10", "DS26"}
    if identity.role == "LD_PARTNER":
        assert "DS02" not in leaked                       # resumes are personal data, not for L&D partners


def test_the_employees_manager_and_admin_still_see_promotion_notes(flowed):
    access = flowed["app"].access
    for who in (Identity("MANAGER", "MGR-502"), ADMIN):
        recons = access.get_reconciliations(who, "EMP102")
        assert {"DS10", "DS26"} <= {r["source_id"] for r in recons}


def test_withheld_rows_are_audited(flowed):
    flowed["app"].access.get_reconciliations(Identity("LD_PARTNER", "LD-AUDIT"), "EMP102")
    audit = (flowed["project"] / "logs" / "member3_access_audit.jsonl").read_text(encoding="utf-8")
    assert "ROWS_WITHHELD_BY_SOURCE_POLICY" in audit


# ------------------------------------------------------------------ human review flag
def test_a_decided_review_no_longer_flags_the_employee(tmp_path):
    project = _flow_project(tmp_path)
    app = build_secured_application(project)
    summary = app.run(dataset_version="v2.0.0", as_of=datetime(2026, 12, 7, tzinfo=timezone.utc))
    assert build_readiness_context(app, summary)["pending_review_employee_ids"] == {"EMP104"}
    queue = ReviewQueue(project / "logs" / "human_review_queue.jsonl")
    for item in queue.pending():
        queue.decide(ADMIN, item["review_id"], "RECONCILED_NO_ACTION", "Checked with the hiring panel")
    assert build_readiness_context(app, summary)["pending_review_employee_ids"] == set()


# ------------------------------------------------------------------ feature store governance
def test_governed_feature_reads_apply_rbac_and_withhold_derived_restricted_fields(flowed):
    store = UnifiedFeatureStore(flowed["project"] / "storage" / "feature_store")
    reader = GovernedFeatureAccess(flowed["app"].access, store)
    manager = reader.get_features(Identity("MANAGER", "MGR-502"), "EMP102")
    assert manager.promotion_readiness_gap_score is not None
    for who in (Identity("LD_PARTNER", "LD-1"), Identity("EMPLOYEE", "EMP102")):
        rec = reader.get_features(who, "EMP102")
        assert rec.promotion_readiness_gap_score is None and rec.feedback_strength_score is None
        assert "WITHHELD_FOR_ROLE:promotion_readiness_gap_score" in rec.readiness_flags
        assert rec.skill_gaps == manager.skill_gaps                    # non-restricted features are unchanged
    with pytest.raises(AccessDenied):
        reader.get_features(Identity("EMPLOYEE", "EMP101"), "EMP102")
    with pytest.raises(AccessDenied):
        reader.get_features_as_of(Identity("SME_REVIEWER", "SME-01"), "EMP102", "2026-12-07T09:00:00Z")
    # The project helper opens the same store; the point-in-time read returns the flow's snapshot.
    by_project = GovernedFeatureAccess.for_project(flowed["app"].access, flowed["project"])
    as_of = by_project.get_features_as_of(Identity("MANAGER", "MGR-502"), "EMP102", "2026-12-07T09:00:00Z")
    assert as_of is not None and as_of.prerequisite_order == manager.prerequisite_order


def test_erasure_reaches_the_feature_store_and_member4_logs(tmp_path):
    project = _flow_project(tmp_path)
    assert run_flow(project)["success"]
    app = build_secured_application(project)
    service = DataLifecycleService.for_pipeline(app.pipeline)
    dry = service.erase_employee(ADMIN, "EMP101", "Erasure request", dry_run=True)
    assert dry["stores"]["feature_store"]["online_feature_vectors"] == 1
    service.erase_employee(ADMIN, "EMP101", "Erasure request", dry_run=False)
    store = UnifiedFeatureStore(project / "storage" / "feature_store")
    assert store.get_online_features("EMP101") is None
    assert store.get_offline_features("EMP101", "2099-01-01T00:00:00Z") is None
    assert not list((project / "storage" / "feature_store").rglob("FEAT-EMP101-*.parquet"))
    assert store.get_online_features("EMP102") is not None                       # nobody else is touched
    for log in ("member4_feature_pipeline.jsonl", "pipeline_flow_report.json"):
        assert "EMP101" not in (project / "logs" / log).read_text(encoding="utf-8"), log


def test_retention_expires_old_feature_snapshots(flowed):
    service = DataLifecycleService.for_pipeline(flowed["app"].pipeline)
    report = service.apply_retention(ADMIN, now=datetime.now(timezone.utc) + timedelta(days=800), dry_run=True)
    assert report["FEATURE_STORE_SNAPSHOTS"]["expired"] >= 3
    assert service.apply_retention(ADMIN, dry_run=True)["FEATURE_STORE_SNAPSHOTS"]["expired"] == 0


def test_plan_history_is_governed_like_the_plan(flowed):
    oltp = flowed["app"].pipeline.oltp
    oltp.save_plan({"plan_id": "PLAN-H-EMP101", "employee_id": "EMP101", "track": "ONBOARDING",
                    "target_role_or_poc": "JD-AI-ENG", "weekly_bandwidth_hours": 6.0, "total_estimated_hours": 16.0,
                    "start_date": "2026-12-07", "target_end_date": "2027-01-04", "dataset_version": "v2.0.0"}, [], [])
    access = flowed["app"].access
    assert [v["plan_version"] for v in access.get_plan_history(Identity("MANAGER", "MGR-501"), "PLAN-H-EMP101")] == [1]
    with pytest.raises(AccessDenied):
        access.get_plan_history(Identity("EMPLOYEE", "EMP102"), "PLAN-H-EMP101")
