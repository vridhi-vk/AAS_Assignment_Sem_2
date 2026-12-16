-- ============================================================================
-- SILVER LAYER SCHEMA (Canonical Common Logical Schema - Implemented in Parquet)
-- Owner: Member 2 (Data Ingestion & Storage)
-- Aligned with schemas/common_schema_dictionary.json and DS01..DS27
-- ============================================================================

CREATE TABLE IF NOT EXISTS dataset_versions (
    dataset_version      TEXT PRIMARY KEY,
    created_at           TEXT NOT NULL,
    ingestion_run_id     TEXT NOT NULL,
    source_manifest_hash TEXT NOT NULL,
    notes                TEXT
);

CREATE TABLE IF NOT EXISTS record_lineage (
    lineage_id           TEXT PRIMARY KEY,
    bronze_record_id     TEXT NOT NULL,
    silver_table         TEXT NOT NULL,
    silver_record_id     TEXT NOT NULL,
    employee_id          TEXT,
    source_id            TEXT NOT NULL,
    source_type          TEXT NOT NULL,
    original_source_ref  TEXT NOT NULL,
    source_version       TEXT NOT NULL,
    source_owner         TEXT NOT NULL,
    ingestion_mode       TEXT NOT NULL,
    event_timestamp      TEXT NOT NULL,
    ingestion_timestamp  TEXT NOT NULL,
    sensitivity_classification TEXT NOT NULL,
    validation_status    TEXT NOT NULL CHECK (validation_status IN ('PASS', 'WARN', 'QUARANTINE')),
    payload_hash_sha256  TEXT NOT NULL,
    pii_masked_fields    TEXT NOT NULL DEFAULT '[]',
    dataset_version      TEXT NOT NULL,
    processed_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS employees (
    employee_id          TEXT PRIMARY KEY,
    display_name         TEXT NOT NULL,
    scenario_type        TEXT NOT NULL CHECK (scenario_type IN ('ONBOARDING', 'PROMOTION', 'POC_SHIFT', 'HISTORICAL')),
    current_role         TEXT NOT NULL,
    target_role          TEXT NOT NULL,
    current_role_id      TEXT,
    target_role_id       TEXT,
    existing_skills_json TEXT NOT NULL,
    required_skills_json TEXT NOT NULL,
    weekly_learning_hours REAL,
    department           TEXT NOT NULL,
    shift_pattern        TEXT NOT NULL,
    hire_date            TEXT,
    manager_id           TEXT,
    source_id            TEXT NOT NULL,
    source_version       TEXT NOT NULL,
    event_timestamp      TEXT NOT NULL,
    ingestion_timestamp  TEXT NOT NULL,
    sensitivity_classification TEXT NOT NULL,
    validation_status    TEXT NOT NULL,
    dataset_version      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_descriptions (
    jd_id                TEXT NOT NULL,
    jd_version           TEXT NOT NULL,
    role_title           TEXT NOT NULL,
    role_level           TEXT NOT NULL,
    department           TEXT NOT NULL,
    is_active            INTEGER NOT NULL DEFAULT 1,
    required_skills_json TEXT NOT NULL,
    responsibilities_json TEXT NOT NULL,
    effective_from       TEXT NOT NULL,
    source_id            TEXT NOT NULL,
    source_version       TEXT NOT NULL,
    event_timestamp      TEXT NOT NULL,
    ingestion_timestamp  TEXT NOT NULL,
    dataset_version      TEXT NOT NULL,
    PRIMARY KEY (jd_id, jd_version)
);

CREATE TABLE IF NOT EXISTS competency_matrix (
    matrix_id            TEXT PRIMARY KEY,
    jd_id                TEXT NOT NULL,
    jd_version           TEXT NOT NULL,
    competency_name      TEXT NOT NULL,
    required_level       INTEGER NOT NULL,
    weight               REAL NOT NULL,
    source_id            TEXT NOT NULL,
    source_version       TEXT NOT NULL,
    dataset_version      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feedback_records (
    feedback_id          TEXT PRIMARY KEY,
    employee_id          TEXT NOT NULL,
    source_id            TEXT NOT NULL,
    feedback_type        TEXT NOT NULL,
    author_role          TEXT NOT NULL,
    visibility_scope     TEXT NOT NULL,
    overall_rating       REAL,
    positives_json       TEXT NOT NULL DEFAULT '[]',
    improvement_areas_json TEXT NOT NULL DEFAULT '[]',
    raw_notes            TEXT NOT NULL,
    event_timestamp      TEXT NOT NULL,
    ingestion_timestamp  TEXT NOT NULL,
    sensitivity_classification TEXT NOT NULL,
    validation_status    TEXT NOT NULL,
    dataset_version      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS appraisals (
    appraisal_id         TEXT PRIMARY KEY,
    employee_id          TEXT NOT NULL,
    cycle_name           TEXT NOT NULL,
    appraisal_rating     REAL NOT NULL,
    promotion_nominated  INTEGER NOT NULL DEFAULT 0,
    development_gaps_json TEXT NOT NULL DEFAULT '[]',
    reviewer_comments    TEXT NOT NULL,
    event_timestamp      TEXT NOT NULL,
    ingestion_timestamp  TEXT NOT NULL,
    dataset_version      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS project_delivery_history (
    delivery_id          TEXT PRIMARY KEY,
    employee_id          TEXT NOT NULL,
    project_name         TEXT NOT NULL,
    role_in_project      TEXT NOT NULL,
    tech_stack_used      TEXT NOT NULL,
    delivery_outcome     TEXT NOT NULL,
    completed_date       TEXT NOT NULL,
    source_id            TEXT NOT NULL,
    event_timestamp      TEXT NOT NULL,
    dataset_version      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tech_stack_assignments (
    stack_assignment_id  TEXT PRIMARY KEY,
    employee_id          TEXT NOT NULL,
    assignment_name      TEXT NOT NULL,
    current_stack_json   TEXT NOT NULL,
    target_stack_json    TEXT NOT NULL,
    ramp_up_urgency      TEXT NOT NULL,
    target_delivery_date TEXT NOT NULL,
    source_id            TEXT NOT NULL,
    event_timestamp      TEXT NOT NULL,
    dataset_version      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS learning_modules (
    module_id            TEXT PRIMARY KEY,
    module_title         TEXT NOT NULL,
    catalog_version      TEXT NOT NULL,
    domain               TEXT NOT NULL,
    skills_covered_json  TEXT NOT NULL,
    prerequisites_json   TEXT NOT NULL DEFAULT '[]',
    estimated_hours      REAL NOT NULL,
    modality             TEXT NOT NULL,
    target_scenarios_json TEXT NOT NULL,
    dataset_version      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evaluation_rubric_templates (
    rubric_id            TEXT PRIMARY KEY,
    module_id            TEXT NOT NULL,
    rubric_version       TEXT NOT NULL,
    practical_task_title TEXT NOT NULL,
    practical_task_spec  TEXT NOT NULL,
    pass_threshold_score REAL NOT NULL,
    criteria_json        TEXT NOT NULL,
    designated_reviewer_role TEXT NOT NULL,
    dataset_version      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sme_reviewer_directory (
    sme_id               TEXT PRIMARY KEY,
    display_name         TEXT NOT NULL,
    specialty_domain     TEXT NOT NULL,
    department           TEXT NOT NULL,
    reviewer_role        TEXT NOT NULL DEFAULT 'SME_ASSESSOR',
    dataset_version      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS historical_assessment_results (
    assessment_id        TEXT PRIMARY KEY,
    employee_id          TEXT NOT NULL,
    module_id            TEXT NOT NULL,
    pre_score            REAL NOT NULL,
    post_score           REAL NOT NULL,
    passed               INTEGER NOT NULL,
    sme_id               TEXT NOT NULL,
    assessed_at          TEXT NOT NULL,
    dataset_version      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schedule_signals (
    schedule_event_id    TEXT PRIMARY KEY,
    employee_id          TEXT NOT NULL,
    source_id            TEXT NOT NULL,
    event_type           TEXT NOT NULL,
    start_date           TEXT NOT NULL,
    end_date             TEXT NOT NULL,
    weekly_available_hours REAL NOT NULL,
    load_severity        TEXT NOT NULL,
    event_timestamp      TEXT NOT NULL,
    dataset_version      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS unstructured_documents (
    doc_id               TEXT PRIMARY KEY,
    employee_id          TEXT,
    source_id            TEXT NOT NULL,
    doc_type             TEXT NOT NULL,
    title                TEXT NOT NULL,
    raw_content          TEXT NOT NULL,
    original_source_ref  TEXT NOT NULL,
    source_version       TEXT NOT NULL,
    event_timestamp      TEXT NOT NULL,
    sensitivity_classification TEXT NOT NULL,
    dataset_version      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS unsaid_and_poc_reconciliations (
    reconciliation_id    TEXT PRIMARY KEY,
    employee_id          TEXT NOT NULL,
    source_id            TEXT NOT NULL,
    source_doc_id        TEXT NOT NULL,
    source_doc_type      TEXT NOT NULL,
    original_source_ref  TEXT NOT NULL,
    formal_reference_id  TEXT NOT NULL,
    extracted_requirement TEXT NOT NULL,
    inferred_skills_json TEXT NOT NULL,
    reconciliation_status TEXT NOT NULL CHECK (reconciliation_status IN ('ALIGNED_WITH_JD', 'UNDOCUMENTED_UNSAID_GAP', 'WORKSTACK_DELTA', 'CONFLICT_WITH_JD')),
    review_required      INTEGER NOT NULL DEFAULT 1,
    source_event_timestamp TEXT NOT NULL,  -- effective time of the source document / assignment (point-in-time key)
    reconciled_at        TEXT NOT NULL,    -- pipeline wall clock; never a point-in-time key
    dataset_version      TEXT NOT NULL
);
