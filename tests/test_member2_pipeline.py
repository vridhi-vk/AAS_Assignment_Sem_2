"""
Automated Unit & Integration Tests for Member 2 (DS01..DS27 & EMP101..EMP104).
Run with: python -m unittest discover -s tests -v
"""

from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from src.data_ingestion.ingestion.generate_synthetic_data import write_synthetic_dataset
from src.data_ingestion.ingestion.pipeline import Member2IngestionPipeline
from src.data_ingestion.storage.validation_contract import BronzeRecord, ValidationDecision
from src.data_ingestion.utils.audit_logger import StructuredAuditLogger
from src.data_ingestion.utils.retry_handler import RetryPolicy, TransientIngestionError, execute_with_retry


class MockExternalMember3Gate:
    """Test mock simulating Member 3's external validation gate rejecting malformed EMP104."""

    def validate_and_scrub(self, record: BronzeRecord, context=None) -> ValidationDecision:
        if record.employee_id == "EMP104":
            return ValidationDecision(
                bronze_record_id=record.bronze_record_id,
                status="QUARANTINE",
                scrubbed_payload=copy.deepcopy(record.payload),
                violations=["MOCK_M3_QUARANTINE_EMP104"],
                pii_masked_fields=["raw_content"] if record.source_id == "DS02" else [],
                gate_version="mock-m3-v2",
            )
        return ValidationDecision(
            bronze_record_id=record.bronze_record_id,
            status="PASS",
            scrubbed_payload=copy.deepcopy(record.payload),
            gate_version="mock-m3-v2",
        )


class TestMember2Pipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="m2_test_"))
        self.project_root = self.tmp_dir / "proj"
        schemas_src = Path(__file__).resolve().parents[1] / "schemas"
        shutil.copytree(schemas_src, self.project_root / "schemas")
        write_synthetic_dataset(self.project_root / "data" / "raw_sources")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_retry_exponential_backoff_recovery(self) -> None:
        audit = StructuredAuditLogger(self.project_root / "logs" / "retry_test.jsonl", "RUN-T1", "v2.0.0")
        attempts_seen = {"count": 0}

        def flaky_op() -> str:
            attempts_seen["count"] += 1
            if attempts_seen["count"] < 3:
                raise TransientIngestionError("Temporary 503")
            return "OK"

        res, used = execute_with_retry(
            flaky_op,
            RetryPolicy(max_attempts=3, base_delay_seconds=0.01, backoff_multiplier=2.0),
            audit,
            stage="TEST",
            source_type="DS20",
        )
        self.assertEqual(res, "OK")
        self.assertEqual(used, 3)
        self.assertEqual([e["event_type"] for e in audit.events], ["TRANSIENT_FAILURE", "TRANSIENT_FAILURE", "RETRY_SUCCEEDED"])

    def test_pipeline_requires_validation_gate_by_default(self) -> None:
        pipeline = Member2IngestionPipeline(self.project_root)
        with self.assertRaises(ValueError):
            pipeline.run(dataset_version="v2.0.0")

    def test_bronze_immutability_and_manifest_consistency(self) -> None:
        pipeline = Member2IngestionPipeline(self.project_root)
        gate = MockExternalMember3Gate()
        run1 = pipeline.run(dataset_version="v2.0.0", validation_gate=gate)
        run2 = pipeline.run(dataset_version="v2.0.0", validation_gate=gate)

        self.assertNotEqual(run1["run_id"], run2["run_id"])
        run1_dir = self.project_root / "storage" / "bronze" / "dataset_version=v2.0.0" / f"run_id={run1['run_id']}"
        run2_dir = self.project_root / "storage" / "bronze" / "dataset_version=v2.0.0" / f"run_id={run2['run_id']}"
        self.assertTrue(run1_dir.exists())
        self.assertTrue(run2_dir.exists())

        # Direct write to an existing (dataset_version, run_id, source_id) partition must fail
        with self.assertRaises(FileExistsError):
            pipeline.bronze.write_records(
                records=[{"record_id": "X"}],
                source_id="DS01",
                source_meta=pipeline.source_registry["DS01"],
                source_uri="data/raw_sources/DS01_employee_master_profile.csv",
                dataset_version="v2.0.0",
                run_id=run1["run_id"],
            )

        # Every manifest entry must point to an existing Bronze file
        manifest_lines = pipeline.bronze.manifest_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(manifest_lines), 54)  # 27 sources x 2 runs
        for line in manifest_lines:
            entry = json.loads(line)
            self.assertTrue((pipeline.bronze.bronze_root / entry["jsonl_file"]).exists())
            self.assertTrue((pipeline.bronze.bronze_root / entry["csv_file"]).exists())

    def test_end_to_end_ds01_ds27_privacy_and_storage_layers(self) -> None:
        pipeline = Member2IngestionPipeline(self.project_root)
        summary = pipeline.run(dataset_version="v2.0.0", validation_gate=MockExternalMember3Gate())
        run_id = summary["run_id"]

        # 1. Accurate source counts + DLQ + Quarantine
        self.assertEqual(summary["sources_registered_count"], 27)
        self.assertEqual(summary["sources_ingested_count"], 27)
        self.assertEqual(summary["sources_failed_count"], 0)
        self.assertEqual(summary["dlq_events_count"], 1)
        self.assertGreaterEqual(summary["quarantined_records_count"], 5)

        # 2. Bronze JSONL + CSV (run-partitioned), Silver Parquet, DuckDB OLAP, SQLite OLTP, ChromaDB exist
        bronze_ds01 = self.project_root / "storage" / "bronze" / "dataset_version=v2.0.0" / f"run_id={run_id}" / "source_id=DS01"
        self.assertTrue((bronze_ds01 / "records.jsonl").exists())
        self.assertTrue((bronze_ds01 / "records.csv").exists())
        self.assertTrue((self.project_root / "storage" / "silver" / "parquet" / "employees.parquet").exists())
        self.assertTrue((self.project_root / "storage" / "silver" / "parquet" / "unsaid_and_poc_reconciliations.parquet").exists())
        self.assertTrue((self.project_root / "storage" / "olap" / "olap_warehouse.duckdb").exists())
        self.assertTrue((self.project_root / "storage" / "oltp" / "oltp_operational.db").exists())
        self.assertTrue((self.project_root / "storage" / "vector_store" / "chroma_db" / "chroma.sqlite3").exists())

        # 3. Privacy-safe Quarantine: no raw_payload copy and no leaked PII strings
        quarantined = pipeline.quarantine.read_all(dataset_version="v2.0.0", run_id=run_id)
        self.assertEqual({q["employee_id"] for q in quarantined}, {"EMP104"})
        for q in quarantined:
            self.assertNotIn("raw_payload", q)
            self.assertIn("bronze_partition_ref", q)
            serialized = json.dumps(q)
            self.assertNotIn("4829 1940 7712", serialized)
            self.assertNotIn("ABCDE1234F", serialized)
            self.assertNotIn("vikram.personal@gmail.com", serialized)

        # 4. Portable relative provenance in Silver lineage
        lineage_df = pipeline.silver.get_dataframe("record_lineage")
        for ref in lineage_df["original_source_ref"]:
            self.assertTrue(str(ref).startswith("data/raw_sources/"))

        # 5. Week-1 Unsaid & PoC Reconciliations
        emp101_recon = pipeline.silver.get_employee_bundle("EMP101")["reconciliations"]
        self.assertIn("UNDOCUMENTED_UNSAID_GAP", {r["reconciliation_status"] for r in emp101_recon})
        emp103_recon = pipeline.silver.get_employee_bundle("EMP103")["reconciliations"]
        self.assertIn("WORKSTACK_DELTA", {r["reconciliation_status"] for r in emp103_recon})

        # 6. DuckDB OLAP point-in-time & fairness queries
        self.assertGreaterEqual(len(pipeline.olap.get_point_in_time_snapshots("2099-12-31T23:59:59Z")), 5)
        self.assertEqual(len(pipeline.olap.get_point_in_time_snapshots("2020-01-01T00:00:00Z")), 0)
        self.assertGreaterEqual(len(pipeline.olap.get_fairness_parity_by_shift()), 2)

        # 7. ChromaDB Vector search
        hits = pipeline.vector_store.search("LangChain GCP Vertex AI PoC", top_k=3, employee_id="EMP103")
        self.assertGreaterEqual(len(hits), 1)
        self.assertGreater(hits[0].score, 0.1)

        # 8. SQLite OLTP pure CRUD operations
        self.assertIn("active_learning_plans", pipeline.oltp.list_tables())
        pipeline.oltp.save_plan(
            plan={
                "plan_id": "PLAN-EMP101",
                "employee_id": "EMP101",
                "track": "ONBOARDING",
                "target_role_or_poc": "JD-AI-ENG@v2.0",
                "weekly_bandwidth_hours": 6.0,
                "total_estimated_hours": 16.0,
                "start_date": "2026-12-07",
                "target_end_date": "2026-12-28",
                "dataset_version": "v2.0.0",
            },
            module_items=[
                {
                    "plan_item_id": "ITEM-101-1",
                    "module_id": "MOD-GIT-101",
                    "sequence_order": 1,
                    "prerequisites": [],
                    "estimated_hours": 3.0,
                    "scheduled_start_date": "2026-12-07",
                    "scheduled_end_date": "2026-12-10",
                    "evaluation_checkpoint_date": "2026-12-11",
                }
            ],
            evaluation_criteria=[
                {
                    "eval_criteria_id": "EVAL-101-1",
                    "plan_item_id": "ITEM-101-1",
                    "rubric_id": "RUB-GIT-101",
                    "practical_task_spec": "Submit PR passing lint gate",
                    "pass_threshold": 80.0,
                    "designated_reviewer_role": "REPORTING_MANAGER",
                }
            ],
        )
        pipeline.oltp.update_plan_approval("PLAN-EMP101", "MGR-501")
        saved = pipeline.oltp.get_plan_details("PLAN-EMP101")
        self.assertIsNotNone(saved)
        self.assertEqual(saved["plan"]["status"], "APPROVED_ACTIVE")

    def test_accurate_source_count_when_one_source_missing(self) -> None:
        (self.project_root / "data" / "raw_sources" / "DS27_tech_guides_poc_docs.txt").unlink()
        pipeline = Member2IngestionPipeline(self.project_root)
        summary = pipeline.run(dataset_version="v2.0.0", validation_gate=MockExternalMember3Gate(), include_corrupt_feed_demo=False)
        self.assertEqual(summary["sources_registered_count"], 27)
        self.assertEqual(summary["sources_ingested_count"], 26)
        self.assertEqual(summary["sources_failed_count"], 1)
        self.assertEqual(summary["dlq_events_count"], 1)


if __name__ == "__main__":
    unittest.main()
