"""
OLAP Analytical Warehouse (DuckDB Star Schema):
Loads validated Silver Parquet layers into DuckDB for historical cohort analytics,
shift/leave fairness parity, and leakage-free point-in-time offline feature extraction.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import duckdb
import pandas as pd

from src.data_ingestion.storage.silver_store import SilverStore
from src.data_ingestion.utils.audit_logger import utc_now_iso


class OLAPWarehouse:
    """Manages the DuckDB Star-Schema OLAP analytical warehouse."""

    def __init__(self, olap_dir: Path, schema_sql_path: Path) -> None:
        self.olap_dir = olap_dir
        self.olap_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.olap_dir / "olap_warehouse.duckdb"
        self.schema_sql_path = schema_sql_path
        self._init_schema()

    def _connect(self) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(str(self.db_path))

    def _init_schema(self) -> None:
        ddl = self.schema_sql_path.read_text(encoding="utf-8")
        with self._connect() as conn:
            conn.execute(ddl)

    def _ensure_date(self, conn: duckdb.DuckDBPyConnection, iso_date: str) -> int:
        clean = iso_date[:10]
        dt = datetime.strptime(clean, "%Y-%m-%d")
        dkey = int(dt.strftime("%Y%m%d"))
        quarter = (dt.month - 1) // 3 + 1
        week_of_year = int(dt.strftime("%W")) + 1
        conn.execute(
            """
            INSERT INTO dim_date (date_key, iso_date, year, quarter, month, week_of_year)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (date_key) DO NOTHING
            """,
            [dkey, clean, dt.year, quarter, dt.month, week_of_year],
        )
        return dkey

    def build_from_silver(
        self,
        silver: SilverStore,
        dataset_version: str,
        run_id: str,
        quality_stats: List[Dict[str, Any]],
        as_of: Optional[datetime] = None,
    ) -> Dict[str, int]:
        """
        Load the star schema. Competency snapshots are POINT-IN-TIME: stamped with the run's ``as_of`` (wall clock
        only when no as_of is given) and computed only from records whose event time is <= as_of, so
        ``get_point_in_time_snapshots(as_of)`` returns what was knowable at that cut-off. One snapshot is kept per
        (dataset version, employee, as_of); earlier cut-offs stay in the table.
        """
        now = utc_now_iso()
        snap_as_of = as_of.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if as_of else now
        counts: Dict[str, int] = {}

        def known(row: Dict[str, Any], field: str = "event_timestamp") -> bool:
            stamp = row.get(field)
            return not stamp or str(stamp) <= snap_as_of

        employees = silver.query_table("employees")
        jds = silver.query_table("job_descriptions")
        modules = silver.query_table("learning_modules")
        feedbacks = silver.query_table("feedback_records")
        appraisals = silver.query_table("appraisals")
        assessments = silver.query_table("historical_assessment_results")
        schedules = silver.query_table("schedule_signals")
        reconciliations = silver.query_table("unsaid_and_poc_reconciliations")

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO dim_dataset_version (dataset_version, released_at, ingestion_run_id)
                VALUES (?, ?, ?)
                ON CONFLICT (dataset_version) DO NOTHING
                """,
                [dataset_version, now, run_id],
            )

            active_jd_by_id: Dict[str, int] = {}
            for jd in jds:
                skills = json.loads(jd["required_skills_json"])
                conn.execute(
                    """
                    INSERT INTO dim_role_jd
                    (jd_id, jd_version, role_title, role_level, department, skill_count)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT (jd_id, jd_version) DO NOTHING
                    """,
                    [jd["jd_id"], jd["jd_version"], jd["role_title"], jd["role_level"], jd["department"], len(skills)],
                )
                row = conn.execute(
                    "SELECT role_jd_sk FROM dim_role_jd WHERE jd_id = ? AND jd_version = ?",
                    [jd["jd_id"], jd["jd_version"]],
                ).fetchone()
                if jd["is_active"] and row:
                    active_jd_by_id[jd["jd_id"]] = int(row[0])

            module_sk_map: Dict[str, int] = {}
            for mod in modules:
                conn.execute(
                    """
                    INSERT INTO dim_learning_module
                    (module_id, module_title, domain, estimated_hours, modality, catalog_version)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT (module_id) DO NOTHING
                    """,
                    [
                        mod["module_id"],
                        mod["module_title"],
                        mod["domain"],
                        float(mod["estimated_hours"]),
                        mod["modality"],
                        mod["catalog_version"],
                    ],
                )
                row = conn.execute(
                    "SELECT module_sk FROM dim_learning_module WHERE module_id = ?",
                    [mod["module_id"]],
                ).fetchone()
                if row:
                    module_sk_map[mod["module_id"]] = int(row[0])

            emp_sk_map: Dict[str, int] = {}
            snap_count = 0
            for emp in employees:
                eid = emp["employee_id"]
                if not known(emp):
                    continue  # profile recorded after the cut-off: nothing knowable to snapshot yet
                existing = conn.execute(
                    "SELECT employee_sk FROM dim_employee WHERE employee_id = ? AND is_current = 1",
                    [eid],
                ).fetchone()
                if existing:
                    emp_sk = int(existing[0])
                else:
                    row = conn.execute(
                        """
                        INSERT INTO dim_employee
                        (employee_id, department, scenario_type, shift_pattern, effective_from, is_current)
                        VALUES (?, ?, ?, ?, ?, 1)
                        RETURNING employee_sk
                        """,
                        [eid, emp["department"], emp["scenario_type"], emp["shift_pattern"], emp.get("hire_date") or "2026-01-01"],
                    ).fetchone()
                    emp_sk = int(row[0])
                emp_sk_map[eid] = emp_sk

                emp_skills = set(json.loads(emp["existing_skills_json"]))
                target_jd_id = emp.get("target_role_id") or emp.get("current_role_id")
                target_jd_rows = [j for j in jds if j["jd_id"] == target_jd_id and j["is_active"]
                                  and str(j.get("effective_from") or "") <= snap_as_of[:10] and known(j)]
                jd_req_skills = set(json.loads(target_jd_rows[-1]["required_skills_json"])) if target_jd_rows else set()
                coverage = round((len(emp_skills & jd_req_skills) / len(jd_req_skills)) * 100.0, 2) if jd_req_skills else 0.0

                emp_recons = [r for r in reconciliations
                              if r["employee_id"] == eid and known(r, "source_event_timestamp")]
                unsaid_gaps = sum(1 for r in emp_recons if r["reconciliation_status"] == "UNDOCUMENTED_UNSAID_GAP")
                poc_deltas = sum(1 for r in emp_recons if r["reconciliation_status"] == "WORKSTACK_DELTA")
                emp_aprs = [a for a in appraisals if a["employee_id"] == eid and known(a)]
                latest_apr = max(emp_aprs, key=lambda x: x["event_timestamp"])["appraisal_rating"] if emp_aprs else None
                emp_fbs = [float(f["overall_rating"]) for f in feedbacks
                           if f["employee_id"] == eid and f.get("overall_rating") is not None and known(f)]
                avg_fb = round(sum(emp_fbs) / len(emp_fbs), 2) if emp_fbs else None

                dkey = self._ensure_date(conn, snap_as_of[:10])
                conn.execute(
                    """
                    INSERT OR REPLACE INTO fact_competency_snapshots
                    (snapshot_id, employee_sk, employee_id, target_role_jd_sk, snapshot_date_key,
                     as_of_timestamp, scenario_type, jd_skill_coverage_pct, unsaid_gap_count,
                     poc_stack_delta_count, latest_appraisal_score, interview_avg_score, dataset_version)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        f"SNAP-{dataset_version}-{eid}-{snap_as_of}",
                        emp_sk,
                        eid,
                        active_jd_by_id.get(target_jd_id),
                        dkey,
                        snap_as_of,
                        emp["scenario_type"],
                        coverage,
                        unsaid_gaps,
                        poc_deltas,
                        latest_apr,
                        avg_fb,
                        dataset_version,
                    ],
                )
                snap_count += 1
            counts["fact_competency_snapshots"] = snap_count

            # Fact: Schedule Capacity (separating leave/shift capacity from competency scores)
            cap_count = 0
            emp_shift_lookup = {e["employee_id"]: e["shift_pattern"] for e in employees}
            for sch in schedules:
                eid = sch["employee_id"]
                if eid not in emp_sk_map:
                    continue
                dkey = self._ensure_date(conn, sch["start_date"])
                conn.execute(
                    """
                    INSERT OR REPLACE INTO fact_schedule_capacity_weekly
                    (capacity_fact_id, employee_sk, employee_id, week_start_date_key,
                     shift_pattern, has_approved_leave, has_high_load_window,
                     available_learning_hours, dataset_version)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        f"CAP-{dataset_version}-{sch['schedule_event_id']}",
                        emp_sk_map[eid],
                        eid,
                        dkey,
                        emp_shift_lookup.get(eid, "DAY_GENERAL"),
                        1 if sch["event_type"] == "APPROVED_LEAVE" else 0,
                        1 if sch["load_severity"] in ("HIGH", "CRITICAL") else 0,
                        float(sch["weekly_available_hours"]),
                        dataset_version,
                    ],
                )
                cap_count += 1
            counts["fact_schedule_capacity_weekly"] = cap_count

            # Fact: Historical Learning Outcomes from DS17
            out_count = 0
            for asm in assessments:
                eid = asm["employee_id"]
                mid = asm["module_id"]
                if eid not in emp_sk_map or mid not in module_sk_map:
                    continue
                dkey = self._ensure_date(conn, asm["assessed_at"][:10])
                pre = float(asm["pre_score"])
                post = float(asm["post_score"])
                conn.execute(
                    """
                    INSERT OR REPLACE INTO fact_learning_outcomes
                    (outcome_id, employee_sk, employee_id, module_sk, completion_date_key,
                     assessed_at, pre_score, post_score, skill_lift_delta, passed, sme_id, dataset_version)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        asm["assessment_id"],
                        emp_sk_map[eid],
                        eid,
                        module_sk_map[mid],
                        dkey,
                        asm["assessed_at"],
                        pre,
                        post,
                        round(post - pre, 2),
                        int(asm["passed"]),
                        asm["sme_id"],
                        dataset_version,
                    ],
                )
                out_count += 1
            counts["fact_learning_outcomes"] = out_count

            # Fact: Ingestion Quality Telemetry
            for idx, q in enumerate(quality_stats, start=1):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO fact_ingestion_quality
                    (quality_fact_id, ingestion_run_id, dataset_version, source_id,
                     records_received, records_passed, records_warned, records_quarantined,
                     records_dlq, recorded_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        f"QUAL-{run_id}-{idx:02d}",
                        run_id,
                        dataset_version,
                        q["source_id"],
                        q["received"],
                        q["passed"],
                        q["warned"],
                        q["quarantined"],
                        q["dlq"],
                        now,
                    ],
                )
            counts["fact_ingestion_quality"] = len(quality_stats)

        return counts

    def query_df(self, sql: str, params: Optional[List[Any]] = None) -> pd.DataFrame:
        with self._connect() as conn:
            return conn.execute(sql, params or []).df()

    def get_point_in_time_snapshots(self, as_of_timestamp: str) -> List[Dict[str, Any]]:
        """Leakage-free point-in-time query returning snapshots <= as_of_timestamp."""
        df = self.query_df(
            """
            SELECT f.*, d.role_title, d.role_level, e.shift_pattern
            FROM fact_competency_snapshots f
            JOIN dim_employee e ON f.employee_sk = e.employee_sk
            LEFT JOIN dim_role_jd d ON f.target_role_jd_sk = d.role_jd_sk
            WHERE f.as_of_timestamp <= ?
            ORDER BY f.employee_id
            """,
            [as_of_timestamp],
        )
        return json.loads(df.to_json(orient="records"))

    def get_fairness_parity_by_shift(self) -> List[Dict[str, Any]]:
        df = self.query_df(
            """
            SELECT e.shift_pattern,
                   COUNT(*) AS cohort_size,
                   ROUND(AVG(o.skill_lift_delta), 2) AS avg_skill_lift,
                   ROUND(AVG(o.post_score), 2) AS avg_post_score,
                   ROUND(AVG(o.passed) * 100.0, 1) AS pass_rate_pct
            FROM fact_learning_outcomes o
            JOIN dim_employee e ON o.employee_sk = e.employee_sk
            GROUP BY e.shift_pattern
            ORDER BY e.shift_pattern
            """
        )
        return json.loads(df.to_json(orient="records"))
