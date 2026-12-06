
"""
Member 2 End-to-End Ingestion Pipeline.

Flow:
Raw Sources (DS01..DS27)
    -> Retry + Dead Letter Queue
    -> Bronze Storage
    -> Member 3 External ValidationGate
    -> Privacy-Safe Quarantine Store | Silver
       (Pandas + Parquet + Unstructured Reconciler)
    -> OLAP Warehouse (DuckDB)
    -> Vector Store (ChromaDB)
    -> OLTP Schema Ready (SQLite)
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from src.storage.bronze_store import BronzeStore
from src.storage.olap_store import OLAPWarehouse
from src.storage.oltp_store import OLTPOperationalStore
from src.storage.silver_store import SilverStore
from src.storage.validation_contract import (
    BronzeRecord,
    PassThroughGate,
    QuarantineStore,
    ValidationDecision,
    ValidationGate,
)
from src.storage.vector_store import VectorDocumentStore
from src.utils.audit_logger import StructuredAuditLogger, utc_now_iso
from src.utils.retry_handler import (
    DeadLetterQueue,
    PermanentIngestionError,
    RetryPolicy,
    TransientIngestionError,
    execute_with_retry,
)


TXT_HEADER_RE = re.compile(
    r"^===\s*DOC_ID:\s*(?P<doc_id>[^|]+)\|\s*EMPLOYEE_ID:\s*(?P<employee_id>[^|]+)\|\s*"
    r"TITLE:\s*(?P<title>[^|]+)\|\s*FORMAL_REF:\s*(?P<formal_ref>[^|]+)\|\s*"
    r"VERSION:\s*(?P<source_version>[^|]+)\|\s*TIMESTAMP:\s*(?P<event_timestamp>[^=]+)===\s*$"
)


class Member2IngestionPipeline:
    """Orchestrates Member 2 ingestion across all 27 sources and all storage layers."""

    def __init__(self, project_root: Path) -> None:
        self.project_root = project_root
        self.raw_dir = project_root / "data" / "raw_sources"
        self.storage_dir = project_root / "storage"
        self.schemas_dir = project_root / "schemas"
        self.logs_dir = project_root / "logs"

        contracts = json.loads(
            (self.schemas_dir / "source_contracts.json").read_text(
                encoding="utf-8"
            )
        )
        self.source_registry: Dict[str, Dict[str, Any]] = contracts["sources"]

        self.bronze = BronzeStore(self.storage_dir / "bronze")
        self.quarantine = QuarantineStore(self.storage_dir / "quarantine")
        self.dlq = DeadLetterQueue(self.storage_dir / "dlq")

        self.silver = SilverStore(
            self.storage_dir / "silver",
            self.schemas_dir / "silver_schema.sql",
        )

        self.olap = OLAPWarehouse(
            self.storage_dir / "olap",
            self.schemas_dir / "olap_schema.sql",
        )

        self.oltp = OLTPOperationalStore(
            self.storage_dir / "oltp",
            self.schemas_dir / "oltp_schema.sql",
        )

        self.vector_store = VectorDocumentStore(
            self.storage_dir / "vector_store"
        )

    def _load_source_file(
        self,
        path: Path,
        fmt: str,
    ) -> List[Dict[str, Any]]:

        if not path.exists():
            raise PermanentIngestionError(
                f"Missing source file: {path.name}"
            )

        if fmt == "JSON":
            try:
                data = json.loads(
                    path.read_text(encoding="utf-8")
                )
            except json.JSONDecodeError as exc:
                raise PermanentIngestionError(
                    f"Corrupted JSON in {path.name}: {exc}"
                ) from exc

            if not isinstance(data, list):
                raise PermanentIngestionError(
                    f"Expected JSON array in {path.name}"
                )

            return data

        if fmt == "CSV":
            df = pd.read_csv(path, keep_default_na=True)
            return json.loads(df.to_json(orient="records"))

        if fmt == "TXT":
            docs: List[Dict[str, Any]] = []
            current_meta: Optional[Dict[str, str]] = None
            body_lines: List[str] = []

            for line in path.read_text(encoding="utf-8").splitlines():
                match = TXT_HEADER_RE.match(line.strip())

                if match:
                    if current_meta is not None:
                        current_meta["raw_content"] = (
                            "\n".join(body_lines).strip()
                        )
                        docs.append(current_meta)

                    current_meta = {
                        key: value.strip()
                        for key, value in match.groupdict().items()
                    }

                    current_meta["record_id"] = current_meta["doc_id"]
                    body_lines = []

                elif current_meta is not None:
                    body_lines.append(line)

            if current_meta is not None:
                current_meta["raw_content"] = (
                    "\n".join(body_lines).strip()
                )
                docs.append(current_meta)

            if not docs:
                raise PermanentIngestionError(
                    f"No valid document blocks found in {path.name}"
                )

            return docs

        raise PermanentIngestionError(
            f"Unsupported format {fmt} for {path.name}"
        )

    def run(
        self,
        dataset_version: str = "v2.0.0",
        validation_gate: Optional[ValidationGate] = None,
        allow_passthrough_demo: bool = False,
        simulate_transient_retry: bool = True,
        include_corrupt_feed_demo: bool = True,
    ) -> Dict[str, Any]:

        if validation_gate is None and not allow_passthrough_demo:
            raise ValueError(
                "Member 3 validation_gate is required for pipeline integration. "
                "Pass allow_passthrough_demo=True only for standalone demo runs."
            )

        run_id = f"RUN-{uuid.uuid4().hex[:8]}"

        audit = StructuredAuditLogger(
            self.logs_dir / "ingestion_audit.jsonl",
            run_id,
            dataset_version,
        )

        retry_policy = RetryPolicy(
            max_attempts=3,
            base_delay_seconds=0.05,
            backoff_multiplier=2.0,
        )

        audit.log(
            "PIPELINE",
            "RUN_STARTED",
            "INFO",
            details={"dataset_version": dataset_version},
        )

        transient_state = {"triggered": False}

        all_bronze: List[BronzeRecord] = []
        dlq_counts: Dict[str, int] = {}

        registered_sources_ingested = 0
        registered_sources_failed = 0

        # Stage 1: Raw Ingestion of DS01..DS27 (+ corrupt sample)
        # with Retry + DLQ -> Bronze

        items_to_ingest = list(self.source_registry.items())

        if (
            include_corrupt_feed_demo
            and (self.raw_dir / "corrupt_feed_sample.json").exists()
        ):
            items_to_ingest.append(
                (
                    "DLQ_SAMPLE",
                    {
                        "name": "Corrupt feed sample",
                        "format": "JSON",
                        "owner": "External",
                        "ingestion_mode": "ON_DEMAND",
                        "sensitivity": "INTERNAL_OPERATIONAL",
                        "filename": "corrupt_feed_sample.json",
                    },
                )
            )

        for source_id, meta in items_to_ingest:

            feed_path = self.raw_dir / meta["filename"]

            rel_source_ref = (
                feed_path.relative_to(self.project_root).as_posix()
            )

            fmt = meta["format"]

            def _read_op(
                sid: str = source_id,
                fp: Path = feed_path,
                f: str = fmt,
            ) -> List[Dict[str, Any]]:

                if (
                    simulate_transient_retry
                    and sid == "DS20"
                    and not transient_state["triggered"]
                ):
                    transient_state["triggered"] = True
                    raise TransientIngestionError(
                        "Simulated DS20 Calendar HTTP 503 temporary timeout"
                    )

                return self._load_source_file(fp, f)

            try:
                records, attempts = execute_with_retry(
                    fn=_read_op,
                    policy=retry_policy,
                    audit_logger=audit,
                    stage="INGEST_TO_BRONZE",
                    source_type=source_id,
                )

                bronze_recs = self.bronze.write_records(
                    records=records,
                    source_id=source_id,
                    source_meta=meta,
                    source_uri=rel_source_ref,
                    dataset_version=dataset_version,
                    run_id=run_id,
                    attempt_count=attempts,
                )

                all_bronze.extend(bronze_recs)

                if source_id in self.source_registry:
                    registered_sources_ingested += 1

                audit.log(
                    stage="BRONZE_WRITE",
                    event_type="FEED_PERSISTED",
                    status="SUCCESS",
                    source_type=source_id,
                    attempt=attempts,
                    details={
                        "record_count": len(bronze_recs),
                        "format": fmt,
                        "mode": meta["ingestion_mode"],
                        "source_ref": rel_source_ref,
                    },
                )

            except Exception as exc:

                if source_id in self.source_registry:
                    registered_sources_failed += 1

                # Privacy protection:
                # Do not read or copy raw feed content into the DLQ.

                self.dlq.push(
                    run_id=run_id,
                    dataset_version=dataset_version,
                    source_type=source_id,
                    source_uri=rel_source_ref,
                    error_type=type(exc).__name__,
                    error_message="Ingestion operation failed.",
                    attempts=(
                        retry_policy.max_attempts
                        if isinstance(exc, TransientIngestionError)
                        else 1
                    ),
                )

                dlq_counts[source_id] = (
                    dlq_counts.get(source_id, 0) + 1
                )

                # Record safe diagnostic metadata only.
                audit.log(
                    stage="DLQ_ROUTING",
                    event_type="ROUTED_TO_DLQ",
                    status="QUARANTINED_DLQ",
                    source_type=source_id,
                    details={
                        "error_type": type(exc).__name__,
                        "source_ref": rel_source_ref,
                    },
                )

        # Stage 2: Member 3 External Validation Gate Hook
        # -> Privacy-Safe Quarantine vs. Silver

        # Build validation context from successfully ingested Bronze records.
        # Keep catalogue availability separate from its contents so the gate
        # can distinguish "catalogue unavailable" from "module not found".
        active_jd_versions = {
            (rec.payload.get("jd_id"), rec.payload.get("jd_version"))
            for rec in all_bronze
            if (
                rec.source_id == "DS03"
                and isinstance(rec.payload, dict)
                and rec.payload.get("is_active", True)
                and rec.payload.get("jd_id")
                and rec.payload.get("jd_version")
            )
        }

        module_catalogue_available = any(
            rec.source_id == "DS13" for rec in all_bronze
        )
        module_ids = {
            rec.payload.get("module_id")
            for rec in all_bronze
            if (
                rec.source_id == "DS13"
                and isinstance(rec.payload, dict)
                and rec.payload.get("module_id")
            )
        }

        # Entity-level quarantine propagation based on invalid critical DS01 profiles.
        # The rule is derived from profile content, never from a fixture employee ID.
        critical_profile_fields = (
            "employee_id", "display_name", "scenario_type", "current_role",
            "target_role", "existing_skills", "department", "shift_pattern",
            "event_timestamp",
        )
        quarantined_employee_ids = set()
        for profile in all_bronze:
            if profile.source_id != "DS01" or not isinstance(profile.payload, dict):
                continue
            payload = profile.payload
            employee_id = payload.get("employee_id") or profile.employee_id
            missing_critical = any(
                payload.get(field) is None
                or (isinstance(payload.get(field), str) and not payload.get(field).strip())
                for field in critical_profile_fields
            )
            hours = payload.get("weekly_learning_hours")
            invalid_hours = isinstance(hours, bool)
            try:
                numeric_hours = float(hours)
                invalid_hours = invalid_hours or not math.isfinite(numeric_hours) or not 0 <= numeric_hours <= 168
            except (TypeError, ValueError, OverflowError):
                invalid_hours = True
            if employee_id and (missing_critical or invalid_hours):
                quarantined_employee_ids.add(str(employee_id))

        rubric_id_counts: Dict[str, int] = {}
        for rec in all_bronze:
            if rec.source_id != "DS15" or not isinstance(rec.payload, dict):
                continue
            rubric_id = rec.payload.get("rubric_id")
            if rubric_id:
                rubric_id_counts[rubric_id] = (
                    rubric_id_counts.get(rubric_id, 0) + 1
                )

        gate: ValidationGate = (
            validation_gate
            if validation_gate is not None
            else PassThroughGate()
        )

        if validation_gate is None:
            audit.log(
                stage="QUALITY_GATE",
                event_type="PASSTHROUGH_DEMO_MODE",
                status="WARNING",
                details={
                    "note": (
                        "Explicit allow_passthrough_demo=True enabled; "
                        "do not use in production integration"
                    )
                },
            )

        validated_pairs: List[
            Tuple[BronzeRecord, ValidationDecision]
        ] = []

        stats_by_sid: Dict[str, Dict[str, Any]] = {}

        for rec in all_bronze:

            st_stats = stats_by_sid.setdefault(
                rec.source_id,
                {
                    "source_id": rec.source_id,
                    "received": 0,
                    "passed": 0,
                    "warned": 0,
                    "quarantined": 0,
                    "dlq": 0,
                },
            )
            st_stats["received"] += 1
            decision = gate.validate_and_scrub(
                rec,
                context={
                    "active_jd_versions": active_jd_versions,
                    "module_ids": module_ids,
                    "module_catalogue_available": module_catalogue_available,
                    "rubric_id_counts": rubric_id_counts,
                    "quarantined_employee_ids": quarantined_employee_ids,
                },
            )

            validated_pairs.append((rec, decision))

            if decision.status == "PASS":
                st_stats["passed"] += 1

            elif decision.status == "WARN":
                st_stats["warned"] += 1

            elif decision.status == "QUARANTINE":

                st_stats["quarantined"] += 1

                self.quarantine.write(rec, decision)

                audit.log(
                    stage="QUALITY_GATE",
                    event_type="RECORD_QUARANTINED",
                    status="QUARANTINE",
                    source_type=rec.source_id,
                    record_id=rec.bronze_record_id,
                    details={
                        "violations": decision.violations,
                        "pii_masked": decision.pii_masked_fields,
                    },
                )

        for sid, cnt in dlq_counts.items():

            stats_by_sid.setdefault(
                sid,
                {
                    "source_id": sid,
                    "received": cnt,
                    "passed": 0,
                    "warned": 0,
                    "quarantined": 0,
                    "dlq": cnt,
                },
            )

        # Stage 3: Silver Layer
        # (Pandas + Parquet) + Unstructured Reconciliation

        manifest_hash = hashlib.sha256(
            json.dumps(
                [r.payload_hash_sha256 for r in all_bronze],
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()

        silver_counts = self.silver.load_validated_batch(
            validated_items=validated_pairs,
            dataset_version=dataset_version,
            run_id=run_id,
            manifest_hash=manifest_hash,
        )

        audit.log(
            "SILVER_LOAD",
            "SILVER_COMMITTED",
            "SUCCESS",
            details=silver_counts,
        )

        # Stage 4: OLAP Analytical Warehouse (DuckDB)

        quality_rows = list(stats_by_sid.values())

        olap_counts = self.olap.build_from_silver(
            silver=self.silver,
            dataset_version=dataset_version,
            run_id=run_id,
            quality_stats=quality_rows,
        )

        audit.log(
            "OLAP_BUILD",
            "OLAP_COMMITTED",
            "SUCCESS",
            details=olap_counts,
        )

        # Stage 5: Vector / Document Store Indexing (ChromaDB)

        vector_count = self.vector_store.build_index_from_silver(
            self.silver,
            dataset_version,
        )

        audit.log(
            "VECTOR_INDEX",
            "VECTOR_INDEX_BUILT",
            "SUCCESS",
            details={"indexed_chunks": vector_count},
        )

        # Stage 6: Verify OLTP Operational Store Schema Ready (SQLite WAL)

        oltp_tables = self.oltp.list_tables()

        audit.log(
            "OLTP_INIT",
            "OLTP_SCHEMA_READY",
            "SUCCESS",
            details={"tables": oltp_tables},
        )

        summary = {
            "run_id": run_id,
            "dataset_version": dataset_version,
            "completed_at": utc_now_iso(),
            "sources_registered_count": len(self.source_registry),
            "sources_ingested_count": registered_sources_ingested,
            "sources_failed_count": registered_sources_failed,
            "bronze_total_records": len(all_bronze),
            "dlq_events_count": sum(dlq_counts.values()),
            "quarantined_records_count": sum(
                s["quarantined"] for s in quality_rows
            ),
            "silver_loaded_counts": silver_counts,
            "olap_loaded_counts": olap_counts,
            "vector_indexed_chunks": vector_count,
            "oltp_tables_ready": oltp_tables,
        }

        (self.logs_dir / "latest_run_summary.json").write_text(
            json.dumps(summary, indent=2),
            encoding="utf-8",
        )

        audit.log(
            "PIPELINE",
            "RUN_COMPLETED",
            "SUCCESS",
            details={
                "summary_file": "logs/latest_run_summary.json"
            },
        )

        return summary


if __name__ == "__main__":

    root = Path(__file__).resolve().parents[2]

    pipeline = Member2IngestionPipeline(root)

    result = pipeline.run(
        dataset_version="v2.0.0",
        allow_passthrough_demo=True,
    )
