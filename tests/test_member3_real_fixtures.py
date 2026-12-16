import json
from pathlib import Path

import pandas as pd

from src.data_governance import Member3QualityGate
from src.data_ingestion.storage.validation_contract import BronzeRecord


def _record(source_id, payload, index):
    return BronzeRecord(
        bronze_record_id=f"BRZ-fixture-{source_id}-{index}",
        record_id=str(payload.get("record_id") or payload.get("doc_id") or f"{source_id}-{index}"),
        employee_id=str(payload["employee_id"]) if payload.get("employee_id") else None,
        source_id=source_id, source_type=source_id,
        original_source_ref=f"data/raw_sources/{source_id}",
        source_version=str(payload.get("source_version") or "UNSPECIFIED"),
        source_owner="fixture", ingestion_mode="BATCH",
        event_timestamp=str(payload.get("event_timestamp") or "2026-12-01T00:00:00Z"),
        ingestion_timestamp="2026-12-01T00:01:00Z",
        sensitivity_classification="CONFIDENTIAL_HR",
        validation_status="PENDING", dataset_version="v2.0.0",
        ingestion_run_id="RUN-FIXTURE", attempt_count=1,
        payload_hash_sha256="fixture-hash", payload=payload,
    )


def test_real_employee_fixtures_match_expected_scenario_outcomes(tmp_path):
    root = Path(__file__).resolve().parents[1]
    rows = json.loads(pd.read_csv(
        root / "data/raw_sources/DS01_employee_master_profile.csv",
        keep_default_na=True,
    ).to_json(orient="records"))
    jds = json.loads((root / "data/raw_sources/DS03_job_descriptions.json").read_text())
    active_jds = {(j["jd_id"], j["jd_version"]) for j in jds if j.get("is_active", True)}
    gate = Member3QualityGate(tmp_path / "fixture_audit.jsonl")

    outcomes = {}
    for row in rows:
        emp_id = row.get("employee_id")
        if emp_id not in {"EMP101", "EMP102", "EMP103", "EMP104"}:
            continue
        decision = gate.validate_and_scrub(
            _record("DS01", row, emp_id), {"active_jd_versions": active_jds}
        )
        outcomes[emp_id] = decision.status

    assert outcomes == {
        "EMP101": "PASS", "EMP102": "PASS",
        "EMP103": "PASS", "EMP104": "QUARANTINE",
    }


def test_real_emp104_interview_feedback_is_quarantined_and_pii_masked(tmp_path):
    root = Path(__file__).resolve().parents[1]
    rows = json.loads((root / "data/raw_sources/DS05_interview_feedback.json").read_text())
    target = next(row for row in rows if row.get("employee_id") == "EMP104")
    decision = Member3QualityGate(tmp_path / "feedback_audit.jsonl").validate_and_scrub(
        _record("DS05", target, "EMP104")
    )
    assert decision.status == "QUARANTINE"
    assert "CONTRADICTORY_HR_FEEDBACK" in decision.violations
    assert "vikram.personal@gmail.com" not in json.dumps(decision.scrubbed_payload)
    assert "[REDACTED_EMAIL]" in json.dumps(decision.scrubbed_payload)
