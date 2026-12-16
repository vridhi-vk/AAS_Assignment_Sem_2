"""Builds Member 5's planning inputs (``FeatureRecord`` + ``CleanBundle``) from real Silver data.

Every read goes through a governed path under an explicit ``Identity``; this module never touches a store:
  * employee features (skill gaps, capacity, prerequisite hint, ramp-up urgency) come from Member 4's
    ``GovernedFeatureAccess`` (the feature store must have been materialised by the flow's ``feature_store`` stage);
  * catalogue, rubrics, reviewer directory, schedule signals come from ``SecureDataAccessService``.

Assumptions (also listed in docs/member5_integration.md):
  A1. Silver modules carry no target level. A module is assumed to teach each of its skills up to the highest level
      any DS04 row requires for that skill (``DEFAULT_REQUIRED_LEVEL`` when none does).
  A2. DS15 reviewer roles are REPORTING_MANAGER, SME_ASSESSOR and POC_LEAD. Managers come from DS01 ``manager_id``,
      SMEs and POC leads from DS16 (``reviewer_role``; skills parsed from ``specialty_domain``). If no eligible POC lead
      exists, those modules get a ``NO_AUTHORISED_REVIEWER`` warning for a human to resolve instead of an invented reviewer.
  A3. DS23 rows are live schedule-change events: they are never part of the baseline calendar, they are delivered
      to the schedule listener. Any other signal newer than ``as_of`` is treated the same way.
  A4. An unverified skill (``unknown_skill_ids``) is never silently 0 and never silently satisfied: the plan carries
      an ``UNVERIFIED_SKILL_REVIEW_REQUIRED`` warning.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from src.plan_engine.common.constants import IST, SCENARIO_TYPES
from src.plan_engine.common.contracts import (
    Assignment,
    Availability,
    CapacityOverride,
    CleanBundle,
    FeatureRecord,
    LearningModule,
    Reviewer,
    RubricCriterion,
    RubricTemplate,
    ScheduleEvent,
    SkillGap,
    SkillTarget,
    TimeWindow,
)
from src.data_governance.secure_access import Identity, SecureDataAccessService
from src.feature_engineering import GovernedFeatureAccess
from src.plan_engine.scheduling.scheduler import parse_timestamp

DEFAULT_REQUIRED_LEVEL = 3
LIVE_EVENT_SOURCES = {"DS23"}

_LEAVE_TYPES = {"APPROVED_LEAVE"}
_SHIFT_TYPES = {"ROTATIONAL_NIGHT", "DAY_GENERAL"}


class PlanningNotApplicable(Exception):
    """The employee must not receive a plan; ``reason`` is a stable code, never data."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class PlanningInputs:
    features: FeatureRecord
    clean: CleanBundle
    pending_events: list[ScheduleEvent] = field(default_factory=list)  # live (DS23 / newer than ``as_of``) signals
    target_role_or_poc: str = ""
    rubric_roles: dict[str, str] = field(default_factory=dict)  # rubric_id -> designated reviewer role
    feature_version: str = ""
    flags: list[str] = field(default_factory=list)  # M4 readiness / withheld flags, carried for audit


def skill_id(name: str) -> str:
    """Normalise a skill name to an LLD-style id: 'System Design' -> 'SK-SYSTEM-DESIGN'."""
    return "SK-" + re.sub(r"[^A-Z0-9]+", "-", name.upper()).strip("-")


def _json_list(value: Any) -> list:
    if isinstance(value, list):
        return value
    if value in (None, ""):
        return []
    return json.loads(value)


def _ist_midnight_utc(day: str, plus_days: int = 0) -> str:
    start = datetime.combine(date.fromisoformat(day) + timedelta(days=plus_days), datetime.min.time(), tzinfo=IST)
    return start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _window(start_date: str, end_date: str) -> TimeWindow:
    """Inclusive calendar dates (IST) -> half-open UTC window."""
    return TimeWindow(start_at=_ist_midnight_utc(start_date), end_at=_ist_midnight_utc(end_date, 1))


class SilverPlanningAdapter:
    def __init__(
        self,
        access: SecureDataAccessService,
        identity: Identity,
        feature_access: GovernedFeatureAccess,
    ) -> None:
        self._access = access
        self._identity = identity
        self._features = feature_access

    # ------------------------------------------------------------------ public
    def build(self, employee_id: str, as_of: datetime) -> PlanningInputs:
        if as_of.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        who = self._identity
        profile = self._access.get_profile(who, employee_id)
        if not profile:  # quarantined / unknown: Silver holds no validated profile, so no plan
            raise PlanningNotApplicable("NO_VALIDATED_PROFILE")
        scenario = str(profile.get("scenario_type", "")).lower()
        if scenario not in SCENARIO_TYPES:
            raise PlanningNotApplicable("SCENARIO_NOT_PLANNABLE")
        record = self._features.get_features_as_of(who, employee_id, as_of)
        if record is None:  # blocked by M4 readiness, or the feature stage has not run for this as-of
            raise PlanningNotApplicable("NO_FEATURES_AT_AS_OF")
        planning = self._access.get_planning_context(who, employee_id)
        learning = self._access.get_learning_context(who, employee_id)
        matrix = self._access.get_competency_catalogue(who)
        module_rows = self._access.get_learning_modules(who)
        rubric_rows = self._access.get_rubric_templates(who)

        stacks = learning.get("tech_stack_assignments", []) if learning else []
        clean = CleanBundle(
            employee=self._employee(profile, planning),
            skill_evidence=[],  # levels come from the M4 gaps; Silver holds skill names only
            assignment=self._assignment(profile, stacks, as_of),
            availability=Availability(employee_id=employee_id, weekly_available_learning_hours=0.0, effective_from=""),
            learning_modules=self._modules(module_rows, rubric_rows, matrix),
            rubrics=self._rubrics(rubric_rows),
            reviewers=self.reviewers_for(employee_id, planning=planning, modules=module_rows, matrix=matrix),
            dataset_version=str(profile.get("dataset_version", "")),
        )
        baseline = record.baseline_weekly_learning_hours
        availability, pending = self._availability(
            profile, planning, as_of, float(baseline if baseline is not None else (profile.get("weekly_learning_hours") or 0.0))
        )
        clean.availability = availability
        features = self._map_features(record, {e.event_id for e in pending})
        return PlanningInputs(
            features=features,
            clean=clean,
            pending_events=pending,
            target_role_or_poc=str(profile.get("target_role_id") or profile.get("target_role") or ""),
            rubric_roles={str(r["rubric_id"]): str(r["designated_reviewer_role"]) for r in rubric_rows},
            feature_version=str(record.feature_version),
            flags=list(record.readiness_flags),
        )

    def reviewers_for(
        self,
        employee_id: str,
        *,
        planning: Optional[dict] = None,
        modules: Optional[list[dict]] = None,
        matrix: Optional[list[dict]] = None,
    ) -> list[Reviewer]:
        """Reviewer pool for an employee (manager + SMEs). Independent of the feature store."""
        who = self._identity
        planning = planning if planning is not None else self._access.get_planning_context(who, employee_id)
        modules = modules if modules is not None else self._access.get_learning_modules(who)
        matrix = matrix if matrix is not None else self._access.get_competency_catalogue(who)
        return self._reviewers(planning, self._access.get_reviewer_directory(who), modules, matrix)

    # ------------------------------------------------------------------ features (Member 4 -> Member 5 contract)
    @staticmethod
    def _required_levels(matrix: list[dict]) -> dict[str, int]:
        """Highest DS04 level any JD requires per skill (used for module targets, A1)."""
        levels: dict[str, int] = {}
        for row in matrix:
            name = str(row["competency_name"])
            levels[name] = max(levels.get(name, 0), int(row["required_level"]))
        return levels

    @staticmethod
    def _map_features(record: Any, live_event_ids: set[str]) -> FeatureRecord:
        """Translate Member 4's ``FeatureRecord`` into the engine's contract. Nothing is derived or defaulted here."""
        gaps = [
            SkillGap(
                skill_id=str(g["skill_id"]),
                current_level=g.get("current_level"),
                required_level=int(g["required_level"]),
                gap=g.get("gap"),
                priority=str(g.get("priority", "normal")),
                source_record_ids=[str(s) for s in g.get("source_record_ids", [])],
            )
            for g in record.skill_gaps
        ]
        # Live events are delivered to the schedule listener, so they are not part of the baseline load windows.
        high_load = [
            _window(str(w["start_date"]), str(w["end_date"]))
            for w in record.high_load_windows
            if str(w.get("event_id")) not in live_event_ids
        ]
        return FeatureRecord(
            feature_id=str(record.feature_id),
            employee_id=str(record.employee_id),
            scenario_type=str(record.scenario_type).lower(),
            dataset_version=str(record.dataset_version),
            feature_version=str(record.feature_version),
            as_of_timestamp=str(record.as_of_timestamp),
            skill_match_rate=record.skill_match_rate,
            missing_skill_count=int(record.missing_skill_count),
            skill_gaps=gaps,
            unknown_skill_ids=sorted(str(s) for s in record.unknown_skill_ids),
            weekly_available_learning_hours=float(record.weekly_available_learning_hours),
            ramp_up_urgency=str(record.ramp_up_urgency),
            high_load_windows=high_load,
            prerequisite_order=[str(m) for m in record.prerequisite_order],
            source_record_ids=[str(s) for s in record.source_record_ids],
        )

    # ------------------------------------------------------------------ clean bundle
    @staticmethod
    def _employee(profile: dict, planning: dict) -> dict[str, Any]:
        return {
            "employee_id": profile["employee_id"],
            "scenario_type": str(profile["scenario_type"]).lower(),
            "current_role_id": profile.get("current_role_id"),
            "target_role_id": profile.get("target_role_id"),
            "department": profile.get("department"),
            "manager_id": planning.get("manager_id"),
        }

    @staticmethod
    def _assignment(profile: dict, stacks: list[dict], as_of: datetime) -> Optional[Assignment]:
        if not stacks:
            return None
        stack = stacks[0]
        return Assignment(
            assignment_id=str(stack["stack_assignment_id"]),
            employee_id=str(profile["employee_id"]),
            target_role_id=str(profile.get("target_role_id") or ""),
            target_jd_version="unversioned",
            target_stack=[str(s) for s in _json_list(stack.get("target_stack_json"))],
            start_date=as_of.astimezone(IST).date().isoformat(),
            deadline=str(stack["target_delivery_date"]),
            brief_source_id=str(stack.get("source_id", "DS12")),
        )

    def _modules(self, modules: list[dict], rubrics: list[dict], matrix: list[dict]) -> list[LearningModule]:
        max_levels = self._required_levels(matrix)
        rubric_by_module = {str(r["module_id"]): r for r in rubrics}
        result = []
        for row in modules:
            rubric = rubric_by_module.get(str(row["module_id"]))
            result.append(
                LearningModule(
                    module_id=str(row["module_id"]),
                    module_version=str(row["catalog_version"]),
                    title=str(row["module_title"]),
                    skill_targets=[
                        SkillTarget(skill_id(str(n)), max_levels.get(str(n), DEFAULT_REQUIRED_LEVEL))
                        for n in _json_list(row.get("skills_covered_json"))
                    ],
                    duration_hours=float(row["estimated_hours"]),
                    prerequisite_module_ids=[str(p) for p in _json_list(row.get("prerequisites_json"))],
                    rubric_id=str(rubric["rubric_id"]) if rubric else "",
                    rubric_version=str(rubric["rubric_version"]) if rubric else "",
                )
            )
        return result

    @staticmethod
    def _rubrics(rows: list[dict]) -> list[RubricTemplate]:
        return [
            RubricTemplate(
                rubric_id=str(r["rubric_id"]),
                rubric_version=str(r["rubric_version"]),
                task=str(r["practical_task_title"]),
                deliverable=str(r["practical_task_spec"]),
                criteria=[
                    RubricCriterion(f"{r['rubric_id']}-C{i}", str(c["criterion"]), float(c["weight"]))
                    for i, c in enumerate(_json_list(r.get("criteria_json")), start=1)
                ],
                pass_threshold=float(r["pass_threshold_score"]),
                reviewer_role=str(r["designated_reviewer_role"]),
            )
            for r in rows
        ]

    def _reviewers(
        self, planning: dict, smes: list[dict], modules: list[dict], matrix: list[dict]
    ) -> list[Reviewer]:
        known_skills = {str(n) for n in self._required_levels(matrix)}
        for row in modules:
            known_skills.update(str(n) for n in _json_list(row.get("skills_covered_json")))
        reviewers = [
            Reviewer(
                reviewer_id=str(s["sme_id"]),
                role=str(s.get("reviewer_role") or "SME_ASSESSOR"),
                skill_ids=sorted(
                    skill_id(n)
                    for n in known_skills
                    if re.search(rf"(?<![A-Za-z0-9]){re.escape(n)}(?![A-Za-z0-9])", str(s["specialty_domain"]), re.I)
                ),
            )
            for s in smes
        ]
        manager = planning.get("manager_id")
        if manager:
            reviewers.append(Reviewer(reviewer_id=str(manager), role="REPORTING_MANAGER", skill_ids=[]))
        return reviewers

    # ------------------------------------------------------------------ availability and live events
    def _availability(
        self, profile: dict, planning: dict, as_of: datetime, baseline_hours: float
    ) -> tuple[Availability, list[ScheduleEvent]]:
        employee_id = str(profile["employee_id"])
        today = as_of.astimezone(IST).date()
        shift = str(planning.get("shift_pattern") or profile.get("shift_pattern") or "general").lower()
        availability = Availability(
            employee_id=employee_id,
            weekly_available_learning_hours=baseline_hours,
            effective_from=today.isoformat(),
            shift_type="general" if shift == "day_general" else shift,
        )
        pending: list[ScheduleEvent] = []
        signals = sorted(
            planning.get("signals", []),
            key=lambda s: (parse_timestamp(str(s["event_timestamp"])), str(s["schedule_event_id"])),
        )
        for sig in signals:
            live = str(sig.get("source_id")) in LIVE_EVENT_SOURCES or parse_timestamp(str(sig["event_timestamp"])) > as_of
            if live:
                pending.append(self._to_event(sig))
                continue
            if date.fromisoformat(str(sig["end_date"])) < today:
                continue  # already over at plan time
            if str(sig["event_type"]) in _LEAVE_TYPES:
                availability.leave_windows.append(_window(str(sig["start_date"]), str(sig["end_date"])))
            else:
                availability.capacity_overrides.append(
                    CapacityOverride(
                        event_id=str(sig["schedule_event_id"]),
                        event_timestamp=str(sig["event_timestamp"]),
                        effective_from=str(sig["start_date"]),
                        effective_to=str(sig["end_date"]),
                        weekly_hours=float(sig["weekly_available_hours"]),
                    )
                )
        return availability, pending

    @staticmethod
    def _to_event(sig: dict) -> ScheduleEvent:
        kind = str(sig["event_type"])
        if kind in _LEAVE_TYPES:
            event_type, hours, leave = "leave", None, [_window(str(sig["start_date"]), str(sig["end_date"]))]
        else:
            event_type = "shift_change" if kind in _SHIFT_TYPES else (
                "availability_change" if kind == "BASELINE_CAPACITY" else "workload_change"
            )
            hours, leave = float(sig["weekly_available_hours"]), []
        return ScheduleEvent(
            event_id=str(sig["schedule_event_id"]),
            employee_id=str(sig["employee_id"]),
            event_type=event_type,
            event_timestamp=str(sig["event_timestamp"]),
            effective_from=str(sig["start_date"]),
            effective_to=str(sig["end_date"]),
            weekly_available_learning_hours=hours,
            reason_code=kind.lower(),
            source_record_id=str(sig["schedule_event_id"]),
            leave_windows=leave,
        )
