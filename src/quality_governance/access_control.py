"""Default-deny RBAC prototype for the assignment's HR/L&D data resources."""
from dataclasses import dataclass

ROLE_RESOURCE_ACCESS = {
    "EMPLOYEE": {"own_profile", "own_learning_plan", "own_schedule"},
    "MANAGER": {"team_profile", "team_learning_plan", "interview_notes", "team_schedule"},
    "LD_PARTNER": {"team_profile", "team_learning_plan", "competency_catalogue", "rubric_templates"},
    "SME_REVIEWER": {"assigned_assessment", "rubric_templates", "competency_catalogue"},
    "ADMIN": {"own_profile", "own_learning_plan", "own_schedule", "team_profile",
              "team_learning_plan", "interview_notes", "team_schedule",
              "competency_catalogue", "rubric_templates", "assigned_assessment", "audit_metadata"},
}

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
    role, resource = request.role.strip().upper(), request.resource.strip().lower()
    if resource not in ROLE_RESOURCE_ACCESS.get(role, set()):
        return False
    if role == "EMPLOYEE":
        return bool(request.actor_employee_id and request.actor_employee_id == request.subject_employee_id)
    if role == "MANAGER":
        return bool(request.subject_employee_id and request.subject_employee_id in request.managed_employee_ids)
    if role == "SME_REVIEWER":
        return bool(request.subject_employee_id and request.subject_employee_id in request.assigned_assessment_employee_ids)
    return role in {"LD_PARTNER", "ADMIN"}
