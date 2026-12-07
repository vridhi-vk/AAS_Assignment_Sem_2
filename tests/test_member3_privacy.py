"""PII detection, recursive masking, sensitivity classification and privacy acceptance (Phase 5, tests J-L, Q, R)."""
import json

import pytest

from src.quality_governance import Member3QualityGate
from src.quality_governance.audit import GovernanceAuditLogger
from src.quality_governance.privacy import (
    CONFIDENTIAL_HR, EMPLOYEE_PERSONAL, HANDLING_POLICY, HIGHLY_RESTRICTED, PUBLIC_INTERNAL,
    classify_field, classify_payload, redact_text, sanitize_for_log, scrub,
)
from src.storage.validation_contract import QuarantineStore

from tests.conftest import make_bronze


@pytest.mark.parametrize("text,kind,secret", [
    ("mail me at asha.rao@corp-example.com", "EMAIL", "asha.rao@corp-example.com"),
    ("call +91-9876543210 today", "PHONE", "9876543210"),
    ("PAN ABCDE1234F on file", "PAN", "ABCDE1234F"),
    ("Aadhaar 4829 1940 7712", "AADHAAR", "4829 1940 7712"),
    ("DOB: 14/03/1991", "DOB", "14/03/1991"),
    ("Date of birth is 1991-03-14", "DOB", "1991-03-14"),
    ("Home address: 12, MG Road, Indiranagar, Bengaluru 560038", "ADDRESS", "MG Road"),
    ("currently residing at Flat 4B Green Meadows Colony", "ADDRESS", "Green Meadows"),
    ("Passport No: K1234567", "PASSPORT", "K1234567"),
    ("bank account number 123456789012", "BANK_ACCOUNT", "123456789012"),
    ("IFSC HDFC0001234", "IFSC", "HDFC0001234"),
])
def test_pii_types_are_detected_and_original_value_is_absent(text, kind, secret):
    cleaned, paths, types = scrub(text)
    assert kind in types and secret not in cleaned and f"[REDACTED_{kind}]" in cleaned and paths == ["$"]


@pytest.mark.parametrize("text", [
    "Needs stronger Kubernetes and Terraform skills",
    "Scored 4.5 on the system design assessment in 2026",
    "Led a team of 12 engineers; delivered REST API gateway on Python 3.12",
    "Address performance regressions in the checkout service",
    "Ananya Verma leads the Applied AI team",  # names are not masked in free text (documented)
])
def test_legitimate_competency_text_is_preserved(text):
    cleaned, _paths, types = scrub(text)
    assert cleaned == text and types == []


def test_nested_dicts_lists_and_nested_lists_are_masked_recursively():
    payload = {
        "profile": {"contacts": [{"email": "a@b.com"}, {"note": "ring 9123456780"}]},
        "history": [["PAN ABCDE1234F", ["deep: DOB: 01/02/1990"]], "ok"],
        "tuple_like": ("mail x.y@z.org",),
        "skills": ["Python", "SQL"],
    }
    cleaned, paths, types = scrub(payload)
    dumped = json.dumps(cleaned)
    for secret in ("a@b.com", "9123456780", "ABCDE1234F", "01/02/1990", "x.y@z.org"):
        assert secret not in dumped
    assert {"EMAIL", "PHONE", "PAN", "DOB"} <= set(types)
    assert cleaned["skills"] == ["Python", "SQL"]
    assert "$.profile.contacts[0].email" in paths and "$.history[0][1][0]" in paths


def test_keyed_pii_fields_are_masked_without_regex_match_and_input_is_not_mutated():
    payload = {"date_of_birth": "March 1991", "home_address": "somewhere", "dob": 19910314, "skills": "SQL"}
    snapshot = json.dumps(payload, sort_keys=True)
    cleaned, _paths, types = scrub(payload)
    assert cleaned["date_of_birth"] == "[REDACTED_DOB]" and cleaned["home_address"] == "[REDACTED_ADDRESS]"
    assert cleaned["dob"] == "[REDACTED_DOB]" and cleaned["skills"] == "SQL"
    assert json.dumps(payload, sort_keys=True) == snapshot


def test_sensitivity_classification_and_handling_policy():
    assert classify_field("display_name") == EMPLOYEE_PERSONAL
    assert classify_field("weekly_available_hours") == CONFIDENTIAL_HR
    assert classify_field("raw_notes") == HIGHLY_RESTRICTED
    assert classify_field("promotion_nominated") == HIGHLY_RESTRICTED
    assert classify_field("module_title") == PUBLIC_INTERNAL
    found = classify_payload({"display_name": "x", "nested": [{"appraisal_rating": 4, "module_id": "M"}]})
    assert found == {"$.display_name": EMPLOYEE_PERSONAL, "$.nested[0].appraisal_rating": HIGHLY_RESTRICTED}
    assert set(HANDLING_POLICY) == {PUBLIC_INTERNAL, EMPLOYEE_PERSONAL, CONFIDENTIAL_HR, HIGHLY_RESTRICTED}
    assert HANDLING_POLICY[HIGHLY_RESTRICTED]["log_values"] is False
    assert "EMPLOYEE" not in HANDLING_POLICY[HIGHLY_RESTRICTED]["authorized_roles"]


def feedback_with_pii():
    return {"record_id": "FB-1", "employee_id": "E1", "feedback_type": "INTERVIEW", "author_role": "HIRING_MANAGER",
            "visibility_scope": "HR_RESTRICTED", "overall_rating": 4.0, "event_timestamp": "2026-12-01T11:00:00Z",
            "raw_notes": "Phone 9876543210, DOB: 14/03/1991, home address: 12 MG Road Bengaluru",
            "positives": ["reach at e1@example.com"], "extra": {"pan": "ABCDE1234F"}}


def test_gate_scrubbed_output_audit_and_quarantine_never_contain_raw_pii(tmp_path):
    audit_path = tmp_path / "audit.jsonl"
    gate = Member3QualityGate(audit_path)
    record = make_bronze("DS05", {**feedback_with_pii(), "overall_rating": 99})  # force a quarantine
    decision = gate.validate_and_scrub(record)
    assert decision.status == "QUARANTINE"
    secrets = ["9876543210", "14/03/1991", "12 MG Road", "e1@example.com", "ABCDE1234F"]
    scrubbed = json.dumps(decision.scrubbed_payload)
    store = QuarantineStore(tmp_path / "quarantine")
    path = store.write(record, decision)
    for secret in secrets:
        assert secret not in scrubbed
        assert secret not in audit_path.read_text()
        assert secret not in path.read_text()
    assert "PII_DETECTED_AND_MASKED" in " ".join(decision.violations)


def test_exception_and_log_messages_do_not_leak_sensitive_payloads():
    message = "failed for 9876543210 mail a.b@c.com PAN ABCDE1234F"
    cleaned = redact_text(message)
    assert "9876543210" not in cleaned and "a.b@c.com" not in cleaned and "ABCDE1234F" not in cleaned


def test_governance_audit_logger_sanitises_details(tmp_path):
    audit = GovernanceAuditLogger(tmp_path / "gov.jsonl")
    audit.emit("TEST", details={"raw_notes": "secret story", "email": "p@q.com",
                                "msg": "contact 9876543210", "nested": [{"display_name": "Real Name"}]})
    text = (tmp_path / "gov.jsonl").read_text()
    for secret in ("secret story", "p@q.com", "9876543210", "Real Name"):
        assert secret not in text
    event = json.loads(text)
    assert event["audit_schema_version"] and event["event_id"] and event["event_fingerprint"]


def test_sanitize_for_log_preserves_safe_metadata():
    assert sanitize_for_log({"count": 3, "codes": ["A", "B"], "positives": ["x"]}) == {
        "count": 3, "codes": ["A", "B"], "positives": "[OMITTED]"}


def test_audit_event_fingerprint_is_reproducible_but_event_ids_are_unique(tmp_path):
    audit = GovernanceAuditLogger(tmp_path / "g.jsonl")
    a = audit.emit("X", run_id="R", source_id="DS01", record_ref="r", status="PASS", violation_codes=["B", "A"])
    b = audit.emit("X", run_id="R", source_id="DS01", record_ref="r", status="PASS", violation_codes=["A", "B"])
    assert a["event_fingerprint"] == b["event_fingerprint"] and a["event_id"] != b["event_id"]


# ---- hardening: identifiers justified by the synthetic dataset ---------------------------------------------
@pytest.mark.parametrize("text,secret", [
    ("Contact: +91 98765 43210 for scheduling", "98765 43210"),
    ("mobile: 98765-43210", "98765-43210"),
    ("whatsapp 98765 43210", "98765 43210"),
])
def test_spaced_indian_mobile_numbers_with_a_cue_are_masked(text, secret):
    cleaned, _paths, types = scrub(text)
    assert "PHONE" in types and secret not in cleaned


@pytest.mark.parametrize("text", [
    "Budget range 60000 80000 approved", "Salary band 60000-80000", "Ticket 98765 mentioned twice",
    "Completed 12 modules between 2026 and 2027",
])
def test_number_ranges_without_a_phone_cue_are_not_masked(text):
    assert scrub(text)[0] == text


def owner(display_name="Rohan Kulkarni"):
    from src.quality_governance.privacy import name_pattern
    return name_pattern([display_name])


def test_owners_own_name_is_masked_in_free_text_but_not_other_words():
    text = "Peers trust Rohan on service code. Rohan Kulkarni leads the System Design RFC; kulkarni-style naming."
    cleaned, paths, types = scrub({"raw_notes": text}, names=owner())
    assert "Rohan" not in cleaned["raw_notes"] and "Kulkarni leads" not in cleaned["raw_notes"]
    assert "System Design RFC" in cleaned["raw_notes"] and "kulkarni-style" in cleaned["raw_notes"]  # case-sensitive
    assert types == ["PERSON_NAME"] and paths == ["$.raw_notes"]


def test_display_name_field_is_a_controlled_structured_field_and_is_not_rewritten():
    cleaned, _paths, _types = scrub({"display_name": "Rohan Kulkarni", "note": "Rohan is ready"}, names=owner())
    assert cleaned["display_name"] == "Rohan Kulkarni" and cleaned["note"] == "[REDACTED_NAME] is ready"


def test_other_peoples_names_and_short_or_generic_name_parts_are_not_detected():
    cleaned = scrub("Mentor Priya reviewed; Dr. Rao agreed", names=owner())[0]
    assert cleaned == "Mentor Priya reviewed; Dr. Rao agreed"  # documented limitation: only the record owner's name
    assert scrub("Al is new", names=owner("Al Li"))[0] == "Al is new"  # name parts shorter than 3 letters ignored


def test_gate_masks_the_record_owners_name_in_notes_and_flags_the_masking(tmp_path):
    from src.quality_governance.context import build_validation_context
    profile = make_bronze("DS01", {
        "record_id": "R1", "employee_id": "E7", "display_name": "Meera Nair", "scenario_type": "POC_SHIFT",
        "current_role": ".NET Developer", "target_role": "GenAI PoC", "target_role_id": "POC-GENAI-01",
        "existing_skills": "C#", "weekly_learning_hours": 6, "department": "D", "shift_pattern": "DAY_GENERAL",
        "source_version": "v2.0", "event_timestamp": "2026-12-01T09:00:00Z"})
    note = make_bronze("DS05", {
        "record_id": "FB7", "employee_id": "E7", "feedback_type": "INTERVIEW", "author_role": "HIRING_MANAGER",
        "visibility_scope": "HR_RESTRICTED", "overall_rating": 4.0, "event_timestamp": "2026-12-01T11:00:00Z",
        "raw_notes": "Meera Nair is strong in Python and LangChain; ask Meera about GCP."})
    context = build_validation_context([profile, note])
    gate = Member3QualityGate(tmp_path / "audit.jsonl")
    result = gate.validate_and_scrub(note, context)
    assert result.status == "WARN" and "PII_DETECTED_AND_MASKED:PERSON_NAME" in result.violations
    assert result.scrubbed_payload["raw_notes"] == "[REDACTED_NAME] is strong in Python and LangChain; ask [REDACTED_NAME] about GCP."
    assert "Meera" not in (tmp_path / "audit.jsonl").read_text()
    assert gate.validate_and_scrub(profile, context).scrubbed_payload["display_name"] == "Meera Nair"
    assert context["employee_names"] == {"E7": "Meera Nair"}


def test_names_are_masked_in_the_silver_documents_while_competency_content_is_kept(shared_run):
    docs = shared_run["pipeline"].silver.get_dataframe("unstructured_documents")
    text = " ".join(docs["title"].astype(str)) + " " + " ".join(docs["raw_content"].astype(str))
    for name in ("Ananya", "Rohan", "Meera", "Vikram"):
        assert name not in text, name
    assert "Cloud resilience" in text and "LangChain" in text and "[REDACTED_NAME]" in text
