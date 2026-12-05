# Success Metrics and Non-Functional Requirements

## 1. Evaluation Objective

The proposed AI-enabled Learning and Development system shall be evaluated using measurable business, AI, operational and fairness metrics.

The evaluation framework is designed to assess the relevance and accuracy of personalised learning recommendations, quality of evaluation rubrics, responsiveness of dynamic scheduling, operational reliability, governance and reproducibility.

The following thresholds represent proposed prototype acceptance criteria and are not measured implementation results.

## 2. Business Success Metrics

| ID | Metric | Measurement Method | Target |
|---|---|---|---|
| BM01 | Learning plan relevance | SME-approved relevant modules divided by recommended modules | ≥ 90% |
| BM02 | Post-training skill lift | Post-training assessment score minus pre-training assessment score | ≥ 20 percentage points |
| BM03 | Learning completion rate | Completed required modules divided by assigned required modules within the applicable learning window | ≥ 85% |
| BM04 | Plan preparation time reduction | Reduction in preparation time compared with a comparable manual baseline | ≥ 50% |
| BM05 | Human approval rate | Plans approved without major revision divided by reviewed plans | ≥ 80% |

## 3. ML/AI Success Metrics

| ID | Metric | Measurement Method | Target |
|---|---|---|---|
| AM01 | Skill gap precision | Correctly identified skill gaps divided by predicted skill gaps | ≥ 90% |
| AM02 | Skill gap recall | Correctly identified skill gaps divided by reference skill gaps | ≥ 90% |
| AM03 | Rubric clarity | Mean SME rating across task clarity, measurability, relevance, threshold and reviewer accountability | ≥ 4/5 |
| AM04 | Prerequisite compliance | Plans preserving all prerequisite dependencies divided by tested plans | 100% |
| AM05 | Evidence coverage | Recommended modules linked to valid competency or role evidence divided by total recommended modules | 100% |
| AM06 | Unsupported recommendation rate | Unsupported recommendations divided by total recommendations | 0% on defined test cases |

## 4. Non-Functional Requirements

| ID | Requirement | Acceptance Target |
|---|---|---|
| NFR01 | Learning plan generation latency | Maximum 30 seconds per employee |
| NFR02 | Schedule-update latency | Maximum 5 seconds from event receipt to persisted timeline revision |
| NFR03 | End-to-end pipeline latency | Maximum 60 seconds per valid employee |
| NFR04 | Pipeline execution reliability | At least 95% successful processing of valid test runs |
| NFR05 | Invalid record isolation | All defined malformed test records prevented from entering downstream processing |
| NFR06 | Auditability | All pipeline stages record execution status, timestamps and run identifiers |
| NFR07 | Version lineage | All generated plans reference applicable dataset, feature, rule or prompt and plan versions |
| NFR08 | Reproducibility | Identical deterministic outputs for identical versioned inputs and configurations |
| NFR09 | Access control | All defined unauthorised access attempts rejected |
| NFR10 | Event idempotency | Repeated processing of the same event identifier must not create duplicate schedule revisions |
| NFR11 | Rollback | Ability to restore a previously generated approved learning plan version |
| NFR12 | Modularity | Pipeline components can be independently executed and tested |

For non-deterministic AI generation, reproducibility is supported by recording model identifiers, prompts, retrieved evidence, configuration and generated outputs. Exact regeneration is not guaranteed by versioning alone.

## 5. Fairness Evaluation

The system shall distinguish employee competencies from scheduling capacity. Approved leave, rotational shifts and workload constraints may influence learning timelines but must not independently reduce competency assessments.

| ID | Fairness Metric | Target |
|---|---|---|
| FM01 | Competency score difference between otherwise identical regular-shift and rotational-shift profiles | 0 percentage points |
| FM02 | Competency score difference attributable solely to approved leave | 0 percentage points |
| FM03 | Training scheduled during approved leave | 0 hours |
| FM04 | Prerequisite compliance across shift types | 100% |
| FM05 | Consistency of competency evaluation thresholds | 100% for equivalent requirements |

Fairness shall be demonstrated through matched synthetic test profiles in which competency evidence is held constant while availability and shift attributes are varied.

## 6. Evaluation Strategy

The prototype evaluation shall include:

- Valid onboarding, promotion and work-stack or PoC transition cases.
- Intentionally malformed records to verify validation and quarantine.
- Independently prepared reference competency gaps.
- SME or reviewer assessment of generated learning plans and evaluation rubrics.
- Schedule disruptions, including release crunches and approved leave.
- Matched employee profiles to demonstrate fairness safeguards.
- Repeated execution with fixed dataset and transformation versions.
- Duplicate schedule-event processing and rollback tests.
- Stage-level execution logs and latency measurements.

Actual measured values shall be recorded during prototype testing and compared against the proposed acceptance thresholds.

Business outcomes requiring real employees, historical manual baselines or completed training shall be marked as simulated or not yet measured when such evidence is unavailable.

## 7. Monitoring and Continual Improvement

Failure to meet established thresholds shall trigger an investigation of data quality, feature transformations, competency requirements, recommendation logic or operational constraints.

Changes in job descriptions, competency matrices, promotion requirements, technology stacks and recurring schedule delays shall be monitored as potential drift indicators.

Updates to transformation logic, scoring rules or prompts shall undergo validation and authorised review before deployment.

## 8. Evaluation Limitations

The initial prototype uses a small synthetic dataset. Consequently, the proposed metrics demonstrate architectural feasibility and functional correctness rather than statistically validated enterprise performance.

Real-world skill improvement, learning completion, broad fairness parity and sustained business impact require larger datasets and longitudinal evaluation.

Performance targets are provisional and depend on the local execution environment, selected tools and any external AI service latency.