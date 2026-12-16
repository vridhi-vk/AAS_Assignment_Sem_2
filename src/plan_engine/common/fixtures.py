"""Mock adapters that load synthetic fixtures until Members 2-4 deliver real modules."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.plan_engine.common.contracts import (
    Assignment,
    Availability,
    CleanBundle,
    FeatureRecord,
    LearningModule,
    Reviewer,
    RubricTemplate,
    ScheduleEvent,
    SkillEvidence,
    from_dict,
)

DATA_DIR = Path(__file__).resolve().parents[3] / "data" / "synthetic"


def _load(name: str) -> Any:
    with (DATA_DIR / name).open("r", encoding="utf-8") as fh:
        return json.load(fh)


def load_features(employee_id: str) -> FeatureRecord:
    record = next(r for r in _load("mock_features.json") if r["employee_id"] == employee_id)
    return from_dict(FeatureRecord, record)


def load_clean_bundle(employee_id: str) -> CleanBundle:
    employee = next(e for e in _load("employees.json") if e["employee_id"] == employee_id)
    assignment = next(
        (a for a in _load("poc_assignments.json") if a["employee_id"] == employee_id), None
    )
    availability = next(a for a in _load("employee_availability.json") if a["employee_id"] == employee_id)
    return CleanBundle(
        employee=employee,
        skill_evidence=[
            from_dict(SkillEvidence, e)
            for e in _load("mock_skill_evidence.json")
            if e["employee_id"] == employee_id
        ],
        assignment=from_dict(Assignment, assignment) if assignment else None,
        availability=from_dict(Availability, availability),
        learning_modules=[from_dict(LearningModule, m) for m in _load("learning_catalogue.json")],
        rubrics=[from_dict(RubricTemplate, r) for r in _load("evaluation_rubrics.json")],
        reviewers=[from_dict(Reviewer, r) for r in _load("reviewers.json")],
        dataset_version="ds-001",
    )


def load_event(event_id: str) -> ScheduleEvent:
    return from_dict(ScheduleEvent, next(e for e in _load("schedule_events.json") if e["event_id"] == event_id))
