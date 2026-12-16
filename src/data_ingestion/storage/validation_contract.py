"""
Member 2 <-> Member 3 Boundary Contract.

Defines the BronzeRecord envelope, ValidationDecision, ValidationGate protocol,
and privacy-safe QuarantineStore owned by Member 2.
Quarantine records store ONLY metadata, violations, and Bronze reference pointers
(never duplicating sensitive raw payloads).
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Protocol

from src.data_ingestion.utils.audit_logger import utc_now_iso

ValidationStatus = Literal["PASS", "WARN", "QUARANTINE"]


@dataclass(frozen=True)
class BronzeRecord:
    """Immutable raw record stored in Bronze with mandatory provenance metadata."""

    bronze_record_id: str
    record_id: str
    employee_id: Optional[str]
    source_id: str
    source_type: str
    original_source_ref: str
    source_version: str
    source_owner: str
    ingestion_mode: str
    event_timestamp: str
    ingestion_timestamp: str
    sensitivity_classification: str
    validation_status: str
    dataset_version: str
    ingestion_run_id: str
    attempt_count: int
    payload_hash_sha256: str
    payload: Dict[str, Any]


@dataclass
class ValidationDecision:
    """Decision returned by Member 3's quality gate for a Bronze record."""

    bronze_record_id: str
    status: ValidationStatus
    scrubbed_payload: Dict[str, Any]
    violations: List[str] = field(default_factory=list)
    pii_masked_fields: List[str] = field(default_factory=list)
    gate_version: str = "external-gate"


class ValidationGate(Protocol):
    """Protocol that Member 3 implements and supplies to Member 2's pipeline."""

    def validate_and_scrub(
        self,
        record: BronzeRecord,
        context: Optional[Dict[str, Any]] = None,
    ) -> ValidationDecision:
        ...


class PassThroughGate:
    """Explicit opt-in demo gate when Member 2 runs standalone without Member 3's module."""

    def validate_and_scrub(
        self,
        record: BronzeRecord,
        context: Optional[Dict[str, Any]] = None,
    ) -> ValidationDecision:
        return ValidationDecision(
            bronze_record_id=record.bronze_record_id,
            status="PASS",
            scrubbed_payload=copy.deepcopy(record.payload),
            gate_version="passthrough-demo-only",
        )


class QuarantineStore:
    """
    Privacy-safe Quarantine Store.
    Records rejected decisions, violation codes, masked-field lists, and Bronze pointers
    without storing a duplicate unrestricted copy of `raw_payload`.
    """

    def __init__(self, quarantine_root: Path) -> None:
        self.quarantine_root = quarantine_root
        self.quarantine_root.mkdir(parents=True, exist_ok=True)

    def write(self, record: BronzeRecord, decision: ValidationDecision) -> Path:
        target = (
            self.quarantine_root
            / f"dataset_version={record.dataset_version}"
            / f"run_id={record.ingestion_run_id}"
            / "quarantined_records.jsonl"
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        bronze_ref = (
            f"dataset_version={record.dataset_version}/run_id={record.ingestion_run_id}/"
            f"source_id={record.source_id}/records.jsonl"
        )
        entry = {
            "quarantined_at": utc_now_iso(),
            "bronze_record_id": record.bronze_record_id,
            "bronze_partition_ref": bronze_ref,
            "record_id": record.record_id,
            "employee_id": record.employee_id,
            "source_id": record.source_id,
            "source_type": record.source_type,
            "original_source_ref": record.original_source_ref,
            "source_version": record.source_version,
            "source_owner": record.source_owner,
            "sensitivity_classification": record.sensitivity_classification,
            "validation_status": "QUARANTINE",
            "dataset_version": record.dataset_version,
            "ingestion_run_id": record.ingestion_run_id,
            "gate_version": decision.gate_version,
            "violations": decision.violations,
            "pii_masked_fields": decision.pii_masked_fields,
        }
        with target.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return target

    def read_all(
        self,
        dataset_version: Optional[str] = None,
        run_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if dataset_version and run_id:
            pattern = f"dataset_version={dataset_version}/run_id={run_id}/quarantined_records.jsonl"
        elif dataset_version:
            pattern = f"dataset_version={dataset_version}/**/quarantined_records.jsonl"
        else:
            pattern = "**/quarantined_records.jsonl"

        results: List[Dict[str, Any]] = []
        for path in sorted(self.quarantine_root.glob(pattern)):
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    results.append(json.loads(line))
        return results
