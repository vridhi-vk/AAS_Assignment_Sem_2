"""Quarantine recovery/reprocessing and retention (Phase 7, tests P-S) plus audit coverage (Phase 9)."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from src.quality_governance.recovery import QuarantineRecoveryService, RecoveryError
from src.quality_governance.retention import purge_expired_quarantine
from src.quality_governance.secure_access import AccessDenied, Identity

from tests.conftest import AS_OF

ADMIN = Identity("ADMIN", "ADM-1")
DS01_FIX = {"weekly_learning_hours": 6.0, "scenario_type": "ONBOARDING", "source_version": "v2.0",
            "required_skills": "ML|Git|Docker"}


@pytest.fixture
def recovery(fresh_run):
    pipeline = fresh_run["pipeline"]
    service = QuarantineRecoveryService(
        bronze=pipeline.bronze, quarantine=pipeline.quarantine, silver=pipeline.silver, gate=fresh_run["gate"],
        context_factory=lambda records: pipeline.build_validation_context(records, as_of=AS_OF),
        recovery_root=fresh_run["root"] / "storage" / "recovery",
    )
    return service, fresh_run


def bronze_id(run, source_id, record_id):
    return next(r.bronze_record_id for r in run["pipeline"].bronze.read_records(
        "v2.0.0", run_id=run["summary"]["run_id"]) if r.source_id == source_id and r.record_id == record_id)


def reprocess(service, run, source_id, record_id, corrections, identity=ADMIN, justification="HR data fix"):
    return service.reprocess(identity, dataset_version="v2.0.0", run_id=run["summary"]["run_id"],
                             bronze_record_id=bronze_id(run, source_id, record_id), corrections=corrections,
                             justification=justification)


def employees(run):
    return set(run["pipeline"].silver.get_dataframe("employees")["employee_id"])


def test_quarantine_counts_are_auditable_before_recovery(recovery):
    service, run = recovery
    summary = service.quarantine_summary("v2.0.0", run["summary"]["run_id"])
    assert summary == {"total_quarantined": 5, "open": 5, "resolved": 0,
                       "open_by_source": {"DS01": 1, "DS02": 1, "DS05": 1, "DS07": 1, "DS20": 1}}


def test_unauthorized_roles_cannot_trigger_recovery_and_silver_is_unchanged(recovery):
    service, run = recovery
    for identity in (Identity("MANAGER", "MGR-501"), Identity("EMPLOYEE", "EMP104"), Identity("LD_PARTNER", "LD-1"),
                     Identity("SME_REVIEWER", "SME-01"), Identity("", ""), None):
        with pytest.raises(AccessDenied):
            reprocess(service, run, "DS01", "REC-DS01-EMP104", DS01_FIX, identity=identity)
    assert "EMP104" not in employees(run)
    assert [e["event_type"] for e in service.audit.read_events()] == ["RECOVERY_ACCESS_DENIED"] * 6


def test_authorized_correction_is_revalidated_then_loaded_and_dependents_are_released(recovery):
    service, run = recovery
    result = reprocess(service, run, "DS01", "REC-DS01-EMP104", DS01_FIX)
    assert result["outcome"] == "RECOVERED" and result["status"] == "PASS"
    assert "EMP104" in employees(run)  # Silver loaded only after successful revalidation
    silver = run["pipeline"].silver
    assert "RES-EMP104" in set(silver.get_dataframe("unstructured_documents")["doc_id"])  # dependency released
    assert "APR-EMP104-2026H1" in set(silver.get_dataframe("appraisals")["appraisal_id"])
    # Records that still fail their own gate are NOT released: quality gates are not bypassed.
    summary = service.quarantine_summary("v2.0.0", run["summary"]["run_id"])
    assert summary["open"] == 2 and summary["open_by_source"] == {"DS05": 1, "DS20": 1}
    assert "FB-INT-EMP104" not in set(silver.get_dataframe("feedback_records")["feedback_id"])
    assert "CAL-EMP104" not in set(silver.get_dataframe("schedule_signals")["schedule_event_id"])


def test_failed_correction_stays_quarantined_and_silver_is_untouched(recovery):
    service, run = recovery
    result = reprocess(service, run, "DS01", "REC-DS01-EMP104", {"weekly_learning_hours": 500})
    assert result["outcome"] == "STILL_QUARANTINED" and "INVALID_WEEKLY_LEARNING_CAPACITY" in result["violations"]
    assert "EMP104" not in employees(run)
    assert service.quarantine_summary("v2.0.0", run["summary"]["run_id"])["open"] == 5
    events = [e["event_type"] for e in service.audit.read_events()]
    assert events[-1] == "RECOVERY_REJECTED"


def test_recovery_requests_cannot_alter_identity_or_skip_justification_or_reuse_closed_items(recovery):
    service, run = recovery
    with pytest.raises(RecoveryError):
        reprocess(service, run, "DS01", "REC-DS01-EMP104", {"employee_id": "EMP101", **DS01_FIX})
    with pytest.raises(RecoveryError):
        reprocess(service, run, "DS01", "REC-DS01-EMP104", DS01_FIX, justification="  ")
    with pytest.raises(RecoveryError):
        reprocess(service, run, "DS01", "REC-DS01-EMP104", {})
    with pytest.raises(RecoveryError):  # not quarantined -> nothing to recover
        reprocess(service, run, "DS01", "REC-DS01-EMP101", {"department": "X"})
    reprocess(service, run, "DS01", "REC-DS01-EMP104", DS01_FIX)
    with pytest.raises(RecoveryError):  # already resolved
        reprocess(service, run, "DS01", "REC-DS01-EMP104", DS01_FIX)


def test_original_bronze_record_is_never_mutated(recovery):
    service, run = recovery
    before = [r.payload_hash_sha256 for r in run["pipeline"].bronze.read_records(
        "v2.0.0", run_id=run["summary"]["run_id"])]
    original = next(r for r in run["pipeline"].bronze.read_records("v2.0.0", run_id=run["summary"]["run_id"])
                    if r.record_id == "REC-DS01-EMP104").payload
    reprocess(service, run, "DS01", "REC-DS01-EMP104", DS01_FIX)
    after = run["pipeline"].bronze.read_records("v2.0.0", run_id=run["summary"]["run_id"])
    assert [r.payload_hash_sha256 for r in after] == before
    assert next(r for r in after if r.record_id == "REC-DS01-EMP104").payload == original


def test_audit_trail_links_original_rejection_to_recovery_without_raw_values(recovery):
    service, run = recovery
    result = reprocess(service, run, "DS01", "REC-DS01-EMP104", {**DS01_FIX, "existing_skills": "Python|SQL"},
                       justification="Verified by HR; contact hr@example.com")
    target = bronze_id(run, "DS01", "REC-DS01-EMP104")
    events = [e for e in service.audit.read_events() if e["event_type"] == "RECORD_RECOVERED"]
    direct = next(e for e in events if e["record_ref"] == target)
    assert direct["details"]["correction_id"] == result["correction_id"]
    assert "MISSING_WEEKLY_LEARNING_CAPACITY" in direct["details"]["original_violations"]  # original rejection
    assert direct["details"]["corrected_fields"] == sorted({**DS01_FIX, "existing_skills": "x"})
    assert {e["details"]["trigger"] for e in events} == {"DIRECT_CORRECTION", "DEPENDENCY_REVALIDATION"}
    audit_text = service.audit.path.read_text()
    assert "hr@example.com" not in audit_text and "ML|Git|Docker" not in audit_text
    resolution = (run["root"] / "storage" / "quarantine" / "dataset_version=v2.0.0" /
                  f"run_id={run['summary']['run_id']}" / "quarantine_resolutions.jsonl").read_text()
    assert result["correction_id"] in resolution and "ML|Git|Docker" not in resolution
    corrections = [json.loads(line) for line in service.corrections_path.read_text().splitlines()]
    assert corrections[0]["original_payload_hash"] != ""
    assert "hr@example.com" not in corrections[0]["justification"]
    gate_events = [json.loads(line) for line in
                   (run["root"] / "logs" / "member3_quality_gate.jsonl").read_text().splitlines()]
    reprocessed = [e for e in gate_events if e["event_type"] == "RECORD_REPROCESSED"]
    assert reprocessed and {e["status"] for e in reprocessed} >= {"PASS", "QUARANTINE"}


def test_successive_recoveries_accumulate_and_replay_earlier_corrections(recovery):
    service, run = recovery
    reprocess(service, run, "DS01", "REC-DS01-EMP104", DS01_FIX)
    second = reprocess(service, run, "DS20", "CAL-EMP104", {"weekly_available_hours": 6.0})
    assert second["outcome"] == "RECOVERED" and second["recovery_run_id"].endswith("-RCV2")
    assert "EMP104" in employees(run)  # first correction preserved when Silver is rebuilt
    assert "CAL-EMP104" in set(run["pipeline"].silver.get_dataframe("schedule_signals")["schedule_event_id"])
    assert service.quarantine_summary("v2.0.0", run["summary"]["run_id"])["open"] == 1


def test_recovery_refuses_to_overwrite_a_newer_silver_snapshot(recovery):
    service, run = recovery
    with pytest.raises(RecoveryError):
        service.reprocess(ADMIN, dataset_version="v2.0.0", run_id="RUN-OLDER", bronze_record_id="x",
                          corrections={"a": 1}, justification="j")


# ---- retention ------------------------------------------------------------------------------------
def test_expired_quarantine_metadata_is_purged_only_when_not_a_dry_run(tmp_path, fresh_run):
    root = fresh_run["root"] / "storage" / "quarantine"
    path = next(root.rglob("quarantined_records.jsonl"))
    entries = [json.loads(line) for line in path.read_text().splitlines()]
    old = (datetime.now(timezone.utc) - timedelta(days=400)).strftime("%Y-%m-%dT%H:%M:%SZ")
    entries[0]["quarantined_at"] = old
    path.write_text("".join(json.dumps(e) + "\n" for e in entries))
    dry = purge_expired_quarantine(root, retention_days=180)
    assert dry == {"retention_days": 180, "expired": 1, "retained": len(entries) - 1, "dry_run": True}
    assert len(path.read_text().splitlines()) == len(entries)
    from src.quality_governance.audit import GovernanceAuditLogger
    audit = GovernanceAuditLogger(tmp_path / "ret.jsonl")
    real = purge_expired_quarantine(root, retention_days=180, dry_run=False, audit=audit)
    assert real["expired"] == 1 and len(path.read_text().splitlines()) == len(entries) - 1
    assert audit.read_events()[0]["status"] == "PURGED"
