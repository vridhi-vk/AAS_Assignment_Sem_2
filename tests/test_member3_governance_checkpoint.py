"""Member 3 governance checkpoint: the gate between ingestion and feature engineering in the end-to-end flow."""
from __future__ import annotations

import copy
import json
from datetime import datetime, timezone

import pytest
from conftest import build_project

from src.data_governance.checkpoint import build_readiness_context, run_governance_checkpoint
from src.data_governance.composition import build_secured_application
from src.data_governance.read_boundary import READ_METHODS

AS_OF = datetime(2026, 12, 7, 9, tzinfo=timezone.utc)


def _run(tmp_path_factory_or_path):
    project = build_project(tmp_path_factory_or_path)
    app = build_secured_application(project)
    summary = app.run(dataset_version="v2.0.0", as_of=AS_OF)
    return app, summary


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    return _run(tmp_path_factory.mktemp("m3_checkpoint"))


def test_checkpoint_passes_on_a_clean_run_and_reports_the_expected_employees(run):
    app, summary = run
    result = run_governance_checkpoint(app, summary)
    assert result["passed"] is True
    assert set(result["read_boundary_sealed"]) == {"silver", "olap", "vector", "oltp"}
    assert all(result["read_boundary_sealed"].values())
    assert result["source_completeness"]["downstream_ready"] is True
    assert result["ready_employee_ids"] == ["EMP101", "EMP102", "EMP103"]
    assert result["quarantined_employee_ids"] == ["EMP104"]
    assert "EMPLOYEE_PROFILE_QUARANTINED" in result["not_ready"]["EMP104"]
    assert result["not_ready_reason_counts"]["EMPLOYEE_PROFILE_QUARANTINED"] == 1


def test_checkpoint_probes_are_really_denied(run):
    app, summary = run
    probes = {p["probe"]: p for p in run_governance_checkpoint(app, summary)["rbac_probes"]}
    assert set(probes) == {
        "direct_silver_read_blocked", "direct_olap_read_blocked", "direct_vector_read_blocked",
        "direct_oltp_read_blocked", "employee_cannot_read_peer_profile",
        "ld_partner_cannot_read_interview_notes", "missing_identity_denied",
        # review fix: promotion-committee notes / resumes must not leak through search or reconciliations
        *(f"ld_partner_search_withholds_promotion_notes_{e}" for e in ("EMP101", "EMP102", "EMP103")),
        *(f"employee_reconciliations_withhold_promotion_notes_{e}" for e in ("EMP101", "EMP102", "EMP103")),
    }
    assert all(p["denied"] for p in probes.values())


def test_checkpoint_probes_leave_denials_in_the_governance_audit_trail(run):
    app, summary = run
    audit_path = app.pipeline.logs_dir / "member3_access_audit.jsonl"
    before = audit_path.read_text(encoding="utf-8").count("ACCESS_DENIED") if audit_path.exists() else 0
    run_governance_checkpoint(app, summary)
    assert audit_path.read_text(encoding="utf-8").count("ACCESS_DENIED") >= before + 3  # three RBAC probes


def test_checkpoint_output_is_json_safe_and_carries_only_ids_counts_and_codes(run):
    app, summary = run
    result = run_governance_checkpoint(app, summary)
    text = json.dumps(result)  # must be serialisable
    assert "raw_notes" not in text
    assert set(result) == {
        "passed", "read_boundary_sealed", "rbac_probes", "source_completeness", "quarantined_employee_ids",
        "pending_human_review_employee_ids", "ready_employee_ids", "not_ready", "not_ready_reason_counts", "gate_counts",
        "catalogue_quarantined_records",
    }
    assert result["catalogue_quarantined_records"] == {}
    assert all(isinstance(e, str) and e.startswith("EMP") for e in result["quarantined_employee_ids"])


def test_readiness_context_holds_only_ids_and_the_completeness_report(run):
    app, summary = run
    ctx = build_readiness_context(app, summary)
    assert ctx["quarantined_employee_ids"] == {"EMP104"}
    assert ctx["completeness_report"]["downstream_ready"] is True
    assert isinstance(ctx["pending_review_employee_ids"], set)


def test_readiness_context_falls_back_to_the_latest_run_summary_file(run):
    app, _ = run
    assert build_readiness_context(app, None)["completeness_report"]["downstream_ready"] is True


def test_checkpoint_fails_when_mandatory_sources_are_not_downstream_ready(run):
    app, summary = run
    degraded = copy.deepcopy(summary)
    degraded["source_completeness"].update(
        {"overall_status": "BLOCKED", "downstream_ready": False, "blocking_sources": ["DS20"]}
    )
    result = run_governance_checkpoint(app, degraded)
    assert result["passed"] is False
    assert result["source_completeness"]["blocking_sources"] == ["DS20"]
    assert result["ready_employee_ids"] == []  # nobody may be treated as ready when a mandatory feed is blocked


def test_checkpoint_fails_when_a_store_is_not_sealed(tmp_path):
    app, summary = _run(tmp_path)
    silver = app.pipeline.silver
    for name in READ_METHODS["silver"]:  # simulate someone removing the seal from every guarded read method
        setattr(silver, name, getattr(silver, name).__wrapped__)
    result = run_governance_checkpoint(app, summary)
    assert result["read_boundary_sealed"]["silver"] is False
    assert result["passed"] is False
    assert next(p for p in result["rbac_probes"] if p["probe"] == "direct_silver_read_blocked")["denied"] is False


def test_read_probe_never_returns_data_and_only_reports_a_real_denial(run):
    from src.data_governance.read_boundary import probe_read_blocked, trusted_access

    silver = run[0].pipeline.silver
    assert probe_read_blocked(silver, "silver") is True
    with trusted_access():  # inside a trusted block the seal does not refuse; the no-argument call just fails
        assert probe_read_blocked(silver, "silver") is False


def test_quarantine_from_an_older_run_does_not_block_the_current_run(run):
    app, summary = run
    stale_dir = (app.pipeline.quarantine.quarantine_root / "dataset_version=v2.0.0" / "run_id=RUN-OLDER-0001")
    stale_dir.mkdir(parents=True, exist_ok=True)
    stale = stale_dir / "quarantined_records.jsonl"
    stale.write_text(json.dumps({"employee_id": "EMP101", "source_id": "DS01", "violations": ["OLD"]}) + "\n",
                     encoding="utf-8")
    try:
        assert build_readiness_context(app, summary)["quarantined_employee_ids"] == {"EMP104"}
        assert build_readiness_context(app, None)["quarantined_employee_ids"] == {"EMP104"}  # latest run on disk
        # no run id known at all -> conservative: every run's quarantine counts
        assert build_readiness_context(app, {"source_completeness": {}})["quarantined_employee_ids"] >= {"EMP101", "EMP104"}
    finally:
        stale.unlink()
        stale_dir.rmdir()
