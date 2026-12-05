# Data Source Mapping and Ingestion Strategy

## 1. Purpose

The proposed AI-enabled Learning and Development system integrates heterogeneous enterprise data sources to support competency assessment, personalised learning recommendations, evaluation criteria generation and dynamic schedule recalculation.

Data sources are classified according to their structure, business ownership, ingestion mode, sensitivity and downstream processing requirements.

## 2. Data Source Classification

The system supports three primary data formats:

- Structured data: Employee profiles, competency matrices, learning catalogues, HRMS records, shift schedules and project milestones.
- Semi-structured data: Interview feedback, appraisal records, evaluation rubrics, calendar responses and work-schedule change events.
- Unstructured data: Resumes, job-description documents, Week-1 unsaid expectations, mentor feedback, meeting transcripts, KT documents and PoC briefs.

## 3. Data Source Inventory

| ID | Data Source | Type | Format | Owner |
|---|---|---|---|---|
| DS01 | Employee master profile | Structured | CSV | HR |
| DS02 | Employee resume | Unstructured | PDF/TXT | Employee/HR |
| DS03 | Job descriptions | Structured/Unstructured | JSON/PDF | HR/Manager |
| DS04 | Competency matrix | Structured | CSV | L&D |
| DS05 | Interview feedback | Semi-structured | JSON | Hiring Manager |
| DS06 | Week-1 unsaid expectations | Unstructured | TXT | Reporting Manager |
| DS07 | Performance appraisals | Semi-structured | JSON | Reporting Manager |
| DS08 | 360-degree feedback | Semi-structured | JSON | HR/Peers |
| DS09 | Project delivery history | Structured | CSV | Project Manager |
| DS10 | Mentor feedback | Unstructured | TXT | Mentor |
| DS11 | PoC/assignment briefs | Unstructured | PDF/TXT | PoC Manager |
| DS12 | Current and target technology stack | Structured | JSON | Project Manager |
| DS13 | Learning module catalogue | Structured | CSV | L&D |
| DS14 | Module prerequisites | Structured | JSON | L&D |
| DS15 | Evaluation rubric templates | Semi-structured | JSON | SME |
| DS16 | SME reviewer directory | Structured | CSV | L&D |
| DS17 | Historical assessment results | Structured | CSV | SME/L&D |
| DS18 | HRMS leave records | Structured | CSV | HR |
| DS19 | Employee shift records | Structured | CSV | HR |
| DS20 | Calendar availability | Semi-structured | JSON | Employee |
| DS21 | Sprint and release calendars | Structured | JSON | Project Manager |
| DS22 | PoC milestones and deadlines | Structured | JSON | PoC Manager |
| DS23 | Work-schedule change events | Semi-structured | JSON | HR/Manager |
| DS24 | Meeting transcripts | Unstructured | TXT | Project Team |
| DS25 | Knowledge transfer documents | Unstructured | PDF/TXT | Technical Team |
| DS26 | Meeting notes | Unstructured | TXT | Project Manager |
| DS27 | Technical guides and PoC documentation | Unstructured | PDF/TXT | SME |

## 4. Employee Journey Data Mapping

### New-Hire Onboarding

Primary inputs include employee profiles, resumes, interview feedback, assigned role descriptions, competency matrices and Week-1 unsaid expectations.

Learning catalogues, evaluation rubrics and employee scheduling information support personalised onboarding plan generation.

### Internal Promotion

Primary inputs include current and target job descriptions, competency matrices, historical performance appraisals, project delivery history, mentor feedback and 360-degree feedback.

Learning and scheduling information supports career progression plan generation.

### Work-Stack / Assignment / PoC Shift

Primary inputs include current employee competencies, current and target technology stacks, assignment briefs, technical documentation, PoC milestones and project deadlines.

Learning capacity and workload information supports prioritised, time-bound learning recommendations.

## 5. Ingestion Strategy

| Execution Mode | Representative Sources | Trigger |
|---|---|---|
| Batch | HRMS profiles, skill matrices, learning catalogues and historical project records | Scheduled refresh |
| On-Demand | Resumes, interview feedback, Week-1 expectations, promotion nominations and PoC briefs | Authorised user request or submission |
| Event-Driven | Leave updates, workload changes, JD revisions and PoC deadline changes | Relevant business event |

## 6. Storage Mapping

All incoming source records are initially captured in the Bronze layer with source provenance and ingestion metadata.

Quality gates validate incoming records, identify inconsistencies and perform required privacy scrubbing before validated records are transferred to the Silver layer.

Invalid records are routed to a restricted quarantine location for correction and reprocessing.

Validated records are distributed to analytical storage, document and vector storage, and the unified feature store according to downstream processing requirements.

Active learning plans, schedule versions, evaluation checkpoints and approval records are maintained in the low-latency operational store.

## 7. Data Provenance and Traceability

Each ingested record should maintain the following metadata:

- Unique record identifier.
- Employee identifier, where applicable.
- Source identifier and source type.
- Original source reference.
- Source version.
- Source owner.
- Event and ingestion timestamps.
- Data sensitivity classification.
- Validation status.

Unstructured expectations and assignment requirements must retain references to their original documents. Conflicting or unsupported requirements must be flagged for authorised review rather than silently replacing formal role requirements.

Feature records and generated learning plans must maintain references to the applicable source data and transformation versions.

## 8. Privacy and Temporal Controls

Sensitive feedback and employee information must be restricted according to role-based access controls.

Personally identifiable information must be masked where it is unnecessary for downstream processing.

Historical assessments and employee outcomes must be retrieved using point-in-time controls to ensure that information unavailable at the time of a historical prediction or recommendation is excluded.

Approved leave and shift information must influence scheduling capacity rather than unfairly reducing competency assessments.

## 9. Prototype Implementation Assumptions

The assignment prototype will use realistic synthetic datasets representing new-hire onboarding, internal promotion, temporary work-stack or PoC transitions, and malformed employee records.

Enterprise systems such as HRMS platforms, learning management systems and calendar services will be simulated using local CSV, JSON and document files.

The proposed source identifiers, file formats, ingestion frequencies and ownership assignments establish a shared architectural contract for downstream implementation.

The prototype does not require live integrations with enterprise HR or project management systems.