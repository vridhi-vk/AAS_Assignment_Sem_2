"""Operational RBAC enforced at the Silver data-access boundary (Phase 6, tests M, N, O)."""
import json

import pytest

from src.quality_governance.access_control import AccessRequest, authorize
from src.quality_governance.secure_access import AccessDenied, Identity, SecureDataAccessService


@pytest.fixture
def service(shared_run, tmp_path):
    return SecureDataAccessService(shared_run["pipeline"].silver, tmp_path / "access_audit.jsonl")


def audit_events(service):
    return service.audit.read_events()


# ---- Employee -------------------------------------------------------------------------------
def test_employee_reads_only_own_profile_learning_and_schedule(service):
    me = Identity("EMPLOYEE", "EMP101")
    assert service.get_profile(me, "EMP101")["employee_id"] == "EMP101"
    assert service.get_learning_context(me, "EMP101")["employee_id"] == "EMP101"
    assert {r["employee_id"] for r in service.get_schedule(me, "EMP101")} == {"EMP101"}


@pytest.mark.parametrize("operation", ["get_profile", "get_learning_context", "get_schedule",
                                       "get_interview_notes", "get_promotion_data"])
def test_cross_employee_access_is_rejected(service, operation):
    with pytest.raises(AccessDenied):
        getattr(service, operation)(Identity("EMPLOYEE", "EMP101"), "EMP102")


def test_employee_can_never_read_interview_or_promotion_data_even_their_own(service):
    me = Identity("EMPLOYEE", "EMP102")
    for operation in ("get_interview_notes", "get_promotion_data"):
        with pytest.raises(AccessDenied):
            getattr(service, operation)(me, "EMP102")


# ---- Manager --------------------------------------------------------------------------------
def test_manager_sees_only_direct_reports_derived_from_trusted_data(service):
    manager = Identity("MANAGER", "MGR-501")  # manages EMP101 (+ HISTORICAL EMP201), not EMP102
    assert service.get_profile(manager, "EMP101")["employee_id"] == "EMP101"
    assert service.get_schedule(manager, "EMP101")
    # Interview notes in the data are HR_RESTRICTED at source: the line manager is authorised for the
    # resource but receives no HR-only rows; ADMIN (HR) does.
    assert service.get_interview_notes(manager, "EMP101") == []
    assert service.get_interview_notes(Identity("ADMIN", "ADM-1"), "EMP101")[0]["feedback_type"] == "INTERVIEW"
    with pytest.raises(AccessDenied):
        service.get_profile(manager, "EMP102")
    with pytest.raises(AccessDenied):
        service.get_interview_notes(manager, "EMP102")


def test_promotion_data_is_restricted_to_the_owning_manager_and_admin(service):
    assert service.get_promotion_data(Identity("MANAGER", "MGR-502"), "EMP102")[0]["promotion_nominated"] == 1
    assert service.get_promotion_data(Identity("ADMIN", "ADM-1"), "EMP102")
    for outsider in (Identity("MANAGER", "MGR-501"), Identity("LD_PARTNER", "LD-1"),
                     Identity("SME_REVIEWER", "SME-01"), Identity("EMPLOYEE", "EMP102")):
        with pytest.raises(AccessDenied):
            service.get_promotion_data(outsider, "EMP102")


def test_manager_can_read_interview_notes_only_when_source_scope_allows_it(tmp_path):
    from tests.conftest import build_project, run_pipeline
    project = build_project(tmp_path)
    feed = next((project / "data" / "raw_sources").glob("DS05*"))
    rows = json.loads(feed.read_text())
    rows[0]["visibility_scope"] = "MANAGER_AND_LND"  # EMP101 interview becomes manager-visible
    feed.write_text(json.dumps(rows))
    run = run_pipeline(project)
    service = SecureDataAccessService(run["pipeline"].silver, tmp_path / "a.jsonl")
    notes = service.get_interview_notes(Identity("MANAGER", "MGR-501"), "EMP101")
    assert [n["visibility_scope"] for n in notes] == ["MANAGER_AND_LND"]
    with pytest.raises(AccessDenied):
        service.get_interview_notes(Identity("MANAGER", "MGR-502"), "EMP101")  # not their team


def test_manager_cannot_forge_team_membership(service):
    # Team membership comes from Silver (employees.manager_id); there is no caller-supplied team list.
    with pytest.raises(AccessDenied):
        service.get_schedule(Identity("MANAGER", "MGR-999"), "EMP101")


# ---- L&D partner ----------------------------------------------------------------------------
def test_ld_partner_gets_minimised_learning_view_but_no_restricted_data(service):
    ld = Identity("LD_PARTNER", "LD-1")
    profile = service.get_profile(ld, "EMP101")
    assert "display_name" not in profile and "manager_id" not in profile and "hire_date" not in profile
    assert profile["target_role"] and service.get_learning_context(ld, "EMP101")
    assert service.get_competency_catalogue(ld) and service.get_rubric_templates(ld)
    for operation in ("get_interview_notes", "get_promotion_data", "get_schedule", "get_assigned_assessment"):
        with pytest.raises(AccessDenied):
            getattr(service, operation)(ld, "EMP101")


# ---- SME reviewer ---------------------------------------------------------------------------
def test_sme_reviewer_is_limited_to_assigned_assessments(service):
    sme = Identity("SME_REVIEWER", "SME-01")  # assessed EMP201 only (DS17)
    assert service.get_assigned_assessment(sme, "EMP201")[0]["sme_id"] == "SME-01"
    with pytest.raises(AccessDenied):
        service.get_assigned_assessment(sme, "EMP202")  # assigned to SME-02
    for operation in ("get_profile", "get_interview_notes", "get_schedule", "get_learning_context"):
        with pytest.raises(AccessDenied):
            getattr(service, operation)(sme, "EMP201")
    assert service.get_rubric_templates(sme)


def test_explicit_assignment_extends_sme_scope_only_for_that_employee(shared_run, tmp_path):
    service = SecureDataAccessService(shared_run["pipeline"].silver, tmp_path / "a.jsonl",
                                      assessment_assignments={"SME-01": ["EMP202"]})
    assert service.get_assigned_assessment(Identity("SME_REVIEWER", "SME-01"), "EMP202")
    with pytest.raises(AccessDenied):
        service.get_assigned_assessment(Identity("SME_REVIEWER", "SME-01"), "EMP101")


# ---- Admin, defaults ------------------------------------------------------------------------
def test_admin_has_documented_broad_access(service):
    admin = Identity("ADMIN", "ADM-1")
    assert service.get_profile(admin, "EMP103") and service.get_interview_notes(admin, "EMP101")
    assert service.get_schedule(admin, "EMP102")


@pytest.mark.parametrize("identity", [
    None, Identity("", "EMP101"), Identity("EMPLOYEE", ""), Identity("   ", "  "),
    Identity("CONTRACTOR", "EMP101"), Identity("ROOT", "X"),
])
def test_unknown_roles_and_missing_identity_are_denied_by_default(service, identity):
    with pytest.raises(AccessDenied):
        service.get_profile(identity, "EMP101")
    with pytest.raises(AccessDenied):
        service.get_competency_catalogue(identity)


def test_denied_access_message_never_contains_requested_data(service):
    with pytest.raises(AccessDenied) as error:
        service.get_interview_notes(Identity("EMPLOYEE", "EMP101"), "EMP102")
    message = str(error.value)
    assert "EMP102" not in message and "Rohan" not in message and "rating" not in message.lower()


def test_quarantined_employee_data_is_absent_even_for_authorized_roles(service):
    admin = Identity("ADMIN", "ADM-1")
    assert service.get_profile(admin, "EMP104") == {}
    assert service.get_schedule(admin, "EMP104") == []


# ---- Auditing of grants and denials -----------------------------------------------------------
def test_every_grant_and_denial_is_audited_without_raw_identifiers_or_data(service):
    service.get_profile(Identity("EMPLOYEE", "EMP101"), "EMP101")
    with pytest.raises(AccessDenied):
        service.get_profile(Identity("EMPLOYEE", "EMP101"), "EMP102")
    with pytest.raises(AccessDenied):
        service.get_profile(None, "EMP101")
    events = audit_events(service)
    assert [e["event_type"] for e in events] == ["ACCESS_GRANTED", "ACCESS_DENIED", "ACCESS_DENIED"]
    assert events[1]["violation_codes"] == ["NOT_AUTHORIZED_FOR_RESOURCE_OR_SUBJECT"]
    assert events[2]["violation_codes"] == ["MISSING_IDENTITY_CONTEXT"]
    text = service.audit.path.read_text()
    assert "EMP101" not in text and "EMP102" not in text and "Ananya" not in text
    assert all(e["details"]["resource"] for e in events)


# ---- primitive hardening (unit) -----------------------------------------------------------------
def test_authorize_handles_malformed_requests_safely():
    assert not authorize(AccessRequest(None, "own_profile", "E1", "E1"))  # type: ignore[arg-type]
    assert not authorize(AccessRequest("EMPLOYEE", "", "E1", "E1"))
    assert not authorize(AccessRequest("EMPLOYEE", "own_profile", None, None))
    assert authorize(AccessRequest("SME_REVIEWER", "rubric_templates"))  # catalogue is not subject-scoped
    assert not authorize(AccessRequest("MANAGER", "quarantine_recovery", "E1",
                                       managed_employee_ids=frozenset({"E1"})))
