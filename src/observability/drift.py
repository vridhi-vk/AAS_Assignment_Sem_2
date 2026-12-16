"""Drift monitoring and continual-learning triggers.

Every trigger means "a person should investigate and approve a change before it ships". Nothing here edits rules,
features or prompts. Signals are plain values so the monitor does not depend on any member's internals.

Triggers:
  DEFINITION_VERSION_CHANGE    dataset/feature/rule/config version differs from the previous run (JD, rubric or
                               promotion-bar changes arrive as a new dataset or rule version)
  NEW_TECH_STACK_SKILLS        too many skills the feature store could not verify (new stacks, PoCs, JDs)
  SCHEDULE_SLIPPAGE            share of plans hit by schedule-change revisions above the limit
  RECURRENT_SLIPPAGE           one employee repeatedly needing schedule revisions
  PLAN_RELEVANCE_DROP          reviewer-rated relevance below the business floor (supplied after human review)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence

UNVERIFIED_PREFIX = "UNVERIFIED_SKILL_REVIEW_REQUIRED:"


@dataclass(frozen=True)
class DriftThresholds:
    new_unverified_skills_max: int = 8
    schedule_slippage_rate_max: float = 0.30
    recurrent_slippage_events_per_employee_max: int = 2
    plan_relevance_floor: float = 0.90

    @classmethod
    def from_config(cls, config: Mapping[str, Any]) -> "DriftThresholds":
        section = (config or {}).get("drift") or {}
        defaults = cls()
        return cls(**{name: type(getattr(defaults, name))(section.get(name, getattr(defaults, name)))
                      for name in defaults.__dataclass_fields__})


def _trigger(code: str, observed: Any, limit: Any, action: str, detail: str) -> Dict[str, Any]:
    return {"trigger": code, "observed": observed, "limit": limit, "action": action, "detail": detail,
            "auto_release": False}


def evaluate_drift(
    thresholds: DriftThresholds,
    *,
    plans: Mapping[str, Mapping[str, Any]],
    events: Sequence[Mapping[str, Any]],
    version_changes: Optional[Mapping[str, Any]] = None,
    revisions_per_employee: Optional[Mapping[str, int]] = None,
    observed_relevance: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Return the triggers that fired (empty when nothing drifted)."""
    fired: List[Dict[str, Any]] = []

    if version_changes:
        fired.append(_trigger(
            "DEFINITION_VERSION_CHANGE", sorted(version_changes), "no change",
            "review_and_approve_before_release",
            "versions moved since the previous run: " + ", ".join(sorted(version_changes)),
        ))

    unverified = sorted({
        w[len(UNVERIFIED_PREFIX):] for row in plans.values() for w in row.get("warnings", [])
        if w.startswith(UNVERIFIED_PREFIX)
    })
    if len(unverified) > thresholds.new_unverified_skills_max:
        fired.append(_trigger(
            "NEW_TECH_STACK_SKILLS", len(unverified), thresholds.new_unverified_skills_max,
            "extend_skill_catalogue_and_rubrics_after_sme_review", f"unverified skills: {unverified}",
        ))

    if plans:
        revised = {e["employee_id"] for e in events if e.get("revision_status") in {"pending_review", "infeasible"}}
        rate = len(revised & set(plans)) / len(plans)
        if rate > thresholds.schedule_slippage_rate_max:
            fired.append(_trigger(
                "SCHEDULE_SLIPPAGE", round(rate, 3), thresholds.schedule_slippage_rate_max,
                "review_capacity_assumptions_and_buffer_rules", f"{len(revised & set(plans))}/{len(plans)} plans revised",
            ))

    for employee_id, count in sorted((revisions_per_employee or {}).items()):
        if count > thresholds.recurrent_slippage_events_per_employee_max:
            fired.append(_trigger(
                "RECURRENT_SLIPPAGE", count, thresholds.recurrent_slippage_events_per_employee_max,
                "manager_and_l&d_review_of_workload", f"{employee_id} needed {count} schedule revisions",
            ))

    if observed_relevance is not None and observed_relevance < thresholds.plan_relevance_floor:
        fired.append(_trigger(
            "PLAN_RELEVANCE_DROP", observed_relevance, thresholds.plan_relevance_floor,
            "investigate_features_and_rule_version_then_retune_with_approval", "reviewer relevance below floor",
        ))
    return fired

