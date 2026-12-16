from __future__ import annotations

import json
from dataclasses import replace

from .common import (FAIRNESS_PROTECTED_SCHEDULE_FIELDS, FORBIDDEN_LEAKAGE_FIELDS, SNAPSHOT_NON_VALUE_FIELDS,
                     FairnessViolationError,
                     LeakageViolationError,
                     PointInTimeUnavailableError)

from .common import DEFAULT_LOOKAHEAD_DAYS, FEATURE_VERSION, PrerequisiteCycleError, SCENARIO_NORMALIZATION, canonical_skill_id, compute_deterministic_cosine_similarity, format_utc_iso, normalize_skill, parse_iso_date, parse_utc_timestamp, safe_json_list
from .leakage_guard import PointInTimeLeakageGuard, _has_effective_time
from .models import FeatureRecord, HighLoadWindow, PipelineRequest, SkillGapDetail

import hashlib
import inspect
import math
from collections import defaultdict, deque
from dataclasses import asdict
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple



from src.data_ingestion.utils.audit_logger import StructuredAuditLogger, utc_now_iso


# =============================================================================
# 5. SHARED UNIFIED FEATURE TRANSFORMATION ENGINE (ZERO TRAINING-SERVING SKEW)
# =============================================================================

class UnifiedFeatureTransformer:
    """
    Single deterministic transformation engine shared identically by:
      1. Offline Batch Materialization (Historical PIT Snapshots -> DuckDB/Parquet)
      2. Online / On-Demand Serving (Real-Time Plan Generation -> SQLite WAL)
      3. Event-Driven Schedule Recalculation (Capacity-only refresh on DS23 events)

    Architectural Guarantees:
      * ZERO TRAINING-SERVING SKEW: Pure deterministic functions with a computed
        `transformation_hash` (SHA-256 of transformation logic) stamped onto every
        `FeatureRecord` and verified by automated parity audits.
      * ZERO DATA LEAKAGE: Every temporal input passes through
        `PointInTimeLeakageGuard` before calculation; post-training scores and
        promotion outcomes are stripped prior to computation.
      * ZERO SHIFT/LEAVE BIAS: Competency/fitment methods receive ONLY competency
        inputs (never `shift_pattern`, `DS18` leave, `DS19` shift, or `DS20..23`
        availability), guaranteeing 0.0 pp disparity across shift/leave cohorts.
    """

    def __init__(
        self,
        feature_version: str = FEATURE_VERSION,
        audit_logger: Optional[StructuredAuditLogger] = None,
    ) -> None:
        self.feature_version = feature_version
        self.audit = audit_logger
        self.leakage_guard = PointInTimeLeakageGuard(audit_logger=audit_logger)
        self.transformation_hash = self._compute_transformation_hash()

    @classmethod
    def _compute_transformation_hash(cls) -> str:
        """
        SHA-256 fingerprint of EVERYTHING that determines a feature value: the four transform methods, the
        helpers they call, the leakage guard, and the constants/alias tables. Any change yields a new hash.
        """
        import src.feature_engineering.common as common_mod

        hasher = hashlib.sha256()
        hasher.update(FEATURE_VERSION.encode("utf-8"))
        for name in ("_compute_competency_features", "_compute_schedule_capacity_features",
                     "_compute_prerequisite_dag_features", "transform"):
            hasher.update(inspect.getsource(getattr(cls, name)).encode("utf-8"))
        import src.data_ingestion.storage.vector_store as embedding_mod  # Member 2's embedding feeds a feature

        for fn in (common_mod.normalize_skill, common_mod.canonical_skill_id, common_mod.safe_json_list,
                   common_mod.parse_utc_timestamp, common_mod.parse_iso_date,
                   common_mod.compute_deterministic_cosine_similarity,
                   embedding_mod._deterministic_hash_embed, embedding_mod._tokenize, _has_effective_time):
            hasher.update(inspect.getsource(fn).encode("utf-8"))
        hasher.update(inspect.getsource(PointInTimeLeakageGuard).encode("utf-8"))
        for const in (sorted(FORBIDDEN_LEAKAGE_FIELDS), sorted(FAIRNESS_PROTECTED_SCHEDULE_FIELDS),
                      sorted(common_mod.SKILL_ALIASES.items()), sorted(common_mod.CANONICAL_SKILL_IDS.items()),
                      sorted(SCENARIO_NORMALIZATION.items()), embedding_mod.EMBEDDING_DIM,
                      DEFAULT_LOOKAHEAD_DAYS):
            hasher.update(repr(const).encode("utf-8"))
        return hasher.hexdigest()[:16]

    def transform(
        self,
        clean_bundle: Mapping[str, Any],
        request: PipelineRequest,
        *,
        execution_mode: str = "online_serving",
        readiness_status: str = "READY",
        readiness_flags: Optional[List[str]] = None,
        strict_no_future: bool = False,
    ) -> FeatureRecord:
        """
        Execute the unified end-to-end feature transformation for one employee.

        Notice the hard architectural wall inside this method:
          - Step 1: PIT Leakage Filtering (blocks future timestamps & post-outcome labels)
          - Step 2: Competency & Fitment Features (receives ZERO shift/leave/schedule inputs)
          - Step 3: Schedule & Capacity Features (purely temporal bandwidth & blackout windows)
          - Step 4: Prerequisite DAG & Effort Features (purely catalogue topology + capacity ratio)
        """
        as_of_iso = format_utc_iso(request.as_of_timestamp)
        as_of_dt = parse_utc_timestamp(as_of_iso)
        assert as_of_dt is not None

        emp = dict(clean_bundle["employee"])
        employee_id = str(emp["employee_id"])
        scenario_raw = str(request.scenario_type or emp.get("scenario_type") or "onboarding")
        scenario_type = SCENARIO_NORMALIZATION.get(scenario_raw, scenario_raw.lower())

        # ---- Step 0: the employee profile itself must exist at the cut-off ----
        # Silver keeps only the latest profile version. If that version was recorded after as_of, a backtest would
        # silently use later state (e.g. skills added after training), so refuse instead of computing.
        profile_ts = parse_utc_timestamp(emp.get("event_timestamp")) if emp.get("event_timestamp") else None
        if profile_ts is not None and profile_ts > as_of_dt:
            raise PointInTimeUnavailableError(
                f"POINT_IN_TIME_UNAVAILABLE: profile of {employee_id} was recorded at "
                f"{format_utc_iso(profile_ts)}, after as_of={as_of_iso}; no earlier profile version is stored"
            )

        # ---- Step 1: Apply Point-in-Time Leakage Guard to ALL temporal feeds ----
        # require_timestamp=True: a temporal row without an effective time cannot be proven to exist at the
        # cut-off, so it is dropped (fail closed) rather than kept.
        guard = self.leakage_guard.filter_pit_records
        feedback_pit, _ = guard(clean_bundle.get("feedback", []), as_of_dt, raise_on_future=strict_no_future,
                                source_label="DS05/DS08_feedback", require_timestamp=True)
        appraisals_pit, _ = guard(clean_bundle.get("appraisals", []), as_of_dt, raise_on_future=strict_no_future,
                                  source_label="DS07_appraisals", require_timestamp=True)
        deliveries_pit, _ = guard(clean_bundle.get("project_delivery_history", []), as_of_dt,
                                  raise_on_future=strict_no_future, source_label="DS09_project_delivery",
                                  require_timestamp=True)
        stack_pit, _ = guard(clean_bundle.get("tech_stack_assignments", []), as_of_dt,
                             raise_on_future=strict_no_future, source_label="DS12_tech_stack_assignments",
                             require_timestamp=True)
        # A JD version is usable only once published (event_timestamp) AND in force (effective_from).
        target_jds_pit, _ = guard(clean_bundle.get("target_jd", []), as_of_dt,
                                  timestamp_fields=("event_timestamp",), date_fields=("effective_from",),
                                  raise_on_future=strict_no_future, source_label="DS03_target_jd",
                                  require_timestamp=True)
        # A reconciliation row's effective time is that of the document / assignment it was extracted from
        # (source_event_timestamp); reconciled_at is the pipeline wall clock and never a cut-off.
        doc_effective = {
            str(d.get("doc_id")): d.get("event_timestamp") for d in clean_bundle.get("unstructured_documents", [])
        }
        dated_recons: List[Dict[str, Any]] = []
        for rec_row in clean_bundle.get("reconciliations", []):
            rec_row = dict(rec_row)
            eff = (rec_row.get("source_event_timestamp") or doc_effective.get(str(rec_row.get("source_doc_id")))
                   or rec_row.get("event_timestamp"))
            rec_row["event_timestamp"] = eff or None
            dated_recons.append(rec_row)
        recons_pit, _ = guard(dated_recons, as_of_dt, timestamp_fields=("event_timestamp",),
                              raise_on_future=strict_no_future, source_label="unsaid_and_poc_reconciliations",
                              require_timestamp=True)
        docs_pit, _ = guard(clean_bundle.get("unstructured_documents", []), as_of_dt,
                            raise_on_future=strict_no_future, source_label="DS02/06/10/11/24-27_docs",
                            require_timestamp=True)
        assessments_pit, _ = guard(clean_bundle.get("historical_assessments", []), as_of_dt,
                                   timestamp_fields=("assessed_at", "event_timestamp", "available_at"),
                                   strip_forbidden_fields=True, raise_on_future=strict_no_future,
                                   source_label="DS17_historical_assessments", require_timestamp=True)
        schedule_pit, _ = guard(clean_bundle.get("schedule_signals", []), as_of_dt,
                                timestamp_fields=("event_timestamp", "available_at"),
                                raise_on_future=strict_no_future, source_label="DS18-DS23_schedule_signals",
                                require_timestamp=True)

        pit_inputs = (feedback_pit, appraisals_pit, deliveries_pit, stack_pit, recons_pit, docs_pit,
                      assessments_pit, schedule_pit)
        leakage_ok = all(self.leakage_guard.verify_clean(rows, as_of_dt, require_timestamp=True)
                         for rows in pit_inputs) and self.leakage_guard.verify_clean(
            target_jds_pit, as_of_dt, timestamp_fields=("event_timestamp",), date_fields=("effective_from",),
            require_timestamp=True)
        if not leakage_ok:
            raise LeakageViolationError(f"Leakage guard failed post-filter verification for {employee_id}")

        # ---- Step 2: Competency & Fitment Features (FAIRNESS WALL: NO SHIFT/LEAVE!) ----
        # Construct a sanitized employee competency view that explicitly excludes
        # `shift_pattern` and `weekly_learning_hours` so bias is structurally impossible.
        competency_emp_view = {
            "employee_id": employee_id,
            "scenario_type": scenario_type,
            "current_role": emp.get("current_role", ""),
            "target_role": emp.get("target_role", ""),
            "current_role_id": emp.get("current_role_id"),
            "target_role_id": emp.get("target_role_id"),
            "existing_skills_json": emp.get("existing_skills_json", "[]"),
            "required_skills_json": emp.get("required_skills_json", "[]"),
            "department": emp.get("department", ""),
        }

        fairness_ok = not (FAIRNESS_PROTECTED_SCHEDULE_FIELDS & set(competency_emp_view))
        if not fairness_ok:
            raise FairnessViolationError("Protected schedule/shift fields reached the competency view")

        comp_features, comp_source_ids = self._compute_competency_features(
            emp_view=competency_emp_view,
            target_jds=target_jds_pit,
            competency_matrix=clean_bundle.get("competency_matrix", []),
            feedback_records=feedback_pit,
            appraisals=appraisals_pit,
            deliveries=deliveries_pit,
            stack_assignments=stack_pit,
            reconciliations=recons_pit,
            unstructured_docs=docs_pit,
            historical_assessments=assessments_pit,
            as_of_dt=as_of_dt,
        )

        # ---- Step 3: Schedule & Capacity Features (CAPACITY WALL) ----
        sched_features, sched_source_ids = self._compute_schedule_capacity_features(
            profile_weekly_hours=emp.get("weekly_learning_hours"),
            shift_pattern=str(emp.get("shift_pattern") or "DAY_GENERAL"),
            schedule_signals=schedule_pit,
            as_of_dt=as_of_dt,
            lookahead_days=DEFAULT_LOOKAHEAD_DAYS,
        )

        # ---- Step 4: Module Prerequisite DAG & Feasibility Features ----
        dag_features, dag_source_ids = self._compute_prerequisite_dag_features(
            scenario_type=scenario_type,
            skill_gaps=comp_features["skill_gaps"],
            supplementary_skills=comp_features["supplementary_gap_skills"],
            learning_modules=clean_bundle.get("learning_modules", []),
            baseline_weekly_hours=sched_features["baseline_weekly_learning_hours"],
            effective_weekly_hours=sched_features["weekly_available_learning_hours"],
            min_upcoming_weekly_hours=sched_features["min_upcoming_weekly_hours"],
            days_to_deadline=comp_features["days_to_poc_deadline"],
            high_load_windows=sched_features["high_load_windows"],
            as_of_dt=as_of_dt,
        )

        # ---- Step 5: Assemble Deterministic FeatureRecord with Full Lineage ----
        all_source_ids = sorted(
            {
                sid
                for sid in (
                    [f"DS01:{employee_id}"]
                    + comp_source_ids
                    + sched_source_ids
                    + dag_source_ids
                    + list(clean_bundle.get("lineage_record_ids", []))
                )
                if sid
            }
        )

        feature_id = "PENDING"  # replaced below by a content-addressed id

        record = FeatureRecord(
            feature_id=feature_id,
            employee_id=employee_id,
            scenario_type=scenario_type,
            dataset_version=request.dataset_version,
            feature_version=self.feature_version,
            transformation_hash=self.transformation_hash,
            as_of_timestamp=as_of_iso,
            computed_at=utc_now_iso(),
            execution_mode=execution_mode,
            source_record_ids=all_source_ids,
            # Fitment & Gap features
            skill_match_rate=comp_features["skill_match_rate"],
            missing_skill_count=comp_features["missing_skill_count"],
            skill_gaps=comp_features["skill_gaps"],
            unknown_skill_ids=comp_features["unknown_skill_ids"],
            weighted_competency_gap_score=comp_features["weighted_competency_gap_score"],
            resume_jd_semantic_similarity=comp_features["resume_jd_semantic_similarity"],
            feedback_strength_score=comp_features["feedback_strength_score"],
            feedback_improvement_severity=comp_features["feedback_improvement_severity"],
            week1_unsaid_responsibility_delta_count=comp_features["week1_unsaid_responsibility_delta_count"],
            week1_unsaid_delta_ratio=comp_features["week1_unsaid_delta_ratio"],
            unsaid_inferred_skills=comp_features["unsaid_inferred_skills"],
            promotion_readiness_gap_score=comp_features["promotion_readiness_gap_score"],
            project_delivery_success_rate=comp_features["project_delivery_success_rate"],
            workstack_poc_delta_count=comp_features["workstack_poc_delta_count"],
            workstack_poc_delta_ratio=comp_features["workstack_poc_delta_ratio"],
            workstack_target_skills=comp_features["workstack_target_skills"],
            days_to_poc_deadline=comp_features["days_to_poc_deadline"],
            ramp_up_urgency=comp_features["ramp_up_urgency"],
            historical_pre_assessment_avg=comp_features["historical_pre_assessment_avg"],
            # Schedule & Capacity features
            baseline_weekly_learning_hours=sched_features["baseline_weekly_learning_hours"],
            weekly_available_learning_hours=sched_features["weekly_available_learning_hours"],
            min_upcoming_weekly_hours=sched_features["min_upcoming_weekly_hours"],
            high_load_windows=sched_features["high_load_windows"],
            upcoming_high_load_window_count=sched_features["upcoming_high_load_window_count"],
            upcoming_high_load_days=sched_features["upcoming_high_load_days"],
            has_upcoming_approved_leave=sched_features["has_upcoming_approved_leave"],
            shift_pattern=sched_features["shift_pattern"],
            # Prerequisite DAG & Feasibility features
            prerequisite_order=dag_features["prerequisite_order"],
            prerequisite_dag_depth=dag_features["prerequisite_dag_depth"],
            total_required_learning_hours=dag_features["total_required_learning_hours"],
            estimated_weeks_at_baseline_capacity=dag_features["estimated_weeks_at_baseline_capacity"],
            estimated_weeks_at_effective_capacity=dag_features["estimated_weeks_at_effective_capacity"],
            schedule_feasibility_flag=dag_features["schedule_feasibility_flag"],
            # Governance metadata
            readiness_status=readiness_status,
            readiness_flags=list(readiness_flags or []),
            leakage_guard_verified=leakage_ok,
            fairness_isolation_verified=fairness_ok and not (
                FAIRNESS_PROTECTED_SCHEDULE_FIELDS & set(comp_features)),
            uncovered_gap_skills=dag_features["uncovered_gap_skills"],
            cross_track_module_ids=dag_features["cross_track_module_ids"],
        )
        # Content-addressed id: identical inputs reproduce the identical id (reproducibility), while any change in
        # the computed values (e.g. a new schedule event at the same as_of) yields a NEW immutable snapshot id.
        volatile = {"feature_id"} | SNAPSHOT_NON_VALUE_FIELDS
        fingerprint = hashlib.sha256(
            json.dumps({k: v for k, v in record.to_dict().items() if k not in volatile},
                       sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()[:10].upper()
        return replace(record, feature_id=f"FEAT-{employee_id}-{fingerprint}")

    # -------------------------------------------------------------------------
    # Sub-calculator 1: Competency, Fitment, Unsaid Delta, Promotion & PoC
    # (STRICTLY ZERO ACCESS TO SHIFT OR LEAVE SIGNALS)
    # -------------------------------------------------------------------------
    def _compute_competency_features(
        self,
        *,
        emp_view: Mapping[str, Any],
        target_jds: Sequence[Mapping[str, Any]],
        competency_matrix: Sequence[Mapping[str, Any]],
        feedback_records: Sequence[Mapping[str, Any]],
        appraisals: Sequence[Mapping[str, Any]],
        deliveries: Sequence[Mapping[str, Any]],
        stack_assignments: Sequence[Mapping[str, Any]],
        reconciliations: Sequence[Mapping[str, Any]],
        unstructured_docs: Sequence[Mapping[str, Any]],
        historical_assessments: Sequence[Mapping[str, Any]],
        as_of_dt: datetime,
    ) -> Tuple[Dict[str, Any], List[str]]:
        source_ids: List[str] = []
        scenario = emp_view["scenario_type"]

        # 1. Existing skills from DS01 + DS09 project deliveries + DS12 current_stack
        existing_skills: Set[str] = {
            normalize_skill(s) for s in safe_json_list(emp_view.get("existing_skills_json")) if normalize_skill(s)
        }
        for dlv in deliveries:
            source_ids.append(f"DS09:{dlv.get('delivery_id')}")
            for s in safe_json_list(dlv.get("tech_stack_used")):
                ns = normalize_skill(s)
                if ns:
                    existing_skills.add(ns)

        # 2. Target skills & active JD resolution (DS03 + DS04 + DS12 + DS01 fallback)
        active_jd = next((j for j in target_jds if j.get("is_active", 1)), target_jds[0] if target_jds else None)
        target_skills_ordered: List[str] = []
        jd_text_parts: List[str] = []

        if active_jd:
            jd_ref = f"DS03:{active_jd.get('jd_id')}@{active_jd.get('jd_version')}"
            source_ids.append(jd_ref)
            for s in safe_json_list(active_jd.get("required_skills_json")):
                ns = normalize_skill(s)
                if ns and ns not in target_skills_ordered:
                    target_skills_ordered.append(ns)
            jd_text_parts.append(str(active_jd.get("role_title", "")))
            jd_text_parts.extend(str(r) for r in safe_json_list(active_jd.get("responsibilities_json")))
            jd_text_parts.extend(target_skills_ordered)

        # Work-Stack / PoC shift target skills (DS12)
        workstack_target_skills: List[str] = []
        workstack_current_skills: Set[str] = set(existing_skills)
        days_to_poc_deadline: Optional[int] = None
        explicit_urgency: Optional[str] = None

        for stk in stack_assignments:
            source_ids.append(f"DS12:{stk.get('stack_assignment_id')}")
            for cs in safe_json_list(stk.get("current_stack_json")):
                ns = normalize_skill(cs)
                if ns:
                    workstack_current_skills.add(ns)
                    existing_skills.add(ns)
            for ts in safe_json_list(stk.get("target_stack_json")):
                ns = normalize_skill(ts)
                if ns and ns not in workstack_target_skills:
                    workstack_target_skills.append(ns)
                if ns and ns not in target_skills_ordered:
                    target_skills_ordered.append(ns)
            jd_text_parts.append(str(stk.get("assignment_name", "")))
            jd_text_parts.extend(workstack_target_skills)
            deadline_dt = parse_iso_date(stk.get("target_delivery_date"))
            if deadline_dt is not None:
                delta_days = (deadline_dt - as_of_dt.date()).days
                days_to_poc_deadline = delta_days if days_to_poc_deadline is None else min(days_to_poc_deadline, delta_days)
            if stk.get("ramp_up_urgency"):
                explicit_urgency = str(stk["ramp_up_urgency"]).strip().lower()

        # Include DS01 required_skills if no active JD covered them (e.g., PoC track)
        for s in safe_json_list(emp_view.get("required_skills_json")):
            ns = normalize_skill(s)
            if ns and ns not in target_skills_ordered:
                target_skills_ordered.append(ns)

        # Competency matrix lookup (DS04) scoped to active target JD
        matrix_by_skill: Dict[str, Dict[str, Any]] = {}
        for row in competency_matrix:
            # Requirement levels/weights only for the JD version in force at as_of (no JD in force -> none).
            if active_jd is None or row.get("jd_id") != active_jd.get("jd_id"):
                continue
            if row.get("jd_version") and row.get("jd_version") != active_jd.get("jd_version"):
                continue
            cname = normalize_skill(str(row.get("competency_name", "")))
            if cname:
                matrix_by_skill[cname] = dict(row)
                source_ids.append(f"DS04:{row.get('matrix_id')}")

        # 3. Conflicting / unverified reconciliations -> unknown_skill_ids (LLD Section 05/08)
        unknown_skill_names: Set[str] = set()
        unsaid_inferred_skills: List[str] = []
        workstack_recon_delta_count = 0

        for rec in reconciliations:
            source_ids.append(f"{rec.get('source_id', 'RECON')}:{rec.get('reconciliation_id')}")
            status = str(rec.get("reconciliation_status", ""))
            inferred = [normalize_skill(x) for x in safe_json_list(rec.get("inferred_skills_json")) if normalize_skill(x)]
            if status == "CONFLICT_WITH_JD":
                unknown_skill_names.update(inferred)
            elif status == "UNDOCUMENTED_UNSAID_GAP":
                for sk in inferred:
                    if sk not in unsaid_inferred_skills:
                        unsaid_inferred_skills.append(sk)
            elif status == "WORKSTACK_DELTA":
                workstack_recon_delta_count += 1
                for sk in inferred:
                    if sk not in workstack_target_skills:
                        workstack_target_skills.append(sk)

        # Week-1 unsaid delta = DISTINCT responsibilities required in practice but absent from the formal JD.
        # (Counting reconciliation rows double-counts when DS06 and DS24 describe the same gap.)
        unsaid_delta_count = len([sk for sk in unsaid_inferred_skills if sk not in target_skills_ordered])

        # Supplementary requirements: skills that only unstructured evidence adds (Week-1 notes, PoC briefs/KT docs)
        # on top of the formal targets, and that the employee does not already hold. They are unverified until a
        # human reviews them, so they are tracked as unknown (never as confirmed gaps) and may only pull in
        # same-track modules (see the DAG step).
        supplementary_gap_skills: List[str] = []
        extra_sources = list(unsaid_inferred_skills)
        if scenario == "poc_shift":
            extra_sources += list(workstack_target_skills)
        for sk in extra_sources:
            if sk not in target_skills_ordered and sk not in existing_skills and sk not in supplementary_gap_skills:
                supplementary_gap_skills.append(sk)
        unknown_skill_names.update(supplementary_gap_skills)
        unknown_skill_ids = sorted(canonical_skill_id(s) for s in unknown_skill_names)

        # 4. Build Skill Gaps & Match Rate (LLD Section 03 & 08: 0-5 scale, null for unknown)
        matched_count = 0
        skill_gaps: List[Dict[str, Any]] = []
        weighted_gap_num = 0.0
        weighted_gap_den = 0.0

        default_req_level = 4 if scenario == "promotion" else 3
        default_weight = round(1.0 / max(len(target_skills_ordered), 1), 4)

        for skill in target_skills_ordered:
            mat = matrix_by_skill.get(skill)
            req_level = int(mat["required_level"]) if mat else default_req_level
            weight = float(mat["weight"]) if mat else default_weight

            # Determine demonstrated proficiency (0-5 scale; None if in conflict/unknown)
            if skill in unknown_skill_names:
                curr_level: Optional[int] = None
                gap_val: Optional[int] = None
            elif skill in existing_skills:
                # Demonstrated in existing profile/deliveries meets independent bar
                curr_level = req_level
                gap_val = 0
                matched_count += 1
            else:
                curr_level = 0
                gap_val = req_level

            if mat is not None or not matrix_by_skill:
                if gap_val is not None:
                    weighted_gap_num += weight * (gap_val / float(max(req_level, 1)))
                    weighted_gap_den += weight

            if gap_val is None or gap_val > 0:
                if weight >= 0.35 or scenario == "poc_shift":
                    priority = "critical"
                elif weight >= 0.25:
                    priority = "high"
                else:
                    priority = "normal"

                gap_sources = []
                if active_jd:
                    gap_sources.append(f"DS03:{active_jd.get('jd_id')}@{active_jd.get('jd_version')}")
                if mat:
                    gap_sources.append(f"DS04:{mat.get('matrix_id')}")
                if scenario == "poc_shift" and stack_assignments:
                    gap_sources.append(f"DS12:{stack_assignments[0].get('stack_assignment_id')}")
                if not gap_sources:
                    gap_sources.append(f"DS01:{emp_view['employee_id']}")

                skill_gaps.append(
                    asdict(
                        SkillGapDetail(
                            skill_id=canonical_skill_id(skill),
                            skill_name=skill,
                            current_level=curr_level,
                            required_level=req_level,
                            gap=gap_val,
                            weight=round(weight, 4),
                            priority=priority,
                            source_record_ids=sorted(set(gap_sources)),
                        )
                    )
                )

        # LLD Section 08: Zero denominator -> None; unknowns are not counted as confirmed missing
        skill_match_rate: Optional[float] = (
            round(matched_count / len(target_skills_ordered), 4) if target_skills_ordered else None
        )
        missing_skill_count = sum(1 for g in skill_gaps if g["gap"] is not None and g["gap"] > 0)

        if weighted_gap_den > 0.0:
            weighted_competency_gap_score = round((weighted_gap_num / weighted_gap_den) * 100.0, 2)
        elif skill_match_rate is not None:
            weighted_competency_gap_score = round((1.0 - skill_match_rate) * 100.0, 2)
        else:
            weighted_competency_gap_score = 0.0

        # 5. Resume / Work-History to JD / PoC Brief Semantic Similarity
        resume_parts: List[str] = [
            str(emp_view.get("current_role", "")),
            " ".join(sorted(existing_skills)),
        ]
        for dlv in deliveries:
            resume_parts.append(f"{dlv.get('project_name', '')} {dlv.get('role_in_project', '')} {dlv.get('tech_stack_used', '')}")

        for doc in unstructured_docs:
            sid = str(doc.get("source_id", ""))
            source_ids.append(f"{sid}:{doc.get('doc_id')}")
            if sid == "DS02":
                resume_parts.append(f"{doc.get('title', '')} {doc.get('raw_content', '')}")
            elif sid in ("DS11", "DS27"):
                jd_text_parts.append(f"{doc.get('title', '')} {doc.get('raw_content', '')}")

        resume_jd_semantic_similarity = compute_deterministic_cosine_similarity(
            " ".join(resume_parts),
            " ".join(jd_text_parts),
        )

        # 6. Interview / 360 / Appraisal Strength & Improvement Severity (DS05, DS07, DS08, DS10)
        ratings: List[float] = []
        positive_count = 0
        improvement_count = 0

        for fb in feedback_records:
            source_ids.append(f"{fb.get('source_id', 'DS05')}:{fb.get('feedback_id')}")
            if fb.get("overall_rating") is not None:
                ratings.append(float(fb["overall_rating"]))
            positive_count += len(safe_json_list(fb.get("positives_json")))
            improvement_count += len(safe_json_list(fb.get("improvement_areas_json")))

        latest_appraisal_rating: Optional[float] = None
        appraisal_gap_count = 0
        if appraisals:
            sorted_aprs = sorted(appraisals, key=lambda x: str(x.get("event_timestamp", "")))
            for apr in sorted_aprs:
                source_ids.append(f"DS07:{apr.get('appraisal_id')}")
            latest_apr = sorted_aprs[-1]
            # Verify leakage guard stripped `promotion_nominated`
            self.leakage_guard.assert_no_forbidden_keys(latest_apr, "DS07_appraisal_after_pit")
            if latest_apr.get("appraisal_rating") is not None:
                latest_appraisal_rating = float(latest_apr["appraisal_rating"])
                ratings.append(latest_appraisal_rating)
            appraisal_gap_count = len(safe_json_list(latest_apr.get("development_gaps_json")))
            improvement_count += appraisal_gap_count

        # Mentor notes (DS10) contribute improvement signal count if present
        mentor_docs = [d for d in unstructured_docs if d.get("source_id") == "DS10"]
        if mentor_docs:
            improvement_count += len(mentor_docs)

        feedback_strength_score: Optional[float] = (
            round((sum(ratings) / len(ratings)) / 5.0 * 100.0, 2) if ratings else None
        )
        total_fb_items = positive_count + improvement_count
        if total_fb_items > 0:
            raw_imp_ratio = improvement_count / total_fb_items
            rating_deficit = (1.0 - (feedback_strength_score / 100.0)) if feedback_strength_score is not None else 0.0
            feedback_improvement_severity = round(min(1.0, 0.7 * raw_imp_ratio + 0.3 * rating_deficit), 4)
        else:
            feedback_improvement_severity = 0.0

        # 7. Week-1 Unsaid Responsibility Delta Ratio
        denom_unsaid = len(target_skills_ordered) + unsaid_delta_count
        week1_unsaid_delta_ratio = round(unsaid_delta_count / denom_unsaid, 4) if denom_unsaid > 0 else 0.0

        # 8. Project Delivery Success Rate (DS09)
        project_delivery_success_rate: Optional[float] = None
        if deliveries:
            on_time = sum(1 for d in deliveries if "ON_TIME" in str(d.get("delivery_outcome", "")).upper())
            project_delivery_success_rate = round(on_time / len(deliveries), 4)

        # 9. Promotion Readiness Gap Score (0-100, Promotion Track, Leakage-Free)
        promotion_readiness_gap_score: Optional[float] = None
        if scenario == "promotion":
            # 60% target competency matrix deficit + 25% appraisal/360 improvement severity
            # + 15% performance & delivery deficit (explicitly NO shift/leave, NO promotion outcome)
            perf_deficit = 0.0
            if latest_appraisal_rating is not None:
                perf_deficit += 0.5 * max(0.0, (5.0 - latest_appraisal_rating) / 5.0)
            if project_delivery_success_rate is not None:
                perf_deficit += 0.5 * max(0.0, 1.0 - project_delivery_success_rate)
            promotion_readiness_gap_score = round(
                0.60 * weighted_competency_gap_score
                + 0.25 * (feedback_improvement_severity * 100.0)
                + 0.15 * (perf_deficit * 100.0),
                2,
            )

        # 10. Work-Stack / PoC Delta & Ramp-Up Urgency (DS12 + Reconciliations)
        missing_workstack = [sk for sk in workstack_target_skills if sk not in workstack_current_skills]
        workstack_poc_delta_count = len(missing_workstack)
        workstack_poc_delta_ratio = (
            round(workstack_poc_delta_count / len(workstack_target_skills), 4)
            if workstack_target_skills
            else 0.0
        )

        # Ramp-up urgency determination
        if explicit_urgency in ("critical", "high", "normal"):
            ramp_up_urgency = explicit_urgency
        elif days_to_poc_deadline is not None and days_to_poc_deadline <= 30:
            ramp_up_urgency = "critical"
        elif days_to_poc_deadline is not None and days_to_poc_deadline <= 60:
            ramp_up_urgency = "high"
        elif workstack_recon_delta_count > 0:
            ramp_up_urgency = "high"
        else:
            ramp_up_urgency = "normal"

        # 11. Historical Pre-Assessment Average (DS17 — PRE-SCORE ONLY, PIT-FILTERED!)
        pre_scores: List[float] = []
        for asm in historical_assessments:
            # Hard assertion: `post_score` and `passed` MUST have been stripped by LeakageGuard
            self.leakage_guard.assert_no_forbidden_keys(asm, "DS17_historical_assessment_after_pit")
            source_ids.append(f"DS17:{asm.get('assessment_id')}")
            if asm.get("pre_score") is not None:
                pre_scores.append(float(asm["pre_score"]))
        historical_pre_assessment_avg = round(sum(pre_scores) / len(pre_scores), 2) if pre_scores else None

        return (
            {
                "skill_match_rate": skill_match_rate,
                "missing_skill_count": missing_skill_count,
                "skill_gaps": skill_gaps,
                "unknown_skill_ids": unknown_skill_ids,
                "weighted_competency_gap_score": weighted_competency_gap_score,
                "resume_jd_semantic_similarity": resume_jd_semantic_similarity,
                "feedback_strength_score": feedback_strength_score,
                "feedback_improvement_severity": feedback_improvement_severity,
                "week1_unsaid_responsibility_delta_count": unsaid_delta_count,
                "week1_unsaid_delta_ratio": week1_unsaid_delta_ratio,
                "unsaid_inferred_skills": unsaid_inferred_skills,
                "promotion_readiness_gap_score": promotion_readiness_gap_score,
                "project_delivery_success_rate": project_delivery_success_rate,
                "workstack_poc_delta_count": workstack_poc_delta_count,
                "workstack_poc_delta_ratio": workstack_poc_delta_ratio,
                "workstack_target_skills": workstack_target_skills,
                "supplementary_gap_skills": supplementary_gap_skills,
                "days_to_poc_deadline": days_to_poc_deadline,
                "ramp_up_urgency": ramp_up_urgency,
                "historical_pre_assessment_avg": historical_pre_assessment_avg,
            },
            source_ids,
        )

    # -------------------------------------------------------------------------
    # Sub-calculator 2: Schedule & Capacity Features (DS18..DS23)
    # -------------------------------------------------------------------------
    def _compute_schedule_capacity_features(
        self,
        *,
        profile_weekly_hours: Any,
        shift_pattern: str,
        schedule_signals: Sequence[Mapping[str, Any]],
        as_of_dt: datetime,
        lookahead_days: int = DEFAULT_LOOKAHEAD_DAYS,
    ) -> Tuple[Dict[str, Any], List[str]]:
        source_ids: List[str] = []
        as_of_date = as_of_dt.date()
        horizon_end = as_of_date + timedelta(days=lookahead_days)

        # 1. Determine baseline weekly learning hours from DS20 (or validated DS01 fallback)
        ds20_signals = [s for s in schedule_signals if str(s.get("source_id")) == "DS20"]
        if ds20_signals:
            latest_ds20 = sorted(ds20_signals, key=lambda x: str(x.get("event_timestamp", "")))[-1]
            baseline_hours = float(latest_ds20["weekly_available_hours"])
        elif profile_weekly_hours is not None and not (isinstance(profile_weekly_hours, float) and math.isnan(profile_weekly_hours)):
            baseline_hours = float(profile_weekly_hours)
        else:
            baseline_hours = 0.0

        # 2. Evaluate active constraints at `as_of_date` and upcoming high-load windows
        active_hours_candidates: List[float] = []
        upcoming_hours_candidates: List[float] = [baseline_hours]
        high_load_windows: List[Dict[str, Any]] = []
        has_upcoming_approved_leave = False
        high_load_dates: Set[date] = set()

        # Sort signals deterministically by (start_date, event_timestamp, schedule_event_id)
        sorted_signals = sorted(
            schedule_signals,
            key=lambda s: (
                str(s.get("start_date", "")),
                str(s.get("event_timestamp", "")),
                str(s.get("schedule_event_id", "")),
            ),
        )

        for sig in sorted_signals:
            eid = str(sig.get("schedule_event_id") or sig.get("record_id") or "")
            sid = str(sig.get("source_id") or "DS20")
            source_ids.append(f"{sid}:{eid}")

            s_date = parse_iso_date(sig.get("start_date"))
            e_date = parse_iso_date(sig.get("end_date"))
            if s_date is None or e_date is None:
                continue

            hrs = float(sig.get("weekly_available_hours", 0.0))
            ev_type = str(sig.get("event_type", "")).upper()
            severity = str(sig.get("load_severity", "LOW")).upper()

            # Check if signal is active right on `as_of_date`
            if s_date <= as_of_date <= e_date:
                # Approved leave always enforces 0.0 hours/week (metrics_config: training_during_leave_max_hours = 0)
                if ev_type == "APPROVED_LEAVE":
                    active_hours_candidates.append(0.0)
                else:
                    active_hours_candidates.append(hrs)

            # Check if signal overlaps upcoming lookahead window [as_of_date, horizon_end]
            if e_date >= as_of_date and s_date <= horizon_end:
                upcoming_hours_candidates.append(0.0 if ev_type == "APPROVED_LEAVE" else hrs)
                if ev_type == "APPROVED_LEAVE":
                    has_upcoming_approved_leave = True

                is_high_load = severity in ("HIGH", "CRITICAL") or ev_type in (
                    "RELEASE_CRUNCH",
                    "POC_DEMO",
                    "APPROVED_LEAVE",
                    "CLIENT_TRAVEL",
                    "AUDIT_WINDOW",
                )
                if is_high_load:
                    overlap_start = max(s_date, as_of_date)
                    overlap_end = min(e_date, horizon_end)
                    duration_days = (e_date - s_date).days + 1
                    cur = overlap_start
                    while cur <= overlap_end:
                        high_load_dates.add(cur)
                        cur += timedelta(days=1)

                    high_load_windows.append(
                        asdict(
                            HighLoadWindow(
                                event_id=eid,
                                source_id=sid,
                                event_type=ev_type,
                                start_date=s_date.isoformat(),
                                end_date=e_date.isoformat(),
                                weekly_available_hours=0.0 if ev_type == "APPROVED_LEAVE" else round(hrs, 2),
                                load_severity=severity,
                                duration_days=duration_days,
                            )
                        )
                    )

        effective_weekly_hours = min(active_hours_candidates) if active_hours_candidates else baseline_hours
        min_upcoming_weekly_hours = min(upcoming_hours_candidates) if upcoming_hours_candidates else effective_weekly_hours

        return (
            {
                "baseline_weekly_learning_hours": round(baseline_hours, 2),
                "weekly_available_learning_hours": round(effective_weekly_hours, 2),
                "min_upcoming_weekly_hours": round(min_upcoming_weekly_hours, 2),
                "high_load_windows": high_load_windows,
                "upcoming_high_load_window_count": len(high_load_windows),
                "upcoming_high_load_days": len(high_load_dates),
                "has_upcoming_approved_leave": has_upcoming_approved_leave,
                "shift_pattern": shift_pattern,
            },
            source_ids,
        )

    # -------------------------------------------------------------------------
    # Sub-calculator 3: Module Prerequisite DAG & Feasibility (DS13 + DS14)
    # -------------------------------------------------------------------------
    def _compute_prerequisite_dag_features(
        self,
        *,
        scenario_type: str,
        skill_gaps: Sequence[Mapping[str, Any]],
        supplementary_skills: Sequence[str],
        learning_modules: Sequence[Mapping[str, Any]],
        baseline_weekly_hours: float,
        effective_weekly_hours: float,
        min_upcoming_weekly_hours: float,
        days_to_deadline: Optional[int],
        high_load_windows: Sequence[Mapping[str, Any]],
        as_of_dt: datetime,
    ) -> Tuple[Dict[str, Any], List[str]]:
        source_ids: List[str] = []
        modules_by_id: Dict[str, Dict[str, Any]] = {
            str(m["module_id"]): dict(m) for m in learning_modules if m.get("module_id")
        }

        # Every selected module must trace back to a gap:
        #   * confirmed formal gaps (skill_gaps with gap > 0), and
        #   * supplementary skills (unverified Week-1 / PoC-brief requirements the employee does not hold).
        # Skills the employee already holds never select a module.
        formal_gaps: Set[str] = {
            normalize_skill(g["skill_name"]) for g in skill_gaps if g.get("gap") is not None and g["gap"] > 0
        }
        supplementary: Set[str] = {normalize_skill(s) for s in supplementary_skills if normalize_skill(s)} - formal_gaps

        def skills_of(mid: str) -> Set[str]:
            return {normalize_skill(s) for s in safe_json_list(modules_by_id[mid].get("skills_covered_json"))}

        def in_track(mid: str) -> bool:
            scenarios = {str(sc).upper() for sc in safe_json_list(modules_by_id[mid].get("target_scenarios_json"))}
            return not scenarios or scenario_type.upper() in scenarios or scenario_type.upper() == "HISTORICAL"

        selected_ids: Set[str] = {
            mid for mid in sorted(modules_by_id) if in_track(mid) and skills_of(mid) & (formal_gaps | supplementary)
        }
        covered = {sk for mid in selected_ids for sk in skills_of(mid)}

        # Another track's module may cover a CONFIRMED formal gap that this track's catalogue lacks; it is recorded
        # in cross_track_module_ids for the reviewer. Unverified supplementary skills never pull cross-track modules.
        cross_track: Set[str] = set()
        for mid in sorted(modules_by_id):
            if mid not in selected_ids and skills_of(mid) & (formal_gaps - covered):
                selected_ids.add(mid)
                cross_track.add(mid)
                covered |= skills_of(mid)
        uncovered_gap_skills = sorted((formal_gaps | supplementary) - covered)

        # Recursively pull in all transitive prerequisites from DS14
        queue = deque(sorted(selected_ids))
        while queue:
            cur_id = queue.popleft()
            mod = modules_by_id.get(cur_id)
            if not mod:
                continue
            for pre_id in safe_json_list(mod.get("prerequisites_json")):
                pre_str = str(pre_id)
                if pre_str in modules_by_id and pre_str not in selected_ids:
                    selected_ids.add(pre_str)
                    queue.append(pre_str)

        # Deterministic Kahn's topological sort with explicit cycle detection
        in_degree: Dict[str, int] = {mid: 0 for mid in selected_ids}
        dependents: Dict[str, List[str]] = defaultdict(list)
        for mid in selected_ids:
            prereqs = [str(p) for p in safe_json_list(modules_by_id[mid].get("prerequisites_json")) if str(p) in selected_ids]
            for pre in prereqs:
                dependents[pre].append(mid)
                in_degree[mid] += 1

        ready_nodes = sorted(mid for mid, deg in in_degree.items() if deg == 0)
        ordered_modules: List[str] = []
        depth_by_module: Dict[str, int] = {mid: 1 for mid in ready_nodes}

        while ready_nodes:
            cur = ready_nodes.pop(0)
            ordered_modules.append(cur)
            for nxt in sorted(dependents.get(cur, [])):
                depth_by_module[nxt] = max(depth_by_module.get(nxt, 1), depth_by_module[cur] + 1)
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    ready_nodes.append(nxt)
                    ready_nodes.sort()

        if len(ordered_modules) != len(selected_ids):
            raise PrerequisiteCycleError(
                f"Cyclic prerequisite graph detected among modules: {sorted(selected_ids - set(ordered_modules))}"
            )

        for mid in ordered_modules:
            source_ids.append(f"DS13:{mid}")

        dag_depth = max(depth_by_module.values(), default=0)
        total_hours = round(
            sum(float(modules_by_id[mid].get("estimated_hours", 0.0)) for mid in ordered_modules),
            2,
        )

        weeks_baseline = (
            round(total_hours / baseline_weekly_hours, 2) if baseline_weekly_hours > 0.0 else None
        )

        # Simulate week-by-week effective capacity across upcoming windows for realistic duration
        weeks_effective: Optional[float] = None
        if total_hours == 0.0:
            weeks_effective = 0.0
        elif baseline_weekly_hours > 0.0 or effective_weekly_hours > 0.0:
            rem_hours = total_hours
            sim_weeks = 0.0
            cur_week_start = as_of_dt.date()
            for _ in range(52):  # cap at 1 year
                cur_week_end = cur_week_start + timedelta(days=6)
                week_cap = baseline_weekly_hours if baseline_weekly_hours > 0 else effective_weekly_hours
                for w in high_load_windows:
                    ws = parse_iso_date(w["start_date"])
                    we = parse_iso_date(w["end_date"])
                    if ws and we and not (we < cur_week_start or ws > cur_week_end):
                        week_cap = min(week_cap, float(w["weekly_available_hours"]))
                if week_cap <= 0.0:
                    sim_weeks += 1.0
                elif rem_hours <= week_cap:
                    sim_weeks += rem_hours / week_cap
                    rem_hours = 0.0
                    break
                else:
                    rem_hours -= week_cap
                    sim_weeks += 1.0
                cur_week_start += timedelta(days=7)
            weeks_effective = round(sim_weeks, 2) if rem_hours == 0.0 else None

        # Feasibility classification
        if baseline_weekly_hours <= 0.0 and effective_weekly_hours <= 0.0:
            feasibility = "NO_CAPACITY"
        elif days_to_deadline is not None and weeks_effective is not None:
            available_weeks = max(days_to_deadline / 7.0, 0.01)
            if weeks_effective > available_weeks:
                feasibility = "AT_RISK"
            elif weeks_effective > 0.8 * available_weeks:
                feasibility = "TIGHT"
            else:
                feasibility = "FEASIBLE"
        elif min_upcoming_weekly_hours < 0.5 * max(baseline_weekly_hours, 0.01):
            feasibility = "TIGHT"
        else:
            feasibility = "FEASIBLE"

        return (
            {
                "uncovered_gap_skills": uncovered_gap_skills,
                "cross_track_module_ids": sorted(cross_track),
                "prerequisite_order": ordered_modules,
                "prerequisite_dag_depth": dag_depth,
                "total_required_learning_hours": total_hours,
                "estimated_weeks_at_baseline_capacity": weeks_baseline,
                "estimated_weeks_at_effective_capacity": weeks_effective,
                "schedule_feasibility_flag": feasibility,
            },
            source_ids,
        )


