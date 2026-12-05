"""Structured JSONL audit logging for the L&D ingestion and storage pipeline."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class StructuredAuditLogger:
    """Appends structured JSONL audit events for full pipeline traceability."""

    def __init__(self, log_path: Path, run_id: str, dataset_version: str) -> None:
        self.log_path = log_path
        self.run_id = run_id
        self.dataset_version = dataset_version
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._events: list[Dict[str, Any]] = []

    def log(
        self,
        stage: str,
        event_type: str,
        status: str,
        source_type: Optional[str] = None,
        record_id: Optional[str] = None,
        attempt: int = 1,
        details: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Write one structured audit event to disk and retain it in memory for run summaries."""
        entry: Dict[str, Any] = {
            "timestamp": utc_now_iso(),
            "run_id": self.run_id,
            "dataset_version": self.dataset_version,
            "stage": stage,
            "event_type": event_type,
            "status": status,
            "source_type": source_type,
            "record_id": record_id,
            "attempt": attempt,
            "details": details or {},
        }
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self._events.append(entry)
        return entry

    @property
    def events(self) -> list[Dict[str, Any]]:
        return list(self._events)
