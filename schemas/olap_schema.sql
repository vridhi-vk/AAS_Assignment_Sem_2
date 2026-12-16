-- ============================================================================
-- OLAP ANALYTICAL WAREHOUSE SCHEMA (DuckDB Star Schema)
-- Owner: Member 2 (Data Ingestion & Storage)
-- Supports point-in-time historical retrieval & shift/leave fairness separation
-- ============================================================================

CREATE SEQUENCE IF NOT EXISTS seq_version_key START 1;
CREATE SEQUENCE IF NOT EXISTS seq_employee_sk START 1;
CREATE SEQUENCE IF NOT EXISTS seq_role_jd_sk START 1;
CREATE SEQUENCE IF NOT EXISTS seq_module_sk START 1;

CREATE TABLE IF NOT EXISTS dim_dataset_version (
    version_key          INTEGER PRIMARY KEY DEFAULT nextval('seq_version_key'),
    dataset_version      VARCHAR UNIQUE NOT NULL,
    released_at          VARCHAR NOT NULL,
    ingestion_run_id     VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_date (
    date_key             INTEGER PRIMARY KEY,
    iso_date             VARCHAR UNIQUE NOT NULL,
    year                 INTEGER NOT NULL,
    quarter              INTEGER NOT NULL,
    month                INTEGER NOT NULL,
    week_of_year         INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_employee (
    employee_sk          INTEGER PRIMARY KEY DEFAULT nextval('seq_employee_sk'),
    employee_id          VARCHAR NOT NULL,
    department           VARCHAR NOT NULL,
    scenario_type        VARCHAR NOT NULL,
    shift_pattern        VARCHAR NOT NULL,
    effective_from       VARCHAR NOT NULL,
    effective_to         VARCHAR NOT NULL DEFAULT '9999-12-31T23:59:59Z',
    is_current           INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS dim_role_jd (
    role_jd_sk           INTEGER PRIMARY KEY DEFAULT nextval('seq_role_jd_sk'),
    jd_id                VARCHAR NOT NULL,
    jd_version           VARCHAR NOT NULL,
    role_title           VARCHAR NOT NULL,
    role_level           VARCHAR NOT NULL,
    department           VARCHAR NOT NULL,
    skill_count          INTEGER NOT NULL,
    UNIQUE(jd_id, jd_version)
);

CREATE TABLE IF NOT EXISTS dim_learning_module (
    module_sk            INTEGER PRIMARY KEY DEFAULT nextval('seq_module_sk'),
    module_id            VARCHAR UNIQUE NOT NULL,
    module_title         VARCHAR NOT NULL,
    domain               VARCHAR NOT NULL,
    estimated_hours      DOUBLE NOT NULL,
    modality             VARCHAR NOT NULL,
    catalog_version      VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS fact_competency_snapshots (
    snapshot_id          VARCHAR PRIMARY KEY,
    employee_sk          INTEGER NOT NULL,
    employee_id          VARCHAR NOT NULL,
    target_role_jd_sk    INTEGER,
    snapshot_date_key    INTEGER NOT NULL,
    as_of_timestamp      VARCHAR NOT NULL,
    scenario_type        VARCHAR NOT NULL,
    jd_skill_coverage_pct DOUBLE NOT NULL,
    unsaid_gap_count     INTEGER NOT NULL,
    poc_stack_delta_count INTEGER NOT NULL,
    latest_appraisal_score DOUBLE,
    interview_avg_score  DOUBLE,
    dataset_version      VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS fact_schedule_capacity_weekly (
    capacity_fact_id     VARCHAR PRIMARY KEY,
    employee_sk          INTEGER NOT NULL,
    employee_id          VARCHAR NOT NULL,
    week_start_date_key  INTEGER NOT NULL,
    shift_pattern        VARCHAR NOT NULL,
    has_approved_leave   INTEGER NOT NULL DEFAULT 0,
    has_high_load_window INTEGER NOT NULL DEFAULT 0,
    available_learning_hours DOUBLE NOT NULL,
    dataset_version      VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS fact_learning_outcomes (
    outcome_id           VARCHAR PRIMARY KEY,
    employee_sk          INTEGER NOT NULL,
    employee_id          VARCHAR NOT NULL,
    module_sk            INTEGER NOT NULL,
    completion_date_key  INTEGER NOT NULL,
    assessed_at          VARCHAR NOT NULL,
    pre_score            DOUBLE NOT NULL,
    post_score           DOUBLE NOT NULL,
    skill_lift_delta     DOUBLE NOT NULL,
    passed               INTEGER NOT NULL,
    sme_id               VARCHAR NOT NULL,
    dataset_version      VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS fact_ingestion_quality (
    quality_fact_id      VARCHAR PRIMARY KEY,
    ingestion_run_id     VARCHAR NOT NULL,
    dataset_version      VARCHAR NOT NULL,
    source_id            VARCHAR NOT NULL,
    records_received     INTEGER NOT NULL,
    records_passed       INTEGER NOT NULL,
    records_warned       INTEGER NOT NULL,
    records_quarantined  INTEGER NOT NULL,
    records_dlq          INTEGER NOT NULL,
    recorded_at          VARCHAR NOT NULL
);
