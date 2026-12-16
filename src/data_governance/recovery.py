"""
Controlled quarantine recovery / reprocessing (Member 3).

Flow: authorised correction -> reprocess from the ORIGINAL (immutable) Bronze record with the
correction overlaid -> full revalidation through the same quality gate and batch context ->
Silver load only if the corrected record passes -> audit trail linking the original rejection to
the recovery. Quality gates are never bypassed; a correction that still fails stays quarantined.

Raw correction values are stored only in the restricted recovery store (same trust level as
Bronze); audit events and quarantine resolutions carry field names, hashes and codes only.
"""
from __future__ import annotations

import copy
import json
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src.data_governance.access_control import AccessRequest, authorize
from src.data_governance.audit import GovernanceAuditLogger, safe_ref
from src.data_governance.privacy import redact_text
from src.data_governance.read_boundary import trusted_access
from src.data_governance.secure_access import AccessDenied, Identity
from src.data_ingestion.storage.bronze_store import BronzeStore, compute_payload_hash
from src.data_ingestion.storage.silver_store import SilverStore
from src.data_ingestion.storage.validation_contract import BronzeRecord, QuarantineStore, ValidationDecision, ValidationGate
from src.data_ingestion.utils.audit_logger import utc_now_iso

IMMUTABLE_FIELDS = frozenset({"record_id", "employee_id"})


class RecoveryError(RuntimeError):
    """Raised for invalid recovery requests (never contains payload values)."""


class QuarantineRecoveryService:
    def __init__(
        self,
        bronze: BronzeStore,
        quarantine: QuarantineStore,
        silver: SilverStore,
        gate: ValidationGate,
        context_factory: Callable[[List[BronzeRecord]], Dict[str, Any]],
        recovery_root: Path,
        audit: Optional[GovernanceAuditLogger] = None,
        post_load_hook: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.bronze, self.quarantine, self.silver, self.gate = bronze, quarantine, silver, gate
        self.context_factory = context_factory
        self.recovery_root = Path(recovery_root)
        self.recovery_root.mkdir(parents=True, exist_ok=True)
        self.corrections_path = self.recovery_root / "corrections.jsonl"
        self.audit = audit or GovernanceAuditLogger(self.recovery_root / "recovery_audit.jsonl", "member3-recovery")
        self.post_load_hook = post_load_hook

    # ------------------------------------------------------------------ helpers
    def _resolutions_path(self, dataset_version: str, run_id: str) -> Path:
        return (self.quarantine.quarantine_root / f"dataset_version={dataset_version}"
                / f"run_id={run_id}" / "quarantine_resolutions.jsonl")

    @staticmethod
    def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def _corrections(self, dataset_version: str, run_id: str) -> List[Dict[str, Any]]:
        return [c for c in self._read_jsonl(self.corrections_path)
                if c["dataset_version"] == dataset_version and c["run_id"] == run_id]

    def open_entries(self, dataset_version: str, run_id: str) -> List[Dict[str, Any]]:
        resolved = {r["bronze_record_id"] for r in self._read_jsonl(self._resolutions_path(dataset_version, run_id))}
        return [e for e in self.quarantine.read_all(dataset_version, run_id) if e["bronze_record_id"] not in resolved]

    def quarantine_summary(self, dataset_version: str, run_id: str) -> Dict[str, Any]:
        """Auditable quarantine counts: total quarantined, resolved (recovered) and still open."""
        total = self.quarantine.read_all(dataset_version, run_id)
        open_items = self.open_entries(dataset_version, run_id)
        by_source: Dict[str, int] = {}
        for entry in open_items:
            by_source[entry["source_id"]] = by_source.get(entry["source_id"], 0) + 1
        return {"total_quarantined": len(total), "open": len(open_items),
                "resolved": len(total) - len(open_items), "open_by_source": by_source}

    def _authorize(self, identity: Optional[Identity]) -> str:
        allowed = False
        role = ""
        if isinstance(identity, Identity) and identity.role.strip() and identity.actor_id.strip():
            role = identity.role.strip().upper()
            allowed = authorize(AccessRequest(role=role, resource="quarantine_recovery",
                                              actor_employee_id=identity.actor_id))
        self.audit.emit(
            "RECOVERY_ACCESS_GRANTED" if allowed else "RECOVERY_ACCESS_DENIED",
            status="ALLOW" if allowed else "DENY",
            details={"role": role or None,
                     "actor_ref": safe_ref(identity.actor_id) if isinstance(identity, Identity) else None},
        )
        if not allowed:
            raise AccessDenied("Access denied for resource 'quarantine_recovery'.")
        return role

    @staticmethod
    def _apply(record: BronzeRecord, corrections: Dict[str, Any]) -> BronzeRecord:
        payload = copy.deepcopy(record.payload)
        payload.update(copy.deepcopy(corrections))
        return replace(
            record,
            payload=payload,
            payload_hash_sha256=compute_payload_hash(payload),
            source_version=str(payload.get("source_version") or payload.get("jd_version")
                               or payload.get("catalog_version") or "UNSPECIFIED"),
        )

    # ------------------------------------------------------------------ public API
    def reprocess(
        self,
        identity: Optional[Identity],
        *,
        dataset_version: str,
        run_id: str,
        bronze_record_id: str,
        corrections: Dict[str, Any],
        justification: str,
    ) -> Dict[str, Any]:
        role = self._authorize(identity)
        assert identity is not None
        if not isinstance(corrections, dict) or not corrections:
            raise RecoveryError("A non-empty corrections mapping is required.")
        if IMMUTABLE_FIELDS & set(corrections):
            raise RecoveryError("Identity fields (record_id, employee_id) cannot be corrected.")
        if not justification or not justification.strip():
            raise RecoveryError("A justification is required for an auditable correction.")

        open_before = {e["bronze_record_id"]: e for e in self.open_entries(dataset_version, run_id)}
        if bronze_record_id not in open_before:
            raise RecoveryError("Record is not an open quarantine item for this run.")

        with trusted_access():
            snapshot = self.silver.get_dataframe("dataset_versions")
        if snapshot.empty or not str(snapshot.iloc[0]["ingestion_run_id"]).startswith(run_id):
            raise RecoveryError("Run is not the current Silver snapshot; recovery would overwrite newer data.")

        originals = self.bronze.read_records(dataset_version, run_id=run_id)
        if not any(r.bronze_record_id == bronze_record_id for r in originals):
            raise RecoveryError("Original Bronze record not found.")

        # Replay earlier successful corrections, then overlay this one, on the immutable Bronze records.
        prior = [c for c in self._corrections(dataset_version, run_id) if c["outcome"] == "RECOVERED"]
        batch: List[BronzeRecord] = []
        original_target: Optional[BronzeRecord] = None
        for record in originals:
            current = record
            for item in prior:
                if item["bronze_record_id"] == record.bronze_record_id:
                    current = self._apply(current, item["corrections"])
            if record.bronze_record_id == bronze_record_id:
                original_target = record
                current = self._apply(current, corrections)
            batch.append(current)
        assert original_target is not None

        context = dict(self.context_factory(batch))
        context["recovery_attempt"] = True
        decisions: List[tuple[BronzeRecord, ValidationDecision]] = [
            (record, self.gate.validate_and_scrub(record, context)) for record in batch
        ]
        target_decision = next(d for r, d in decisions if r.bronze_record_id == bronze_record_id)
        # 8 hex chars cannot form a 10-digit phone-like token, so audit sanitisation never mangles the id.
        correction_id = f"COR-{uuid.uuid4().hex[:8]}"
        base_entry = {
            "correction_id": correction_id, "dataset_version": dataset_version, "run_id": run_id,
            "bronze_record_id": bronze_record_id, "source_id": original_target.source_id,
            "corrected_by_ref": safe_ref(identity.actor_id), "role": role,
            "justification": redact_text(justification.strip()),
            "corrected_fields": sorted(corrections),
            "original_payload_hash": original_target.payload_hash_sha256,
            "corrections": corrections,  # restricted recovery store only; never logged
            "recorded_at": utc_now_iso(),
        }

        if target_decision.status == "QUARANTINE":
            entry = {**base_entry, "outcome": "STILL_QUARANTINED", "violations": target_decision.violations}
            with self.corrections_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self.audit.emit(
                "RECOVERY_REJECTED", status="QUARANTINE", run_id=run_id, dataset_version=dataset_version,
                source_id=original_target.source_id, record_ref=bronze_record_id,
                violation_codes=target_decision.violations,
                details={"correction_id": correction_id, "corrected_fields": sorted(corrections),
                         "original_violations": open_before[bronze_record_id].get("violations", [])},
            )
            return {"correction_id": correction_id, "outcome": "STILL_QUARANTINED",
                    "status": "QUARANTINE", "violations": target_decision.violations}

        recovery_run_id = f"{run_id}-RCV{len(prior) + 1}"
        manifest_hash = json.dumps([r.payload_hash_sha256 for r in batch], sort_keys=True)
        silver_counts = self.silver.load_validated_batch(
            validated_items=decisions, dataset_version=dataset_version, run_id=recovery_run_id,
            manifest_hash=manifest_hash,
        )

        resolutions = self._resolutions_path(dataset_version, run_id)
        resolved_ids: List[str] = []
        with resolutions.open("a", encoding="utf-8") as stream:
            for record, decision in decisions:
                if record.bronze_record_id in open_before and decision.status != "QUARANTINE":
                    resolved_ids.append(record.bronze_record_id)
                    stream.write(json.dumps({
                        "resolved_at": utc_now_iso(), "bronze_record_id": record.bronze_record_id,
                        "source_id": record.source_id, "dataset_version": dataset_version, "run_id": run_id,
                        "recovery_run_id": recovery_run_id, "correction_id": correction_id,
                        "resolution": "CORRECTED_AND_REVALIDATED" if record.bronze_record_id == bronze_record_id
                        else "REVALIDATED_AFTER_DEPENDENCY_CORRECTION",
                        "original_violations": open_before[record.bronze_record_id].get("violations", []),
                        "new_status": decision.status, "new_violations": decision.violations,
                    }, ensure_ascii=False) + "\n")
        for record, decision in decisions:
            if decision.status == "QUARANTINE" and record.bronze_record_id not in open_before:
                self.quarantine.write(record, decision)

        entry = {**base_entry, "outcome": "RECOVERED", "recovery_run_id": recovery_run_id,
                 "new_status": target_decision.status, "violations": target_decision.violations}
        with self.corrections_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")

        for bronze_id in resolved_ids:
            decision = next(d for r, d in decisions if r.bronze_record_id == bronze_id)
            record = next(r for r, _ in decisions if r.bronze_record_id == bronze_id)
            self.audit.emit(
                "RECORD_RECOVERED", status=decision.status, run_id=run_id, dataset_version=dataset_version,
                source_id=record.source_id, record_ref=bronze_id, violation_codes=decision.violations,
                details={"correction_id": correction_id, "recovery_run_id": recovery_run_id,
                         "original_violations": open_before[bronze_id].get("violations", []),
                         "trigger": "DIRECT_CORRECTION" if bronze_id == bronze_record_id else "DEPENDENCY_REVALIDATION",
                         "corrected_fields": sorted(corrections) if bronze_id == bronze_record_id else []},
            )
        if self.post_load_hook is not None:
            self.post_load_hook(recovery_run_id)
        return {"correction_id": correction_id, "outcome": "RECOVERED", "status": target_decision.status,
                "violations": target_decision.violations, "recovery_run_id": recovery_run_id,
                "resolved_records": resolved_ids, "silver_counts": silver_counts}
