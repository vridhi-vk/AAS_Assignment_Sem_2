# Task 5 sample outputs: before vs after schedule disruption

## EMP101 (onboarding), event EVT-001 (workload_change, release_crunch)

Plan `PLAN-37fbb336-13f1-56d9-9879-d16f4e7acc55` draft, schedule v1, feasible=True, prerequisite_compliance=True, warnings=none

**Before**

| # | Module | Hours | Prereqs | Start | End | Evaluation | Reviewer | Pass |
|---|---|---|---|---|---|---|---|---|
| 1 | MOD-STATS | 4 | - | 2026-12-07 | 2026-12-10 | 2026-12-10 | SME-01 | 70 |
| 2 | MOD-ML | 12 | MOD-STATS | 2026-12-10 | 2026-12-24 | 2026-12-24 | SME-01 | 75 |
| 3 | MOD-GIT | 4 | - | 2026-12-24 | 2026-12-29 | 2026-12-29 | SME-01 | 70 |
| 4 | MOD-DOCKER | 6 | MOD-GIT | 2026-12-29 | 2027-01-05 | 2027-01-05 | SME-01 | 70 |

**After** (schedule v2, status=pending_review, feasible=True, latency=2.3 ms, prerequisite_compliance=True)

| # | Module | Hours | Prereqs | Start | End | Evaluation | Reviewer | Pass |
|---|---|---|---|---|---|---|---|---|
| 1 | MOD-STATS | 4 | - | 2026-12-07 | 2026-12-21 | 2026-12-21 | SME-01 | 70 |
| 2 | MOD-ML | 12 | MOD-STATS | 2026-12-21 | 2027-01-04 | 2027-01-04 | SME-01 | 75 |
| 3 | MOD-GIT | 4 | - | 2027-01-04 | 2027-01-08 | 2027-01-08 | SME-01 | 70 |
| 4 | MOD-DOCKER | 6 | MOD-GIT | 2027-01-08 | 2027-01-15 | 2027-01-15 | SME-01 | 70 |

Warnings: none

## EMP102 (promotion), event EVT-002 (leave, approved_leave)

Plan `PLAN-21b8719c-5c8f-5e82-804b-5461d913995a` draft, schedule v1, feasible=True, prerequisite_compliance=True, warnings=none

**Before**

| # | Module | Hours | Prereqs | Start | End | Evaluation | Reviewer | Pass |
|---|---|---|---|---|---|---|---|---|
| 1 | MOD-CLOUD | 8 | - | 2026-12-07 | 2026-12-11 | 2026-12-11 | SME-02 | 70 |
| 2 | MOD-SYSDESIGN | 12 | MOD-CLOUD | 2026-12-14 | 2026-12-23 | 2026-12-23 | SME-02 | 80 |
| 3 | MOD-LEADERSHIP | 8 | - | 2026-12-23 | 2026-12-30 | 2026-12-30 | MGR-001 | 75 |

**After** (schedule v2, status=pending_review, feasible=True, latency=1.8 ms, prerequisite_compliance=True)

| # | Module | Hours | Prereqs | Start | End | Evaluation | Reviewer | Pass |
|---|---|---|---|---|---|---|---|---|
| 1 | MOD-CLOUD | 8 | - | 2026-12-07 | 2026-12-11 | 2026-12-11 | SME-02 | 70 |
| 2 | MOD-SYSDESIGN | 12 | MOD-CLOUD | 2026-12-28 | 2027-01-06 | 2027-01-06 | SME-02 | 80 |
| 3 | MOD-LEADERSHIP | 8 | - | 2027-01-06 | 2027-01-13 | 2027-01-13 | MGR-001 | 75 |

Warnings: none

## EMP103 (poc_shift), event EVT-003 (workload_change, release_crunch)

Plan `PLAN-c0ee0037-a76f-5b83-8959-3e1dd83f4362` draft, schedule v1, feasible=True, prerequisite_compliance=True, warnings=none

**Before**

| # | Module | Hours | Prereqs | Start | End | Evaluation | Reviewer | Pass |
|---|---|---|---|---|---|---|---|---|
| 1 | MOD-PY-BRIDGE | 8 | - | 2026-12-07 | 2026-12-15 | 2026-12-15 | SME-01 | 70 |
| 2 | MOD-LANGCHAIN | 8 | MOD-PY-BRIDGE | 2026-12-15 | 2026-12-24 | 2026-12-24 | SME-01 | 75 |
| 3 | MOD-GCP | 10 | - | 2026-12-24 | 2027-01-05 | 2027-01-05 | SME-02 | 70 |

**After** (schedule v2, status=infeasible, feasible=False, latency=1.7 ms, prerequisite_compliance=True)

| # | Module | Hours | Prereqs | Start | End | Evaluation | Reviewer | Pass |
|---|---|---|---|---|---|---|---|---|
| 1 | MOD-PY-BRIDGE | 8 | - | 2026-12-07 | 2026-12-22 | 2026-12-22 | SME-01 | 70 |
| 2 | MOD-LANGCHAIN | 8 | MOD-PY-BRIDGE | 2026-12-22 | 2027-01-04 | 2027-01-04 | SME-01 | 75 |
| 3 | MOD-GCP | 10 | - | 2027-01-04 | 2027-01-15 | 2027-01-15 | SME-02 | 70 |

Warnings: ['SCHEDULE_DEADLINE_EXCEEDED:2027-01-06:MOD-GCP']
