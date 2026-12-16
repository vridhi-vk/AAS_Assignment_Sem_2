from src.data_governance import Member3QualityGate
from src.data_ingestion.storage.validation_contract import BronzeRecord


def bronze(source_id, payload, idx="1"):
    return BronzeRecord(
        bronze_record_id=f"BRZ-test-{source_id}-{idx}",
        record_id=str(payload.get("record_id", f"{source_id}-{idx}")),
        employee_id=payload.get("employee_id"),
        source_id=source_id,
        source_type=source_id,
        original_source_ref=f"data/raw_sources/{source_id}",
        source_version=str(payload.get("source_version") or "v1"),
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


def valid_rubric(**overrides):
    payload = {
        "record_id": "RUB-001",
        "rubric_id": "RUB-ML-103-v1",
        "module_id": "MOD-ML-103",
        "rubric_version": "v1.0",
        "practical_task_title": "Build a model evaluation workflow",
        "pass_threshold_score": 80,
        "criteria": [
            {"criterion": "Correctness", "weight": 0.6},
            {"criterion": "Explanation", "weight": 0.4},
        ],
        "source_version": "v1.0",
        "event_timestamp": "2026-12-01T00:00:00Z",
    }
    payload.update(overrides)
    return payload


def context(**overrides):
    values = {
        "module_catalogue_available": True,
        "module_ids": {"MOD-ML-103"},
        "rubric_id_counts": {"RUB-ML-103-v1": 1},
    }
    values.update(overrides)
    return values


def test_valid_rubric_passes(tmp_path):
    gate = Member3QualityGate(tmp_path / "audit.jsonl")
    result = gate.validate_and_scrub(
        bronze("DS15", valid_rubric()), context=context()
    )
    assert result.status == "PASS"
    assert result.violations == []


def test_unknown_module_is_quarantined(tmp_path):
    gate = Member3QualityGate(tmp_path / "audit.jsonl")
    result = gate.validate_and_scrub(
        bronze("DS15", valid_rubric(module_id="MOD-UNKNOWN")),
        context=context(),
    )
    assert result.status == "QUARANTINE"
    assert "RUBRIC_MODULE_NOT_FOUND" in result.violations


def test_duplicate_rubric_id_is_quarantined(tmp_path):
    gate = Member3QualityGate(tmp_path / "audit.jsonl")
    result = gate.validate_and_scrub(
        bronze("DS15", valid_rubric()),
        context=context(rubric_id_counts={"RUB-ML-103-v1": 2}),
    )
    assert result.status == "QUARANTINE"
    assert "DUPLICATE_RUBRIC_ID" in result.violations


def test_missing_rubric_version_is_quarantined(tmp_path):
    gate = Member3QualityGate(tmp_path / "audit.jsonl")
    result = gate.validate_and_scrub(
        bronze("DS15", valid_rubric(rubric_version=" ")),
        context=context(),
    )
    assert result.status == "QUARANTINE"
    assert "INVALID_RUBRIC_VERSION" in result.violations


def test_criteria_weights_not_summing_to_one_are_quarantined(tmp_path):
    gate = Member3QualityGate(tmp_path / "audit.jsonl")
    invalid_criteria = [
        {"criterion": "Correctness", "weight": 0.6},
        {"criterion": "Explanation", "weight": 0.3},
    ]
    result = gate.validate_and_scrub(
        bronze("DS15", valid_rubric(criteria=invalid_criteria)),
        context=context(),
    )
    assert result.status == "QUARANTINE"
    assert "INVALID_RUBRIC_CRITERIA_WEIGHTS" in result.violations


def test_invalid_pass_threshold_is_quarantined(tmp_path):
    gate = Member3QualityGate(tmp_path / "audit.jsonl")
    result = gate.validate_and_scrub(
        bronze("DS15", valid_rubric(pass_threshold_score=105)),
        context=context(),
    )
    assert result.status == "QUARANTINE"
    assert "INVALID_RUBRIC_PASS_THRESHOLD" in result.violations


def test_missing_catalogue_context_does_not_claim_module_validation(tmp_path):
    gate = Member3QualityGate(tmp_path / "audit.jsonl")
    result = gate.validate_and_scrub(
        bronze("DS15", valid_rubric()),
        context={"rubric_id_counts": {"RUB-ML-103-v1": 1}},
    )
    assert result.status == "PASS"
    assert "RUBRIC_MODULE_NOT_FOUND" not in result.violations


def test_boolean_threshold_is_rejected(tmp_path):
    result = Member3QualityGate(tmp_path / "audit.jsonl").validate_and_scrub(
        bronze("DS15", valid_rubric(pass_threshold_score=True)), context=context())
    assert result.status == "QUARANTINE"
    assert "INVALID_RUBRIC_PASS_THRESHOLD" in result.violations

def test_boolean_criterion_weight_is_rejected(tmp_path):
    result = Member3QualityGate(tmp_path / "audit.jsonl").validate_and_scrub(
        bronze("DS15", valid_rubric(criteria=[{"criterion": "Correctness", "weight": True}])), context=context())
    assert result.status == "QUARANTINE"
    assert "INVALID_RUBRIC_CRITERIA_WEIGHTS" in result.violations
