from __future__ import annotations

from .common import DEFAULT_DEMO_AS_OF, FEATURE_VERSION

import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional





# =============================================================================
# 3. CANONICAL CONTRACTS (ALIGNED WITH docs/LLD.md SECTIONS 07, 08, 10, 11)
# =============================================================================

@dataclass(frozen=True)
class PipelineRequest:
    """Canonical orchestration request defined in docs/LLD.md Section 07."""

    employee_id: str
    scenario_type: str
    run_mode: str = "on_demand"  # batch | on_demand | event_driven
    requested_by: str = "FEATURE_PIPELINE_SVC"
    as_of_timestamp: str = DEFAULT_DEMO_AS_OF
    run_id: str = field(default_factory=lambda: f"RUN-{uuid.uuid4().hex[:8]}")
    dataset_version: str = "v2.0.0"
    feature_version: str = FEATURE_VERSION


@dataclass(frozen=True)
class SkillGapDetail:
    """Single required skill comparison entry inside FeatureRecord.skill_gaps."""

    skill_id: str
    skill_name: str
    current_level: Optional[int]  # 0-5; None means unknown evidence (never silently 0)
    required_level: int           # 1-5
    gap: Optional[int]            # max(required - current, 0), or None if unknown
    weight: float
    priority: str                 # critical | high | normal
    source_record_ids: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class HighLoadWindow:
    """Upcoming workload crunch, milestone, or leave blackout window."""

    event_id: str
    source_id: str
    event_type: str
    start_date: str
    end_date: str
    weekly_available_hours: float
    load_severity: str
    duration_days: int


@dataclass
class FeatureRecord:
    """
    Canonical Member 4 -> Member 5 Feature Contract (docs/LLD.md Section 08)
    extended with full Fitment, Promotion, PoC/Work-Stack, Schedule Capacity,
    Prerequisite DAG, and Governance Lineage features.
    """

    # ---- Identity, Versioning & Lineage (LLD Section 08) ----
    feature_id: str
    employee_id: str
    scenario_type: str                     # onboarding | promotion | poc_shift | historical
    dataset_version: str
    feature_version: str
    transformation_hash: str
    as_of_timestamp: str
    computed_at: str
    execution_mode: str                    # offline_batch | online_serving | event_refresh
    source_record_ids: List[str]

    # ---- Fitment & Gap Features (Competency Track — Fairness Isolated!) ----
    skill_match_rate: Optional[float]      # 0.0-1.0; None if zero required skills
    missing_skill_count: int               # Count of confirmed positive gaps
    skill_gaps: List[Dict[str, Any]]       # List of SkillGapDetail dicts
    unknown_skill_ids: List[str]           # Unverified/conflicting skills (never counted as 0)
    weighted_competency_gap_score: float   # 0.0-100.0 weighted gap severity
    resume_jd_semantic_similarity: float   # 0.0-1.0 deterministic hybrid cosine similarity
    feedback_strength_score: Optional[float]       # 0.0-100.0 from DS05/DS07/DS08
    feedback_improvement_severity: float   # 0.0-1.0 severity of documented gaps
    week1_unsaid_responsibility_delta_count: int   # Count of UNDOCUMENTED_UNSAID_GAP (DS06/DS24..26)
    week1_unsaid_delta_ratio: float        # Unsaid gaps / (formal JD skills + unsaid gaps)
    unsaid_inferred_skills: List[str]      # Skills inferred from Week-1 unsaid expectations
    promotion_readiness_gap_score: Optional[float] # 0.0-100.0 (Promotion track; leakage-free)
    project_delivery_success_rate: Optional[float] # 0.0-1.0 from DS09
    workstack_poc_delta_count: int         # Count of target stack skills missing from current stack
    workstack_poc_delta_ratio: float       # Target delta / len(target_stack)
    workstack_target_skills: List[str]     # Target PoC/work-stack skills from DS12
    days_to_poc_deadline: Optional[int]    # Calendar days from as_of to DS12/DS22 deadline
    ramp_up_urgency: str                   # normal | high | critical
    historical_pre_assessment_avg: Optional[float] # Pre-score ONLY (DS17, assessed_at <= as_of)

    # ---- Schedule & Capacity Features (Capacity Track — Strictly Separate!) ----
    baseline_weekly_learning_hours: float
    weekly_available_learning_hours: float # Effective net bandwidth at as_of_timestamp
    min_upcoming_weekly_hours: float       # Minimum weekly hours over next 30 days
    high_load_windows: List[Dict[str, Any]]
    upcoming_high_load_window_count: int
    upcoming_high_load_days: int
    has_upcoming_approved_leave: bool      # Blocks scheduling during leave; 0 effect on competency
    shift_pattern: str                     # Scheduling metadata only; 0 effect on competency

    # ---- Prerequisite DAG & Effort Features (DS13 + DS14) ----
    prerequisite_order: List[str]          # Topologically ordered module IDs
    prerequisite_dag_depth: int            # Longest prerequisite chain depth
    total_required_learning_hours: float   # Sum of estimated_hours in prerequisite_order
    estimated_weeks_at_baseline_capacity: Optional[float]
    estimated_weeks_at_effective_capacity: Optional[float]
    schedule_feasibility_flag: str         # FEASIBLE | TIGHT | AT_RISK | NO_CAPACITY

    # ---- Governance & Readiness Metadata ----
    readiness_status: str = "READY"
    readiness_flags: List[str] = field(default_factory=list)
    leakage_guard_verified: bool = True
    fairness_isolation_verified: bool = True

    # ---- Plan coverage (added after review; defaults keep older stored payloads loadable) ----
    uncovered_gap_skills: List[str] = field(default_factory=list)   # gaps no catalogue module covers -> human review
    cross_track_module_ids: List[str] = field(default_factory=list) # modules borrowed from another track for a formal gap

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def to_lld_contract_dict(self) -> Dict[str, Any]:
        """Return the exact LLD Section 08 minimal payload view for Member 5."""
        return {
            "feature_id": self.feature_id,
            "employee_id": self.employee_id,
            "scenario_type": self.scenario_type,
            "dataset_version": self.dataset_version,
            "feature_version": self.feature_version,
            "as_of_timestamp": self.as_of_timestamp,
            "skill_match_rate": self.skill_match_rate,
            "missing_skill_count": self.missing_skill_count,
            "skill_gaps": self.skill_gaps,
            "unknown_skill_ids": self.unknown_skill_ids,
            "weekly_available_learning_hours": self.weekly_available_learning_hours,
            "ramp_up_urgency": self.ramp_up_urgency,
            "high_load_windows": self.high_load_windows,
            "prerequisite_order": self.prerequisite_order,
            "uncovered_gap_skills": self.uncovered_gap_skills,
            "source_record_ids": self.source_record_ids,
        }

    def competency_feature_vector(self) -> Dict[str, Any]:
        """Return ONLY competency/fitment features (used for fairness parity audits)."""
        return {
            "skill_match_rate": self.skill_match_rate,
            "missing_skill_count": self.missing_skill_count,
            "skill_gaps": self.skill_gaps,
            "unknown_skill_ids": self.unknown_skill_ids,
            "weighted_competency_gap_score": self.weighted_competency_gap_score,
            "resume_jd_semantic_similarity": self.resume_jd_semantic_similarity,
            "feedback_strength_score": self.feedback_strength_score,
            "feedback_improvement_severity": self.feedback_improvement_severity,
            "week1_unsaid_responsibility_delta_count": self.week1_unsaid_responsibility_delta_count,
            "week1_unsaid_delta_ratio": self.week1_unsaid_delta_ratio,
            "unsaid_inferred_skills": self.unsaid_inferred_skills,
            "promotion_readiness_gap_score": self.promotion_readiness_gap_score,
            "project_delivery_success_rate": self.project_delivery_success_rate,
            "workstack_poc_delta_count": self.workstack_poc_delta_count,
            "workstack_poc_delta_ratio": self.workstack_poc_delta_ratio,
            "workstack_target_skills": self.workstack_target_skills,
            "days_to_poc_deadline": self.days_to_poc_deadline,
            "ramp_up_urgency": self.ramp_up_urgency,
            "historical_pre_assessment_avg": self.historical_pre_assessment_avg,
            "prerequisite_order": self.prerequisite_order,
            "prerequisite_dag_depth": self.prerequisite_dag_depth,
            "total_required_learning_hours": self.total_required_learning_hours,
            "uncovered_gap_skills": self.uncovered_gap_skills,
            "cross_track_module_ids": self.cross_track_module_ids,
        }


