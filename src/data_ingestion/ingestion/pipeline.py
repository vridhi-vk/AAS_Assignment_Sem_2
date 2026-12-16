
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
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from src.data_governance.audit import GovernanceAuditLogger, safe_ref
from src.data_governance.context import build_validation_context, completeness_inputs
from src.data_governance.feedback_conflicts import write_review_queue
from src.data_governance.lifecycle import ErasureLedger
from src.data_governance.read_boundary import enforce_read_boundary as seal_read_boundary
from src.data_governance.source_completeness import (
    evaluate_source_completeness,
    load_source_expectations,
)
from src.data_governance.versioning import RubricRegistry, assess_assessment_traceability
from src.data_ingestion.storage.bronze_store import BronzeStore
from src.data_ingestion.storage.olap_store import OLAPWarehouse
from src.data_ingestion.storage.oltp_store import OLTPOperationalStore
from src.data_ingestion.storage.silver_store import SilverStore
from src.data_ingestion.storage.validation_contract import (
    BronzeRecord,
    PassThroughGate,
    QuarantineStore,
    ValidationDecision,
    ValidationGate,
)
from src.data_ingestion.storage.vector_store import VectorDocumentStore
from src.data_ingestion.utils.audit_logger import StructuredAuditLogger, utc_now_iso
from src.data_ingestion.utils.retry_handler import (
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

    def __init__(self, project_root: Path, enforce_read_boundary: bool = False) -> None:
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

        # Member 3 governance inputs (all optional files; safe defaults are documented).
        rubric_registry_path = self.schemas_dir / "rubric_registry.json"
        self.rubric_registry: Optional[RubricRegistry] = (
            RubricRegistry.from_file(rubric_registry_path) if rubric_registry_path.exists() else None
        )
        self.source_expectations = load_source_expectations(
            self.schemas_dir / "source_expectations.json"
        )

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

        self.erasure_ledger = ErasureLedger(self.storage_dir / "governance" / "erasure_ledger.jsonl")

        if enforce_read_boundary:
            # Seal direct store reads: application reads must go through SecureDataAccessService.
            seal_read_boundary(
                silver=self.silver, olap=self.olap, vector=self.vector_store, oltp=self.oltp,
                audit=GovernanceAuditLogger(self.logs_dir / "member3_access_audit.jsonl", "member3-rbac"),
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

    def build_validation_context(
        self,
        records: List[BronzeRecord],
        source_completeness: Optional[Dict[str, Any]] = None,
        as_of: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Batch context for Member 3's gate (shared with the quarantine-recovery service)."""
        if source_completeness is None:
            counts, latest = completeness_inputs(records)
            source_completeness = evaluate_source_completeness(
                self.source_expectations,
                registered_sources=self.source_registry.keys(),
                received_counts=counts,
                latest_event_timestamps=latest,
                as_of=as_of,
            )
        return build_validation_context(
            records,
            rubric_registry=self.rubric_registry,
            rubric_registry_required=True,
            source_completeness=source_completeness,
            as_of=as_of.date() if as_of is not None else None,
        )

    def run(
        self,
        dataset_version: str = "v2.0.0",
        validation_gate: Optional[ValidationGate] = None,
        allow_passthrough_demo: bool = False,
        simulate_transient_retry: bool = True,
        include_corrupt_feed_demo: bool = True,
        as_of: Optional[datetime] = None,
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
        erased_refs = self.erasure_ledger.erased_refs()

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

                # Erasure must stick: records of employees erased via the governance ledger are not re-created.
                if erased_refs:
                    kept = [
                        r for r in records
                        if not (isinstance(r, dict) and r.get("employee_id")
                                and safe_ref(r["employee_id"]) in erased_refs)
                    ]
                    if len(kept) != len(records):
                        audit.log(
                            stage="ERASURE_SUPPRESSION",
                            event_type="ERASED_SUBJECT_RECORDS_SUPPRESSED",
                            status="SUPPRESSED",
                            source_type=source_id,
                            details={"suppressed_records": len(records) - len(kept)},
                        )
                        records = kept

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

        # Stage 1b: Member 3 source completeness & freshness (before any record is validated).
        # Failed feeds are those routed to the DLQ; they are never silently treated as empty data.
        counts, latest_events = completeness_inputs(all_bronze)
        completeness = evaluate_source_completeness(
            self.source_expectations,
            registered_sources=self.source_registry.keys(),
            received_counts=counts,
            failed_sources=[sid for sid in dlq_counts if sid in self.source_registry],
            latest_event_timestamps=latest_events,
            as_of=as_of,
        )
        for sid, item in completeness["sources"].items():
            audit.log(
                stage="SOURCE_COMPLETENESS",
                event_type="SOURCE_FEED_ASSESSED",
                status=item["status"],
                source_type=sid,
                details={
                    "required": item["required"],
                    "cadence": item["cadence"],
                    "received_records": item["received_records"],
                    "age_days": item["age_days"],
                    "action_required": item["action_required"],
                },
            )
        audit.log(
            stage="SOURCE_COMPLETENESS",
            event_type="SOURCE_COMPLETENESS_SUMMARY",
            status=completeness["overall_status"],
            details={
                "downstream_ready": completeness["downstream_ready"],
                "blocking_sources": completeness["blocking_sources"],
                "degraded_sources": completeness["degraded_sources"],
            },
        )

        # Stage 2: Member 3 External Validation Gate Hook
        # -> Privacy-Safe Quarantine vs. Silver
        # The batch context (JD/rubric registries, duplicates, conflicts, completeness) is built by
        # Member 3's shared builder so recovery revalidates under identical rules.
        validation_context = self.build_validation_context(
            all_bronze, source_completeness=completeness, as_of=as_of
        )
        review_items = write_review_queue(
            self.logs_dir / "human_review_queue.jsonl",
            validation_context["feedback_conflicts"],
            run_id,
            dataset_version,
        )
        if review_items:
            audit.log(
                stage="QUALITY_GATE",
                event_type="HUMAN_REVIEW_QUEUED",
                status="REVIEW_REQUIRED",
                details={"review_items": review_items, "queue": "logs/human_review_queue.jsonl"},
            )

        # DS17 has no rubric id/version: report honestly how many assessments are traceable (no data is altered).
        rubric_traceability = assess_assessment_traceability(
            (r.payload for r in all_bronze if r.source_id == "DS17" and isinstance(r.payload, dict)),
            self.rubric_registry,
        )
        audit.log(
            stage="QUALITY_GATE",
            event_type="RUBRIC_TRACEABILITY_ASSESSED",
            status="INFO",
            source_type="DS17",
            details=rubric_traceability,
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
            decision = gate.validate_and_scrub(rec, context=validation_context)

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
            as_of=as_of,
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
            "source_completeness": {
                "overall_status": completeness["overall_status"],
                "downstream_ready": completeness["downstream_ready"],
                "blocking_sources": completeness["blocking_sources"],
                "degraded_sources": completeness["degraded_sources"],
                "sources": {
                    sid: {"status": item["status"], "required": item["required"],
                          "received_records": item["received_records"]}
                    for sid, item in completeness["sources"].items()
                },
            },
            "human_review_items_count": review_items,
            "rubric_traceability": rubric_traceability,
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

    root = Path(__file__).resolve().parents[3]

    pipeline = Member2IngestionPipeline(root)

    result = pipeline.run(
        dataset_version="v2.0.0",
        allow_passthrough_demo=True,
    )
