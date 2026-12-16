
"""Retry policy (exponential backoff) and privacy-safe Dead-Letter Queue handling."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple, TypeVar

from src.data_ingestion.utils.audit_logger import StructuredAuditLogger, utc_now_iso

T = TypeVar("T")


class TransientIngestionError(Exception):
    """Raised on recoverable I/O, rate-limit, or temporary upstream feed failures."""


class PermanentIngestionError(Exception):
    """Raised on unrecoverable corruption or schema-unparseable payloads."""


@dataclass
class RetryPolicy:
    max_attempts: int = 3
    base_delay_seconds: float = 0.05
    backoff_multiplier: float = 2.0


def execute_with_retry(
    fn: Callable[[], T],
    policy: RetryPolicy,
    audit_logger: StructuredAuditLogger,
    stage: str,
    source_type: str,
    record_id: Optional[str] = None,
) -> Tuple[T, int]:
    """
    Execute fn with exponential backoff on TransientIngestionError.

    Returns (result, attempts_used).
    Re-raises after max_attempts or on permanent error.
    """
    delay = policy.base_delay_seconds

    for attempt in range(1, policy.max_attempts + 1):
        try:
            result = fn()

            if attempt > 1:
                audit_logger.log(
                    stage=stage,
                    event_type="RETRY_SUCCEEDED",
                    status="SUCCESS",
                    source_type=source_type,
                    record_id=record_id,
                    attempt=attempt,
                    details={
                        "message": f"Recovered after {attempt} attempts"
                    },
                )

            return result, attempt

        except TransientIngestionError:
            audit_logger.log(
                stage=stage,
                event_type="TRANSIENT_FAILURE",
                status="RETRYING" if attempt < policy.max_attempts else "FAILED",
                source_type=source_type,
                record_id=record_id,
                attempt=attempt,
                details={
                    "error_type": "TransientIngestionError",
                    "next_backoff_s": (
                        delay if attempt < policy.max_attempts else 0
                    ),
                },
            )

            if attempt >= policy.max_attempts:
                raise

            time.sleep(delay)
            delay *= policy.backoff_multiplier

        except Exception as exc:
            audit_logger.log(
                stage=stage,
                event_type="PERMANENT_FAILURE",
                status="FAILED",
                source_type=source_type,
                record_id=record_id,
                attempt=attempt,
                details={
                    "error_type": type(exc).__name__,
                    "error": "Ingestion operation failed.",
                },
            )
            raise

    raise RuntimeError("Unreachable retry loop termination")


class DeadLetterQueue:
    """
    Persists privacy-safe ingestion failure metadata.

    Raw payload snippets and original exception messages are deliberately
    excluded because they may contain PII or confidential information.
    """

    def __init__(self, dlq_dir: Path) -> None:
        self.dlq_dir = dlq_dir
        self.dlq_dir.mkdir(parents=True, exist_ok=True)
        self.dlq_file = self.dlq_dir / "dlq_events.jsonl"

    def push(
        self,
        run_id: str,
        dataset_version: str,
        source_type: str,
        source_uri: str,
        error_type: str,
        error_message: str,
        attempts: int,
        raw_snippet: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Store diagnostic metadata without persisting payload content.

        error_message and raw_snippet remain accepted for compatibility
        with existing pipeline callers, but are intentionally not stored.
        """
        entry = {
            "dlq_timestamp": utc_now_iso(),
            "run_id": run_id,
            "dataset_version": dataset_version,
            "source_type": source_type,
            "source_uri": source_uri,
            "error_type": error_type,
            "error_message": (
                "Ingestion failed. Refer to run_id and source reference "
                "for investigation."
            ),
            "attempts": attempts,
        }

        with self.dlq_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

        return entry

    def read_all(self) -> list[Dict[str, Any]]:
        """Read persisted DLQ events."""
        if not self.dlq_file.exists():
            return []

        return [
            json.loads(line)
            for line in self.dlq_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
