"""
Bronze Layer Storage:
Immutable run-partitioned raw storage in JSONL (records.jsonl) and CSV (records.csv)
under `storage/bronze/dataset_version=<ver>/run_id=<run_id>/source_id=<sid>/`.
Prevents silent overwrites and keeps `bronze_manifest.jsonl` consistent with every run.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import pandas as pd

from src.data_ingestion.storage.validation_contract import BronzeRecord
from src.data_ingestion.utils.audit_logger import utc_now_iso


def compute_payload_hash(payload: Dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class BronzeStore:
    """Manages immutable Bronze raw records in JSONL + CSV formats and manifests."""

    def __init__(self, bronze_root: Path) -> None:
        self.bronze_root = bronze_root
        self.bronze_root.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.bronze_root / "bronze_manifest.jsonl"

    def write_records(
        self,
        records: Iterable[Dict[str, Any]],
        source_id: str,
        source_meta: Dict[str, Any],
        source_uri: str,
        dataset_version: str,
        run_id: str,
        attempt_count: int = 1,
    ) -> List[BronzeRecord]:
        """Persist raw source records into an immutable Bronze run partition."""
        partition_dir = (
            self.bronze_root
            / f"dataset_version={dataset_version}"
            / f"run_id={run_id}"
            / f"source_id={source_id}"
        )
        partition_dir.mkdir(parents=True, exist_ok=True)
        jsonl_file = partition_dir / "records.jsonl"
        csv_file = partition_dir / "records.csv"

        if jsonl_file.exists() or csv_file.exists():
            raise FileExistsError(
                f"Immutable Bronze partition already exists for dataset_version={dataset_version}, "
                f"run_id={run_id}, source_id={source_id}"
            )

        bronze_records: List[BronzeRecord] = []
        csv_rows: List[Dict[str, Any]] = []
        ingested_at = utc_now_iso()
        source_type = source_meta["name"]

        with jsonl_file.open("w", encoding="utf-8") as f:
            for idx, payload in enumerate(records, start=1):
                src_rec_id = str(payload.get("record_id") or payload.get("doc_id") or f"{source_id}-{idx}")
                bronze_id = f"BRZ-{dataset_version}-{run_id}-{source_id}-{src_rec_id}"
                emp_id = payload.get("employee_id")
                if emp_id is not None and str(emp_id).strip() == "":
                    emp_id = None
                src_ver = str(
                    payload.get("source_version")
                    or payload.get("jd_version")
                    or payload.get("catalog_version")
                    or "UNSPECIFIED"
                )
                evt_ts = str(payload.get("event_timestamp") or ingested_at)

                rec = BronzeRecord(
                    bronze_record_id=bronze_id,
                    record_id=src_rec_id,
                    employee_id=str(emp_id) if emp_id else None,
                    source_id=source_id,
                    source_type=source_type,
                    original_source_ref=source_uri,
                    source_version=src_ver,
                    source_owner=source_meta["owner"],
                    ingestion_mode=source_meta["ingestion_mode"],
                    event_timestamp=evt_ts,
                    ingestion_timestamp=ingested_at,
                    sensitivity_classification=source_meta["sensitivity"],
                    validation_status="PENDING",
                    dataset_version=dataset_version,
                    ingestion_run_id=run_id,
                    attempt_count=attempt_count,
                    payload_hash_sha256=compute_payload_hash(payload),
                    payload=payload,
                )
                f.write(json.dumps(asdict(rec), ensure_ascii=False) + "\n")
                bronze_records.append(rec)

                flat_row: Dict[str, Any] = {
                    "bronze_record_id": bronze_id,
                    "record_id": src_rec_id,
                    "employee_id": rec.employee_id,
                    "source_id": source_id,
                    "source_type": source_type,
                    "original_source_ref": source_uri,
                    "source_version": src_ver,
                    "source_owner": rec.source_owner,
                    "ingestion_mode": rec.ingestion_mode,
                    "event_timestamp": evt_ts,
                    "ingestion_timestamp": ingested_at,
                    "sensitivity_classification": rec.sensitivity_classification,
                    "validation_status": "PENDING",
                    "dataset_version": dataset_version,
                    "ingestion_run_id": run_id,
                    "payload_hash_sha256": rec.payload_hash_sha256,
                }
                for k, v in payload.items():
                    flat_row[f"raw_{k}"] = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
                csv_rows.append(flat_row)

        pd.DataFrame(csv_rows).to_csv(csv_file, index=False, encoding="utf-8")

        rel_jsonl = jsonl_file.relative_to(self.bronze_root).as_posix()
        rel_csv = csv_file.relative_to(self.bronze_root).as_posix()
        manifest_entry = {
            "dataset_version": dataset_version,
            "ingestion_run_id": run_id,
            "source_id": source_id,
            "source_type": source_type,
            "source_owner": source_meta["owner"],
            "ingestion_mode": source_meta["ingestion_mode"],
            "sensitivity_classification": source_meta["sensitivity"],
            "original_source_ref": source_uri,
            "record_count": len(bronze_records),
            "jsonl_file": rel_jsonl,
            "csv_file": rel_csv,
            "ingestion_timestamp": ingested_at,
        }
        with self.manifest_path.open("a", encoding="utf-8") as mf:
            mf.write(json.dumps(manifest_entry, ensure_ascii=False) + "\n")

        return bronze_records

    def _resolve_run_dir(self, dataset_version: str, run_id: Optional[str] = None) -> Optional[Path]:
        version_dir = self.bronze_root / f"dataset_version={dataset_version}"
        if not version_dir.exists():
            return None
        if run_id:
            target = version_dir / f"run_id={run_id}"
            return target if target.exists() else None
        # Resolve latest run from manifest if available, otherwise newest directory
        if self.manifest_path.exists():
            matching_runs = [
                json.loads(line)["ingestion_run_id"]
                for line in self.manifest_path.read_text(encoding="utf-8").splitlines()
                if line.strip() and json.loads(line).get("dataset_version") == dataset_version
            ]
            if matching_runs:
                candidate = version_dir / f"run_id={matching_runs[-1]}"
                if candidate.exists():
                    return candidate
        run_dirs = sorted(version_dir.glob("run_id=*"), key=lambda p: p.stat().st_mtime)
        return run_dirs[-1] if run_dirs else None

    def read_records(
        self,
        dataset_version: str,
        source_id: Optional[str] = None,
        run_id: Optional[str] = None,
    ) -> List[BronzeRecord]:
        """Expose raw Bronze records for a run (latest run by default) to Member 3."""
        run_dir = self._resolve_run_dir(dataset_version, run_id=run_id)
        if run_dir is None:
            return []

        if source_id:
            files = [run_dir / f"source_id={source_id}" / "records.jsonl"]
        else:
            files = sorted(run_dir.glob("source_id=*/records.jsonl"))

        results: List[BronzeRecord] = []
        for fpath in files:
            if not fpath.exists():
                continue
            for line in fpath.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                results.append(BronzeRecord(**json.loads(line)))
        return results

    def read_csv_dataframe(
        self,
        dataset_version: str,
        source_id: str,
        run_id: Optional[str] = None,
    ) -> pd.DataFrame:
        run_dir = self._resolve_run_dir(dataset_version, run_id=run_id)
        if run_dir is None:
            return pd.DataFrame()
        csv_file = run_dir / f"source_id={source_id}" / "records.csv"
        if not csv_file.exists():
            return pd.DataFrame()
        return pd.read_csv(csv_file)
