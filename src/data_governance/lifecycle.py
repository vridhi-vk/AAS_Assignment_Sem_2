"""
Prototype DPDP data-lifecycle controls: configurable retention and authorised erasure (both dry-run first).

Scope (honest): this works on the prototype's file/DB stores only. It is a demonstrable workflow, not a certified
deletion process: backups, copies outside these stores, and the upstream source systems are out of scope.

* Retention  - ``DataLifecycleService.apply_retention``: expires old quarantine metadata, audit/review logs,
  restricted recovery corrections, Bronze run partitions and feature-store snapshots according to
  ``schemas/governance_policy.json``.
* Erasure    - ``DataLifecycleService.erase_employee``: ADMIN-authorised removal of one employee's data from Silver,
  OLAP, OLTP, vector index, the Member 4 feature store (offline snapshots + Parquet files + online vectors) and
  Bronze (payload tombstoned, envelope kept); identifiers in logs/quarantine are
  replaced by a one-way reference. A ledger of *hashed* erasures makes the ingestion pipeline suppress the same
  employee's records on later runs, so erased data is not silently re-created.
* Evidence   - every run emits privacy-safe audit events (counts and hashed references only).
"""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import duckdb
import pandas as pd

from src.data_governance.access_control import AccessRequest, authorize
from src.data_governance.audit import GovernanceAuditLogger, safe_ref
from src.data_governance.privacy import redact_text
from src.data_governance.retention import purge_expired_quarantine
from src.data_governance.secure_access import AccessDenied, Identity
from src.data_ingestion.storage.silver_store import SILVER_TABLES
from src.data_ingestion.utils.audit_logger import utc_now_iso

DEFAULT_RETENTION_DAYS: dict[str, int] = {
    "QUARANTINE_METADATA": 180,
    "AUDIT_AND_REVIEW_LOGS": 365,
    "RECOVERY_CORRECTIONS": 180,
    "BRONZE_RAW": 730,
    "FEATURE_STORE_SNAPSHOTS": 730,
}

# Member 4's feature store lives under storage/feature_store (path convention only: governance never imports Member 4).
FEATURE_STORE_OFFLINE = Path("feature_store") / "offline" / "feature_snapshots.duckdb"
FEATURE_STORE_PARQUET = Path("feature_store") / "offline" / "parquet"
FEATURE_STORE_ONLINE = Path("feature_store") / "online" / "online_feature_store.db"


def load_retention_policy(path: Optional[Path] = None) -> dict[str, int]:
    """Retention days per category from ``schemas/governance_policy.json`` (defaults fill any gap)."""
    policy = dict(DEFAULT_RETENTION_DAYS)
    if path and Path(path).exists():
        policy.update({k: int(v) for k, v in json.loads(Path(path).read_text(encoding="utf-8")).get(
            "retention_days", {}).items()})
    return policy


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _write_jsonl(path: Path, rows: Iterable[Dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def _duck_table_exists(conn: "duckdb.DuckDBPyConnection", table: str) -> bool:
    return bool(conn.execute(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = ?", [table]).fetchone()[0])


def _token_regex(employee_id: str) -> "re.Pattern[str]":
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(employee_id)}(?![A-Za-z0-9])")


class ErasureLedger:
    """Append-only ledger of erasures holding ONLY hashed employee references."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def append(self, entry: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def erased_refs(self) -> set[str]:
        return {e["employee_ref"] for e in _read_jsonl(self.path)}

    def is_erased(self, employee_id: Any) -> bool:
        return employee_id is not None and safe_ref(employee_id) in self.erased_refs()


class DataLifecycleService:
    def __init__(
        self,
        project_root: Path,
        *,
        silver_dir: Optional[Path] = None,
        olap_path: Optional[Path] = None,
        oltp_path: Optional[Path] = None,
        vector_store: Any = None,
        policy_path: Optional[Path] = None,
        audit: Optional[GovernanceAuditLogger] = None,
    ) -> None:
        self.root = Path(project_root)
        self.storage = self.root / "storage"
        self.logs = self.root / "logs"
        self.silver_parquet = Path(silver_dir) / "parquet" if silver_dir else self.storage / "silver" / "parquet"
        self.olap_path, self.oltp_path, self.vector_store = olap_path, oltp_path, vector_store
        self.policy = load_retention_policy(policy_path or self.root / "schemas" / "governance_policy.json")
        self.ledger = ErasureLedger(self.storage / "governance" / "erasure_ledger.jsonl")
        self.audit = audit or GovernanceAuditLogger(self.logs / "member3_lifecycle_audit.jsonl", "member3-lifecycle")

    @classmethod
    def for_pipeline(cls, pipeline: Any, **kwargs: Any) -> "DataLifecycleService":
        return cls(
            pipeline.project_root, silver_dir=pipeline.silver.silver_dir, olap_path=pipeline.olap.db_path,
            oltp_path=pipeline.oltp.db_path, vector_store=pipeline.vector_store,
            policy_path=pipeline.schemas_dir / "governance_policy.json", **kwargs,
        )

    # ------------------------------------------------------------------ authorisation
    def _authorize(self, identity: Optional[Identity], resource: str) -> str:
        allowed, role = False, ""
        if isinstance(identity, Identity) and identity.role.strip() and identity.actor_id.strip():
            role = identity.role.strip().upper()
            allowed = authorize(AccessRequest(role=role, resource=resource, actor_employee_id=identity.actor_id))
        self.audit.emit(
            "LIFECYCLE_ACCESS_GRANTED" if allowed else "LIFECYCLE_ACCESS_DENIED",
            status="ALLOW" if allowed else "DENY", violation_codes=[] if allowed else ["NOT_AUTHORIZED"],
            details={"role": role or None, "resource": resource,
                     "actor_ref": safe_ref(identity.actor_id) if isinstance(identity, Identity) else None},
        )
        if not allowed:
            raise AccessDenied(f"Access denied for resource '{resource}'.")
        return role

    # ------------------------------------------------------------------ retention
    def _log_files(self) -> List[tuple[Path, str]]:
        return [
            (self.logs / "member3_quality_gate.jsonl", "timestamp"),
            (self.logs / "member3_access_audit.jsonl", "timestamp"),
            (self.logs / "member3_lifecycle_audit.jsonl", "timestamp"),
            (self.logs / "human_review_queue.jsonl", "queued_at"),
            (self.logs / "human_review_decisions.jsonl", "decided_at"),
            (self.storage / "recovery" / "recovery_audit.jsonl", "timestamp"),
            (self.logs / "member4_feature_pipeline.jsonl", "timestamp"),
        ]

    def apply_retention(
        self,
        identity: Optional[Identity],
        *,
        now: Optional[datetime] = None,
        dry_run: bool = True,
        protected_run_ids: Iterable[str] = (),
    ) -> Dict[str, Any]:
        """Expire data older than the configured retention. Dry-run by default; reports counts per category."""
        self._authorize(identity, "data_retention")
        now = now or datetime.now(timezone.utc)
        report: Dict[str, Any] = {"dry_run": dry_run, "policy_days": dict(self.policy)}

        q = purge_expired_quarantine(self.storage / "quarantine", retention_days=self.policy["QUARANTINE_METADATA"],
                                     now=now, dry_run=dry_run)
        report["QUARANTINE_METADATA"] = {"expired": q["expired"], "retained": q["retained"]}

        cutoff = now - timedelta(days=self.policy["AUDIT_AND_REVIEW_LOGS"])
        expired = retained = 0
        for path, field in self._log_files():
            rows = _read_jsonl(path)
            keep = [r for r in rows if field not in r or _parse(r[field]) >= cutoff]
            expired, retained = expired + len(rows) - len(keep), retained + len(keep)
            if not dry_run and len(keep) != len(rows):
                _write_jsonl(path, keep)
        report["AUDIT_AND_REVIEW_LOGS"] = {"expired": expired, "retained": retained}

        corrections = self.storage / "recovery" / "corrections.jsonl"
        rows = _read_jsonl(corrections)
        cutoff = now - timedelta(days=self.policy["RECOVERY_CORRECTIONS"])
        keep = [r for r in rows if _parse(r["recorded_at"]) >= cutoff]
        if not dry_run and len(keep) != len(rows):
            _write_jsonl(corrections, keep)
        report["RECOVERY_CORRECTIONS"] = {"expired": len(rows) - len(keep), "retained": len(keep)}

        report["BRONZE_RAW"] = self._expire_bronze(now, dry_run, set(protected_run_ids))
        report["FEATURE_STORE_SNAPSHOTS"] = self._expire_feature_snapshots(now, dry_run)
        self.audit.emit("RETENTION_RUN", status="DRY_RUN" if dry_run else "APPLIED",
                        details={k: v for k, v in report.items() if k != "dry_run"})
        return report

    def _expire_bronze(self, now: datetime, dry_run: bool, protected: set[str]) -> Dict[str, Any]:
        root = self.storage / "bronze"
        manifest_path = root / "bronze_manifest.jsonl"
        manifest = _read_jsonl(manifest_path)
        cutoff = now - timedelta(days=self.policy["BRONZE_RAW"])
        newest: Dict[tuple[str, str], datetime] = {}
        for entry in manifest:
            key = (entry["dataset_version"], entry["ingestion_run_id"])
            stamp = _parse(entry["ingestion_timestamp"])
            newest[key] = max(stamp, newest.get(key, stamp))
        expired = [k for k, ts in newest.items() if ts < cutoff and k[1] not in protected]
        skipped = [k for k, ts in newest.items() if ts < cutoff and k[1] in protected]
        if not dry_run and expired:
            for version, run_id in expired:
                shutil.rmtree(root / f"dataset_version={version}" / f"run_id={run_id}", ignore_errors=True)
            gone = set(expired)
            _write_jsonl(manifest_path, [e for e in manifest
                                         if (e["dataset_version"], e["ingestion_run_id"]) not in gone])
        return {"expired_runs": len(expired), "retained_runs": len(newest) - len(expired),
                "protected_runs_skipped": len(skipped)}

    def _expire_feature_snapshots(self, now: datetime, dry_run: bool) -> Dict[str, Any]:
        """Expire offline feature snapshots (row, pointer, Parquet file) computed before the retention cut-off."""
        path = self.storage / FEATURE_STORE_OFFLINE
        if not path.exists():
            return {"expired": 0, "retained": 0}
        cutoff = (now - timedelta(days=self.policy["FEATURE_STORE_SNAPSHOTS"])).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn = duckdb.connect(str(path))
        try:
            rows = conn.execute("SELECT feature_id, computed_at < ? FROM offline_feature_snapshots", [cutoff]).fetchall()
            expired = [fid for fid, old in rows if old]
            if expired and not dry_run:
                marks = ",".join("?" * len(expired))
                if _duck_table_exists(conn, "offline_snapshot_pointer"):
                    conn.execute(f"DELETE FROM offline_snapshot_pointer WHERE feature_id IN ({marks})", expired)
                conn.execute(f"DELETE FROM offline_feature_snapshots WHERE feature_id IN ({marks})", expired)
        finally:
            conn.close()
        if expired and not dry_run:
            for fid in expired:
                for file in (self.storage / FEATURE_STORE_PARQUET).rglob(f"{fid}.parquet"):
                    file.unlink()
        return {"expired": len(expired), "retained": len(rows) - len(expired)}

    # ------------------------------------------------------------------ erasure
    def erase_employee(
        self, identity: Optional[Identity], employee_id: str, justification: str, *, dry_run: bool = True
    ) -> Dict[str, Any]:
        """Erase one employee across stores. ``dry_run`` (default) only reports what would change."""
        role = self._authorize(identity, "employee_erasure")
        assert identity is not None
        if not employee_id or not str(employee_id).strip():
            raise ValueError("employee_id is required.")
        if not justification or not justification.strip():
            raise ValueError("A justification is required for an auditable erasure.")
        employee_id = str(employee_id)
        ref = safe_ref(employee_id)
        stores: Dict[str, Any] = {
            "silver": self._erase_silver(employee_id, dry_run),
            "olap": self._erase_olap(employee_id, dry_run),
            "oltp": self._erase_oltp(employee_id, dry_run),
            "vector": self._erase_vector(employee_id, dry_run),
            "feature_store": self._erase_feature_store(employee_id, dry_run),
            "bronze": self._erase_bronze(employee_id, ref, dry_run),
            "logs_quarantine_review": self._pseudonymise_jsonl(_token_regex(employee_id), ref, dry_run),
        }
        report = {"employee_ref": ref, "dry_run": dry_run, "stores": stores}
        safe_justification = redact_text(justification.strip())
        self.audit.emit(
            "EMPLOYEE_ERASURE_DRY_RUN" if dry_run else "EMPLOYEE_ERASED",
            status="DRY_RUN" if dry_run else "ERASED", record_ref=ref,
            details={"stores": stores, "role": role, "justification": safe_justification,
                     "actor_ref": safe_ref(identity.actor_id)},
        )
        if not dry_run:
            self.ledger.append({
                "erasure_id": f"ERS-{ref[4:12]}", "employee_ref": ref, "erased_at": utc_now_iso(),
                "performed_by_ref": safe_ref(identity.actor_id), "justification": safe_justification,
                "stores": stores,
            })
        return report

    def _erase_silver(self, employee_id: str, dry_run: bool) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for table in sorted(SILVER_TABLES):
            path = self.silver_parquet / f"{table}.parquet"
            if not path.exists():
                continue
            frame = pd.read_parquet(path)
            if frame.empty or "employee_id" not in frame.columns:
                continue
            mask = frame["employee_id"].astype(str) == employee_id
            if mask.any():
                counts[table] = int(mask.sum())
                if not dry_run:
                    frame[~mask].reset_index(drop=True).to_parquet(path, engine="pyarrow", index=False)
        return counts

    def _erase_olap(self, employee_id: str, dry_run: bool) -> Dict[str, int]:
        if not self.olap_path or not Path(self.olap_path).exists():
            return {}
        counts: Dict[str, int] = {}
        conn = duckdb.connect(str(self.olap_path))
        try:
            tables = [r[0] for r in conn.execute(
                "SELECT table_name FROM information_schema.columns WHERE column_name = 'employee_id'").fetchall()]
            for table in tables:
                n = conn.execute(f'SELECT COUNT(*) FROM "{table}" WHERE employee_id = ?', [employee_id]).fetchone()[0]
                if n:
                    counts[table] = int(n)
                    if not dry_run:
                        conn.execute(f'DELETE FROM "{table}" WHERE employee_id = ?', [employee_id])
        finally:
            conn.close()
        return counts

    def _erase_oltp(self, employee_id: str, dry_run: bool) -> Dict[str, int]:
        if not self.oltp_path or not Path(self.oltp_path).exists():
            return {}
        counts: Dict[str, int] = {}
        conn = sqlite3.connect(self.oltp_path)
        try:
            plan_ids = [r[0] for r in conn.execute(
                "SELECT plan_id FROM active_learning_plans WHERE employee_id = ?", (employee_id,))]
            marks = ",".join("?" * len(plan_ids))
            steps: list[tuple[str, str, list]] = []
            if plan_ids:
                steps += [
                    ("module_evaluation_criteria",
                     f"plan_item_id IN (SELECT plan_item_id FROM plan_module_items WHERE plan_id IN ({marks}))",
                     plan_ids),
                    ("plan_module_items", f"plan_id IN ({marks})", plan_ids),
                    ("plan_timeline_diffs", f"plan_id IN ({marks})", plan_ids),
                    ("plan_version_snapshots", f"plan_id IN ({marks})", plan_ids),
                ]
            steps += [("active_learning_plans", "employee_id = ?", [employee_id]),
                      ("schedule_change_events", "employee_id = ?", [employee_id])]
            for table, where, params in steps:
                n = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", params).fetchone()[0]
                if n:
                    counts[table] = int(n)
                    if not dry_run:
                        conn.execute(f"DELETE FROM {table} WHERE {where}", params)
            conn.commit()
        finally:
            conn.close()
        return counts

    def _erase_vector(self, employee_id: str, dry_run: bool) -> Dict[str, int]:
        if self.vector_store is None:
            return {}
        try:
            collection = self.vector_store.client.get_collection(self.vector_store.COLLECTION_NAME)
        except Exception:
            return {}
        ids = collection.get(where={"employee_id": employee_id}, include=[])["ids"]
        if ids and not dry_run:
            collection.delete(ids=ids)
        return {"documents": len(ids)} if ids else {}

    def _erase_feature_store(self, employee_id: str, dry_run: bool) -> Dict[str, int]:
        """Member 4 feature store: offline snapshots + pointers, per-snapshot Parquet files, online vectors."""
        counts: Dict[str, int] = {}
        offline = self.storage / FEATURE_STORE_OFFLINE
        if offline.exists():
            conn = duckdb.connect(str(offline))
            try:
                for table in ("offline_feature_snapshots", "offline_snapshot_pointer"):
                    if not _duck_table_exists(conn, table):
                        continue
                    n = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE employee_id = ?", [employee_id]).fetchone()[0]
                    if n:
                        counts[table] = int(n)
                        if not dry_run:
                            conn.execute(f"DELETE FROM {table} WHERE employee_id = ?", [employee_id])
            finally:
                conn.close()
        files = sorted((self.storage / FEATURE_STORE_PARQUET).rglob(f"FEAT-{employee_id}-*.parquet"))
        if files:
            counts["parquet_snapshot_files"] = len(files)
            if not dry_run:
                for file in files:
                    file.unlink()
        online = self.storage / FEATURE_STORE_ONLINE
        if online.exists():
            conn2 = sqlite3.connect(online)
            try:
                n = conn2.execute("SELECT COUNT(*) FROM online_feature_vectors WHERE employee_id = ?",
                                  (employee_id,)).fetchone()[0]
                if n:
                    counts["online_feature_vectors"] = int(n)
                    if not dry_run:
                        conn2.execute("DELETE FROM online_feature_vectors WHERE employee_id = ?", (employee_id,))
                        conn2.commit()
            finally:
                conn2.close()
        return counts

    def _erase_bronze(self, employee_id: str, ref: str, dry_run: bool) -> Dict[str, int]:
        """Tombstone the payload of the employee's Bronze records (envelope ids kept for lineage)."""
        records = files = 0
        token = _token_regex(employee_id)
        for jsonl in sorted((self.storage / "bronze").glob("dataset_version=*/run_id=*/source_id=*/records.jsonl")):
            rows = _read_jsonl(jsonl)
            hit = [i for i, r in enumerate(rows)
                   if str(r.get("employee_id")) == employee_id
                   or str((r.get("payload") or {}).get("employee_id")) == employee_id]
            if not hit:
                continue
            records, files = records + len(hit), files + 1
            if dry_run:
                continue
            for i in hit:
                rows[i].update({"payload": {"_erased": True, "erasure_ref": ref}, "employee_id": None,
                                "payload_hash_sha256": "ERASED", "validation_status": "ERASED",
                                # Envelope ids may embed the employee id; the same substitution is applied in
                                # quarantine/log files so lineage stays consistent without identifying anyone.
                                "record_id": token.sub(f"ERASED-{ref}", str(rows[i].get("record_id", ""))),
                                "bronze_record_id": token.sub(f"ERASED-{ref}", str(rows[i].get("bronze_record_id", "")))})
            _write_jsonl(jsonl, rows)
            csv_path = jsonl.with_name("records.csv")
            if csv_path.exists():
                frame = pd.read_csv(csv_path)
                if "employee_id" in frame.columns:
                    frame[frame["employee_id"].astype(str) != employee_id].to_csv(csv_path, index=False,
                                                                                  encoding="utf-8")
        return {"records_tombstoned": records, "partitions": files} if records else {}

    def _logs_and_quarantine_files(self) -> List[Path]:
        targets = list((self.storage / "quarantine").rglob("*.jsonl")) + [p for p, _ in self._log_files()]
        targets += [self.storage / "recovery" / "corrections.jsonl", self.logs / "ingestion_audit.jsonl",
                    self.logs / "pipeline_flow_report.json"]   # flow report lists per-employee feature values
        targets += list((self.storage / "dlq").rglob("*.jsonl"))
        return list(dict.fromkeys(targets))

    def _pseudonymise_jsonl(self, token: "re.Pattern[str]", ref: str, dry_run: bool) -> Dict[str, int]:
        """Replace the employee id with a one-way reference in logs, quarantine, review and recovery files."""
        replacement = f"ERASED-{ref}"
        changed_lines = changed_files = 0
        for path in self._logs_and_quarantine_files():
            if not path.exists():
                continue
            out, hits = [], 0
            for line in path.read_text(encoding="utf-8").splitlines():
                if token.search(line):
                    hits += 1
                    if path.name == "corrections.jsonl":  # raw correction values are dropped, not pseudonymised
                        entry = json.loads(line)
                        entry["corrections"], entry["justification"] = {"_erased": True}, "[ERASED]"
                        line = json.dumps(entry, ensure_ascii=False)
                    line = token.sub(replacement, line)
                out.append(line)
            if hits:
                changed_lines, changed_files = changed_lines + hits, changed_files + 1
                if not dry_run:
                    path.write_text("".join(f"{ln}\n" for ln in out), encoding="utf-8")
        return {"lines": changed_lines, "files": changed_files} if changed_lines else {}
