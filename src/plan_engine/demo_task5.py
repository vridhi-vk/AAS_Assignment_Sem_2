"""Task 5 demo on mock fixtures (standalone engine): plans, evaluation criteria and event-driven recalculation.

For the integrated run on real Silver data see ``src.demo_task5_integrated``.

Run from the repository root:  python -m src.demo_task5
Writes JSON and a before/after comparison to data/outputs/task5/.
"""

from __future__ import annotations

import json
from pathlib import Path

from src.plan_engine.common.contracts import Plan, ScheduleRevision, to_dict
from src.plan_engine.common.fixtures import load_clean_bundle, load_event, load_features
from src.plan_engine.learning_plan import build_draft_plan
from src.plan_engine.scheduling.event_processor import ScheduleEventProcessor
from src.plan_engine.scheduling.scheduler import check_prerequisite_compliance
from src.plan_engine.scheduling.state_store import PlanStateStore

CASES = [("EMP101", "EVT-001"), ("EMP102", "EVT-002"), ("EMP103", "EVT-003")]
OUTPUT_DIR = Path(__file__).resolve().parents[2] / "data" / "outputs" / "task5"


def _plan_table(plan: Plan) -> list[str]:
    rows = ["| # | Module | Hours | Prereqs | Start | End | Evaluation | Reviewer | Pass |", "|---|---|---|---|---|---|---|---|---|"]
    for m in sorted(plan.modules, key=lambda x: x.order):
        reviewer = (m.rubric.reviewer_id if m.rubric else None) or "-"
        threshold = f"{m.rubric.pass_threshold:g}" if m.rubric else "-"
        rows.append(
            f"| {m.order} | {m.module_id} | {m.duration_hours:g} | {', '.join(m.prerequisite_module_ids) or '-'} "
            f"| {m.planned_start} | {m.planned_end} | {m.evaluation_date} | {reviewer} | {threshold} |"
        )
    return rows


def _write(name: str, payload: object) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / name).write_text(json.dumps(payload, indent=2), encoding="utf-8")


def main() -> None:
    store = PlanStateStore(":memory:")
    reviewers = load_clean_bundle("EMP101").reviewers
    processor = ScheduleEventProcessor(store, reviewers)
    report: list[str] = ["# Task 5 sample outputs: before vs after schedule disruption", ""]

    for employee_id, event_id in CASES:
        clean = load_clean_bundle(employee_id)
        features = load_features(employee_id)

        plan = build_draft_plan(features, clean)
        store.save_plan(plan)
        store.save_availability(clean.availability)
        _write(f"{employee_id}_plan_v1_schedule_v1.json", to_dict(plan))

        # Human review is simulated here; the system itself never approves a plan.
        store.set_approval(plan.plan_id, plan.plan_version, "under_review", "L&D-PARTNER-01", "submitted")
        store.set_approval(plan.plan_id, plan.plan_version, "active", "MANAGER001", "demo approval")

        event = load_event(event_id)
        outcome = processor.process(event)
        revision: ScheduleRevision = outcome.revision  # type: ignore[assignment]
        assert revision is not None, outcome
        _write(f"{employee_id}_schedule_revision_{event_id}.json", to_dict(revision))

        report += [
            f"## {employee_id} ({plan.scenario_type}), event {event_id} ({event.event_type}, {event.reason_code})",
            "",
            f"Plan `{plan.plan_id}` draft, schedule v{plan.schedule_version}, feasible={plan.feasible}, "
            f"prerequisite_compliance={check_prerequisite_compliance(plan)}, warnings={plan.warnings or 'none'}",
            "",
            "**Before**",
            "",
            *_plan_table(plan),
            "",
            f"**After** (schedule v{revision.schedule_version}, status={revision.status}, "
            f"feasible={revision.feasible}, latency={outcome.latency_ms:.1f} ms, "
            f"prerequisite_compliance={check_prerequisite_compliance(revision.revised_plan)})",  # type: ignore[arg-type]
            "",
            *_plan_table(revision.revised_plan),  # type: ignore[arg-type]
            "",
            f"Warnings: {revision.warnings or 'none'}",
            "",
        ]
        print(
            f"{employee_id}: {len(plan.modules)} modules | event {event_id} -> "
            f"{revision.status}, {len(revision.timeline_diff)} modules shifted, {outcome.latency_ms:.1f} ms"
        )

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "before_after_comparison.md").write_text("\n".join(report), encoding="utf-8")
    print(f"Outputs written to {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
