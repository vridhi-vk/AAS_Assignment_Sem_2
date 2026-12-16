# 01 Shared low-level design

AI-enabled L&D competency  
development system

Common data contracts • module handoffs • implementation conventions

Version 0.1.0 \| Status: proposed baseline for team approval \| Owner: Member 1

## Purpose

Use this document as the single engineering reference for all five members. It extends the earlier CONOPS and HLD into concrete field names, data types, interfaces and acceptance tests. The original assignment defines the required behaviours; the schemas and technology choices below are proposed, not mandated or already implemented.

## Reading guide

| **Section** | **Reference**                              |
|-------------|--------------------------------------------|
| 02          | Architecture, ownership and execution      |
| 03          | Shared conventions and employee cases      |
| 04–06       | Source mapping and canonical input schemas |
| 07–08       | Quality and feature contracts              |
| 09–10       | Plan, rubric and schedule contracts        |
| 11          | Python interfaces and integration          |
| 12          | Storage, versioning and governance         |
| 13          | Test matrix and team sign-off              |

## Baseline decision

Member 2 may refine physical schemas. Members 3–5 must review the logical contracts before coding against them. Do not rename fields or change units independently. Update the shared contract and version in Git first.

Source: Architecting AI Systems – Assignment I, Tasks 1–6 and additional instructions, pp. 2–7. Earlier team allocation and LLD discussions supply the proposed implementation approach.

# 02 Architecture & ownership

Sources → M2 Ingestion → Bronze → M3 Quality gate  
├─ FAIL → Quarantine  
└─ PASS → M2 Silver  
├─ OLAP / Vector  
└─ M4 Features / Store  
↓  
M5 Plan → Rubric → Schedule  
↓  
M2 OLTP draft → Human approval  
  
M1 orchestrates all stages, logs, versions and monitors.  
Schedule event → validation → capacity update → M5 reschedule  
→ OLTP revision + diff → review / activation

| **Owner / task** | **Responsibility**                                     | **Handoff**                               |
|------------------|--------------------------------------------------------|-------------------------------------------|
| M1 / 1, 6        | CONOPS, architecture, Prefect, logs, versioning, drift | Shared contracts, run results             |
| M2 / 2           | Synthetic sources, ingestion, storage and retrieval    | Raw bundle; Silver and storage references |
| M3 / 3           | Validation, masking, quarantine, RBAC                  | ValidationResult; clean bundle            |
| M4 / 4           | Fitment/gap/capacity features, unified retrieval       | FeatureRecord with lineage                |
| M5 / 5           | Plans, rubrics, prerequisite scheduling, timeline diff | Draft Plan; ScheduleRevision              |

## Execution modes

Batch: process employees individually (proposed 02:00 Asia/Kolkata); isolate invalid or failed records and summarise outcomes. On-demand: authorised manager submits a specific employee and scenario. Event-driven: a validated, unique schedule event triggers only the affected plan and capacity update. JD or rubric revisions can trigger full reassessment.

Technical completion is not approval. Store generated plans as drafts; an authorised human reviews and activates them. Never auto-approve promotions or fail probation.

# 03 Shared conventions & cases

| **Item**           | **Canonical convention**                                                                                                           |
|--------------------|------------------------------------------------------------------------------------------------------------------------------------|
| Identifiers        | Strings; EMP101, ROLE-AI, SK-PYTHON, MOD-ML, EVT-001; opaque UUID-based run/plan IDs.                                              |
| scenario_type      | onboarding \| promotion \| poc_shift. Malformed is a test condition, not a fourth scenario.                                        |
| Timestamps / dates | ISO 8601 timezone-aware timestamps, UTC internally; YYYY-MM-DD calendar dates interpreted in Asia/Kolkata.                         |
| Proficiency        | Integer 0–5: 0 no demonstrated skill, 1 basic, 2 beginner, 3 independent, 4 advanced, 5 expert. Unknown = null, never silently 0.  |
| Scores / rates     | Scores 0–100; rate fields ending \_rate use 0–1; skill lift in percentage points.                                                  |
| Time capacity      | Decimal hours; weekly capacity is hours per week, module duration is hours, not days.                                              |
| Versions           | schema_version semantic string (0.1.0); source/rule/feature versions strings; plan_version and schedule_version positive integers. |
| Null / arrays      | Required fields cannot be null unless explicitly allowed; optional fields may be absent; empty arrays mean known none.             |
| Naming             | snake_case JSON/Python fields; UTF-8; CSV headers match logical names; JSON arrays/objects for nested values.                      |

## Synthetic baseline (agree before freezing)

| **Employee** | **Journey / skills**                                                                            | **Expected result**             |
|--------------|-------------------------------------------------------------------------------------------------|---------------------------------|
| EMP101       | Onboarding; Python, SQL → AI Engineer; missing ML, Git, Docker; 6 h/week                        | Pass; draft                     |
| EMP102       | Promotion; Python, SQL, REST APIs → Senior Engineer; system design, leadership, cloud; 8 h/week | Pass; draft                     |
| EMP103       | PoC; C#, .NET, SQL → Python, LangChain, GCP; 30-day window; 6 h/week                            | Pass; draft                     |
| EMP104       | Onboarding with missing JD version and capacity; synthetic PII test                             | Quarantine; no features or plan |

EMP103 capacity was illustrated as 8 h/week earlier; this baseline proposes 6 h/week, matching the later team handoff table. Confirm with M2. The fixtures are not actual employee records.

# 04 Source inventory & physical files

Logical source IDs retain the earlier DS01–DS27 inventory. Consolidate related records into fewer files; keep original source references on every record. These paths are proposed under data/synthetic/.

| **Source IDs** | **File / directory**                         | **Content**                                      |
|----------------|----------------------------------------------|--------------------------------------------------|
| DS01           | employees.csv                                | Employee and scenario master                     |
| DS02           | resumes/EMP101.txt                           | New-hire resume                                  |
| DS03–04        | job_descriptions.json; competency_matrix.csv | Versioned roles and required levels              |
| DS05,07,08,10  | employee_feedback.json                       | Interview, appraisal, 360 and mentor evidence    |
| DS06           | week1_expectations.txt                       | Undocumented expectations                        |
| DS09           | project_history.csv                          | Project delivery evidence                        |
| DS11–12        | poc_assignments.json; documents/             | Assignment brief, target stack and deadline      |
| DS13–14        | learning_catalogue.json                      | Modules, skill targets, duration, prerequisites  |
| DS15–16        | evaluation_rubrics.json; reviewers.csv       | Rubric versions and reviewer identities          |
| DS17           | assessment_history.csv                       | Historical pre/post assessment scores            |
| DS18–20        | employee_availability.json                   | Leave, shifts, calendar capacity                 |
| DS21–22        | project_calendars.json                       | Sprint, release and PoC milestones               |
| DS23           | schedule_events.json                         | Availability / workload events                   |
| DS24–27        | documents/                                   | Transcripts, KT, meeting notes, technical guides |

## Provenance envelope (all source records)

{"record_id":"REC-001", "source_id":"DS06",  
"source_ref":"week1_expectations.txt#section1",  
"source_version":"1.0", "source_owner_role":"reporting_manager",  
"event_timestamp":"2026-12-01T04:30:00Z",  
"ingestion_timestamp":"2026-12-01T04:35:00Z",  
"classification":"confidential", "employee_id":"EMP101"}

employee_id may be absent for shared catalogues. Store raw data separately from metadata; use source_ref and version to resolve evidence. Record content hash in the manifest. Preserve the timestamp when evidence became available, not merely its ingestion order.

# 05 Canonical employee & role schemas

Notation: R = required, O = optional, N = nullable. Tables describe logical objects; M2 can normalise these into relational tables or use nested JSON. All references must resolve to the applicable version.

<table>
<colgroup>
<col style="width: 18%" />
<col style="width: 48%" />
<col style="width: 33%" />
</colgroup>
<thead>
<tr class="header">
<th><strong>Entity / key</strong></th>
<th><strong>Fields and types</strong></th>
<th><strong>Validation / meaning</strong></th>
</tr>
</thead>
<tbody>
<tr class="odd">
<td>EmployeeProfile<br />
employee_id: str</td>
<td>scenario_type: enum R; current_role_id: str N; target_role_id: str R; target_jd_version: str R; current_jd_version: str N; assignment_id: str O</td>
<td>Current role/version nullable only for new hire; promotion requires both role versions; PoC uses versioned target role/assignment requirements.</td>
</tr>
<tr class="even">
<td>SkillEvidence<br />
evidence_id: str</td>
<td>employee_id: str R; skill_id: str R; proficiency: int N; observed_at: timestamp R; available_at: timestamp R; source_record_id: str R</td>
<td>0–5; null = unknown. Source reference resolves to provenance. Exclude evidence not available at cutoff.</td>
</tr>
<tr class="odd">
<td>RoleJD<br />
(role_id, jd_version)</td>
<td>role_id: str R; jd_version: str R; title: str R; effective_from: timestamp R; effective_to: timestamp N; required_skills: list[SkillRequirement] R</td>
<td>Version applicable at as_of_timestamp; no overlapping effective windows for same role.</td>
</tr>
<tr class="even">
<td>SkillRequirement</td>
<td>skill_id: str R; required_level: int R; priority: enum R; source_record_id: str R</td>
<td>Level 1–5; priority critical | high | normal; unique skill_id per role version.</td>
</tr>
<tr class="odd">
<td>Feedback<br />
feedback_id: str</td>
<td>employee_id: str R; feedback_type: enum R; strengths: list[str] R; improvement_areas: list[str] R; notes: str O; source_record_id: str R</td>
<td>interview | week1 | appraisal | 360 | mentor; mask notes; conflicts require review.</td>
</tr>
<tr class="even">
<td>Assignment<br />
assignment_id: str</td>
<td>employee_id: str R; target_role_id: str R; target_jd_version: str R; target_stack: list[str] R; start_date: date R; deadline: date R; brief_source_id: str R</td>
<td>PoC only; deadline ≥ start date; brief reference resolves to source record.</td>
</tr>
</tbody>
</table>

## Example: employee record

{"employee_id":"EMP101", "scenario_type":"onboarding",  
"current_role_id":null, "current_jd_version":null,  
"target_role_id":"ROLE-AI", "target_jd_version":"1.0"}

Use a shared skill dictionary (skill_id, display_name, aliases). E.g., SK-PYTHON → Python; normalize aliases before comparisons. Unknown or conflicting evidence is not a verified gap until reviewed.

# 06 Catalogue, availability & input bundle

<table>
<colgroup>
<col style="width: 18%" />
<col style="width: 49%" />
<col style="width: 32%" />
</colgroup>
<thead>
<tr class="header">
<th><strong>Entity / key</strong></th>
<th><strong>Fields and types</strong></th>
<th><strong>Rules</strong></th>
</tr>
</thead>
<tbody>
<tr class="odd">
<td>LearningModule<br />
module_id, module_version</td>
<td>title: str; skill_targets: list[{skill_id, target_level}]; duration_hours: float; prerequisite_module_ids: list[str]; rubric_id: str; rubric_version: str</td>
<td>All required; duration &gt; 0; unique IDs; prerequisite graph acyclic; references resolve.</td>
</tr>
<tr class="even">
<td>RubricTemplate<br />
rubric_id, rubric_version</td>
<td>task: str; deliverable: str; criteria: list[{criterion_id, description, weight}]; pass_threshold: float; reviewer_role: str</td>
<td>Weights sum to 1; pass threshold 0–100; measurable task and deliverable.</td>
</tr>
<tr class="odd">
<td>Reviewer<br />
reviewer_id</td>
<td>role: str; skill_ids: list[str]; available_windows: list[TimeWindow]</td>
<td>Select authorised SME or manager.</td>
</tr>
<tr class="even">
<td>Availability<br />
employee_id, effective_from</td>
<td>weekly_available_learning_hours: float; effective_from: date; effective_to: date N; leave_windows: list[TimeWindow]; shift_type: str; learning_windows: list[TimeWindow]</td>
<td>Hours ≥ 0; windows non-overlapping; approved leave excluded; capacity is net of work obligations.</td>
</tr>
<tr class="odd">
<td>TimeWindow</td>
<td>start_at: timestamp; end_at: timestamp</td>
<td>End &gt; start; half-open interval [start,end).</td>
</tr>
<tr class="even">
<td>Assessment<br />
assessment_id</td>
<td>employee_id: str; skill_id: str; assessment_type: pre | post; score: float; assessed_at: timestamp; available_at: timestamp; rubric_version: str; reviewer_id: str</td>
<td>Score 0–100; only point-in-time eligible evidence for features.</td>
</tr>
</tbody>
</table>

## RawBundle / CleanBundle (logical handoff)

{"schema_version":"0.1.0", "employee":{...},  
"role_jds":\[...\], "skill_evidence":\[...\], "feedback":\[...\],  
"assignment":null, "availability":{...},  
"learning_modules":\[...\], "rubrics":\[...\], "reviewers":\[...\],  
"assessments":\[...\], "provenance":\[...\],  
"dataset_version":"ds-001"}

Ellipses denote typed objects from the dictionaries, not valid JSON. RawBundle allows malformed or missing fields for quality testing; CleanBundle requires valid mandatory fields. assignment may be null except for PoC; shared catalogues may be represented by immutable references resolved before processing. M2 and M3 agree exact serialisation.

# 07 Quality gate & quarantine

## PipelineRequest (M1 → M2)

{"employee_id":"EMP101", "scenario_type":"onboarding",  
"run_mode":"on_demand", "requested_by":"MANAGER001",  
"as_of_timestamp":"2026-12-05T03:30:00Z",  
"run_id":"RUN-001"}

Required: employee_id, scenario_type, run_mode, requested_by, as_of_timestamp and run_id. M1 may supply default system actor and generate UUID and UTC timestamp. Authorisation is enforced separately; an actor string alone does not prove identity.

## ValidationResult (M3 → M1/M2)

{"employee_id":"EMP104", "status":"quarantined",  
"errors":\["MISSING_JD_VERSION", "MISSING_AVAILABILITY"\],  
"warnings":\[\], "cleaned_record_ref":null,  
"quarantine_ref":"quarantine/RUN-004/EMP104.json"}

status = passed \| quarantined; errors/warnings are lists of sanitised codes. A passed result returns a CleanBundle alongside the result; M2 persists it and fills cleaned_record_ref. A quarantined result has no clean bundle or Silver reference. M3 records restricted quarantine details and returns the reference.

| **Check**               | **Failure handling**                                                                       |
|-------------------------|--------------------------------------------------------------------------------------------|
| Schema / key references | Required fields, types, valid foreign keys, unique identifiers; quarantine.                |
| JD/rubric versions      | Missing, outdated or inconsistent version → quarantine or authorised correction.           |
| Feedback / expectations | Sharp contradictions or unverified additions → review; never silently replace formal JD.   |
| PII / sensitive fields  | Mask unnecessary identifiers before Silver/vector/LLM; quarantine if safe scrubbing fails. |
| Schedule data           | Missing capacity or invalid windows → quarantine; legitimate zero capacity is valid.       |
| Access                  | Reject unauthorised request; no protected raw data in UI or logs.                          |

Expected failures are business outcomes, not transient exceptions. Only technical failures may be retried. A failed record must not reach features or plan generation; a batch continues with other records.

**Implementation status (Member 3).** The gate is `src.data_governance.Member3QualityGate` (Member 2's `ValidationGate`); a record yields `PASS`, `WARN` (accepted, with `REVIEW_REQUIRED:*` / PII-masked notes) or `QUARANTINE`. The prototype returns a `ValidationDecision` (status, scrubbed payload, violation codes) rather than the `ValidationResult`/`CleanBundle` JSON above; the field mapping is status→status, violations→errors/warnings, quarantine pointer→`quarantine_ref`. Source completeness (`evaluate_source_completeness`), JD/rubric registries, schedule feed-state semantics, RBAC (`SecureDataAccessService`), recovery (`QuarantineRecoveryService`) and audit events are specified in [member3_README.md](member3_README.md). Downstream (M4/M5) must call `assert_downstream_ready` / `evaluate_employee_readiness` before using the data; a missing schedule feed is never treated as zero or unrestricted availability. Application reads of Silver/OLAP/vector/OLTP go through `SecureDataAccessService` behind the read boundary assembled by `src/data_governance/composition.py` (in-process guard only; production needs database/OS-level controls and a real identity provider). Member 4 (feature engineering and feature store, `src/feature_engineering/`) is implemented and runs as stages 4-5 of `python -m src.run_pipeline`; Member 5 is not implemented yet.

# 08 Feature engineering contract

## FeatureRecord (M4 → M5)

{"feature_id":"FEAT-001", "employee_id":"EMP101",  
"scenario_type":"onboarding", "dataset_version":"ds-001",  
"feature_version":"1.0.0", "as_of_timestamp":"2026-12-05T03:30:00Z",  
"skill_match_rate":0.4, "missing_skill_count":3,  
"skill_gaps":\[{"skill_id":"SK-ML", "current_level":0,  
"required_level":3, "gap":3, "priority":"high",  
"source_record_ids":\["REC-JD-01","REC-SK-01"\]}\],  
"unknown_skill_ids":\[\], "weekly_available_learning_hours":6,  
"ramp_up_urgency":"normal", "high_load_windows":\[\],  
"prerequisite_order":\["MOD-ML"\],  
"source_record_ids":\["REC-JD-01","REC-SK-01"\]}

Illustrative excerpt: skill_gaps contains one of three gaps; production records must include all three and reconcile counts. All fields shown are required; current_level and gap may be null for unknown evidence, tracked in unknown_skill_ids. urgency = normal \| high \| critical.

| **Feature**                      | **Definition / source**                                                                                                                               |
|----------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------|
| skill_match_rate                 | Count of required skills meeting proficiency threshold / total required skills; unknowns not met, separately reported. Zero denominator → null.       |
| skill_gaps / missing_skill_count | gap=max(required-current,0); count confirmed positive gaps; unknown not counted as confirmed missing.                                                 |
| Fitment / scenario deltas        | Onboarding: resume/interview/Week-1 delta; promotion: appraisal/target gap; PoC: current vs target stack and deadline urgency. Preserve source links. |
| Capacity / urgency               | Net weekly learning hours; high-load windows; prerequisite order from catalogue; urgency from project milestones.                                     |

Registry metadata for each feature: name, type, formula, source IDs, owner, definition_version, transformation hash, effective time and null handling. Use one transform for offline and online; filter both observed/effective and available_at timestamps ≤ cutoff. Keep capacity separate from competency scoring; compare matched leave/shift profiles.

# 09 Learning plan & rubric contracts

## Plan (M5 → M2 OLTP)

{"plan_id":"PLAN-001", "plan_version":1, "employee_id":"EMP101",  
"scenario_type":"onboarding", "approval_status":"draft",  
"feature_id":"FEAT-001", "lineage_id":"LIN-001",  
"schedule_version":1, "modules":\[{  
"module_id":"MOD-ML", "module_version":"1.0", "order":1,  
"skill_ids":\["SK-ML"\], "duration_hours":6,  
"prerequisite_module_ids":\[\], "source_record_ids":\["REC-JD-01"\],  
"rubric":{"rubric_id":"RUB-ML", "rubric_version":"1.0",  
"task":"Build a classifier", "deliverable":"Code and demo",  
"criteria":\[{"criterion_id":"C1","description":"Working model",  
"weight":1.0}\], "pass_threshold":75,  
"reviewer_id":"SME-01"},  
"planned_start":"2026-12-07", "planned_end":"2026-12-11",  
"evaluation_date":"2026-12-11", "completion_status":"pending"  
}\] }

Example is one module, not the complete EMP101 plan. Fields above required; dates may be null only if explicitly marked infeasible/deferred in the schedule result. order is positive integer; completion_status = pending \| in_progress \| completed. Store assessment evidence separately.

## Plan invariants

- Select only catalogue modules linked to validated gaps or required prerequisites; preserve evidence links and exact module/rubric versions.

- Prerequisite order and actual training/evaluation windows must be feasible. No study during leave. Missing catalogue coverage or unachievable deadline → flag for review, never fabricate resources.

- Each module has an objective practical task, deliverable, measurable weighted rubric, pass threshold and authorised reviewer.

- Plan status: draft → under_review → approved → active → completed/superseded; revision_required returns to draft via new version. Store reviewer, timestamp and reason for approval or rejection.

Rule-based logic is sufficient. If an LLM is used, record model/prompt configuration and retrieved evidence; validate its structured output before persistence.

# 10 Schedule event & revision contracts

## ScheduleEvent (M1 → M3/M4/M5)

{"event_id":"EVT-001", "employee_id":"EMP101",  
"event_type":"workload_change",  
"event_timestamp":"2026-12-05T10:00:00Z",  
"effective_from":"2026-12-07", "effective_to":"2026-12-20",  
"weekly_available_learning_hours":1.5,  
"reason_code":"release_crunch", "source_record_id":"REC-EVT-01"}

All fields required; effective_to may be null for indefinite change. event_type = workload_change \| leave \| shift_change \| deadline_change \| availability_change. For deadline_change include revised_deadline (date); for leave include leave_windows. Capacity is the revised net capacity, not a decrement. After a temporary event ends, prior applicable capacity resumes.

## ScheduleRevision (M5 → M2/M1)

{"event_id":"EVT-001", "plan_id":"PLAN-001", "plan_version":1,  
"previous_schedule_version":1, "schedule_version":2,  
"status":"pending_review", "feasible":true, "warnings":\[\],  
"timeline_diff":\[{"module_id":"MOD-ML",  
"old_start":"2026-12-07", "old_end":"2026-12-11",  
"new_start":"2026-12-07", "new_end":"2026-12-25",  
"old_evaluation":"2026-12-11", "new_evaluation":"2026-12-25"}\],  
"lineage_id":"LIN-002"}

All fields required. Return revised schedule in full as well as diff; date values may be null if infeasible. status = pending_review \| active \| deferred \| infeasible; do not replace active schedule until approval policy is satisfied.

## Processing rules

- Persist raw event; validate; deduplicate by event_id (same ID/different payload = conflict). Retrieve active plan; defer if none. Reject stale/conflicting events for review or recompute from ordered event history.

- Update capacity only; preserve completed modules, prerequisites, rubric thresholds and skill requirements. Reallocate remaining hours and evaluation checkpoints; flag impossible deadlines.

- Atomically persist revision, diff and event outcome; retries return same result. Store prior versions; record actor and approval. Target ≤5 seconds from receipt to saved revision, excluding human review.

# 11 Python interfaces & repository

Proposed signatures below are the integration boundary. Use dataclasses for orchestration objects and Pydantic or equivalent for validated domain payloads. Store shared types in src/common; modules may use internal schemas but must adapt at their boundary.

| **Owner / module** | **Public interface (synchronous Python)**                                                                                                                                                             |
|--------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| M2 ingestion       | ingest_employee(request: PipelineRequest) -\> RawBundle                                                                                                                                               |
| M3 quality         | validate_employee(raw: RawBundle) -\> tuple\[ValidationResult, CleanBundle \| None\]                                                                                                                  |
| M2 storage         | save_silver(clean: CleanBundle) -\> str; load_clean(ref: str) -\> CleanBundle                                                                                                                         |
| M4 features        | generate_features(clean: CleanBundle, request: PipelineRequest) -\> FeatureRecord                                                                                                                     |
| M4 feature_store   | save_features(record: FeatureRecord) -\> str; get_features(employee_id: str, as_of: datetime, feature_version: str) -\> FeatureRecord                                                                 |
| M5 learning_plan   | generate_plan(features: FeatureRecord, clean: CleanBundle) -\> Plan; generate_rubrics(plan: Plan, clean: CleanBundle) -\> Plan                                                                        |
| M5 scheduling      | generate_schedule(plan: Plan, availability: Availability) -\> Plan; recalculate_schedule(plan: Plan, event: ScheduleEvent, availability: Availability) -\> ScheduleRevision                           |
| M2 storage         | save_plan(plan: Plan) -\> str; get_active_plan(employee_id: str) -\> Plan \| None; save_revision(revision: ScheduleRevision) -\> str                                                                  |
| M1 orchestration   | run_pipeline(request: PipelineRequest) -\> PipelineResult; run_batch(requests: list\[PipelineRequest\]) -\> list\[PipelineResult\]; process_schedule_event(event: ScheduleEvent) -\> ScheduleRevision |

src/common/{constants,contracts}.py  
src/orchestration/{pipeline,batch_flow,on_demand_flow,event_flow}.py  
src/monitoring/{logger,metrics,drift_monitor}.py  
src/versioning/{version_manager,lineage}.py  
src/{ingestion,storage,quality,governance,features,feature_store,  
learning_plan,scheduling}/  
config/{pipeline_config,metrics_config}.yaml  
data/{synthetic,bronze,silver,quarantine,features}/  
docs/ diagrams/ tests/ logs/ main.py app.py requirements.txt

M1 wraps stages with Prefect and stage logs; transient exceptions retry up to 3 times (2/4/8 s proposed), validation failures do not. Adapters may be needed for existing member code; agree signatures before merging.

# 12 Persistence, lineage & governance

| **Store / technology**    | **Data and keys**                                                                                                                                    |
|---------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------|
| Bronze / files            | Immutable source payload + manifest; record_id, version, hash; restricted access.                                                                    |
| Silver / Parquet          | Validated entities keyed by canonical IDs and versions; feature-ready records only.                                                                  |
| Quarantine / JSON         | run_id, record_id, error codes, restricted payload reference; authorised correction/reingestion.                                                     |
| OLAP / DuckDB             | Historical competency, assessment and schedule facts; point-in-time queries.                                                                         |
| Vector / ChromaDB         | Approved scrubbed chunks; document_id, chunk_id, source version, classification, role filters.                                                       |
| Feature registry / Python | employee_id + feature_version + as_of_timestamp + dataset_version; metadata and immutable values.                                                    |
| OLTP / SQLite             | plans(plan_id, plan_version); schedule_revisions(plan_id, plan_version, schedule_version); event outcomes(event_id); approvals and audit references. |

## Lineage and run result

{"lineage_id":"LIN-001", "run_id":"RUN-001",  
"dataset_version":"ds-001", "schema_version":"0.1.0",  
"feature_version":"1.0.0", "rule_version":"1.0",  
"prompt_version":null, "model_id":null, "code_commit":"\<git sha\>",  
"config_version":"0.1.0", "source_record_ids":\["REC-JD-01"\],  
"plan_id":"PLAN-001", "plan_version":1, "schedule_version":1}

PipelineResult fields: run_id, employee_id, scenario_type, status (completed \| quarantined \| failed, plus pending/running/retrying during execution), quality_status nullable, plan_id/plan_version/approval_status nullable, duration_seconds, errors list. Logs: UTC timestamp, run_id, stage, attempt, status, duration_ms, sanitised error_code. Keep immutable snapshots for rollback; activate prior approved content via audited new revision. Never log sensitive notes or API keys.

Governance: restrict raw HR data and quarantine to authorised roles, minimise PII, enforce retrieval filters and human review. Use only synthetic data. DPDP-aligned design is a prototype safeguard, not a certification. Drift triggers: JD/rubric version changes, new skills, recurrent slippage or falling relevance; investigate and approve changes before release.

# 13 Acceptance tests & team approval

| **Test / owner** | **Expected evidence**                                                                                    |
|------------------|----------------------------------------------------------------------------------------------------------|
| T01–03 / all     | EMP101–103: correct gaps, relevant ordered draft plans, rubrics, reviewers, feasible timelines.          |
| T04 / M3+M1      | EMP104 quarantined; no downstream features or plan; batch continues.                                     |
| T05 / M4         | Offline/online same cutoff and versions → same features; future scores excluded.                         |
| T06 / M4+M5      | Matched shift/leave profiles: competency score difference 0 pp; no learning during leave.                |
| T07 / M5+M1      | All three cases: before/after disruption, prerequisite compliance, versioned diff; ≤5s proposed latency. |
| T08 / M1+M2      | Duplicate event no duplicate revision; transient failure retried; invalid event not retried.             |
| T09 / M1         | Stage audit coverage and lineage 100%; replay deterministic stages; rollback retains history.            |
| T10 / M3         | Unauthorised sensitive access rejected; PII not exposed to feature/vector/log outputs.                   |
| T11 / M4+M5      | Gap precision/recall ≥90%; plan relevance ≥90%; SME rubric clarity ≥4/5; targets not measured yet.       |

## Before implementation: sign off the baseline

| **Member** | **Review responsibility**                          | **Approval / date**      |
|------------|----------------------------------------------------|--------------------------|
| 1          | Interfaces, run modes, versioning and error policy | \_\_\_\_\_\_\_\_\_\_\_\_ |
| 2          | Physical schema, source mappings and storage APIs  | \_\_\_\_\_\_\_\_\_\_\_\_ |
| 3          | Mandatory fields, validation and privacy policy    | \_\_\_\_\_\_\_\_\_\_\_\_ |
| 4          | Skill scale, feature definitions and cutoff rules  | \_\_\_\_\_\_\_\_\_\_\_\_ |
| 5          | Catalogue, plan, rubric and scheduling contracts   | \_\_\_\_\_\_\_\_\_\_\_\_ |

Change control: open a Git issue/PR for schema changes; include sample payload, compatibility impact and affected tests. Review with affected owners, bump schema_version, update docs and fixtures, then merge. Mock adapters may be used until real modules arrive.

Next milestone: M2 shares actual fixtures and data dictionary; all members agree v1.0.0 contracts. M1 then implements the Prefect pipeline with mock adapters, replaces mocks during integration and gathers execution logs. Final submission: organised prototype assets, architecture/pipeline PDF and ≤5-minute demo; archive ≤8 MB or accessible Drive links, per assignment.
