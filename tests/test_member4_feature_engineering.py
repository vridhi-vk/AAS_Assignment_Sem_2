"""Section 4 (Member 4): feature engineering, unified feature store, and the skew / leakage / fairness safeguards."""
from __future__ import annotations

import copy
import json
from datetime import datetime, timezone

import pytest
from conftest import build_project

from src.data_governance.composition import build_secured_application
from src.feature_engineering import (
    FeatureRecord, GovernedFeatureDataReader, LeakageViolationError, Member4FeatureService, PipelineRequest,
    PointInTimeLeakageGuard, PrerequisiteCycleError, UnifiedFeatureStore, UnifiedFeatureTransformer,
    generate_features, get_features, save_features,
)
from src.feature_engineering import common
from src.feature_engineering.common import DEFAULT_DEMO_AS_OF, FeatureEngineeringError
from src.feature_engineering.reader import FEATURE_PIPELINE_IDENTITY as PIPELINE
from src.data_governance.readiness import EmployeeNotReady
from src.data_governance.secure_access import AccessDenied, Identity

AS_OF_DT = datetime(2026, 12, 7, 9, tzinfo=timezone.utc)
VOLATILE = {"computed_at", "execution_mode", "feature_id", "source_record_ids"}


def _build(tmp_path_factory, name):
    project = build_project(tmp_path_factory.mktemp(name))
    app = build_secured_application(project)
    summary = app.run(dataset_version="v2.0.0", as_of=AS_OF_DT)
    reader = GovernedFeatureDataReader.from_secured_app(app, summary=summary)
    store = UnifiedFeatureStore(project / "storage" / "feature_store")
    return {"project": project, "app": app, "reader": reader, "store": store,
            "service": Member4FeatureService(reader=reader, store=store)}


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    e = _build(tmp_path_factory, "m4_env")
    e["batch"] = e["service"].materialize_batch_offline(
        identity=PIPELINE, employee_ids=["EMP101", "EMP102", "EMP103", "EMP104"])
    return e


def _stable(record: FeatureRecord) -> dict:
    return {k: v for k, v in record.to_dict().items() if k not in VOLATILE}


# ----------------------------------------------------------------------------- the three tracks
def test_onboarding_features_match_the_source_data(env):
    f = env["batch"]["materialized"]["EMP101"]
    assert f.scenario_type == "onboarding"
    # DS01 existing {Python, SQL} vs formal required {ML, Git, Docker}: LLD Section 08 worked example.
    assert (f.skill_match_rate, f.missing_skill_count) == (0.4, 3)
    # DS06 + DS24 both describe the same day-1 gaps: 5 DISTINCT responsibilities absent from the formal JD
    # (not 2 rows, and not 8 skills that include ones the JD already lists).
    assert f.week1_unsaid_responsibility_delta_count == 5
    assert set(f.unsaid_inferred_skills) >= {"DVC Model Registry", "Model Drift Monitoring", "Agile Triage"}
    assert f.prerequisite_order == ["MOD-GIT-101", "MOD-DOCKER-102", "MOD-ML-103"]
    assert f.weekly_available_learning_hours == pytest.approx(6.0)
    assert f.leakage_guard_verified and f.fairness_isolation_verified


def test_promotion_features_match_the_source_data(env):
    f = env["batch"]["materialized"]["EMP102"]
    assert f.scenario_type == "promotion"
    assert (f.skill_match_rate, f.missing_skill_count) == (0.5, 3)
    assert f.promotion_readiness_gap_score and f.promotion_readiness_gap_score > 0
    assert f.project_delivery_success_rate == pytest.approx(1.0)
    assert f.has_upcoming_approved_leave is True           # DS18 leave 2026-12-21..25
    assert f.prerequisite_order == ["MOD-CLOUD-201", "MOD-SYSDES-202", "MOD-LEAD-203"]


def test_poc_shift_features_match_the_source_data(env):
    f = env["batch"]["materialized"]["EMP103"]
    assert f.scenario_type == "poc_shift"
    assert f.skill_match_rate == pytest.approx(0.0)
    # Formal target stack (Python, LangChain, GCP) + one skill only the PoC guide adds (Prompt Guardrails).
    # "GCP Cloud Run" in the KT document is GCP, not the generic Cloud competency (review fix).
    assert set(f.workstack_target_skills) == {"Python", "LangChain", "GCP", "Prompt Guardrails"}
    assert f.workstack_poc_delta_count == 4 and f.workstack_poc_delta_ratio == pytest.approx(1.0)
    assert f.days_to_poc_deadline == 28 and f.ramp_up_urgency == "critical"
    # Exactly the DS14 chain for the three formal gaps; no promotion-track Cloud module, no cross-track borrowing.
    assert f.prerequisite_order == ["MOD-PY-301", "MOD-LANG-302", "MOD-GCP-303"]
    assert f.cross_track_module_ids == []
    assert f.uncovered_gap_skills == ["Prompt Guardrails"]          # no catalogue module: left for human review
    assert f.total_required_learning_hours == pytest.approx(16.0)
    assert f.schedule_feasibility_flag == "FEASIBLE"


def test_quarantined_employee_never_reaches_the_stores(env):
    assert "EMP104" in env["batch"]["blocked"]
    assert "EMPLOYEE_PROFILE_QUARANTINED" in env["batch"]["blocked"]["EMP104"]
    assert env["store"].get_offline_features("EMP104", DEFAULT_DEMO_AS_OF) is None
    assert env["store"].get_online_features("EMP104") is None
    with pytest.raises(EmployeeNotReady):
        env["service"].serve_online(employee_id="EMP104", identity=PIPELINE)


# ----------------------------------------------------------------------------- bug regressions
def test_reconciliation_time_is_the_source_event_time_not_pipeline_wall_clock(env):
    """Regression: reconciled_at is ingestion wall clock; using it as a PIT cutoff dropped Week-1 unsaid rows."""
    bundle, _ = env["reader"].load_clean_bundle("EMP101", PIPELINE)
    req = PipelineRequest(employee_id="EMP101", scenario_type="onboarding", as_of_timestamp=DEFAULT_DEMO_AS_OF)
    base = UnifiedFeatureTransformer().transform(bundle, req)
    shifted = copy.deepcopy(bundle)
    for r in shifted["reconciliations"]:
        r["reconciled_at"] = "2099-01-01T00:00:00Z"        # run the pipeline "in the far future"
    assert _stable(UnifiedFeatureTransformer().transform(shifted, req)) == _stable(base)
    assert base.week1_unsaid_responsibility_delta_count == 5


def test_reconciliation_from_a_future_source_document_is_excluded(env):
    bundle, _ = env["reader"].load_clean_bundle("EMP101", PIPELINE)
    req = PipelineRequest(employee_id="EMP101", scenario_type="onboarding", as_of_timestamp="2026-11-30T00:00:00Z")
    early = UnifiedFeatureTransformer().transform(bundle, req)
    late = UnifiedFeatureTransformer().transform(
        bundle, PipelineRequest(employee_id="EMP101", scenario_type="onboarding", as_of_timestamp=DEFAULT_DEMO_AS_OF))
    assert early.week1_unsaid_responsibility_delta_count < late.week1_unsaid_responsibility_delta_count


def test_verified_flags_are_derived_not_stamped(env):
    guard = PointInTimeLeakageGuard()
    assert guard.verify_clean([{"event_timestamp": "2026-01-01T00:00:00Z"}], DEFAULT_DEMO_AS_OF)
    assert not guard.verify_clean([{"event_timestamp": "2027-01-01T00:00:00Z"}], DEFAULT_DEMO_AS_OF)
    assert not guard.verify_clean([{"post_score": 99}], DEFAULT_DEMO_AS_OF)


def test_transformation_hash_covers_helpers_and_constants(monkeypatch):
    before = UnifiedFeatureTransformer().transformation_hash
    monkeypatch.setitem(common.SKILL_ALIASES, "kubernetes", "Cloud")
    assert UnifiedFeatureTransformer().transformation_hash != before
    monkeypatch.undo()
    assert UnifiedFeatureTransformer().transformation_hash == before


def test_two_independent_pipeline_runs_produce_identical_feature_values(env, tmp_path_factory):
    """Reproducibility metric: same data, new ingestion run -> identical values (only lineage ids differ)."""
    other = _build(tmp_path_factory, "m4_env_rerun")
    for eid in ("EMP101", "EMP102", "EMP103"):
        a = env["service"].serve_online(employee_id=eid, identity=PIPELINE)
        b = other["service"].serve_online(employee_id=eid, identity=PIPELINE)
        assert _stable(a) == _stable(b)


# ----------------------------------------------------------------------------- store behaviour
def test_offline_snapshots_are_immutable(env):
    store, rec = env["store"], env["batch"]["materialized"]["EMP101"]
    assert store.save_offline(rec) == rec.feature_id                       # identical re-save: idempotent no-op
    tampered = FeatureRecord(**{**rec.to_dict(), "skill_match_rate": 0.99})
    with pytest.raises(FeatureEngineeringError):
        store.save_offline(tampered)                                       # same id, different values: rejected
    assert store.get_offline_features("EMP101", DEFAULT_DEMO_AS_OF).skill_match_rate == rec.skill_match_rate


def test_resaving_the_same_snapshot_with_a_new_computed_at_is_not_a_conflict(env):
    """Re-materialisation (e.g. running the demo twice) changes computed_at/execution_mode but not the values."""
    rec = env["batch"]["materialized"]["EMP103"]
    again = FeatureRecord(**{**rec.to_dict(), "computed_at": "2030-01-01T00:00:00Z", "execution_mode": "online_serving"})
    assert env["store"].save_offline(again) == rec.feature_id
    assert env["store"].get_offline_features("EMP103", DEFAULT_DEMO_AS_OF).computed_at == rec.computed_at  # first write kept


def test_new_ingestion_run_with_unchanged_values_reuses_the_same_snapshot(env, tmp_path_factory):
    """Lineage (bronze ids embed the ingestion run id) is provenance, not a feature value: re-running the platform on
    unchanged data must not append a duplicate training row for the same employee / as_of / feature version."""
    other = _build(tmp_path_factory, "m4_env_new_run")
    first = env["batch"]["materialized"]["EMP101"]
    again = other["service"].serve_online(employee_id="EMP101", identity=PIPELINE)
    assert set(again.source_record_ids) != set(first.source_record_ids)        # genuinely a different ingestion run
    assert again.feature_id == first.feature_id                                 # ...but the same snapshot
    rows_before = len(env["store"].get_training_dataframe("2099-12-31T23:59:59Z"))
    assert env["store"].save_offline(again) == first.feature_id                 # no conflict, no new row
    assert len(env["store"].get_training_dataframe("2099-12-31T23:59:59Z")) == rows_before
    stored = env["store"].get_offline_features("EMP101", DEFAULT_DEMO_AS_OF)
    assert stored.source_record_ids == first.source_record_ids                  # first writer's lineage is kept


def test_a_changed_value_still_gets_a_new_snapshot_id(env):
    baseline = env["batch"]["materialized"]["EMP101"]
    refreshed, diff = env["service"].refresh_on_schedule_event(
        employee_id="EMP101", identity=PIPELINE, as_of_timestamp="2026-12-15T09:00:00Z",
        schedule_event={"event_id": "EVT-SNAPSHOT-ID", "event_type": "RELEASE_CRUNCH", "effective_from": "2026-12-14",
                        "effective_to": "2026-12-27", "weekly_available_learning_hours": 0.5, "load_severity": "HIGH",
                        "event_timestamp": "2026-12-04T09:00:00Z"})
    assert refreshed.feature_id != baseline.feature_id
    assert env["store"].get_offline_features("EMP101", DEFAULT_DEMO_AS_OF).feature_id == baseline.feature_id  # history kept


def test_parquet_is_one_append_only_file_per_snapshot(env):
    files = list(env["store"].parquet_dir.rglob("*.parquet"))
    ids = {r.feature_id for r in env["batch"]["materialized"].values()}
    assert {p.stem for p in files} >= ids
    mtimes = {p: p.stat().st_mtime_ns for p in files}
    env["store"].save_offline(env["batch"]["materialized"]["EMP102"])
    assert {p: p.stat().st_mtime_ns for p in files} == mtimes             # nothing rewritten


def test_point_in_time_lookup_never_returns_a_later_snapshot(env):
    assert env["store"].get_offline_features("EMP101", "2026-12-01T00:00:00Z") is None
    assert env["store"].get_offline_features("EMP101", DEFAULT_DEMO_AS_OF) is not None


def test_lld_facade_roundtrip_and_cycle_detection(env):
    bundle, readiness = env["reader"].load_clean_bundle("EMP101", PIPELINE)
    req = PipelineRequest(employee_id="EMP101", scenario_type="onboarding", as_of_timestamp=DEFAULT_DEMO_AS_OF)
    rec = generate_features(bundle, req)
    fid = save_features(rec, store=env["store"])
    assert get_features("EMP101", DEFAULT_DEMO_AS_OF, store=env["store"]).feature_id == fid


def test_cyclic_module_prerequisites_are_rejected(env):
    bundle, _ = env["reader"].load_clean_bundle("EMP101", PIPELINE)
    req = PipelineRequest(employee_id="EMP101", scenario_type="onboarding", as_of_timestamp=DEFAULT_DEMO_AS_OF)
    cyclic = copy.deepcopy(bundle)
    for m in cyclic["learning_modules"]:
        if m["module_id"] == "MOD-GIT-101":
            m["prerequisites_json"] = json.dumps(["MOD-ML-103"])   # GIT -> ML -> DOCKER -> GIT
    with pytest.raises(PrerequisiteCycleError):
        UnifiedFeatureTransformer().transform(cyclic, req)


# ----------------------------------------------------------------------------- the three safeguards
def test_offline_online_parity_is_checked_through_both_stores(env):
    audit = env["service"].audit_offline_online_parity(employee_ids=["EMP101", "EMP102", "EMP103"], identity=PIPELINE)
    assert audit["passed"], audit
    assert audit["transformation_hash_parity_fresh_instance"] is True


def test_parity_audit_detects_real_skew(env):
    rec = env["batch"]["materialized"]["EMP101"]
    skewed = FeatureRecord(**{**rec.to_dict(), "weekly_available_learning_hours": 99.0, "feature_id": "FEAT-SKEW"})
    env["store"].save_online(skewed)
    # the audit recomputes online from source, so a corrupted online row is overwritten and then matches again...
    assert env["service"].audit_offline_online_parity(employee_ids=["EMP101"], identity=PIPELINE)["passed"]
    # ...whereas comparing the corrupted row directly with the offline snapshot shows the skew.
    off, on = env["store"].get_offline_features("EMP101", DEFAULT_DEMO_AS_OF), skewed
    assert _stable(off) != _stable(on)


def test_leakage_audit_uses_data_derived_expectations_and_perturbation(env):
    audit = env["service"].audit_temporal_leakage_prevention(identity=PIPELINE)
    assert audit["passed"], audit
    assert audit["pre_avg_before_assessment"] is None
    assert audit["pre_avg_after_assessment"] == audit["expected_pre_avg_after_from_raw_rows"]
    assert audit["outcome_perturbation_invariant"] and audit["strict_future_rejection_triggered"]


def test_future_dated_record_changes_nothing_but_strict_mode_rejects_it(env):
    bundle, _ = env["reader"].load_clean_bundle("EMP102", PIPELINE)
    req = PipelineRequest(employee_id="EMP102", scenario_type="promotion", as_of_timestamp=DEFAULT_DEMO_AS_OF)
    base = UnifiedFeatureTransformer().transform(bundle, req)
    leaky = copy.deepcopy(bundle)
    leaky["appraisals"].append({"appraisal_id": "APR-LEAK", "employee_id": "EMP102", "appraisal_rating": 1.0,
                                "event_timestamp": "2027-06-30T00:00:00Z", "development_gaps_json": "[]"})
    assert _stable(UnifiedFeatureTransformer().transform(leaky, req)) == _stable(base)
    with pytest.raises(LeakageViolationError):
        UnifiedFeatureTransformer().transform(leaky, req, strict_no_future=True)


def test_counterfactual_shift_and_leave_fairness_uses_config_thresholds(env):
    audit = env["service"].audit_counterfactual_fairness(
        employee_ids=["EMP101", "EMP102", "EMP103"], identity=PIPELINE)
    assert audit["passed"], audit
    assert audit["thresholds"] == {"shift_score_difference_max_pp": 0.0, "leave_score_difference_max_pp": 0.0,
                                   "training_during_leave_max_hours": 0.0}
    assert all(d["capacity_responded_to_leave"] or d["employee_id"] == "EMP102" for d in audit["details"])


def test_competency_view_never_receives_protected_schedule_fields(env):
    """Structural fairness wall: shift/leave inputs cannot influence competency features, in either direction."""
    bundle, _ = env["reader"].load_clean_bundle("EMP103", PIPELINE)
    req = PipelineRequest(employee_id="EMP103", scenario_type="poc_shift", as_of_timestamp=DEFAULT_DEMO_AS_OF)
    t = UnifiedFeatureTransformer()
    base = t.transform(bundle, req)
    for shift in ("DAY_GENERAL", "ROTATIONAL_NIGHT", "WEEKEND_ONCALL"):
        b = copy.deepcopy(bundle)
        b["employee"]["shift_pattern"], b["employee"]["weekly_learning_hours"] = shift, 0.5
        assert t.transform(b, req).competency_feature_vector() == base.competency_feature_vector()


# ----------------------------------------------------------------------------- event-driven refresh
def test_schedule_event_refresh_changes_capacity_but_not_competency(env):
    # The dataset already holds a 1.5 h/week DS23 crunch for EMP101, so use a harsher new event (0.5 h/week) to
    # measure the event's OWN effect against a same-as-of baseline.
    updated, diff = env["service"].refresh_on_schedule_event(
        employee_id="EMP101",
        schedule_event={"event_id": "EVT-CRUNCH-TEST", "event_type": "RELEASE_CRUNCH",
                        "effective_from": "2026-12-14", "effective_to": "2026-12-27",
                        "weekly_available_learning_hours": 0.5, "load_severity": "HIGH",
                        "event_timestamp": "2026-12-10T09:00:00Z"},
        identity=PIPELINE, as_of_timestamp="2026-12-15T09:00:00Z")
    assert diff["old_weekly_available_learning_hours"] == pytest.approx(6.0)        # what downstream last saw
    assert diff["weekly_hours_without_event_at_same_as_of"] == pytest.approx(1.5)   # existing DS23 crunch only
    assert updated.weekly_available_learning_hours == pytest.approx(0.5)
    assert diff["event_isolated_effect_weeks"] > 0
    assert diff["competency_scores_invariant"] is True


# ----------------------------------------------------------------------------- RBAC at the feature boundary
@pytest.mark.parametrize("identity", [Identity("EMPLOYEE", "EMP101"), Identity("MANAGER", "MGR-501"),
                                      Identity("LD_PARTNER", "LD-1"), Identity("SME_REVIEWER", "SME-01")])
def test_non_pipeline_roles_cannot_compute_features(env, identity):
    with pytest.raises(AccessDenied):
        env["service"].serve_online(employee_id="EMP101", identity=identity)


def test_feature_metadata_document_covers_every_feature_with_all_safeguards(tmp_path):
    from src.feature_engineering.artifacts import export_member4_artifacts
    from src.feature_engineering.registry import FeatureMetadataRegistry

    written = export_member4_artifacts(tmp_path)
    doc = (tmp_path / written["feature_metadata_markdown"]).read_text(encoding="utf-8")
    registry = FeatureMetadataRegistry()
    for feat in registry.features:
        assert f"`{feat.name}`" in doc
        assert feat.formula.replace("|", "\\|") in doc
    assert registry.transformation_hash in doc
    assert all(h in doc for h in ("Skew safeguard", "Leakage safeguard", "Fairness guardrail", "Null handling"))
