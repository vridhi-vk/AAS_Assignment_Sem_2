"""Shared data contracts consumed or produced by the plan / schedule engine.

Field names, units and enums follow LLD sections 03 and 05-10. Dates are ISO
``YYYY-MM-DD`` strings (interpreted in Asia/Kolkata); timestamps are ISO 8601
strings with a timezone. Fields marked "additive" are optional extensions to the
LLD contract and do not change existing fields.
"""

from __future__ import annotations

import dataclasses
import types
from dataclasses import dataclass, field
from typing import Any, Optional, Union, get_args, get_origin, get_type_hints

from src.plan_engine.common.constants import SCHEMA_VERSION


# --------------------------------------------------------------------------- #
# Generic (de)serialisation helpers
# --------------------------------------------------------------------------- #
def _convert(tp: Any, value: Any) -> Any:
    if value is None:
        return None
    origin = get_origin(tp)
    if origin in (Union, types.UnionType):
        args = [a for a in get_args(tp) if a is not type(None)]
        return _convert(args[0], value)
    if origin is list:
        (item_tp,) = get_args(tp)
        return [_convert(item_tp, v) for v in value]
    if dataclasses.is_dataclass(tp):
        return from_dict(tp, value)
    return value


def from_dict(cls: type, data: dict[str, Any]) -> Any:
    """Build a (nested) dataclass from a plain dict, ignoring unknown keys."""
    hints = get_type_hints(cls)
    kwargs = {
        f.name: _convert(hints[f.name], data[f.name])
        for f in dataclasses.fields(cls)
        if f.name in data
    }
    return cls(**kwargs)


def to_dict(obj: Any) -> dict[str, Any]:
    return dataclasses.asdict(obj)


# --------------------------------------------------------------------------- #
# Common value objects
# --------------------------------------------------------------------------- #
@dataclass
class TimeWindow:
    """Half-open interval [start_at, end_at)."""

    start_at: str
    end_at: str


@dataclass
class SkillTarget:
    skill_id: str
    target_level: int


# --------------------------------------------------------------------------- #
# Inputs from Member 2 / 3 / 4
# --------------------------------------------------------------------------- #
@dataclass
class SkillGap:
    skill_id: str
    current_level: Optional[int]
    required_level: int
    gap: Optional[int]
    priority: str
    source_record_ids: list[str] = field(default_factory=list)


@dataclass
class FeatureRecord:
    feature_id: str
    employee_id: str
    scenario_type: str
    dataset_version: str
    feature_version: str
    as_of_timestamp: str
    skill_match_rate: Optional[float]
    missing_skill_count: int
    skill_gaps: list[SkillGap]
    unknown_skill_ids: list[str]
    weekly_available_learning_hours: float
    ramp_up_urgency: str
    high_load_windows: list[TimeWindow]
    prerequisite_order: list[str]
    source_record_ids: list[str]


@dataclass
class SkillEvidence:
    evidence_id: str
    employee_id: str
    skill_id: str
    proficiency: Optional[int]
    observed_at: str
    available_at: str
    source_record_id: str


@dataclass
class Assignment:
    assignment_id: str
    employee_id: str
    target_role_id: str
    target_jd_version: str
    target_stack: list[str]
    start_date: str
    deadline: str
    brief_source_id: str


@dataclass
class LearningModule:
    module_id: str
    module_version: str
    title: str
    skill_targets: list[SkillTarget]
    duration_hours: float
    prerequisite_module_ids: list[str]
    rubric_id: str
    rubric_version: str


@dataclass
class RubricCriterion:
    criterion_id: str
    description: str
    weight: float


@dataclass
class RubricTemplate:
    rubric_id: str
    rubric_version: str
    task: str
    deliverable: str
    criteria: list[RubricCriterion]
    pass_threshold: float
    reviewer_role: str


@dataclass
class Reviewer:
    reviewer_id: str
    role: str
    skill_ids: list[str]
    available_windows: list[TimeWindow] = field(default_factory=list)  # empty = unrestricted


@dataclass
class CapacityOverride:
    """Revised net capacity from a schedule event (additive).

    ``weekly_hours`` is the revised net capacity, not a decrement. Later events
    (by ``event_timestamp``) win where overrides overlap; when an override ends,
    the previously applicable capacity resumes.
    """

    event_id: str
    event_timestamp: str
    effective_from: str
    effective_to: Optional[str]
    weekly_hours: Optional[float]


@dataclass
class Availability:
    employee_id: str
    weekly_available_learning_hours: float
    effective_from: str
    effective_to: Optional[str] = None
    leave_windows: list[TimeWindow] = field(default_factory=list)
    shift_type: str = "general"
    learning_windows: list[TimeWindow] = field(default_factory=list)
    capacity_overrides: list[CapacityOverride] = field(default_factory=list)  # additive


@dataclass
class CleanBundle:
    """Subset of the LLD CleanBundle that Member 5 consumes."""

    employee: dict[str, Any]
    skill_evidence: list[SkillEvidence]
    assignment: Optional[Assignment]
    availability: Availability
    learning_modules: list[LearningModule]
    rubrics: list[RubricTemplate]
    reviewers: list[Reviewer]
    dataset_version: str
    schema_version: str = SCHEMA_VERSION


# --------------------------------------------------------------------------- #
# Plan (Member 5 -> Member 2 OLTP)
# --------------------------------------------------------------------------- #
@dataclass
class ModuleRubric:
    rubric_id: str
    rubric_version: str
    task: str
    deliverable: str
    criteria: list[RubricCriterion]
    pass_threshold: float
    reviewer_id: Optional[str]
    reviewer_role: Optional[str] = None  # additive; DS15 designated_reviewer_role


@dataclass
class PlanModule:
    module_id: str
    module_version: str
    order: int
    skill_ids: list[str]
    duration_hours: float
    prerequisite_module_ids: list[str]
    source_record_ids: list[str]
    rubric: Optional[ModuleRubric] = None
    planned_start: Optional[str] = None
    planned_end: Optional[str] = None
    evaluation_date: Optional[str] = None
    completion_status: str = "pending"  # pending | in_progress | completed
    hours_completed: float = 0.0  # additive; used when rescheduling
    selection_reason: str = ""  # additive; e.g. "gap:SK-ML" or "prerequisite_of:MOD-ML"


@dataclass
class Plan:
    plan_id: str
    plan_version: int
    employee_id: str
    scenario_type: str
    feature_id: str
    lineage_id: str
    approval_status: str = "draft"
    schedule_version: int = 1
    modules: list[PlanModule] = field(default_factory=list)
    # Additive fields
    schedule_start: Optional[str] = None
    target_deadline: Optional[str] = None
    feasible: bool = True
    warnings: list[str] = field(default_factory=list)
    rule_version: str = ""


# --------------------------------------------------------------------------- #
# Schedule events and revisions
# --------------------------------------------------------------------------- #
@dataclass
class ScheduleEvent:
    event_id: str
    employee_id: str
    event_type: str
    event_timestamp: str
    effective_from: str
    effective_to: Optional[str]
    weekly_available_learning_hours: Optional[float]
    reason_code: str
    source_record_id: str
    revised_deadline: Optional[str] = None  # required for deadline_change
    leave_windows: list[TimeWindow] = field(default_factory=list)  # required for leave


@dataclass
class TimelineDiffEntry:
    module_id: str
    old_start: Optional[str]
    old_end: Optional[str]
    new_start: Optional[str]
    new_end: Optional[str]
    old_evaluation: Optional[str]
    new_evaluation: Optional[str]


@dataclass
class ScheduleRevision:
    event_id: str
    plan_id: str
    plan_version: int
    previous_schedule_version: int
    schedule_version: int
    status: str  # pending_review | active | deferred | infeasible
    feasible: bool
    warnings: list[str]
    timeline_diff: list[TimelineDiffEntry]
    lineage_id: str
    revised_plan: Optional[Plan] = None  # full revised schedule alongside the diff
