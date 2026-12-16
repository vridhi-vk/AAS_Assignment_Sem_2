"""RBAC for the feature-pipeline read methods added to SecureDataAccessService (Member 3 surface, used by Member 4)."""
import pytest

from conftest import build_project
from src.data_governance.composition import build_secured_application
from src.data_governance.access_control import ROLE_RESOURCE_ACCESS
from src.data_governance.secure_access import AccessDenied, Identity

from datetime import datetime, timezone

AS_OF = datetime(2026, 12, 7, 9, tzinfo=timezone.utc)
PIPELINE = Identity("FEATURE_PIPELINE", "FEATURE_PIPELINE_SVC")

FEATURE_INPUT_READS = [
    ("get_feedback_360", True), ("get_delivery_history", True),
    ("get_unstructured_documents", True), ("get_lineage_ids", True),
]


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    application = build_secured_application(build_project(tmp_path_factory.mktemp("m3_feature_inputs")))
    application.run(as_of=AS_OF)
    return application


@pytest.mark.parametrize("method", [m for m, _ in FEATURE_INPUT_READS])
def test_feature_pipeline_and_admin_can_read_feature_inputs(app, method):
    for who in (PIPELINE, Identity("ADMIN", "A-1")):
        assert getattr(app.access, method)(who, "EMP101") is not None


@pytest.mark.parametrize("method", [m for m, _ in FEATURE_INPUT_READS])
@pytest.mark.parametrize("identity", [
    Identity("EMPLOYEE", "EMP101"), Identity("MANAGER", "MGR-501"),
    Identity("LD_PARTNER", "LD-1"), Identity("SME_REVIEWER", "SME-01"), None,
])
def test_everyone_else_is_denied_feature_inputs(app, method, identity):
    with pytest.raises(AccessDenied):
        getattr(app.access, method)(identity, "EMP101")


def test_learning_modules_follow_catalogue_rules(app):
    assert app.access.get_learning_modules(PIPELINE)
    assert app.access.get_learning_modules(Identity("LD_PARTNER", "LD-1"))
    for denied in (Identity("EMPLOYEE", "EMP101"), Identity("MANAGER", "MGR-501")):
        with pytest.raises(AccessDenied):
            app.access.get_learning_modules(denied)


def test_pipeline_role_has_no_governance_or_destructive_powers():
    forbidden = {"audit_metadata", "quarantine_recovery", "data_retention", "employee_erasure",
                 "feedback_review", "analytics_aggregate", "own_profile", "own_learning_plan", "own_schedule",
                 "rubric_templates"}
    assert not (ROLE_RESOURCE_ACCESS["FEATURE_PIPELINE"] & forbidden)


def test_feature_input_reads_are_audited_for_grants_and_denials(app):
    before = len(app.access.audit.read_events())
    app.access.get_delivery_history(PIPELINE, "EMP102")
    with pytest.raises(AccessDenied):
        app.access.get_delivery_history(Identity("EMPLOYEE", "EMP102"), "EMP102")
    events = app.access.audit.read_events()[before:]
    assert [e["status"] for e in events][-2:] == ["ALLOW", "DENY"]
    assert all("EMP102" not in str(e) for e in events)  # audit stores a safe reference, never the raw id


def test_feedback_360_never_returns_interview_notes(app):
    rows = app.access.get_feedback_360(PIPELINE, "EMP101")
    assert all(r["feedback_type"] != "INTERVIEW" for r in rows)
