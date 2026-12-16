"""
Demonstration Script for Member 2 (Data Ingestion & Storage - DS01..DS27).

Demonstrates strictly Member 2's responsibilities:
  1. Multi-source ingestion of DS01..DS27 (CSV, JSON, TXT) with retry recovery & DLQ
  2. Bronze layer persistence (JSONL + CSV) with Section 7 provenance
  3. Quarantine routing for EMP104 via minimal test stub simulating Member 3's gate
  4. Silver layer (Pandas + Parquet) + Week-1 Unsaid & PoC Reconciliation (EMP101, EMP103)
  5. DuckDB OLAP queries, ChromaDB semantic retrieval, and SQLite OLTP schema readiness
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, Optional

from src.composition import build_secured_application
from src.quality_governance.secure_access import Identity
from src.storage.validation_contract import BronzeRecord, ValidationDecision


class _Member3GateTestStub:
    """Minimal demo stub simulating Member 3's external gate rejecting malformed EMP104."""

    def validate_and_scrub(
        self,
        record: BronzeRecord,
        context: Optional[Dict[str, Any]] = None,
    ) -> ValidationDecision:
        if record.employee_id == "EMP104":
            return ValidationDecision(
                bronze_record_id=record.bronze_record_id,
                status="QUARANTINE",
                scrubbed_payload=copy.deepcopy(record.payload),
                violations=["SIMULATED_M3_GATE_REJECTION_FOR_EMP104"],
                gate_version="demo-stub-v2",
            )
        return ValidationDecision(
            bronze_record_id=record.bronze_record_id,
            status="PASS",
            scrubbed_payload=copy.deepcopy(record.payload),
            gate_version="demo-stub-v2",
        )


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    app = build_secured_application(root, gate=_Member3GateTestStub())
    pipeline = app.pipeline
    reader = Identity("ADMIN", "DEMO-ADMIN")  # prototype identity; production binds this to a verified token
    summary = app.run(dataset_version="v2.0.0")

    print("=" * 74)
    print("MEMBER 2 - DATA INGESTION & STORAGE DEMO (DS01..DS27 | EMP101..EMP104)")
    print("=" * 74)
    print(f"Run ID            : {summary['run_id']}")
    print(f"Dataset Version   : {summary['dataset_version']}")
    print(f"Sources Ingested  : {summary['sources_ingested_count']} (DS01..DS27)")
    print(f"Bronze Records    : {summary['bronze_total_records']}")
    print(f"Quarantined       : {summary['quarantined_records_count']} (EMP104)")
    print(f"DLQ Events        : {summary['dlq_events_count']}")
    print(f"Vector Chunks     : {summary['vector_indexed_chunks']}")
    print(f"OLTP Tables Ready : {summary['oltp_tables_ready']}")

    audit_lines = (root / "logs" / "ingestion_audit.jsonl").read_text(encoding="utf-8").splitlines()
    run_events = [json.loads(l) for l in audit_lines if json.loads(l)["run_id"] == summary["run_id"]]
    retry_or_dlq = [
        e for e in run_events
        if e["event_type"] in ("TRANSIENT_FAILURE", "RETRY_SUCCEEDED", "ROUTED_TO_DLQ", "RECORD_QUARANTINED")
    ]
    print("\n--- Retry, DLQ & Quarantine Audit Events (Sample) ---")
    for ev in retry_or_dlq[:8]:
        print(f"  [{ev['stage']}] {ev['event_type']} ({ev['source_type']}) -> {ev['status']} | {ev['details']}")

    print("\n--- Silver Parquet: Employee Scenarios Loaded (Pass) [via SecureDataAccessService] ---")
    for emp in app.access.list_profiles(reader):
        print(
            f"  {emp['employee_id']} | {emp['scenario_type']} | "
            f"{emp['current_role']} -> {emp['target_role']} | "
            f"hrs={emp['weekly_learning_hours']} | existing={emp['existing_skills_json']}"
        )

    print("\n--- Silver Parquet: Week-1 Unsaid & PoC Reconciliations [via SecureDataAccessService] ---")
    for eid in ("EMP101", "EMP103"):
        for rec in app.access.get_reconciliations(reader, eid):
            print(
                f"  {eid} | {rec['source_id']} ({rec['source_doc_type']}) -> "
                f"{rec['reconciliation_status']} | ref={rec['formal_reference_id']} | skills={rec['inferred_skills_json']}"
            )

    print("\n--- DuckDB OLAP: Shift Fairness Parity Cohort Summary [authorised aggregate] ---")
    for row in app.access.get_cohort_fairness(reader):
        print(f"  {row}")

    print("\n--- ChromaDB Vector Search ('LangChain GCP Vertex AI PoC', scoped to EMP103) ---")
    for hit in app.access.search_documents(reader, "LangChain GCP Vertex AI PoC", employee_id="EMP103", top_k=3):
        print(f"  score={hit['score']:.4f} | [{hit['source_id']} / {hit['doc_type']}] {hit['title']}")


if __name__ == "__main__":
    main()
