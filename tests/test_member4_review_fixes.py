"""Regression tests for the Member 4 issues found in the code review (each test reproduces the original failure)."""
from __future__ import annotations

import copy
import json
import shutil
from datetime import datetime, timezone

import pytest
from conftest import REPO_ROOT, build_project

from src.data_governance.composition import build_secured_application
from src.feature_engineering import (
    FeatureRecord, GovernedFeatureDataReader, LeakageViolationError, Member4FeatureService, PipelineRequest,
    PointInTimeLeakageGuard, UnifiedFeatureStore, UnifiedFeatureTransformer,
)
from src.feature_engineering.common import DEFAULT_DEMO_AS_OF, PointInTimeUnavailableError
from src.feature_engineering.reader import FEATURE_PIPELINE_IDENTITY as PIPELINE
from src.run_pipeline import run_flow

AS_OF_DT = datetime(2026, 12, 7, 9, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    project = build_project(tmp_path_factory.mktemp("m4_review"))
    app = build_secured_application(project)
    summary = app.run(dataset_version="v2.0.0", as_of=AS_OF_DT)
    reader = GovernedFeatureDataReader.from_secured_app(app, summary=summary)
    store = UnifiedFeatureStore(project / "storage" / "feature_store")
    return {"project": project, "reader": reader, "store": store,
            "service": Member4FeatureService(reader=reader, store=store)}


def _features(bundle, eid, as_of=DEFAULT_DEMO_AS_OF, **kwargs):
    req = PipelineRequest(employee_id=eid, scenario_type=bundle["employee"]["scenario_type"], as_of_timestamp=as_of)
    return UnifiedFeatureTransformer().transform(bundle, req, **kwargs)


# ------------------------------------------------------------------ rollback / reproducibility
def test_offline_lookup_follows_the_latest_save_not_the_first_computation(tmp_path, env):
    """Data A -> data B -> back to A: the lookup must return A again (it used to keep returning B)."""
    store = UnifiedFeatureStore(tmp_path / "fs")
    a = env["service"].serve_online(employee_id="EMP101", identity=PIPELINE)
    b = FeatureRecord(**{**a.to_dict(), "feature_id": a.feature_id + "-B", "weekly_available_learning_hours": 5.0,
                         "computed_at": "2030-01-01T00:00:00Z"})
    store.save_offline(a)
    store.save_offline(b)
    assert store.get_offline_features("EMP101", DEFAULT_DEMO_AS_OF).feature_id == b.feature_id
    store.save_offline(a)                                                      # rollback: identical values again
    assert store.get_offline_features("EMP101", DEFAULT_DEMO_AS_OF).feature_id == a.feature_id
    df = store.get_training_dataframe("2099-12-31T23:59:59Z")
    assert list(df["feature_id"]) == [a.feature_id]                            # one current row per key
    # history is kept: both immutable snapshots are still stored
    with store._connect_offline() as conn:
        assert conn.execute("SELECT count(*) FROM offline_feature_snapshots").fetchone()[0] == 2


def test_flow_survives_a_data_correction_and_its_rollback(tmp_path):
    project = build_project(tmp_path)
    shutil.copytree(REPO_ROOT / "config", project / "config")
    calendar = project / "data" / "raw_sources" / "DS20_calendar_availability.json"
    original = calendar.read_text(encoding="utf-8")
    assert run_flow(project)["success"]
    corrected = json.loads(original)
    for row in corrected:
        if row["employee_id"] == "EMP101":
            row["weekly_available_hours"] = 5.0
    calendar.write_text(json.dumps(corrected), encoding="utf-8")
    assert run_flow(project)["success"]
    calendar.write_text(original, encoding="utf-8")
    third = run_flow(project)                                  # used to fail: offline_online_parity
    assert third["success"], third["failed_stage"]
    features = {s["stage"]: s for s in third["stages"]}["feature_store"]["output"]["features"]
    assert features["EMP101"]["weekly_available_learning_hours"] == 6.0


def test_stores_written_before_the_pointer_table_are_backfilled(tmp_path, env):
    store = UnifiedFeatureStore(tmp_path / "fs")
    rec = env["service"].serve_online(employee_id="EMP102", identity=PIPELINE)
    store.save_offline(rec)
    with store._connect_offline() as conn:
        conn.execute("DELETE FROM offline_snapshot_pointer")      # simulate an old store
    reopened = UnifiedFeatureStore(tmp_path / "fs")
    assert reopened.get_offline_features("EMP102", DEFAULT_DEMO_AS_OF).feature_id == rec.feature_id


# ------------------------------------------------------------------ point-in-time correctness
def test_a_future_dated_poc_assignment_is_invisible_at_an_earlier_cut_off(env):
    """DS12 rows used to lose their timestamp in Silver, so the guard kept them at any cut-off."""
    bundle, _ = env["reader"].load_clean_bundle("EMP103", PIPELINE)
    assert all(r.get("event_timestamp") for r in bundle["tech_stack_assignments"])   # Silver now keeps it
    base = _features(bundle, "EMP103")
    later = copy.deepcopy(bundle)
    later["tech_stack_assignments"].append({
        "stack_assignment_id": "STK-LATER", "employee_id": "EMP103", "assignment_name": "Later PoC",
        "current_stack_json": "[]", "target_stack_json": '["Rust"]', "ramp_up_urgency": "CRITICAL",
        "target_delivery_date": "2027-01-10", "event_timestamp": "2026-12-20T00:00:00Z"})
    assert _features(later, "EMP103").to_dict() | {"feature_id": "", "computed_at": ""} == \
        base.to_dict() | {"feature_id": "", "computed_at": ""}


def test_a_profile_recorded_after_the_cut_off_is_refused_not_used(env):
    """A later profile (skills added after training) used to turn a backtest into match=1.0 / 0 gaps."""
    bundle, _ = env["reader"].load_clean_bundle("EMP101", PIPELINE)
    later = copy.deepcopy(bundle)
    later["employee"]["existing_skills_json"] = json.dumps(["Python", "SQL", "ML", "Git", "Docker"])
    later["employee"]["event_timestamp"] = "2027-01-20T09:00:00Z"
    with pytest.raises(PointInTimeUnavailableError):
        _features(later, "EMP101")


def test_backtest_before_the_profile_existed_blocks_instead_of_computing(env):
    bundle, _ = env["reader"].load_clean_bundle("EMP103", PIPELINE)       # EMP103 profile 2026-12-01, EMP102 profile 2026-11-20
    with pytest.raises(PointInTimeUnavailableError):
        _features(bundle, "EMP103", as_of="2026-11-25T09:00:00Z")
    batch = env["service"].materialize_batch_offline(
        identity=PIPELINE, as_of_timestamp="2026-11-25T09:00:00Z", employee_ids=["EMP102", "EMP103"],
        also_sync_online=False)
    assert "EMP103" in batch["blocked"] and batch["blocked"]["EMP103"].startswith("POINT_IN_TIME_UNAVAILABLE")
    assert "EMP102" in batch["materialized"]                               # the batch continues


def test_a_jd_version_not_yet_in_force_is_not_used(env):
    bundle, _ = env["reader"].load_clean_bundle("EMP102", PIPELINE)
    base = _features(bundle, "EMP102")
    future_jd = copy.deepcopy(bundle)
    future_jd["target_jd"] = [{**bundle["target_jd"][0], "jd_version": "v3.0", "effective_from": "2027-03-01",
                               "event_timestamp": "2027-01-15T00:00:00Z",
                               "required_skills_json": '["Kubernetes"]'}] + bundle["target_jd"]
    assert _features(future_jd, "EMP102").skill_gaps == base.skill_gaps


def test_undated_temporal_rows_are_dropped_and_rejected_in_strict_mode(env):
    guard = PointInTimeLeakageGuard()
    rows = [{"delivery_id": "D1"}, {"delivery_id": "D2", "completed_date": "2026-01-01"}]
    kept, stats = guard.filter_pit_records(rows, DEFAULT_DEMO_AS_OF, require_timestamp=True)
    assert [r["delivery_id"] for r in kept] == ["D2"] and stats["excluded_undated"] == 1
    with pytest.raises(LeakageViolationError):
        guard.filter_pit_records(rows, DEFAULT_DEMO_AS_OF, require_timestamp=True, raise_on_future=True)
    assert not guard.verify_clean(rows, DEFAULT_DEMO_AS_OF, require_timestamp=True)


def test_leakage_audit_now_probes_profile_assignment_jd_and_undated_paths(env):
    audit = env["service"].audit_temporal_leakage_prevention(identity=PIPELINE)
    assert audit["passed"], audit
    assert audit["future_profile_rejected"] and audit["outcome_perturbation_invariant"]


# ------------------------------------------------------------------ plan modules trace to gaps
def test_skills_already_held_never_select_a_module(env):
    """Week-1 notes mention ML/Git/Docker; an employee who already holds them used to get all three modules anyway."""
    bundle, _ = env["reader"].load_clean_bundle("EMP101", PIPELINE)
    skilled = copy.deepcopy(bundle)
    skilled["employee"]["existing_skills_json"] = json.dumps(["Python", "SQL", "ML", "Git", "Docker"])
    f = _features(skilled, "EMP101")
    assert (f.skill_match_rate, f.missing_skill_count) == (1.0, 0)
    assert f.prerequisite_order == [] and f.total_required_learning_hours == 0.0


def test_every_selected_module_covers_a_gap_or_is_a_prerequisite(env):
    for eid in ("EMP101", "EMP102", "EMP103"):
        bundle, _ = env["reader"].load_clean_bundle(eid, PIPELINE)
        f = _features(bundle, eid)
        gaps = {g["skill_name"] for g in f.skill_gaps if g["gap"]}
        modules = {m["module_id"]: m for m in bundle["learning_modules"]}
        prereqs = {p for mid in f.prerequisite_order for p in json.loads(modules[mid]["prerequisites_json"])}
        for mid in f.prerequisite_order:
            covers = set(json.loads(modules[mid]["skills_covered_json"]))
            assert covers & gaps or mid in prereqs, (eid, mid)


def test_unverified_brief_skills_never_pull_a_module_from_another_track(env):
    bundle, _ = env["reader"].load_clean_bundle("EMP103", PIPELINE)
    noisy = copy.deepcopy(bundle)
    noisy["reconciliations"].append({**bundle["reconciliations"][0], "reconciliation_id": "REC-NOISE",
                                     "inferred_skills_json": '["Cloud"]', "reconciliation_status": "WORKSTACK_DELTA"})
    f = _features(noisy, "EMP103")
    assert "MOD-CLOUD-201" not in f.prerequisite_order
    assert "Cloud" in f.uncovered_gap_skills and "SK-CLOUD" in f.unknown_skill_ids


def test_a_formal_gap_may_borrow_another_tracks_module_but_it_is_flagged(env):
    bundle, _ = env["reader"].load_clean_bundle("EMP103", PIPELINE)
    needs_cloud = copy.deepcopy(bundle)
    needs_cloud["tech_stack_assignments"][0]["target_stack_json"] = '["Python", "LangChain", "GCP", "Cloud"]'
    f = _features(needs_cloud, "EMP103")
    assert "MOD-CLOUD-201" in f.prerequisite_order and f.cross_track_module_ids == ["MOD-CLOUD-201"]


def test_unknown_skill_ids_lists_unverified_week1_requirements(env):
    bundle, _ = env["reader"].load_clean_bundle("EMP101", PIPELINE)
    f = _features(bundle, "EMP101")
    assert f.unknown_skill_ids == sorted([
        "SK-AGILE-TRIAGE", "SK-DVC-MODEL-REGISTRY", "SK-MODEL-DRIFT-MONITORING",
        "SK-STAKEHOLDER-COMMUNICATION", "SK-TECHNICAL-DOCUMENTATION"])
    assert f.missing_skill_count == 3                                  # unknowns are never counted as confirmed gaps


def test_transformation_hash_covers_member2_embedding(monkeypatch):
    import src.data_ingestion.storage.vector_store as vs
    before = UnifiedFeatureTransformer._compute_transformation_hash()
    monkeypatch.setattr(vs, "EMBEDDING_DIM", 128)
    assert UnifiedFeatureTransformer._compute_transformation_hash() != before
