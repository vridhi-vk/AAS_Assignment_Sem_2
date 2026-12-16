"""End-to-end flow: ingestion -> quality gate -> governance checkpoint -> feature store -> schedule refresh."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from conftest import REPO_ROOT, build_project

from src import run_pipeline
from src.feature_engineering import UnifiedFeatureStore
from src.run_pipeline import DEFAULT_STAGES, FAILED, SKIPPED, SUCCESS, StageFailed, StageSpec, run_flow

STAGE_NAMES = [
    "preflight", "ingestion_quality_gate", "governance_checkpoint", "feature_store", "schedule_event_refresh",
    "plan_generation", "schedule_event_listener", "observability",
]


def _flow_project(base: Path) -> Path:
    project = build_project(base)
    shutil.copytree(REPO_ROOT / "config", project / "config")
    return project


def _by_stage(report):
    return {s["stage"]: s for s in report["stages"]}


def _log_events(project: Path):
    lines = (project / "logs" / "pipeline_flow.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


@pytest.fixture(scope="module")
def flow(tmp_path_factory):
    project = _flow_project(tmp_path_factory.mktemp("flow"))
    report = run_flow(project, save_evidence=True)
    return {"project": project, "report": report}


# ------------------------------------------------------------------------------------- happy path
def test_all_stages_run_in_the_documented_order_and_succeed(flow):
    report = flow["report"]
    assert [s["stage"] for s in report["stages"]] == STAGE_NAMES
    assert [s["status"] for s in report["stages"]] == [SUCCESS] * len(STAGE_NAMES)
    assert report["success"] is True and report["failed_stage"] is None


def test_each_stage_is_attributed_to_its_owner(flow):
    owners = {s["stage"]: s["owner"] for s in flow["report"]["stages"]}
    assert owners["ingestion_quality_gate"] == "Member 2 + Member 3"
    assert owners["governance_checkpoint"] == "Member 3"
    assert owners["feature_store"] == owners["schedule_event_refresh"] == "Member 4"


def test_governance_hands_exactly_the_cleared_employees_to_feature_engineering(flow):
    out = _by_stage(flow["report"])
    gov, feat = out["governance_checkpoint"]["output"], out["feature_store"]["output"]
    assert gov["ready_employee_ids"] == feat["materialized_employee_ids"] == ["EMP101", "EMP102", "EMP103"]
    assert gov["quarantined_employee_ids"] == ["EMP104"]
    assert set(feat["blocked_employees"]) == {"EMP104"}
    assert "EMPLOYEE_PROFILE_QUARANTINED" in feat["blocked_employees"]["EMP104"]


def test_ingestion_output_feeds_the_governance_decision(flow):
    ing = _by_stage(flow["report"])["ingestion_quality_gate"]["output"]
    assert ing["sources_ingested"] == 27
    assert ing["quarantined_records"] > 0
    assert ing["source_completeness_status"] == "READY"


def test_every_safeguard_audit_passed_and_features_match_the_known_values(flow):
    feat = _by_stage(flow["report"])["feature_store"]["output"]
    assert feat["audits"] == {
        "offline_online_parity": True, "temporal_leakage_prevention": True, "counterfactual_fairness": True,
    }
    f = feat["features"]
    assert (f["EMP101"]["skill_match_rate"], f["EMP101"]["missing_skill_count"]) == (0.4, 3)
    assert f["EMP102"]["skill_match_rate"] == 0.5
    assert f["EMP103"]["ramp_up_urgency"] == "critical"
    assert f["EMP101"]["prerequisite_order"] == ["MOD-GIT-101", "MOD-DOCKER-102", "MOD-ML-103"]


def test_quarantined_employee_never_reaches_the_feature_store(flow):
    store = UnifiedFeatureStore(flow["project"] / "storage" / "feature_store")
    assert "EMP104" not in store.list_online_employee_ids()
    df = store.get_training_dataframe("2099-12-31T23:59:59Z")
    assert set(df["employee_id"]) == {"EMP101", "EMP102", "EMP103"}


def test_schedule_event_changes_capacity_but_not_competency(flow):
    refresh = _by_stage(flow["report"])["schedule_event_refresh"]["output"]
    assert refresh["events_processed"] == 1 and refresh["event_id"] == "EVT-SCH-EMP101"   # read from DS23, not a literal
    assert (refresh["weekly_hours_before"], refresh["weekly_hours_after"]) == (6.0, 1.5)
    # the event's OWN effect, same day: the DS21 sprint crunch alone leaves 2.0 h/week, the DS23 change makes it 1.5
    assert refresh["weekly_hours_without_event"] == 2.0
    assert refresh["event_changed_capacity"] is True and refresh["event_isolated_effect_weeks"] > 0
    assert refresh["competency_scores_invariant"] is True
    # the online store is restored to the baseline vector afterwards
    store = UnifiedFeatureStore(flow["project"] / "storage" / "feature_store")
    assert store.get_online_features("EMP101", "1.0.0").weekly_available_learning_hours == 6.0


def test_stage_log_has_a_started_completed_pair_per_stage_in_order(flow):
    events = _log_events(flow["project"])
    assert {e["run_id"] for e in events} == {flow["report"]["flow_run_id"]}
    assert [(e["stage"], e["event_type"]) for e in events] == [
        (name, kind) for name in STAGE_NAMES for kind in ("STAGE_STARTED", "STAGE_COMPLETED")
    ]


def test_reports_are_written_and_carry_no_restricted_text(flow):
    project = flow["project"]
    for path in (project / "logs" / "pipeline_flow_report.json", project / "evidence" / "pipeline" / "flow_report.json",
                 project / "evidence" / "pipeline" / "feature_report.json"):
        text = path.read_text(encoding="utf-8")
        json.loads(text)  # valid JSON
        assert "raw_notes" not in text, path.name
    log_text = (project / "logs" / "pipeline_flow.jsonl").read_text(encoding="utf-8")
    assert "raw_notes" not in log_text
    assert json.loads((project / "evidence" / "pipeline" / "flow_report.json").read_text())["success"] is True


def test_running_the_flow_twice_is_idempotent(tmp_path):
    project = _flow_project(tmp_path)
    first, second = run_flow(project), run_flow(project)
    assert first["success"] and second["success"]
    assert first["flow_run_id"] != second["flow_run_id"]
    assert (_by_stage(first)["feature_store"]["output"]["features"]
            == _by_stage(second)["feature_store"]["output"]["features"])
    store = UnifiedFeatureStore(project / "storage" / "feature_store")
    df = store.get_training_dataframe("2099-12-31T23:59:59Z")
    # 3 baselines + the one post-event EMP101 snapshot (on the day the DS23 crunch takes effect); a second run adds nothing
    assert sorted(zip(df["employee_id"], df["as_of_timestamp"])) == [
        ("EMP101", "2026-12-07T09:00:00Z"), ("EMP101", "2026-12-14T09:00:00Z"),
        ("EMP102", "2026-12-07T09:00:00Z"), ("EMP103", "2026-12-07T09:00:00Z"),
    ]


def test_refresh_happens_when_the_ds23_event_takes_effect(tmp_path):
    report = run_flow(_flow_project(tmp_path), as_of="2026-12-08T09:00:00Z")
    assert report["success"] and report["as_of_timestamp"] == "2026-12-08T09:00:00Z"
    refresh = _by_stage(report)["schedule_event_refresh"]["output"]
    # DS23 crunch starts 2026-12-14: evaluated on that day at the flow's time of day
    assert refresh["refresh_as_of_timestamp"] == "2026-12-14T09:00:00Z"


def test_an_as_of_inside_the_event_window_refreshes_at_the_flow_as_of(tmp_path):
    report = run_flow(_flow_project(tmp_path), as_of="2026-12-16T09:00:00Z")
    refresh = _by_stage(report)["schedule_event_refresh"]["output"]
    assert report["success"] and refresh["refresh_as_of_timestamp"] == "2026-12-16T09:00:00Z"


def test_events_that_already_ended_are_skipped_not_reported_as_a_change(tmp_path):
    """The old stage replayed a hard-coded event 8 days after any as-of and reported '6.0h -> 6.0h' as a success."""
    report = run_flow(_flow_project(tmp_path), as_of="2027-02-15T09:00:00Z")
    refresh = _by_stage(report)["schedule_event_refresh"]
    assert refresh["status"] == SUCCESS and refresh["output"]["events_processed"] == 0
    assert refresh["output"]["skipped_events"] == [
        {"employee_id": "EMP101", "event_id": "EVT-SCH-EMP101", "reason": "EVENT_ENDED_BEFORE_AS_OF"}]


# ------------------------------------------------------------------------------------- failure handling
def _boom(_ctx):
    raise RuntimeError("simulated stage crash")


def test_a_crashing_stage_is_recorded_and_every_later_stage_is_skipped(tmp_path):
    project = _flow_project(tmp_path)
    stages = [DEFAULT_STAGES[0], StageSpec("boom", "Test", "always fails", _boom), *DEFAULT_STAGES[1:]]
    report = run_flow(project, stages=stages)
    statuses = [(s["stage"], s["status"]) for s in report["stages"]]
    assert statuses == [("preflight", SUCCESS), ("boom", FAILED)] + [(n, SKIPPED) for n in STAGE_NAMES[1:]]
    assert report["success"] is False and report["failed_stage"] == "boom"
    assert "RuntimeError: simulated stage crash" in _by_stage(report)["boom"]["error"]
    assert not (project / "storage").exists(), "no later stage may have touched storage"
    kinds = [(e["stage"], e["event_type"]) for e in _log_events(project)]
    assert ("boom", "STAGE_FAILED") in kinds and ("feature_store", "STAGE_SKIPPED") in kinds
    assert ("feature_store", "STAGE_STARTED") not in kinds


def test_failed_governance_checkpoint_blocks_feature_engineering(tmp_path, monkeypatch):
    project = _flow_project(tmp_path)
    real = run_pipeline.run_governance_checkpoint

    def failing(app, summary, **kwargs):
        result = real(app, summary, **kwargs)
        return {**result, "passed": False, "rbac_probes": [{"probe": "direct_silver_read_blocked", "denied": False}]}

    monkeypatch.setattr(run_pipeline, "run_governance_checkpoint", failing)
    report = run_flow(project)
    statuses = {s["stage"]: s["status"] for s in report["stages"]}
    assert statuses == {
        "preflight": SUCCESS, "ingestion_quality_gate": SUCCESS, "governance_checkpoint": FAILED,
        "feature_store": SKIPPED, "schedule_event_refresh": SKIPPED,
        "plan_generation": SKIPPED, "schedule_event_listener": SKIPPED, "observability": SKIPPED,
    }
    assert "direct_silver_read_blocked" in _by_stage(report)["governance_checkpoint"]["error"]
    assert not (project / "storage" / "feature_store").exists(), "nothing may be written to the feature store"


def test_a_failed_safeguard_audit_fails_the_feature_stage(tmp_path, monkeypatch):
    project = _flow_project(tmp_path)
    real = run_pipeline.materialize_and_audit

    def with_failed_fairness_audit(service, **kwargs):
        out = real(service, **kwargs)
        out["audits"]["counterfactual_fairness"] = {**out["audits"]["counterfactual_fairness"], "passed": False}
        return out

    monkeypatch.setattr(run_pipeline, "materialize_and_audit", with_failed_fairness_audit)
    report = run_flow(project)
    assert report["failed_stage"] == "feature_store"
    assert "counterfactual_fairness" in _by_stage(report)["feature_store"]["error"]
    assert _by_stage(report)["schedule_event_refresh"]["status"] == SKIPPED


def test_a_quarantined_employee_that_reaches_the_store_fails_the_flow(tmp_path, monkeypatch):
    project = _flow_project(tmp_path)
    real = run_pipeline.materialize_and_audit

    def leaking(service, **kwargs):
        out = real(service, **kwargs)
        out["materialized"]["EMP104"] = out["materialized"]["EMP101"]  # pretend the block failed
        return out

    monkeypatch.setattr(run_pipeline, "materialize_and_audit", leaking)
    report = run_flow(project)
    assert report["failed_stage"] == "feature_store"
    assert "quarantined employees reached the feature store" in _by_stage(report)["feature_store"]["error"]


def test_a_stage_can_fail_with_stagefailed_to_block_later_stages(tmp_path):
    def reject(_ctx):
        raise StageFailed("acceptance check not met")

    report = run_flow(_flow_project(tmp_path), stages=[StageSpec("check", "Test", "", reject), DEFAULT_STAGES[0]])
    assert [s["status"] for s in report["stages"]] == [FAILED, SKIPPED]


# ------------------------------------------------------------------------------------- preflight
def test_preflight_fails_fast_when_raw_sources_are_missing(tmp_path):
    project = tmp_path / "proj"
    shutil.copytree(REPO_ROOT / "schemas", project / "schemas")
    shutil.copytree(REPO_ROOT / "config", project / "config")
    report = run_flow(project)
    assert report["failed_stage"] == "preflight"
    assert "DS01" in _by_stage(report)["preflight"]["error"]
    assert [s["status"] for s in report["stages"]] == [FAILED] + [SKIPPED] * (len(STAGE_NAMES) - 1)
    assert not (project / "storage").exists()


def test_preflight_fails_when_a_config_section_is_missing(tmp_path):
    project = _flow_project(tmp_path)
    (project / "config" / "metrics_config.yaml").write_text("metrics_version: '1.0.0'\nbusiness: {}\n", encoding="utf-8")
    report = run_flow(project, stages=[DEFAULT_STAGES[0]])
    assert "non_functional" in _by_stage(report)["preflight"]["error"]


def test_generate_data_fills_an_empty_raw_folder(tmp_path):
    project = tmp_path / "proj"
    shutil.copytree(REPO_ROOT / "schemas", project / "schemas")
    shutil.copytree(REPO_ROOT / "config", project / "config")
    report = run_flow(project, generate_data=True, stages=[DEFAULT_STAGES[0]])
    assert report["success"] is True
    assert _by_stage(report)["preflight"]["output"]["synthetic_dataset_generated"] is True
    assert _by_stage(report)["preflight"]["output"]["raw_sources_found"] == 27


def test_generate_data_never_overwrites_an_existing_partial_folder(tmp_path):
    project = _flow_project(tmp_path)
    raw = project / "data" / "raw_sources"
    victim = next(raw.glob("DS05_*"))
    victim.unlink()
    marker = raw / "DS01_employee_master_profile.csv"
    marker.write_text("employee_id\nEMP999\n", encoding="utf-8")
    report = run_flow(project, generate_data=True, stages=[DEFAULT_STAGES[0]])
    assert report["failed_stage"] == "preflight" and "refuses" in _by_stage(report)["preflight"]["error"]
    assert marker.read_text(encoding="utf-8") == "employee_id\nEMP999\n"


# ------------------------------------------------------------------------------------- CLI
def test_cli_exit_codes(tmp_path, capsys):
    project = _flow_project(tmp_path)
    assert run_pipeline.main(["--project-root", str(project)]) == 0
    out = capsys.readouterr().out
    assert "RESULT: PASS" in out and "EMP104" in out and "BLOCKED" in out

    broken = tmp_path / "broken"
    shutil.copytree(REPO_ROOT / "schemas", broken / "schemas")
    shutil.copytree(REPO_ROOT / "config", broken / "config")
    assert run_pipeline.main(["--project-root", str(broken)]) == 1
    assert "FAIL - stopped at 'preflight'" in capsys.readouterr().out

    assert run_pipeline.main(["--project-root", str(project), "--as-of", "not-a-date"]) == 2

