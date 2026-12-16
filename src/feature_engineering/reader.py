"""
Governed data reader for the feature pipeline.

This module has NO handle on any store. Every byte of input arrives through Member 3's
``SecureDataAccessService`` (authorise -> read -> audit), after Member 3's readiness contract has passed.
It deliberately does not import ``trusted_access`` or ``SilverStore``: there is no code path here that can
step around the RBAC read boundary (enforced by ``tests/test_member4_governed_reads.py``).

The pipeline acts as the machine identity ``FEATURE_PIPELINE`` (read-only; no recovery, erasure, retention or
audit-metadata powers), not as ``ADMIN``.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from src.data_governance.checkpoint import build_readiness_context
from src.data_governance.composition import SecuredApplication
from src.data_governance.readiness import (
    EmployeeNotReady,
    assert_employee_ready,
    evaluate_employee_readiness,
)
from src.data_governance.secure_access import AccessDenied, Identity, SecureDataAccessService

from .common import SCHEMA_VERSION

FEATURE_PIPELINE_IDENTITY = Identity(role="FEATURE_PIPELINE", actor_id="FEATURE_PIPELINE_SVC")


class GovernedFeatureDataReader:
    """
    Loads clean, PII-scrubbed employee bundles strictly through ``SecureDataAccessService`` and
    ``evaluate_employee_readiness``.

      * An unauthorised ``Identity`` raises ``AccessDenied`` (and is audited by Member 3).
      * A quarantined / unready employee (e.g. EMP104) raises ``EmployeeNotReady`` before any feature maths.
    """

    def __init__(
        self,
        *,
        access: SecureDataAccessService,
        quarantine_records: Optional[Sequence[Mapping[str, Any]]] = None,
        completeness_report: Optional[Mapping[str, Any]] = None,
        pending_review_employee_ids: Optional[Iterable[str]] = None,
    ) -> None:
        if access is None:
            raise ValueError("GovernedFeatureDataReader requires a SecureDataAccessService (no direct store reads).")
        self.access = access
        # Only employee ids are retained from quarantine; quarantined payloads are never kept here.
        self.quarantined_employee_ids: Set[str] = {
            str(q["employee_id"]) for q in (quarantine_records or []) if q.get("employee_id")
        }
        self.completeness_report = completeness_report
        self.pending_review_employee_ids: Set[str] = {str(e) for e in (pending_review_employee_ids or [])}

    @classmethod
    def from_secured_app(
        cls,
        app: SecuredApplication,
        summary: Optional[Mapping[str, Any]] = None,
        dataset_version: str = "v2.0.0",
    ) -> "GovernedFeatureDataReader":
        """Wire onto Member 3's composition root; the readiness inputs come from Member 3's own helper."""
        ctx = build_readiness_context(app, summary, dataset_version)
        return cls(
            access=app.access,
            quarantine_records=[{"employee_id": e} for e in ctx["quarantined_employee_ids"]],
            completeness_report=ctx["completeness_report"],
            pending_review_employee_ids=ctx["pending_review_employee_ids"],
        )

    def list_eligible_employee_ids(self, identity: Identity, *, include_historical: bool = False) -> List[str]:
        """Employee ids visible to ``identity`` in Silver (quarantined ids are absent from Silver)."""
        ids = []
        for p in self.access.list_profiles(identity):
            if not include_historical and str(p.get("scenario_type", "")).upper() == "HISTORICAL":
                continue
            ids.append(str(p["employee_id"]))
        return sorted(ids)

    def list_schedule_change_events(self, identity: Identity, employee_id: str) -> List[Dict[str, Any]]:
        """DS23 work-schedule change events of one employee, read through the governed schedule path."""
        rows = self.access.get_schedule(identity, employee_id)
        return sorted((dict(r) for r in rows if str(r.get("source_id")) == "DS23"),
                      key=lambda r: (str(r.get("event_timestamp", "")), str(r.get("schedule_event_id", ""))))

    def check_readiness(
        self,
        employee_id: str,
        identity: Identity,
        *,
        allow_historical_schedule_fallback: bool = False,
    ) -> Dict[str, Any]:
        """Run Member 3's official ``evaluate_employee_readiness`` contract."""
        if str(employee_id) in self.quarantined_employee_ids:
            return evaluate_employee_readiness(
                employee_id,
                quarantined_employee_ids=self.quarantined_employee_ids,
                completeness_report=self.completeness_report,
                schedule_records=[],
                schedule_feed="DS20",
                pending_review_employee_ids=self.pending_review_employee_ids,
            )

        schedule_records = self.access.get_schedule(identity, employee_id)
        profile = self.access.get_profile(identity, employee_id)
        scenario = str(profile.get("scenario_type", "")).upper()
        schedule_feed = "DS20"
        if allow_historical_schedule_fallback and scenario == "HISTORICAL":
            has_ds20 = any(r.get("source_id") == "DS20" for r in schedule_records)
            if not has_ds20 and schedule_records:
                schedule_feed = str(schedule_records[0].get("source_id", "DS19"))

        return evaluate_employee_readiness(
            employee_id,
            quarantined_employee_ids=self.quarantined_employee_ids,
            completeness_report=self.completeness_report,
            schedule_records=schedule_records,
            schedule_feed=schedule_feed,
            pending_review_employee_ids=self.pending_review_employee_ids,
        )

    def load_clean_bundle(
        self,
        employee_id: str,
        identity: Identity,
        *,
        enforce_readiness: bool = True,
        allow_historical_schedule_fallback: bool = False,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Return ``(clean_bundle, readiness_report)``; every read is RBAC-authorised and audited."""
        readiness = self.check_readiness(
            employee_id, identity, allow_historical_schedule_fallback=allow_historical_schedule_fallback
        )
        if enforce_readiness:
            assert_employee_ready(readiness)

        profile = self.access.get_profile(identity, employee_id)
        if not profile:
            raise EmployeeNotReady(f"Employee '{employee_id}' not found in Silver store.")
        learning_ctx = self.access.get_learning_context(identity, employee_id)

        def _optional(read) -> List[Dict[str, Any]]:
            """Restricted HR feeds: a role without the right gets an empty feed, never a partial leak."""
            try:
                return read(identity, employee_id)
            except AccessDenied:
                return []

        interview_notes = _optional(self.access.get_interview_notes)
        appraisals = _optional(self.access.get_promotion_data)
        historical_assessments = _optional(self.access.get_assigned_assessment)

        clean_bundle = {
            "schema_version": SCHEMA_VERSION,
            "employee": profile,
            "target_jd": learning_ctx.get("target_jd", []),
            "competency_matrix": self.access.get_competency_catalogue(identity),
            "feedback": interview_notes + self.access.get_feedback_360(identity, employee_id),
            "appraisals": appraisals,
            "project_delivery_history": self.access.get_delivery_history(identity, employee_id),
            "tech_stack_assignments": learning_ctx.get("tech_stack_assignments", []),
            "unstructured_documents": self.access.get_unstructured_documents(identity, employee_id),
            "schedule_signals": self.access.get_schedule(identity, employee_id),
            "reconciliations": self.access.get_reconciliations(identity, employee_id),
            "learning_modules": self.access.get_learning_modules(identity),
            "historical_assessments": historical_assessments,
            "lineage_record_ids": self.access.get_lineage_ids(identity, employee_id),
        }
        return clean_bundle, readiness
