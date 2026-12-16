# Member 5 integration: learning plans, evaluation criteria and schedule recalculation

## Data flow

```
Ingestion (M2) -> Silver ──► SecureDataAccessService (M3, RBAC, audited)
                                   │  get_profile / get_learning_context / get_competency_catalogue
                                   │  get_learning_modules / get_rubric_templates / get_reviewer_directory
                                   │  get_planning_context
                                   ▼
                        SilverPlanningAdapter  ──►  FeatureRecord + CleanBundle (+ pending events)
                                   ▼
                        build_draft_plan / schedule engine (src/learning_plan, src/scheduling)
                                   ▼
        PlanStateStore (engine ledger)  ──mirror──►  OperationalSink ──► M2 OLTP (system of record)
```

`LearningPlanService` (`src/integration/service.py`) orchestrates this. Run as `Identity("LD_PARTNER", "LD-PLAN-ENGINE")`.
Task 5 reads only through the M3 service; the architectural test in `tests/test_member3_read_boundary.py` still passes.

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
- The engine keeps its own ledger (`src/scheduling/state_store.py`) because the M3 boundary seals M2 reads and the engine
  needs idempotency, stale-event detection and pending revisions.

## Interim assumptions (no M4 feature store or M1 orchestrator exists yet)
- A1 A skill listed in `existing_skills_json` has an unknown level (null); a required skill not listed is level 0 (verified gap).
- A2 Required level is the DS04 row for the target JD, else 3.
- A3 A module's target level is the highest DS04 level for its skill, else 3.
- A4 Priority: critical if DS12 urgency is CRITICAL, high if DS04 weight is at least 0.35, else normal.
- A5 Reviewers: reporting manager from DS01 `manager_id` (role `REPORTING_MANAGER`); SMEs from DS16 (`SME_ASSESSOR`, skills
  parsed from `specialty_domain`). There is no `POC_LEAD` directory, so those modules carry a `NO_AUTHORISED_REVIEWER` warning.
- Availability: baseline = profile `weekly_learning_hours`; schedule signals at or before `as_of` are applied, newer ones are
  pending events.
- Quarantined or non-plannable employees (e.g. EMP104) get `PlanningNotApplicable`, never a guessed plan.

## Additive M3 methods (`secure_access.py`)
`get_learning_modules`, `get_reviewer_directory`, `get_planning_context` with RBAC as for learning-plan resources.

## Run
```
python -m src.demo_task5_integrated     # real pipeline, writes data/outputs/task5_integrated
python -m src.demo_task5                # standalone engine on mock fixtures
python -m pytest -q
```
