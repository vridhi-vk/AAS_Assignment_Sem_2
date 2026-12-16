-- ============================================================================
-- OLTP OPERATIONAL STORE SCHEMA (Low-Latency Transactional Store)
-- Owner: Member 2 (Data Ingestion & Storage)
-- Primary Consumer: Member 5 (Plan Generation, Evaluation Rubrics & Event-Driven Schedule Recalculation)
-- ============================================================================

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS active_learning_plans (
    plan_id              TEXT PRIMARY KEY,
    employee_id          TEXT NOT NULL,
    track                TEXT NOT NULL CHECK (track IN ('ONBOARDING', 'PROMOTION', 'POC_SHIFT')),
    target_role_or_poc   TEXT NOT NULL,
    plan_version         INTEGER NOT NULL DEFAULT 1,
    status               TEXT NOT NULL CHECK (status IN ('DRAFT_PENDING_APPROVAL', 'APPROVED_ACTIVE', 'PAUSED', 'COMPLETED')),
    weekly_bandwidth_hours REAL NOT NULL,
    total_estimated_hours REAL NOT NULL,
    start_date           TEXT NOT NULL,
    target_end_date      TEXT NOT NULL,
    human_approver_id    TEXT, -- Human-in-the-loop gate (never auto-approve promotions/probation)
    approved_at          TEXT,
    dataset_version      TEXT NOT NULL,
    feature_id           TEXT, -- lineage (NFR07): the Member 4 feature snapshot the plan was generated from
    feature_version      TEXT,
    rule_version         TEXT, -- plan-generation rules / prompt version
    lineage_id           TEXT,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plan_module_items (
    plan_item_id         TEXT PRIMARY KEY,
    plan_id              TEXT NOT NULL,
    module_id            TEXT NOT NULL,
    sequence_order       INTEGER NOT NULL,
    prerequisite_ids_json TEXT NOT NULL DEFAULT '[]',
    estimated_hours      REAL NOT NULL,
    scheduled_start_date TEXT NOT NULL,
    scheduled_end_date   TEXT NOT NULL,
    evaluation_checkpoint_date TEXT NOT NULL,
    item_status          TEXT NOT NULL CHECK (item_status IN ('NOT_STARTED', 'IN_PROGRESS', 'EVAL_PENDING', 'PASSED', 'DEFERRED')),
    FOREIGN KEY (plan_id) REFERENCES active_learning_plans(plan_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS module_evaluation_criteria (
    eval_criteria_id     TEXT PRIMARY KEY,
    plan_item_id         TEXT NOT NULL,
    rubric_id            TEXT NOT NULL,
    practical_task_spec  TEXT NOT NULL,
    pass_threshold       REAL NOT NULL,
    designated_reviewer_role TEXT NOT NULL,
    designated_reviewer_id TEXT,
    achieved_score       REAL,
    reviewer_signoff_status TEXT NOT NULL DEFAULT 'PENDING' CHECK (reviewer_signoff_status IN ('PENDING', 'APPROVED', 'REVISION_REQUIRED')),
    signed_off_at        TEXT,
    FOREIGN KEY (plan_item_id) REFERENCES plan_module_items(plan_item_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS schedule_change_events (
    event_id             TEXT PRIMARY KEY,
    employee_id          TEXT NOT NULL,
    event_type           TEXT NOT NULL, -- RELEASE_CRUNCH, POC_DEADLINE_SHIFT, APPROVED_LEAVE, CLIENT_TRAVEL
    old_weekly_hours     REAL NOT NULL,
    new_weekly_hours     REAL NOT NULL,
    effective_start_date TEXT NOT NULL,
    effective_end_date   TEXT NOT NULL,
    source_system        TEXT NOT NULL,
    received_at          TEXT NOT NULL,
    processed_status     TEXT NOT NULL DEFAULT 'RECEIVED' CHECK (processed_status IN ('RECEIVED', 'APPLIED', 'REJECTED'))
);

CREATE TABLE IF NOT EXISTS plan_timeline_diffs (
    diff_id              TEXT PRIMARY KEY,
    plan_id              TEXT NOT NULL,
    event_id             TEXT NOT NULL,
    from_plan_version    INTEGER NOT NULL,
    to_plan_version      INTEGER NOT NULL,
    diff_payload_json    TEXT NOT NULL, -- JSON list of shifted module dates & checkpoints
    recalculated_at      TEXT NOT NULL,
    FOREIGN KEY (plan_id) REFERENCES active_learning_plans(plan_id),
    FOREIGN KEY (event_id) REFERENCES schedule_change_events(event_id)
);

-- Immutable history: one row per plan version (created, revised, recalculated after a schedule event, restored).
-- Rollback (NFR11) restores a previous version as a NEW version; nothing is overwritten.
CREATE TABLE IF NOT EXISTS plan_version_snapshots (
    plan_id              TEXT NOT NULL,
    plan_version         INTEGER NOT NULL,
    reason               TEXT NOT NULL,  -- CREATED | REVISED | SCHEDULE_RECALCULATED | RESTORED_FROM_V<n>
    event_id             TEXT,
    actor_id             TEXT,
    snapshot_json        TEXT NOT NULL,  -- plan row + module items + evaluation criteria as saved
    saved_at             TEXT NOT NULL,
    PRIMARY KEY (plan_id, plan_version)
);

CREATE INDEX IF NOT EXISTS idx_oltp_plan_emp ON active_learning_plans(employee_id, status);
CREATE INDEX IF NOT EXISTS idx_oltp_item_plan ON plan_module_items(plan_id, sequence_order);
CREATE INDEX IF NOT EXISTS idx_oltp_event_emp ON schedule_change_events(employee_id, received_at);
