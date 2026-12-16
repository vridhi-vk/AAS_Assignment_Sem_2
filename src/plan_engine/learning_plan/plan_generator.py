"""Rule-based, prerequisite-aware plan and rubric generation (LLD 09).

Rules (version ``RULE_VERSION``):
1. Only validated positive gaps drive module selection. Unknown skills are not
   verified gaps; they are flagged for review instead.
2. For each gap choose the catalogue module that reaches the required level with
   the least effort (partial coverage is flagged, never fabricated).
3. Add unmet prerequisite modules transitively; satisfied ones are skipped.
4. Order by topological prerequisite order, then gap priority, then M4's
   ``prerequisite_order`` hint, then larger gap, then module_id (deterministic).
5. Attach the exact rubric version, pass threshold and an authorised reviewer.
"""

from __future__ import annotations

import copy
import heapq
import uuid
from datetime import datetime
from typing import Optional

from src.plan_engine.common.constants import PRIORITY_RANK, RUBRIC_WARNING_PREFIXES, RULE_VERSION
from src.plan_engine.common.contracts import (
    CleanBundle,
    FeatureRecord,
    LearningModule,
    ModuleRubric,
    Plan,
    PlanModule,
    Reviewer,
    RubricTemplate,
)
from src.plan_engine.scheduling.scheduler import first_working_day_after, parse_timestamp

_NAMESPACE = uuid.UUID("0b7a1d2c-84f1-4c55-a6a3-2f6b9e7d4c11")
_LARGE = 10**6


def _stable_id(prefix: str, key: str) -> str:
    return f"{prefix}-{uuid.uuid5(_NAMESPACE, key)}"


def _latest_catalogue(clean: CleanBundle) -> dict[str, LearningModule]:
    catalogue: dict[str, LearningModule] = {}
    for module in sorted(clean.learning_modules, key=lambda m: (m.module_id, m.module_version)):
        catalogue[module.module_id] = module  # highest version wins
    return catalogue


def _current_levels(features: FeatureRecord, clean: CleanBundle) -> dict[str, int]:
    """Point-in-time skill levels: only evidence available at the cutoff."""
    cutoff = parse_timestamp(features.as_of_timestamp)
    latest: dict[str, tuple[datetime, int]] = {}
    for ev in clean.skill_evidence:
        if ev.employee_id != features.employee_id or ev.proficiency is None:
            continue
        if parse_timestamp(ev.available_at) > cutoff or parse_timestamp(ev.observed_at) > cutoff:
            continue
        observed = parse_timestamp(ev.observed_at)
        if ev.skill_id not in latest or observed > latest[ev.skill_id][0]:
            latest[ev.skill_id] = (observed, ev.proficiency)
    levels = {skill: level for skill, (_, level) in latest.items()}
    for gap in features.skill_gaps:
        if gap.current_level is not None:
            levels[gap.skill_id] = gap.current_level
    return levels


def _pick_module(
    catalogue: dict[str, LearningModule], skill_id: str, required_level: int
) -> tuple[Optional[LearningModule], bool]:
    """Return (module, fully_covers_required_level)."""
    candidates = [
        (m, max(t.target_level for t in m.skill_targets if t.skill_id == skill_id))
        for m in catalogue.values()
        if any(t.skill_id == skill_id for t in m.skill_targets)
    ]
    if not candidates:
        return None, False
    full = [(m, lvl) for m, lvl in candidates if lvl >= required_level]
    if full:
        return min(full, key=lambda c: (c[0].duration_hours, c[0].module_id))[0], True
    return max(candidates, key=lambda c: (c[1], c[0].module_id))[0], False


def generate_plan(features: FeatureRecord, clean: CleanBundle) -> Plan:
    """Select and order catalogue modules for validated gaps (draft, undated)."""
    catalogue = _latest_catalogue(clean)
    levels = _current_levels(features, clean)
    warnings: list[str] = []

    # module_id -> accumulated selection info
    info: dict[str, dict] = {}

    def register(module_id: str, rank: int, gap_size: int, sources: list[str], reason: str) -> None:
        entry = info.setdefault(
            module_id, {"rank": rank, "gap": 0, "sources": set(), "reasons": set()}
        )
        entry["rank"] = min(entry["rank"], rank)
        entry["gap"] += gap_size
        entry["sources"].update(sources)
        entry["reasons"].add(reason)

    gaps = [g for g in features.skill_gaps if g.gap is not None and g.gap > 0]
    for gap in sorted(gaps, key=lambda g: (PRIORITY_RANK.get(g.priority, 9), -g.gap, g.skill_id)):
        module, full = _pick_module(catalogue, gap.skill_id, gap.required_level)
        if module is None:
            warnings.append(f"NO_CATALOGUE_COVERAGE:{gap.skill_id}")
            continue
        if not full:
            warnings.append(f"PARTIAL_CATALOGUE_COVERAGE:{gap.skill_id}:{module.module_id}")
        register(
            module.module_id,
            PRIORITY_RANK.get(gap.priority, 9),
            gap.gap,
            gap.source_record_ids,
            f"gap:{gap.skill_id}",
        )

    for skill_id in sorted(features.unknown_skill_ids):
        warnings.append(f"UNVERIFIED_SKILL_REVIEW_REQUIRED:{skill_id}")

    # Transitive prerequisite expansion (satisfied prerequisites are skipped).
    def prerequisite_met(module: LearningModule) -> bool:
        if not module.skill_targets:
            return False
        return all(levels.get(t.skill_id, -1) >= t.target_level for t in module.skill_targets)

    queue = list(info)
    while queue:
        module_id = queue.pop()
        dependent = info[module_id]
        for pre_id in catalogue[module_id].prerequisite_module_ids:
            pre = catalogue.get(pre_id)
            if pre is None:
                warnings.append(f"MISSING_PREREQUISITE_MODULE:{pre_id}:{module_id}")
                continue
            if prerequisite_met(pre):
                continue
            new = pre_id not in info
            register(pre_id, dependent["rank"], 0, sorted(dependent["sources"]), f"prerequisite_of:{module_id}")
            if new:
                queue.append(pre_id)

    # Deterministic topological order with priority tie-breaking.
    hint = {m: i for i, m in enumerate(features.prerequisite_order)}
    deps = {
        m: [p for p in catalogue[m].prerequisite_module_ids if p in info] for m in info
    }
    indegree = {m: len(d) for m, d in deps.items()}
    children: dict[str, list[str]] = {m: [] for m in info}
    for m, d in deps.items():
        for p in d:
            children[p].append(m)

    def key(m: str) -> tuple:
        return (info[m]["rank"], hint.get(m, _LARGE), -info[m]["gap"], m)

    heap = [(key(m), m) for m, n in indegree.items() if n == 0]
    heapq.heapify(heap)
    ordered: list[str] = []
    while heap:
        _, m = heapq.heappop(heap)
        ordered.append(m)
        for child in children[m]:
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(heap, (key(child), child))
    if len(ordered) != len(info):
        raise ValueError("PREREQUISITE_CYCLE: catalogue prerequisite graph must be acyclic")

    modules = [
        PlanModule(
            module_id=m,
            module_version=catalogue[m].module_version,
            order=i,
            skill_ids=sorted({t.skill_id for t in catalogue[m].skill_targets}),
            duration_hours=catalogue[m].duration_hours,
            prerequisite_module_ids=sorted(deps[m]),
            source_record_ids=sorted(info[m]["sources"]),
            selection_reason=";".join(sorted(info[m]["reasons"])),
        )
        for i, m in enumerate(ordered, start=1)
    ]
    if not modules:
        warnings.append("NO_VALIDATED_GAPS")

    schedule_start = first_working_day_after(features.as_of_timestamp)
    deadline = None
    if clean.assignment is not None:
        schedule_start = max(schedule_start, datetime.fromisoformat(clean.assignment.start_date).date())
        deadline = clean.assignment.deadline

    plan_key = f"{features.employee_id}:{features.feature_id}:{features.scenario_type}:1"
    return Plan(
        plan_id=_stable_id("PLAN", plan_key),
        plan_version=1,
        employee_id=features.employee_id,
        scenario_type=features.scenario_type,
        feature_id=features.feature_id,
        lineage_id=_stable_id("LIN", plan_key),
        approval_status="draft",
        schedule_version=1,
        modules=modules,
        schedule_start=schedule_start.isoformat(),
        target_deadline=deadline,
        feasible=True,
        warnings=warnings,
        rule_version=RULE_VERSION,
    )


# --------------------------------------------------------------------------- #
# Rubrics and reviewers
# --------------------------------------------------------------------------- #
def _rubric_valid(rubric: RubricTemplate) -> bool:
    weights = sum(c.weight for c in rubric.criteria)
    return (
        bool(rubric.task)
        and bool(rubric.deliverable)
        and bool(rubric.criteria)
        and abs(weights - 1.0) < 1e-6
        and 0 <= rubric.pass_threshold <= 100
    )


def _select_reviewer(
    reviewers: list[Reviewer], role: str, skill_ids: list[str], employee_id: str
) -> Optional[Reviewer]:
    eligible = [r for r in reviewers if r.role == role and r.reviewer_id != employee_id]
    if not eligible:
        return None
    # Deterministic: highest skill coverage, then smallest reviewer_id.
    scored = [(len(set(skill_ids) & set(r.skill_ids)), r) for r in eligible]
    top = max(score for score, _ in scored)
    return min((r for score, r in scored if score == top), key=lambda r: r.reviewer_id)


def generate_rubrics(plan: Plan, clean: CleanBundle) -> Plan:
    """Attach evaluation criteria (task, deliverable, rubric, threshold, reviewer)."""
    result = copy.deepcopy(plan)
    result.warnings = [w for w in result.warnings if not w.startswith(RUBRIC_WARNING_PREFIXES)]
    catalogue = _latest_catalogue(clean)
    rubrics = {(r.rubric_id, r.rubric_version): r for r in clean.rubrics}

    for module in result.modules:
        definition = catalogue.get(module.module_id)
        template = (
            rubrics.get((definition.rubric_id, definition.rubric_version)) if definition else None
        )
        if template is None:
            result.warnings.append(f"RUBRIC_NOT_FOUND:{module.module_id}")
            module.rubric = None
            continue
        if not _rubric_valid(template):
            result.warnings.append(f"RUBRIC_INVALID:{template.rubric_id}")
            module.rubric = None
            continue
        reviewer = _select_reviewer(
            clean.reviewers, template.reviewer_role, module.skill_ids, plan.employee_id
        )
        if reviewer is None:
            result.warnings.append(f"NO_AUTHORISED_REVIEWER:{module.module_id}")
        module.rubric = ModuleRubric(
            rubric_id=template.rubric_id,
            rubric_version=template.rubric_version,
            task=template.task,
            deliverable=template.deliverable,
            criteria=copy.deepcopy(template.criteria),
            pass_threshold=template.pass_threshold,
            reviewer_id=reviewer.reviewer_id if reviewer else None,
            reviewer_role=template.reviewer_role,
        )
    return result
