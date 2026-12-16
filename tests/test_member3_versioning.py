"""JD and rubric version validation against central registries (Phase 4, tests H and I)."""
from datetime import date

import pytest

from src.quality_governance import Member3QualityGate
from src.quality_governance.context import build_validation_context
from src.quality_governance.versioning import JDVersionRegistry, RubricRegistry, assess_assessment_traceability

from tests.conftest import make_bronze

TODAY = date(2026, 12, 7)


def jd(version, active=True, effective_from="2026-01-01", jd_id="JD-AI-ENG", **extra):
    return {"record_id": f"REC-{jd_id}-{version}", "jd_id": jd_id, "jd_version": version, "role_title": "AI Engineer",
            "required_skills": ["ML"], "is_active": active, "effective_from": effective_from,
            "event_timestamp": "2026-01-01T00:00:00Z", **extra}


def registry(*payloads):
    return JDVersionRegistry.from_payloads(payloads)


# ------------------------------------------------------------------ JD registry
def test_current_active_version_is_valid():
    assert registry(jd("v2.0")).evaluate_reference("JD-AI-ENG", "v2.0", TODAY) == []


def test_missing_unknown_and_unregistered_jd_versions():
    reg = registry(jd("v2.0"))
    assert reg.evaluate_reference("JD-AI-ENG", None, TODAY) == ["JD_VERSION_MISSING"]
    assert reg.evaluate_reference("JD-AI-ENG", "  ", TODAY) == ["JD_VERSION_MISSING"]
    assert reg.evaluate_reference("JD-AI-ENG", "v9.9", TODAY) == ["JD_VERSION_UNKNOWN"]
    assert reg.evaluate_reference("JD-NOPE", "v2.0", TODAY) == ["JD_NOT_FOUND"]


def test_superseded_version_is_rejected():
    reg = registry(jd("v1.0", active=False, effective_from="2025-01-01"), jd("v2.0"))
    assert reg.evaluate_reference("JD-AI-ENG", "v1.0", TODAY) == ["JD_VERSION_SUPERSEDED"]
    assert reg.evaluate_reference("JD-AI-ENG", "v2.0", TODAY) == []


def test_explicit_superseded_by_marker_and_effective_to_expiry():
    assert registry(jd("v1.0", superseded_by="v2.0")).evaluate_reference("JD-AI-ENG", "v1.0", TODAY) == [
        "JD_VERSION_SUPERSEDED"]
    assert registry(jd("v1.0", effective_to="2026-06-30")).evaluate_reference("JD-AI-ENG", "v1.0", TODAY) == [
        "JD_VERSION_SUPERSEDED"]


def test_inactive_without_successor_is_inactive_not_superseded():
    assert registry(jd("v0.9", active=False)).evaluate_reference("JD-AI-ENG", "v0.9", TODAY) == ["JD_VERSION_INACTIVE"]


def test_future_effective_version_cannot_be_used_prematurely():
    reg = registry(jd("v3.0", effective_from="2027-03-01"))
    assert reg.evaluate_reference("JD-AI-ENG", "v3.0", TODAY) == ["JD_VERSION_NOT_YET_EFFECTIVE"]
    assert reg.evaluate_reference("JD-AI-ENG", "v3.0", date(2027, 3, 1)) == []  # boundary: effective date itself


def test_duplicate_active_versions_are_detected_on_entries_and_references():
    reg = registry(jd("v2.0"), jd("v2.1", effective_from="2026-03-01"))
    assert reg.duplicate_active_ids() == {"JD-AI-ENG": ["v2.0", "v2.1"]}
    assert "JD_DUPLICATE_ACTIVE_VERSION" in reg.check_entry("JD-AI-ENG", "v2.0")
    assert "JD_DUPLICATE_ACTIVE_VERSION" in reg.evaluate_reference("JD-AI-ENG", "v2.0", TODAY)


def test_invalid_active_version_and_effective_date():
    reg = registry(jd("two-point-oh"), jd("v1.0", jd_id="JD-B", effective_from="not-a-date"))
    assert {"INVALID_JD_VERSION_FORMAT", "JD_INVALID_ACTIVE_VERSION"} <= set(
        reg.check_entry("JD-AI-ENG", "two-point-oh"))
    assert "JD_INVALID_ACTIVE_VERSION" in reg.check_entry("JD-B", "v1.0")


# ------------------------------------------------------------------ gate integration (DS03 / DS04 / DS01)
def ds04(jd_id="JD-AI-ENG", version="v2.0"):
    return {"record_id": "MAT-1", "matrix_id": "MAT-1", "jd_id": jd_id, "jd_version": version,
            "competency_name": "ML", "required_level": 3, "weight": 0.4, "source_version": version,
            "event_timestamp": "2026-01-01T00:00:00Z"}


def gate_ctx(*jd_payloads):
    records = [make_bronze("DS03", p) for p in jd_payloads]
    return build_validation_context(records, as_of=TODAY)


@pytest.mark.parametrize("version,expected_code", [
    ("v1.0", "JD_VERSION_SUPERSEDED"), ("v9.9", "JD_VERSION_UNKNOWN"), (None, "JD_VERSION_MISSING"),
])
def test_competency_records_referencing_outdated_jd_are_quarantined(tmp_path, version, expected_code):
    ctx = gate_ctx(jd("v1.0", active=False, effective_from="2025-01-01"), jd("v2.0"))
    payload = ds04(version=version)
    if version is None:
        payload["jd_version"] = None
    result = Member3QualityGate(tmp_path / "a.jsonl").validate_and_scrub(make_bronze("DS04", payload), ctx)
    assert result.status == "QUARANTINE" and expected_code in result.violations


def test_competency_referencing_current_jd_passes(tmp_path):
    ctx = gate_ctx(jd("v1.0", active=False, effective_from="2025-01-01"), jd("v2.0"))
    result = Member3QualityGate(tmp_path / "a.jsonl").validate_and_scrub(make_bronze("DS04", ds04()), ctx)
    assert result.status == "PASS"


def test_ds03_duplicate_active_versions_quarantine_the_jd_records(tmp_path):
    payloads = [jd("v2.0"), jd("v2.1", effective_from="2026-03-01")]
    ctx = gate_ctx(*payloads)
    gate = Member3QualityGate(tmp_path / "a.jsonl")
    for payload in payloads:
        result = gate.validate_and_scrub(make_bronze("DS03", payload), ctx)
        assert result.status == "QUARANTINE" and "JD_DUPLICATE_ACTIVE_VERSION" in result.violations


def test_ds03_invalid_effective_date_is_quarantined_even_when_inactive(tmp_path):
    payload = jd("v1.0", active=False, effective_from="01/01/2025")
    result = Member3QualityGate(tmp_path / "a.jsonl").validate_and_scrub(make_bronze("DS03", payload), gate_ctx(payload))
    assert result.status == "QUARANTINE" and "INVALID_JD_EFFECTIVE_DATE" in result.violations


def test_future_effective_jd_reference_is_rejected_for_employee_journey(tmp_path):
    ctx = gate_ctx(jd("v3.0", effective_from="2027-03-01"))
    profile = {"record_id": "R1", "employee_id": "E1", "display_name": "T", "scenario_type": "ONBOARDING",
               "current_role": "New", "target_role": "AI", "target_role_id": "JD-AI-ENG", "existing_skills": "x",
               "weekly_learning_hours": 6, "department": "D", "shift_pattern": "DAY_GENERAL",
               "source_version": "v3.0", "event_timestamp": "2026-12-01T00:00:00Z"}
    result = Member3QualityGate(tmp_path / "a.jsonl").validate_and_scrub(make_bronze("DS01", profile), ctx)
    assert result.status == "QUARANTINE" and "JD_VERSION_NOT_YET_EFFECTIVE" in result.violations


def test_employee_targeting_superseded_jd_version_is_quarantined(tmp_path):
    ctx = gate_ctx(jd("v1.0", active=False, effective_from="2025-01-01"), jd("v2.0"))
    profile = {"record_id": "R1", "employee_id": "E1", "display_name": "T", "scenario_type": "PROMOTION",
               "current_role": "SWE", "current_role_id": "JD-SWE", "target_role": "AI", "target_role_id": "JD-AI-ENG",
               "existing_skills": "x", "weekly_learning_hours": 6, "department": "D", "shift_pattern": "DAY_GENERAL",
               "source_version": "v1.0", "event_timestamp": "2026-12-01T00:00:00Z"}
    result = Member3QualityGate(tmp_path / "a.jsonl").validate_and_scrub(make_bronze("DS01", profile), ctx)
    assert result.status == "QUARANTINE" and "JD_VERSION_SUPERSEDED" in result.violations


# ------------------------------------------------------------------ rubric registry
def rubric_registry(**overrides):
    entry = {"rubric_id": "RUB-1", "rubric_version": "v1.0", "module_id": "MOD-1", "status": "APPROVED",
             "effective_from": "2026-01-01", "effective_to": None, "superseded_by": None,
             "reviewer_roles": ["SME_ASSESSOR"]}
    entry.update(overrides)
    return RubricRegistry.from_dict({"registry_version": "t", "rubrics": [entry]})


def ev(reg, **kw):
    args = {"rubric_id": "RUB-1", "rubric_version": "v1.0", "module_id": "MOD-1",
            "reviewer_role": "SME_ASSESSOR", "as_of": TODAY}
    args.update(kw)
    return reg.evaluate(**args)


def test_approved_in_force_rubric_is_valid():
    assert ev(rubric_registry()) == []


def test_non_empty_version_alone_is_not_proof_of_validity():
    reg = rubric_registry()
    assert ev(reg, rubric_version="v7.7") == ["RUBRIC_VERSION_NOT_APPROVED"]
    assert ev(reg, rubric_id="RUB-FAKE") == ["RUBRIC_NOT_REGISTERED"]


@pytest.mark.parametrize("overrides,code", [
    ({"status": "DRAFT"}, "RUBRIC_NOT_APPROVED"),
    ({"status": "SUPERSEDED", "superseded_by": "v2.0"}, "RUBRIC_VERSION_SUPERSEDED"),
    ({"effective_from": "2027-01-01"}, "RUBRIC_NOT_YET_EFFECTIVE"),
    ({"effective_to": "2026-06-30"}, "RUBRIC_VERSION_EXPIRED"),
    ({"effective_from": "garbage"}, "RUBRIC_EFFECTIVE_DATE_INVALID"),
])
def test_rubric_status_and_effective_date_rules(overrides, code):
    assert code in ev(rubric_registry(**overrides))


def test_rubric_module_and_reviewer_requirements():
    reg = rubric_registry()
    assert "RUBRIC_MODULE_MISMATCH" in ev(reg, module_id="MOD-OTHER")
    assert "RUBRIC_REVIEWER_REQUIREMENT_MISSING" in ev(reg, reviewer_role=None)
    assert "RUBRIC_REVIEWER_ROLE_NOT_PERMITTED" in ev(reg, reviewer_role="INTERN")


def ds15(**overrides):
    payload = {"record_id": "REC-RUB-1", "rubric_id": "RUB-1", "module_id": "MOD-1", "rubric_version": "v1.0",
               "practical_task_title": "Task", "practical_task_spec": "Spec", "pass_threshold_score": 80,
               "designated_reviewer_role": "SME_ASSESSOR", "event_timestamp": "2026-10-01T00:00:00Z",
               "criteria": [{"criterion": "A", "weight": 0.6}, {"criterion": "B", "weight": 0.4}]}
    payload.update(overrides)
    return payload


def rubric_ctx(reg, **extra):
    return {"module_catalogue_available": True, "module_ids": {"MOD-1"}, "rubric_id_counts": {"RUB-1": 1},
            "rubric_registry": reg, "as_of": TODAY, **extra}


def test_gate_accepts_registered_rubric_and_rejects_unapproved_ones(tmp_path):
    gate = Member3QualityGate(tmp_path / "a.jsonl")
    assert gate.validate_and_scrub(make_bronze("DS15", ds15()), rubric_ctx(rubric_registry())).status == "PASS"
    bad = gate.validate_and_scrub(make_bronze("DS15", ds15(rubric_version="v9")), rubric_ctx(rubric_registry()))
    assert bad.status == "QUARANTINE" and "RUBRIC_VERSION_NOT_APPROVED" in bad.violations
    draft = gate.validate_and_scrub(make_bronze("DS15", ds15()), rubric_ctx(rubric_registry(status="DRAFT")))
    assert draft.status == "QUARANTINE" and "RUBRIC_NOT_APPROVED" in draft.violations


def test_gate_rejects_missing_reviewer_requirement_and_silver_fields(tmp_path):
    gate = Member3QualityGate(tmp_path / "a.jsonl")
    payload = ds15()
    del payload["designated_reviewer_role"]
    result = gate.validate_and_scrub(make_bronze("DS15", payload),
                                     rubric_ctx(rubric_registry(), enforce_silver_contract=True))
    assert result.status == "QUARANTINE"
    assert "MISSING_REQUIRED_FIELD:designated_reviewer_role" in result.violations
    assert "RUBRIC_REVIEWER_REQUIREMENT_MISSING" in result.violations


def test_missing_registry_when_required_fails_closed(tmp_path):
    result = Member3QualityGate(tmp_path / "a.jsonl").validate_and_scrub(
        make_bronze("DS15", ds15()), rubric_ctx(None, rubric_registry_required=True))
    assert result.status == "QUARANTINE" and "RUBRIC_REGISTRY_UNAVAILABLE" in result.violations


# ---- hardening: DS17 historical assessments -> rubric traceability (inference only, never fabricated) ------
def traced(reg, module="MOD-1", at="2026-03-01T10:00:00Z"):
    return reg.resolve_for_assessment(module, at)


def test_ds17_has_no_rubric_fields_so_links_can_only_be_inferred_from_effective_windows():
    reg = rubric_registry()
    result = traced(reg)
    assert result["status"] == "LINKED_INFERRED_UNIQUE" and result["inferred"] is True
    assert (result["rubric_id"], result["rubric_version"]) == ("RUB-1", "v1.0")
    assert "effective window" in result["basis"]


def test_assessment_before_any_approved_rubric_is_reported_untraceable_not_guessed():
    result = traced(rubric_registry(effective_from="2026-10-01"), at="2025-10-15T16:00:00Z")
    assert result["status"] == "NO_RUBRIC_IN_FORCE_AT_ASSESSMENT_DATE" and result["inferred"] is False
    assert "rubric_id" not in result and result["earliest_registered_effective_from"] == "2026-10-01"


@pytest.mark.parametrize("overrides,expected", [
    ({"status": "DRAFT"}, "NO_RUBRIC_IN_FORCE_AT_ASSESSMENT_DATE"),      # unapproved rubrics never count
    ({"effective_to": "2026-02-28"}, "NO_RUBRIC_IN_FORCE_AT_ASSESSMENT_DATE"),
    ({"effective_from": "garbage"}, "NO_RUBRIC_IN_FORCE_AT_ASSESSMENT_DATE"),
])
def test_unapproved_expired_or_undated_rubrics_are_never_linked(overrides, expected):
    assert traced(rubric_registry(**overrides))["status"] == expected


def test_boundary_dates_and_unusual_inputs():
    reg = rubric_registry(effective_from="2026-03-01", effective_to="2026-03-31")
    assert traced(reg, at="2026-03-01")["status"] == "LINKED_INFERRED_UNIQUE"  # inclusive start
    assert traced(reg, at="2026-03-31")["status"] == "LINKED_INFERRED_UNIQUE"  # inclusive end
    assert traced(reg, at="2026-04-01")["status"] == "NO_RUBRIC_IN_FORCE_AT_ASSESSMENT_DATE"
    assert traced(reg, module="MOD-OTHER")["status"] == "NO_RUBRIC_FOR_MODULE"
    assert traced(reg, at="not-a-date")["status"] == "INVALID_ASSESSMENT_DATE"


def test_two_rubrics_in_force_is_ambiguous_and_lists_candidates():
    both = RubricRegistry.from_dict({"rubrics": [
        {"rubric_id": "RUB-1", "rubric_version": "v1.0", "module_id": "MOD-1", "status": "APPROVED",
         "effective_from": "2026-01-01"},
        {"rubric_id": "RUB-1", "rubric_version": "v2.0", "module_id": "MOD-1", "status": "APPROVED",
         "effective_from": "2026-02-01"}]})
    result = traced(both)
    assert result["status"] == "AMBIGUOUS_MULTIPLE_RUBRICS_IN_FORCE" and result["inferred"] is False
    assert result["candidates"] == ["RUB-1@v1.0", "RUB-1@v2.0"]


def test_traceability_report_for_the_real_ds17_feed_is_honest_and_changes_no_record(shared_run):
    report = shared_run["summary"]["rubric_traceability"]
    assert report["assessments"] == 2 and report["traceable_by_inference"] == 0 and report["untraceable"] == 2
    assert report["by_status"] == {"NO_RUBRIC_IN_FORCE_AT_ASSESSMENT_DATE": 2}  # 2025 assessments, rubrics from 2026-10
    silver = shared_run["pipeline"].silver.get_dataframe("historical_assessment_results")
    assert not {"rubric_id", "rubric_version"} & set(silver.columns)  # nothing fabricated into Silver
    assert assess_assessment_traceability([{"module_id": "M", "assessed_at": "2026-01-01"}], None)[
        "by_status"] == {"RUBRIC_REGISTRY_UNAVAILABLE": 1}
