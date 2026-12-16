"""Integrated Task 5 demo: the real flow (M2 -> M3 -> M4) feeds plan generation and the live schedule listener.

Run from the repository root:  python -m scripts.demo_task5_integrated
Uses a scratch project (nothing under data/ is modified except data/outputs/task5_integrated).
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from src.data_governance.composition import build_secured_application
from src.data_governance.secure_access import Identity
from src.feature_engineering.common import DEFAULT_DEMO_AS_OF, parse_utc_timestamp
from src.plan_engine.common.contracts import to_dict
from src.plan_engine.stage import build_plan_service
from src.run_pipeline import run_flow

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT / "data" / "outputs" / "task5_integrated"
AS_OF = parse_utc_timestamp(DEFAULT_DEMO_AS_OF)
EMPLOYEES = ["EMP101", "EMP102", "EMP103", "EMP104"]


def _write(name: str, payload: object) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / name).write_text(json.dumps(payload, indent=2), encoding="utf-8")


def main() -> None:
    scratch = Path(tempfile.mkdtemp(prefix="task5_integrated_"))
    try:
        for folder in ("schemas", "config"):
            shutil.copytree(ROOT / folder, scratch / folder)
        flow = run_flow(scratch, generate_data=True, as_of=DEFAULT_DEMO_AS_OF)
        for stage in flow["stages"]:
            print(f"{stage['stage']}: {stage['status']}")
        if not flow["success"]:
            raise SystemExit("flow failed; see logs in the scratch project")

        plan_stage = next(s for s in flow["stages"] if s["stage"] == "plan_generation")["output"]
        report = ["# Task 5 integrated run (governed M4 features)", ""]
        for employee_id, reason in plan_stage["not_applicable"].items():
            print(f"{employee_id}: no plan ({reason})")
            report.append(f"- {employee_id}: no plan, reason `{reason}`")

        app = build_secured_application(scratch)
        service = build_plan_service(app, scratch)
        for employee_id in sorted(plan_stage["plans"]):
            plan = service.create_draft_plan(employee_id, AS_OF).plan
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

