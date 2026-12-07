"""Schema, mandatory-field, type, enum, duplicate and schedule validation (Phase 2, tests A-D)."""
import copy

import pytest

from src.quality_governance import Member3QualityGate
from src.quality_governance.context import build_validation_context
from src.quality_governance.schedule_rules import (
    AVAILABLE, FEED_EMPTY, FEED_FAILED, FEED_MISSING, INVALID_RECORD, NO_RECORD_FOR_EMPLOYEE,
    VALID_ZERO_AVAILABILITY, classify_schedule_state,
)

from tests.conftest import make_bronze

VALID_DS01 = {
    "record_id": "REC-DS01-E1", "employee_id": "E1", "display_name": "Test Person",
    "scenario_type": "ONBOARDING", "current_role": "New hire", "target_role": "AI Engineer",
    "current_role_id": "JD-NEW", "target_role_id": "JD-AI-ENG", "existing_skills": "Python|SQL",
    "required_skills": "ML", "weekly_learning_hours": 6.0, "department": "Eng",
    "shift_pattern": "DAY_GENERAL", "source_version": "v2.0", "event_timestamp": "2026-11-24T09:00:00Z",
}
VALID_DS18 = {
    "record_id": "LV-1", "employee_id": "E1", "event_type": "APPROVED_LEAVE", "start_date": "2026-12-21",
    "end_date": "2026-12-25", "weekly_available_hours": 0.0, "load_severity": "CRITICAL",
    "source_version": "v1.0", "event_timestamp": "2026-12-01T09:00:00Z",
}


@pytest.fixture
def gate(tmp_path):
    return Member3QualityGate(tmp_path / "audit.jsonl")


def run(gate, source_id, payload, context=None):
    return gate.validate_and_scrub(make_bronze(source_id, payload), context)


def test_complete_valid_record_passes(gate):
    result = run(gate, "DS01", VALID_DS01)
    assert result.status == "PASS" and result.violations == []


def test_missing_single_mandatory_field_yields_one_specific_violation(gate):
    payload = {k: v for k, v in VALID_DS01.items() if k != "department"}
    result = run(gate, "DS01", payload)
    assert result.status == "QUARANTINE"
    assert result.violations.count("MISSING_REQUIRED_FIELD:department") == 1


def test_multiple_missing_mandatory_fields_are_all_reported(gate):
    payload = {k: v for k, v in VALID_DS01.items() if k not in {"department", "shift_pattern", "target_role"}}
    result = run(gate, "DS01", payload)
    missing = {v for v in result.violations if v.startswith("MISSING_REQUIRED_FIELD:")}
    assert missing == {f"MISSING_REQUIRED_FIELD:{f}" for f in ("department", "shift_pattern", "target_role")}


@pytest.mark.parametrize("blank", [None, "", "   "])
def test_null_and_empty_strings_count_as_missing(gate, blank):
    result = run(gate, "DS01", {**VALID_DS01, "display_name": blank})
    assert "MISSING_REQUIRED_FIELD:display_name" in result.violations
    assert result.status == "QUARANTINE"


def test_empty_payload_reports_every_mandatory_field(gate):
    result = run(gate, "DS03", {"record_id": "X"})
    assert result.status == "QUARANTINE"
    assert "MISSING_REQUIRED_FIELD:jd_id" in result.violations
    assert "MISSING_REQUIRED_FIELD:effective_from" in result.violations


def test_non_object_payload_is_quarantined_without_crashing(gate):
    record = make_bronze("DS01", {"record_id": "R"})
    object.__setattr__(record, "payload", ["not", "an", "object"])
    result = gate.validate_and_scrub(record)
    assert result.status == "QUARANTINE" and "PAYLOAD_NOT_OBJECT" in result.violations


@pytest.mark.parametrize("field,value,code", [
    ("display_name", {"nested": "x"}, "INVALID_FIELD_TYPE:display_name"),
    ("department", ["a", "b"], "INVALID_FIELD_TYPE:department"),
    ("employee_id", "E 1;DROP", "INVALID_IDENTIFIER_FORMAT:employee_id"),
    ("hire_date", "24-11-2026", "INVALID_DATE_FORMAT:hire_date"),
    ("event_timestamp", "yesterday", "INVALID_TIMESTAMP_FORMAT:event_timestamp"),
    ("scenario_type", "CONTRACTOR", "INVALID_SCENARIO_TYPE"),
    ("weekly_learning_hours", "many", "NON_NUMERIC_WEEKLY_LEARNING_CAPACITY"),
    ("weekly_learning_hours", -1, "INVALID_WEEKLY_LEARNING_CAPACITY"),
    ("weekly_learning_hours", True, "NON_NUMERIC_WEEKLY_LEARNING_CAPACITY"),
])
def test_invalid_types_formats_and_enums_are_quarantined(gate, field, value, code):
    result = run(gate, "DS01", {**VALID_DS01, field: value})
    assert result.status == "QUARANTINE" and code in result.violations


def test_invalid_enum_on_feedback_and_severity(gate):
    fb = {"record_id": "FB1", "employee_id": "E1", "feedback_type": "GOSSIP", "author_role": "PEER",
          "raw_notes": "ok", "overall_rating": 3, "visibility_scope": "EVERYONE",
          "event_timestamp": "2026-12-01T00:00:00Z"}
    result = run(gate, "DS08", fb)
    assert {"INVALID_ENUM_VALUE:feedback_type", "INVALID_ENUM_VALUE:visibility_scope"} <= set(result.violations)
    sched = run(gate, "DS20", {**VALID_DS18, "event_type": "BASELINE_CAPACITY", "load_severity": "SEVERE"})
    assert "INVALID_ENUM_VALUE:load_severity" in sched.violations


def test_promotion_cross_field_consistency(gate):
    payload = {**VALID_DS01, "scenario_type": "PROMOTION", "current_role_id": "JD-X", "target_role_id": "JD-X"}
    assert "PROMOTION_CURRENT_EQUALS_TARGET" in run(gate, "DS01", payload).violations


def test_jd_effective_range_cross_field(gate):
    jd = {"record_id": "J", "jd_id": "JD-1", "jd_version": "v1.0", "role_title": "T", "required_skills": ["a"],
          "effective_from": "2026-05-01", "effective_to": "2026-01-01", "is_active": False}
    assert "INVALID_JD_EFFECTIVE_RANGE" in run(gate, "DS03", jd).violations


def test_duplicate_identifiers_quarantine_both_copies(gate):
    a = make_bronze("DS01", {**VALID_DS01, "record_id": "R-A"})
    b = make_bronze("DS01", {**VALID_DS01, "record_id": "R-B"})
    ctx = build_validation_context([a, b])
    for record in (a, b):
        result = gate.validate_and_scrub(record, ctx)
        assert result.status == "QUARANTINE"
        assert "DUPLICATE_IDENTIFIER:employee_id" in result.violations


def test_unique_identifiers_do_not_trigger_duplicate_rule(gate):
    a = make_bronze("DS01", {**VALID_DS01, "record_id": "R-A"})
    b = make_bronze("DS01", {**VALID_DS01, "record_id": "R-B", "employee_id": "E2"})
    ctx = build_validation_context([a, b])
    assert gate.validate_and_scrub(a, ctx).status == "PASS"


def test_unexpected_internal_error_fails_closed_without_leaking_payload(gate, monkeypatch):
    secret = "secret-token-9876543210@example.com"

    def boom(*_args, **_kwargs):
        raise RuntimeError(f"leaked {secret}")

    monkeypatch.setattr("src.quality_governance.gate.validate_schema", boom)
    result = run(gate, "DS01", {**VALID_DS01, "display_name": secret})
    assert result.status == "QUARANTINE"
    assert result.violations == ["GATE_INTERNAL_ERROR:RuntimeError"]
    assert secret not in str(result) and secret not in gate.audit_path.read_text()


# ---- schedule validation -------------------------------------------------------------------
def test_valid_zero_availability_leave_passes(gate):
    assert run(gate, "DS18", VALID_DS18).status == "PASS"


@pytest.mark.parametrize("override,code", [
    ({"weekly_available_hours": -2}, "INVALID_AVAILABLE_HOURS"),
    ({"weekly_available_hours": 200}, "INVALID_AVAILABLE_HOURS"),
    ({"weekly_available_hours": "lots"}, "INVALID_AVAILABLE_HOURS"),
    ({"start_date": "2026-13-45"}, "INVALID_SCHEDULE_DATE"),
    ({"end_date": "2026-12-01", "start_date": "2026-12-20"}, "SCHEDULE_END_BEFORE_START"),
    ({"start_date": "2025-01-01", "end_date": "2026-12-25"}, "SCHEDULE_PERIOD_TOO_LONG"),
    ({"weekly_available_hours": 5.0}, "APPROVED_LEAVE_HAS_NONZERO_CAPACITY"),
])
def test_invalid_schedule_records_are_quarantined(gate, override, code):
    result = run(gate, "DS18", {**VALID_DS18, **override})
    assert result.status == "QUARANTINE" and code in result.violations


@pytest.mark.parametrize("source_id", ["DS20", "DS21", "DS22", "DS23"])
def test_workload_and_calendar_feeds_have_a_mandatory_contract(gate, source_id):
    payload = copy.deepcopy(VALID_DS18)
    payload.update({"event_type": "RELEASE_CRUNCH", "weekly_available_hours": 2.0, "load_severity": "HIGH"})
    assert run(gate, source_id, payload).status == "PASS"
    del payload["start_date"]
    result = run(gate, source_id, payload)
    assert result.status == "QUARANTINE" and "MISSING_REQUIRED_FIELD:start_date" in result.violations


def test_unrealistic_learning_hours_require_review_not_rejection(gate):
    result = run(gate, "DS20", {**VALID_DS18, "event_type": "BASELINE_CAPACITY", "weekly_available_hours": 90.0,
                                "load_severity": "LOW"})
    assert result.status == "WARN"
    assert "REVIEW_REQUIRED:IMPLAUSIBLE_WEEKLY_AVAILABLE_HOURS" in result.violations
    profile = run(gate, "DS01", {**VALID_DS01, "weekly_learning_hours": 80})
    assert profile.status == "WARN" and "REVIEW_REQUIRED:IMPLAUSIBLE_WEEKLY_LEARNING_HOURS" in profile.violations


# ---- Silver contract -------------------------------------------------------------------------------
SILVER_CASES = [
    ("DS03", {"record_id": "J", "jd_id": "JD-1", "jd_version": "v1.0", "role_title": "T", "required_skills": ["a"],
              "effective_from": "2026-01-01", "role_level": "L2", "department": "D"}, ["role_level", "department"]),
    ("DS09", {"record_id": "D1", "delivery_id": "D1", "employee_id": "E1", "project_name": "P",
              "role_in_project": "R", "delivery_outcome": "OK", "completed_date": "2026-09-15",
              "tech_stack_used": "Python"}, ["tech_stack_used"]),
    ("DS12", {"record_id": "S1", "stack_assignment_id": "S1", "employee_id": "E1", "current_stack": ["a"],
              "target_stack": ["b"], "target_delivery_date": "2027-01-04", "assignment_name": "PoC",
              "ramp_up_urgency": "HIGH"}, ["assignment_name", "ramp_up_urgency"]),
    ("DS13", {"record_id": "C1", "module_id": "M1", "module_title": "T", "catalog_version": "2026.2",
              "skills_covered": "Git", "estimated_hours": 3.0, "modality": "SELF_PACED", "domain": "Eng"}, ["domain"]),
    ("DS14", {"record_id": "P1", "module_id": "M1", "prerequisites": []}, ["module_id"]),
    ("DS20", {**VALID_DS18, "event_type": "BASELINE_CAPACITY", "weekly_available_hours": 6.0,
              "load_severity": "LOW"}, ["load_severity"]),
]


@pytest.mark.parametrize("source_id,payload,keys", SILVER_CASES)
def test_keys_indexed_directly_by_silver_are_enforced_so_load_cannot_crash(gate, source_id, payload, keys):
    ctx = {"enforce_silver_contract": True}
    assert run(gate, source_id, payload, ctx).status == "PASS"
    for key in keys:
        broken = {k: v for k, v in payload.items() if k != key}
        result = run(gate, source_id, broken, ctx)
        assert result.status == "QUARANTINE" and f"MISSING_REQUIRED_FIELD:{key}" in result.violations
        # Without the pipeline flag the original lenient contract is unchanged (backward compatible).
        assert f"MISSING_REQUIRED_FIELD:{key}" not in run(gate, source_id, broken).violations


# ---- schedule feed-state semantics -----------------------------------------------------------
def test_missing_failed_and_empty_feeds_are_never_zero_or_unrestricted():
    for status, state in (("NOT_REGISTERED", FEED_MISSING), ("INGESTION_FAILED", FEED_FAILED), ("EMPTY", FEED_EMPTY)):
        result = classify_schedule_state("E1", [], status)
        assert result["state"] == state and result["usable"] is False
        assert result["weekly_available_hours"] is None  # neither 0 nor unlimited


def test_valid_zero_availability_is_distinct_from_missing_data():
    zero = classify_schedule_state("E1", [{"employee_id": "E1", "weekly_available_hours": 0.0}], "PRESENT")
    assert zero["state"] == VALID_ZERO_AVAILABILITY and zero["usable"] and zero["weekly_available_hours"] == 0.0
    absent = classify_schedule_state("E9", [{"employee_id": "E1", "weekly_available_hours": 6.0}], "PRESENT")
    assert absent["state"] == NO_RECORD_FOR_EMPLOYEE and not absent["usable"]
    ok = classify_schedule_state("E1", [{"employee_id": "E1", "weekly_available_hours": 6.0}], "PRESENT")
    assert ok["state"] == AVAILABLE and ok["weekly_available_hours"] == 6.0


def test_invalid_schedule_record_is_not_silently_used():
    result = classify_schedule_state("E1", [{"employee_id": "E1", "weekly_available_hours": "n/a"}], "PRESENT")
    assert result["state"] == INVALID_RECORD and not result["usable"]
