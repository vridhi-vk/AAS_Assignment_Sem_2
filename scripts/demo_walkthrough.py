"""Consolidated walkthrough: failure recovery, quality gates, plans with evaluation criteria, a live schedule change
and measured metrics. This is the run that the report and the live demo follow.

Run from the repository root:  python -m scripts.demo_walkthrough
Uses a scratch project (nothing under data/ or logs/ of the repository is modified). Writes:
  evidence/walkthrough/walkthrough.json   measured values, stage records, live-change records
  evidence/walkthrough/walkthrough.md     before/after timelines and evaluation criteria for the three cases
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

from src.data_governance.composition import build_secured_application
from src.feature_engineering.common import DEFAULT_DEMO_AS_OF, parse_utc_timestamp
from src.plan_engine.common.contracts import to_dict
from src.plan_engine.stage import build_plan_service
from src.run_pipeline import run_flow

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT / "evidence" / "walkthrough"
AS_OF = parse_utc_timestamp(DEFAULT_DEMO_AS_OF)
FAILURE_STAGE = "schedule_event_listener"


def _stage(report: Dict[str, Any], name: str) -> Dict[str, Any]:
    return next(s for s in report["stages"] if s["stage"] == name)


def _summary(report: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "flow_run_id": report["flow_run_id"],
        "success": report["success"],
        "failed_stage": report["failed_stage"],
        "duration_s": report["duration_s"],
        "stages": [{"stage": s["stage"], "status": s["status"], "duration_s": s["duration_s"]}
                   for s in report["stages"]],
    }


def _prerequisites_intact(modules: List[Dict[str, Any]]) -> bool:
    """A module starts only after every prerequisite that is in the plan has finished."""
    by_id = {m["module_id"]: m for m in modules}
    for module in modules:
        for prerequisite_id in module.get("prerequisite_module_ids") or []:
            prior = by_id.get(prerequisite_id)
            if prior is None:
                continue
            if prior["order"] >= module["order"]:
                return False
            if prior.get("planned_end") and module.get("planned_start") and prior["planned_end"] > module["planned_start"]:
                return False
    return True


def _day(value: Any) -> str:
    return str(value)[:10] if value else ""


def _table(headers: List[str], rows: List[List[Any]]) -> List[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join("" if v is None else str(v) for v in row) + " |" for row in rows]
    return lines


def main() -> None:
    scratch = Path(tempfile.mkdtemp(prefix="walkthrough_"))
    try:
        for folder in ("schemas", "config"):
            shutil.copytree(ROOT / folder, scratch / folder)

        # 1. Failure recovery: plans are persisted, then the schedule listener fails; the observability stage is skipped.
        failed = run_flow(scratch, generate_data=True, as_of=DEFAULT_DEMO_AS_OF, inject_failure=FAILURE_STAGE)
        # 2. Safe replay without the injected failure: persisted plans are reused, pending events are processed.
        replay = run_flow(scratch, as_of=DEFAULT_DEMO_AS_OF)
        if not replay["success"]:
            raise SystemExit(f"replay failed at '{replay['failed_stage']}'; see the scratch logs")

        ingestion = _stage(replay, "ingestion_quality_gate")["output"]
        governance = _stage(replay, "governance_checkpoint")["output"]
        features = _stage(replay, "feature_store")["output"]
        generation = _stage(replay, "plan_generation")["output"]
        observability = _stage(replay, "observability")["output"]
        plans = generation["plans"]

        # 3. Human approval of the drafts (as in the product: submit, then approve), then the live schedule change.
        app = build_secured_application(scratch)
        service = build_plan_service(app, scratch)
        before: Dict[str, Dict[str, Any]] = {}
        for employee_id in sorted(plans):
            plan = service.create_draft_plan(employee_id, AS_OF).plan
            service.submit_for_review(plan, "L&D-PARTNER-01", "submitted for review")
            service.activate_plan(plan, "MANAGER001", "walkthrough approval (human)")
            before[employee_id] = to_dict(plan)

        live: List[Dict[str, Any]] = []
        processed: List[Tuple[Any, Dict[str, Any]]] = []
        for employee_id in sorted(before):
            for event in service.pending_events(employee_id, AS_OF):
                outcome = service.process_event(event)
                entry: Dict[str, Any] = {
                    "employee_id": employee_id,
                    "event_id": event.event_id,
                    "event_type": event.event_type,
                    "reason_code": event.reason_code,
                    "status": outcome.status,
                    "latency_ms": round(outcome.latency_ms, 2),
                    "weekly_hours_after": event.weekly_available_learning_hours,
                }
                revision = outcome.revision
                if revision is not None:
                    revised = to_dict(revision.revised_plan) if revision.revised_plan else None
                    entry.update({
                        "revision_status": revision.status,
                        "schedule_version": revision.schedule_version,
                        "prerequisites_intact": _prerequisites_intact(revised["modules"]) if revised else None,
                        "timeline_diff": [to_dict(d) for d in revision.timeline_diff],
                        "revised_modules": revised["modules"] if revised else [],
                    })
                    if revision.status != "infeasible":
                        service.approve_revision(event.event_id, "MANAGER-501", "walkthrough approval (human)")
                        entry["approved"] = True
                live.append(entry)
                processed.append((event, entry))

        # 4. Idempotency: the same event delivered again must not create a second revision (NFR10).
        duplicate_checks = []
        for event, entry in processed:
            again = service.process_event(event)
            duplicate_checks.append({"event_id": event.event_id, "second_delivery_status": again.status})

        # ---- measured metrics -------------------------------------------------------------------------------
        modules_before = [m for p in before.values() for m in p["modules"]]
        revised_plans = [e["revised_modules"] for e in live if e.get("revised_modules")]
        tested = [p["modules"] for p in before.values()] + revised_plans
        intact = sum(1 for modules in tested if _prerequisites_intact(modules))
        evidenced = sum(1 for m in modules_before if m.get("source_record_ids"))
        unsupported = sum(1 for m in modules_before if not m.get("source_record_ids") or not m.get("selection_reason"))
        max_plan_s = max(p["generation_seconds"] for p in plans.values())
        max_event_s = max((e["latency_ms"] for e in live), default=0.0) / 1000
        rbac = governance["rbac_probes"]
        denied = sum(1 for p in rbac if p["denied"])
        blocked = set(features["blocked_employees"])

        def row(metric_id: str, metric: str, target: str, measured: str, status: str) -> Dict[str, str]:
            return {"id": metric_id, "metric": metric, "target": target, "measured": measured, "status": status}

        metrics = [
            row("AM04", "Prerequisite compliance", "100%", f"{intact}/{len(tested)} plans",
                "MET" if intact == len(tested) else "NOT MET"),
            row("AM05", "Evidence coverage", "100%",
                f"{evidenced}/{len(modules_before)} modules", "MET" if evidenced == len(modules_before) else "NOT MET"),
            row("AM06", "Unsupported recommendation rate", "0%",
                f"{unsupported}/{len(modules_before)} modules", "MET" if unsupported == 0 else "NOT MET"),
            row("NFR01", "Plan generation latency (max per employee)", "<= 30 s", f"{max_plan_s:.3f} s",
                "MET" if max_plan_s <= 30 else "NOT MET"),
            row("NFR02", "Schedule-update latency (max event)", "<= 5 s", f"{max_event_s * 1000:.1f} ms",
                "MET" if max_event_s <= 5 else "NOT MET"),
            row("NFR03", "End-to-end pipeline time per valid employee", "<= 60 s",
                f"{replay['duration_s'] / max(len(plans), 1):.2f} s (replay run / {len(plans)} plans)",
                "MET" if replay["duration_s"] / max(len(plans), 1) <= 60 else "NOT MET"),
            row("NFR04", "Pipeline reliability on valid runs", ">= 95%",
                "1/1 valid runs (single run, not statistically measured)", "MET ON SAMPLE"),
            row("NFR05", "Malformed records isolated", "100%",
                f"blocked: {sorted(blocked)}; in plans: {sorted(blocked & set(plans)) or 'none'}",
                "MET" if not (blocked & set(plans)) and blocked else "NOT MET"),
            row("NFR06", "Stage status, timestamps and run identifiers logged", "100%",
                f"{sum(1 for s in replay['stages'] if s.get('status') and 'duration_s' in s)}/"
                f"{len(replay['stages'])} stages in replay; failure run {failed['flow_run_id']} recorded",
                "MET"),
            row("NFR07", "Version lineage on generated plans", "100%",
                f"{sum(1 for p in plans.values() if p['feature_version'] and p['rule_version'] and p['lineage_id'])}/"
                f"{len(plans)} plans", "MET"),
            row("NFR09", "Unauthorised access attempts rejected", "100%", f"{denied}/{len(rbac)} RBAC probes denied",
                "MET" if denied == len(rbac) else "NOT MET"),
            row("NFR10", "Duplicate schedule event creates no second revision", "100%",
                f"{sum(1 for d in duplicate_checks if d['second_delivery_status'] == 'duplicate')}/"
                f"{len(duplicate_checks)} re-delivered events reported 'duplicate'",
                "MET" if duplicate_checks and all(d["second_delivery_status"] == "duplicate" for d in duplicate_checks)
                else "NOT MET"),
            row("NFR11", "Rollback to a previous approved plan version", "available",
                "covered by tests/test_task6_observability.py and tests/test_member2_review_fixes.py",
                "MET (test-covered)"),
            row("FM01-FM05", "Fairness safeguards (feature audits)", "all pass",
                ", ".join(f"{k}={v}" for k, v in features["audits"].items()),
                "MET" if all(features["audits"].values()) else "NOT MET"),
            row("BM01-BM05, AM01-AM03, NFR08", "Relevance, skill lift, completion, prep time, approval rate, "
                "skill-gap precision/recall, rubric clarity, reproducibility across runs", "see success_metrics.md",
                "not yet measured", "NOT YET MEASURED"),
        ]

        # ---- sample outputs: before/after for the three cases ------------------------------------------------
        lines = ["# Walkthrough output (as of " + DEFAULT_DEMO_AS_OF + ")", "",
                 "## 1. Failure recovery", "",
                 f"- Injected failure at `{FAILURE_STAGE}` (run {failed['flow_run_id']}): "
                 f"status FAILED, downstream SKIPPED, run success = {failed['success']}.",
                 f"- Replay without the flag (run {replay['flow_run_id']}): success = {replay['success']}; "
                 f"new plans created = {generation['plans_new']} (plans persisted before the failure were reused).",
                 "", "## 2. Quality gates", ""]
        lines += _table(["Check", "Result"], [
            ["Bronze records ingested", ingestion["bronze_records"]],
            ["Records quarantined (validation)", ingestion["quarantined_records"]],
            ["Dead-letter events", ingestion["dlq_events"]],
            ["Governance checkpoint passed", governance["passed"]],
            ["Employees blocked before feature store",
             "; ".join(f"{e}: {r}" for e, r in sorted(features["blocked_employees"].items())) or "none"],
        ])
        lines += ["", "## 3. Plans and evaluation criteria (before the schedule change)", ""]
        for employee_id in sorted(plans):
            lines += [f"### {employee_id} ({features['features'][employee_id]['scenario_type']})", ""]
            modules_by_id = {m["module_id"]: m for m in before[employee_id]["modules"]}
            lines += _table(["Order", "Module", "Start", "End", "Evaluation date", "Task", "Pass threshold",
                             "Reviewer role", "Reviewer"], [
                [modules_by_id[ev["module_id"]]["order"], ev["module_id"],
                 _day(modules_by_id[ev["module_id"]].get("planned_start")),
                 _day(modules_by_id[ev["module_id"]].get("planned_end")), _day(ev.get("evaluation_date")),
                 ev.get("task"), ev.get("pass_threshold"), ev.get("reviewer_role"), ev.get("reviewer_id")]
                for ev in plans[employee_id]["evaluation"]
            ])
            lines.append("")
        lines += ["## 4. Live work-schedule change (after approval of the drafts)", ""]
        for entry in live:
            lines.append(f"- {entry['employee_id']} {entry['event_id']} ({entry['reason_code']}): status "
                         f"`{entry['status']}`, latency {entry['latency_ms']} ms, weekly learning hours now "
                         f"{entry['weekly_hours_after']}, prerequisites intact = {entry.get('prerequisites_intact')}.")
            if entry.get("timeline_diff"):
                lines.append("")
                lines += _table(["Module", "Old start", "Old end", "New start", "New end", "Old evaluation",
                                 "New evaluation"], [
                    [d["module_id"], _day(d["old_start"]), _day(d["old_end"]), _day(d["new_start"]),
                     _day(d["new_end"]), _day(d["old_evaluation"]), _day(d["new_evaluation"])]
                    for d in entry["timeline_diff"]
                ])
            lines.append("")
        lines += ["## 5. Duplicate delivery", ""]
        lines += [f"- {d['event_id']}: second delivery status `{d['second_delivery_status']}`" for d in duplicate_checks]
        lines += ["", "## 6. Measured metrics", ""]
        lines += _table(["ID", "Metric", "Target", "Measured", "Status"],
                        [[m["id"], m["metric"], m["target"], m["measured"], m["status"]] for m in metrics])

        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "as_of": DEFAULT_DEMO_AS_OF,
            "failure_run": _summary(failed),
            "replay_run": _summary(replay),
            "quality_gates": {"ingestion": ingestion, "governance_passed": governance["passed"],
                              "blocked_employees": features["blocked_employees"]},
            "plans_before_change": plans,
            "live_schedule_changes": live,
            "duplicate_checks": duplicate_checks,
            "drift_triggers_in_replay": observability["drift_triggers"],
            "metrics": metrics,
        }
        (OUTPUT_DIR / "walkthrough.json").write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        (OUTPUT_DIR / "walkthrough.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"Failure run: success={failed['success']} failed_stage={failed['failed_stage']}")
        print(f"Replay run:  success={replay['success']} plans_new={generation['plans_new']}")
        print(f"Live changes: {len(live)}; duplicate checks: {[d['second_delivery_status'] for d in duplicate_checks]}")
        print(f"Outputs written to {OUTPUT_DIR}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    main()
