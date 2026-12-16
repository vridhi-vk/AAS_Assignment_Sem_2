"""Structured, privacy-safe audit events for Member 3 governance controls."""
from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any, Iterable, Optional

from src.data_governance.privacy import sanitize_for_log
from src.data_ingestion.utils.audit_logger import utc_now_iso

AUDIT_SCHEMA_VERSION = "m3-audit-1.0"


def safe_ref(value: Any) -> Optional[str]:
    """Stable, non-reversible reference for identifiers that should not appear in clear text."""
    if value is None or str(value).strip() == "":
        return None
    return "ref:" + hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:16]


def event_fingerprint(
    event_type: str,
    run_id: Optional[str],
    source_id: Optional[str],
    record_ref: Optional[str],
    status: Optional[str],
    violation_codes: Iterable[str],
) -> str:
    """Timestamp-independent hash so identical decisions can be reproduced and compared."""
    canonical = json.dumps(
        [event_type, run_id, source_id, record_ref, status, sorted(violation_codes)],
        ensure_ascii=False, separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class GovernanceAuditLogger:
    """
    Append-only JSONL audit trail.

    Event envelope (all events):
      audit_schema_version, event_id, event_fingerprint, timestamp, component,
      event_type, run_id, dataset_version, source_id, record_ref, status,
      violation_codes, details (sanitised: PII masked, free-text HR fields omitted).
    """

    def __init__(self, path: Path, component: str = "member3-governance") -> None:
        self.path = Path(path)
        self.component = component
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def emit(
        self,
        event_type: str,
        *,
        status: Optional[str] = None,
        run_id: Optional[str] = None,
        dataset_version: Optional[str] = None,
        source_id: Optional[str] = None,
        record_ref: Optional[str] = None,
        violation_codes: Iterable[str] = (),
        details: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        codes = list(violation_codes)
        entry: dict[str, Any] = {
            "audit_schema_version": AUDIT_SCHEMA_VERSION,
            "event_id": uuid.uuid4().hex,
            "event_fingerprint": event_fingerprint(event_type, run_id, source_id, record_ref, status, codes),
            "timestamp": utc_now_iso(),
            "component": self.component,
            "event_type": event_type,
            "run_id": run_id,
            "dataset_version": dataset_version,
            "source_id": source_id,
            "record_ref": record_ref,
            "status": status,
            "violation_codes": codes,
            "details": sanitize_for_log(details or {}),
        }
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def read_events(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]
