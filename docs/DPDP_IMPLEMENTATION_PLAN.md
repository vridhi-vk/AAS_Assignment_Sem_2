# DPDP Owners and Implementation Plan

Scope: the prototype's personal-data handling (employee profiles, schedules, feedback, plans). This is an engineering plan, not a legal opinion or a compliance certification. Controls are DPDP-aligned; legal obligations must be confirmed by the organisation's Data Protection Officer (DPO) and counsel.

## Owners

| Role | Named owner | Responsibility |
|---|---|---|
| Technical controls (quality gate, RBAC, erasure, audit) | Member 3 (Data Quality, Privacy & Governance) | Implements and evidences controls in `src/data_governance/` |
| Data Protection Officer (DPO) | HARIPRIYA GALLA | Notice and consent wording, grievance handling, breach decisions, sign-off on this plan |
| Business owner (L&D) | HARIPRIYA GALLA | Purpose limitation, retention periods, approval of plan use |
| Architecture and observability | Member 1 (Architecture, orchestration, versioning, observability) | Tracks gaps across the pipeline, schedules formal audit review |

HARIPRIYA GALLA is named for both the DPO and business owner roles. Because one person holds both, the retention and purpose decisions (G5) and the DPO sign-off on them are not independent; confirm this is acceptable or name a separate DPO before any production use.

## Current prototype controls (evidence)

| Area | Control in prototype | Evidence |
|---|---|---|
| Minimisation and PII scrubbing | Pattern-based PII detection and scrubbing before Silver | `docs/member3_README.md` section 10; quality gate tests |
| Access control | RBAC at the Silver access boundary; read boundary sealed before use | `src/data_governance/composition.py`; 13/13 RBAC probes denied in `evidence/walkthrough/walkthrough.json` |
| Quarantine | Malformed records (e.g., EMP104) isolated; employee blocked before feature store | `evidence/walkthrough/walkthrough.md`, section 2 |
| Retention and erasure | Admin-invoked erasure and retention in `lifecycle.py` and `retention.py` | `tests/test_member3_lifecycle.py` |
| Audit logging | Audit events (`audit.py`) with hashed references; human review queue in `logs/human_review_queue.jsonl` | `docs/member3_README.md` section 10 |
| Synthetic data only | Demo runs use synthetic employee data | `schemas/`, `config/` |

## Gaps and plan

| # | Obligation area | Gap today | Owner | Planned action | Status |
|---|---|---|---|---|---|
| G1 | Notice and consent | No employee-facing notice or consent record | DPO | Draft notice covering purposes, data categories, recipients and retention; decide lawful basis per purpose | Open |
| G2 | Data principal rights (access, correction) | No self-service access or correction flow | Member 3 with DPO | Define request intake and a manual procedure; the prototype has no UI | Open |
| G3 | Grievance redressal | No grievance channel or timeline | DPO | Name a contact, define an acknowledgement and resolution timeline | Open |
| G4 | Erasure | Erasure is admin-invoked; no scheduler; backups not covered | Member 3 | Add a scheduled erasure job and document backup expiry | Partly addressed |
| G5 | Retention periods | Retention rules not yet agreed with the business | Business owner with DPO | Set period per data category in `schemas/governance_policy.json` after approval | Open |
| G6 | Breach response | Documented procedure only; not automated | DPO | Confirm notification timelines and authority with counsel; rehearse the procedure | Open |
| G7 | Formal audit review | Controls tested, not independently reviewed | Project lead | Arrange an independent review of RBAC and erasure evidence | Open |
| G8 | Identity | Authentication is a prototype seam | Member 3 | Replace with the organisation's identity provider before production | Open |
| G9 | Boundary strength | Read boundary is in-process; it does not stop direct file or database access | Member 3 | Restrict filesystem and database permissions in deployment | Open |
| G10 | Pattern-based PII detection | May miss personal data that does not match patterns | Member 3 | Add review sampling of scrubbed output; document residual risk | Open |

## Sequence

1. Confirm owners, including whether the DPO and business owner roles may be held by one person (G1, G3, G5, G6).
2. Approve retention periods and lawful basis per purpose (G1, G5).
3. Implement the scheduled erasure job and document backup expiry (G4).
4. Replace the identity seam and tighten deployment permissions (G8, G9).
5. Arrange independent review of the evidence (G7).

Until steps 1–2 are complete, the system must not process real employee data. Synthetic data is the only permitted input.
