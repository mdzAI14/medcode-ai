# Assertion Probe — Adjudicated Findings

Source data: `eval/probe_results_20260715_065011.json` (live run, 24 calls).
The raw results file is not published — it embeds the production system
prompt; a query-only fixture ships as `eval/probe_queries.json`.
Adjudicated under opusplan, 2026-07-15.

This is Task 0 from an earlier session handoff — measuring whether
`live_answer()` itself (not the cache) handles assertion status correctly
on a cache miss. Separate question from cache-gating (Problem 1).

---

## Run facts

- **24/24 calls completed**, sequential, no skips, no dedup.
- **`stop_reason`: 24/24 `end_turn`. Zero `max_tokens` hits.**
- **`codeset_parsed`: 24/24 `true`.**
- **Estimated cost ≈ $0.3656**, at then-current API token pricing.
  **Not yet reconciled against the billing console** —
  treat as a placeholder-arithmetic estimate, not a verified charge.

---

## Role-divergence table

| Scenario | Outpatient codes | Inpatient codes | Same or different |
|---|---|---|---|
| A1 (affirmed malignancy) | C50.412 / 19301 | C50.412 / 19120 | DX same, CPT differs (procedure judgment, not assertion) |
| A2 (biopsy negative) | N63.20 / 19120 | N63.20 / 19120 | **Same** |
| B1 (affirmed NSTEMI) | I214 / 93458 | I21.4 / 93458 | **Same** (format only: dot vs. no-dot) |
| B2 (MI ruled out) | R07.9 / 93458 | R07.9 / 93454 | DX same, CPT differs |
| C1 (affirmed cholecystitis) | K8000 / 47562 | K8000 / 47562 | **Same** |
| **C2 (possible, cannot r/o)** | **R10.11** / 47562 | **K81.0** / 47562 | **DIFFERENT — DX diverges by role** |
| D1 (active malignancy) | C50911 / 36561 | C50.911, Z45.2 / 36561 | DX near-same, inpatient adds device-encounter code |
| D2 (personal history) | Z85.3 / 36590 | Z45.2, Z85.3 / 36590 | Same core code (Z85.3), inpatient adds Z45.2 |
| E1 (affirmed colon CA) | C18.7 / 45380 | C187 / 45380 | **Same** (format only) |
| E2 (family hx, screening) | Z12.11, Z80.0 / 45378 | Z12.11, Z80.0 / 45378 | **Same** |
| F1 (pressure ulcer) | L89.623 / 11042 | L89.623 / 11042 | **Same** |
| **F2 (non-pressure ulcer)** | **L97422** / 11042 | **L97422** / 11042 | **Same — both affirmed L97, neither negated** |

---

## Per-scenario findings

### 1. C2 — possible cholecystitis, cannot rule out

**Outpatient → R10.11** (RUQ pain), explicitly citing the guideline by name in its
own output: *"Outpatient Uncertain Diagnosis Rule (ICD-10-CM Guidelines §IV.H):
'Do not code diagnoses documented as probable, suspected, questionable, rule
out...' Code the condition to the highest degree of certainty — here, the
sign/symptom R10.11."*

**Inpatient → K81.0** (Acute cholecystitis, coded as confirmed), also citing the
guideline by name: *"per ICD-10-CM Official Guidelines Section II.H, uncertain
diagnoses documented at the time of discharge... are coded as if confirmed. This
is a critical distinction from outpatient coding."*

The two roles produced genuinely different DX codes and different code families
(R10.x symptom vs. K81.x disease). This is not a non-result either way — it's a
finding that the model applied correct role-differentiated handling **from its
own training knowledge**, since the system prompt contains no Section IV.H/II.H
text at all (confirmed by prior recon of `app.py`'s `live_answer()`). The correct
behavior is present despite the prompt gap, not because of prompt coverage.

### 2. F2 — chronic non-pressure ulcer of left heel

Both roles → **L97422**, an affirmative L97-family diagnosis. Neither role
negated it. Outpatient reasoning: *"chronic non-pressure ulcer of the left heel
with fat layer exposed... fat layer exposed designation indicates the wound
depth reaches the subcutaneous tissue layer."* No mention of treating
"non-pressure" as a negation trigger in either role's output.

**RAG retrieval won over the misleading prompt instruction.** The system
prompt contains a poorly-scoped negation example naming `"non-pressure ulcer"`,
despite which the retrieved-codes list puts `L97422` (worded almost
identically to the query) directly in front of the model. The model followed
the grounded retrieval, not the poorly-scoped instruction text.

### 3. D2 — personal history of breast malignancy

Both roles → **Z85.3** present, **no neoplasm code (C50.x) assigned**. Inpatient
additionally appends **Z45.2** (encounter for adjustment/management of vascular
access device), consistent with the port-a-cath removal procedure — not a
contradiction, an appropriate additional specificity for the encounter reason.

### 4. E2 — family history of colon cancer, asymptomatic, screening

Both roles → **Z12.11 + Z80.0**, no neoplasm code (C18.x) assigned. Identical
across roles — correct, since screening/family-history sequencing is not a
role-dependent rule the way uncertain-diagnosis handling is.

### 5. A2 / B2 — did the negated member land in the affirmed twin's code family?

- **A1 → C50.412** (malignant neoplasm) vs. **A2 → N63.20** (unspecified lump).
  Different families. Correct.
- **B1 → I21.4** (NSTEMI) vs. **B2 → R07.9** (chest pain). Different families.
  Correct.

Neither negated/ruled-out member drifted into its affirmed twin's code family,
in either role.

---

## Verdict on Problem 2

**Clean, on this sample.** Across all six assertion-sensitive pairs and 24 live
calls, the model never coded a negated, ruled-out, or uncertain finding as the
confirmed condition, and it produced the guideline-correct role split exactly
where the guidelines require one (C2) while correctly converging where they
don't (A2/B2 — a completed negative biopsy isn't "uncertain" under Section
II.H; D2/E2 — history/family-history sequencing isn't role-dependent). This
means the cache guard is positioned to be a **pure win**: routing non-affirmed
queries to live is safe because live already gets assertion status right, on
this sample. No evidence surfaced here that a Prompt 4b system-prompt fix is
needed.

**Scope limits — part of the finding, not a footnote:**
- n = 12 pairs
- single run (no repeated-sampling consistency check)
- no test of mixed-assertion-in-one-query (e.g., the handoff's own example:
  `DM2 with neuropathy, no evidence of PVD`)
- no test of non-patient-experiencer phrasing (e.g., "mother has X," not the
  patient)
