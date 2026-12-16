"""
Member 3 governance demonstration: executes the real pipeline + gate in a scratch workspace and prints
the seven evidence scenarios (PASS, quarantine, PII scrubbing, stale JD/rubric, missing mandatory feed,
denied access, recovery). Nothing is mocked; output is what the code produced.

Usage: python -m src.data_governance.demo_member3_governance
"""
from __future__ import annotations

import json
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.data_governance.composition import build_secured_application
from src.data_ingestion.ingestion.generate_synthetic_data import write_synthetic_dataset
from src.data_governance import Member3QualityGate
from src.data_governance.lifecycle import DataLifecycleService
from src.data_governance.read_boundary import DirectAccessDenied
from src.data_governance.recovery import QuarantineRecoveryService
from src.data_governance.secure_access import AccessDenied, Identity

REPO = Path(__file__).resolve().parents[2]
AS_OF = datetime(2026, 12, 7, tzinfo=timezone.utc)


def _project(base: Path) -> Path:
    project = base / "proj"
    shutil.copytree(REPO / "schemas", project / "schemas")
    write_synthetic_dataset(project / "data" / "raw_sources")
    return project


def _run(project: Path) -> dict:
    app = build_secured_application(project, gate=Member3QualityGate(project / "logs" / "member3_quality_gate.jsonl"))
    summary = app.run(dataset_version="v2.0.0", as_of=AS_OF)
    return {"root": project, "gate": app.gate, "pipeline": app.pipeline, "access": app.access, "summary": summary}


def _events(run: dict) -> list[dict]:
    path = run["root"] / "logs" / "member3_quality_gate.jsonl"
    return [e for e in map(json.loads, path.read_text(encoding="utf-8").splitlines())
            if e["ingestion_run_id"] == run["summary"]["run_id"]]


def _show(title: str, payload) -> None:
    print(f"\n=== {title}")
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def _blocked(pipeline) -> dict:
    attempts = {
        "silver.query_table": lambda: pipeline.silver.query_table("employees"),
        "olap.query_df": lambda: pipeline.olap.query_df("SELECT 1"),
        "vector.search": lambda: pipeline.vector_store.search("resume"),
        "oltp.get_plan_details": lambda: pipeline.oltp.get_plan_details("PLAN-X"),
    }
    outcome = {}
    for name, call in attempts.items():
        try:
            call()
            outcome[name] = "NOT BLOCKED"
        except DirectAccessDenied as error:
            outcome[name] = f"BLOCKED: {error}"
    return outcome


def main() -> None:
    base = Path(tempfile.mkdtemp(prefix="m3_demo_"))
    try:
        run = _run(_project(base))
        events = _events(run)
        by_id = {e["record_id"]: e for e in events}
        pick = lambda e: {k: e[k] for k in ("source_id", "record_id", "employee_id", "status", "violations",
                                            "quarantine_decision", "processing_outcome", "gate_version",
                                            "ruleset_version")}

        _show("1. Valid employee record passing all gates (EMP101, new hire)", pick(by_id["REC-DS01-EMP101"]))
        _show("2. Malformed employee record quarantined (EMP104)", pick(by_id["REC-DS01-EMP104"]))
        scrub = run["pipeline"].quarantine.read_all("v2.0.0", run["summary"]["run_id"])
        _show("2b. Quarantine entry (metadata only, no raw payload)",
              next(q for q in scrub if q["source_id"] == "DS01"))
        resume = next(r for r in run["pipeline"].bronze.read_records("v2.0.0", run_id=run["summary"]["run_id"])
                      if r.record_id == "RES-EMP104")
        context = dict(run["pipeline"].build_validation_context(
            run["pipeline"].bronze.read_records("v2.0.0", run_id=run["summary"]["run_id"]), as_of=AS_OF))
        context["quarantined_employee_ids"] = set()  # isolate the PII behaviour from entity-level quarantine
        decision = run["gate"].validate_and_scrub(resume, context)
        _show("3. Record containing PII scrubbed (raw values remain only in immutable Bronze)", {
            "status": decision.status, "violations": decision.violations,
            "pii_masked_fields": decision.pii_masked_fields,
            "scrubbed_raw_content": decision.scrubbed_payload["raw_content"]})

        stale = _project(base / "stale")
        matrix = next((stale / "data" / "raw_sources").glob("DS04*"))
        matrix.write_text(matrix.read_text().replace("v2.0", "v0.1", 1), encoding="utf-8")
        rubric = next((stale / "data" / "raw_sources").glob("DS15*"))
        data = json.loads(rubric.read_text())
        data[0]["rubric_version"] = "v9.9"
        rubric.write_text(json.dumps(data), encoding="utf-8")
        stale_run = _run(stale)
        _show("4. Outdated JD / unapproved rubric rejected",
              [{k: q[k] for k in ("source_id", "record_id", "violations")}
               for q in stale_run["pipeline"].quarantine.read_all()
               if q["source_id"] in {"DS04", "DS15"}])

        missing = _project(base / "missing")
        next((missing / "data" / "raw_sources").glob("DS20*")).unlink()
        missing_run = _run(missing)
        _show("5. Missing mandatory source feed detected (DS20 calendar)",
              {k: missing_run["summary"]["source_completeness"][k]
               for k in ("overall_status", "downstream_ready", "blocking_sources")}
              | {"DS20": missing_run["summary"]["source_completeness"]["sources"]["DS20"]})

        service = run["access"]
        try:
            service.get_interview_notes(Identity("EMPLOYEE", "EMP101"), "EMP102")
        except AccessDenied as error:
            _show("6. Unauthorized access denied (employee reading another employee's interview notes)",
                  {"result": "DENIED", "message": str(error), "audit": service.audit.read_events()[-1]})

        recovery = QuarantineRecoveryService(
            bronze=run["pipeline"].bronze, quarantine=run["pipeline"].quarantine, silver=run["pipeline"].silver,
            gate=run["gate"], context_factory=lambda r: run["pipeline"].build_validation_context(r, as_of=AS_OF),
            recovery_root=run["root"] / "storage" / "recovery")
        run_id = run["summary"]["run_id"]
        target = next(r.bronze_record_id for r in run["pipeline"].bronze.read_records("v2.0.0", run_id=run_id)
                      if r.record_id == "REC-DS01-EMP104")
        before = recovery.quarantine_summary("v2.0.0", run_id)
        result = recovery.reprocess(
            Identity("ADMIN", "ADM-1"), dataset_version="v2.0.0", run_id=run_id, bronze_record_id=target,
            corrections={"weekly_learning_hours": 6.0, "scenario_type": "ONBOARDING", "source_version": "v2.0",
                         "required_skills": "ML|Git|Docker"},
            justification="HR confirmed capacity and scenario")
        _show("7. Corrected quarantined record reprocessed", {
            "quarantine_before": before, "result": {k: result[k] for k in ("outcome", "status", "recovery_run_id",
                                                                           "resolved_records")},
            "quarantine_after": recovery.quarantine_summary("v2.0.0", run_id),
            "recovery_audit": [{k: e[k] for k in ("event_type", "status", "source_id", "record_ref")}
                               | {"original_violations": e["details"].get("original_violations")}
                               for e in recovery.audit.read_events() if e["event_type"] == "RECORD_RECOVERED"]})
        lifecycle = DataLifecycleService.for_pipeline(run["pipeline"])
        _show("8. DPDP erasure workflow: dry-run, then applied (EMP102), counts and hashed reference only", {
            "dry_run": lifecycle.erase_employee(Identity("ADMIN", "ADM-1"), "EMP102", "Verified erasure request"),
            "applied": lifecycle.erase_employee(Identity("ADMIN", "ADM-1"), "EMP102", "Verified erasure request",
                                                dry_run=False),
            "employee_profile_after_erasure": service.get_profile(Identity("ADMIN", "ADM-1"), "EMP102"),
        })
        _show("9. Retention dry-run (policy from schemas/governance_policy.json, evaluated 900 days ahead)",
              lifecycle.apply_retention(Identity("ADMIN", "ADM-1"), now=datetime.now(timezone.utc) + timedelta(days=900)))
        _show("10. Direct store reads blocked on Silver, OLAP, vector and OLTP (boundary enforced by composition root)",
              _blocked(run["pipeline"]))
    finally:
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    main()
