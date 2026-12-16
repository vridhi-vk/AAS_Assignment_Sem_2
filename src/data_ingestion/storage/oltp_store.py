"""
OLTP Operational Store (SQLite WAL mode):
Provides the normalized operational schema and low-latency transactional CRUD
persistence for active learning plans, module items, evaluation criteria,
schedule change events, and timeline diffs.

Scope Note (Member 2):
  Member 2 owns the SQLite OLTP database schema and storage operations.
  Plan-generation algorithms and dynamic schedule-recalculation logic are
  implemented by Member 5 on top of this store.

Versioning contract (MB10 "never silently overwrite", NFR10 idempotency, NFR11 rollback):
  * ``active_learning_plans`` holds the CURRENT version of each plan; every saved version is also written, whole and
    immutable, to ``plan_version_snapshots``.
  * ``save_plan`` creates a plan or saves a NEW version (``plan_version`` must increase). Re-saving the current
    version with identical content is a no-op; with different content it is refused (``PlanVersionConflict``).
  * ``save_schedule_event`` is idempotent per ``event_id``: a re-delivered identical event is reported as DUPLICATE and
    keeps its processing status; the same id with a different payload is refused (``ScheduleEventConflict``).
  * ``save_recalculated_timeline`` applies one event once (a replay returns the existing diff id) and only on top of
    the version it was computed from (optimistic concurrency).
  * ``restore_plan_version`` rolls back by writing an earlier version's content as a new, re-approvable version.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from src.data_ingestion.utils.audit_logger import utc_now_iso

# Columns added after the first schema version; existing databases are migrated in place (nullable, no data change).
_PLAN_LINEAGE_COLUMNS = ("feature_id", "feature_version", "rule_version", "lineage_id")
_EVENT_IDENTITY_FIELDS = ("employee_id", "event_type", "old_weekly_hours", "new_weekly_hours",
                          "effective_start_date", "effective_end_date")


class PlanVersionConflict(ValueError):
    """A save would overwrite an existing plan version, or was computed from a version that is no longer current."""


class ScheduleEventConflict(ValueError):
    """An event id was re-used with a different payload."""


class OLTPOperationalStore:
    """SQLite WAL operational database with pure CRUD storage APIs."""

    def __init__(self, oltp_dir: Path, schema_sql_path: Path) -> None:
        self.oltp_dir = oltp_dir
        self.oltp_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.oltp_dir / "oltp_operational.db"
        self.schema_sql_path = schema_sql_path
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        ddl = self.schema_sql_path.read_text(encoding="utf-8")
        with self._connect() as conn:
            existing = {r["name"] for r in conn.execute("PRAGMA table_info(active_learning_plans)")}
            if existing:  # database created by an earlier schema version: add the new nullable columns first
                for column in _PLAN_LINEAGE_COLUMNS:
                    if column not in existing:
                        conn.execute(f"ALTER TABLE active_learning_plans ADD COLUMN {column} TEXT")
            conn.executescript(ddl)

    # ---- helpers ------------------------------------------------------------------------------------------
    @staticmethod
    def _current_version(conn: sqlite3.Connection, plan_id: str) -> Optional[int]:
        row = conn.execute("SELECT plan_version FROM active_learning_plans WHERE plan_id = ?", (plan_id,)).fetchone()
        return int(row["plan_version"]) if row else None

    @staticmethod
    def _snapshot(conn: sqlite3.Connection, plan_id: str) -> Dict[str, Any]:
        plan = dict(conn.execute("SELECT * FROM active_learning_plans WHERE plan_id = ?", (plan_id,)).fetchone())
        items = [dict(r) for r in conn.execute(
            "SELECT * FROM plan_module_items WHERE plan_id = ? ORDER BY sequence_order, plan_item_id", (plan_id,))]
        criteria = [dict(r) for r in conn.execute(
            """SELECT c.* FROM module_evaluation_criteria c
               JOIN plan_module_items i ON i.plan_item_id = c.plan_item_id
               WHERE i.plan_id = ? ORDER BY c.eval_criteria_id""", (plan_id,))]
        return {"plan": plan, "items": items, "criteria": criteria}

    @staticmethod
    def _content(snapshot: Dict[str, Any]) -> Dict[str, Any]:
        """Snapshot without bookkeeping timestamps (used to recognise an identical re-save)."""
        plan = {k: v for k, v in snapshot["plan"].items() if k not in {"created_at", "updated_at"}}
        return {"plan": plan, "items": snapshot["items"], "criteria": snapshot["criteria"]}

    def _record_version(self, conn: sqlite3.Connection, plan_id: str, reason: str,
                        event_id: Optional[str] = None, actor_id: Optional[str] = None) -> None:
        snap = self._snapshot(conn, plan_id)
        conn.execute(
            """INSERT INTO plan_version_snapshots
               (plan_id, plan_version, reason, event_id, actor_id, snapshot_json, saved_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (plan_id, int(snap["plan"]["plan_version"]), reason, event_id, actor_id,
             json.dumps(snap, sort_keys=True), utc_now_iso()),
        )

    @staticmethod
    def _write_children(conn: sqlite3.Connection, plan_id: str, module_items: List[Dict[str, Any]],
                        evaluation_criteria: List[Dict[str, Any]]) -> None:
        conn.execute(
            "DELETE FROM module_evaluation_criteria WHERE plan_item_id IN "
            "(SELECT plan_item_id FROM plan_module_items WHERE plan_id = ?)", (plan_id,))
        conn.execute("DELETE FROM plan_module_items WHERE plan_id = ?", (plan_id,))
        for item in module_items:
            conn.execute(
                """
                INSERT INTO plan_module_items
                (plan_item_id, plan_id, module_id, sequence_order, prerequisite_ids_json,
                 estimated_hours, scheduled_start_date, scheduled_end_date,
                 evaluation_checkpoint_date, item_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item["plan_item_id"], plan_id, item["module_id"], int(item["sequence_order"]),
                    json.dumps(item.get("prerequisites", [])) if "prerequisites" in item
                    else item.get("prerequisite_ids_json", "[]"),
                    float(item["estimated_hours"]), item["scheduled_start_date"], item["scheduled_end_date"],
                    item["evaluation_checkpoint_date"], item.get("item_status", "NOT_STARTED"),
                ),
            )
        for crit in evaluation_criteria:
            conn.execute(
                """
                INSERT INTO module_evaluation_criteria
                (eval_criteria_id, plan_item_id, rubric_id, practical_task_spec,
                 pass_threshold, designated_reviewer_role, designated_reviewer_id,
                 achieved_score, reviewer_signoff_status, signed_off_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    crit["eval_criteria_id"], crit["plan_item_id"], crit["rubric_id"], crit["practical_task_spec"],
                    float(crit["pass_threshold"]), crit["designated_reviewer_role"],
                    crit.get("designated_reviewer_id"), crit.get("achieved_score"),
                    crit.get("reviewer_signoff_status", "PENDING"), crit.get("signed_off_at"),
                ),
            )

    # ---- Plan & Evaluation Storage CRUD ----
    def save_plan(
        self,
        plan: Dict[str, Any],
        module_items: List[Dict[str, Any]],
        evaluation_criteria: List[Dict[str, Any]],
    ) -> int:
        """
        Atomically persist a plan version with its module items and evaluation criteria; returns the saved version.

        New plan -> inserted as ``plan_version`` (default 1). Existing plan -> ``plan_version`` must be greater than
        the current one (a new version; the previous one stays in ``plan_version_snapshots``). Re-saving the current
        version with identical content is a no-op; with different content it raises ``PlanVersionConflict``.
        """
        now = utc_now_iso()
        plan_id = plan["plan_id"]
        version = int(plan.get("plan_version", 1))
        values = {
            "employee_id": plan["employee_id"], "track": plan["track"],
            "target_role_or_poc": plan["target_role_or_poc"], "plan_version": version,
            "status": plan.get("status", "DRAFT_PENDING_APPROVAL"),
            "weekly_bandwidth_hours": float(plan["weekly_bandwidth_hours"]),
            "total_estimated_hours": float(plan["total_estimated_hours"]),
            "start_date": plan["start_date"], "target_end_date": plan["target_end_date"],
            "human_approver_id": plan.get("human_approver_id"), "approved_at": plan.get("approved_at"),
            "dataset_version": plan["dataset_version"],
            **{c: plan.get(c) for c in _PLAN_LINEAGE_COLUMNS},
        }
        with self._connect() as conn:
            current = self._current_version(conn, plan_id)
            if current is not None and version <= current:
                if version == current:
                    stored = json.loads(conn.execute(
                        "SELECT snapshot_json FROM plan_version_snapshots WHERE plan_id = ? AND plan_version = ?",
                        (plan_id, current)).fetchone()["snapshot_json"])
                    # Compare what this call would store with what is stored (inside a savepoint, then undone).
                    conn.execute("SAVEPOINT probe")
                    self._update_plan_row(conn, plan_id, values, now)
                    self._write_children(conn, plan_id, module_items, evaluation_criteria)
                    same = self._content(self._snapshot(conn, plan_id)) == self._content(stored)
                    conn.execute("ROLLBACK TO probe")
                    conn.execute("RELEASE probe")
                    if same:
                        return current
                raise PlanVersionConflict(
                    f"Plan {plan_id} is at version {current}; save a new version (> {current}) instead of "
                    f"overwriting version {version}.")
            if current is None:
                columns = ["plan_id", *values, "created_at", "updated_at"]
                conn.execute(
                    f"INSERT INTO active_learning_plans ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                    (plan_id, *values.values(), plan.get("created_at", now), plan.get("updated_at", now)),
                )
                reason = "CREATED"
            else:
                self._update_plan_row(conn, plan_id, values, now)
                reason = "REVISED"
            self._write_children(conn, plan_id, module_items, evaluation_criteria)
            self._record_version(conn, plan_id, reason, actor_id=plan.get("created_by"))
        return version

    @staticmethod
    def _update_plan_row(conn: sqlite3.Connection, plan_id: str, values: Dict[str, Any], now: str) -> None:
        sets = ", ".join(f"{k} = ?" for k in values)
        conn.execute(f"UPDATE active_learning_plans SET {sets}, updated_at = ? WHERE plan_id = ?",
                     (*values.values(), now, plan_id))

    def update_plan_approval(self, plan_id: str, human_approver_id: str, status: str = "APPROVED_ACTIVE") -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE active_learning_plans
                SET status = ?, human_approver_id = ?, approved_at = ?, updated_at = ?
                WHERE plan_id = ?
                """,
                (status, human_approver_id, now, now, plan_id),
            )

    def get_plan_details(self, plan_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            plan = conn.execute(
                "SELECT * FROM active_learning_plans WHERE plan_id = ?",
                (plan_id,),
            ).fetchone()
            if not plan:
                return None
            items = conn.execute(
                """
                SELECT i.*, e.eval_criteria_id, e.rubric_id, e.practical_task_spec,
                       e.pass_threshold, e.designated_reviewer_role, e.reviewer_signoff_status
                FROM plan_module_items i
                LEFT JOIN module_evaluation_criteria e ON i.plan_item_id = e.plan_item_id
                WHERE i.plan_id = ?
                ORDER BY i.sequence_order ASC
                """,
                (plan_id,),
            ).fetchall()
            diffs = conn.execute(
                "SELECT * FROM plan_timeline_diffs WHERE plan_id = ? ORDER BY to_plan_version ASC",
                (plan_id,),
            ).fetchall()
            return {
                "plan": dict(plan),
                "items": [dict(r) for r in items],
                "timeline_diffs": [dict(d) for d in diffs],
            }

    def get_plan_history(self, plan_id: str) -> List[Dict[str, Any]]:
        """Every stored version of a plan, oldest first (full snapshots, for audit and rollback)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM plan_version_snapshots WHERE plan_id = ? ORDER BY plan_version", (plan_id,)).fetchall()
        return [{**{k: r[k] for k in r.keys() if k != "snapshot_json"}, "snapshot": json.loads(r["snapshot_json"])}
                for r in rows]

    def restore_plan_version(self, plan_id: str, version: int, actor_id: str) -> int:
        """
        Roll back to an earlier version by saving its content as a NEW version (history is never rewritten).
        The restored version returns to DRAFT_PENDING_APPROVAL: a human must approve it again.
        """
        with self._connect() as conn:
            current = self._current_version(conn, plan_id)
            row = conn.execute("SELECT snapshot_json FROM plan_version_snapshots WHERE plan_id = ? AND plan_version = ?",
                               (plan_id, int(version))).fetchone()
            if current is None or row is None:
                raise LookupError(f"No version {version} stored for plan {plan_id}.")
            snap = json.loads(row["snapshot_json"])
            new_version = current + 1
            values = {k: v for k, v in snap["plan"].items() if k not in {"plan_id", "created_at", "updated_at"}}
            values.update(plan_version=new_version, status="DRAFT_PENDING_APPROVAL", human_approver_id=None,
                          approved_at=None)
            self._update_plan_row(conn, plan_id, values, utc_now_iso())
            self._write_children(conn, plan_id, snap["items"], snap["criteria"])
            self._record_version(conn, plan_id, f"RESTORED_FROM_V{int(version)}", actor_id=actor_id)
        return new_version

    def list_tables(self) -> List[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            return [r["name"] for r in rows]

    # ---- Schedule Event & Timeline Diff Persistence (used by Member 5) ----
    def save_schedule_event(self, event: Dict[str, Any]) -> str:
        """Persist a schedule event once. Returns "NEW" or "DUPLICATE"; a changed payload under the same id raises."""
        now = utc_now_iso()
        incoming = {
            "employee_id": event["employee_id"], "event_type": event["event_type"],
            "old_weekly_hours": float(event["old_weekly_hours"]), "new_weekly_hours": float(event["new_weekly_hours"]),
            "effective_start_date": event["effective_start_date"], "effective_end_date": event["effective_end_date"],
        }
        with self._connect() as conn:
            stored = conn.execute("SELECT * FROM schedule_change_events WHERE event_id = ?",
                                  (event["event_id"],)).fetchone()
            if stored is not None:
                if {k: stored[k] for k in _EVENT_IDENTITY_FIELDS} != incoming:
                    raise ScheduleEventConflict(
                        f"Event {event['event_id']} was already received with a different payload.")
                return "DUPLICATE"   # status (e.g. APPLIED) is preserved
            conn.execute(
                """
                INSERT INTO schedule_change_events
                (event_id, employee_id, event_type, old_weekly_hours, new_weekly_hours,
                 effective_start_date, effective_end_date, source_system, received_at, processed_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event["event_id"], *incoming.values(), event.get("source_system", "EXTERNAL"),
                    event.get("received_at", now), event.get("processed_status", "RECEIVED"),
                ),
            )
        return "NEW"

    def save_recalculated_timeline(
        self,
        plan_id: str,
        event_id: str,
        from_version: int,
        to_version: int,
        new_weekly_hours: float,
        new_target_end_date: str,
        updated_items: List[Dict[str, Any]],
        diff_payload: List[Dict[str, Any]],
    ) -> str:
        """
        Persist an externally computed schedule revision and its timeline diff atomically, as plan version
        ``to_version`` (= ``from_version`` + 1, applied on top of the current version only). The pre-event version stays
        in ``plan_version_snapshots``. Replaying an already applied event returns the existing diff id unchanged.
        """
        now = utc_now_iso()
        with self._connect() as conn:
            applied = conn.execute(
                "SELECT diff_id FROM plan_timeline_diffs WHERE plan_id = ? AND event_id = ?", (plan_id, event_id)
            ).fetchone()
            if applied is not None:
                return str(applied["diff_id"])
            current = self._current_version(conn, plan_id)
            if current is None:
                raise LookupError(f"Unknown plan {plan_id}.")
            if int(from_version) != current or int(to_version) != current + 1:
                raise PlanVersionConflict(
                    f"Plan {plan_id} is at version {current}; a revision must go from {current} to {current + 1} "
                    f"(got {from_version} -> {to_version}). Recompute from the current version.")
            diff_id = f"DIFF-{plan_id}-V{to_version}"
            for item in updated_items:
                conn.execute(
                    """
                    UPDATE plan_module_items
                    SET scheduled_start_date = ?, scheduled_end_date = ?, evaluation_checkpoint_date = ?
                    WHERE plan_item_id = ? AND plan_id = ?
                    """,
                    (item["scheduled_start_date"], item["scheduled_end_date"], item["evaluation_checkpoint_date"],
                     item["plan_item_id"], plan_id),
                )
            conn.execute(
                """
                UPDATE active_learning_plans
                SET plan_version = ?, weekly_bandwidth_hours = ?, target_end_date = ?, updated_at = ?
                WHERE plan_id = ?
                """,
                (to_version, float(new_weekly_hours), new_target_end_date, now, plan_id),
            )
            conn.execute(
                """
                INSERT INTO plan_timeline_diffs
                (diff_id, plan_id, event_id, from_plan_version, to_plan_version, diff_payload_json, recalculated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (diff_id, plan_id, event_id, from_version, to_version, json.dumps(diff_payload), now),
            )
            conn.execute(
                "UPDATE schedule_change_events SET processed_status = 'APPLIED' WHERE event_id = ?",
                (event_id,),
            )
            self._record_version(conn, plan_id, "SCHEDULE_RECALCULATED", event_id=event_id)
        return diff_id
