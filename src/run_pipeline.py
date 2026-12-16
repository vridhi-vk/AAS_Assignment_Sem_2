"""
End-to-end flow runner:   python -m src.run_pipeline

Runs the project as ONE ordered flow while each stage stays in its owner's package:

    1 preflight               (Member 1: config + contracts)    src/check_config.py conventions, schemas/, data/raw_sources/
    2 ingestion_quality_gate  (Member 2 + Member 3)             src/data_ingestion, src/data_governance.gate
    3 governance_checkpoint   (Member 3)                        src/data_governance.checkpoint
    4 feature_store           (Member 4)                        src/feature_engineering.stage
    5 schedule_event_refresh  (Member 4)                        src/feature_engineering.stage (DS23 events from data)
    6 plan_generation         (Member 5)                        src/plan_engine.stage (draft plans + evaluation criteria)
    7 schedule_event_listener (Member 5)                        src/plan_engine.stage (DS23 -> revision awaiting approval)
    8 observability           (Member 1)                        src/observability (version manifest + drift triggers)

This file is a sequencer only: it owns no business logic. It passes one ``FlowContext`` between stages, writes a
STAGE_* audit event pair per stage (logs/pipeline_flow.jsonl), a JSON report, and stops at the first failed stage
(later stages are recorded as SKIPPED and the exit code is 1).

To add a stage (e.g. Member 5's plan generation), write ``def my_stage(ctx) -> dict`` in your own package and add one
``StageSpec`` to ``DEFAULT_STAGES`` (or pass ``stages=`` to ``run_flow``). Raise ``StageFailed`` to block later stages.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import yaml

from src.data_governance.checkpoint import run_governance_checkpoint
from src.data_governance.composition import build_secured_application
from src.data_ingestion.ingestion.generate_synthetic_data import write_synthetic_dataset
from src.data_ingestion.utils.audit_logger import StructuredAuditLogger
from src.feature_engineering.common import DEFAULT_DEMO_AS_OF, format_utc_iso, parse_utc_timestamp
from src.feature_engineering.stage import (
    build_feature_service,
    build_report,
    materialize_and_audit,
    refresh_for_schedule_events,
)
from src.plan_engine.stage import build_plan_service, generate_plans, listen_for_schedule_events
from src.observability import (
    DriftThresholds,
    append_manifest,
    build_manifest,
    compare_manifests,
    evaluate_drift,
    load_manifests,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
EXPECTED_SOURCE_IDS = tuple(f"DS{n:02d}" for n in range(1, 28))
REQUIRED_CONFIG_SECTIONS = ("non_functional", "fairness")
REQUIRED_SCHEMA_FILES = ("source_contracts.json", "governance_policy.json", "silver_schema.sql")

SUCCESS, FAILED, SKIPPED = "SUCCESS", "FAILED", "SKIPPED"


class StageFailed(RuntimeError):
    """A stage ran but its own acceptance check did not hold. Later stages must not run."""


@dataclass
class FlowContext:
    project_root: Path
    dataset_version: str
    as_of: datetime
    as_of_iso: str
    flow_run_id: str
    generate_data: bool = False
    demo_failures: bool = False   # inject the simulated DS20 HTTP 503 (retried) and the corrupt feed (DLQ)
    state: Dict[str, Any] = field(default_factory=dict)    # live objects handed from stage to stage
    outputs: Dict[str, Any] = field(default_factory=dict)  # JSON-safe results, keyed by stage name


@dataclass(frozen=True)
class StageSpec:
    name: str
    owner: str
    description: str
    run: Callable[[FlowContext], Dict[str, Any]]


# ----------------------------------------------------------------------------------------------- stages
def stage_preflight(ctx: FlowContext) -> Dict[str, Any]:
    root = ctx.project_root
    config_path = root / "config" / "metrics_config.yaml"
    if not config_path.exists():
        raise StageFailed(f"Missing config file: {config_path.relative_to(root)}")
    config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    missing_sections = [s for s in REQUIRED_CONFIG_SECTIONS if s not in config]
    if missing_sections:
        raise StageFailed(f"metrics_config.yaml is missing sections: {missing_sections}")

    missing_schemas = [f for f in REQUIRED_SCHEMA_FILES if not (root / "schemas" / f).exists()]
    if missing_schemas:
        raise StageFailed(f"Missing schema files: {missing_schemas}")

    raw_dir = root / "data" / "raw_sources"

    def present() -> List[str]:
        return [sid for sid in EXPECTED_SOURCE_IDS if raw_dir.exists() and any(raw_dir.glob(f"{sid}_*"))]

    generated = False
    found = present()
    if len(found) < len(EXPECTED_SOURCE_IDS):
        if ctx.generate_data and not (raw_dir.exists() and any(p.is_file() for p in raw_dir.iterdir())):
            write_synthetic_dataset(raw_dir)  # wipes the folder it writes to, hence only ever into an empty one
            generated = True
            found = present()
        elif ctx.generate_data:
            raise StageFailed(
                "--generate-data refuses to run: data/raw_sources is not empty but is missing sources "
                f"{[s for s in EXPECTED_SOURCE_IDS if s not in found]} (it would overwrite existing files)."
            )
    missing_sources = [s for s in EXPECTED_SOURCE_IDS if s not in found]
    if missing_sources:
        raise StageFailed(
            f"Raw source files missing for {missing_sources} in data/raw_sources "
            "(run with --generate-data on an empty folder to create the synthetic dataset)."
        )
    return {
        "config_sections_ok": list(REQUIRED_CONFIG_SECTIONS),
        "schema_files_ok": list(REQUIRED_SCHEMA_FILES),
        "raw_sources_found": len(found),
        "synthetic_dataset_generated": generated,
    }


def stage_ingestion_quality_gate(ctx: FlowContext) -> Dict[str, Any]:
    app = build_secured_application(ctx.project_root)  # real Member 3 gate; raises if any store is not sealed
    summary = app.run(dataset_version=ctx.dataset_version, as_of=ctx.as_of,
                      simulate_transient_retry=ctx.demo_failures, include_corrupt_feed_demo=ctx.demo_failures)
    ctx.state["app"] = app
    ctx.state["ingestion_summary"] = summary
    completeness = summary.get("source_completeness") or {}
    return {
        "ingestion_run_id": summary["run_id"],
        "sources_ingested": summary.get("sources_ingested_count"),
        "bronze_records": summary.get("bronze_total_records"),
        "quarantined_records": summary.get("quarantined_records_count"),
        "dlq_events": summary.get("dlq_events_count"),
        "human_review_items": summary.get("human_review_items_count"),
        "silver_loaded": summary.get("silver_loaded_counts"),
        "olap_loaded": summary.get("olap_loaded_counts"),
        "vector_indexed_chunks": summary.get("vector_indexed_chunks"),
        "oltp_tables_ready": summary.get("oltp_tables_ready"),
        "source_completeness_status": completeness.get("overall_status"),
    }


def stage_governance_checkpoint(ctx: FlowContext) -> Dict[str, Any]:
    result = run_governance_checkpoint(
        ctx.state["app"], ctx.state["ingestion_summary"], dataset_version=ctx.dataset_version
    )
    ctx.state["governance"] = result
    if not result["passed"]:
        failed_probes = [p["probe"] for p in result["rbac_probes"] if not p["denied"]]
        raise StageFailed(
            "Governance checkpoint failed: "
            f"sealed={result['read_boundary_sealed']} downstream_ready={result['source_completeness']['downstream_ready']} "
            f"probes_not_denied={failed_probes} "
            f"catalogue_quarantined_records={result.get('catalogue_quarantined_records', {})}"
        )
    return result


def stage_feature_store(ctx: FlowContext) -> Dict[str, Any]:
    app, summary, governance = ctx.state["app"], ctx.state["ingestion_summary"], ctx.state["governance"]
    service = build_feature_service(app, summary, ctx.project_root, dataset_version=ctx.dataset_version)
    materialization = materialize_and_audit(
        service, as_of_timestamp=ctx.as_of_iso, dataset_version=ctx.dataset_version
    )
    ctx.state["feature_service"] = service
    ctx.state["materialization"] = materialization

    materialized = set(materialization["materialized"])
    blocked = set(materialization["blocked"])
    # Cleared by governance but with no data version at the cut-off (e.g. --as-of before the profile existed):
    # reported as blocked, never computed from later data.
    not_yet_existing = {e for e, reason in materialization["blocked"].items()
                        if str(reason).startswith("POINT_IN_TIME_UNAVAILABLE")}
    failed_audits = [k for k, a in materialization["audits"].items() if not a.get("passed")]
    polluted = materialized & set(governance["quarantined_employee_ids"])
    unblocked_quarantine = set(governance["quarantined_employee_ids"]) - blocked
    handoff_mismatch = (materialized | not_yet_existing).symmetric_difference(governance["ready_employee_ids"])
    problems = []
    if failed_audits:
        problems.append(f"safeguard audits failed: {failed_audits}")
    if polluted:
        problems.append(f"quarantined employees reached the feature store: {sorted(polluted)}")
    if unblocked_quarantine:
        problems.append(f"quarantined employees were not blocked: {sorted(unblocked_quarantine)}")
    if handoff_mismatch:
        problems.append(f"features != governance-cleared employees (diff {sorted(handoff_mismatch)})")
    if not materialized:
        problems.append("no employee was materialised")
    if problems:
        raise StageFailed("; ".join(problems))

    return {
        "feature_version": service.transformer.feature_version,
        "transformation_hash": service.transformer.transformation_hash,
        "as_of_timestamp": ctx.as_of_iso,
        "materialized_employee_ids": sorted(materialized),
        "blocked_employees": materialization["blocked"],
        "audits": {k: bool(a.get("passed")) for k, a in materialization["audits"].items()},
        "features": {
            eid: {
                "scenario_type": rec.scenario_type,
                "skill_match_rate": rec.skill_match_rate,
                "missing_skill_count": rec.missing_skill_count,
                "weekly_available_learning_hours": rec.weekly_available_learning_hours,
                "ramp_up_urgency": rec.ramp_up_urgency,
                "prerequisite_order": list(rec.prerequisite_order),
            }
            for eid, rec in sorted(materialization["materialized"].items())
        },
    }


def stage_schedule_event_refresh(ctx: FlowContext) -> Dict[str, Any]:
    service, materialization = ctx.state["feature_service"], ctx.state["materialization"]
    result = refresh_for_schedule_events(
        service,
        as_of_timestamp=ctx.as_of_iso,
        dataset_version=ctx.dataset_version,
        employee_ids=sorted(materialization["materialized"]),
    )
    broken = [e["event_id"] for e in result["events"] if not e.get("competency_scores_invariant")]
    if broken:
        raise StageFailed(f"Schedule events changed competency scores (fairness wall violated): {broken}")
    ctx.state["schedule_refresh"] = result
    ctx.state["feature_report"] = build_report(
        service, ctx.state["ingestion_summary"], as_of_timestamp=ctx.as_of_iso, dataset_version=ctx.dataset_version,
        materialization=materialization, schedule_refresh=result,
    )
    return {
        "events_processed": result["events_processed"],
        "skipped_events": result["skipped_events"],
        "employee_id": result.get("employee_id"),
        "event_id": result.get("event_id"),
        "refresh_as_of_timestamp": result.get("as_of_timestamp"),
        "weekly_hours_before": result.get("old_weekly_available_learning_hours"),
        "weekly_hours_after": result.get("new_weekly_available_learning_hours"),
        "weekly_hours_without_event": result.get("weekly_hours_without_event_at_same_as_of"),
        "event_isolated_effect_weeks": result.get("event_isolated_effect_weeks"),
        "event_changed_capacity": result.get("event_changed_capacity"),
        "competency_scores_invariant": all(e["competency_scores_invariant"] for e in result["events"]),
    }


def _non_functional_limit(ctx: FlowContext, key: str, default: float) -> float:
    config = yaml.safe_load((ctx.project_root / "config" / "metrics_config.yaml").read_text(encoding="utf-8")) or {}
    return float((config.get("non_functional") or {}).get(key, default))


def stage_plan_generation(ctx: FlowContext) -> Dict[str, Any]:
    service = build_plan_service(ctx.state["app"], ctx.project_root)
    ctx.state["plan_service"] = service
    attempted = ctx.state["materialization"]["attempted_employee_ids"]
    result = generate_plans(
        service, attempted, ctx.as_of,
        latency_max_seconds=_non_functional_limit(ctx, "plan_generation_latency_max_seconds", 30),
    )
    ready, quarantined = set(ctx.state["governance"]["ready_employee_ids"]), set(
        ctx.state["governance"]["quarantined_employee_ids"])
    planned = set(result["plans"])
    problems = []
    if planned & quarantined:
        problems.append(f"quarantined employees received a plan: {sorted(planned & quarantined)}")
    if ready - planned:
        problems.append(f"governance-cleared employees without a plan: "
                        f"{ {e: result['not_applicable'].get(e) for e in sorted(ready - planned)} }")
    slow = [e for e, p in result["plans"].items() if not p["within_latency_target"]]
    if slow:
        problems.append(f"plan generation exceeded its latency target for {slow}")
    if problems:
        raise StageFailed("; ".join(problems))
    ctx.state["plan_generation"] = result
    return {
        "plans_generated": len(result["plans"]),
        "plans_new": sum(1 for p in result["plans"].values() if p["created"]),
        "not_applicable": result["not_applicable"],
        "plans": result["plans"],
    }


def stage_schedule_event_listener(ctx: FlowContext) -> Dict[str, Any]:
    service = ctx.state["plan_service"]
    result = listen_for_schedule_events(
        service, sorted(ctx.state["plan_generation"]["plans"]), ctx.as_of,
        latency_max_seconds=_non_functional_limit(ctx, "schedule_update_latency_max_seconds", 5),
    )
    bad = [e for e in result["events"] if e["status"] in {"rejected", "failed", "conflict", "stale"}]
    slow = [e["event_id"] for e in result["events"] if e.get("within_latency_target") is False]
    if bad or slow:
        raise StageFailed(f"schedule events not accepted: {[(e['event_id'], e['status']) for e in bad]}; "
                          f"over latency target: {slow}")
    return {
        "events_seen": len(result["events"]),
        "awaiting_plan_approval": [e["event_id"] for e in result["events"] if e["status"] == "awaiting_plan_approval"],
        "revisions_pending_review": [e["event_id"] for e in result["events"] if e.get("revision_status") == "pending_review"],
        "events": result["events"],
    }


def stage_observability(ctx: FlowContext) -> Dict[str, Any]:
    """Version manifest for this run, rollback candidates, and drift triggers (reported, never auto-applied)."""
    config = yaml.safe_load((ctx.project_root / "config" / "metrics_config.yaml").read_text(encoding="utf-8")) or {}
    generation = ctx.state["plan_generation"]
    events = ctx.outputs["schedule_event_listener"]["events"]
    manifest = build_manifest(
        project_root=ctx.project_root, flow_run_id=ctx.flow_run_id, dataset_version=ctx.dataset_version,
        as_of=ctx.as_of_iso, plans=generation["plans"], not_applicable=generation["not_applicable"],
        stage_statuses={name: SUCCESS for name in ctx.outputs},
    )
    previous = load_manifests(ctx.project_root)
    comparison = compare_manifests(previous[-1], manifest) if previous else None
    revisions_per_employee: Dict[str, int] = {}
    for event in events:
        if event.get("revision_status") in {"pending_review", "infeasible"}:
            emp = event["employee_id"]
            revisions_per_employee[emp] = revisions_per_employee.get(emp, 0) + 1
    triggers = evaluate_drift(
        DriftThresholds.from_config(config),
        plans=generation["plans"], events=events,
        version_changes=comparison["changed_versions"] if comparison else None,
        revisions_per_employee=revisions_per_employee,
    )
    append_manifest(ctx.project_root, manifest)
    plan_ids = {emp: row["plan_id"] for emp, row in generation["plans"].items()}
    return {
        "reproducibility_hash": manifest["reproducibility_hash"],
        "code_commit": manifest["code_commit"],
        "versions": manifest["versions"],
        "plan_versions": {emp: row["schedule_version"] for emp, row in generation["plans"].items()},
        "rollback": "OLTPOperationalStore.restore_plan_version(plan_id, version, actor_id) over "
                    f"{sorted(plan_ids.values())}",
        "compared_with_previous_run": comparison,
        "drift_triggers": triggers,
        "manifest_count": len(previous) + 1,
    }


DEFAULT_STAGES: List[StageSpec] = [
    StageSpec("preflight", "Member 1", "Config sections, schema files and raw sources present", stage_preflight),
    StageSpec("ingestion_quality_gate", "Member 2 + Member 3",
              "Ingest DS01-DS27, quality gate (PASS/WARN/QUARANTINE), PII masking, Bronze/Silver/OLAP/Vector/OLTP",
              stage_ingestion_quality_gate),
    StageSpec("governance_checkpoint", "Member 3",
              "Read boundary sealed, RBAC probes denied, source completeness, per-employee readiness",
              stage_governance_checkpoint),
    StageSpec("feature_store", "Member 4",
              "Governed reads -> shared transformer -> offline+online store; skew / leakage / fairness audits",
              stage_feature_store),
    StageSpec("schedule_event_refresh", "Member 4",
              "DS23 schedule-change events read from the data: capacity refreshed, competency unchanged",
              stage_schedule_event_refresh),
    StageSpec("plan_generation", "Member 5",
              "Governed features + catalogue/rubrics/availability -> draft plan, evaluation criteria, dated schedule (M2)",
              stage_plan_generation),
    StageSpec("schedule_event_listener", "Member 5",
              "DS23 events -> recalculated timeline held as a revision for human approval (<= 5 s)",
              stage_schedule_event_listener),
    StageSpec("observability", "Member 1",
              "Version manifest (dataset/feature/rule/config/commit/plan versions), rollback candidates, drift triggers",
              stage_observability),
]


# ----------------------------------------------------------------------------------------------- runner
def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_flow(
    project_root: Path = REPO_ROOT,
    *,
    dataset_version: str = "v2.0.0",
    as_of: Optional[str] = None,
    generate_data: bool = False,
    save_evidence: bool = False,
    demo_failures: bool = False,
    inject_failure: Optional[str] = None,
    stages: Optional[Sequence[StageSpec]] = None,
    debug: bool = False,
) -> Dict[str, Any]:
    """Run the stages in order; return a JSON-safe report. ``report['success']`` is True only if every stage passed."""
    project_root = Path(project_root)
    as_of_dt = parse_utc_timestamp(as_of or DEFAULT_DEMO_AS_OF)
    if as_of_dt is None:
        raise ValueError(f"Invalid --as-of timestamp: {as_of!r}")
    ctx = FlowContext(
        project_root=project_root,
        dataset_version=dataset_version,
        as_of=as_of_dt,
        as_of_iso=format_utc_iso(as_of_dt),
        flow_run_id=f"FLOW-{uuid.uuid4().hex[:8]}",
        generate_data=generate_data,
        demo_failures=demo_failures,
    )
    specs = list(stages if stages is not None else DEFAULT_STAGES)
    log = StructuredAuditLogger(project_root / "logs" / "pipeline_flow.jsonl", ctx.flow_run_id, dataset_version)

    started_at = _utc_now()
    t_flow = time.perf_counter()
    results: List[Dict[str, Any]] = []
    failed_stage: Optional[str] = None

    for spec in specs:
        base = {"stage": spec.name, "owner": spec.owner, "description": spec.description}
        if failed_stage is not None:
            log.log(spec.name, "STAGE_SKIPPED", SKIPPED, details={"reason": f"upstream stage '{failed_stage}' failed"})
            results.append({**base, "status": SKIPPED, "duration_s": 0.0,
                            "error": f"skipped: upstream stage '{failed_stage}' failed"})
            continue
        log.log(spec.name, "STAGE_STARTED", "RUNNING", details={"owner": spec.owner})
        t0 = time.perf_counter()
        try:
            if spec.name == inject_failure:
                raise StageFailed(f"injected failure at '{spec.name}' (--inject-failure)")
            output = spec.run(ctx) or {}
        except Exception as exc:  # a stage must never take the runner down; it is recorded and the flow stops
            duration = round(time.perf_counter() - t0, 3)
            error = f"{type(exc).__name__}: {exc}"
            failed_stage = spec.name
            log.log(spec.name, "STAGE_FAILED", FAILED, details={"error": error, "duration_s": duration})
            results.append({**base, "status": FAILED, "duration_s": duration, "error": error})
            if debug:
                traceback.print_exc()
            continue
        duration = round(time.perf_counter() - t0, 3)
        ctx.outputs[spec.name] = output
        log.log(spec.name, "STAGE_COMPLETED", SUCCESS, details={"duration_s": duration})
        results.append({**base, "status": SUCCESS, "duration_s": duration, "output": output})

    report: Dict[str, Any] = {
        "flow_run_id": ctx.flow_run_id,
        "dataset_version": dataset_version,
        "as_of_timestamp": ctx.as_of_iso,
        "started_at": started_at,
        "finished_at": _utc_now(),
        "duration_s": round(time.perf_counter() - t_flow, 3),
        "success": failed_stage is None,
        "failed_stage": failed_stage,
        "stages": results,
    }
    # The full feature report (every feature value + audits) is the Member 4 evidence file.
    feature_report = ctx.state.get("feature_report")

    logs_dir = project_root / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    (logs_dir / "pipeline_flow_report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    if save_evidence:
        ev_dir = project_root / "evidence" / "pipeline"
        ev_dir.mkdir(parents=True, exist_ok=True)
        (ev_dir / "flow_report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        if feature_report is not None:
            (ev_dir / "feature_report.json").write_text(json.dumps(feature_report, indent=2, default=str), encoding="utf-8")
    return report


def _print_report(report: Dict[str, Any]) -> None:
    bar = "=" * 92
    print(bar)
    print(f"L&D PLATFORM - END-TO-END FLOW   run={report['flow_run_id']}   dataset={report['dataset_version']}   "
          f"as_of={report['as_of_timestamp']}")
    print(bar)
    print(f"{'#':<3}{'Stage':<26}{'Owner':<22}{'Status':<9}{'Secs':>7}  Key result")
    print("-" * 92)
    for i, st in enumerate(report["stages"], start=1):
        print(f"{i:<3}{st['stage']:<26}{st['owner']:<22}{st['status']:<9}{st['duration_s']:>7.2f}  {_headline(st)}")
    print("-" * 92)
    outputs = {s["stage"]: s.get("output", {}) for s in report["stages"]}
    feats = outputs.get("feature_store", {}).get("features", {})
    if feats:
        print(f"{'Emp':<8}{'Track':<12}{'Match':<7}{'Gaps':<6}{'WkHrs':<7}{'Urgency':<10}Prerequisite order")
        for eid, f in feats.items():
            print(f"{eid:<8}{f['scenario_type']:<12}{str(f['skill_match_rate']):<7}{f['missing_skill_count']:<6}"
                  f"{f['weekly_available_learning_hours']:<7}{f['ramp_up_urgency']:<10}{' -> '.join(f['prerequisite_order'])}")
        for eid, reason in outputs["feature_store"]["blocked_employees"].items():
            print(f"{eid:<8}BLOCKED   {reason}")
        print("-" * 92)
    verdict = "PASS - all stages succeeded" if report["success"] else f"FAIL - stopped at '{report['failed_stage']}'"
    print(f"RESULT: {verdict}   ({report['duration_s']:.2f}s)   report: logs/pipeline_flow_report.json")
    print(bar)


def _headline(stage: Dict[str, Any]) -> str:
    if stage["status"] != SUCCESS:
        return stage.get("error", "")[:60]
    out = stage.get("output", {})
    name = stage["stage"]
    if name == "preflight":
        return f"{out['raw_sources_found']}/27 sources, config + schemas OK"
    if name == "ingestion_quality_gate":
        return (f"{out['sources_ingested']} sources, {out['bronze_records']} bronze, "
                f"{out['quarantined_records']} quarantined")
    if name == "governance_checkpoint":
        return (f"sealed={all(out['read_boundary_sealed'].values())}, "
                f"ready={len(out['ready_employee_ids'])}, not_ready={sorted(out['not_ready'])}")
    if name == "feature_store":
        return f"{len(out['materialized_employee_ids'])} materialised, audits={all(out['audits'].values())}"
    if name == "schedule_event_refresh":
        if not out.get("events_processed"):
            return "no DS23 schedule-change event pending at this as-of"
        return (f"{out['employee_id']} {out['event_id']}: {out['weekly_hours_without_event']}h -> "
                f"{out['weekly_hours_after']}h/wk on {str(out['refresh_as_of_timestamp'])[:10]}")
    if name == "plan_generation":
        no_plan = ", ".join(f"{e}:{r}" for e, r in sorted(out["not_applicable"].items())) or "none"
        return f"{out['plans_generated']} draft plans ({out['plans_new']} new), no plan: {no_plan}"
    if name == "schedule_event_listener":
        return (f"{out['events_seen']} event(s): {len(out['revisions_pending_review'])} revision(s) awaiting approval, "
                f"{len(out['awaiting_plan_approval'])} awaiting plan approval")
    if name == "observability":
        fired = ", ".join(t["trigger"] for t in out["drift_triggers"]) or "none"
        return f"manifest {out['reproducibility_hash'][:12]} @ {out['code_commit']}, drift triggers: {fired}"
    return ""


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run the full L&D platform flow: ingestion -> governance -> features.")
    parser.add_argument("--project-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--dataset-version", default="v2.0.0")
    parser.add_argument("--as-of", default=None, help=f"UTC cutoff (default {DEFAULT_DEMO_AS_OF}).")
    parser.add_argument("--generate-data", action="store_true",
                        help="Create the synthetic DS01-DS27 dataset if data/raw_sources is empty.")
    parser.add_argument("--save-evidence", action="store_true", help="Also write evidence/pipeline/*.json.")
    parser.add_argument("--inject-failure", choices=[s.name for s in DEFAULT_STAGES], default=None,
                        help="Force the named stage to fail (failure-recovery demo). Downstream stages are SKIPPED "
                             "and the run exits 1. Re-running without this flag is a safe replay.")
    parser.add_argument("--debug", action="store_true", help="Print the traceback of a failed stage.")
    parser.add_argument("--demo-failures", action="store_true",
                        help="Also inject a simulated transient DS20 outage (retried) and a corrupt feed (dead-letter "
                             "queue) to demonstrate error handling. Off by default so normal runs are clean.")
    args = parser.parse_args(argv)

    try:
        report = run_flow(
            args.project_root, dataset_version=args.dataset_version, as_of=args.as_of,
            generate_data=args.generate_data, save_evidence=args.save_evidence, debug=args.debug,
            demo_failures=args.demo_failures, inject_failure=args.inject_failure,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _print_report(report)
    return 0 if report["success"] else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
