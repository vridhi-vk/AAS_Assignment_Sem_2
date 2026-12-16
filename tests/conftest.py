"""Shared fixtures for Member 3 tests (real Member 2 pipeline + real Member 3 gate)."""
from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.data_ingestion.ingestion.generate_synthetic_data import write_synthetic_dataset
from src.data_ingestion.ingestion.pipeline import Member2IngestionPipeline
from src.data_governance import Member3QualityGate
from src.data_ingestion.storage.validation_contract import BronzeRecord

REPO_ROOT = Path(__file__).resolve().parents[1]
AS_OF = datetime(2026, 12, 7, tzinfo=timezone.utc)


def make_bronze(source_id: str, payload: dict, idx: str = "1", employee_id=None) -> BronzeRecord:
    return BronzeRecord(
        bronze_record_id=f"BRZ-test-{source_id}-{payload.get('record_id', idx)}",
        record_id=str(payload.get("record_id") or payload.get("doc_id") or f"{source_id}-{idx}"),
        employee_id=employee_id or payload.get("employee_id"),
        source_id=source_id, source_type=source_id,
        original_source_ref=f"data/raw_sources/{source_id}",
        source_version=str(payload.get("source_version") or "v1"),
        source_owner="test", ingestion_mode="BATCH",
        event_timestamp=str(payload.get("event_timestamp") or "2026-12-01T00:00:00Z"),
        ingestion_timestamp="2026-12-01T00:01:00Z",
        sensitivity_classification="CONFIDENTIAL_HR", validation_status="PENDING",
        dataset_version="v2.0.0", ingestion_run_id="RUN-TEST", attempt_count=1,
        payload_hash_sha256="testhash", payload=payload,
    )


def build_project(base: Path) -> Path:
    project = base / "proj"
    shutil.copytree(REPO_ROOT / "schemas", project / "schemas")
    write_synthetic_dataset(project / "data" / "raw_sources")
    return project


def run_pipeline(project: Path, as_of: datetime = AS_OF, enforce_read_boundary: bool = False) -> dict:
    gate = Member3QualityGate(project / "logs" / "member3_quality_gate.jsonl")
    pipeline = Member2IngestionPipeline(project, enforce_read_boundary=enforce_read_boundary)
    summary = pipeline.run(dataset_version="v2.0.0", validation_gate=gate, as_of=as_of)
    return {"root": project, "pipeline": pipeline, "gate": gate, "summary": summary}


@pytest.fixture
def bronze():
    return make_bronze


@pytest.fixture(scope="module")
def shared_run(tmp_path_factory):
    """One full pipeline run shared by read-only tests in a module."""
    return run_pipeline(build_project(tmp_path_factory.mktemp("m3_shared")))


@pytest.fixture
def fresh_run(tmp_path):
    """Isolated pipeline run for tests that mutate Silver/quarantine state."""
    return run_pipeline(build_project(tmp_path))
