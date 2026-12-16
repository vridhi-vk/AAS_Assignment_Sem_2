"""Default-deny RBAC prototype for the assignment's HR/L&D data resources."""
from dataclasses import dataclass

ROLE_RESOURCE_ACCESS = {
    "EMPLOYEE": {"own_profile", "own_learning_plan", "own_schedule"},
    "MANAGER": {"team_profile", "team_learning_plan", "interview_notes", "team_schedule", "promotion_data"},
    "LD_PARTNER": {"team_profile", "team_learning_plan", "competency_catalogue", "rubric_templates",
                   "analytics_aggregate"},
    "SME_REVIEWER": {"assigned_assessment", "rubric_templates", "competency_catalogue"},
    # Machine identity for the Member 4 feature pipeline: read-only, no audit/recovery/erasure/retention powers.
    # It reads the evidence needed to compute aggregate numeric features; it never returns raw notes to a user.
    "FEATURE_PIPELINE": {"team_profile", "team_learning_plan", "team_schedule", "interview_notes",
                         "promotion_data", "assigned_assessment", "competency_catalogue", "feature_inputs"},
    "ADMIN": {"own_profile", "own_learning_plan", "own_schedule", "team_profile",
              "team_learning_plan", "interview_notes", "team_schedule", "promotion_data",
              "competency_catalogue", "rubric_templates", "assigned_assessment", "audit_metadata",
              "quarantine_recovery", "analytics_aggregate", "feedback_review", "data_retention",
              "employee_erasure", "feature_inputs"},
}

# Resources that carry highly restricted HR data (interview / promotion evidence).
HIGHLY_RESTRICTED_RESOURCES = frozenset({"interview_notes", "promotion_data"})
# Resources that are not scoped to one employee.
NON_SUBJECT_RESOURCES = frozenset({"competency_catalogue", "rubric_templates", "audit_metadata", "quarantine_recovery",
                                   "analytics_aggregate", "feedback_review", "data_retention", "employee_erasure"})

@dataclass(frozen=True)
class AccessRequest:
    role: str
    resource: str
    subject_employee_id: str | None = None
    actor_employee_id: str | None = None
    managed_employee_ids: frozenset[str] = frozenset()
    assigned_assessment_employee_ids: frozenset[str] = frozenset()

def authorize(request: AccessRequest) -> bool:
    """Authorize only explicitly permitted role/resource/subject combinations."""
    if not isinstance(request.role, str) or not isinstance(request.resource, str):
        return False
    role, resource = request.role.strip().upper(), request.resource.strip().lower()
    if not role or not resource:
        return False
    if resource not in ROLE_RESOURCE_ACCESS.get(role, set()):
        return False
    if resource in NON_SUBJECT_RESOURCES:
        # Catalogue/admin resources are not tied to an employee; role membership is sufficient.
        return True
    if role == "EMPLOYEE":
        return bool(request.actor_employee_id and request.actor_employee_id == request.subject_employee_id)
    if role == "MANAGER":
        return bool(request.subject_employee_id and request.subject_employee_id in request.managed_employee_ids)
    if role == "SME_REVIEWER":
        return bool(request.subject_employee_id and request.subject_employee_id in request.assigned_assessment_employee_ids)
    return role in {"LD_PARTNER", "ADMIN", "FEATURE_PIPELINE"}
