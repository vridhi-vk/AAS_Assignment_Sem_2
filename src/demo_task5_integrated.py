"""Integrated Task 5 demo: real ingestion -> RBAC-guarded Silver reads -> plans -> live schedule event.

Run from the repository root:  python -m src.demo_task5_integrated
Uses a scratch copy of the synthetic sources (nothing under data/ is modified except data/outputs/task5_integrated).
"""

from __future__ import annotations

import json
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from src.common.contracts import to_dict
from src.composition import build_secured_application
from src.ingestion.generate_synthetic_data import write_synthetic_dataset
from src.integration.service import LearningPlanService
from src.integration.silver_adapter import PlanningNotApplicable
from src.quality_governance.secure_access import Identity

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT / "data" / "outputs" / "task5_integrated"
AS_OF = datetime(2026, 12, 4, 3, 30, tzinfo=timezone.utc)
EMPLOYEES = ["EMP101", "EMP102", "EMP103", "EMP104"]
PLANNER = Identity("LD_PARTNER", "LD-PLAN-ENGINE")


def _write(name: str, payload: object) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / name).write_text(json.dumps(payload, indent=2), encoding="utf-8")


def main() -> None:
    scratch = Path(tempfile.mkdtemp(prefix="task5_integrated_"))
    try:
        shutil.copytree(ROOT / "schemas", scratch / "schemas")
        write_synthetic_dataset(scratch / "data" / "raw_sources")
        app = build_secured_application(scratch)
        summary = app.run(as_of=AS_OF)
        print(f"Ingestion complete: {summary['silver_loaded_counts']}")

        service = LearningPlanService(app.access, app.pipeline.oltp, PLANNER)
        plans = {}
        report = ["# Task 5 integrated run (real Silver data)", ""]
        for employee_id in EMPLOYEES:
            try:
                result = service.create_draft_plan(employee_id, AS_OF)
            except PlanningNotApplicable as exc:
                print(f"{employee_id}: no plan ({exc.reason})")
                report.append(f"- {employee_id}: no plan, reason `{exc.reason}`")
                continue
            plan = result.plan
            plans[employee_id] = plan
            service.submit_for_review(plan, "L&D-PARTNER-01", "submitted")
            service.activate_plan(plan, "MANAGER001", "demo approval (human)")
            _write(f"{employee_id}_plan.json", to_dict(plan))
            stored = app.access.get_plan(Identity("ADMIN", "ADMIN-1"), plan.plan_id)
            print(
                f"{employee_id}: {len(plan.modules)} modules, feasible={plan.feasible}, "
                f"warnings={plan.warnings or 'none'}, M2 status={stored['plan']['status']}"
            )
            report.append(f"- {employee_id}: {len(plan.modules)} modules, warnings {plan.warnings or 'none'}")

        for event in service.pending_events("EMP101", AS_OF):
            outcome = service.process_event(event)
            revision = outcome.revision
            print(f"EMP101 event {event.event_id}: {outcome.status}, {outcome.latency_ms:.1f} ms")
            if revision is not None:
                _write(f"EMP101_revision_{event.event_id}.json", to_dict(revision))
                if revision.status != "infeasible":
                    service.approve_revision(event.event_id, "MANAGER-501", "demo approval (human)")
                    print(f"  revision v{revision.schedule_version} approved and applied to M2")

        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUTPUT_DIR / "summary.md").write_text("\n".join(report), encoding="utf-8")
        print(f"Outputs written to {OUTPUT_DIR}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    main()
