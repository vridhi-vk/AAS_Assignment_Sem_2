"""
OLTP Operational Store (SQLite WAL mode):
Provides the normalized operational schema and low-latency transactional CRUD
persistence for active learning plans, module items, evaluation criteria,
schedule change events, and timeline diffs.

Scope Note (Member 2):
  Member 2 owns the SQLite OLTP database schema and storage operations.
  Plan-generation algorithms and dynamic schedule-recalculation logic are
  implemented by Member 5 on top of this store.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from src.utils.audit_logger import utc_now_iso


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
            conn.executescript(ddl)

    # ---- Plan & Evaluation Storage CRUD ----
    def save_plan(
        self,
        plan: Dict[str, Any],
        module_items: List[Dict[str, Any]],
        evaluation_criteria: List[Dict[str, Any]],
    ) -> None:
        """Atomically persist a learning plan, its module items, and evaluation criteria."""
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute("DELETE FROM active_learning_plans WHERE plan_id = ?", (plan["plan_id"],))
            conn.execute(
                """
                INSERT INTO active_learning_plans
                (plan_id, employee_id, track, target_role_or_poc, plan_version, status,
                 weekly_bandwidth_hours, total_estimated_hours, start_date, target_end_date,
                 human_approver_id, approved_at, dataset_version, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    plan["plan_id"],
                    plan["employee_id"],
                    plan["track"],
                    plan["target_role_or_poc"],
                    int(plan.get("plan_version", 1)),
                    plan.get("status", "DRAFT_PENDING_APPROVAL"),
                    float(plan["weekly_bandwidth_hours"]),
                    float(plan["total_estimated_hours"]),
                    plan["start_date"],
                    plan["target_end_date"],
                    plan.get("human_approver_id"),
                    plan.get("approved_at"),
                    plan["dataset_version"],
                    plan.get("created_at", now),
                    plan.get("updated_at", now),
                ),
            )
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
                        item["plan_item_id"],
                        plan["plan_id"],
                        item["module_id"],
                        int(item["sequence_order"]),
                        json.dumps(item.get("prerequisites", [])),
                        float(item["estimated_hours"]),
                        item["scheduled_start_date"],
                        item["scheduled_end_date"],
                        item["evaluation_checkpoint_date"],
                        item.get("item_status", "NOT_STARTED"),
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
                        crit["eval_criteria_id"],
                        crit["plan_item_id"],
                        crit["rubric_id"],
                        crit["practical_task_spec"],
                        float(crit["pass_threshold"]),
                        crit["designated_reviewer_role"],
                        crit.get("designated_reviewer_id"),
                        crit.get("achieved_score"),
                        crit.get("reviewer_signoff_status", "PENDING"),
                        crit.get("signed_off_at"),
                    ),
                )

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

    def list_tables(self) -> List[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            return [r["name"] for r in rows]

    # ---- Schedule Event & Timeline Diff Persistence (used by Member 5) ----
    def save_schedule_event(self, event: Dict[str, Any]) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO schedule_change_events
                (event_id, employee_id, event_type, old_weekly_hours, new_weekly_hours,
                 effective_start_date, effective_end_date, source_system, received_at, processed_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event["event_id"],
                    event["employee_id"],
                    event["event_type"],
                    float(event["old_weekly_hours"]),
                    float(event["new_weekly_hours"]),
                    event["effective_start_date"],
                    event["effective_end_date"],
                    event.get("source_system", "EXTERNAL"),
                    event.get("received_at", now),
                    event.get("processed_status", "RECEIVED"),
                ),
            )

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
        """Persist externally computed schedule updates and timeline diff atomically."""
        now = utc_now_iso()
        diff_id = f"DIFF-{plan_id}-V{to_version}"
        with self._connect() as conn:
            for item in updated_items:
                conn.execute(
                    """
                    UPDATE plan_module_items
                    SET scheduled_start_date = ?, scheduled_end_date = ?, evaluation_checkpoint_date = ?
                    WHERE plan_item_id = ?
                    """,
                    (
                        item["scheduled_start_date"],
                        item["scheduled_end_date"],
                        item["evaluation_checkpoint_date"],
                        item["plan_item_id"],
                    ),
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
        return diff_id
