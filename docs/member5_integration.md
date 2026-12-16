# Member 5 integration: learning plans, evaluation criteria and schedule recalculation

## Data flow

```
Ingestion (M2) -> Silver â”€â”€â–º SecureDataAccessService (M3, RBAC, audited)
                                   â”‚  get_profile / get_learning_context / get_competency_catalogue
                                   â”‚  get_learning_modules / get_rubric_templates / get_reviewer_directory
                                   â”‚  get_planning_context
                                   â–¼
                        SilverPlanningAdapter  â”€â”€â–º  FeatureRecord + CleanBundle (+ pending events)
                                   â–¼
                        build_draft_plan / schedule engine (src/plan_engine/learning_plan, src/plan_engine/scheduling)
                                   â–¼
        PlanStateStore (engine ledger)  â”€â”€mirrorâ”€â”€â–º  OperationalSink â”€â”€â–º M2 OLTP (system of record)
```

`LearningPlanService` (`src/plan_engine/integration/service.py`) orchestrates this. Run as `Identity("LD_PARTNER", "LD-PLAN-ENGINE")`.
Task 5 reads only through the M3 service; `tests/test_architecture_segregation.py` and the M3 read-boundary tests still pass.

## Human-in-the-loop
- Plans are created as drafts (`DRAFT_PENDING_APPROVAL` in M2). `submit_for_review` then `activate_plan` need a named human.
- A schedule event produces a revision in `pending_review` (or `infeasible`, which cannot be approved). M2 is changed
  (dates, version, diff, event `APPLIED`) only by `approve_revision`.
- Event latency target (5 s or less): measured per event in `EventOutcome.latency_ms`.

## Mappings to Member 2
| Task 5 | M2 |
|---|---|
| draft, under_review | `DRAFT_PENDING_APPROVAL` |
| approved, active | `APPROVED_ACTIVE` |
| superseded | `PAUSED` |
| module pending / in_progress / completed (unscheduled) | `NOT_STARTED` / `IN_PROGRESS` / `PASSED` (`DEFERRED`) |
| event accepted, awaiting approval / deferred / stale | `RECEIVED` |
| event invalid | `REJECTED` |
| revision approved | `APPLIED` via `save_recalculated_timeline` |

- `plan_item_id` = `{plan_id}-M{order:02d}`; evaluation criteria id = `EVAL-{plan_item_id}`.
- On timeline diffs, M2's version columns carry the engine's `schedule_version`.
- `weekly_bandwidth_hours` in M2 stays the baseline; temporary changes are on the event row (`old/new_weekly_hours`).
- Open-ended events use `9999-12-31` as `effective_end_date` (NOT NULL in M2).
- Duplicates, conflicts and technical failures are not mirrored (M2 `save_schedule_event` is `INSERT OR REPLACE`).
- The engine keeps its own ledger (`src/plan_engine/scheduling/state_store.py`, persisted at `storage/plan_engine/plan_state.db`) because the M3 boundary seals M2 reads and the engine
  needs idempotency, stale-event detection and pending revisions.

## Package layout and flow stages
All Task 5 code is in `src/plan_engine/` (`common`, `learning_plan`, `scheduling`, `integration`, `stage.py`). It reads other
members only through `secure_access`, `composition`, `GovernedFeatureAccess` and one M2 exception class; the architecture test enforces this.
`src/plan_engine/stage.py` holds pure stage functions; `src/run_pipeline.py` wraps them as two stages:
- `plan_generation`: a draft plan for every governance-cleared, feature-materialised employee. Quarantined employees (EMP104)
  get `NO_VALIDATED_PROFILE`; the stage fails if a cleared employee has no plan or a plan took longer than 30 s.
- `schedule_event_listener`: DS23 events go to the engine. Events for an employee whose plan nobody has approved are held
  (`awaiting_plan_approval`), because the processor would otherwise record a permanent `deferred`. Each delivered event is checked
  against the 5 s target. A revision stays `pending_review` until a human approves it.

## M2 versioning
- M2 plan version equals the engine `schedule_version`; an approved revision becomes plan version 2 with one timeline diff.
- Plans carry `feature_id`, `feature_version`, `rule_version`, `lineage_id` and `created_by` (the planner identity).
- The sink treats `ScheduleEventConflict` (same event id, different payload) as a non-mirrored conflict.

## Assumptions
- Features come from M4 (`GovernedFeatureAccess.get_features_as_of`); no feature means `NO_FEATURES_AT_AS_OF` and no plan.
- Skill gaps, priorities, unverified skills, prerequisite order and baseline weekly hours are taken from the M4 record as is.
  Skills M4 cannot verify become `UNVERIFIED_SKILL_REVIEW_REQUIRED:<skill>` warnings, not guessed levels.
- Reviewers: reporting manager from DS01 `manager_id` (`REPORTING_MANAGER`); DS16 rows give the reviewer role through
  `reviewer_role` (`SME_ASSESSOR` or `POC_LEAD`, default `SME_ASSESSOR`). DS16 `POC-01` (HARIPRIYA GALLA) is the `POC_LEAD`
  for rubrics that need one, such as MOD-PY-301 and MOD-LANG-302.
- POC reviewer fallback: if a rubric needs a `POC_LEAD` and no eligible one exists, the plan is still generated with
  `reviewer_id` null and the warning `NO_AUTHORISED_REVIEWER:<module_id>`. No reviewer is invented, and the warning does not
  block generation or scheduling. A human must assign a POC lead before the plan is approved. The warning is no longer
  raised for MOD-PY-301 and MOD-LANG-302 while the DS16 `POC_LEAD` row is present. `POC-01` is a placeholder record:
  specialty and department are to be confirmed.
- Stale drafts: plan IDs are deterministic and `create_draft_plan` returns the stored plan for an existing `plan_id` and
  version. Reviewer changes therefore do not reach drafts that were already stored. The draft reset is a manual step that
  needs a backup first (see `docs/REPRODUCIBILITY.md`). Code-level draft refresh is not implemented.
- Availability: M3 `get_planning_context` supplies schedule signals. DS23 live events (and any signal newer than `as_of`) are
  pending events; the rest become leave windows or capacity overrides.

## Additive M3 methods (`secure_access.py`)
`get_reviewer_directory` and `get_planning_context`, guarded as learning-plan resources (`rubric_templates`, `own_learning_plan` / `team_learning_plan`).
Nothing else in M3 changed.

## Run
```
python -m src.run_pipeline                      # whole flow incl. plans, event listener, observability
python -m scripts.demo_task5_integrated         # real flow + human approvals, writes data/outputs/task5_integrated
python -m src.plan_engine.demo_task5            # standalone engine on mock fixtures, writes data/outputs/task5
python -m pytest -q
```
