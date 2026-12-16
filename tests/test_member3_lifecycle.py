"""DPDP prototype lifecycle: configurable retention and authorised erasure, dry-run first (hardening item 2)."""
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from src.data_governance.audit import safe_ref
from src.data_governance.lifecycle import DataLifecycleService, load_retention_policy
from src.data_governance.read_boundary import trusted_access
from src.data_governance.secure_access import AccessDenied, Identity

from tests.conftest import run_pipeline
from tests.test_member3_read_boundary import PLAN

ADMIN = Identity("ADMIN", "ADM-1")
JUSTIFICATION = "Data-principal erasure request verified by HR; contact hr-desk@example.com"


@pytest.fixture
def lifecycle(fresh_run):
    pipeline = fresh_run["pipeline"]
    pipeline.oltp.save_plan(**PLAN)  # a plan for EMP101 so OLTP erasure is exercised
    return DataLifecycleService.for_pipeline(pipeline), fresh_run


def snapshot(root: Path) -> dict:
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file() and "chroma" not in str(p) and not p.suffix == ".duckdb"
            and p.suffix not in {".db", ".sqlite3", ".wal"} and "oltp" not in str(p) and "olap" not in str(p)}


def text_corpus(root: Path) -> str:
    """Every readable artefact the pipeline produced (JSON/CSV/log text + parquet contents), excluding raw feeds."""
    chunks = []
    for folder in ("storage", "logs"):
        for path in (root / folder).rglob("*"):
            if not path.is_file():
                continue
            if path.suffix == ".parquet":
                chunks.append(pd.read_parquet(path).to_json(orient="records"))
            elif path.suffix in {".jsonl", ".json", ".csv", ".txt"}:
                chunks.append(path.read_text(encoding="utf-8"))
    return "\n".join(chunks)


# ------------------------------------------------------------------ retention
def test_retention_policy_is_configurable_and_has_safe_defaults(tmp_path):
    assert load_retention_policy(None)["BRONZE_RAW"] == 730
    custom = tmp_path / "policy.json"
    custom.write_text(json.dumps({"retention_days": {"BRONZE_RAW": 30}}))
    policy = load_retention_policy(custom)
    assert policy["BRONZE_RAW"] == 30 and policy["QUARANTINE_METADATA"] == 180  # unspecified keys keep defaults
    repo_policy = load_retention_policy(Path(__file__).resolve().parents[1] / "schemas" / "governance_policy.json")
    assert set(repo_policy) == {"QUARANTINE_METADATA", "AUDIT_AND_REVIEW_LOGS", "RECOVERY_CORRECTIONS", "BRONZE_RAW",
                                "FEATURE_STORE_SNAPSHOTS"}


def test_retention_dry_run_reports_but_changes_nothing_then_apply_expires(lifecycle):
    service, run = lifecycle
    root = run["root"]
    far_future = datetime.now(timezone.utc) + timedelta(days=900)
    before = snapshot(root)
    dry = service.apply_retention(ADMIN, now=far_future)  # dry_run defaults to True
    assert dry["dry_run"] is True
    assert dry["QUARANTINE_METADATA"]["expired"] == 5 and dry["BRONZE_RAW"]["expired_runs"] == 1
    assert dry["AUDIT_AND_REVIEW_LOGS"]["expired"] > 0
    after = snapshot(root)
    after.pop(str(root / "logs" / "member3_lifecycle_audit.jsonl"), None)
    before.pop(str(root / "logs" / "member3_lifecycle_audit.jsonl"), None)
    assert after == before  # nothing deleted or rewritten by a dry run

    applied = service.apply_retention(ADMIN, now=far_future, dry_run=False,
                                      protected_run_ids=[run["summary"]["run_id"]])
    assert applied["BRONZE_RAW"] == {"expired_runs": 0, "retained_runs": 1, "protected_runs_skipped": 1}
    assert applied["QUARANTINE_METADATA"]["expired"] == 5
    assert run["pipeline"].quarantine.read_all() == []  # quarantine metadata purged
    assert any((root / "storage" / "bronze").rglob("records.jsonl"))  # protected (current) run kept

    final = service.apply_retention(ADMIN, now=far_future, dry_run=False)
    assert final["BRONZE_RAW"]["expired_runs"] == 1
    assert not list((root / "storage" / "bronze").rglob("records.jsonl"))
    assert not (root / "storage" / "bronze" / "bronze_manifest.jsonl").read_text().strip()


def test_recent_data_is_retained(lifecycle):
    service, run = lifecycle
    report = service.apply_retention(ADMIN, dry_run=False)  # "now": nothing is older than the policy
    assert report["QUARANTINE_METADATA"]["expired"] == 0 and report["BRONZE_RAW"]["expired_runs"] == 0
    assert report["RECOVERY_CORRECTIONS"]["expired"] == 0 and len(run["pipeline"].quarantine.read_all()) == 5


def test_retention_and_erasure_require_admin_and_denials_are_audited(lifecycle):
    service, run = lifecycle
    for who in (Identity("MANAGER", "MGR-501"), Identity("LD_PARTNER", "LD-1"), Identity("EMPLOYEE", "EMP101"), None):
        with pytest.raises(AccessDenied):
            service.apply_retention(who, dry_run=False)
        with pytest.raises(AccessDenied):
            service.erase_employee(who, "EMP101", JUSTIFICATION, dry_run=False)
    assert "EMP101" in set(run["pipeline"].silver.get_dataframe("employees")["employee_id"])
    denied = [e for e in service.audit.read_events() if e["event_type"] == "LIFECYCLE_ACCESS_DENIED"]
    assert len(denied) == 8


def test_retention_audit_evidence_holds_counts_only(lifecycle):
    service, _run = lifecycle
    service.apply_retention(ADMIN, now=datetime.now(timezone.utc) + timedelta(days=900))
    event = [e for e in service.audit.read_events() if e["event_type"] == "RETENTION_RUN"][0]
    assert event["status"] == "DRY_RUN" and event["details"]["QUARANTINE_METADATA"]["expired"] == 5
    assert "EMP10" not in json.dumps(event)


# ------------------------------------------------------------------ erasure
def test_erasure_dry_run_reports_scope_without_changing_anything(lifecycle):
    service, run = lifecycle
    before = snapshot(run["root"])
    report = service.erase_employee(ADMIN, "EMP101", JUSTIFICATION)  # dry-run default
    assert report["dry_run"] is True and report["employee_ref"] == safe_ref("EMP101")
    stores = report["stores"]
    assert stores["silver"]["employees"] == 1 and stores["olap"] and stores["oltp"]["active_learning_plans"] == 1
    assert stores["vector"]["documents"] >= 1 and stores["bronze"]["records_tombstoned"] >= 5
    assert not service.ledger.is_erased("EMP101")
    after = snapshot(run["root"])
    for volatile in (run["root"] / "logs" / "member3_lifecycle_audit.jsonl",):
        before.pop(str(volatile), None), after.pop(str(volatile), None)
    assert after == before
    assert "EMP101" in set(run["pipeline"].silver.get_dataframe("employees")["employee_id"])


def test_authorised_erasure_removes_the_employee_from_every_store(lifecycle):
    service, run = lifecycle
    pipeline, root = run["pipeline"], run["root"]
    other_before = pipeline.silver.get_dataframe("employees")
    other_before = set(other_before[other_before["employee_id"] != "EMP101"]["employee_id"])
    report = service.erase_employee(ADMIN, "EMP101", JUSTIFICATION, dry_run=False)
    assert report["dry_run"] is False and service.ledger.is_erased("EMP101")

    silver = pipeline.silver
    for table in ("employees", "feedback_records", "schedule_signals", "unstructured_documents",
                  "unsaid_and_poc_reconciliations", "record_lineage"):
        frame = silver.get_dataframe(table)
        assert "EMP101" not in set(frame["employee_id"].dropna()), table
    assert set(silver.get_dataframe("employees")["employee_id"]) == other_before  # others untouched
    assert pipeline.olap.query_df("SELECT COUNT(*) AS n FROM dim_employee WHERE employee_id = 'EMP101'")["n"][0] == 0
    assert pipeline.olap.query_df("SELECT COUNT(*) AS n FROM fact_competency_snapshots "
                                  "WHERE employee_id = 'EMP101'")["n"][0] == 0
    assert pipeline.oltp.get_plan_details("PLAN-EMP101") is None
    hits = pipeline.vector_store.search("onboarding transcript docker", top_k=20)
    assert all(h.employee_id != "EMP101" for h in hits)

    corpus = text_corpus(root)
    assert not re.search(r"(?<![A-Za-z0-9])EMP101(?![A-Za-z0-9])", corpus)
    for secret in ("Ananya", "Verma"):
        assert secret not in corpus
    assert safe_ref("EMP101") in corpus  # pseudonymous reference remains for audit linkage
    bronze_rows = [json.loads(line) for p in (root / "storage" / "bronze").rglob("records.jsonl")
                   for line in p.read_text().splitlines()]
    assert any(r["payload"].get("_erased") for r in bronze_rows)
    assert all(r["payload"].get("employee_id") != "EMP101" for r in bronze_rows)
    assert any(r["payload"].get("employee_id") == "EMP102" for r in bronze_rows)  # others intact


def test_erasure_evidence_is_privacy_safe_and_the_ledger_holds_only_hashes(lifecycle):
    service, run = lifecycle
    service.erase_employee(ADMIN, "EMP101", JUSTIFICATION, dry_run=False)
    evidence = (service.audit.path.read_text() + service.ledger.path.read_text())
    assert "EMP101" not in evidence and "Ananya" not in evidence and "hr-desk@example.com" not in evidence
    event = [e for e in service.audit.read_events() if e["event_type"] == "EMPLOYEE_ERASED"][0]
    assert event["record_ref"] == safe_ref("EMP101") and event["details"]["stores"]["silver"]["employees"] == 1
    entry = json.loads(service.ledger.path.read_text().splitlines()[0])
    assert set(entry) >= {"erasure_id", "employee_ref", "erased_at", "performed_by_ref", "stores"}


def test_quarantine_and_audit_counts_survive_erasure_with_pseudonymised_ids(lifecycle):
    service, run = lifecycle
    before = run["pipeline"].quarantine.read_all()
    assert sum(q["employee_id"] == "EMP104" for q in before) == 5
    service.erase_employee(ADMIN, "EMP104", JUSTIFICATION, dry_run=False)
    after = run["pipeline"].quarantine.read_all()
    assert len(after) == len(before)  # auditable counts preserved
    assert all("EMP104" not in json.dumps(q) for q in after)
    assert {q["employee_id"] for q in after} == {f"ERASED-{safe_ref('EMP104')}"}


def test_erased_employee_is_not_recreated_by_the_next_ingestion_run(lifecycle):
    service, run = lifecycle
    service.erase_employee(ADMIN, "EMP101", JUSTIFICATION, dry_run=False)
    second = run_pipeline(run["root"])  # source feeds still contain EMP101
    assert "EMP101" not in set(second["pipeline"].silver.get_dataframe("employees")["employee_id"])
    new_run = second["summary"]["run_id"]
    new_bronze = "".join(p.read_text() for p in (run["root"] / "storage" / "bronze").rglob("records.jsonl")
                         if f"run_id={new_run}" in p.as_posix())
    assert "EMP101" not in new_bronze and "EMP102" in new_bronze
    ingestion = [json.loads(line) for line in (run["root"] / "logs" / "ingestion_audit.jsonl").read_text().splitlines()]
    suppressed = [e for e in ingestion if e["event_type"] == "ERASED_SUBJECT_RECORDS_SUPPRESSED"]
    assert suppressed and all("EMP101" not in json.dumps(e) for e in suppressed)
    assert sum(e["details"]["suppressed_records"] for e in suppressed) >= 5


def test_erasure_requires_a_justification_and_an_employee_id(lifecycle):
    service, _run = lifecycle
    with pytest.raises(ValueError):
        service.erase_employee(ADMIN, "EMP101", "   ", dry_run=False)
    with pytest.raises(ValueError):
        service.erase_employee(ADMIN, "", JUSTIFICATION, dry_run=False)


def test_erasing_an_unknown_employee_is_a_safe_no_op(lifecycle):
    service, run = lifecycle
    report = service.erase_employee(ADMIN, "EMP999", JUSTIFICATION, dry_run=False)
    assert all(not v for v in report["stores"].values())
    assert len(run["pipeline"].silver.get_dataframe("employees")) == 5
