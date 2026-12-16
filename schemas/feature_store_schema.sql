-- Unified Feature Store DDL (Offline DuckDB + Online SQLite WAL)
-- Owner: Member 4 (Feature Engineering & Unified Feature Store)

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
