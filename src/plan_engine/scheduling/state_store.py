"""Task 5 engine state (SQLite): plan versions, schedule revisions, event outcomes, availability.

Tables follow LLD section 12: plans(plan_id, plan_version),
schedule_revisions(plan_id, plan_version, schedule_version),
event_outcomes(event_id), approvals and per-employee availability.

This is the engine's private ledger. It holds what Member 2's operational store
(``src.data_ingestion.storage.oltp_store.OLTPOperationalStore``) has no columns for: payload
hashes for idempotency, event ordering for stale detection, pending (unapproved)
revisions and the full plan/revision documents. Member 2's store remains the
system of record that the rest of the platform reads;
``src.plan_engine.integration.operational_sink`` mirrors every state change into it.
The read boundary seals reads of Member 2's store, which is a second reason the
engine keeps its own state.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Optional

from src.plan_engine.common.contracts import (
    Availability,
    Plan,
    ScheduleRevision,
    from_dict,
    to_dict,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS plans (
    plan_id TEXT NOT NULL,
    plan_version INTEGER NOT NULL,
    employee_id TEXT NOT NULL,
    approval_status TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (plan_id, plan_version)
);
CREATE TABLE IF NOT EXISTS schedule_revisions (
    plan_id TEXT NOT NULL,
    plan_version INTEGER NOT NULL,
    schedule_version INTEGER NOT NULL,
    event_id TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (plan_id, plan_version, schedule_version)
);
CREATE TABLE IF NOT EXISTS event_outcomes (
    event_id TEXT PRIMARY KEY,
    employee_id TEXT,
    payload_hash TEXT NOT NULL,
    event_timestamp TEXT,
    status TEXT NOT NULL,
    errors TEXT NOT NULL,
    raw_event TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS availability (
    employee_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
    approval_id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id TEXT NOT NULL,
    plan_version INTEGER NOT NULL,
    schedule_version INTEGER,
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL,
    at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class PlanStateStore:
    def __init__(self, path: str = ":memory:") -> None:
        self._conn = sqlite3.connect(path)
        self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        self._conn.close()

    # -- plans ------------------------------------------------------------- #
    def save_plan(self, plan: Plan) -> str:
        with self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO plans VALUES (?, ?, ?, ?, ?)",
                (
                    plan.plan_id,
                    plan.plan_version,
                    plan.employee_id,
                    plan.approval_status,
                    json.dumps(to_dict(plan)),
                ),
            )
        return f"plans/{plan.plan_id}/v{plan.plan_version}"

    def get_plan(self, plan_id: str, plan_version: int) -> Optional[Plan]:
        row = self._conn.execute(
            "SELECT approval_status, payload FROM plans WHERE plan_id=? AND plan_version=?",
            (plan_id, plan_version),
        ).fetchone()
        if row is None:
            return None
        plan = from_dict(Plan, json.loads(row[1]))
        plan.approval_status = row[0]
        return plan

    def get_active_plan(self, employee_id: str) -> Optional[Plan]:
        row = self._conn.execute(
            "SELECT plan_id, plan_version FROM plans "
            "WHERE employee_id=? AND approval_status='active' "
            "ORDER BY plan_version DESC LIMIT 1",
            (employee_id,),
        ).fetchone()
        return self.get_plan(*row) if row else None

    def get_current_schedule(self, plan: Plan) -> Plan:
        """Latest stored schedule for ``plan`` (latest revision, else the base plan)."""
        row = self._conn.execute(
            "SELECT payload FROM schedule_revisions WHERE plan_id=? AND plan_version=? "
            "ORDER BY schedule_version DESC LIMIT 1",
            (plan.plan_id, plan.plan_version),
        ).fetchone()
        if row is None:
            return plan
        revised = from_dict(ScheduleRevision, json.loads(row[0])).revised_plan
        assert revised is not None
        revised.approval_status = plan.approval_status
        return revised

    def set_approval(
        self, plan_id: str, plan_version: int, status: str, actor: str, reason: str
    ) -> None:
        """Record a human approval-state change (draft -> under_review -> approved -> active)."""
        with self._conn:
            self._conn.execute(
                "UPDATE plans SET approval_status=? WHERE plan_id=? AND plan_version=?",
                (status, plan_id, plan_version),
            )
            self._conn.execute(
                "INSERT INTO approvals (plan_id, plan_version, schedule_version, action, actor, reason, at) "
                "VALUES (?, ?, NULL, ?, ?, ?, ?)",
                (plan_id, plan_version, status, actor, reason, _now()),
            )

    # -- availability ------------------------------------------------------ #
    def save_availability(self, availability: Availability) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO availability VALUES (?, ?)",
                (availability.employee_id, json.dumps(to_dict(availability))),
            )

    def get_availability(self, employee_id: str) -> Optional[Availability]:
        row = self._conn.execute(
            "SELECT payload FROM availability WHERE employee_id=?", (employee_id,)
        ).fetchone()
        return from_dict(Availability, json.loads(row[0])) if row else None

    # -- events and revisions --------------------------------------------- #
    def get_event_outcome(self, event_id: str) -> Optional[dict]:
        row = self._conn.execute(
            "SELECT employee_id, payload_hash, event_timestamp, status, errors "
            "FROM event_outcomes WHERE event_id=?",
            (event_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "employee_id": row[0],
            "payload_hash": row[1],
            "event_timestamp": row[2],
            "status": row[3],
            "errors": json.loads(row[4]),
        }

    def get_raw_event(self, event_id: str) -> Optional[dict]:
        """The event exactly as it was received (for re-deriving what an approved revision applies)."""
        row = self._conn.execute(
            "SELECT raw_event FROM event_outcomes WHERE event_id=?", (event_id,)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def latest_event_timestamp(self, employee_id: str) -> Optional[str]:
        rows = self._conn.execute(
            "SELECT event_timestamp FROM event_outcomes WHERE employee_id=? AND status='processed'",
            (employee_id,),
        ).fetchall()
        if not rows:
            return None
        from src.plan_engine.scheduling.scheduler import parse_timestamp

        return max((r[0] for r in rows), key=parse_timestamp)

    def get_revision_for_event(self, event_id: str) -> Optional[ScheduleRevision]:
        row = self._conn.execute(
            "SELECT payload, status FROM schedule_revisions WHERE event_id=?", (event_id,)
        ).fetchone()
        if row is None:
            return None
        revision = from_dict(ScheduleRevision, json.loads(row[0]))
        revision.status = row[1]
        return revision

    def list_revisions(self, plan_id: str) -> list[ScheduleRevision]:
        rows = self._conn.execute(
            "SELECT payload, status FROM schedule_revisions WHERE plan_id=? ORDER BY schedule_version",
            (plan_id,),
        ).fetchall()
        revisions = []
        for payload, status in rows:
            revision = from_dict(ScheduleRevision, json.loads(payload))
            revision.status = status
            revisions.append(revision)
        return revisions

    def record_event_outcome(
        self,
        event_id: str,
        employee_id: Optional[str],
        payload_hash: str,
        event_timestamp: Optional[str],
        status: str,
        errors: list[str],
        raw_event: dict,
        revision: Optional[ScheduleRevision] = None,
        availability: Optional[Availability] = None,
    ) -> None:
        """Atomically persist the raw event outcome, revision and updated capacity."""
        with self._conn:  # single transaction
            self._conn.execute(
                "INSERT INTO event_outcomes VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    event_id,
                    employee_id,
                    payload_hash,
                    event_timestamp,
                    status,
                    json.dumps(errors),
                    json.dumps(raw_event, default=str),
                ),
            )
            if revision is not None:
                self._conn.execute(
                    "INSERT INTO schedule_revisions VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        revision.plan_id,
                        revision.plan_version,
                        revision.schedule_version,
                        revision.event_id,
                        revision.status,
                        json.dumps(to_dict(revision)),
                    ),
                )
            if availability is not None:
                self._conn.execute(
                    "INSERT OR REPLACE INTO availability VALUES (?, ?)",
                    (availability.employee_id, json.dumps(to_dict(availability))),
                )

    def approve_revision(self, event_id: str, actor: str, reason: str) -> ScheduleRevision:
        """Human approval of a pending revision; infeasible revisions cannot be activated."""
        revision = self.get_revision_for_event(event_id)
        if revision is None:
            raise KeyError(f"No revision for event {event_id}")
        if revision.status == "infeasible":
            raise ValueError("Infeasible revision cannot be activated; resolve warnings first")
        with self._conn:
            self._conn.execute(
                "UPDATE schedule_revisions SET status='active' WHERE event_id=?", (event_id,)
            )
            self._conn.execute(
                "INSERT INTO approvals (plan_id, plan_version, schedule_version, action, actor, reason, at) "
                "VALUES (?, ?, ?, 'revision_approved', ?, ?, ?)",
                (
                    revision.plan_id,
                    revision.plan_version,
                    revision.schedule_version,
                    actor,
                    reason,
                    _now(),
                ),
            )
        revision.status = "active"
        return revision
