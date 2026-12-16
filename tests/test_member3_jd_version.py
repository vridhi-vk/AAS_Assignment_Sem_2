from src.data_governance import Member3QualityGate
from src.data_ingestion.storage.validation_contract import BronzeRecord


def make_bronze(payload, idx="1"):
    return BronzeRecord(
        bronze_record_id=f"BRZ-test-DS04-{idx}",
        record_id=str(payload.get("record_id", f"DS04-{idx}")),
        employee_id=None,
        source_id="DS04",
        source_type="DS04",
        original_source_ref="data/raw_sources/DS04_competency_matrix.csv",
        source_version=str(payload.get("source_version") or "v2.0"),
        source_owner="test",
        ingestion_mode="BATCH",
        event_timestamp=str(payload.get("event_timestamp") or "2026-12-01T00:00:00Z"),
        ingestion_timestamp="2026-12-01T00:01:00Z",
        sensitivity_classification="INTERNAL",
        validation_status="PENDING",
        dataset_version="v2.0.0",
        ingestion_run_id="RUN-TEST",
        attempt_count=1,
        payload_hash_sha256="testhash",
        payload=payload,
    )


ACTIVE_JDS = {
    ("JD-AI-ENG", "v2.0"),
    ("JD-SR-ENG", "v2.0"),
    ("JD-DOTNET-DEV", "v1.5"),
}


def valid_competency_payload(**overrides):
    payload = {
        "record_id": "MAT-TEST-001",
        "matrix_id": "MAT-AI-ML",
        "jd_id": "JD-AI-ENG",
        "jd_version": "v2.0",
        "competency_name": "ML",
        "required_level": 3,
        "weight": 0.4,
        "source_version": "v2.0",
        "event_timestamp": "2026-01-01T00:00:00Z",
    }
    payload.update(overrides)
    return payload


def test_ds04_competency_matching_active_jd_version_passes(tmp_path):
    gate = Member3QualityGate(tmp_path / "audit.jsonl")
    result = gate.validate_and_scrub(
        make_bronze(valid_competency_payload()),
        context={"active_jd_versions": ACTIVE_JDS},
    )

    assert result.status == "PASS"
    assert "COMPETENCY_JD_NOT_FOUND" not in result.violations
    assert "COMPETENCY_STALE_JD_VERSION" not in result.violations


def test_ds04_competency_stale_jd_version_is_quarantined(tmp_path):
    gate = Member3QualityGate(tmp_path / "audit.jsonl")
    result = gate.validate_and_scrub(
        make_bronze(valid_competency_payload(jd_version="v1.0")),
        context={"active_jd_versions": ACTIVE_JDS},
    )

    assert result.status == "QUARANTINE"
    assert "COMPETENCY_STALE_JD_VERSION" in result.violations


def test_ds04_competency_unknown_jd_is_quarantined(tmp_path):
    gate = Member3QualityGate(tmp_path / "audit.jsonl")
    result = gate.validate_and_scrub(
        make_bronze(valid_competency_payload(jd_id="JD-UNKNOWN")),
        context={"active_jd_versions": ACTIVE_JDS},
    )

    assert result.status == "QUARANTINE"
    assert "COMPETENCY_JD_NOT_FOUND" in result.violations


def test_ds04_validation_is_not_claimed_without_jd_catalogue_context(tmp_path):
    # Without catalogue context, the gate cannot determine whether a JD is stale.
    # It still performs the existing competency level/weight checks.
    gate = Member3QualityGate(tmp_path / "audit.jsonl")
    result = gate.validate_and_scrub(make_bronze(valid_competency_payload()))

    assert result.status == "PASS"
    assert "COMPETENCY_JD_NOT_FOUND" not in result.violations
    assert "COMPETENCY_STALE_JD_VERSION" not in result.violations
