from __future__ import annotations

from .common import FEATURE_VERSION, SNAPSHOT_NON_VALUE_FIELDS, FeatureEngineeringError, format_utc_iso
from .models import FeatureRecord
from .registry import FeatureMetadataRegistry

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator, List, Optional, Union

import duckdb
import pandas as pd


from src.data_ingestion.utils.audit_logger import utc_now_iso


# =============================================================================
# 7. UNIFIED FEATURE STORE (OFFLINE DUCKDB/PARQUET + ONLINE SQLITE WAL)
# =============================================================================

OFFLINE_DUCKDB_DDL = """
-- Offline Feature Store (DuckDB) - Immutable Point-in-Time Historical Snapshots
CREATE TABLE IF NOT EXISTS offline_feature_snapshots (
    feature_id                             VARCHAR PRIMARY KEY,
    employee_id                            VARCHAR NOT NULL,
    scenario_type                          VARCHAR NOT NULL,
    dataset_version                        VARCHAR NOT NULL,
    feature_version                        VARCHAR NOT NULL,
    transformation_hash                    VARCHAR NOT NULL,
    as_of_timestamp                        VARCHAR NOT NULL,
    computed_at                            VARCHAR NOT NULL,
    execution_mode                         VARCHAR NOT NULL,
    skill_match_rate                       DOUBLE,
    missing_skill_count                    INTEGER NOT NULL,
    weighted_competency_gap_score          DOUBLE NOT NULL,
    resume_jd_semantic_similarity          DOUBLE NOT NULL,
    feedback_strength_score                DOUBLE,
    feedback_improvement_severity          DOUBLE NOT NULL,
    week1_unsaid_responsibility_delta_count INTEGER NOT NULL,
    week1_unsaid_delta_ratio               DOUBLE NOT NULL,
    promotion_readiness_gap_score          DOUBLE,
    project_delivery_success_rate          DOUBLE,
    workstack_poc_delta_count              INTEGER NOT NULL,
    workstack_poc_delta_ratio              DOUBLE NOT NULL,
    days_to_poc_deadline                   INTEGER,
    ramp_up_urgency                        VARCHAR NOT NULL,
    historical_pre_assessment_avg          DOUBLE,
    baseline_weekly_learning_hours         DOUBLE NOT NULL,
    weekly_available_learning_hours        DOUBLE NOT NULL,
    min_upcoming_weekly_hours              DOUBLE NOT NULL,
    upcoming_high_load_window_count        INTEGER NOT NULL,
    upcoming_high_load_days                INTEGER NOT NULL,
    has_upcoming_approved_leave            BOOLEAN NOT NULL,
    shift_pattern                          VARCHAR NOT NULL,
    prerequisite_dag_depth                 INTEGER NOT NULL,
    total_required_learning_hours          DOUBLE NOT NULL,
    estimated_weeks_at_baseline_capacity   DOUBLE,
    estimated_weeks_at_effective_capacity  DOUBLE,
    schedule_feasibility_flag              VARCHAR NOT NULL,
    readiness_status                       VARCHAR NOT NULL,
    record_payload_json                    VARCHAR NOT NULL
);

-- Which immutable snapshot is CURRENT for (employee, feature version, dataset version, as-of). Every save moves the
-- pointer, including a save whose values already exist (a rollback to earlier data), so lookups never depend on
-- which snapshot happened to be computed first.
CREATE SEQUENCE IF NOT EXISTS seq_offline_snapshot_pointer START 1;
CREATE TABLE IF NOT EXISTS offline_snapshot_pointer (
    employee_id       VARCHAR NOT NULL,
    feature_version   VARCHAR NOT NULL,
    dataset_version   VARCHAR NOT NULL,
    as_of_timestamp   VARCHAR NOT NULL,
    feature_id        VARCHAR NOT NULL,
    pointed_at        VARCHAR NOT NULL,
    pointer_seq       BIGINT NOT NULL,
    PRIMARY KEY (employee_id, feature_version, dataset_version, as_of_timestamp)
);

CREATE TABLE IF NOT EXISTS feature_registry_versions (
    feature_version       VARCHAR NOT NULL,
    transformation_hash   VARCHAR NOT NULL,
    registered_at         VARCHAR NOT NULL,
    registry_json         VARCHAR NOT NULL,
    PRIMARY KEY (feature_version, transformation_hash)
);
"""

ONLINE_SQLITE_DDL = """
-- Online Feature Store (SQLite WAL) - Low-Latency Serving by (employee_id, feature_version)
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS online_feature_vectors (
    employee_id                     TEXT NOT NULL,
    feature_version                 TEXT NOT NULL,
    feature_id                      TEXT NOT NULL,
    scenario_type                   TEXT NOT NULL,
    dataset_version                 TEXT NOT NULL,
    transformation_hash             TEXT NOT NULL,
    as_of_timestamp                 TEXT NOT NULL,
    materialized_at                 TEXT NOT NULL,
    execution_mode                  TEXT NOT NULL,
    skill_match_rate                REAL,
    missing_skill_count             INTEGER NOT NULL,
    weighted_competency_gap_score   REAL NOT NULL,
    weekly_available_learning_hours REAL NOT NULL,
    ramp_up_urgency                 TEXT NOT NULL,
    schedule_feasibility_flag       TEXT NOT NULL,
    readiness_status                TEXT NOT NULL,
    record_payload_json             TEXT NOT NULL,
    PRIMARY KEY (employee_id, feature_version)
);

CREATE INDEX IF NOT EXISTS idx_online_feat_emp_asof
    ON online_feature_vectors(employee_id, as_of_timestamp);
"""


class UnifiedFeatureStore:
    """
    Unified Offline + Online Feature Store backed by:
      * Offline Store: DuckDB (`offline/feature_snapshots.duckdb`) + versioned
        Apache Parquet snapshots (`offline/parquet/feature_version=.../dataset_version=.../<feature_id>.parquet`, one append-only file per snapshot)
        for Point-in-Time backtesting, cohort training, and drift baselines.
      * Online Store: SQLite WAL (`online/online_feature_store.db`) for
        millisecond single-entity serving to Member 5's Plan & Schedule Engine.
      * Metadata Registry: `feature_registry.json` + DuckDB `feature_registry_versions`.
    """

    def __init__(
        self,
        store_root: Path,
        registry: Optional[FeatureMetadataRegistry] = None,
    ) -> None:
        self.store_root = Path(store_root)
        self.offline_dir = self.store_root / "offline"
        self.parquet_dir = self.offline_dir / "parquet"
        self.online_dir = self.store_root / "online"
        self.offline_dir.mkdir(parents=True, exist_ok=True)
        self.parquet_dir.mkdir(parents=True, exist_ok=True)
        self.online_dir.mkdir(parents=True, exist_ok=True)

        self.offline_db_path = self.offline_dir / "feature_snapshots.duckdb"
        self.online_db_path = self.online_dir / "online_feature_store.db"
        self.registry_path = self.store_root / "feature_registry.json"
        self.registry = registry or FeatureMetadataRegistry()

        self._init_stores()
        self.register_metadata(self.registry)

    def _connect_offline(self) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(str(self.offline_db_path))

    @contextmanager
    def _connect_online(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.online_db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_stores(self) -> None:
        with self._connect_offline() as conn:
            conn.execute(OFFLINE_DUCKDB_DDL)
            # Stores written before the pointer table existed: point each key at its most recently computed snapshot.
            conn.execute(
                """
                INSERT INTO offline_snapshot_pointer
                SELECT employee_id, feature_version, dataset_version, as_of_timestamp, feature_id, computed_at,
                       nextval('seq_offline_snapshot_pointer')
                FROM (
                    SELECT s.*, row_number() OVER (
                        PARTITION BY employee_id, feature_version, dataset_version, as_of_timestamp
                        ORDER BY computed_at DESC) AS rn
                    FROM offline_feature_snapshots s
                ) t
                WHERE rn = 1 AND NOT EXISTS (
                    SELECT 1 FROM offline_snapshot_pointer p
                    WHERE p.employee_id = t.employee_id AND p.feature_version = t.feature_version
                      AND p.dataset_version = t.dataset_version AND p.as_of_timestamp = t.as_of_timestamp)
                """
            )
        with self._connect_online() as conn:
            conn.executescript(ONLINE_SQLITE_DDL)

    def register_metadata(self, registry: FeatureMetadataRegistry) -> Path:
        """Persist feature metadata registry to JSON and DuckDB version table."""
        registry.save_json(self.registry_path)
        reg_json = json.dumps(registry.to_dict(), sort_keys=True)
        with self._connect_offline() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO feature_registry_versions
                (feature_version, transformation_hash, registered_at, registry_json)
                VALUES (?, ?, ?, ?)
                """,
                [registry.feature_version, registry.transformation_hash, utc_now_iso(), reg_json],
            )
        return self.registry_path

    # ---- Write Operations ----
    # Fields that legitimately differ between two computations of the same snapshot (see common.py).
    _VOLATILE_FIELDS = SNAPSHOT_NON_VALUE_FIELDS

    def save_offline(self, record: FeatureRecord) -> str:
        """
        Persist an IMMUTABLE point-in-time snapshot (DuckDB row + its own Parquet file).

        * Same ``feature_id`` + identical values  -> idempotent no-op.
        * Same ``feature_id`` + different values  -> ``FeatureEngineeringError`` (snapshots are never rewritten).
        * Changed values always get a new content-addressed ``feature_id`` (see transformer), so history is kept.
        """
        stable = {k: v for k, v in record.to_dict().items() if k not in self._VOLATILE_FIELDS}
        payload_json = json.dumps(record.to_dict(), sort_keys=True)
        with self._connect_offline() as conn:
            existing = conn.execute(
                "SELECT record_payload_json FROM offline_feature_snapshots WHERE feature_id = ?", [record.feature_id]
            ).fetchone()
            if existing:
                old = {k: v for k, v in json.loads(existing[0]).items() if k not in self._VOLATILE_FIELDS}
                if old != stable:
                    raise FeatureEngineeringError(
                        f"Immutable snapshot conflict for {record.feature_id}: stored values differ from new values."
                    )
                self._point_to(conn, record)  # values unchanged, but this snapshot is current again (e.g. rollback)
                return record.feature_id
            conn.execute(
                """
                INSERT INTO offline_feature_snapshots VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                self._offline_row(record, payload_json),
            )
            self._point_to(conn, record)
            snapshot_df = conn.execute(
                "SELECT * FROM offline_feature_snapshots WHERE feature_id = ?", [record.feature_id]
            ).df()
        part_dir = (
            self.parquet_dir
            / f"feature_version={record.feature_version}"
            / f"dataset_version={record.dataset_version}"
        )
        part_dir.mkdir(parents=True, exist_ok=True)
        target = part_dir / f"{record.feature_id}.parquet"
        if not target.exists():  # append-only: one file per snapshot, never rewritten
            snapshot_df.to_parquet(target, engine="pyarrow", index=False)
        return record.feature_id

    @staticmethod
    def _point_to(conn: duckdb.DuckDBPyConnection, record: FeatureRecord) -> None:
        """Make ``record`` the current snapshot for its (employee, feature version, dataset version, as-of)."""
        conn.execute(
            """
            INSERT OR REPLACE INTO offline_snapshot_pointer
            (employee_id, feature_version, dataset_version, as_of_timestamp, feature_id, pointed_at, pointer_seq)
            VALUES (?, ?, ?, ?, ?, ?, nextval('seq_offline_snapshot_pointer'))
            """,
            [record.employee_id, record.feature_version, record.dataset_version, record.as_of_timestamp,
             record.feature_id, utc_now_iso()],
        )

    @staticmethod
    def _offline_row(record: FeatureRecord, payload_json: str) -> list:
        return [
            record.feature_id, record.employee_id, record.scenario_type, record.dataset_version,
            record.feature_version, record.transformation_hash, record.as_of_timestamp, record.computed_at,
            record.execution_mode, record.skill_match_rate, record.missing_skill_count,
            record.weighted_competency_gap_score, record.resume_jd_semantic_similarity,
            record.feedback_strength_score, record.feedback_improvement_severity,
            record.week1_unsaid_responsibility_delta_count, record.week1_unsaid_delta_ratio,
            record.promotion_readiness_gap_score, record.project_delivery_success_rate,
            record.workstack_poc_delta_count, record.workstack_poc_delta_ratio, record.days_to_poc_deadline,
            record.ramp_up_urgency, record.historical_pre_assessment_avg, record.baseline_weekly_learning_hours,
            record.weekly_available_learning_hours, record.min_upcoming_weekly_hours,
            record.upcoming_high_load_window_count, record.upcoming_high_load_days,
            record.has_upcoming_approved_leave, record.shift_pattern, record.prerequisite_dag_depth,
            record.total_required_learning_hours, record.estimated_weeks_at_baseline_capacity,
            record.estimated_weeks_at_effective_capacity, record.schedule_feasibility_flag,
            record.readiness_status, payload_json,
        ]

    def save_online(self, record: FeatureRecord) -> str:
        """Upsert latest low-latency feature vector into SQLite WAL Online Store."""
        payload_json = json.dumps(record.to_dict(), sort_keys=True)
        with self._connect_online() as conn:
            conn.execute(
                """
                INSERT INTO online_feature_vectors (
                    employee_id, feature_version, feature_id, scenario_type,
                    dataset_version, transformation_hash, as_of_timestamp,
                    materialized_at, execution_mode, skill_match_rate,
                    missing_skill_count, weighted_competency_gap_score,
                    weekly_available_learning_hours, ramp_up_urgency,
                    schedule_feasibility_flag, readiness_status, record_payload_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(employee_id, feature_version) DO UPDATE SET
                    feature_id = excluded.feature_id,
                    scenario_type = excluded.scenario_type,
                    dataset_version = excluded.dataset_version,
                    transformation_hash = excluded.transformation_hash,
                    as_of_timestamp = excluded.as_of_timestamp,
                    materialized_at = excluded.materialized_at,
                    execution_mode = excluded.execution_mode,
                    skill_match_rate = excluded.skill_match_rate,
                    missing_skill_count = excluded.missing_skill_count,
                    weighted_competency_gap_score = excluded.weighted_competency_gap_score,
                    weekly_available_learning_hours = excluded.weekly_available_learning_hours,
                    ramp_up_urgency = excluded.ramp_up_urgency,
                    schedule_feasibility_flag = excluded.schedule_feasibility_flag,
                    readiness_status = excluded.readiness_status,
                    record_payload_json = excluded.record_payload_json
                """,
                (
                    record.employee_id,
                    record.feature_version,
                    record.feature_id,
                    record.scenario_type,
                    record.dataset_version,
                    record.transformation_hash,
                    record.as_of_timestamp,
                    utc_now_iso(),
                    record.execution_mode,
                    record.skill_match_rate,
                    record.missing_skill_count,
                    record.weighted_competency_gap_score,
                    record.weekly_available_learning_hours,
                    record.ramp_up_urgency,
                    record.schedule_feasibility_flag,
                    record.readiness_status,
                    payload_json,
                ),
            )
        return record.feature_id

    def save_unified(self, record: FeatureRecord) -> str:
        """Write to BOTH Offline Store (historical PIT) and Online Store (serving)."""
        self.save_offline(record)
        self.save_online(record)
        return record.feature_id

    # ---- Read Operations ----
    def get_offline_features(
        self,
        employee_id: str,
        as_of: Union[str, datetime],
        feature_version: str = FEATURE_VERSION,
        dataset_version: Optional[str] = None,
    ) -> Optional[FeatureRecord]:
        """
        Point-in-time historical lookup: the CURRENT snapshot (see ``offline_snapshot_pointer``) with the latest
        ``as_of_timestamp <= as_of``, optionally restricted to one dataset version. Superseded snapshots stay in the
        table (history is never rewritten) but are not returned.
        """
        as_of_iso = format_utc_iso(as_of)
        params: list = [employee_id, feature_version, as_of_iso]
        dataset_filter = ""
        if dataset_version is not None:
            dataset_filter = " AND p.dataset_version = ?"
            params.append(dataset_version)
        with self._connect_offline() as conn:
            row = conn.execute(
                f"""
                SELECT s.record_payload_json
                FROM offline_snapshot_pointer p
                JOIN offline_feature_snapshots s ON s.feature_id = p.feature_id
                WHERE p.employee_id = ? AND p.feature_version = ? AND p.as_of_timestamp <= ?{dataset_filter}
                ORDER BY p.as_of_timestamp DESC, p.pointer_seq DESC
                LIMIT 1
                """,
                params,
            ).fetchone()
        if not row:
            return None
        return FeatureRecord(**json.loads(row[0]))

    def get_online_features(
        self,
        employee_id: str,
        feature_version: str = FEATURE_VERSION,
    ) -> Optional[FeatureRecord]:
        """Low-latency O(1) primary-key lookup from SQLite WAL Online Store."""
        with self._connect_online() as conn:
            row = conn.execute(
                """
                SELECT record_payload_json
                FROM online_feature_vectors
                WHERE employee_id = ? AND feature_version = ?
                """,
                (employee_id, feature_version),
            ).fetchone()
        if not row:
            return None
        return FeatureRecord(**json.loads(row["record_payload_json"]))

    def get_training_dataframe(
        self,
        as_of: Union[str, datetime],
        feature_version: str = FEATURE_VERSION,
    ) -> pd.DataFrame:
        """Leakage-free training frame: the current snapshot per (employee, dataset version, as-of) <= as_of."""
        as_of_iso = format_utc_iso(as_of)
        with self._connect_offline() as conn:
            return conn.execute(
                """
                SELECT s.* EXCLUDE (record_payload_json)
                FROM offline_snapshot_pointer p
                JOIN offline_feature_snapshots s ON s.feature_id = p.feature_id
                WHERE p.feature_version = ? AND p.as_of_timestamp <= ?
                ORDER BY s.employee_id, s.as_of_timestamp, s.dataset_version
                """,
                [feature_version, as_of_iso],
            ).df()

    def list_online_employee_ids(self, feature_version: str = FEATURE_VERSION) -> List[str]:
        with self._connect_online() as conn:
            rows = conn.execute(
                "SELECT employee_id FROM online_feature_vectors WHERE feature_version = ? ORDER BY employee_id",
                (feature_version,),
            ).fetchall()
        return [str(r["employee_id"]) for r in rows]


