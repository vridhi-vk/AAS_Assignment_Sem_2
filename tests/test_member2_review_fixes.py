"""Regression tests for the Member 2 (ingestion / storage) issues found in the code review."""
from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
from conftest import REPO_ROOT, build_project, make_bronze, run_pipeline

from src.data_ingestion.ingestion.unstructured_reconciler import extract_skills_from_text
from src.data_ingestion.storage.oltp_store import OLTPOperationalStore, PlanVersionConflict, ScheduleEventConflict
from src.data_ingestion.storage.silver_store import SilverStore
from src.data_ingestion.storage.validation_contract import ValidationDecision
from src.run_pipeline import run_flow

OLTP_SCHEMA = REPO_ROOT / "schemas" / "oltp_schema.sql"


# ------------------------------------------------------------------ unstructured reconciler
@pytest.mark.parametrize("text, expected", [
    ("Review the storage layout, average latency and the digital HTML dashboard.", []),   # was [ML, Git, LangChain]
    ("Deploy the container to GCP Cloud Run.", ["GCP"]),                                   # was [Cloud, GCP]
    ("Complete the Cloud multi-region lab.", ["Cloud"]),
    ("Use Git commit-lint, Docker Compose and a GenAI RAG chain.", ["Git", "Docker", "LangChain"]),
    ("Formal JD lists ML, Git, Docker", ["ML", "Git", "Docker"]),
])
def test_skill_extraction_matches_whole_words_longest_phrase_first(text, expected):
    assert extract_skills_from_text(text) == expected


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    return run_pipeline(build_project(tmp_path_factory.mktemp("m2_review")))


def test_reconciliations_and_assignments_carry_their_source_event_time(run):
    silver = run["pipeline"].silver
    recons = silver.get_dataframe("unsaid_and_poc_reconciliations")
    assert recons["source_event_timestamp"].str.len().gt(0).all()
    kt = recons[recons["source_doc_id"] == "KT-EMP103"].iloc[0]
    assert kt["source_event_timestamp"] == "2026-12-02T14:00:00Z"
    assert json.loads(kt["inferred_skills_json"]) == ["Python", "FastAPI", "LangChain", "GCP"]   # no generic "Cloud"
    stack = silver.get_dataframe("tech_stack_assignments").iloc[0]
    assert stack["event_timestamp"] == "2026-12-01T10:35:00Z"
    assert set(silver.get_dataframe("project_delivery_history")["event_timestamp"]) >= {"2026-09-15T18:00:00Z"}


def test_lineage_points_at_the_real_silver_table_and_row(run):
    lineage = run["pipeline"].silver.get_dataframe("record_lineage")
    row = lineage[lineage["bronze_record_id"].str.endswith("DS05-FB-INT-EMP101")].iloc[0]
    assert (row["silver_table"], row["silver_record_id"]) == ("feedback_records", "FB-INT-EMP101")
    row = lineage[lineage["bronze_record_id"].str.endswith("DS03-REC-DS03-AI-ENG")].iloc[0]
    assert (row["silver_table"], row["silver_record_id"]) == ("job_descriptions", "JD-AI-ENG@v2.0")
    keys = lineage[lineage["silver_table"] != "QUARANTINE"][["silver_table", "silver_record_id"]]
    assert not keys[keys["silver_table"] != "learning_modules"].duplicated().any()   # one Silver row per record


def test_unknown_capacity_is_never_loaded_as_zero_hours(tmp_path):
    silver = SilverStore(tmp_path / "silver")
    rec = make_bronze("DS20", {"record_id": "CAL-X", "employee_id": "EMP101", "event_type": "BASELINE_CAPACITY",
                               "start_date": "2026-12-07", "end_date": "2026-12-13", "weekly_available_hours": None,
                               "load_severity": "LOW"})
    profile = make_bronze("DS01", {"record_id": "P1", "employee_id": "EMP101", "display_name": "x",
                                   "scenario_type": "ONBOARDING", "current_role": "a", "target_role": "b",
                                   "department": "d", "existing_skills": "Python"})
    decisions = [(r, ValidationDecision(r.bronze_record_id, "WARN", dict(r.payload))) for r in (profile, rec)]
    silver.load_validated_batch(decisions, dataset_version="v-test", run_id="RUN-T", manifest_hash="h")
    assert silver.get_dataframe("schedule_signals").empty


# ------------------------------------------------------------------ OLAP point in time
def test_olap_snapshots_are_stamped_with_the_cut_off_and_only_use_known_records(run):
    pipeline = run["pipeline"]
    stats = []
    pipeline.olap.build_from_silver(silver=pipeline.silver, dataset_version="v2.0.0", run_id="RUN-PIT",
                                    quality_stats=stats, as_of=datetime(2026, 11, 21, 9, tzinfo=timezone.utc))
    early = {r["employee_id"]: r for r in pipeline.olap.get_point_in_time_snapshots("2026-11-21T09:00:00Z")}
    assert "EMP102" in early and "EMP101" not in early          # EMP101's profile is dated 2026-11-24
    assert early["EMP102"]["as_of_timestamp"] == "2026-11-21T09:00:00Z"
    at_run = {r["employee_id"] for r in pipeline.olap.get_point_in_time_snapshots("2026-12-07T00:00:00Z")}
    assert {"EMP101", "EMP102", "EMP103"} <= at_run              # used to be empty: stamped with wall-clock time


# ------------------------------------------------------------------ OLTP: what Member 5 builds on
PLAN = {"plan_id": "PLAN-EMP101", "employee_id": "EMP101", "track": "ONBOARDING", "target_role_or_poc": "JD-AI-ENG",
        "weekly_bandwidth_hours": 6.0, "total_estimated_hours": 16.0, "start_date": "2026-12-07",
        "target_end_date": "2027-01-04", "dataset_version": "v2.0.0", "feature_id": "FEAT-EMP101-X",
        "feature_version": "1.0.0", "rule_version": "plan-rules-0.1"}
ITEMS = [{"plan_item_id": "PI-1", "module_id": "MOD-GIT-101", "sequence_order": 1, "estimated_hours": 3.0,
          "scheduled_start_date": "2026-12-07", "scheduled_end_date": "2026-12-08",
          "evaluation_checkpoint_date": "2026-12-08"}]
CRITERIA = [{"eval_criteria_id": "EC-1", "plan_item_id": "PI-1", "rubric_id": "RUB-GIT-101",
             "practical_task_spec": "PR passing lint gate", "pass_threshold": 80.0,
             "designated_reviewer_role": "REPORTING_MANAGER"}]
EVENT = {"event_id": "EVT-SCH-EMP101", "employee_id": "EMP101", "event_type": "RELEASE_CRUNCH",
         "old_weekly_hours": 6.0, "new_weekly_hours": 1.5, "effective_start_date": "2026-12-14",
         "effective_end_date": "2026-12-27"}
MOVED = [{"plan_item_id": "PI-1", "scheduled_start_date": "2026-12-07", "scheduled_end_date": "2026-12-10",
          "evaluation_checkpoint_date": "2026-12-10"}]


@pytest.fixture
def oltp(tmp_path):
    store = OLTPOperationalStore(tmp_path / "oltp", OLTP_SCHEMA)
    store.save_plan(PLAN, ITEMS, CRITERIA)
    return store


def test_plan_lineage_is_stored(oltp):
    plan = oltp.get_plan_details("PLAN-EMP101")["plan"]
    assert (plan["feature_id"], plan["feature_version"], plan["rule_version"]) == ("FEAT-EMP101-X", "1.0.0",
                                                                                   "plan-rules-0.1")


def test_a_plan_can_be_revised_after_a_schedule_recalculation(oltp):
    """Used to fail with 'FOREIGN KEY constraint failed' (delete + re-insert of the plan row)."""
    assert oltp.save_schedule_event(EVENT) == "NEW"
    oltp.save_recalculated_timeline("PLAN-EMP101", "EVT-SCH-EMP101", 1, 2, 1.5, "2027-02-01", MOVED, [{"m": 1}])
    assert oltp.save_plan({**PLAN, "plan_version": 3}, ITEMS, CRITERIA) == 3
    assert [v["reason"] for v in oltp.get_plan_history("PLAN-EMP101")] == ["CREATED", "SCHEDULE_RECALCULATED", "REVISED"]
    assert len(oltp.get_plan_details("PLAN-EMP101")["timeline_diffs"]) == 1


def test_a_version_is_never_silently_overwritten(oltp):
    assert oltp.save_plan(PLAN, ITEMS, CRITERIA) == 1                        # identical re-save: no-op
    with pytest.raises(PlanVersionConflict):
        oltp.save_plan({**PLAN, "total_estimated_hours": 99.0}, ITEMS, CRITERIA)
    assert oltp.get_plan_details("PLAN-EMP101")["plan"]["total_estimated_hours"] == 16.0


def test_a_redelivered_event_is_idempotent(oltp):
    oltp.save_schedule_event(EVENT)
    first = oltp.save_recalculated_timeline("PLAN-EMP101", "EVT-SCH-EMP101", 1, 2, 1.5, "2027-02-01", MOVED, [])
    assert oltp.save_schedule_event(EVENT) == "DUPLICATE"
    with sqlite3.connect(oltp.db_path) as conn:
        assert conn.execute("SELECT processed_status FROM schedule_change_events").fetchone()[0] == "APPLIED"
    assert oltp.save_recalculated_timeline("PLAN-EMP101", "EVT-SCH-EMP101", 1, 2, 1.5, "2027-02-01", MOVED, []) == first
    assert oltp.get_plan_details("PLAN-EMP101")["plan"]["plan_version"] == 2
    with pytest.raises(ScheduleEventConflict):
        oltp.save_schedule_event({**EVENT, "new_weekly_hours": 0.5})


def test_a_revision_from_a_stale_version_is_refused(oltp):
    oltp.save_schedule_event(EVENT)
    oltp.save_recalculated_timeline("PLAN-EMP101", "EVT-SCH-EMP101", 1, 2, 1.5, "2027-02-01", MOVED, [])
    oltp.save_schedule_event({**EVENT, "event_id": "EVT-2"})
    with pytest.raises(PlanVersionConflict):
        oltp.save_recalculated_timeline("PLAN-EMP101", "EVT-2", 1, 2, 1.5, "2027-02-01", MOVED, [])


def test_rollback_restores_an_earlier_version_as_a_new_reapprovable_version(oltp):
    oltp.update_plan_approval("PLAN-EMP101", "MGR-501")
    oltp.save_schedule_event(EVENT)
    oltp.save_recalculated_timeline("PLAN-EMP101", "EVT-SCH-EMP101", 1, 2, 1.5, "2027-02-01", MOVED, [])
    assert oltp.get_plan_details("PLAN-EMP101")["items"][0]["scheduled_end_date"] == "2026-12-10"
    assert oltp.restore_plan_version("PLAN-EMP101", 1, actor_id="LND-7") == 3
    restored = oltp.get_plan_details("PLAN-EMP101")
    assert restored["items"][0]["scheduled_end_date"] == "2026-12-08"           # version 1 dates are back
    assert restored["plan"]["status"] == "DRAFT_PENDING_APPROVAL" and restored["plan"]["human_approver_id"] is None
    history = oltp.get_plan_history("PLAN-EMP101")
    assert [v["plan_version"] for v in history] == [1, 2, 3] and history[-1]["reason"] == "RESTORED_FROM_V1"


def test_an_existing_database_is_migrated_in_place(tmp_path):
    db_dir = tmp_path / "oltp"
    db_dir.mkdir()
    old_ddl = OLTP_SCHEMA.read_text(encoding="utf-8")
    for column in ("feature_id", "feature_version", "rule_version", "lineage_id"):
        old_ddl = "\n".join(line for line in old_ddl.splitlines() if not line.strip().startswith(column))
    with sqlite3.connect(db_dir / "oltp_operational.db") as conn:
        conn.executescript(old_ddl)
    store = OLTPOperationalStore(db_dir, OLTP_SCHEMA)
    store.save_plan(PLAN, ITEMS, CRITERIA)
    assert store.get_plan_details("PLAN-EMP101")["plan"]["feature_id"] == "FEAT-EMP101-X"


# ------------------------------------------------------------------ flow hygiene
def test_normal_flow_runs_are_clean_and_failure_injection_is_opt_in(tmp_path):
    project = build_project(tmp_path)
    shutil.copytree(REPO_ROOT / "config", project / "config")
    clean = run_flow(project)
    assert {s["stage"]: s for s in clean["stages"]}["ingestion_quality_gate"]["output"]["dlq_events"] == 0
    demo = run_flow(project, demo_failures=True)
    assert demo["success"]
    assert {s["stage"]: s for s in demo["stages"]}["ingestion_quality_gate"]["output"]["dlq_events"] == 1


def test_member2_demo_uses_the_real_gate():
    source = (REPO_ROOT / "src" / "data_ingestion" / "demo_member2.py").read_text(encoding="utf-8")
    assert "GateTestStub" not in source and '"EMP104"' not in source
