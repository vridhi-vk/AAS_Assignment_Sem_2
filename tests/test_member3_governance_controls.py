from src.quality_governance.access_control import AccessRequest, authorize
from src.quality_governance.source_completeness import assess_source_completeness

def test_employee_access_is_scoped_to_own_record():
    assert authorize(AccessRequest("EMPLOYEE", "own_profile", "E1", "E1"))
    assert not authorize(AccessRequest("EMPLOYEE", "own_profile", "E2", "E1"))

def test_manager_interview_notes_require_team_membership():
    assert authorize(AccessRequest("MANAGER", "interview_notes", "E2", managed_employee_ids=frozenset({"E2"})))
    assert not authorize(AccessRequest("MANAGER", "interview_notes", "E3", managed_employee_ids=frozenset({"E2"})))

def test_sme_reviewer_access_is_assignment_scoped():
    assert authorize(AccessRequest("SME_REVIEWER", "assigned_assessment", "E2", assigned_assessment_employee_ids=frozenset({"E2"})))
    assert not authorize(AccessRequest("SME_REVIEWER", "assigned_assessment", "E3", assigned_assessment_employee_ids=frozenset({"E2"})))

def test_unlisted_resource_and_unknown_role_default_deny():
    assert not authorize(AccessRequest("LD_PARTNER", "interview_notes"))
    assert not authorize(AccessRequest("UNKNOWN", "own_profile"))

def test_source_completeness_distinguishes_missing_failed_empty_and_present():
    expected = {"DS18": {"required": True, "cadence": "EVENT_DRIVEN"}, "DS19": {"required": True, "cadence": "BATCH"}, "DS20": {"required": False, "cadence": "ON_DEMAND"}, "DS21": {"required": True, "cadence": "EVENT_DRIVEN"}}
    result = assess_source_completeness(expected, {"DS19", "DS20", "DS21"}, {"DS19": 0, "DS20": 0, "DS21": 4}, {"DS19"})
    assert result["DS18"]["status"] == "NOT_REGISTERED"
    assert result["DS19"]["status"] == "INGESTION_FAILED"
    assert result["DS20"]["status"] == "EMPTY" and not result["DS20"]["action_required"]
    assert result["DS21"]["status"] == "PRESENT"
