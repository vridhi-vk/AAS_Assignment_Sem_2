"""Source completeness, feed freshness and safe downstream behaviour (Phase 3, tests F and G)."""
import json
from datetime import datetime, timezone

import pytest

from src.quality_governance.readiness import EmployeeNotReady, assert_employee_ready, evaluate_employee_readiness
from src.quality_governance.source_completeness import (
    SourceCompletenessError, assert_downstream_ready, assess_source_completeness, evaluate_source_completeness,
    load_source_expectations,
)

from tests.conftest import AS_OF, build_project, run_pipeline

EXPECTED = {
    "DS01": {"required": True, "cadence": "BATCH", "max_age_days": 45},
    "DS20": {"required": True, "cadence": "ON_DEMAND", "max_age_days": 45},
    "DS21": {"required": False, "cadence": "EVENT_DRIVEN", "max_age_days": 90, "fallback": "PROCEED_FLAGGED"},
}
NOW = datetime(2026, 12, 7, tzinfo=timezone.utc)


def evaluate(registered=("DS01", "DS20", "DS21"), counts=None, failed=(), latest=None):
    counts = {"DS01": 5, "DS20": 4, "DS21": 1} if counts is None else counts
    latest = latest or {"DS01": "2026-12-01T00:00:00Z", "DS20": "2026-12-01T00:00:00Z", "DS21": "2026-12-03T00:00:00Z"}
    return evaluate_source_completeness(EXPECTED, registered, counts, failed, latest, NOW)


def test_original_primitive_is_unchanged():
    report = assess_source_completeness(EXPECTED, {"DS01"}, {"DS01": 2})
    assert report["DS20"]["status"] == "NOT_REGISTERED" and report["DS20"]["action_required"] is True


def test_all_feeds_present_and_fresh_is_ready():
    report = evaluate()
    assert report["overall_status"] == "READY" and report["downstream_ready"]
    assert_downstream_ready(report, allow_degraded=False)


@pytest.mark.parametrize("kwargs,status", [
    ({"registered": ("DS01", "DS21")}, "NOT_REGISTERED"),
    ({"failed": ("DS20",)}, "INGESTION_FAILED"),
    ({"counts": {"DS01": 5, "DS20": 0, "DS21": 1}}, "EMPTY"),
])
def test_missing_failed_or_empty_mandatory_feed_blocks_downstream(kwargs, status):
    report = evaluate(**kwargs)
    assert report["sources"]["DS20"]["status"] == status
    assert report["overall_status"] == "BLOCKED" and not report["downstream_ready"]
    assert report["blocking_sources"] == ["DS20"] and report["sources"]["DS20"]["action_required"]
    with pytest.raises(SourceCompletenessError):
        assert_downstream_ready(report)


def test_stale_mandatory_feed_is_degraded_not_blocked():
    report = evaluate(latest={"DS01": "2026-09-01T00:00:00Z", "DS20": "2026-12-01T00:00:00Z",
                              "DS21": "2026-12-03T00:00:00Z"})
    assert report["sources"]["DS01"]["status"] == "STALE" and report["sources"]["DS01"]["age_days"] == 97
    assert report["overall_status"] == "DEGRADED" and report["downstream_ready"]
    with pytest.raises(SourceCompletenessError):
        assert_downstream_ready(report, allow_degraded=False)


def test_freshness_boundary_is_inclusive_of_max_age():
    assert evaluate(latest={"DS01": "2026-10-23T00:00:00Z", "DS20": "2026-12-01T00:00:00Z"})[
        "sources"]["DS01"]["status"] == "PRESENT"  # exactly 45 days old
    assert evaluate(latest={"DS01": "2026-10-22T00:00:00Z", "DS20": "2026-12-01T00:00:00Z"})[
        "sources"]["DS01"]["status"] == "STALE"  # 46 days old


def test_optional_feed_problem_degrades_with_documented_fallback_and_does_not_block():
    report = evaluate(counts={"DS01": 5, "DS20": 4, "DS21": 0})
    assert report["sources"]["DS21"]["status"] == "EMPTY"
    assert report["overall_status"] == "DEGRADED" and report["downstream_ready"]
    assert report["sources"]["DS21"]["fallback_policy"].startswith("PROCEED_FLAGGED")
    assert not report["sources"]["DS21"]["action_required"]


def test_missing_completeness_status_is_refused():
    with pytest.raises(SourceCompletenessError):
        assert_downstream_ready(None)


def test_default_expectations_cover_the_required_feeds_with_mandatory_classification():
    expectations = load_source_expectations(None)
    mandatory = {sid for sid, e in expectations.items() if e["required"]}
    assert {"DS01", "DS03", "DS13", "DS15", "DS18", "DS19", "DS20"} <= mandatory
    assert not expectations["DS21"]["required"] and expectations["DS21"]["cadence"] == "EVENT_DRIVEN"
    assert all("max_age_days" in e and "cadence" in e for e in expectations.values())


# ------------------------------------------------------------------ ingestion integration
def test_normal_run_reports_ready_and_logs_per_source_completeness_before_the_gate(shared_run):
    summary = shared_run["summary"]
    assert summary["source_completeness"]["overall_status"] == "READY"
    events = [json.loads(line) for line in
              (shared_run["root"] / "logs" / "ingestion_audit.jsonl").read_text().splitlines()]
    events = [e for e in events if e["run_id"] == summary["run_id"]]
    stages = [e["stage"] for e in events]
    assessed = [e for e in events if e["event_type"] == "SOURCE_FEED_ASSESSED"]
    assert {e["source_type"] for e in assessed} >= {"DS01", "DS03", "DS13", "DS15", "DS18", "DS19", "DS20"}
    assert stages.index("SOURCE_COMPLETENESS") < stages.index("QUALITY_GATE")  # completeness precedes the gate


def delete_feed(project, name_prefix):
    (next((project / "data" / "raw_sources").glob(f"{name_prefix}*"))).unlink()


def test_missing_mandatory_schedule_feed_is_detected_flagged_and_never_read_as_zero(tmp_path):
    project = build_project(tmp_path)
    delete_feed(project, "DS20")
    run = run_pipeline(project)
    completeness = run["summary"]["source_completeness"]
    assert completeness["overall_status"] == "BLOCKED" and completeness["blocking_sources"] == ["DS20"]
    assert completeness["sources"]["DS20"]["status"] == "INGESTION_FAILED"
    assert not completeness["downstream_ready"]

    # The gate's profile decisions carry the unavailability flag (WARN, not silently PASS).
    gate_events = [json.loads(line) for line in
                   (project / "logs" / "member3_quality_gate.jsonl").read_text().splitlines()]
    profiles = {e["record_id"]: e for e in gate_events if e["source_id"] == "DS01"}
    assert profiles["REC-DS01-EMP101"]["status"] == "WARN"
    assert "REVIEW_REQUIRED:MANDATORY_SOURCE_UNAVAILABLE:DS20" in profiles["REC-DS01-EMP101"]["violations"]

    # Downstream consumers are told explicitly; availability is neither 0 nor unlimited.
    with pytest.raises(SourceCompletenessError):
        assert_downstream_ready(completeness)
    silver = run["pipeline"].silver
    schedule_rows = silver.get_dataframe("schedule_signals")
    readiness = evaluate_employee_readiness(
        "EMP101", quarantined_employee_ids=set(), completeness_report=run["pipeline"].build_validation_context(
            run["pipeline"].bronze.read_records("v2.0.0", run_id=run["summary"]["run_id"]),
            source_completeness=completeness)["source_completeness"],
        schedule_records=json.loads(schedule_rows.to_json(orient="records")))
    assert readiness["status"] == "NOT_READY" and not readiness["ready"]
    assert readiness["schedule"]["state"] == "FEED_FAILED" and readiness["schedule"]["weekly_available_hours"] is None
    with pytest.raises(EmployeeNotReady):
        assert_employee_ready(readiness)


def test_empty_mandatory_feed_blocks_and_empty_optional_feed_degrades(tmp_path):
    project = build_project(tmp_path)
    raw = project / "data" / "raw_sources"
    next(raw.glob("DS19*")).write_text(
        "record_id,employee_id,event_type,start_date,end_date,weekly_available_hours,load_severity,"
        "source_version,event_timestamp\n", encoding="utf-8")
    next(raw.glob("DS21*")).write_text("[]", encoding="utf-8")
    summary = run_pipeline(project)["summary"]["source_completeness"]
    assert summary["sources"]["DS19"]["status"] == "EMPTY" and "DS19" in summary["blocking_sources"]
    assert summary["sources"]["DS21"]["status"] == "EMPTY" and "DS21" in summary["degraded_sources"]
    assert summary["overall_status"] == "BLOCKED"


def test_stale_feeds_are_reported_at_ingestion_time(tmp_path):
    run = run_pipeline(build_project(tmp_path), as_of=datetime(2027, 8, 1, tzinfo=timezone.utc))
    completeness = run["summary"]["source_completeness"]
    assert completeness["overall_status"] == "DEGRADED" and completeness["downstream_ready"]
    assert completeness["sources"]["DS01"]["status"] == "STALE" and completeness["sources"]["DS18"]["status"] == "STALE"


def test_failed_optional_feed_uses_fallback_and_does_not_block(tmp_path):
    project = build_project(tmp_path)
    delete_feed(project, "DS21")
    completeness = run_pipeline(project)["summary"]["source_completeness"]
    assert completeness["sources"]["DS21"]["status"] == "INGESTION_FAILED"
    assert completeness["overall_status"] == "DEGRADED" and completeness["downstream_ready"]
