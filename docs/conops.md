# 2. Concept of Operations (CONOPS)

## 2.1 Operational Overview

The proposed AI-enabled Learning and Development (L&D) competency development system is designed to support personalised employee onboarding, internal career progression and temporary transitions between technology stacks and project assignments.

The system integrates heterogeneous employee records, job descriptions, competency requirements, performance feedback, learning resources and scheduling information. These inputs are processed through an automated data and feature pipeline to generate personalised learning plans, evaluation rubrics and adaptive learning schedules.

The system operates as a human-supervised decision-support platform, ensuring that consequential employment decisions remain under authorised human control.

## 2.2 Stakeholders and Responsibilities

| Stakeholder | Responsibility |
|---|---|
| Employee | Provides competency information, participates in learning activities and completes assessments. |
| Human Resources | Provides employee records, resumes, job descriptions and onboarding information. |
| Reporting Manager | Provides competency expectations, feedback and approval of learning recommendations. |
| Hiring Manager | Provides interview feedback (positives and areas of improvement) for new joiners; reviews onboarding plans. |
| Project / PoC Manager | Provides project or PoC requirements, assignment briefs, workload constraints and schedule-change events; reviews work-stack plans. |
| L&D Team | Maintains learning resources and reviews personalised learning plans. |
| Subject Matter Expert | Reviews evaluation rubrics and assesses demonstrated competencies. |
| System Administrator | Maintains operational reliability, access control, monitoring and auditability. |

## 2.3 Operational Use Cases

### UC01 – New-Hire Onboarding

**Trigger:** A new employee joins the organisation.

**Inputs:** Employee resume, interview feedback, official job description, week-one feedback and additional competency expectations.

**Operational Workflow:**

1. HR submits employee and role-related information.
2. The reporting manager provides additional competency expectations.
3. The system ingests and validates the submitted data.
4. Employee competencies are compared with assigned role requirements.
5. Missing competencies and learning priorities are identified.
6. A personalised learning plan and evaluation rubric are generated.
7. The manager and L&D team review the recommendations.
8. Learning progress and competency assessments are recorded.

**Output:** Personalised onboarding plan, competency gap analysis, evaluation rubric and learning schedule.

### UC02 – Internal Promotion

**Trigger:** An employee is identified for target-role readiness assessment.

**Inputs:** Current and target job descriptions, performance appraisals, project delivery history, mentor feedback and 360-degree feedback.

**Operational Workflow:**

1. The reporting manager initiates a promotion-readiness assessment.
2. The system retrieves employee performance and competency information.
3. Current competencies are compared with target-role requirements.
4. Competency gaps are identified and prioritised.
5. A career progression learning plan is generated.
6. Authorised stakeholders review the recommendations.
7. The employee completes prescribed learning and assessments.
8. Assessment evidence supports human-led promotion decisions.

**Output:** Career progression plan, target-role competency gap report and promotion-readiness recommendations.

### UC03 – Work-Stack, Assignment or PoC Shift

**Trigger:** An employee is assigned to a project requiring new technology competencies.

**Inputs:** Existing employee competencies, project requirements, technology stack, project deadlines and employee availability.

**Operational Workflow:**

1. The project manager submits new assignment requirements.
2. The system retrieves the employee's competency profile.
3. Technology and competency gaps are identified.
4. Learning requirements are prioritised according to project urgency.
5. A prerequisite-aware learning plan is generated.
6. Training and assessment activities are scheduled according to employee availability.
7. The project manager reviews the proposed plan.
8. Relevant schedule-change events trigger timeline recalculation.

**Output:** Prioritised, time-bound technology transition learning plan.

## 2.4 Exception Handling

Invalid, incomplete or inconsistent records are detected through automated quality gates.

Records failing validation are quarantined, and validation errors are recorded in audit logs. Responsible stakeholders are notified for corrective action. Invalid records are prevented from entering downstream feature engineering and learning plan generation stages.

Corrected records may be resubmitted for validation and processing.

## 2.5 Operational Execution Modes

### Batch Mode

Scheduled processing of employee records, competency updates, job descriptions and learning resources to maintain updated employee competency profiles, e.g. pre-joining preparation for upcoming new hires and periodic promotion sweeps.

### On-Demand Mode

Authorised users initiate competency assessment and learning plan generation for individual employees or specific scenarios, e.g. after a Week-1 check-in, on a promotion nomination, or when an employee is tagged to a PoC or assignment.

### Event-Driven Mode

Business events, including job description revisions, project assignment changes, employee leave and workload modifications, trigger relevant pipeline stages and dynamic learning schedule recalculation.

## 2.6 Human-in-the-Loop Governance

The proposed system provides competency assessments, learning recommendations, evaluation rubrics and adaptive schedules as decision-support outputs.

Reporting managers, L&D administrators and subject matter experts retain authority to review, approve or modify recommendations.

Final decisions concerning employee promotion, probation and employment status remain exclusively under authorised human control.

## 2.7 Operational Assumptions

- The prototype uses synthetic employee data.
- Employee, competency and job-role information is available through representative data sources.
- Authorised stakeholders have role-appropriate access to the system.
- Learning modules include estimated durations, prerequisites and evaluation criteria.
- Employee availability and workload changes are represented through scheduling events.
- Operational activities are logged and versioned to support traceability and reproducibility.

## 2.8 Expected Operational Outcomes

- Consistent identification of employee competency gaps.
- Personalised learning and career progression recommendations.
- Improved alignment between learning activities and organisational requirements.
- Adaptive learning schedules that accommodate operational constraints.
- Traceable, reproducible and auditable system operations.
- Human-supervised competency development and evaluation.

## 2.9 Operational Constraints

The proposed AI-enabled L&D system must operate within realistic organisational, employee, technical and governance constraints. Learning recommendations and evaluation schedules must remain feasible while accommodating changing business requirements.

### 2.9.1 Organisational and Scheduling Constraints

- **OC01 – Employee Availability:** Learning activities must be scheduled within the employee's available learning capacity.
- **OC02 – Approved Leave:** Training activities must not be scheduled during approved employee leave.
- **OC03 – Shift Patterns:** Learning schedules must accommodate rotational shifts and working-hour constraints.
- **OC04 – Project Workload:** Release crunches, delivery commitments, client travel and other high-workload periods must trigger appropriate schedule adjustments.
- **OC05 – Assignment Deadlines:** Learning modules must be prioritised according to project urgency, PoC milestones and expected delivery dates.
- **OC06 – Learning Prerequisites:** Module sequencing and prerequisite dependencies must be preserved during initial scheduling and subsequent recalculation.

### 2.9.2 Data and Governance Constraints

- **OC07 – Data Availability and Quality:** Missing, inconsistent or invalid mandatory inputs must trigger validation failure, quarantine or corrective action.
- **OC08 – Version Consistency:** The system must use applicable versions of job descriptions, competency matrices, feature definitions and evaluation rubrics.
- **OC09 – Human Approval:** AI-generated recommendations must remain subject to authorised human review and approval.
- **OC10 – Privacy and Access Control:** Sensitive employee information must be accessible only to authorised stakeholders according to role-based access controls.
- **OC11 – Reviewer Availability:** Evaluation checkpoints must consider the availability of designated SME assessors or managers.
- **OC12 – Schedule Feasibility:** Infeasible training timelines must be flagged for stakeholder review instead of generating unrealistic schedules.

### 2.9.3 Employee Journey-Specific Constraints

| Employee journey | Primary operational constraints |
|---|---|
| New-Hire Onboarding | Joining dates, onboarding milestones, Week-1 expectations, foundational competency requirements and mentor availability. |
| Internal Promotion | Target-role requirements, current project commitments, appraisal evidence, confidential feedback and promotion review milestones. |
| Work-Stack / Assignment / PoC Shift | Short delivery windows, technology prerequisites, ramp-up urgency, project workload and PoC demonstration deadlines. |

Schedule modifications must preserve competency requirements, evaluation criteria and prerequisite dependencies. Approved leave and rotational shifts must not negatively influence competency assessments solely because of reduced learning availability.

## 2.10 Explicit Must-Not-Do Boundaries

The proposed system operates as a human-supervised AI decision-support platform rather than an autonomous employment decision-making system.

The following mandatory design boundaries are established:

| Boundary ID | System restriction |
|---|---|
| MB01 | The system must not automatically approve or reject employee promotions. |
| MB02 | The system must not independently determine probation failure. |
| MB03 | The system must not make autonomous termination or compensation decisions. |
| MB04 | The system must not fabricate employee skills, performance feedback or evaluation results. |
| MB05 | The system must not allow quarantined records to enter downstream feature engineering or learning plan generation. |
| MB06 | The system must not expose sensitive employee information to unauthorised stakeholders. |
| MB07 | The system must not unfairly penalise employees for approved leave or rotational shifts. |
| MB08 | The system must not use future evaluation outcomes or employment decisions when generating historical features. |
| MB09 | The system must not violate learning module prerequisites during schedule recalculation. |
| MB10 | The system must not silently overwrite previously generated learning plans, feature versions or schedules. |
| MB11 | The system must not bypass mandatory human review and approval checkpoints. |
| MB12 | The system must not treat unsupported AI-generated statements as verified employee competency evidence. |

### Human–AI Responsibility Model

The AI system is responsible for competency gap analysis, learning recommendations, draft evaluation rubrics and adaptive scheduling.

Authorised managers and L&D partners are responsible for reviewing and approving learning recommendations. SME assessors are responsible for evaluating demonstrated competencies against established rubrics.

Final decisions concerning promotion, probation and employment status remain under authorised human control.

All relevant recommendations, approvals, modifications and schedule revisions should be recorded with appropriate timestamps, version identifiers and audit information to ensure accountability and traceability.

## 2.11 Data Source Mapping

The proposed system integrates structured, semi-structured and unstructured enterprise data sources across four primary categories:

1. Employee and role profiles.
2. Learning and evaluation catalogues.
3. Schedule and workload signals.
4. Ad hoc documents and contextual knowledge.

The data sources support the three employee journeys through batch, on-demand and event-driven ingestion mechanisms.

All source records maintain appropriate provenance, version information, timestamps, ownership and privacy classifications to ensure traceability and reproducibility.

The complete source inventory, employee journey mapping, ingestion strategy and storage mapping are documented in [Data Source Mapping and Ingestion Strategy](data_source_mapping.md).

## 2.12 Success Metrics and Non-Functional Requirements

The proposed system shall be evaluated using measurable business, ML/AI, operational and fairness metrics.

Business metrics include learning plan relevance, post-training skill lift, learning completion and human approval rates.

AI evaluation metrics include competency gap precision and recall, evaluation rubric clarity, prerequisite compliance and recommendation evidence coverage.

Non-functional requirements include pipeline reliability, learning plan generation latency, schedule-update latency, auditability, access control, reproducibility and rollback capability.

Fairness evaluation shall ensure that approved leave and rotational shifts influence learning capacity without unfairly penalising employee competency assessments.

Detailed measurement methods, proposed acceptance thresholds, evaluation strategies and limitations are documented in [Success Metrics and Non-Functional Requirements](success_metrics.md).

Metric thresholds shall be maintained as version-controlled configuration parameters to support consistent evaluation and future monitoring.