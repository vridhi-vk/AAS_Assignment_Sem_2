"""Member 2 <-> Member 3 integration: quarantine routing, DLQ privacy, audit, downstream rejection (tests P-U)."""
import json
from pathlib import Path

import pandas as pd
import pytest

from src.quality_governance import Member3QualityGate
from src.quality_governance.readiness import evaluate_employee_readiness, is_feature_eligible

from tests.conftest import build_project, run_pipeline

RAW_SECRETS = ["vikram.personal@gmail.com", "9876543210", "4829 1940 7712", "ABCDE1234F"]


def gate_events(run):
    path = run["root"] / "logs" / "member3_quality_gate.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()
            if json.loads(line)["ingestion_run_id"] == run["summary"]["run_id"]]


def test_four_assignment_scenarios_are_routed_correctly(shared_run):
    statuses = {e["employee_id"]: e["status"] for e in gate_events(shared_run) if e["source_id"] == "DS01"}
    assert statuses["EMP101"] == "PASS"   # new hire
    assert statuses["EMP102"] == "PASS"   # internal promotion
    assert statuses["EMP103"] == "PASS"   # work-stack / PoC shift
    assert statuses["EMP104"] == "QUARANTINE"  # malformed / incomplete record


def test_quarantined_records_never_enter_silver_and_valid_ones_continue(shared_run):
    silver = shared_run["pipeline"].silver
    quarantined = shared_run["pipeline"].quarantine.read_all("v2.0.0", shared_run["summary"]["run_id"])
    assert len(quarantined) == shared_run["summary"]["quarantined_records_count"] == 5
    employees = set(silver.get_dataframe("employees")["employee_id"])
    assert "EMP104" not in employees and {"EMP101", "EMP102", "EMP103"} <= employees
    for table, column in (("feedback_records", "employee_id"), ("appraisals", "employee_id"),
                          ("schedule_signals", "employee_id"), ("unstructured_documents", "employee_id")):
        frame = silver.get_dataframe(table)
        assert "EMP104" not in set(frame[column].dropna()), table
    lineage = silver.get_dataframe("record_lineage")
    quarantined_ids = {q["bronze_record_id"] for q in quarantined}
    assert set(lineage[lineage["silver_table"] == "QUARANTINE"]["bronze_record_id"]) == quarantined_ids


def test_quarantine_entries_have_reasons_source_run_and_trace_to_bronze(shared_run):
    entries = shared_run["pipeline"].quarantine.read_all("v2.0.0", shared_run["summary"]["run_id"])
    bronze_ids = {r.bronze_record_id for r in
                  shared_run["pipeline"].bronze.read_records("v2.0.0", run_id=shared_run["summary"]["run_id"])}
    for entry in entries:
        assert entry["violations"] and entry["source_id"] and entry["ingestion_run_id"] == shared_run["summary"]["run_id"]
        assert entry["bronze_record_id"] in bronze_ids and entry["original_source_ref"]
        assert "payload" not in entry and "raw_payload" not in entry
    contradiction = next(e for e in entries if e["source_id"] == "DS05")
    assert {"CONTRADICTORY_HR_FEEDBACK", "EMPLOYEE_PROFILE_QUARANTINED"} <= set(contradiction["violations"])
    multi = next(e for e in entries if e["source_id"] == "DS20")
    assert len(multi["violations"]) >= 2  # multiple failures captured together


def test_raw_pii_is_absent_from_every_downstream_artifact_but_preserved_in_immutable_bronze(shared_run):
    root = shared_run["root"]
    silver = shared_run["pipeline"].silver
    haystacks = {
        "quarantine": "".join(p.read_text() for p in (root / "storage" / "quarantine").rglob("*.jsonl")),
        "logs": "".join(p.read_text() for p in (root / "logs").glob("*.jsonl")),
        "dlq": "".join(p.read_text() for p in (root / "storage" / "dlq").rglob("*.jsonl")),
        "silver": "".join(silver.get_dataframe(t).to_json() for t in
                          ("unstructured_documents", "feedback_records", "employees", "appraisals")),
    }
    for name, text in haystacks.items():
        for secret in RAW_SECRETS:
            assert secret not in text, f"{secret} leaked into {name}"
    vector = b"".join(p.read_bytes() for p in (root / "storage" / "vector_store").rglob("*") if p.is_file())
    for secret in RAW_SECRETS:
        assert secret.encode() not in vector
    bronze_text = "".join(p.read_text() for p in (root / "storage" / "bronze").rglob("records.jsonl"))
    assert "9876543210" in bronze_text  # Bronze is the raw immutable system of record (restricted access)


def test_pii_documents_are_scrubbed_and_loaded_not_rejected(shared_run):
    docs = [e for e in gate_events(shared_run) if e["source_id"] == "DS02" and e["employee_id"] == "EMP104"]
    assert docs and any(v.startswith("PII_DETECTED_AND_MASKED") for v in docs[0]["violations"])
    # The title also carried the owner's own name ("Resume - <name> ..."), now masked by the targeted name rule.
    assert set(docs[0]["pii_masked_fields"]) == {"$.raw_content", "$.title"}


def test_gate_audit_has_structured_traceable_metadata_for_every_outcome(shared_run):
    events = gate_events(shared_run)
    assert {"PASS", "QUARANTINE"} <= {e["status"] for e in events}
    required = {"run_id", "source_id", "record_id", "bronze_record_id", "gate_version", "ruleset_version",
                "schema_version", "timestamp", "status", "violation_codes", "quarantine_decision",
                "processing_outcome", "event_type", "dataset_version", "payload_hash_sha256"}
    for event in events:
        assert required <= set(event)
        assert event["quarantine_decision"] == (event["status"] == "QUARANTINE")
        assert event["event_type"] == "RECORD_VALIDATED"
    assert len(events) == shared_run["summary"]["bronze_total_records"]


def test_dlq_and_ingestion_audit_hold_only_safe_metadata(shared_run):
    entries = shared_run["pipeline"].dlq.dlq_file.read_text().splitlines()
    assert entries and all("raw" not in json.loads(e) for e in entries)
    assert json.loads(entries[0])["error_message"].startswith("Ingestion failed.")


def test_downstream_rejects_invalid_and_incomplete_employee_data(shared_run):
    silver = shared_run["pipeline"].silver
    completeness = shared_run["summary"]["source_completeness"]
    records = json.loads(silver.get_dataframe("schedule_signals").to_json(orient="records"))
    quarantined = {"EMP104"}
    assert evaluate_employee_readiness("EMP101", quarantined_employee_ids=quarantined,
                                       completeness_report=completeness, schedule_records=records)["ready"]
    bad = evaluate_employee_readiness("EMP104", quarantined_employee_ids=quarantined,
                                      completeness_report=completeness, schedule_records=records)
    assert not bad["ready"] and "EMPLOYEE_PROFILE_QUARANTINED" in bad["reasons"]
    assert bad["schedule"]["state"] == "NO_RECORD_FOR_EMPLOYEE"  # absent schedule is not "zero hours"


def test_feature_eligibility_excludes_quarantined_decisions(tmp_path):
    from tests.conftest import make_bronze
    gate = Member3QualityGate(tmp_path / "a.jsonl")
    good = gate.validate_and_scrub(make_bronze("DS09", {
        "record_id": "D1", "delivery_id": "D1", "employee_id": "E1", "project_name": "P", "role_in_project": "R",
        "delivery_outcome": "ON_TIME", "completed_date": "2026-09-15", "event_timestamp": "2026-09-15T00:00:00Z"}))
    bad = gate.validate_and_scrub(make_bronze("DS09", {"record_id": "D2", "employee_id": "E1"}))
    assert is_feature_eligible(good) and not is_feature_eligible(bad)


def test_malformed_record_injected_into_feed_is_quarantined_while_valid_records_continue(tmp_path):
    project = build_project(tmp_path)
    feed = next((project / "data" / "raw_sources").glob("DS09*"))
    feed.write_text(feed.read_text() + "DEL-003,DEL-BAD,EMP102,,,,,not-a-date,v1.0,2026-11-01T00:00:00Z\n"
                    "DEL-004,DEL-EMP102-2,EMP102,Billing v2,Lead,Python,ON_TIME,2026-11-15,v1.0,2026-11-15T00:00:00Z\n",
                    encoding="utf-8")
    run = run_pipeline(project)
    deliveries = set(run["pipeline"].silver.get_dataframe("project_delivery_history")["delivery_id"])
    assert "DEL-BAD" not in deliveries and {"DEL-EMP102-1", "DEL-EMP102-2"} <= deliveries
    bad = [q for q in run["pipeline"].quarantine.read_all() if q["record_id"] == "DEL-003"][0]
    assert "INVALID_DATE_FORMAT:completed_date" in bad["violations"]
    assert any(v.startswith("MISSING_REQUIRED_FIELD") for v in bad["violations"])


def test_duplicate_employee_profiles_in_feed_are_both_held_back(tmp_path):
    project = build_project(tmp_path)
    feed = next((project / "data" / "raw_sources").glob("DS01*"))
    lines = feed.read_text().splitlines()
    clone = lines[1].replace("REC-DS01-EMP101", "REC-DS01-EMP101-DUP")
    feed.write_text("\n".join(lines + [clone]) + "\n", encoding="utf-8")
    run = run_pipeline(project)
    reasons = [q["violations"] for q in run["pipeline"].quarantine.read_all() if q["source_id"] == "DS01"]
    assert sum("DUPLICATE_IDENTIFIER:employee_id" in v for v in reasons) == 2
    assert "EMP101" not in set(run["pipeline"].silver.get_dataframe("employees")["employee_id"])


def test_outdated_jd_and_unapproved_rubric_are_rejected_end_to_end(tmp_path):
    project = build_project(tmp_path)
    raw = project / "data" / "raw_sources"
    matrix = next(raw.glob("DS04*"))
    matrix.write_text(matrix.read_text().replace("v2.0", "v0.1", 1), encoding="utf-8")
    rubrics = next(raw.glob("DS15*"))
    data = json.loads(rubrics.read_text())
    data[0]["rubric_version"] = "v9.9"  # non-empty but not an approved version
    rubrics.write_text(json.dumps(data), encoding="utf-8")
    run = run_pipeline(project)
    entries = run["pipeline"].quarantine.read_all()
    ds04 = [e for e in entries if e["source_id"] == "DS04"]
    ds15 = [e for e in entries if e["source_id"] == "DS15"]
    assert ds04 and any("COMPETENCY_STALE_JD_VERSION" in e["violations"] for e in ds04)
    assert ds15 and "RUBRIC_VERSION_NOT_APPROVED" in ds15[0]["violations"]
    assert data[0]["rubric_id"] not in set(
        run["pipeline"].silver.get_dataframe("evaluation_rubric_templates")["rubric_id"])


def test_human_review_queue_is_written_by_the_pipeline_with_provenance(shared_run):
    queue = (shared_run["root"] / "logs" / "human_review_queue.jsonl").read_text().splitlines()
    items = [json.loads(line) for line in queue]
    assert items and all(i["status"] == "PENDING_HUMAN_REVIEW" and i["auto_resolution"] == "NONE" for i in items)
    assert shared_run["summary"]["human_review_items_count"] == len(items)
    assert any(len(i["records"]) == 2 for i in items)  # cross-source (interview vs appraisal) conflict
