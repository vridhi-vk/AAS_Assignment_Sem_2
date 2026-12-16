# Member 3 — Data Quality Gates, Privacy Scrubbing & Governance

Owner: Member 3. Companion to [member2_README.md](member2_README.md) (ingestion/storage) and [LLD.md](LLD.md) §07 (quality gate & quarantine).
Evidence: [`evidence/member3/`](../evidence/member3). All data is synthetic. Nothing here is a legal compliance claim.

## 1. Scope and status

| Area | Where | Status |
|---|---|---|
| Schema / mandatory / type / enum / duplicate / cross-field validation | `src/data_governance/schema_rules.py`, `gate.py` | Implemented, tested |
| Schedule validation + feed-state semantics | `schedule_rules.py` | Implemented, tested |
| Contradictory-feedback detection (cross-record, human review) | `feedback_conflicts.py` | Implemented (rule-based), tested |
| Source completeness / freshness integrated in ingestion | `source_completeness.py`, `src/data_ingestion/ingestion/pipeline.py` | Implemented, integration-tested |
| JD + rubric version validation (registries) | `versioning.py`, `schemas/rubric_registry.json` | Implemented, tested |
| PII detection, recursive masking, sensitivity classes | `privacy.py` | Implemented (pattern based), tested |
| Operational RBAC at the data-access boundary | `access_control.py`, `secure_access.py` | Implemented over Silver; prototype identity |
| Quarantine, controlled recovery | `recovery.py` | Implemented, tested |
| Read boundary: no application read bypasses RBAC (Silver, OLAP, vector, OLTP) | `read_boundary.py`, `secure_access.py`, `src/data_governance/composition.py` | Implemented, tested; enforced by the composition root used by every demo (see §6) |
| Retention + authorised erasure (dry-run first) | `lifecycle.py`, `retention.py`, `schemas/governance_policy.json` | Implemented, tested (prototype, see §10) |
| Human-review queue + decisions for unresolved feedback conflicts | `feedback_conflicts.py` | Implemented, tested |
| Rubric traceability for DS17 | `versioning.py` | Investigated: inference only, reported honestly (see §7) |
| Audit events | `audit.py`, `gate.py` | Implemented, tested |
| Downstream readiness contract (M4/M5) | `readiness.py` | Implemented, tested |

Component map (`src/data_governance/`): `gate.py` (Member2 `ValidationGate` implementation), `context.py` (single batch-context builder used by the pipeline *and* recovery), `schema_rules.py`, `schedule_rules.py`, `feedback_conflicts.py`, `versioning.py`, `privacy.py`, `source_completeness.py`, `readiness.py`, `access_control.py`, `secure_access.py`, `read_boundary.py`, `recovery.py`, `retention.py`, `lifecycle.py`, `audit.py`.

## 2. Quality-gate architecture and execution flow

```mermaid
flowchart LR
  RAW[Raw feeds DS01-DS27] --> ING[Member 2 ingest + retry/DLQ]
  ING --> BRZ[(Bronze: raw, immutable, restricted)]
  BRZ --> SC[M3 Source completeness + freshness]
  SC --> CTX[M3 batch context: JD/rubric registries, duplicates, conflicts, completeness]
  CTX --> GATE
  subgraph GATE[M3 quality gate per record]
    direction TB
    V1[Mandatory fields + schema/type/enum/date] --> V2[Domain, schedule, version, conflict rules] --> V3[Privacy scrubbing] --> V4[Decision PASS / WARN / QUARANTINE]
  end
  GATE -->|PASS/WARN: scrubbed payload| SIL[(Silver)]
  GATE -->|QUARANTINE: codes + Bronze pointer only| Q[(Quarantine store)]
  GATE --> AUD[(Gate audit: codes, hashes, run/source ids)]
  SC --> HRQ[Human review queue]
  Q -->|authorised correction| REC[Recovery: replay from Bronze + revalidate]
  REC --> GATE
  SIL --> RBAC[SecureDataAccessService: RBAC + audit] --> CONS[API / UI / M4 / M5]
```

Ordering (Source completeness → schema validation → privacy scrubbing → quality rules → routing): completeness runs before any record is validated and is audited (`SOURCE_COMPLETENESS` stage precedes `QUALITY_GATE`, asserted in tests). Inside the gate, validation must read raw values, but the **only things that leave the gate are the scrubbed payload, violation codes, hashes and Bronze pointers**; quarantine, audit, DLQ and Silver never receive raw PII (verified by scanning all of them for planted secrets). Raw values exist only in immutable Bronze (restricted).

Fail-closed: an unexpected exception inside the gate yields `QUARANTINE` with `GATE_INTERNAL_ERROR:<ExceptionType>` — no exception text or payload is propagated.

Decision rule: any *blocking* code → `QUARANTINE`; only non-blocking codes (`PII_DETECTED_AND_MASKED:*`, `REVIEW_REQUIRED:*`) → `WARN`; none → `PASS`. Blocking prefixes: `PAYLOAD_ MISSING_ INVALID_ NON_ RECORD_ID_ TARGET_ROLE_ PROMOTION_ POC_ JD_ COMPETENCY_ FEEDBACK_ CONTRADICTORY_ SCHEDULE_ APPROVED_LEAVE_ MALFORMED_EMPLOYEE_ EMPLOYEE_PROFILE_ RUBRIC_ DUPLICATE_ GATE_ CURRENT_ROLE_`.

Versions: `GATE_VERSION = member3-quality-gate-1.2.0` (kept stable; existing audit consumers/tests pin it) and `RULESET_VERSION = m3-rules-2.0.0` (rule catalogue), `SCHEMA_CONTRACT_VERSION = 2.0.0`; all three are written to every audit event.

## 3. Mandatory-field contract (`schema_rules.REQUIRED_FIELDS`)

A field is *missing* if absent, `null`, or a blank string. One missing field yields exactly one `MISSING_REQUIRED_FIELD:<field>`.

| Source | Mandatory fields |
|---|---|
| DS01 profile | record_id, employee_id, display_name, scenario_type, current_role, target_role, existing_skills, department, shift_pattern, event_timestamp (+ scenario rules below) |
| DS03 JD | record_id, jd_id, jd_version, role_title, required_skills, effective_from |
| DS04 competency | matrix_id, jd_id, jd_version, competency_name, required_level, weight |
| DS05 / DS08 feedback | record_id, employee_id, feedback_type, author_role, raw_notes, event_timestamp |
| DS07 appraisal | record_id, employee_id, cycle_name, appraisal_rating, event_timestamp |
| DS09 delivery | delivery_id, employee_id, project_name, role_in_project, delivery_outcome, completed_date |
| DS12 stack | stack_assignment_id, employee_id, current_stack, target_stack, target_delivery_date |
| DS13 module | module_id, module_title, catalog_version, skills_covered, estimated_hours, modality |
| DS15 rubric | rubric_id, module_id, rubric_version, practical_task_title, pass_threshold_score, criteria |
| DS16 SME | sme_id, display_name, specialty_domain, department |
| DS17 assessment | assessment_id, employee_id, module_id, pre_score, post_score, passed, sme_id, assessed_at |
| DS18–DS23 schedule/workload | record_id, employee_id, event_type, start_date, end_date, weekly_available_hours |
| DS02/06/10/11/24–27 documents | doc_id, title, raw_content |

DS01 scenario rules: ONBOARDING/PROMOTION require `target_role_id`; PROMOTION requires `current_role_id`+`current_role`; POC_SHIFT requires `target_role_id`; active scenarios require `source_version`; `weekly_learning_hours` is mandatory for every scenario. **Review fixes:** `MALFORMED` is no longer an accepted scenario type (a record could label itself malformed and skip every journey rule; EMP104 is now an ONBOARDING profile and is quarantined for `MISSING_SOURCE_VERSION` as well as missing capacity); PROMOTION requires `current_role_id` to exist in the JD catalogue (`CURRENT_ROLE_JD_NOT_FOUND`; DS03 now carries the current role JD-SWE-L2); POC_SHIFT requires `target_role_id` to name a DS11 brief or DS12 assignment (`POC_TARGET_ASSIGNMENT_NOT_FOUND`).
**Silver contract** (`SILVER_REQUIRED_EXTRA`, enforced when `enforce_silver_contract` is set — always by the pipeline/recovery): the keys the Silver loaders index directly — DS03 `role_level`, `department`; DS05/DS08 `visibility_scope`; DS09 `tech_stack_used`; DS12 `assignment_name`, `ramp_up_urgency`; DS13 `domain`; DS14 `module_id`; DS15 `practical_task_spec`, `designated_reviewer_role`; DS18–DS23 `load_severity`. A record lacking them is quarantined instead of crashing/corrupting the Silver load. Without the flag the original lenient contract is unchanged.

## 4. Validation rule catalogue

| Code | Meaning | Blocking |
|---|---|---|
| `PAYLOAD_NOT_OBJECT`, `RECORD_ID_ENVELOPE_MISMATCH` | malformed/empty envelope | yes |
| `MISSING_REQUIRED_FIELD:<f>` | mandatory field absent/null/blank | yes |
| `INVALID_IDENTIFIER_FORMAT:<f>` | ids must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` | yes |
| `INVALID_FIELD_TYPE:<f>` | object/list/bool where text/flag expected | yes |
| `INVALID_ENUM_VALUE:<f>` | `feedback_type` (DS05=INTERVIEW, DS08=FEEDBACK_360), `visibility_scope`, `load_severity`, `ramp_up_urgency` | yes |
| `INVALID_DATE_FORMAT:<f>`, `INVALID_TIMESTAMP_FORMAT:<f>` | ISO-8601 required | yes |
| `INVALID_SCENARIO_TYPE` (incl. `MALFORMED`), `PROMOTION_CURRENT_EQUALS_TARGET`, `POC_DEADLINE_BEFORE_START` | scenario/cross-field | yes |
| `CURRENT_ROLE_JD_NOT_FOUND`, `POC_TARGET_ASSIGNMENT_NOT_FOUND` | promotion current role not in DS03; PoC target not a DS11/DS12 id | yes |
| `DUPLICATE_IDENTIFIER:<key>`, `DUPLICATE_RUBRIC_ID` | duplicate key in batch — **both copies held**, none silently preferred | yes |
| `MISSING_/NON_NUMERIC_/INVALID_WEEKLY_LEARNING_CAPACITY` | negative, non-numeric, boolean, >168 | yes |
| `INVALID_SCHEDULE_DATE`, `SCHEDULE_END_BEFORE_START`, `SCHEDULE_PERIOD_TOO_LONG` (>366 d), `INVALID_AVAILABLE_HOURS`, `APPROVED_LEAVE_HAS_NONZERO_CAPACITY` | schedule integrity | yes |
| `REVIEW_REQUIRED:IMPLAUSIBLE_WEEKLY_(AVAILABLE\|LEARNING)_HOURS` | >60 h/week | no (WARN) |
| `COMPETENCY_*`, `INVALID_COMPETENCY_LEVEL_OR_WEIGHT` | level 1–5, weight 0–1 | yes |
| `JD_*`, `COMPETENCY_STALE_JD_VERSION`, `COMPETENCY_JD_NOT_FOUND`, `TARGET_ROLE_JD_NOT_FOUND` | see §7 | yes |
| `RUBRIC_*`, `INVALID_RUBRIC_*` | see §7 | yes |
| `CONTRADICTORY_HR_FEEDBACK` | explicit contradiction marker (original rule, preserved) | yes (record only) |
| `REVIEW_REQUIRED:FEEDBACK_CONFLICT:<rule>` | cross-record conflict → human review | no (WARN) |
| `REVIEW_REQUIRED:MANDATORY_SOURCE_UNAVAILABLE:<feeds>` | a mandatory schedule feed is down (DS01 records) | no (WARN) |
| `EMPLOYEE_PROFILE_QUARANTINED` | entity-level isolation derived from profile content | yes |
| `PII_DETECTED_AND_MASKED:<types>` | PII masked | no (WARN) |
| `GATE_INTERNAL_ERROR:<ExceptionType>` | fail-closed | yes |

### Contradictory feedback (`feedback_conflicts.py`)
Deterministic rules over DS05/DS07/DS08, grouped per employee: `RATING_VS_TEXT` (rating ≥4 with a negative recommendation marker or ≤2 with a strongly positive one), `RATING_GAP` (different reviewer/source ratings ≥2.0 apart on the 0–5 scale), `COMPETENCY_GAP` (same competency ≥2.0 apart across reviewers), `RECOMMENDATION_CLASH` (strongly positive vs negative recommendation across reviewers). Ratings from the *same* reviewer role/source over time are not conflicts. Also `EXPLICIT_CONTRADICTION` (the original CONTRADICTION/DO_NOT_HIRE-vs-rating marker rule) so that conflicts whose record the gate quarantines still reach a human. Unresolvable conflicts are **flagged, never resolved**: records get `REVIEW_REQUIRED:*` (WARN), both reviewers' data is preserved unchanged, the employee is not rejected, and each conflict becomes an explicit `ReviewQueue` item (`logs/human_review_queue.jsonl`) with a stable `review_id`, `decision_required: true`, `allowed_decisions` (`ESCALATE_TO_HR`, `RECONCILED_NO_ACTION`, `CORRECTION_REQUESTED`), `auto_resolution: NONE`, and **source provenance** per record: `record_id`, `source_id`, `bronze_record_id`, `original_source_ref`, `payload_hash_sha256`, `author_role`, `rating` (never free text). Enqueueing is idempotent per (review_id, evidence fingerprint): reruns do not duplicate, and a decided item is re-opened only if the underlying records change. An ADMIN records the decision with `ReviewQueue.decide(identity, review_id, decision, rationale)` (`feedback_review` resource; rationale PII-redacted; decisions in `logs/human_review_decisions.jsonl`); a decision never edits or deletes evidence. `readiness.evaluate_employee_readiness(..., pending_review_employee_ids=queue.pending_employee_ids())` surfaces `HUMAN_REVIEW_PENDING:FEEDBACK_CONFLICT` as a flag (never as an automatic rejection). Test: every record the gate flags `CONTRADICTORY_HR_FEEDBACK` or `REVIEW_REQUIRED:FEEDBACK_CONFLICT` in the pipeline run is present in the queue. The original explicit-marker rule still quarantines that single record. Limitation: marker lists are a closed vocabulary (the explicit rule needs the exact `DO_NOT_HIRE` token); this is not semantic NLP, and a decision does not itself change any downstream data.

## 5. PII detection and sensitivity classification (`privacy.py`)

Detected: email, Indian mobile, PAN, Aadhaar (original) plus date of birth, personal address (labelled address, "residing at", street/locality pattern, labelled PIN), passport number, bank account number, IFSC. Context-cued identifiers run before bare-number patterns. Keyed fields (`email`, `phone`, `dob`, `address`, `passport`, `bank_account`, …) are masked by key even when the value has no recognisable shape. Masking is recursive over dicts, lists, nested lists and tuples; input payloads are never mutated; masking is irreversible (`[REDACTED_<TYPE>]`).
Legitimate competency text (skills, ratings, role names) is preserved. Person names are **not** masked generically; the one targeted rule (justified by the synthetic data, where documents name the employee, e.g. "Resume - &lt;name&gt;", "Peers trust &lt;first name&gt; on service code") masks the **record owner's own name** (full name and each part of ≥3 letters, taken from the DS01 profile via the batch context) in free text of that employee's records as `[REDACTED_NAME]` (case-sensitive, whole-word, so lower-case words such as "malformed" are untouched). The structured `display_name` field is not rewritten — it is protected by classification and RBAC. Spaced/hyphenated Indian mobile numbers are masked only with a cue (`+91`, "mobile", "call", …) so salary/ID ranges ("60000 80000") are not.

| Class | Examples | Handling policy (`HANDLING_POLICY`; retention periods live in `schemas/governance_policy.json`) |
|---|---|---|
| `PUBLIC_INTERNAL` | JD, modules, rubrics | patterns scrubbed; values may be logged; all roles |
| `EMPLOYEE_PERSONAL` | display_name, contact, DOB, address, hire_date | scrubbed; **never logged**; employee (own), manager, admin |
| `CONFIDENTIAL_HR` | ratings, skills, schedule/leave, manager_id | scrubbed; never logged; manager/L&D/admin |
| `HIGHLY_RESTRICTED` | interview notes, appraisal/promotion data | scrubbed; never logged; manager (own team) and admin only |

Honest limitations: detection is regex/key based, not NER/DLP. Not detected: obfuscated values ("nine eight seven six…", "name [at] domain"), unusual address formats, **other people's names** (mentors, tech leads, peers named in someone else's record), non-Indian identifiers, and un-cued number formats. No claim of complete PII removal is made. Masking the owner's name is a data-minimisation measure for free text, not anonymisation.

## 6. RBAC (operational)

Authorisation is enforced where data is read: `SecureDataAccessService` (`secure_access.py`) wraps the stores, authorises **before** touching data, derives manager→team (`employees.manager_id`) and SME→assessment (DS17 `sme_id`, plus optional explicit assignments) from trusted Silver data (never from caller-supplied lists), denies by default, and audits every grant/denial with hashed references. Denial messages contain no data. `authorize()` in `access_control.py` remains the policy primitive.

**Read boundary (bypass review).** Entry points inspected: Silver `get_dataframe` / `query_table` / `get_employee_bundle` (unguarded public reads), OLAP `query_df` (arbitrary SQL), `get_point_in_time_snapshots`, `get_fairness_parity_by_shift`, vector `search` (unscoped search returned every employee's documents), OLTP `get_plan_details`; plus Member 2's `demo_member2.py` (now migrated to the secured service). `read_boundary.enforce_read_boundary(...)` seals those public read methods on the store *instances*: outside `trusted_access()` they raise `DirectAccessDenied` and write a `DIRECT_READ_BLOCKED` audit event (store and method only). Trusted paths are the secure service, the recovery/lifecycle services and the ingestion build methods (`build_from_silver`, `build_index_from_silver`), so ingestion and storage writing are unaffected.
**Composition root.** `src.data_governance.composition.build_secured_application(project_root, gate=None)` is the sanctioned way to assemble the running system: it builds `Member2IngestionPipeline(root, enforce_read_boundary=True)`, wires `SecureDataAccessService.from_pipeline(...)` over Silver, OLAP, vector and OLTP, and raises `RuntimeError` if `read_boundary.is_sealed` is false for any store. `demo_member2`, `demo_member3` and `demo_member3_governance` all use it, so the normal demo/application path cannot run unsealed. `Member2IngestionPipeline(root)` on its own stays unsealed by default as a library/test seam (existing Member 2 tests read stores directly); constructing a `SecureDataAccessService` also seals the stores it wraps.
Sanctioned read methods: `get_profile`, `list_profiles` (row-level filtered; LD partners get the minimised view), `get_learning_context`, `get_reconciliations` (governed like the learning plan), `get_interview_notes`, `get_promotion_data`, `get_schedule`, `get_assigned_assessment`, `get_competency_catalogue`, `get_rubric_templates`, `get_point_in_time_snapshots` (row-level filtering per employee), `get_cohort_fairness` (aggregates; LD_PARTNER/ADMIN), `search_documents` (employee-scoped needs learning-plan access to that employee; unscoped returns catalogue documents only), `get_plan` (authorised against the plan's own employee; no existence oracle). Unknown roles/identities are denied by default; managers only see their own team (derived from Silver `manager_id`), SME reviewers only assigned assessments. Raw `query_df` is deliberately not exposed. `tests/test_member3_read_boundary.py` also contains an architectural test that fails if any new `src/` module (other than the store internals, `secure_access.py`, `recovery.py` and the governance demo that demonstrates the block) reads a store directly.

**Document-source policy (review fix).** Employee-scoped documents reachable through `search_documents` and `get_reconciliations` follow `DOCUMENT_SOURCE_ROLES`: resumes (DS02) are personal data (employee, manager, admin - not L&D partners); mentor assessments (DS10) and meeting notes (DS26, e.g. promotion-readiness syncs) are promotion-committee input (manager, admin only, like `promotion_data`). Withheld rows are audited as `ROWS_WITHHELD_BY_SOURCE_POLICY`; the governance checkpoint probes it for every live employee. `authorize_derived_read` applies the learning-plan rule to derived data (Member 4 features) and names the derived fields a caller may not receive; `get_plan_history` is governed like `get_plan`.
Limits: the seal is an in-process guard on store *instances*. It does **not** stop a process that opens the Parquet/DuckDB/SQLite/Chroma files directly, or constructs a fresh un-sealed store object or an un-composed `Member2IngestionPipeline`. Production still needs OS/database permissions, row-level security, encryption at rest and a real identity provider (the `Identity` object is trusted as given).

| Resource | EMPLOYEE | MANAGER | LD_PARTNER | SME_REVIEWER | ADMIN |
|---|---|---|---|---|---|
| own_profile / own_learning_plan / own_schedule | own only | – | – | – | ✔ |
| team_profile / team_learning_plan | – | own team | ✔ (minimised view: no name, manager, hire date) | – | ✔ |
| team_schedule (calendar/leave/shift) | – | own team | – | – | ✔ |
| interview_notes | – | own team, only rows whose source `visibility_scope` is `MANAGER_AND_LND` (HR_RESTRICTED rows are never shown to line managers) | – | – | ✔ (all rows) |
| promotion_data | – | own team | – | – | ✔ |
| assigned_assessment | – | – | – | assigned employees only | ✔ |
| competency_catalogue / rubric_templates | – | – | ✔ | ✔ | ✔ |
| analytics_aggregate (cohort stats) | – | – | ✔ | – | ✔ |
| audit_metadata, quarantine_recovery, feedback_review, data_retention, employee_erasure | – | – | – | – | ✔ |

Unknown role, blank/missing identity, malformed requests, cross-employee requests and any unlisted resource → denied. Quarantined employees have no Silver rows, so even authorised roles receive nothing.
**Prototype limitation:** there is no identity provider in this repository. `Identity(role, actor_id)` is the seam an authentication layer must fill from a verified token; the service trusts it as given. No production authentication is claimed. ADMIN is deliberately broad (documented, audited); production should add break-glass approval.

## 7. JD and rubric version validation (`versioning.py`)

* **JD registry** is built from the DS03 feed (the repository's authoritative JD catalogue). A reference `(jd_id, jd_version)` is valid only if registered, in force, not superseded and not future-effective, relative to `as_of` (default: today). Codes: `JD_VERSION_MISSING`, `JD_NOT_FOUND`, `JD_VERSION_UNKNOWN`, `JD_VERSION_SUPERSEDED` (inactive with a later version, `superseded_by`, or past `effective_to`), `JD_VERSION_INACTIVE`, `JD_VERSION_NOT_YET_EFFECTIVE`, `JD_DUPLICATE_ACTIVE_VERSION` (applied to the DS03 records and to references), `JD_INVALID_ACTIVE_VERSION`, `INVALID_JD_VERSION_FORMAT`, `INVALID_JD_EFFECTIVE_DATE`, `INVALID_JD_EFFECTIVE_RANGE`. Applied to DS03 (self-consistency), DS04 competency records (legacy `COMPETENCY_STALE_JD_VERSION`/`COMPETENCY_JD_NOT_FOUND` retained) and DS01 ONBOARDING/PROMOTION journeys (`source_version` = target JD version). **Behaviour change vs the original gate:** a malformed `effective_from` on an *inactive* DS03 record is now quarantined too (previously only active JDs were checked), because `effective_from` is mandatory and drives supersession ordering.
* **Rubric registry** = approved metadata in `schemas/rubric_registry.json` (id, version, module, `status`, effective dates, `superseded_by`, permitted reviewer roles). A non-empty `rubric_version` is not proof: `RUBRIC_NOT_REGISTERED`, `RUBRIC_VERSION_NOT_APPROVED`, `RUBRIC_NOT_APPROVED` (DRAFT etc.), `RUBRIC_VERSION_SUPERSEDED`, `RUBRIC_NOT_YET_EFFECTIVE`, `RUBRIC_VERSION_EXPIRED`, `RUBRIC_EFFECTIVE_DATE_INVALID`, `RUBRIC_MODULE_MISMATCH`, `RUBRIC_REVIEWER_REQUIREMENT_MISSING`, `RUBRIC_REVIEWER_ROLE_NOT_PERMITTED`. Structural checks (criteria/weights sum to 1, threshold 0–100, module exists in DS13, duplicates) remain. The pipeline always supplies the registry and marks it required: if the registry file is absent DS15 records fail closed with `RUBRIC_REGISTRY_UNAVAILABLE`. Without a registry in the gate context (unit use) only structural checks run — the existing DS15 contract is preserved.
* The registry contents here are prototype metadata mirroring DS15; in production they must come from an L&D/SME approval system.
* **DS17 rubric traceability (investigated).** DS17 carries `assessment_id, employee_id, module_id, pre_score, post_score, passed, sme_id, assessed_at` — no rubric id or version. DS15 holds only the current version per module (event date 2026-10-01), and no other source records which rubric version applied historically, so a historical link **cannot be established from data**. What *can* be done honestly: `RubricRegistry.resolve_for_assessment(module_id, assessed_at)` infers a link only when exactly one APPROVED registry entry for that module is in force on the assessment date (`LINKED_INFERRED_UNIQUE`, flagged `inferred: true`); otherwise it reports `NO_RUBRIC_IN_FORCE_AT_ASSESSMENT_DATE`, `AMBIGUOUS_MULTIPLE_RUBRICS_IN_FORCE`, `NO_RUBRIC_FOR_MODULE` or `INVALID_ASSESSMENT_DATE`. Nothing is written back into DS17/Silver. The pipeline adds `rubric_traceability` to the run summary and a `RUBRIC_TRACEABILITY_ASSESSED` audit event; for the synthetic data both assessments (October/November 2025) predate every registered rubric (effective 2026-10-01), so 0/2 are traceable — reported as such, not fabricated. Closing the gap needs the assessment source to record `rubric_id`/`rubric_version`, or a versioned rubric history.

## 8. Source completeness rules (`source_completeness.py`)

Expectations (cadence, `required`, `max_age_days`, fallback) are registered in code (`DEFAULT_SOURCE_EXPECTATIONS`) and may be overridden by `schemas/source_expectations.json`. Freshness uses the newest `event_timestamp` in the feed vs `as_of`.

| Feed | Class | Cadence | Max age (d) | If unavailable |
|---|---|---|---|---|
| DS01 profile | mandatory | BATCH | 45 | BLOCKED |
| DS03 JD | mandatory | BATCH | 400 | BLOCKED |
| DS04 competency | mandatory | BATCH | 400 | BLOCKED |
| DS13 learning catalogue | mandatory | BATCH | 200 | BLOCKED |
| DS14 module prerequisites | mandatory | BATCH | 200 | BLOCKED (without prerequisites a plan order cannot be proven) |
| DS15 rubric catalogue | mandatory | BATCH | 200 | BLOCKED |
| DS18 HRMS leave, DS19 shift | mandatory | EVENT/BATCH | 45 | BLOCKED; never read as zero leave / unrestricted shift |
| DS20 calendar | mandatory | ON_DEMAND | 45 | BLOCKED |
| DS21 sprint/release, DS22 PoC milestones, DS23 schedule changes | optional | EVENT_DRIVEN | 90 | DEGRADED; plans flagged workload-unaware |
| DS05, DS07, DS16 | optional | ON_DEMAND/BATCH | 730/400/400 | DEGRADED; no evidence assumed |

Statuses: `PRESENT`, `NOT_REGISTERED`, `INGESTION_FAILED` (DLQ'd), `EMPTY`, `STALE`. Overall: **BLOCKED** (mandatory feed missing/failed/empty — `downstream_ready=false`), **DEGRADED** (stale mandatory or any optional issue — usable but flagged), **READY**. The pipeline logs one audit event per feed plus a summary, passes the report into the gate context (DS01 profiles get `REVIEW_REQUIRED:MANDATORY_SOURCE_UNAVAILABLE:…` when a mandatory schedule feed is down), and returns it in the run summary (`source_completeness`). Downstream calls `assert_downstream_ready(report)` / `evaluate_employee_readiness(...)`.
Schedule semantics (`schedule_rules.classify_schedule_state`): `AVAILABLE`, `VALID_ZERO_AVAILABILITY` (explicit 0.0, e.g. leave), `FEED_MISSING`, `FEED_FAILED`, `FEED_EMPTY`, `NO_RECORD_FOR_EMPLOYEE`, `INVALID_RECORD` — only the first two are usable; the rest return `weekly_available_hours=None` (neither 0 nor unlimited).

## 9. Quarantine and recovery

Quarantine entries (Member 2 `QuarantineStore`) hold violation codes, run/source/dataset ids, gate version and a Bronze pointer — never the payload. `QuarantineRecoveryService.reprocess(...)`:
1. Authorise (`quarantine_recovery` = ADMIN only; denial audited).
2. Validate the request (non-empty corrections, no `record_id`/`employee_id` edits, justification required, item must be an *open* quarantine entry, run must be the current Silver snapshot).
3. Reprocess from the **original immutable Bronze record** with the correction overlaid (earlier successful corrections of the same run are replayed).
4. Revalidate the **whole batch** through the same gate and context builder (so dependants of a corrected profile are re-evaluated; nothing bypasses the gate).
5. If the target still fails → remains quarantined (`RECOVERY_REJECTED`, Silver untouched). Otherwise load Silver (`<run>-RCV<n>` lineage), write `quarantine_resolutions.jsonl`, append to the restricted `storage/recovery/corrections.jsonl` (field names, hashes, corrected values — restricted store only) and emit `RECORD_RECOVERED` audit events linking original violation codes → correction id → recovery run.
`quarantine_summary()` reports total / open / resolved / open-by-source. OLAP/vector rebuild after a recovery is a `post_load_hook` for the orchestrator (Member 1/2).

### Retention and erasure (`lifecycle.py`) — DPDP storage limitation / data-principal erasure, prototype
`DataLifecycleService` (ADMIN only; `data_retention`, `employee_erasure` resources; denials audited; **dry-run is the default**).
* `apply_retention(identity, now=, dry_run=True, protected_run_ids=())` — periods from `schemas/governance_policy.json` (`QUARANTINE_METADATA` 180 d, `AUDIT_AND_REVIEW_LOGS` 365 d, `RECOVERY_CORRECTIONS` 180 d, `BRONZE_RAW` 730 d; defaults fill missing keys). Expires quarantine entries, audit/review/decision logs, restricted recovery corrections and Bronze run partitions (manifest rewritten; protected runs, e.g. the current Silver snapshot, are skipped and counted). The report and the `RETENTION_RUN` audit event carry counts only. Periods are prototype defaults needing HR/legal sign-off; there is no scheduler — an orchestrator must call it. Review fix: `FEATURE_STORE_SNAPSHOTS` (730 d) expires Member 4 offline snapshots (row, pointer, Parquet file).
* `erase_employee(identity, employee_id, justification, dry_run=True)` — removes the employee from Silver (all tables incl. lineage), OLAP (any table with `employee_id`), OLTP (plans, items, criteria, diffs, schedule events), the vector index and Bronze (payload tombstoned, envelope kept, payload hash overwritten, CSV copy rows dropped); in quarantine, review, audit, DLQ and ingestion-audit files the id is replaced by a deterministic one-way reference (`ERASED-ref:…`), so quarantine and audit **counts remain auditable**; raw recovery-correction values are dropped. The dry-run returns the same per-store counts without changing anything. Evidence: `EMPLOYEE_ERASURE_DRY_RUN` / `EMPLOYEE_ERASED` audit events (counts, hashed reference, PII-redacted justification) and `storage/governance/erasure_ledger.jsonl` (hashed references only). Review fix: erasure also covers Member 4's feature store (offline snapshots + pointers, per-snapshot Parquet files, online vectors) and pseudonymises `logs/member4_feature_pipeline.jsonl` and `logs/pipeline_flow_report.json`; OLTP erasure includes `plan_version_snapshots`.
* Erasure sticks: the ingestion pipeline reads the ledger and suppresses that employee's records before Bronze on later runs (`ERASED_SUBJECT_RECORDS_SUPPRESSED`, counts only), so source feeds that still contain the employee do not silently re-create the data.
* Limits (honest): upstream source systems and backups are out of scope; deleted rows are not physically reclaimed (no DuckDB/SQLite VACUUM, Chroma/parquet compaction), so remnants may persist in file free space; the employee's name or id appearing inside *other* employees' free text is not found; the erased person's data can no longer be reproduced for audit by design.

## 10. DPDP-aligned governance mapping

Prototype controls ≠ legal compliance; no certification is claimed.

| Principle / control | Assignment requirement | Implementation (type) | Evidence | Remaining limitation |
|---|---|---|---|---|
| Purpose limitation | HR data only for L&D planning | Per-resource RBAC and handling policy (implemented); purpose statement (policy) | `test_member3_rbac_integration.py` | No purpose-binding at query time |
| Data minimisation | Mask unnecessary identifiers | Scrubbing before Silver/vector; L&D minimised profile view (implemented) | `test_member3_privacy.py`, pipeline integration | Pattern-based detection only |
| Access control & role restriction | RBAC | `SecureDataAccessService` (implemented) | 24 RBAC integration tests | Prototype identity |
| Sensitive HR data | Interview/promotion protection | `HIGHLY_RESTRICTED` class; manager-own-team + admin only (implemented) | RBAC tests | No encryption at rest in prototype |
| Retention & deletion / erasure | Storage limitation, data-principal erasure | `DataLifecycleService.apply_retention` + `erase_employee`, dry-run first, ADMIN-only, ledger + pipeline suppression (**implemented prototype**); Bronze/Silver periods in `schemas/governance_policy.json` | `tests/test_member3_lifecycle.py` (12) | No scheduler, legal hold, backups/upstream or physical reclamation; periods need legal sign-off |
| Auditability | Traceable decisions | `audit.py`, gate audit, access audit, recovery audit (implemented) | privacy/RBAC/recovery tests | Logs are local files, not tamper-evident |
| Data provenance | Source lineage | Bronze envelope + `record_lineage`, quarantine pointers (implemented) | pipeline integration | – |
| Quarantine retention | Limit rejected-data exposure | Metadata-only quarantine + retention purge (implemented; erasure pseudonymises ids, keeps counts) | lifecycle tests | – |
| Incident / exposure handling | Breach response | **Documented procedure**: freeze access (revoke role), preserve audit, quantify via `ACCESS_*`/gate audit by hashed refs, notify DPO and affected employees per organisational policy, rotate and re-scrub | – | Not automated; DPDP breach-notification timelines must be confirmed by legal |
| Consent / data-principal rights | – | Out of scope for the prototype (policy only) | – | Not implemented |

## 11. Audit event structure

Gate events (`logs/member3_quality_gate.jsonl`, backward-compatible superset): `timestamp, gate_version, ruleset_version, schema_version, metrics_version, event_type (RECORD_VALIDATED|RECORD_REPROCESSED), run_id, bronze_record_id, record_id, employee_id, employee_ref, source_id, dataset_version, ingestion_run_id, payload_hash_sha256, status, violations, violation_codes, quarantine_decision, processing_outcome (ACCEPTED|ACCEPTED_WITH_REVIEW_FLAGS|REJECTED_TO_QUARANTINE), pii_masked_fields` — no payload values.
Governance events (`GovernanceAuditLogger`: access, recovery, retention): `audit_schema_version, event_id, event_fingerprint, timestamp, component, event_type, run_id, dataset_version, source_id, record_ref, status, violation_codes, details`. `details` is sanitised (PII masked, free-text HR keys omitted); identifiers in access events are hashed (`ref:<sha256[:16]>`). `event_fingerprint` is timestamp-independent so identical decisions are reproducible; `event_id` is unique. Event types: `ACCESS_GRANTED/DENIED` (incl. row-filtered list reads with `rows_returned/rows_withheld`), `DIRECT_READ_BLOCKED`, `RECOVERY_ACCESS_GRANTED/DENIED`, `RECOVERY_REJECTED`, `RECORD_RECOVERED`, `QUARANTINE_RETENTION_RUN`, `LIFECYCLE_ACCESS_GRANTED/DENIED`, `RETENTION_RUN`, `EMPLOYEE_ERASURE_DRY_RUN`, `EMPLOYEE_ERASED`. Pipeline audit adds `SOURCE_FEED_ASSESSED`, `SOURCE_COMPLETENESS_SUMMARY`, `HUMAN_REVIEW_QUEUED`, `RUBRIC_TRACEABILITY_ASSESSED`, `ERASED_SUBJECT_RECORDS_SUPPRESSED`.

## 12. Integration contracts

* **Member 2** — `Member3QualityGate.validate_and_scrub(record, context) -> ValidationDecision` (unchanged signature). `Member2IngestionPipeline(root, enforce_read_boundary=False)` (new optional arg; applications use `src.data_governance.composition.build_secured_application`, which sets it to True, see §6) and `.run(..., as_of=None)` (new optional arg) build the context via `build_validation_context`, return `source_completeness`, `human_review_items_count` and `rubric_traceability` in the summary, skip records of employees in the erasure ledger, and expose `build_validation_context(records, source_completeness=None, as_of=None)` for recovery. Context keys (all optional): `active_jd_versions` (legacy), `jd_registry`, `module_ids`, `module_catalogue_available`, `rubric_id_counts`, `rubric_registry`, `rubric_registry_required`, `duplicate_identifiers`, `feedback_conflicts`, `employee_names` (owner-name masking only; never logged), `quarantined_employee_ids`, `source_completeness`, `enforce_silver_contract`, `as_of`, `recovery_attempt`.
* **Member 4** — only `PASS`/`WARN` scrubbed records reach Silver (`readiness.is_feature_eligible`); Silver rows carry `validation_status`, lineage and source provenance; quarantined records cannot reach the feature store. `WARN` rows with `REVIEW_REQUIRED:*` should be treated as flagged inputs.
* **Member 1** — stable interfaces: gate, `build_validation_context`, `evaluate_source_completeness` / `assert_downstream_ready`, `SecureDataAccessService`, `GovernanceAuditLogger` event envelope. Orchestration stays with Member 1.
* **Member 5** — before generating plans/recalculating schedules call `evaluate_employee_readiness(...)` / `assert_employee_ready(...)`; it returns `NOT_READY` for quarantined profiles, blocked mandatory feeds, or unusable schedule state (missing ≠ zero). No planning logic lives in Member 3.

## 13. Test execution results

Environment: Python 3.14.7, pytest 9.2.0, pandas 3.1.2, duckdb 2.0.1, chromadb 1.5.9, pyarrow 26.0.1.
`python -m pytest -q` (whole team suite after the review fixes) → see `evidence/pipeline/pytest_results.txt`. Historical Member 3 record: **266 passed, 1 warning** (chromadb deprecation) in ~131 s, verified both in a clean virtualenv built from `requirements.txt` (pandas 2.3.3) and in the system environment (pandas 3.1.2) (see `evidence/member3/pytest_results.txt`, `collected_tests.txt`). Baseline before any Member 3 work: 40 passed; after the first completion pass: 213 passed; the hardening pass added 50 tests (263); the final pass added 3 (read-boundary composition root and row-scoped listing). One of my own earlier tests (`test_pii_documents_are_scrubbed_and_loaded_not_rejected`) had its expected masked-field set widened to include `$.title` because the new owner-name rule now masks the name in that title; no assertion from the original 40 tests was touched. The architectural guard test no longer allow-lists `demo_member2.py` (stricter).
Targeted runs: `python -m pytest tests/test_member3_*.py -q`; Member 2 integration: `python -m pytest tests/test_member2_pipeline.py tests/test_dlq_privacy.py -q`.

## 14. Sample execution outputs

Produced by `python -m src.data_governance.demo_member3_governance` (real pipeline/gate in a scratch workspace; full output in `evidence/member3/governance_demo_output.txt`):

* **Valid record** — `REC-DS01-EMP101` → `PASS`, `violations: []`, `processing_outcome: ACCEPTED`.
* **Malformed record quarantined** — `REC-DS01-EMP104` → `QUARANTINE`, `["MISSING_WEEKLY_LEARNING_CAPACITY","MISSING_SOURCE_VERSION","EMPLOYEE_PROFILE_QUARANTINED"]` (since the review fixes; the evidence file predates them); the quarantine entry holds ids, codes and a Bronze pointer only.
* **PII scrubbed** — `Contact: [REDACTED_PHONE], [REDACTED_EMAIL], Aadhaar [REDACTED_AADHAAR], PAN [REDACTED_PAN]. Incomplete skill list.` (status `WARN`).
* **Outdated JD / unapproved rubric** — DS04 `MAT-001` → `COMPETENCY_STALE_JD_VERSION, JD_VERSION_UNKNOWN`; DS15 `REC-RUB-GIT-101` → `RUBRIC_VERSION_NOT_APPROVED`.
* **Missing mandatory feed** — DS20 removed → `overall_status: BLOCKED`, `downstream_ready: false`, DS20 `INGESTION_FAILED`.
* **Unauthorized access** — employee reading another's interview notes → `Access denied (NOT_AUTHORIZED_FOR_RESOURCE_OR_SUBJECT)`; audit stores hashed refs only.
* **Recovery** — admin corrects EMP104's profile: quarantine 5 open → 2 open (DS05 contradiction and DS20 missing hours remain held); `RECORD_RECOVERED` audit events list the original violation codes.
* **Erasure / retention / boundary** (`governance_demo_output.txt` §8–10) — erasure dry-run then applied for one employee (per-store counts, hashed reference only); retention dry-run with policy periods; a direct `silver.query_table`, `olap.query_df`, `vector.search` or `oltp.get_plan_details` call is blocked on the pipeline built by the composition root.

## 15. Known limitations and production-readiness considerations

* Identity is a prototype seam; no authentication, session or token verification exists. The read boundary (§6) is an in-process guard on store instances, enforced by the composition root used by all demos: code that builds its own un-sealed store objects or pipeline, or opens the Parquet/DuckDB/SQLite/Chroma files directly, bypasses it, and OLAP `query_df` remains available to trusted code. Production needs enforcement at the real API/database layer (row-level security), a verified identity provider and encryption at rest.
* PII detection is pattern/key based; see §5 (other people's names, obfuscation and un-cued number formats are not detected). Raw PII persists in Bronze by design (restricted, immutable) until retention expiry or erasure.
* Retention/erasure are implemented as an ADMIN-invoked, dry-run-first prototype (§9) with no scheduler, no legal hold, no backup/upstream coverage and no physical space reclamation; periods are unapproved defaults. Consent management and other data-principal rights are not implemented.
* Contradiction detection is deterministic marker/rating based, not semantic; review decisions are recorded but do not themselves alter downstream data.
* Rubric/JD approval metadata is prototype data. DS17 cannot be linked to rubric versions from data (§7): only an explicitly labelled inference is offered, and for the synthetic data 0/2 assessments are traceable.
* Silver loaders (Member 2) index keys directly; Member 3 guards the keys listed in §3 (verified against `silver_store.py` at the time of writing). New keys added to the loaders must be added to `SILVER_REQUIRED_EXTRA`.
* Freshness thresholds are prototype defaults and need business sign-off; staleness uses `event_timestamp`, not ingestion time.
* Recovery refreshes Silver only; rebuilding OLAP/vector after recovery is an orchestration step (`post_load_hook`). Only the current Silver snapshot run can be recovered.
* Audit logs are append-only local JSONL, not tamper-evident.

## Addendum: feature-pipeline read surface (added for Member 4)

`SecureDataAccessService` gained `get_feedback_360`, `get_delivery_history`, `get_unstructured_documents`,
`get_lineage_ids` (resource `feature_inputs`) and `get_learning_modules` (resource `competency_catalogue`), each
authorise-then-read and audited like the existing methods. A new machine role `FEATURE_PIPELINE` holds
`feature_inputs`, the employee-scoped read resources, and the catalogue; it has no audit-metadata, quarantine-recovery,
retention or erasure rights. `ADMIN` also holds `feature_inputs`. Tests: `tests/test_member3_feature_inputs_rbac.py`.
Open policy question: `FEATURE_PIPELINE` receives `HR_RESTRICTED` interview rows (it only emits aggregate features).

## Addendum: planning read surface (added for Member 5)

`SecureDataAccessService` gained `get_reviewer_directory` (resource `rubric_templates`) and `get_planning_context` (resources `own_learning_plan` / `team_learning_plan`; returns `employee_id`, `manager_id`, `shift_pattern` and schedule `signals`, or `{}` when the employee has no validated profile). Both authorise-then-read and are audited like the other methods. Nothing else in Member 3 changed. See [member5_integration.md](member5_integration.md).

