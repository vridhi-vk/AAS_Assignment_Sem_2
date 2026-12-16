# Walkthrough output (as of 2026-12-07T09:00:00Z)

## 1. Failure recovery

- Injected failure at `schedule_event_listener` (run FLOW-f85f645f): status FAILED, downstream SKIPPED, run success = False.
- Replay without the flag (run FLOW-74f4a78d): success = True; new plans created = 0 (plans persisted before the failure were reused).

## 2. Quality gates

| Check | Result |
|---|---|
| Bronze records ingested | 80 |
| Records quarantined (validation) | 5 |
| Dead-letter events | 0 |
| Governance checkpoint passed | True |
| Employees blocked before feature store | EMP104: Employee data not ready: EMPLOYEE_PROFILE_QUARANTINED, SCHEDULE_NO_RECORD_FOR_EMPLOYEE |

## 3. Plans and evaluation criteria (before the schedule change)

### EMP101 (onboarding)

| Order | Module | Start | End | Evaluation date | Task | Pass threshold | Reviewer role | Reviewer |
|---|---|---|---|---|---|---|---|---|
| 1 | MOD-GIT-101 | 2026-12-08 | 2026-12-10 | 2026-12-10 | Submit PR Passing Branch & Lint Gate | 80.0 | REPORTING_MANAGER | MGR-501 |
| 2 | MOD-DOCKER-102 | 2026-12-10 | 2026-12-22 | 2026-12-22 | Containerize ML API in Docker | 80.0 | SME_ASSESSOR | SME-01 |
| 3 | MOD-ML-103 | 2026-12-22 | 2026-12-31 | 2026-12-31 | Train & Validate Baseline Classifier | 82.0 | SME_ASSESSOR | SME-01 |

### EMP102 (promotion)

| Order | Module | Start | End | Evaluation date | Task | Pass threshold | Reviewer role | Reviewer |
|---|---|---|---|---|---|---|---|---|
| 1 | MOD-CLOUD-201 | 2026-12-08 | 2026-12-14 | 2026-12-14 | Multi-AZ Failover Blueprint | 85.0 | SME_ASSESSOR | SME-02 |
| 2 | MOD-SYSDES-202 | 2026-12-15 | 2026-12-30 | 2026-12-30 | Author Distributed System RFC | 85.0 | SME_ASSESSOR | SME-02 |
| 3 | MOD-LEAD-203 | 2026-12-30 | 2027-01-04 | 2027-01-04 | Lead Cross-Squad Design Review | 80.0 | REPORTING_MANAGER | MGR-502 |

### EMP103 (poc_shift)

| Order | Module | Start | End | Evaluation date | Task | Pass threshold | Reviewer role | Reviewer |
|---|---|---|---|---|---|---|---|---|
| 1 | MOD-PY-301 | 2026-12-08 | 2026-12-14 | 2026-12-14 | Typed Python Async Service | 80.0 | POC_LEAD | POC-01 |
| 2 | MOD-LANG-302 | 2026-12-14 | 2026-12-21 | 2026-12-21 | Build Grounded LangChain RAG Chain | 82.0 | POC_LEAD | POC-01 |
| 3 | MOD-GCP-303 | 2026-12-21 | 2026-12-25 | 2026-12-25 | Deploy GenAI PoC on GCP Cloud Run | 85.0 | SME_ASSESSOR | SME-03 |

## 4. Live work-schedule change (after approval of the drafts)

- EMP101 EVT-SCH-EMP101 (release_crunch): status `processed`, latency 7.39 ms, weekly learning hours now 1.5, prerequisites intact = True.

| Module | Old start | Old end | New start | New end | Old evaluation | New evaluation |
|---|---|---|---|---|---|---|
| MOD-DOCKER-102 | 2026-12-10 | 2026-12-22 | 2026-12-10 | 2026-12-28 | 2026-12-22 | 2026-12-28 |
| MOD-ML-103 | 2026-12-22 | 2026-12-31 | 2026-12-28 | 2027-01-05 | 2026-12-31 | 2027-01-05 |

## 5. Duplicate delivery

- EVT-SCH-EMP101: second delivery status `duplicate`

## 6. Measured metrics

| ID | Metric | Target | Measured | Status |
|---|---|---|---|---|
| AM04 | Prerequisite compliance | 100% | 4/4 plans | MET |
| AM05 | Evidence coverage | 100% | 9/9 modules | MET |
| AM06 | Unsupported recommendation rate | 0% | 0/9 modules | MET |
| NFR01 | Plan generation latency (max per employee) | <= 30 s | 0.088 s | MET |
| NFR02 | Schedule-update latency (max event) | <= 5 s | 7.4 ms | MET |
| NFR03 | End-to-end pipeline time per valid employee | <= 60 s | 1.28 s (replay run / 3 plans) | MET |
| NFR04 | Pipeline reliability on valid runs | >= 95% | 1/1 valid runs (single run, not statistically measured) | MET ON SAMPLE |
| NFR05 | Malformed records isolated | 100% | blocked: ['EMP104']; in plans: none | MET |
| NFR06 | Stage status, timestamps and run identifiers logged | 100% | 8/8 stages in replay; failure run FLOW-f85f645f recorded | MET |
| NFR07 | Version lineage on generated plans | 100% | 3/3 plans | MET |
| NFR09 | Unauthorised access attempts rejected | 100% | 13/13 RBAC probes denied | MET |
| NFR10 | Duplicate schedule event creates no second revision | 100% | 1/1 re-delivered events reported 'duplicate' | MET |
| NFR11 | Rollback to a previous approved plan version | available | covered by tests/test_task6_observability.py and tests/test_member2_review_fixes.py | MET (test-covered) |
| FM01-FM05 | Fairness safeguards (feature audits) | all pass | offline_online_parity=True, temporal_leakage_prevention=True, counterfactual_fairness=True | MET |
| BM01-BM05, AM01-AM03, NFR08 | Relevance, skill lift, completion, prep time, approval rate, skill-gap precision/recall, rubric clarity, reproducibility across runs | see success_metrics.md | not yet measured | NOT YET MEASURED |
