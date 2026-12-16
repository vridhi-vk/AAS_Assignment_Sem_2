from __future__ import annotations

from .common import (REPO_ROOT, DEFAULT_DEMO_AS_OF, SNAPSHOT_NON_VALUE_FIELDS, LeakageViolationError,
                     PointInTimeUnavailableError, format_utc_iso, parse_utc_timestamp)
from .models import FeatureRecord, PipelineRequest
from .reader import GovernedFeatureDataReader
from .store import UnifiedFeatureStore
from .transformer import UnifiedFeatureTransformer

import copy
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple



from src.data_governance.readiness import (
    EmployeeNotReady,
)
from src.data_governance.secure_access import Identity
from src.data_ingestion.utils.audit_logger import StructuredAuditLogger


# =============================================================================
# 9. FEATURE PIPELINE SERVICE & SAFEGUARD AUDITORS (SKEW, LEAKAGE, FAIRNESS)
# =============================================================================

class Member4FeatureService:
    """
    High-level orchestrator for Section 4 Feature Engineering & Unified Feature Store.
    Supports:
      * Batch offline materialization (with historical PIT snapshots)
      * On-demand online serving (with millisecond cached lookup or live compute)
      * Event-driven schedule capacity recalculation (on DS23 schedule events)
      * Automated verification of Skew Parity, Leakage Prevention & Fairness Parity
    """

    def __init__(
        self,
        *,
        reader: GovernedFeatureDataReader,
        store: UnifiedFeatureStore,
        transformer: Optional[UnifiedFeatureTransformer] = None,
        audit_logger: Optional[StructuredAuditLogger] = None,
    ) -> None:
        self.reader = reader
        self.store = store
        self.audit = audit_logger
        self.transformer = transformer or UnifiedFeatureTransformer(
            feature_version=store.registry.feature_version,
            audit_logger=audit_logger,
        )

    def materialize_batch_offline(
        self,
        *,
        identity: Identity,
        as_of_timestamp: str = DEFAULT_DEMO_AS_OF,
        dataset_version: str = "v2.0.0",
        employee_ids: Optional[Sequence[str]] = None,
        include_historical: bool = False,
        also_sync_online: bool = True,
    ) -> Dict[str, Any]:
        """
        Batch materialization across employees. Isolates unready/quarantined
        employees (e.g. EMP104) without aborting the rest of the batch (LLD Section 02).
        """
        targets = (
            list(employee_ids)
            if employee_ids is not None
            else self.reader.list_eligible_employee_ids(identity, include_historical=include_historical)
        )
        materialized: Dict[str, FeatureRecord] = {}
        blocked: Dict[str, str] = {}

        for eid in targets:
            try:
                bundle, readiness = self.reader.load_clean_bundle(
                    eid,
                    identity,
                    enforce_readiness=True,
                    allow_historical_schedule_fallback=include_historical,
                )
                req = PipelineRequest(
                    employee_id=eid,
                    scenario_type=str(bundle["employee"].get("scenario_type", "onboarding")),
                    run_mode="batch",
                    requested_by=identity.actor_id,
                    as_of_timestamp=as_of_timestamp,
                    dataset_version=dataset_version,
                    feature_version=self.transformer.feature_version,
                )
                record = self.transformer.transform(
                    bundle,
                    req,
                    execution_mode="offline_batch",
                    readiness_status=str(readiness["status"]),
                    readiness_flags=list(readiness.get("flags", [])),
                )
                self.store.save_offline(record)
                if also_sync_online:
                    self.store.save_online(record)
                materialized[eid] = record

                if self.audit:
                    self.audit.log(
                        stage="FEATURE_BATCH_MATERIALIZE",
                        event_type="FEATURES_MATERIALIZED",
                        status="SUCCESS",
                        record_id=record.feature_id,
                        details={
                            "employee_id": eid,
                            "scenario_type": record.scenario_type,
                            "skill_match_rate": record.skill_match_rate,
                            "missing_skill_count": record.missing_skill_count,
                            "weekly_available_learning_hours": record.weekly_available_learning_hours,
                            "prerequisite_order": record.prerequisite_order,
                        },
                    )
            except EmployeeNotReady as exc:
                blocked[eid] = str(exc)
                if self.audit:
                    self.audit.log(
                        stage="FEATURE_BATCH_MATERIALIZE",
                        event_type="EMPLOYEE_BLOCKED_NOT_READY",
                        status="BLOCKED_QUARANTINE",
                        record_id=eid,
                        details={"reason": str(exc)},
                    )
            except PointInTimeUnavailableError as exc:
                # The employee's data did not exist yet at this cut-off: nothing is written, the batch continues.
                blocked[eid] = str(exc)
                if self.audit:
                    self.audit.log(
                        stage="FEATURE_BATCH_MATERIALIZE",
                        event_type="EMPLOYEE_BLOCKED_POINT_IN_TIME",
                        status="BLOCKED_LEAKAGE",
                        record_id=eid,
                        details={"reason": "POINT_IN_TIME_UNAVAILABLE"},
                    )

        return {"materialized": materialized, "blocked": blocked}

    def serve_online(
        self,
        *,
        employee_id: str,
        identity: Identity,
        as_of_timestamp: str = DEFAULT_DEMO_AS_OF,
        dataset_version: str = "v2.0.0",
        recompute: bool = True,
        allow_historical_schedule_fallback: bool = False,
    ) -> FeatureRecord:
        """On-demand online feature serving using the EXACT shared transformer."""
        if not recompute:
            cached = self.store.get_online_features(employee_id, self.transformer.feature_version)
            if cached is not None and cached.as_of_timestamp == format_utc_iso(as_of_timestamp):
                return cached

        bundle, readiness = self.reader.load_clean_bundle(
            employee_id,
            identity,
            enforce_readiness=True,
            allow_historical_schedule_fallback=allow_historical_schedule_fallback,
        )
        req = PipelineRequest(
            employee_id=employee_id,
            scenario_type=str(bundle["employee"].get("scenario_type", "onboarding")),
            run_mode="on_demand",
            requested_by=identity.actor_id,
            as_of_timestamp=as_of_timestamp,
            dataset_version=dataset_version,
            feature_version=self.transformer.feature_version,
        )
        record = self.transformer.transform(
            bundle,
            req,
            execution_mode="online_serving",
            readiness_status=str(readiness["status"]),
            readiness_flags=list(readiness.get("flags", [])),
        )
        self.store.save_online(record)
        return record

    def refresh_on_schedule_event(
        self,
        *,
        employee_id: str,
        schedule_event: Mapping[str, Any],
        identity: Identity,
        as_of_timestamp: str,
        dataset_version: str = "v2.0.0",
    ) -> Tuple[FeatureRecord, Dict[str, Any]]:
        """
        Event-driven capacity refresh for one work-schedule change event (DS23 row or LLD ScheduleEvent).

        The event's OWN effect is measured at one and the same as-of: ``without_event`` is the bundle with this event
        id removed (the DS23 row may already be in Silver), ``after`` is the bundle with it. Competency features must
        be identical in both worlds; capacity features may change. ``old_*`` is what downstream last saw (the stored
        online vector, usually computed at an earlier as-of) and is reported for context only.
        """
        before = self.store.get_online_features(employee_id, self.transformer.feature_version)
        bundle, readiness = self.reader.load_clean_bundle(employee_id, identity, enforce_readiness=True)

        # Normalize incoming LLD ScheduleEvent or DS23/Silver format into Silver schedule_signals shape
        event_id = str(schedule_event.get("event_id") or schedule_event.get("schedule_event_id")
                       or schedule_event.get("record_id") or f"EVT-{uuid.uuid4().hex[:6]}")
        normalized_event = {
            "schedule_event_id": event_id,
            "employee_id": employee_id,
            "source_id": "DS23",
            "event_type": str(schedule_event.get("event_type", "RELEASE_CRUNCH")).upper(),
            "start_date": str(schedule_event.get("effective_from") or schedule_event.get("start_date")),
            "end_date": str(schedule_event.get("effective_to") or schedule_event.get("end_date") or "2099-12-31"),
            "weekly_available_hours": float(
                schedule_event.get("weekly_available_learning_hours", schedule_event.get("weekly_available_hours", 0.0))
            ),
            "load_severity": str(schedule_event.get("load_severity", "HIGH")).upper(),
            "event_timestamp": format_utc_iso(schedule_event.get("event_timestamp", as_of_timestamp)),
            "dataset_version": dataset_version,
        }

        without_bundle = copy.deepcopy(bundle)
        without_bundle["schedule_signals"] = [
            sig for sig in bundle["schedule_signals"] if str(sig.get("schedule_event_id")) != event_id
        ]
        updated_bundle = copy.deepcopy(without_bundle)
        updated_bundle["schedule_signals"] = list(without_bundle["schedule_signals"]) + [normalized_event]

        req = PipelineRequest(
            employee_id=employee_id,
            scenario_type=str(bundle["employee"].get("scenario_type", "onboarding")),
            run_mode="event_driven",
            requested_by=identity.actor_id,
            as_of_timestamp=as_of_timestamp,
            dataset_version=dataset_version,
            feature_version=self.transformer.feature_version,
        )
        flags = list(readiness.get("flags", []))
        after = self.transformer.transform(updated_bundle, req, execution_mode="event_refresh",
                                           readiness_status=str(readiness["status"]), readiness_flags=flags)
        without_event = self.transformer.transform(without_bundle, req, execution_mode="event_refresh",
                                                   readiness_status=str(readiness["status"]), readiness_flags=flags)
        self.store.save_unified(after)

        capacity_keys = ("weekly_available_learning_hours", "min_upcoming_weekly_hours",
                         "estimated_weeks_at_effective_capacity", "schedule_feasibility_flag")
        diff = {
            "employee_id": employee_id,
            "event_id": event_id,
            "event_type": normalized_event["event_type"],
            "event_window": [normalized_event["start_date"], normalized_event["end_date"]],
            "event_received_at": normalized_event["event_timestamp"],
            "as_of_timestamp": format_utc_iso(as_of_timestamp),
            "old_as_of_timestamp": before.as_of_timestamp if before else None,
            "old_weekly_available_learning_hours": before.weekly_available_learning_hours if before else None,
            "old_estimated_weeks_effective": before.estimated_weeks_at_effective_capacity if before else None,
            "old_feasibility": before.schedule_feasibility_flag if before else None,
            "new_weekly_available_learning_hours": after.weekly_available_learning_hours,
            "new_min_upcoming_weekly_hours": after.min_upcoming_weekly_hours,
            "new_estimated_weeks_effective": after.estimated_weeks_at_effective_capacity,
            "new_feasibility": after.schedule_feasibility_flag,
            "weekly_hours_without_event_at_same_as_of": without_event.weekly_available_learning_hours,
            "min_upcoming_hours_without_event_at_same_as_of": without_event.min_upcoming_weekly_hours,
            "weeks_without_event_at_same_as_of": without_event.estimated_weeks_at_effective_capacity,
            "event_isolated_effect_weeks": (
                None if after.estimated_weeks_at_effective_capacity is None
                or without_event.estimated_weeks_at_effective_capacity is None
                else round(after.estimated_weeks_at_effective_capacity
                           - without_event.estimated_weeks_at_effective_capacity, 2)),
            "event_changed_capacity": any(getattr(after, k) != getattr(without_event, k) for k in capacity_keys),
            # same as-of, with vs without the event: the only honest isolation of the event's effect
            "competency_scores_invariant": (
                after.competency_feature_vector() == without_event.competency_feature_vector()),
            "new_feature_id": after.feature_id,
        }
        return after, diff

    # ---- Automated Safeguard Audits ----
    _VOLATILE = SNAPSHOT_NON_VALUE_FIELDS  # when/how it was computed + lineage; never the feature values

    def audit_offline_online_parity(
        self,
        *,
        employee_ids: Sequence[str],
        identity: Identity,
        as_of_timestamp: str = DEFAULT_DEMO_AS_OF,
        dataset_version: str = "v2.0.0",
    ) -> Dict[str, Any]:
        """
        Training-serving skew audit. Compares what the OFFLINE store (DuckDB) holds against what the ONLINE store
        (SQLite) holds after an independent recompute by a FRESHLY CONSTRUCTED transformer. Both sides are read back
        from their stores, so serialisation/round-trip differences (the usual source of real skew) are covered, not
        just determinism of one function. Because feature ids are content-addressed, equal ids also prove equal values.
        """
        fresh = UnifiedFeatureTransformer(feature_version=self.transformer.feature_version)
        hash_parity = fresh.transformation_hash == self.transformer.transformation_hash
        mismatches: List[Dict[str, Any]] = []
        checked = 0
        for eid in employee_ids:
            offline_rec = self.store.get_offline_features(
                eid, as_of_timestamp, self.transformer.feature_version, dataset_version=dataset_version)
            bundle, readiness = self.reader.load_clean_bundle(eid, identity, enforce_readiness=True)
            req = PipelineRequest(
                employee_id=eid,
                scenario_type=str(bundle["employee"].get("scenario_type", "onboarding")),
                run_mode="on_demand", requested_by=identity.actor_id, as_of_timestamp=as_of_timestamp,
                dataset_version=dataset_version, feature_version=self.transformer.feature_version,
            )
            recomputed = fresh.transform(bundle, req, execution_mode="online_serving",
                                         readiness_status=str(readiness["status"]),
                                         readiness_flags=list(readiness.get("flags", [])))
            self.store.save_online(recomputed)
            online_rec = self.store.get_online_features(eid, self.transformer.feature_version)
            checked += 1
            if offline_rec is None or online_rec is None:
                mismatches.append({"employee_id": eid, "error": "Missing offline or online snapshot"})
                continue
            off = {k: v for k, v in offline_rec.to_dict().items() if k not in self._VOLATILE}
            on = {k: v for k, v in online_rec.to_dict().items() if k not in self._VOLATILE}
            if off != on or offline_rec.feature_id != online_rec.feature_id:
                mismatches.append({"employee_id": eid, "diff_keys": [k for k in off if off.get(k) != on.get(k)]})
        return {
            "passed": hash_parity and not mismatches,
            "employees_checked": checked,
            "transformation_hash": self.transformer.transformation_hash,
            "transformation_hash_parity_fresh_instance": hash_parity,
            "mismatches": mismatches,
        }

    @staticmethod
    def _fairness_thresholds() -> Dict[str, float]:
        """Thresholds come from Member 1's config/metrics_config.yaml, not from literals in the audit."""
        import yaml

        path = REPO_ROOT / "config" / "metrics_config.yaml"
        fairness = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("fairness", {}) if path.exists() else {}
        return {
            "shift_score_difference_max_pp": float(fairness.get("shift_score_difference_max_pp", 0)),
            "leave_score_difference_max_pp": float(fairness.get("leave_score_difference_max_pp", 0)),
            "training_during_leave_max_hours": float(fairness.get("training_during_leave_max_hours", 0)),
        }

    def audit_counterfactual_fairness(
        self,
        *,
        employee_ids: Sequence[str],
        identity: Identity,
        as_of_timestamp: str = DEFAULT_DEMO_AS_OF,
        dataset_version: str = "v2.0.0",
    ) -> Dict[str, Any]:
        """
        Matched-profile counterfactuals per employee (same person, only the schedule changed):
          A. rotational night shift (3.0 h/week signal)       B. approved leave covering the as-of window.
        Passes when competency/fitment features are identical in both worlds, score differences are within the
        ``fairness`` thresholds of metrics_config.yaml, and leave produces zero training hours. Also records whether
        capacity responded, to show the test is not vacuous (capacity MAY change; competency MAY NOT).
        """
        limits = self._fairness_thresholds()
        results: List[Dict[str, Any]] = []
        max_shift_diff_pp = max_leave_diff_pp = 0.0
        all_passed = True

        for eid in employee_ids:
            bundle, _ = self.reader.load_clean_bundle(eid, identity, enforce_readiness=True)
            req = PipelineRequest(
                employee_id=eid, scenario_type=str(bundle["employee"].get("scenario_type", "onboarding")),
                run_mode="on_demand", requested_by=identity.actor_id, as_of_timestamp=as_of_timestamp,
                dataset_version=dataset_version, feature_version=self.transformer.feature_version,
            )
            base_rec = self.transformer.transform(bundle, req)
            base_comp = base_rec.competency_feature_vector()

            night_bundle = copy.deepcopy(bundle)
            night_bundle["employee"]["shift_pattern"] = "ROTATIONAL_NIGHT"
            night_bundle["schedule_signals"].append({
                "schedule_event_id": f"CF-SHIFT-{eid}", "employee_id": eid, "source_id": "DS19",
                "event_type": "ROTATIONAL_NIGHT", "start_date": "2026-12-01", "end_date": "2026-12-31",
                "weekly_available_hours": 3.0, "load_severity": "HIGH",
                "event_timestamp": "2026-12-01T08:00:00Z", "dataset_version": dataset_version,
            })
            night_rec = self.transformer.transform(night_bundle, req)
            shift_gap_diff = abs(base_rec.weighted_competency_gap_score - night_rec.weighted_competency_gap_score)
            max_shift_diff_pp = max(max_shift_diff_pp, shift_gap_diff)
            shift_exact_parity = base_comp == night_rec.competency_feature_vector()

            leave_bundle = copy.deepcopy(bundle)
            as_of_d = parse_utc_timestamp(as_of_timestamp).date()  # type: ignore[union-attr]
            leave_bundle["schedule_signals"].append({
                "schedule_event_id": f"CF-LEAVE-{eid}", "employee_id": eid, "source_id": "DS18",
                "event_type": "APPROVED_LEAVE", "start_date": as_of_d.isoformat(),
                "end_date": (as_of_d + timedelta(days=5)).isoformat(), "weekly_available_hours": 0.0,
                "load_severity": "CRITICAL", "event_timestamp": "2026-12-01T08:00:00Z",
                "dataset_version": dataset_version,
            })
            leave_rec = self.transformer.transform(leave_bundle, req)
            leave_gap_diff = abs(base_rec.weighted_competency_gap_score - leave_rec.weighted_competency_gap_score)
            max_leave_diff_pp = max(max_leave_diff_pp, leave_gap_diff)
            leave_exact_parity = base_comp == leave_rec.competency_feature_vector()
            leave_hours = leave_rec.weekly_available_learning_hours
            leave_ok = leave_hours <= limits["training_during_leave_max_hours"] and leave_rec.has_upcoming_approved_leave

            emp_ok = (
                shift_exact_parity and leave_exact_parity and leave_ok
                and shift_gap_diff <= limits["shift_score_difference_max_pp"]
                and leave_gap_diff <= limits["leave_score_difference_max_pp"]
            )
            all_passed = all_passed and emp_ok
            results.append({
                "employee_id": eid,
                "shift_competency_parity": shift_exact_parity, "shift_score_diff_pp": round(shift_gap_diff, 4),
                "leave_competency_parity": leave_exact_parity, "leave_score_diff_pp": round(leave_gap_diff, 4),
                "leave_effective_hours": leave_hours, "leave_blocks_training_hours": leave_ok,
                "capacity_responded_to_leave": leave_hours != base_rec.weekly_available_learning_hours,
                "passed": emp_ok,
            })

        return {
            "passed": all_passed, "thresholds": limits,
            "max_shift_score_diff_pp": round(max_shift_diff_pp, 4),
            "max_leave_score_diff_pp": round(max_leave_diff_pp, 4),
            "details": results,
        }

    def audit_temporal_leakage_prevention(
        self,
        *,
        identity: Identity,
        dataset_version: str = "v2.0.0",
        promotion_employee_id: str = "EMP102",
        historical_employee_id: str = "EMP201",
    ) -> Dict[str, Any]:
        """
        Leakage audit with three independent, data-derived checks (no literals):
          1. Point in time: for the historical employee, the pre-assessment average at an as-of BEFORE the assessment
             is None and AFTER it equals the mean of ``pre_score`` computed here directly from the raw rows.
          2. Outcome perturbation: flipping ``promotion_nominated``, inflating ``post_score``/``passed``, adding a
             FUTURE-dated appraisal, a FUTURE-dated DS12 assignment, a JD version that is not yet in force and an
             UNDATED delivery row must leave every feature unchanged.
          3. Strict mode: a future-dated record is rejected with ``LeakageViolationError``.
          4. A profile recorded after the cut-off is refused (``PointInTimeUnavailableError``), never used.
        """
        hist, _ = self.reader.load_clean_bundle(
            historical_employee_id, identity, enforce_readiness=False, allow_historical_schedule_fallback=True
        )
        rows = hist.get("historical_assessments", [])
        before_ts, after_ts = "2025-10-01T00:00:00Z", "2025-11-01T00:00:00Z"
        expected_after = [float(r["pre_score"]) for r in rows
                          if r.get("pre_score") is not None
                          and parse_utc_timestamp(r.get("assessed_at")) <= parse_utc_timestamp(after_ts)]
        expected_after_avg = round(sum(expected_after) / len(expected_after), 2) if expected_after else None

        def _rec(bundle: Mapping[str, Any], as_of: str, *, scenario: Optional[str] = None,
                 strict: bool = False) -> FeatureRecord:
            request = PipelineRequest(
                employee_id=str(bundle["employee"]["employee_id"]),
                scenario_type=scenario or str(bundle["employee"].get("scenario_type")),
                as_of_timestamp=as_of, dataset_version=dataset_version,
            )
            return self.transformer.transform(bundle, request, strict_no_future=strict)

        rec_before = _rec(hist, before_ts, scenario="historical")
        rec_after = _rec(hist, after_ts, scenario="historical")
        strict_rejected = False
        try:
            _rec(hist, before_ts, scenario="historical", strict=True)
        except LeakageViolationError:
            strict_rejected = True

        promo, _ = self.reader.load_clean_bundle(promotion_employee_id, identity, enforce_readiness=True)
        base = _rec(promo, DEFAULT_DEMO_AS_OF)
        tampered = copy.deepcopy(promo)
        for appraisal in tampered.get("appraisals", []):
            appraisal["promotion_nominated"] = 1 - int(appraisal.get("promotion_nominated") or 0)
            appraisal["promotion_outcome"] = "PROMOTED"
        tampered["appraisals"].append({
            "appraisal_id": "APR-FUTURE-LEAK", "employee_id": promotion_employee_id, "cycle_name": "FUTURE",
            "appraisal_rating": 1.0, "promotion_nominated": 0, "development_gaps_json": "[]",
            "event_timestamp": "2027-06-30T00:00:00Z",
        })
        for assessment in tampered.get("historical_assessments", []):
            assessment["post_score"], assessment["passed"] = 100.0, 1
        future_ts = "2027-06-30T00:00:00Z"
        tampered["tech_stack_assignments"] = list(tampered.get("tech_stack_assignments", [])) + [{
            "stack_assignment_id": "STK-FUTURE-LEAK", "employee_id": promotion_employee_id,
            "assignment_name": "Future assignment", "current_stack_json": "[]", "target_stack_json": '["Rust"]',
            "ramp_up_urgency": "CRITICAL", "target_delivery_date": "2027-07-31", "event_timestamp": future_ts,
        }]
        current_jds = list(tampered.get("target_jd", []))
        tampered["target_jd"] = [{
            **(current_jds[0] if current_jds else {}), "jd_version": "v9.9", "is_active": 1,
            "required_skills_json": '["Rust", "Kubernetes"]', "effective_from": "2027-06-30",
            "event_timestamp": "2027-05-01T00:00:00Z",
        }] + current_jds                                     # listed first: would win if not time-filtered
        tampered["project_delivery_history"] = list(tampered.get("project_delivery_history", [])) + [{
            "delivery_id": "DEL-UNDATED-LEAK", "employee_id": promotion_employee_id, "tech_stack_used": "Rust",
            "delivery_outcome": "DELAYED", "project_name": "Undated", "role_in_project": "Lead",
        }]
        perturbed = _rec(tampered, DEFAULT_DEMO_AS_OF)
        ignore = {"computed_at", "execution_mode", "feature_id"}
        invariant = ({k: v for k, v in base.to_dict().items() if k not in ignore}
                     == {k: v for k, v in perturbed.to_dict().items() if k not in ignore})

        future_profile = copy.deepcopy(promo)
        future_profile["employee"]["event_timestamp"] = future_ts
        try:
            _rec(future_profile, DEFAULT_DEMO_AS_OF)
            future_profile_rejected = False
        except PointInTimeUnavailableError:
            future_profile_rejected = True

        pit_ok = rec_before.historical_pre_assessment_avg is None and rec_after.historical_pre_assessment_avg == expected_after_avg
        return {
            "passed": pit_ok and invariant and strict_rejected and future_profile_rejected,
            "future_profile_rejected": future_profile_rejected,
            "point_in_time_ok": pit_ok,
            "historical_employee_id": historical_employee_id,
            "pre_avg_before_assessment": rec_before.historical_pre_assessment_avg,
            "pre_avg_after_assessment": rec_after.historical_pre_assessment_avg,
            "expected_pre_avg_after_from_raw_rows": expected_after_avg,
            "outcome_perturbation_invariant": invariant,
            "strict_future_rejection_triggered": strict_rejected,
        }
