from __future__ import annotations

from .common import FAIRNESS_PROTECTED_SCHEDULE_FIELDS, FEATURE_VERSION, FORBIDDEN_LEAKAGE_FIELDS, SCHEMA_VERSION
from .transformer import UnifiedFeatureTransformer

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional





# =============================================================================
# 6. FEATURE METADATA REGISTRY (COMPLETE LINEAGE & GOVERNANCE DOCUMENTATION)
# =============================================================================

@dataclass(frozen=True)
class FeatureMetadata:
    name: str
    dtype: str
    category: str             # FITMENT_GAP | SCHEDULE_CAPACITY | PREREQUISITE_DAG | GOVERNANCE
    tracks: List[str]
    source_ids: List[str]
    formula: str
    null_handling: str
    owner: str
    definition_version: str
    freshness_sla: str
    skew_safeguard: str
    leakage_safeguard: str
    fairness_guardrail: str


class FeatureMetadataRegistry:
    """
    Central catalog of all engineered features, formulas, data sources,
    and skew / leakage / fairness controls (Assignment Section 4 Deliverable).
    """

    def __init__(
        self,
        feature_version: str = FEATURE_VERSION,
        transformation_hash: Optional[str] = None,
    ) -> None:
        self.feature_version = feature_version
        self.transformation_hash = transformation_hash or UnifiedFeatureTransformer._compute_transformation_hash()
        self.features: List[FeatureMetadata] = self._build_catalog()

    def _build_catalog(self) -> List[FeatureMetadata]:
        v = self.feature_version
        shared_skew = "Single UnifiedFeatureTransformer shared across offline batch & online serving + automated parity test."
        pit_guard = ("Strict PIT filter (event_timestamp/available_at <= as_of_timestamp; rows with no effective time are "
                     "dropped, never kept); profile recorded after as_of is refused; post-outcome keys stripped.")
        fairness_comp = "Hard structural isolation: shift_pattern & approved_leave inputs never passed to competency calculator (0.0 pp delta verified)."
        fairness_sched = "Used strictly for timeline pacing & blackout avoidance (0 learning hours during approved leave); excluded from competency/promotion scores."

        return [
            FeatureMetadata(
                name="skill_match_rate",
                dtype="float | null (0.0-1.0)",
                category="FITMENT_GAP",
                tracks=["onboarding", "promotion", "poc_shift", "historical"],
                source_ids=["DS01", "DS03", "DS09", "DS12"],
                formula="count(normalized existing_skills INTERSECT target_skills) / count(target_skills)",
                null_handling="Returns null when target_skills is empty (never divide by zero); unknowns not counted as met.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand <= 5s; Batch daily 02:00 IST",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="missing_skill_count",
                dtype="int (>= 0)",
                category="FITMENT_GAP",
                tracks=["onboarding", "promotion", "poc_shift", "historical"],
                source_ids=["DS01", "DS03", "DS04", "DS12"],
                formula="count(skill in target_skills where confirmed gap = max(required_level - current_level, 0) > 0)",
                null_handling="Conflicting/unknown skills excluded from confirmed missing count and tracked in unknown_skill_ids.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand <= 5s; Batch daily 02:00 IST",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="skill_gaps",
                dtype="list[SkillGapDetail]",
                category="FITMENT_GAP",
                tracks=["onboarding", "promotion", "poc_shift", "historical"],
                source_ids=["DS01", "DS03", "DS04", "DS12"],
                formula="For each unmet required skill: {skill_id, skill_name, current_level, required_level, gap, weight, priority, source_record_ids}",
                null_handling="current_level and gap are null for unknown/conflicting skills (never silently 0).",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand <= 5s; Batch daily 02:00 IST",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="unknown_skill_ids",
                dtype="list[str]",
                category="FITMENT_GAP",
                tracks=["onboarding", "promotion", "poc_shift"],
                source_ids=["DS06", "DS11", "DS24", "DS25", "DS26", "DS27"],
                formula="Canonical SK-* IDs of requirements whose level is unknown pending human review: skills that only "
                        "Week-1 notes (onboarding) or PoC briefs/KT docs (poc_shift) add on top of the formal targets and "
                        "the employee does not hold, plus any reconciliation flagged CONFLICT_WITH_JD",
                null_handling="Empty list [] when there are no unverified requirements; never counted in missing_skill_count.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand <= 5s",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="weighted_competency_gap_score",
                dtype="float (0.0-100.0)",
                category="FITMENT_GAP",
                tracks=["onboarding", "promotion", "poc_shift", "historical"],
                source_ids=["DS01", "DS03", "DS04", "DS12"],
                formula="100 * sum(weight_i * (gap_i / required_level_i)) / sum(weight_i) over confirmed target competencies",
                null_handling="Falls back to 100 * (1 - skill_match_rate) if DS04 matrix has no rows for role (e.g., PoC track).",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand <= 5s",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="resume_jd_semantic_similarity",
                dtype="float (0.0-1.0)",
                category="FITMENT_GAP",
                tracks=["onboarding", "promotion", "poc_shift"],
                source_ids=["DS02", "DS03", "DS09", "DS11", "DS27"],
                formula="Cosine similarity of deterministic 384-dim unigram+bigram hash embeddings between resume/delivery text and active JD/PoC brief",
                null_handling="Returns 0.0 when either source text is empty.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand <= 5s",
                skew_safeguard="Deterministic CRC32/Adler32 embedding matching Member 2 vector_store.py (zero external model drift).",
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="feedback_strength_score",
                dtype="float | null (0.0-100.0)",
                category="FITMENT_GAP",
                tracks=["onboarding", "promotion"],
                source_ids=["DS05", "DS07", "DS08"],
                formula="mean(overall_rating, appraisal_rating) / 5.0 * 100 over PIT-eligible records",
                null_handling="Returns null when no rated feedback/appraisal records exist <= as_of.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand <= 5s",
                skew_safeguard=shared_skew,
                leakage_safeguard="Excludes future appraisals/feedback > as_of and strips promotion_nominated.",
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="feedback_improvement_severity",
                dtype="float (0.0-1.0)",
                category="FITMENT_GAP",
                tracks=["onboarding", "promotion"],
                source_ids=["DS05", "DS07", "DS08", "DS10"],
                formula="min(1.0, 0.7 * (improvement_items / (positive_items + improvement_items)) + 0.3 * rating_deficit)",
                null_handling="Returns 0.0 when no feedback items are present.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand <= 5s",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="week1_unsaid_responsibility_delta_count",
                dtype="int (>= 0)",
                category="FITMENT_GAP",
                tracks=["onboarding"],
                source_ids=["DS06", "DS24", "DS25", "DS26"],
                formula="count(DISTINCT skills inferred from reconciliations with status 'UNDOCUMENTED_UNSAID_GAP' whose source document event_timestamp <= as_of, excluding skills already listed in the formal JD)",
                null_handling="Returns 0 when no undocumented Week-1 gaps exist.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand after Week-1 check-in",
                skew_safeguard=shared_skew,
                leakage_safeguard="Reconciliation effective time = event_timestamp of its source document (NOT reconciled_at, which is pipeline wall-clock); rows are kept only if effective time <= as_of_timestamp. Duplicate sources (DS06 + DS24) describing the same gap count once.",
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="week1_unsaid_delta_ratio",
                dtype="float (0.0-1.0)",
                category="FITMENT_GAP",
                tracks=["onboarding"],
                source_ids=["DS03", "DS06", "DS24", "DS25", "DS26"],
                formula="week1_unsaid_responsibility_delta_count / (len(target_skills) + week1_unsaid_responsibility_delta_count)",
                null_handling="Returns 0.0 when denominator is 0.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand after Week-1 check-in",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="promotion_readiness_gap_score",
                dtype="float | null (0.0-100.0)",
                category="FITMENT_GAP",
                tracks=["promotion"],
                source_ids=["DS03", "DS04", "DS07", "DS08", "DS09", "DS10"],
                formula="0.60 * weighted_competency_gap_score + 0.25 * (100 * feedback_improvement_severity) + 0.15 * (100 * perf_and_delivery_deficit)",
                null_handling="Returns null for non-promotion tracks.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="Batch periodic promotion sweep / On-demand nomination",
                skew_safeguard=shared_skew,
                leakage_safeguard="Strictly strips `promotion_nominated` and any future promotion outcomes; uses only PIT-eligible appraisals & deliveries.",
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="project_delivery_success_rate",
                dtype="float | null (0.0-1.0)",
                category="FITMENT_GAP",
                tracks=["promotion", "poc_shift"],
                source_ids=["DS09"],
                formula="count(deliveries with 'ON_TIME' in delivery_outcome and completed_date <= as_of) / count(PIT deliveries)",
                null_handling="Returns null if employee has no completed project deliveries <= as_of.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="Batch daily / On-demand",
                skew_safeguard=shared_skew,
                leakage_safeguard="Filtered by completed_date <= as_of_date.",
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="workstack_poc_delta_count",
                dtype="int (>= 0)",
                category="FITMENT_GAP",
                tracks=["poc_shift"],
                source_ids=["DS11", "DS12", "DS25", "DS27"],
                formula="count(workstack target skills (DS12 target stack + skills the PoC brief/KT/guide documents add) - current stack)",
                null_handling="Returns 0 for non-PoC employees without DS12 assignments.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand upon PoC tagging",
                skew_safeguard=shared_skew,
                leakage_safeguard="DS12 rows and brief reconciliations filtered by their own event time <= as_of (Silver keeps DS12 event_timestamp; undated rows dropped); excludes post-PoC delivery outcomes.",
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="workstack_poc_delta_ratio",
                dtype="float (0.0-1.0)",
                category="FITMENT_GAP",
                tracks=["poc_shift"],
                source_ids=["DS12"],
                formula="workstack_poc_delta_count / count(target_stack_skills)",
                null_handling="Returns 0.0 when target_stack_skills is empty.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand upon PoC tagging",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="days_to_poc_deadline",
                dtype="int | null",
                category="FITMENT_GAP",
                tracks=["poc_shift"],
                source_ids=["DS12"],
                formula="(min(DS12 target_delivery_date) - as_of_date).days",
                null_handling="Returns null when no PoC deadline exists.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="Event-driven <= 5s on DS22 updates",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="ramp_up_urgency",
                dtype="enum (normal | high | critical)",
                category="FITMENT_GAP",
                tracks=["onboarding", "promotion", "poc_shift"],
                source_ids=["DS12", "DS22"],
                formula="Explicit DS12 ramp_up_urgency, else critical if days_to_poc_deadline <= 30, high if <= 60, else normal",
                null_handling="Defaults to 'normal'.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand <= 5s",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="historical_pre_assessment_avg",
                dtype="float | null (0.0-100.0)",
                category="FITMENT_GAP",
                tracks=["onboarding", "promotion", "poc_shift", "historical"],
                source_ids=["DS17"],
                formula="mean(pre_score) over DS17 assessments where assessed_at <= as_of_timestamp",
                null_handling="Returns null when employee has no prior assessments <= as_of.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="Batch / On-demand",
                skew_safeguard=shared_skew,
                leakage_safeguard="CRITICAL: Strictly strips `post_score`, `passed`, and `skill_lift_delta` and enforces assessed_at <= as_of.",
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="baseline_weekly_learning_hours",
                dtype="float (>= 0.0)",
                category="SCHEDULE_CAPACITY",
                tracks=["onboarding", "promotion", "poc_shift", "historical"],
                source_ids=["DS20", "DS01"],
                formula="Latest PIT-eligible DS20 BASELINE_CAPACITY weekly_available_hours (fallback to validated DS01 weekly_learning_hours)",
                null_handling="Quarantined upstream if missing for active tracks; 0.0 is a valid legitimate value.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="Event-driven <= 5s",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_sched,
            ),
            FeatureMetadata(
                name="weekly_available_learning_hours",
                dtype="float (>= 0.0)",
                category="SCHEDULE_CAPACITY",
                tracks=["onboarding", "promotion", "poc_shift", "historical"],
                source_ids=["DS18", "DS19", "DS20", "DS21", "DS22", "DS23"],
                formula="min(weekly_available_hours across PIT signals active on as_of_date; 0.0 if APPROVED_LEAVE active), else baseline_weekly_learning_hours",
                null_handling="Legitimate 0.0 during approved leave; never inferred from missing schedule feeds.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="Event-driven <= 5s on DS23 events",
                skew_safeguard=shared_skew,
                leakage_safeguard="Only events with event_timestamp <= as_of_timestamp are visible.",
                fairness_guardrail=fairness_sched,
            ),
            FeatureMetadata(
                name="min_upcoming_weekly_hours",
                dtype="float (>= 0.0)",
                category="SCHEDULE_CAPACITY",
                tracks=["onboarding", "promotion", "poc_shift", "historical"],
                source_ids=["DS18", "DS19", "DS20", "DS21", "DS22", "DS23"],
                formula="min(weekly_available_hours across all PIT signals overlapping [as_of_date, as_of_date + 30d])",
                null_handling="Equals baseline_weekly_learning_hours when no signal overlaps the next 30 days.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="Event-driven <= 5s",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_sched,
            ),
            FeatureMetadata(
                name="high_load_windows",
                dtype="list[HighLoadWindow]",
                category="SCHEDULE_CAPACITY",
                tracks=["onboarding", "promotion", "poc_shift", "historical"],
                source_ids=["DS18", "DS21", "DS22", "DS23"],
                formula="Ordered list of upcoming signals within 30d where load_severity in {HIGH, CRITICAL} or event_type in {RELEASE_CRUNCH, POC_DEMO, APPROVED_LEAVE, CLIENT_TRAVEL}",
                null_handling="Empty list [] when no high-load windows exist.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="Event-driven <= 5s",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_sched,
            ),
            FeatureMetadata(
                name="has_upcoming_approved_leave",
                dtype="bool",
                category="SCHEDULE_CAPACITY",
                tracks=["onboarding", "promotion", "poc_shift", "historical"],
                source_ids=["DS18"],
                formula="True if any PIT-eligible DS18 APPROVED_LEAVE overlaps [as_of_date, as_of_date + 30d]",
                null_handling="False when no leave records overlap horizon.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="Event-driven <= 5s",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail="Enforces metrics_config training_during_leave_max_hours = 0 without affecting competency scores.",
            ),
            FeatureMetadata(
                name="prerequisite_order",
                dtype="list[str]",
                category="PREREQUISITE_DAG",
                tracks=["onboarding", "promotion", "poc_shift", "historical"],
                source_ids=["DS13", "DS14"],
                formula="Kahn topological sort (cycle-checked) of: same-track modules covering a confirmed gap or an unverified "
                        "requirement the employee does not hold; another track's module only for a confirmed gap (listed in "
                        "cross_track_module_ids); plus their transitive DS14 prerequisites. Held skills never select a module.",
                null_handling="Empty list [] when there is nothing to learn; gaps without a module go to uncovered_gap_skills.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand <= 5s",
                skew_safeguard=shared_skew,
                leakage_safeguard="Catalogue-driven deterministic DAG; no post-training outcome inputs.",
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="total_required_learning_hours",
                dtype="float (>= 0.0)",
                category="PREREQUISITE_DAG",
                tracks=["onboarding", "promotion", "poc_shift", "historical"],
                source_ids=["DS13", "DS14"],
                formula="sum(estimated_hours for module_id in prerequisite_order)",
                null_handling="0.0 when prerequisite_order is empty.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand <= 5s",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="uncovered_gap_skills",
                dtype="list[str]",
                category="PREREQUISITE_DAG",
                tracks=["onboarding", "promotion", "poc_shift", "historical"],
                source_ids=["DS01", "DS03", "DS06", "DS12", "DS13", "DS24", "DS25", "DS27"],
                formula="(confirmed gaps + unverified requirements not held) - skills covered by the selected modules",
                null_handling="Empty list [] when every gap has a module; listed skills need a human-chosen resource.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand <= 5s",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_comp,
            ),
            FeatureMetadata(
                name="cross_track_module_ids",
                dtype="list[str]",
                category="PREREQUISITE_DAG",
                tracks=["onboarding", "promotion", "poc_shift"],
                source_ids=["DS13"],
                formula="Modules from another track's catalogue selected because this track has no module for a confirmed gap",
                null_handling="Empty list [] when every module is from the employee's own track; reviewer should confirm.",
                owner="Member 4 (Feature Engineering)",
                definition_version=v,
                freshness_sla="On-demand <= 5s",
                skew_safeguard=shared_skew,
                leakage_safeguard=pit_guard,
                fairness_guardrail=fairness_comp,
            ),
        ]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "registry_version": self.feature_version,
            "schema_version": SCHEMA_VERSION,
            "transformation_hash": self.transformation_hash,
            "owner": "Member 4 (Feature Engineering & Unified Feature Store)",
            "feature_count": len(self.features),
            "forbidden_leakage_fields": sorted(FORBIDDEN_LEAKAGE_FIELDS),
            "fairness_protected_fields": sorted(FAIRNESS_PROTECTED_SCHEDULE_FIELDS),
            "features": [asdict(f) for f in self.features],
        }

    def save_json(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return path

    def to_markdown_document(self) -> str:
        """Full feature metadata documentation (Assignment Section 4 deliverable), one table per category."""

        def esc(text: object) -> str:
            return str(text).replace("|", "\\|").replace("\n", " ")

        out = [
            "# Feature Metadata Registry",
            "",
            f"- Feature version: `{self.feature_version}`",
            f"- Transformation hash: `{self.transformation_hash}`",
            f"- Features documented: {len(self.features)}",
            "",
            "One shared transform produces every value offline, online and on schedule events; "
            "each row below lists its sources, formula, null handling and its skew / leakage / fairness safeguards.",
        ]
        by_category: Dict[str, List[FeatureMetadata]] = {}
        for feat in self.features:
            by_category.setdefault(feat.category, []).append(feat)
        for category, feats in by_category.items():
            out += ["", f"## {category} ({len(feats)})", "",
                    "| Feature | Type | Tracks | Sources | Formula | Null handling | Skew safeguard | Leakage safeguard | Fairness guardrail |",
                    "|---|---|---|---|---|---|---|---|---|"]
            for f in feats:
                out.append("| " + " | ".join([
                    f"`{f.name}`", f"`{esc(f.dtype)}`", esc(", ".join(f.tracks)), esc(", ".join(f.source_ids)),
                    esc(f.formula), esc(f.null_handling), esc(f.skew_safeguard), esc(f.leakage_safeguard),
                    esc(f.fairness_guardrail)]) + " |")
        return "\n".join(out) + "\n"

    def to_markdown_table(self) -> str:
        lines = [
            "| Feature Name | Category | Data Type | Sources | Formula | Skew / Leakage / Fairness Safeguard |",
            "|---|---|---|---|---|---|",
        ]
        for f in self.features:
            safeguard = f"Skew: unified transform; Leakage: {f.leakage_safeguard} Fairness: {f.fairness_guardrail}"
            lines.append(
                f"| `{f.name}` | {f.category} | `{f.dtype}` | {', '.join(f.source_ids)} | {f.formula} | {safeguard} |"
            )
        return "\n".join(lines)


