import json
from pathlib import Path

from src.data_governance import Member3QualityGate
from src.data_ingestion.storage.validation_contract import BronzeRecord


def bronze(source_id, payload, employee_id=None, idx="1"):
    return BronzeRecord(
        bronze_record_id=f"BRZ-test-{source_id}-{idx}",
        record_id=str(payload.get("record_id", f"{source_id}-{idx}")),
        employee_id=employee_id or payload.get("employee_id"),
        source_id=source_id,
        source_type=source_id,
        original_source_ref=f"data/raw_sources/{source_id}",
        source_version=str(payload.get("source_version") or "v1"),
        source_owner="test",
        ingestion_mode="BATCH",
        event_timestamp=str(payload.get("event_timestamp") or "2026-12-01T00:00:00Z"),
        ingestion_timestamp="2026-12-01T00:01:00Z",
        sensitivity_classification="CONFIDENTIAL_HR",
        validation_status="PENDING",
        dataset_version="v2.0.0",
        ingestion_run_id="RUN-TEST",
        attempt_count=1,
        payload_hash_sha256="testhash",
        payload=payload,
    )


def test_emp101_onboarding_passes(tmp_path):
    payload = {
        "record_id": "REC-DS01-EMP101", "employee_id": "EMP101",
        "display_name": "Ananya Verma", "scenario_type": "ONBOARDING",
        "current_role": "New hire", "target_role": "AI Engineer",
        "current_role_id": "JD-NEW-HIRE", "target_role_id": "JD-AI-ENG",
        "existing_skills": "Python|SQL", "required_skills": "ML|Git|Docker",
        "weekly_learning_hours": 6.0, "department": "Applied AI Engineering",
        "shift_pattern": "DAY_GENERAL", "source_version": "v2.0",
        "event_timestamp": "2026-11-24T09:00:00Z",
    }
    gate = Member3QualityGate(tmp_path / "audit.jsonl")
    result = gate.validate_and_scrub(bronze("DS01", payload), {"active_jd_versions": {("JD-AI-ENG", "v2.0")}})
    assert result.status == "PASS"


def test_emp104_malformed_profile_quarantined(tmp_path):
    payload = {
        "record_id": "REC-DS01-EMP104", "employee_id": "EMP104",
        "display_name": "Vikram Malformed", "scenario_type": "MALFORMED",
        "current_role": "Developer", "target_role": "AI Engineer",
        "current_role_id": "JD-DEV-LEGACY", "target_role_id": "JD-AI-ENG",
        "existing_skills": "Incomplete", "required_skills": None,
        "weekly_learning_hours": None, "department": "Applied AI Engineering",
        "shift_pattern": "DAY_GENERAL", "source_version": None,
        "event_timestamp": "2026-12-01T09:00:00Z",
    }
    result = Member3QualityGate(tmp_path / "audit.jsonl").validate_and_scrub(bronze("DS01", payload))
    assert result.status == "QUARANTINE"
    assert "MISSING_WEEKLY_LEARNING_CAPACITY" in result.violations


def test_pii_is_masked_without_leaking_value(tmp_path):
    payload = {"record_id": "FB1", "employee_id": "EMP101", "feedback_type": "INTERVIEW",
               "author_role": "HIRING_MANAGER", "raw_notes": "Contact user@example.com or 9876543210",
               "event_timestamp": "2026-12-01T11:00:00Z", "overall_rating": 4.0}
    result = Member3QualityGate(tmp_path / "audit.jsonl").validate_and_scrub(bronze("DS05", payload))
    assert result.status == "WARN"
    assert "user@example.com" not in result.scrubbed_payload["raw_notes"]
    assert "[REDACTED_EMAIL]" in result.scrubbed_payload["raw_notes"]
    audit = (tmp_path / "audit.jsonl").read_text()
    assert "user@example.com" not in audit


def test_contradictory_emp104_feedback_quarantined(tmp_path):
    payload = {
        "record_id": "FB-INT-EMP104", "employee_id": "EMP104",
        "feedback_type": "INTERVIEW", "author_role": "HIRING_MANAGER",
        "raw_notes": "CONTRADICTION: Rating 4.9 conflicts with DO_NOT_HIRE and missing fields.",
        "overall_rating": 4.9, "event_timestamp": "2026-12-01T11:00:00Z",
    }
    result = Member3QualityGate(tmp_path / "audit.jsonl").validate_and_scrub(bronze("DS05", payload))
    assert result.status == "QUARANTINE"
    assert "CONTRADICTORY_HR_FEEDBACK" in result.violations


def test_leave_record_requires_zero_capacity(tmp_path):
    payload = {
        "record_id": "LV1", "employee_id": "EMP102", "event_type": "APPROVED_LEAVE",
        "start_date": "2026-12-21", "end_date": "2026-12-25",
        "weekly_available_hours": 0, "source_version": "v1",
    }
    result = Member3QualityGate(tmp_path / "audit.jsonl").validate_and_scrub(bronze("DS18", payload))
    assert result.status == "PASS"


def test_audit_records_decision_without_raw_payload(tmp_path):
    payload = {"record_id": "FB1", "employee_id": "EMP101", "feedback_type": "INTERVIEW",
               "author_role": "HIRING_MANAGER", "raw_notes": "person@example.com",
               "event_timestamp": "2026-12-01T11:00:00Z", "overall_rating": 4.0}
    gate = Member3QualityGate(tmp_path / "audit.jsonl")
    gate.validate_and_scrub(bronze("DS05", payload))
    line = json.loads((tmp_path / "audit.jsonl").read_text().splitlines()[0])
    assert line["gate_version"] == "member3-quality-gate-1.2.0"
    assert "raw_notes" not in line
    assert "person@example.com" not in json.dumps(line)
def test_all_four_pii_types_and_multiple_occurrences_are_masked(tmp_path):
    payload = {
        "record_id": "FB-PII-001",
        "employee_id": "EMP101",
        "feedback_type": "INTERVIEW",
        "author_role": "HIRING_MANAGER",
        "raw_notes": (
            "Email user@example.com and admin@example.com. "
            "Call 9876543210 or 9123456789. "
            "PAN ABCDE1234F. Aadhaar 1234 5678 9012."
        ),
        "event_timestamp": "2026-12-01T11:00:00Z",
        "overall_rating": 4.0,
    }

    audit_path = tmp_path / "audit.jsonl"
    result = Member3QualityGate(audit_path).validate_and_scrub(
        bronze("DS05", payload)
    )

    cleaned = result.scrubbed_payload["raw_notes"]

    assert result.status == "WARN"
    assert "[REDACTED_EMAIL]" in cleaned
    assert "[REDACTED_PHONE]" in cleaned
    assert "[REDACTED_PAN]" in cleaned
    assert "[REDACTED_AADHAAR]" in cleaned

    assert cleaned.count("[REDACTED_EMAIL]") == 2
    assert cleaned.count("[REDACTED_PHONE]") == 2

    for original in (
        "user@example.com", "admin@example.com",
        "9876543210", "9123456789",
        "ABCDE1234F", "1234 5678 9012",
    ):
        assert original not in cleaned

    audit_text = audit_path.read_text(encoding="utf-8")
    for original in (
        "user@example.com", "admin@example.com",
        "9876543210", "9123456789",
        "ABCDE1234F", "1234 5678 9012",
    ):
        assert original not in audit_text


def test_nested_pii_is_recursively_masked(tmp_path):
    payload = {
        "record_id": "FB-PII-002",
        "employee_id": "EMP101",
        "feedback_type": "INTERVIEW",
        "author_role": "HIRING_MANAGER",
        "raw_notes": "No sensitive information here.",
        "review_details": {
            "reviewer_comments": [
                "Contact nested@example.com",
                {
                    "phone": "9876543210",
                    "additional_notes": "PAN ABCDE1234F",
                },
            ],
        },
        "event_timestamp": "2026-12-01T11:00:00Z",
        "overall_rating": 4.0,
    }

    result = Member3QualityGate(tmp_path / "audit.jsonl").validate_and_scrub(
        bronze("DS05", payload)
    )

    assert result.status == "WARN"

    nested = result.scrubbed_payload["review_details"]["reviewer_comments"]

    assert "[REDACTED_EMAIL]" in nested[0]
    assert nested[1]["phone"] == "[REDACTED_PHONE]"
    assert "[REDACTED_PAN]" in nested[1]["additional_notes"]

    assert "nested@example.com" not in json.dumps(result.scrubbed_payload)
    assert "9876543210" not in json.dumps(result.scrubbed_payload)
    assert "ABCDE1234F" not in json.dumps(result.scrubbed_payload)


def test_non_pii_text_is_preserved(tmp_path):
    payload = {
        "record_id": "FB-PII-003",
        "employee_id": "EMP101",
        "feedback_type": "INTERVIEW",
        "author_role": "HIRING_MANAGER",
        "raw_notes": "Strong Python skills. Needs improvement in system design.",
        "event_timestamp": "2026-12-01T11:00:00Z",
        "overall_rating": 4.0,
    }

    result = Member3QualityGate(tmp_path / "audit.jsonl").validate_and_scrub(
        bronze("DS05", payload)
    )

    assert result.status == "PASS"
    assert (
        result.scrubbed_payload["raw_notes"]
        == payload["raw_notes"]
    )


def test_employee_quarantine_propagation_is_context_driven(tmp_path):
    payload = {"record_id": "FB-E2", "employee_id": "E2", "feedback_type": "INTERVIEW",
               "author_role": "HIRING_MANAGER", "raw_notes": "Ordinary feedback",
               "event_timestamp": "2026-12-01T11:00:00Z", "overall_rating": 4.0}
    result = Member3QualityGate(tmp_path / "audit.jsonl").validate_and_scrub(
        bronze("DS05", payload), {"quarantined_employee_ids": {"E2"}}
    )
    assert result.status == "QUARANTINE"
    assert "EMPLOYEE_PROFILE_QUARANTINED" in result.violations

def test_employee_identifier_alone_does_not_trigger_quarantine(tmp_path):
    payload = {"record_id": "FB-104", "employee_id": "EMP104", "feedback_type": "INTERVIEW",
               "author_role": "HIRING_MANAGER", "raw_notes": "Ordinary feedback",
               "event_timestamp": "2026-12-01T11:00:00Z", "overall_rating": 4.0}
    result = Member3QualityGate(tmp_path / "audit.jsonl").validate_and_scrub(bronze("DS05", payload), {})
    assert result.status in {"PASS", "WARN"}
    assert "EMPLOYEE_PROFILE_QUARANTINED" not in result.violations


def test_structured_pii_keys_are_masked_even_without_regex_match(tmp_path):
    payload = {"record_id": "FB-PII", "employee_id": "E1", "feedback_type": "INTERVIEW",
               "author_role": "HIRING_MANAGER", "raw_notes": "No PII in free text",
               "email_address": "not-a-valid-email", "phone_number": "private",
               "event_timestamp": "2026-12-01T11:00:00Z", "overall_rating": 4.0}
    result = Member3QualityGate(tmp_path / "audit.jsonl").validate_and_scrub(bronze("DS05", payload))
    assert result.scrubbed_payload["email_address"] == "[REDACTED_EMAIL]"
    assert result.scrubbed_payload["phone_number"] == "[REDACTED_PHONE]"
    assert result.status == "WARN"


def test_boolean_schedule_hours_are_rejected(tmp_path):
    payload = {"record_id": "SCH-BOOL", "employee_id": "E1", "event_type": "SHIFT",
               "start_date": "2026-12-01", "end_date": "2026-12-02",
               "weekly_available_hours": True}
    result = Member3QualityGate(tmp_path / "audit.jsonl").validate_and_scrub(bronze("DS19", payload))
    assert result.status == "QUARANTINE"
    assert "INVALID_AVAILABLE_HOURS" in result.violations
