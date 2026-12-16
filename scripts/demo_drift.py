"""Simulated drift scenarios: each drift trigger is forced with synthetic signals and must fire only when intended.

Run from the repository root:  python -m scripts.demo_drift
Writes evidence/drift/drift_simulation.json. Thresholds come from config/metrics_config.yaml.
Synthetic inputs only; no pipeline data is modified.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Sequence

import yaml

from src.observability.drift import UNVERIFIED_PREFIX, DriftThresholds, evaluate_drift
from src.observability.versioning import compare_manifests

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "evidence" / "drift" / "drift_simulation.json"

UNVERIFIED_SKILLS = ["Rust", "Zig", "Mojo", "Solidity", "Elixir", "Haskell", "Julia", "Crystal", "Nim"]


def _plans(count: int, unverified: Sequence[str] = ()) -> Dict[str, Dict[str, Any]]:
    """Synthetic plan rows keyed by employee; warnings carry the unverified-skill marker the monitor reads."""
    return {
        f"EMP{100 + i}": {"warnings": [f"{UNVERIFIED_PREFIX}{skill}" for skill in unverified] if i == 0 else []}
        for i in range(count)
    }


def _events(revised: List[str]) -> List[Dict[str, Any]]:
    return [{"employee_id": emp, "revision_status": "pending_review"} for emp in revised]


def _manifest(rule_version: str, plans: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Minimal manifest shape read by compare_manifests (same keys as build_manifest output)."""
    return {
        "reproducibility_hash": f"hash-{rule_version}",
        "versions": {"dataset_version": "DS-2026-12", "feature_version": "F1", "rule_version": rule_version},
        "plans": {emp: {"rule_version": rule_version, "plan_id": f"PLAN-{emp}"} for emp in plans},
    }


def main() -> None:
    config = yaml.safe_load((ROOT / "config" / "metrics_config.yaml").read_text(encoding="utf-8"))
    thresholds = DriftThresholds.from_config(config)
    plans_all = _plans(4)
    scenarios: List[Dict[str, Any]] = []

    def run(name: str, expected: List[str], **signals: Any) -> None:
        fired = evaluate_drift(thresholds, **signals)
        observed = sorted(t["trigger"] for t in fired)
        scenarios.append({
            "scenario": name,
            "expected_triggers": sorted(expected),
            "fired_triggers": observed,
            "passed": observed == sorted(expected),
            "details": fired,
        })

    run("clean_baseline", [], plans=plans_all, events=[])

    run("new_tech_stack_at_limit", [], plans=_plans(4, UNVERIFIED_SKILLS[:8]), events=[])
    run("new_tech_stack_over_limit", ["NEW_TECH_STACK_SKILLS"],
        plans=_plans(4, UNVERIFIED_SKILLS), events=[])

    run("schedule_slippage", ["SCHEDULE_SLIPPAGE"],
        plans=plans_all, events=_events(["EMP100", "EMP101", "EMP102"]))
    run("recurrent_slippage_at_limit", [], plans=plans_all, events=[],
        revisions_per_employee={"EMP101": 2})
    run("recurrent_slippage_over_limit", ["RECURRENT_SLIPPAGE"], plans=plans_all, events=[],
        revisions_per_employee={"EMP101": 3})

    run("plan_relevance_drop", ["PLAN_RELEVANCE_DROP"], plans=plans_all, events=[], observed_relevance=0.85)
    run("plan_relevance_at_floor", [], plans=plans_all, events=[], observed_relevance=0.90)

    previous = _manifest("R1", plans_all)
    current = _manifest("R2", plans_all)
    comparison = compare_manifests(previous, current)
    version_changes = comparison["changed_versions"]
    run("definition_version_change", ["DEFINITION_VERSION_CHANGE"],
        plans=plans_all, events=[], version_changes=version_changes)

    payload = {
        "thresholds": thresholds.__dict__,
        "scenarios": scenarios,
        "manifest_comparison": comparison,
        "all_passed": all(s["passed"] for s in scenarios),
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    for s in scenarios:
        print(f"{'PASS' if s['passed'] else 'FAIL'}  {s['scenario']:<30} fired={s['fired_triggers']}")
    print(f"All scenarios passed: {payload['all_passed']}. Output: {OUTPUT}")


if __name__ == "__main__":
    main()
