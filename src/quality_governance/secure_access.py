"""
Operational RBAC enforcement at the data-access boundary.

``SecureDataAccessService`` is the only sanctioned read path from Silver to API/UI/feature/plan
consumers in the prototype. Every method authorises *before* touching data, derives manager and
SME relationships from trusted Silver data (never from caller-supplied lists), denies by default,
and writes a privacy-safe audit event for every grant and denial.

Prototype limitation: there is no real identity provider in this repository. ``Identity`` is the
abstraction an authentication layer would populate (role + actor id); it is trusted as given.
Production must bind it to a verified token (e.g. OIDC claims) - see docs/member3_README.md.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

from src.quality_governance.access_control import ROLE_RESOURCE_ACCESS, AccessRequest, authorize
from src.quality_governance.audit import GovernanceAuditLogger, safe_ref
from src.quality_governance.read_boundary import enforce_read_boundary, trusted_access
from src.storage.silver_store import SilverStore

LD_PROFILE_FIELDS = (
    "employee_id", "scenario_type", "current_role", "target_role", "current_role_id", "target_role_id",
    "existing_skills_json", "required_skills_json", "weekly_learning_hours", "department",
)


@dataclass(frozen=True)
class Identity:
    role: str
    actor_id: str


class AccessDenied(PermissionError):
    """Raised on any denied request. The message never contains requested data."""


class SecureDataAccessService:
    """
    Sanctioned read path over Silver (and, when supplied, OLAP / vector / OLTP).

    By default (``enforce_boundary=True``) constructing the service SEALS direct reads on the supplied store
    instances (see ``read_boundary``), so holding a store object is no longer a way around RBAC.
    """

    def __init__(
        self,
        silver: SilverStore,
        audit_path: Optional[Path] = None,
        assessment_assignments: Optional[Mapping[str, Iterable[str]]] = None,
        *,
        olap: Any = None,
        vector_store: Any = None,
        oltp: Any = None,
        enforce_boundary: bool = True,
    ) -> None:
        self.silver, self.olap, self.vector_store, self.oltp = silver, olap, vector_store, oltp
        self.audit = GovernanceAuditLogger(audit_path or Path("logs/member3_access_audit.jsonl"), "member3-rbac")
        # Optional explicit SME -> employee assignments in addition to DS17 history.
        self._assignments = {k: set(v) for k, v in (assessment_assignments or {}).items()}
        if enforce_boundary:
            enforce_read_boundary(silver=silver, olap=olap, vector=vector_store, oltp=oltp, audit=self.audit)

    @classmethod
    def from_pipeline(cls, pipeline: Any, audit_path: Optional[Path] = None, **kwargs: Any) -> "SecureDataAccessService":
        """Composition-root helper: wires every store of a Member 2 pipeline behind the boundary."""
        return cls(pipeline.silver, audit_path or pipeline.logs_dir / "member3_access_audit.jsonl",
                   olap=pipeline.olap, vector_store=pipeline.vector_store, oltp=pipeline.oltp, **kwargs)

    def _q(self, table: str, where: str = "", params: tuple = ()) -> List[Dict[str, Any]]:
        with trusted_access():
            return self.silver.query_table(table, where, params)

    # ------------------------------------------------------------------ directory (trusted data)
    def _managed_ids(self, manager_id: str) -> frozenset[str]:
        return frozenset(str(r["employee_id"]) for r in self._q("employees", "manager_id = ?", (manager_id,)))

    def _assigned_ids(self, sme_id: str) -> frozenset[str]:
        from_history = {
            str(r["employee_id"]) for r in self._q("historical_assessment_results", "sme_id = ?", (sme_id,))
        }
        return frozenset(from_history | self._assignments.get(sme_id, set()))

    # ------------------------------------------------------------------ authorisation boundary
    def _decide(self, identity: Optional[Identity], resource: str, subject: Optional[str]) -> tuple[bool, str, str]:
        """Pure decision (no audit): returns (allowed, normalised role, reason)."""
        if (
            not isinstance(identity, Identity)
            or not isinstance(identity.role, str) or not identity.role.strip()
            or not isinstance(identity.actor_id, str) or not identity.actor_id.strip()
        ):
            return False, "", "MISSING_IDENTITY_CONTEXT"
        role = identity.role.strip().upper()
        if role not in ROLE_RESOURCE_ACCESS:
            return False, role, "UNKNOWN_ROLE"
        request = AccessRequest(
            role=role, resource=resource, subject_employee_id=subject,
            actor_employee_id=identity.actor_id,
            managed_employee_ids=self._managed_ids(identity.actor_id) if role == "MANAGER" else frozenset(),
            assigned_assessment_employee_ids=(
                self._assigned_ids(identity.actor_id) if role == "SME_REVIEWER" else frozenset()
            ),
        )
        allowed = authorize(request)
        return allowed, role, "OK" if allowed else "NOT_AUTHORIZED_FOR_RESOURCE_OR_SUBJECT"

    def _authorize(self, identity: Optional[Identity], resource: str, subject: Optional[str]) -> str:
        allowed, role, reason = self._decide(identity, resource, subject)
        self.audit.emit(
            "ACCESS_GRANTED" if allowed else "ACCESS_DENIED",
            status="ALLOW" if allowed else "DENY",
            record_ref=safe_ref(subject),
            violation_codes=[] if allowed else [reason],
            details={
                "role": role or None, "resource": resource,
                "actor_ref": safe_ref(identity.actor_id) if isinstance(identity, Identity) else None,
                "subject_ref": safe_ref(subject),
            },
        )
        if not allowed:
            raise AccessDenied(f"Access denied ({reason}) for resource '{resource}'.")
        return role

    def _filter_rows(self, identity: Optional[Identity], resource: str, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Row-level authorisation for list results: keep only rows whose employee the actor may read."""
        _ok, role, reason = self._decide(identity, resource, None)
        actor_ref = safe_ref(identity.actor_id) if isinstance(identity, Identity) else None
        if reason in {"MISSING_IDENTITY_CONTEXT", "UNKNOWN_ROLE"} or resource not in ROLE_RESOURCE_ACCESS.get(role, ()):
            code = reason if reason in {"MISSING_IDENTITY_CONTEXT", "UNKNOWN_ROLE"} else "NOT_AUTHORIZED_FOR_RESOURCE_OR_SUBJECT"
            self.audit.emit("ACCESS_DENIED", status="DENY", violation_codes=[code],
                            details={"role": role or None, "resource": resource, "actor_ref": actor_ref})
            raise AccessDenied(f"Access denied ({code}) for resource '{resource}'.")
        decisions: Dict[str, bool] = {}
        kept = []
        for row in rows:
            key = str(row.get("employee_id"))
            if key not in decisions:
                decisions[key] = self._decide(identity, resource, key)[0]
            if decisions[key]:
                kept.append(row)
        self.audit.emit("ACCESS_GRANTED", status="ALLOW",
                        details={"role": role, "resource": resource, "rows_returned": len(kept),
                                 "rows_withheld": len(rows) - len(kept), "actor_ref": actor_ref})
        return kept

    def _resource_for(self, identity: Optional[Identity], own: str, team: str) -> str:
        role = identity.role.strip().upper() if isinstance(identity, Identity) and isinstance(identity.role, str) else ""
        return own if role == "EMPLOYEE" else team

    # ------------------------------------------------------------------ data-access operations
    def get_profile(self, identity: Optional[Identity], employee_id: str) -> Dict[str, Any]:
        role = self._authorize(identity, self._resource_for(identity, "own_profile", "team_profile"), employee_id)
        rows = self._q("employees", "employee_id = ?", (employee_id,))
        if not rows:
            return {}
        row = rows[0]
        if role == "LD_PARTNER":
            return {k: row.get(k) for k in LD_PROFILE_FIELDS}
        return row

    def list_profiles(self, identity: Optional[Identity]) -> List[Dict[str, Any]]:
        """All employee profiles the actor may read (row-level filtered; LD partners get the reduced field set)."""
        resource = self._resource_for(identity, "own_profile", "team_profile")
        rows = self._filter_rows(identity, resource, self._q("employees"))
        if isinstance(identity, Identity) and identity.role.strip().upper() == "LD_PARTNER":
            return [{k: r.get(k) for k in LD_PROFILE_FIELDS} for r in rows]
        return rows

    def get_reconciliations(self, identity: Optional[Identity], employee_id: str) -> List[Dict[str, Any]]:
        """Week-1 'unsaid' / PoC reconciliation records, governed like the employee's learning plan."""
        self._authorize(identity, self._resource_for(identity, "own_learning_plan", "team_learning_plan"), employee_id)
        return self._q("unsaid_and_poc_reconciliations", "employee_id = ?", (employee_id,))

    def get_learning_context(self, identity: Optional[Identity], employee_id: str) -> Dict[str, Any]:
        self._authorize(identity, self._resource_for(identity, "own_learning_plan", "team_learning_plan"), employee_id)
        with trusted_access():
            bundle = self.silver.get_employee_bundle(employee_id)
        if not bundle:
            return {}
        return {
            "employee_id": employee_id,
            "target_jd": bundle["target_jd"],
            "tech_stack_assignments": bundle["tech_stack_assignments"],
        }

    def get_interview_notes(self, identity: Optional[Identity], employee_id: str) -> List[Dict[str, Any]]:
        role = self._authorize(identity, "interview_notes", employee_id)
        rows = [r for r in self._q("feedback_records", "employee_id = ?", (employee_id,))
                if r.get("feedback_type") == "INTERVIEW"]
        if role == "ADMIN":
            return rows
        # Row-level source classification: HR_RESTRICTED notes are never shown to line managers.
        return [r for r in rows if r.get("visibility_scope") == "MANAGER_AND_LND"]

    def get_promotion_data(self, identity: Optional[Identity], employee_id: str) -> List[Dict[str, Any]]:
        self._authorize(identity, "promotion_data", employee_id)
        return self._q("appraisals", "employee_id = ?", (employee_id,))

    def get_schedule(self, identity: Optional[Identity], employee_id: str) -> List[Dict[str, Any]]:
        self._authorize(identity, self._resource_for(identity, "own_schedule", "team_schedule"), employee_id)
        return self._q("schedule_signals", "employee_id = ?", (employee_id,))

    def get_assigned_assessment(self, identity: Optional[Identity], employee_id: str) -> List[Dict[str, Any]]:
        self._authorize(identity, "assigned_assessment", employee_id)
        return self._q("historical_assessment_results", "employee_id = ?", (employee_id,))

    def get_competency_catalogue(self, identity: Optional[Identity]) -> List[Dict[str, Any]]:
        self._authorize(identity, "competency_catalogue", None)
        return self._q("competency_matrix")

    def get_rubric_templates(self, identity: Optional[Identity]) -> List[Dict[str, Any]]:
        self._authorize(identity, "rubric_templates", None)
        return self._q("evaluation_rubric_templates")

    # ---- planning inputs (Member 5): additive, same RBAC resources as the existing catalogue reads -------
    def get_learning_modules(self, identity: Optional[Identity]) -> List[Dict[str, Any]]:
        """Learning-module catalogue with prerequisites (no employee data); governed like the competency catalogue."""
        self._authorize(identity, "competency_catalogue", None)
        return self._q("learning_modules")

    def get_reviewer_directory(self, identity: Optional[Identity]) -> List[Dict[str, Any]]:
        """SME reviewer directory (no employee data); governed like the rubric templates it supports."""
        self._authorize(identity, "rubric_templates", None)
        return self._q("sme_reviewer_directory")

    def get_planning_context(self, identity: Optional[Identity], employee_id: str) -> Dict[str, Any]:
        """
        Minimised scheduling inputs for one employee: reviewing manager id, shift pattern and capacity signals
        (event type, dates, weekly hours, severity). Governed like the employee's learning plan; no HR evidence,
        feedback or appraisal data is returned. Empty dict when the employee has no Silver profile (e.g. quarantined).
        """
        self._authorize(identity, self._resource_for(identity, "own_learning_plan", "team_learning_plan"), employee_id)
        rows = self._q("employees", "employee_id = ?", (employee_id,))
        if not rows:
            return {}
        return {
            "employee_id": employee_id,
            "manager_id": rows[0].get("manager_id"),
            "shift_pattern": rows[0].get("shift_pattern"),
            "signals": self._q("schedule_signals", "employee_id = ?", (employee_id,)),
        }

    # ---- analytics / retrieval / plans (other stores, same boundary) ---------------------------------
    def get_point_in_time_snapshots(self, identity: Optional[Identity], as_of_timestamp: str) -> List[Dict[str, Any]]:
        """Per-employee competency snapshots from OLAP, filtered row by row to the employees the actor may read."""
        if self.olap is None:
            raise LookupError("OLAP store is not configured for this service.")
        with trusted_access():
            rows = self.olap.get_point_in_time_snapshots(as_of_timestamp)
        return self._filter_rows(identity, self._resource_for(identity, "own_profile", "team_profile"), rows)

    def get_cohort_fairness(self, identity: Optional[Identity]) -> List[Dict[str, Any]]:
        """Cohort-level aggregates only (no employee rows). Note: small cohorts can still be identifying."""
        if self.olap is None:
            raise LookupError("OLAP store is not configured for this service.")
        self._authorize(identity, "analytics_aggregate", None)
        with trusted_access():
            return self.olap.get_fairness_parity_by_shift()

    def search_documents(
        self, identity: Optional[Identity], query: str, employee_id: Optional[str] = None, top_k: int = 5
    ) -> List[Dict[str, Any]]:
        """
        Semantic search over scrubbed documents. With ``employee_id`` the actor needs learning-plan access to that
        employee; without it only catalogue documents (JD/module, no employee) are returned and the actor needs
        catalogue access. Unscoped search can therefore never return another employee's documents.
        """
        if self.vector_store is None:
            raise LookupError("Vector store is not configured for this service.")
        if employee_id:
            self._authorize(identity, self._resource_for(identity, "own_learning_plan", "team_learning_plan"), employee_id)
            with trusted_access():
                hits = self.vector_store.search(query, top_k=top_k, employee_id=employee_id)
            return [asdict(h) for h in hits if h.employee_id in (None, employee_id)]
        self._authorize(identity, "competency_catalogue", None)
        with trusted_access():
            hits = self.vector_store.search(query, top_k=max(top_k * 10, 50))
        return [asdict(h) for h in hits if not h.employee_id][:top_k]

    def get_plan(self, identity: Optional[Identity], plan_id: str) -> Optional[Dict[str, Any]]:
        """OLTP learning plan, authorised against the plan's own employee (no existence oracle for outsiders)."""
        if self.oltp is None:
            raise LookupError("OLTP store is not configured for this service.")
        with trusted_access():
            details = self.oltp.get_plan_details(plan_id)
        resource = self._resource_for(identity, "own_learning_plan", "team_learning_plan")
        subject = str(details["plan"]["employee_id"]) if details else None
        self._authorize(identity, resource, subject)
        return details
