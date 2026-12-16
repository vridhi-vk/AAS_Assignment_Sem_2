from __future__ import annotations

from .artifacts import export_member4_artifacts
from .common import REPO_ROOT, DEFAULT_DEMO_AS_OF, parse_utc_timestamp
from .stage import build_feature_service, build_report, materialize_and_audit, refresh_for_schedule_events

import argparse
import json
from pathlib import Path
from typing import Any, Dict, Optional, Sequence



from src.data_governance.composition import build_secured_application


# =============================================================================
# 12. END-TO-END DEMO & BUILT-IN SELF-TEST RUNNER
# =============================================================================

def run_member4_demo(project_root: Path = REPO_ROOT, save_evidence: bool = True) -> Dict[str, Any]:
    """
    Standalone Member 4 run: builds its own M2 -> M3 secured application, ingests DS01..DS27, then runs the
    Member 4 stage functions (the same ones ``python -m src.run_pipeline`` calls):
      - Cases 1-3 (EMP101, EMP102, EMP103) feature vectors & prerequisite DAGs
      - Case 4 (EMP104) quarantined & blocked from the Feature Store
      - Offline vs Online zero-skew parity audit, point-in-time / post-outcome leakage audit,
        counterfactual shift & leave fairness audit
      - Event-driven schedule capacity refresh from the DS23 events in the data (EMP101 release crunch)
    """
    as_of_dt = parse_utc_timestamp(DEFAULT_DEMO_AS_OF)
    assert as_of_dt is not None

    app = build_secured_application(project_root)
    ingestion_summary = app.run(dataset_version="v2.0.0", as_of=as_of_dt)

    service = build_feature_service(app, ingestion_summary, project_root, dataset_version="v2.0.0")
    materialization = materialize_and_audit(
        service, as_of_timestamp=DEFAULT_DEMO_AS_OF, dataset_version="v2.0.0",
        employee_ids=["EMP101", "EMP102", "EMP103", "EMP104"],
    )
    schedule_diff = refresh_for_schedule_events(
        service, as_of_timestamp=DEFAULT_DEMO_AS_OF, dataset_version="v2.0.0",
        employee_ids=sorted(materialization["materialized"]),
    )
    report = build_report(
        service, ingestion_summary, as_of_timestamp=DEFAULT_DEMO_AS_OF, dataset_version="v2.0.0",
        materialization=materialization, schedule_refresh=schedule_diff,
    )

    if save_evidence:
        ev_dir = project_root / "evidence" / "member4"
        ev_dir.mkdir(parents=True, exist_ok=True)
        (ev_dir / "feature_store_demo_output.json").write_text(
            json.dumps(report, indent=2),
            encoding="utf-8",
        )

    return report


def _print_demo_summary(report: Dict[str, Any]) -> None:
    print("=" * 84)
    print("MEMBER 4: FEATURE ENGINEERING & UNIFIED FEATURE STORE - END-TO-END DEMO")
    print("=" * 84)
    print(f"Run ID              : {report['run_id']}")
    print(f"Feature Version     : {report['feature_version']} (transform_hash={report['transformation_hash']})")
    print(f"As-Of Cutoff (UTC)  : {report['as_of_timestamp']}")
    print("-" * 84)
    print(
        f"{'Emp':<8} {'Track':<11} {'Match':<7} {'Gaps':<5} {'GapScr':<7} {'WkHrs':<6} "
        f"{'MinHr':<6} {'Urgency':<9} {'Module Prerequisite DAG'}"
    )
    print("-" * 84)
    for eid, f in report["materialized_features"].items():
        dag = " -> ".join(f["prerequisite_order"])
        print(
            f"{eid:<8} {f['scenario_type']:<11} {str(f['skill_match_rate']):<7} "
            f"{f['missing_skill_count']:<5} {f['weighted_competency_gap_score']:<7.1f} "
            f"{f['weekly_available_learning_hours']:<6.1f} {f['min_upcoming_weekly_hours']:<6.1f} "
            f"{f['ramp_up_urgency']:<9} {dag}"
        )
    print("-" * 84)
    print("BLOCKED / QUARANTINED EMPLOYEES (Zero Feature Store Pollution):")
    for eid, reason in report["blocked_employees"].items():
        print(f"  [BLOCKED] {eid}: {reason}")
    print("-" * 84)
    aud = report["audits"]
    print("AUTOMATED SAFEGUARD VERIFICATION:")
    print(f"  [T05] Offline vs Online Zero-Skew Parity : {'PASS' if aud['offline_online_parity']['passed'] else 'FAIL'}")
    print(f"  [T05] Point-in-Time & Post-Outcome Guard : {'PASS' if aud['temporal_leakage_prevention']['passed'] else 'FAIL'} "
          f"(outcome-perturbation invariant={aud['temporal_leakage_prevention']['outcome_perturbation_invariant']})")
    print(
        f"  [T06] Shift & Leave Counterfactual Bias  : {'PASS' if aud['counterfactual_fairness']['passed'] else 'FAIL'} "
        f"(shift_diff={aud['counterfactual_fairness']['max_shift_score_diff_pp']} pp, "
        f"leave_diff={aud['counterfactual_fairness']['max_leave_score_diff_pp']} pp)"
    )
    ev = report["event_driven_schedule_refresh_demo"]
    print("-" * 84)
    if not ev.get("events_processed"):
        print("EVENT-DRIVEN CAPACITY REFRESH: no DS23 schedule-change event pending at this as-of")
    else:
        print(
            f"EVENT-DRIVEN CAPACITY REFRESH ({ev['employee_id']} | {ev['event_id']} @ {ev['as_of_timestamp']}):\n"
            f"  Baseline plan                    : {ev['old_weekly_available_learning_hours']} h/week "
            f"(as of {ev['old_as_of_timestamp']})\n"
            f"  Same day, without the event      : {ev['weekly_hours_without_event_at_same_as_of']} h/week, "
            f"{ev['weeks_without_event_at_same_as_of']} weeks to finish\n"
            f"  Same day, with the event         : {ev['new_weekly_available_learning_hours']} h/week, "
            f"{ev['new_estimated_weeks_effective']} weeks to finish ({ev['event_isolated_effect_weeks']:+} weeks)\n"
            f"  Competency Invariance            : {'VERIFIED (0.0 delta)' if ev['competency_scores_invariant'] else 'VIOLATED'}"
        )
    print("=" * 84)


def run_self_test(project_root: Path = REPO_ROOT) -> None:
    """Quick built-in assertions for rapid local validation without pytest."""
    report = run_member4_demo(project_root=project_root, save_evidence=False)
    assert set(report["materialized_features"].keys()) == {"EMP101", "EMP102", "EMP103"}
    assert "EMP104" in report["blocked_employees"]
    assert report["audits"]["offline_online_parity"]["passed"] is True
    assert report["audits"]["temporal_leakage_prevention"]["passed"] is True
    assert report["audits"]["counterfactual_fairness"]["passed"] is True
    assert report["event_driven_schedule_refresh_demo"]["competency_scores_invariant"] is True
    assert report["event_driven_schedule_refresh_demo"]["new_weekly_available_learning_hours"] == 1.5
    print("[SELF-TEST PASS] All Section 4 feature, store, skew, leakage, fairness & quarantine assertions succeeded!")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Member 4: Feature Engineering & Unified Feature Store CLI")
    parser.add_argument("--demo", action="store_true", help="Run full M2->M3->M4 demo and write evidence JSON.")
    parser.add_argument("--self-test", action="store_true", help="Run built-in assertions across all safeguards.")
    parser.add_argument(
        "--export-artifacts",
        action="store_true",
        help="Export schemas/feature_registry.json and schemas/feature_store_schema.sql.",
    )
    args = parser.parse_args(argv)

    if not (args.demo or args.self_test or args.export_artifacts):
        args.demo = True

    if args.export_artifacts:
        exported = export_member4_artifacts(REPO_ROOT)
        print("Exported Member 4 artifacts:")
        for key, rel_path in exported.items():
            print(f"  - {key}: {rel_path}")

    if args.demo:
        report = run_member4_demo(REPO_ROOT, save_evidence=True)
        _print_demo_summary(report)

    if args.self_test:
        run_self_test(REPO_ROOT)

    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())