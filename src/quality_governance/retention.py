"""
Retention enforcement for quarantine metadata (prototype implementation of the DPDP storage-limitation control).

Only quarantine metadata is purged here (violation codes + Bronze pointers; no raw payload).
Bronze/Silver retention is a documented policy requiring production scheduling (see docs).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from src.quality_governance.audit import GovernanceAuditLogger

DEFAULT_RETENTION_DAYS = {"QUARANTINE_METADATA": 180}


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def purge_expired_quarantine(
    quarantine_root: Path,
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS["QUARANTINE_METADATA"],
    now: Optional[datetime] = None,
    dry_run: bool = True,
    audit: Optional[GovernanceAuditLogger] = None,
) -> dict[str, Any]:
    """Remove quarantine entries older than ``retention_days``. Defaults to a safe dry run."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=retention_days)
    expired = kept = 0
    for path in sorted(Path(quarantine_root).glob("**/quarantined_records.jsonl")):
        entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        keep = [e for e in entries if _parse(e["quarantined_at"]) >= cutoff]
        expired += len(entries) - len(keep)
        kept += len(keep)
        if not dry_run and len(keep) != len(entries):
            path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in keep), encoding="utf-8")
    result = {"retention_days": retention_days, "expired": expired, "retained": kept, "dry_run": dry_run}
    if audit is not None:
        audit.emit("QUARANTINE_RETENTION_RUN", status="DRY_RUN" if dry_run else "PURGED", details=result)
    return result
