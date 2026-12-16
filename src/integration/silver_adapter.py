"""Builds Member 5's planning inputs (``FeatureRecord`` + ``CleanBundle``) from real Silver data.

Every read goes through ``SecureDataAccessService`` under an explicit ``Identity``; this module never touches a
store. Member 4's feature layer is not delivered yet, so ``FeatureRecord`` is derived here from DS01/DS04/DS12
with the documented interim assumptions below. When M4 ships, replace ``_build_features`` and keep the rest.

Interim assumptions (also listed in docs/member5_integration.md):
  A1. Silver stores skills as names ("Git"), not levels. A skill the employee does not list is treated as level 0
      (a verified gap); a listed skill has an unrecorded level and stays UNKNOWN (null, flagged for review),
      never silently 0 and never silently satisfied.
  A2. Required level comes from the DS04 matrix row for the target JD. Skills without a DS04 row use
      ``DEFAULT_REQUIRED_LEVEL``.
  A3. Silver modules carry no target level. A module is assumed to teach each of its skills up to the highest level
      any DS04 row requires for that skill (``DEFAULT_REQUIRED_LEVEL`` when none does).
  A4. Gap priority: ``critical`` when DS12 ramp-up urgency is CRITICAL, ``high`` when the DS04 weight is at least
      ``HIGH_WEIGHT``, otherwise ``normal``.
  A5. DS15 reviewer roles are REPORTING_MANAGER, SME_ASSESSOR and POC_LEAD. Managers come from DS01 ``manager_id``,
      SMEs from DS16 (skills parsed from ``specialty_domain``). No directory lists POC leads, so those modules get a
      ``NO_AUTHORISED_REVIEWER`` warning for a human to resolve instead of an invented reviewer.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from src.common.constants import IST, SCENARIO_TYPES
from src.common.contracts import (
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
from src.quality_governance.secure_access import Identity, SecureDataAccessService
from src.scheduling.scheduler import parse_timestamp

DEFAULT_REQUIRED_LEVEL = 3
HIGH_WEIGHT = 0.35
FEATURE_VERSION = "interim-m5-1.0"

_LEAVE_TYPES = {"APPROVED_LEAVE"}
_SHIFT_TYPES = {"ROTATIONAL_NIGHT", "DAY_GENERAL"}
_HIGH_LOAD = {"HIGH", "CRITICAL"}


class PlanningNotApplicable(Exception):
    """The employee must not receive a plan; ``reason`` is a stable code, never data."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class PlanningInputs:
    features: FeatureRecord
    clean: CleanBundle
    pending_events: list[ScheduleEvent] = field(default_factory=list)  # signals newer than ``as_of``
    target_role_or_poc: str = ""
    rubric_roles: dict[str, str] = field(default_factory=dict)  # rubric_id -> designated reviewer role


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
    def __init__(self, access: SecureDataAccessService, identity: Identity) -> None:
        self._access = access
        self._identity = identity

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
        planning = self._access.get_planning_context(who, employee_id)
        learning = self._access.get_learning_context(who, employee_id)
        matrix = self._access.get_competency_catalogue(who)
        module_rows = self._access.get_learning_modules(who)
        rubric_rows = self._access.get_rubric_templates(who)
        sme_rows = self._access.get_reviewer_directory(who)

        stacks = learning.get("tech_stack_assignments", []) if learning else []
        clean = CleanBundle(
            employee=self._employee(profile, planning),
            skill_evidence=[],  # Silver holds skill names only (A1)
            assignment=self._assignment(profile, stacks, as_of),
            availability=Availability(employee_id=employee_id, weekly_available_learning_hours=0.0, effective_from=""),
            learning_modules=self._modules(module_rows, rubric_rows, matrix),
            rubrics=self._rubrics(rubric_rows),
            reviewers=self._reviewers(planning, sme_rows, module_rows, matrix),
            dataset_version=str(profile.get("dataset_version", "")),
        )
        availability, pending = self._availability(profile, planning, as_of)
        clean.availability = availability
        features = self._build_features(profile, stacks, matrix, planning, as_of)
        return PlanningInputs(
            features=features,
            clean=clean,
            pending_events=pending,
            target_role_or_poc=str(profile.get("target_role_id") or profile.get("target_role") or ""),
            rubric_roles={str(r["rubric_id"]): str(r["designated_reviewer_role"]) for r in rubric_rows},
        )

    # ------------------------------------------------------------------ features (interim M4 stand-in)
    @staticmethod
    def _required_levels(matrix: list[dict]) -> dict[str, int]:
        """Highest DS04 level any JD requires per skill (used for module targets, A3)."""
        levels: dict[str, int] = {}
        for row in matrix:
            name = str(row["competency_name"])
            levels[name] = max(levels.get(name, 0), int(row["required_level"]))
        return levels

    def _build_features(
        self,
        profile: dict,
        stacks: list[dict],
        matrix: list[dict],
        planning: dict,
        as_of: datetime,
    ) -> FeatureRecord:
        employee_id = str(profile["employee_id"])
        existing = {str(s) for s in _json_list(profile.get("existing_skills_json"))}
        required = [str(s) for s in _json_list(profile.get("required_skills_json"))]
        target_jd = profile.get("target_role_id")
        by_skill = {str(r["competency_name"]): r for r in matrix if r["jd_id"] == target_jd}
        urgency = next((str(s.get("ramp_up_urgency", "")).lower() for s in stacks), "")
        gaps: list[SkillGap] = []
        unknown: list[str] = []
        for name in required:
            row = by_skill.get(name)
            required_level = int(row["required_level"]) if row else DEFAULT_REQUIRED_LEVEL
            sources = [str(row["matrix_id"])] if row else [f"DS01:{employee_id}"]
            if urgency == "critical":
                priority = "critical"
            elif row and float(row["weight"]) >= HIGH_WEIGHT:
                priority = "high"
            else:
                priority = "normal"
            if name in existing:  # listed but level unrecorded (A1): unknown, not a verified gap
                unknown.append(skill_id(name))
                gaps.append(SkillGap(skill_id(name), None, required_level, None, priority, sources))
            else:
                gaps.append(SkillGap(skill_id(name), 0, required_level, required_level, priority, sources))
        matched = sum(1 for n in required if n in existing)
        high_load = [
            _window(str(s["start_date"]), str(s["end_date"]))
            for s in planning.get("signals", [])
            if str(s.get("load_severity")) in _HIGH_LOAD and str(s["event_type"]) not in _LEAVE_TYPES
        ]
        return FeatureRecord(
            feature_id=f"FEAT-INTERIM-{employee_id}-{profile.get('dataset_version')}",
            employee_id=employee_id,
            scenario_type=str(profile["scenario_type"]).lower(),
            dataset_version=str(profile.get("dataset_version", "")),
            feature_version=FEATURE_VERSION,
            as_of_timestamp=as_of.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            skill_match_rate=(matched / len(required)) if required else None,
            missing_skill_count=sum(1 for g in gaps if g.gap and g.gap > 0),
            skill_gaps=gaps,
            unknown_skill_ids=sorted(unknown),
            weekly_available_learning_hours=float(profile.get("weekly_learning_hours") or 0.0),
            ramp_up_urgency=urgency or "normal",
            high_load_windows=high_load,
            prerequisite_order=[],  # M4 hint not available; the generator orders by prerequisites itself
            source_record_ids=[f"DS01:{employee_id}"] + sorted({s for g in gaps for s in g.source_record_ids}),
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
                role="SME_ASSESSOR",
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
    def _availability(self, profile: dict, planning: dict, as_of: datetime) -> tuple[Availability, list[ScheduleEvent]]:
        employee_id = str(profile["employee_id"])
        today = as_of.astimezone(IST).date()
        shift = str(planning.get("shift_pattern") or profile.get("shift_pattern") or "general").lower()
        availability = Availability(
            employee_id=employee_id,
            weekly_available_learning_hours=float(profile.get("weekly_learning_hours") or 0.0),
            effective_from=today.isoformat(),
            shift_type="general" if shift == "day_general" else shift,
        )
        pending: list[ScheduleEvent] = []
        signals = sorted(
            planning.get("signals", []),
            key=lambda s: (parse_timestamp(str(s["event_timestamp"])), str(s["schedule_event_id"])),
        )
        for sig in signals:
            known = parse_timestamp(str(sig["event_timestamp"])) <= as_of
            if not known:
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
