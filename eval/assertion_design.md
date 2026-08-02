# Assertion / Negation Cache Gate — Design Doc

Status: design only, no implementation. Written under `opusplan`, 2026-07-15.
Supersedes the July-8 build-order item "wire `flagged` into `cache_lookup`"
(see §9 — that item was wrong as written; corrected semantics proposed here).

## What this gate is for, and what it isn't for

Task 0 (this session, `eval/probe_results_20260715_065011.json`, adjudicated
in `eval/probe_findings.md`) established that `live_answer()` already
handles assertion status correctly on-sample: C2 (possible cholecystitis)
produced role-differentiated codes citing Guidelines §IV.H (outpatient) and
§II.H (inpatient) by name, and F2 (non-pressure ulcer) reached the correct
affirmative L97 code despite a misleading negation example in the system
prompt. **The live path is not what
this gate fixes.** Its only job is cache *gating*: deciding whether a
semantically-similar cached entry is safe to serve, or whether the query
should fall through to the (already-correct) live path. Getting this wrong
in the direction of "serves stale/wrong content" costs a silently wrong
code. Getting it wrong in the direction of "falls through to live too
often" costs one API call. That asymmetry is the design's north star:
**tune for recall on non-affirmed detection, accept hit-rate loss.**

---

## 1. Trigger lexicons per class + termination rules

**Revised [this session, second pass] — see "Revision: scope-termination
model reworked" near the end of this document for the four coupled
problems that forced this rewrite (D2's 6-word cap, E2's comma-bleed,
missing `screening` class, `resolved`'s one-directional voice) and why they
had to be solved together rather than one at a time.**

Six assertion classes. `AFFIRMED` is the default — it never appears in a
signature.

| Class | Trigger phrases (case-insensitive) |
|---|---|
| `NEGATED` | `no`, `not`, `without`, `absent`, `absence of`, `denies`, `denied`, `negative for`, `ruled out` / `rule[ds]? out` **in passive/post-test voice** (concept precedes trigger — see "Backward-voice concept detection" below) |
| `UNCERTAIN` | `possible`, `probable`, `suspected`, `likely`, `questionable`, `cannot rule out`, `can not rule out`, `r/o`, `rule out` **in forward/pre-test voice** (trigger precedes concept), `differential includes`, `working diagnosis of`, `compatible with`, `consistent with` |
| `SCREENING` | `encounter for screening for`, `screening for`, bare `screening` (immediately modifying a procedure/exam noun, e.g. "screening colonoscopy," "screening mammogram") — **new class, was previously unhandled** |
| `HISTORICAL` | `history of`, `h/o`, `hx of`, `personal history of`, `status post`, `s/p`, `previously diagnosed`, `no longer present`, `resolved` **(bidirectional voice — see below; class is the same either direction, unlike `rule out`/`ruled out`)** |
| `FAMILY_HISTORY` | `family history of`, `fh of`, `maternal history of`, `paternal history of`, `mother has`/`had`, `father has`/`had`, `sibling has`/`had` |

**Precedence when a span is caught by more than one trigger** (rare, but
must be deterministic): `NEGATED > UNCERTAIN > SCREENING > FAMILY_HISTORY >
HISTORICAL`. Most-restrictive-signal wins. Example: `"no history of
diabetes"` — both a `NEGATED` trigger (`no`) and a `HISTORICAL` trigger
(`history of`) fire on the same span; resolves to `NEGATED` (stronger
claim: never occurred, not even historically). `SCREENING` sits below
`UNCERTAIN` (active clinical suspicion overrides a routine preventive
encounter reason if both somehow fire on the same span) but above
`FAMILY_HISTORY`/`HISTORICAL` (a screening encounter's "no known disease
at this encounter" framing is a stronger claim about the *current* patient
than a note about the past or a relative). This ordering has no worked
collision example in the current test data — it's a judgment call, flagged
as such, not derived from a forced case the way `NEGATED > HISTORICAL` was.

### Backward-voice concept detection (`rule out`/`ruled out`, `resolved`)

Two trigger words in the tables above have a concept that can precede
*or* follow the trigger, and the parser must check backward before it
falls back to forward:

- **`rule out` / `ruled out`** — voice changes the *class*. "Rule out MI"
  (imperative, pre-workup) is `UNCERTAIN`. "MI ruled out" (passive,
  post-workup) is `NEGATED`. Same root phrase, opposite class.
- **`resolved`** — voice does **not** change the class (always
  `HISTORICAL` either way), only which direction the concept is found in.
  "Pneumonia, resolved." (postpositive, concept before) and "Resolved
  pneumonia noted on follow-up." (prenominal, concept after) both mean
  the same thing clinically — this is why `resolved` didn't need the
  class-flip machinery `rule out` needed, only the *directionality*
  machinery.

For both, the parser checks **backward first**: is there a concept
immediately before the trigger? If yes, use it (tag `NEGATED` for
`rule[ds]? out`, `HISTORICAL` for `resolved`). If backward finds nothing,
fall back to forward scope-window extraction (tag `UNCERTAIN` for the
literal, uninflected `rule out`; `HISTORICAL` for `resolved`).

**Backward scope allows a small filler gap before the concept, mirroring
the `.{0,15}` character allowance already specified for `rule out` in the
first version of this doc** (which this rewrite discovered was never
actually satisfiable under zero-gap backward scanning — "Pneumonia,
resolved." has a comma directly before the trigger, and the original
zero-gap backward scan would have found nothing there). The gap-skip:
starting immediately before the trigger, skip up to 3 contiguous **filler
tokens** — `,`, `is`, `was`, `are`, `were`, `has`, `have`, `been`, `being`
— before beginning to collect the actual concept. Once a real content word
is found, collect backward exactly as before (stop at the next comma,
sentence-start, sentence-end token, clause-reset word, or the 6-word cap).
The filler-skip only applies to *leading* filler immediately adjacent to
the trigger — a comma reached *after* real concept words have already
started collecting is a real clause boundary and still stops the scan,
unchanged from before.

### Termination (scope) rules — reworked to resolve the D2/E2 coupling

The original rule ("comma never terminates, `and`/`or` split into
list-spans") was correct for `"no nausea, vomiting, or diarrhea"` but wrong
for `"...right breast, no current disease"` (D2) and `"...in father,
patient asymptomatic"` (E2) — a bare, non-list comma was being treated
identically to a genuine list comma, because nothing distinguished them.
**The fix: decide once, up front, whether the text between the trigger and
the next real terminator is a list at all — by checking whether an `and`/
`or` appears anywhere in it — before deciding what commas mean in that
stretch.**

A trigger's scope window starts immediately after the trigger phrase and
is computed in two passes:

**Pass 1 — find the outer bound**, ignoring commas entirely: scan forward
until the *first* of —
1. Sentence-ending punctuation (`.`, `;`, newline).
2. A clause-resetting conjunction: `but`, `however`, `although`, `except`
   — text after one of these does **not** inherit the prior trigger's
   scope, and re-enters normal (default-`AFFIRMED`) scanning. Example:
   `"no evidence of infection, but abscess confirmed on imaging"` — the
   negation scope covering "infection" must not bleed across "but" onto
   "abscess confirmed." (Unchanged from the original doc.)
3. End of text.

**Pass 2 — decide list-mode vs. clause-mode** within that outer bound: does
`and`, `or`, or `and/or` (the tokenizer joins a literal `and/or` into one
token via its slash-joining rule — check for that form too) appear
*anywhere* between the trigger and the outer bound?

- **Yes → list mode.** Nothing changes from the original doc: the full
  outer-bound window is kept, and every `,` / `and` / `or` inside it splits
  the window into separate concept spans under the same class.
  `"no nausea, vomiting, or diarrhea"` still produces three `NEGATED`
  spans exactly as before.
- **No → clause mode.** The *first* comma inside the outer bound (if any)
  becomes the real window boundary — the window ends there, not at the
  outer bound. `"...right breast, no current disease"` → `"personal
  history of"`'s window stops at the comma, giving `"malignant neoplasm of
  right breast"` (D2, below). `"...in father, patient asymptomatic"` →
  `"family history of"`'s window stops at the comma, giving `"colon cancer
  in father"` (E2, below) and correctly excluding "patient asymptomatic."

**The 6-word cap still applies, in both modes, as a safety bound against
malformed/run-on input** — but its practical role has narrowed. In clause
mode, most real prose now self-terminates at the first comma or the
sentence end well before 6 words, so the cap rarely fires there anymore.
Its remaining job is almost entirely **list-mode run-on protection** — a
long enumerated list (`"no A, B, C, D, E, F, G, or H"`) is exactly the
"malformed/run-on" scenario the cap was written to guard against, and list
mode is precisely where a comma no longer bounds anything. The cap's
firing still means "cannot confidently compute a signature" → `UNPARSEABLE`
→ fall through to live, same as before (§2). The value stays at 6; this
rewrite didn't find a reason to change the number, only its job.

**Concept span normalization** reuses the exact `significant_words()`
stopword-stripping logic already built for the lexicon/pairs miners
(`eval/mine_pseudo_negation.py`, `eval/build_minimal_pairs.py`) — same
`STOPWORDS` set, same lowercase-and-tokenize approach. A concept span is
the sorted tuple of significant words inside the scope window. Reusing the
identical normalization function across all three tools (lexicon mining,
pairs mining, assertion parsing) isn't just convenience — it's what makes
`normalized_concept_span` comparable across write-time and query-time
signatures in the first place. (Unchanged from the original doc.)

---

## 2. Consuming the pseudo-negation lexicon as an exception list

Source: `data/pseudo_negation_lexicon.txt`, 832 phrases mined from
`long_desc` only (`eval/mine_pseudo_negation.py`), each verified against
real FY2026 CMS text with code-count provenance. (Corrected from 1,337 —
see the session handoff's "Corrections to the July15 doc.")

**Load-time:** parser init reads the file once, parses out just the phrase
tokens (the `phrase | count` lines; the `example:` sub-lines are
provenance, not needed by the parser), builds `PSEUDO_NEGATION_PHRASES:
set[str]` — O(1) membership check.

**Consumption rule, applied only to `non-`-rooted candidate triggers**
(this is where the lexicon's value is concentrated — `non-Hodgkin`,
`non-pressure`, `nondisplaced`, etc.):

1. Extract the candidate `non-`/`nonX` compound token the same way
   `eval/mine_pseudo_negation.py`'s `_NON_RE` does (prefix regex, hyphen
   optional, chained hyphen segments, `elevation` continuation for
   `non-ST elevation`).
2. **Lexicon hit** → the token is a verified codeable concept. Skip
   trigger entirely; the concept it's attached to defaults to `AFFIRMED`
   and never enters the signature. This is the case for `non-pressure`,
   `non-Hodgkin`, `nondisplaced`, `non-ST elevation`, etc.
3. **Lexicon miss** (a `non-` compound the parser has never seen mined
   from real CMS text) → the parser does **not** guess. It cannot
   distinguish "a real lexicalized term the miner just didn't happen to
   catch" from "genuine negation of the following word." Per the
   fail-open principle (§3), this triggers an **unscopable-trigger**
   event: the whole query is marked "cannot confidently compute a
   signature," and the caller (query-time gate) is told to fall through
   to live rather than gate on a guess.

This is the intended purpose of the lexicon being *mined*, not
hand-written: the exception list is only as good as its coverage, and
coverage gaps fail safe (extra live calls) rather than fail dangerous
(wrong signature, wrong cache serve).

Non-`non-` roots (`without`, `absence`, `history of`, etc.) do not go
through this lexicon check — they were mined for phrase-level
*provenance/documentation* purposes, but their triggers in the live
parser are legitimate assertion signals in ordinary sentence position (a
query saying "without evidence of X" really is negating X; the pseudo-
negation risk is specific to `non-`'s prefix-attachment grammar, which is
why CMS's own tabular is full of lexicalized `non-X` disease names but not
full of lexicalized `history-of-X` disease names).

---

## 3. `is_servable(candidate, query_sig, query_role) -> (bool, reason)`

Exact predicate (specification, not implementation — no code is written
against the running app from this doc):

```
is_servable(candidate, query_sig, query_role):

    if candidate.flag_status == "flagged_unresolved":
        return (False, "flagged_unresolved")

    if candidate.similarity < CACHE_THRESHOLD:
        return (False, "below_threshold")

    if candidate.role is MISSING:
        return (False, "missing_role")
    if candidate.role != query_role:
        return (False, "role_mismatch")

    if candidate.assertion_sig is MISSING or candidate.assertion_sig == "UNPARSEABLE":
        return (False, "missing_assertion_sig")

    candidate_sig = frozenset(candidate.assertion_sig)   # deserialized from stored JSON
    if candidate_sig != query_sig:
        return (False, "assertion_mismatch")

    return (True, "servable")
```

`query_sig` and `candidate.assertion_sig` are both produced by the *same*
`compute_assertion_signature()` function (§ "settled constraints" —
write-side and query-side symmetry is non-negotiable). A signature is the
sorted set of `(normalized_concept_span, assertion_class)` for every
concept that resolved to something other than `AFFIRMED`. Two empty
signatures are equal (both fully-affirmed queries) and match by
`==` on the frozenset, same as any other pair.

`reason` is not decoration — it's the near-miss log's primary key (§4) and
the eval's failure-mode breakdown (§8).

---

## 4. Query-time: `n_results` 1→5, post-filter, near-miss log

`cache_lookup()` (currently `app.py:117-139`, `n_results=1`) changes to
`n_results=5`. All 5 (or fewer, if the collection has fewer entries) are
evaluated through `is_servable()` in similarity-descending order; the
first one that returns `(True, "servable")` is served. If none are
servable, the query falls through to live — same as a cache miss today.

**Post-filter, not a Chroma `where` clause**, because at 42 entries
(scaling to low hundreds) the full evaluation is free, and a `where`
clause would silently discard the near-misses this design depends on for
both the eval (§8) and production monitoring. Every query that reaches
`cache_lookup()` produces one log record, win or lose.

**Near-miss log schema** (JSON-lines, one record per query, append-only):

```json
{
  "timestamp": "2026-07-16T09:12:03",
  "query_text": "<raw query text — synthetic data only, no PHI risk>",
  "query_sig": [["ruq pain", "AFFIRMED-excluded"], ["cholecystitis", "UNCERTAIN"]],
  "query_role": "outpatient",
  "candidates": [
    {
      "db_id": "58",
      "similarity": 0.91,
      "servable": false,
      "reason": "assertion_mismatch",
      "candidate_sig": [],
      "candidate_role": "outpatient"
    },
    {
      "db_id": "93",
      "similarity": 0.89,
      "servable": true,
      "reason": "servable",
      "candidate_sig": [["cholecystitis", "UNCERTAIN"]],
      "candidate_role": "outpatient"
    }
  ],
  "served_db_id": "93",
  "fell_through_to_live": false
}
```

`query_sig` is shown with an illustrative in-signature entry only —
`AFFIRMED` concepts never actually appear in a real signature, they're
shown struck through here only to make the log human-legible about what
was excluded. This log **is** the eval data and the production monitor in
one artifact — exactly per the handoff's framing.

---

## 5. Write-time hook: `/api/scenarios` (POST) and `/api/cases/save` only

Confirmed against the code: `/api/query` (`app.py:404-449`) never calls
`cache_store()` — it only reads via `cache_lookup()`. The two write paths
are `save_scenario()` (`app.py:517-530`) and `save_case()`
(`app.py:734-781`), both of which call `cache_store(query, response,
db_id, title)`.

**`cache_store()`'s signature must extend to accept `role`.** Neither
current write endpoint receives a `role` field in its request body — only
`/api/query` does (transiently, never persisted). This is a real gap the
next implementation session has to close: the frontend's save flows need
to pass through whichever role was active when the response being saved
was generated. This doc specifies the contract, not the frontend change:

```
cache_store(query_text, response, db_id, title, role) -> bool

  assertion_sig = compute_assertion_signature(query_text)   # over the QUERY, not the response
  # ... existing has_parseable_codeset() guard, unchanged ...
  # ... existing upsert, metadata now also carries:
  #       "assertion_sig": json.dumps(sorted(assertion_sig)),
  #       "role": role,
```

Signature is computed over the **query** text (the clinical scenario
description), not the response — because gating compares a *future
query's* signature against what's stored, and the thing being compared
must be the same kind of text on both sides.

---

## 6. Backfilling `assertion_sig` + `role` over the 42 current entries

**`assertion_sig`: fully automatic, no human review needed.** The parser
is deterministic; run `compute_assertion_signature()` over each entry's
stored `document` field (the original query text — `cache_store()` upserts
`documents=[query]`, confirmed at `app.py:159-167`). If the parser hits an
unscopable trigger for a given entry, store the sentinel
`assertion_sig = "UNPARSEABLE"` rather than an empty signature — an empty
signature asserts "fully affirmed," which is a claim, not an absence of
information, and `is_servable()` must be able to tell the two apart
(§3's `missing_assertion_sig` branch treats `"UNPARSEABLE"` as MISSING).

**`role`: do not guess.** None of the 42 current entries have a recorded
role — punch-list #5 is exactly this: role was read at `app.py:247` and
never stored. Defaulting all 42 to `"outpatient"` (matching `/api/query`'s
own default) is tempting but wrong: if any of the 22 warmup-sourced or 20
live-case entries were actually generated in an inpatient or auditor
context, a silent default would misroute care-differentiated content — a
strictly worse failure than the current zero-role-awareness bug, because
it would look authoritative. **Backfill `role = "UNKNOWN"`** for all 42.
`is_servable()`'s `missing_role` branch (§3) then correctly refuses to
serve any of them until a human — Matt, RHIA — reviews and re-tags each
with its true role, or until the reload-and-save path (§7) organically
re-saves them with a real role attached. This is a business/data-quality
call, not a technical one, and is flagged here for confirmation rather
than assumed.

**Chroma `upsert()` merges metadata — do not omit, always overwrite
explicitly.** The backfill script (and every future `cache_store()` /
`flag_scenario()` call) must construct the full metadata dict as
`{**existing_metadata, "assertion_sig": ..., "role": ..., "flag_status":
...}` on every write. Omitting a key does not clear it — this is already
documented as a platform gotcha from this session's earlier work, and it
applies with extra force here: a backfill that *thinks* it's setting
`role="UNKNOWN"` but omits the key on a later unrelated update (e.g. a
title rename via `rename_scenario()`, `app.py:642-662`, which currently
only upserts `{"title": title}`) would silently leave the stale value in
place — or worse, if `rename_scenario()` is ever touched without this in
mind, it could wipe `assertion_sig`/`role` back to absent by only ever
merging a `title` key forward from an object that itself never carried the
new fields. Every metadata-writing call site needs an explicit full-object
spread going forward, not just the backfill.

---

## 7. The 20 live-case entries with no recorded role

Same treatment as §6: `role = "UNKNOWN"`, unservable under the new gate
until re-tagged. No forced migration is proposed. The handoff already
documents an existing organic mechanism — `loadCase()` populates the UI
from SQLite's stored text, and clicking Save Case again calls
`cache_store()`, overwriting the Chroma copy (this is how `sc_82`
self-healed mid-session in the July-14 work). Once `/api/cases/save` is
updated to accept and store `role` (§5), simply reloading and re-saving
each of the 20 cases — with whichever role is correct selected in the UI
at that time — naturally backfills `role` with zero special-case code. At
20 entries this is a low-cost, low-urgency cleanup task, not a blocker.

---

## 8. Eval plan

**Lead metric: `false_serve_rate` — target zero.** Defined as the
percentage of non-affirmed queries (queries whose computed `assertion_sig`
is non-empty) that a *guard-off* run serves an `AFFIRMED`-labeled cached
entry for. Reported alongside `hit_rate` (% of eval queries served from
cache at all) and `fall_through_rate` (% pushed to live specifically
*because* the guard blocked an otherwise-similarity-qualifying candidate)
— same three-metric shape used for the NCCI work.

**Test isolation — do not run this against the production `scenario_cache`
collection.** This eval seeds a cache with the "affirmed" member of each
pair, then queries with the "non-affirmed" member to see whether it gets
served — that's an assertion-mismatch stress test, not a read-only
measurement, and it must not touch the 42 real, human-reviewed production
entries. Use a throwaway ChromaDB collection (e.g.
`scenario_cache_eval_scratch`), created fresh per run, torn down after.
This follows the same rule already in force for this project: verify
against real data, but never against production for anything that writes.

**Data sources:**

1. **`eval/minimal_pairs.json`, `clean == true` pairs only, by default**
   (5,253 of 5,792). The `displaced` axis (5,220 clean) is the volume
   driver; `personal_history` (23), `family_history` (5 clean), and now
   `screening` (5) round out the non-fracture coverage — **`screening` is
   promoted from "informational only" to a real `false_serve_rate`
   contributor in this revision**, now that §1 gives it its own trigger
   class instead of leaving it unparseable. **The `complication` axis still
   contributes zero clean pairs** — every member is tagged `advisory`
   because the "with complications" side is a non-billable CMS category
   header, not a data-quality artifact of this mining effort. The eval must
   not silently exclude `complication` from its report, but must not count
   on it for `false_serve_rate` either; report it in a separate "advisory
   pairs, informational only" table. *(Secondary use, not for
   false_serve_rate:* the `complication` pairs are still useful as a
   **scope-precision** check on the parser specifically — "Crohn's disease
   ... without complications" should negate only the `complications`
   concept, not the whole `Crohn's disease` diagnosis. That's a
   parser-correctness assertion, not a cache-serving assertion, and belongs
   in a different eval table.)

2. **`eval/probe_results_20260715_065011.json`** (Task 0's 12 scenario
   pairs, 24 live calls) — re-purposed here not for their *codes* (already
   adjudicated in `eval/probe_findings.md`) but for their *query text*.
   Re-running `compute_assertion_signature()` over each of the 12 pairs'
   query text should produce a non-empty, *different* signature for the
   "2" member (A2, B2, C2, D2, E2, F2 — biopsy-negative, ruled-out,
   uncertain, personal-history, family-history/screening, non-pressure
   respectively) than for its "1" (affirmed) twin — with the sole
   deliberate exception of F2, where the correct signature is *empty*
   (pseudo-negation lexicon hit, §2) matching F1's empty signature.
   **This revision removes the previous ambiguity around D2**: under the
   reworked §1 scope model D2 now produces a concrete non-empty signature
   (it no longer hits the 6-word cap — see the worked example in the
   revision log below), so F2 is the *only* "2" member expected to be
   empty; every other "2" member is expected to be a real, non-empty
   `assertion_sig`, not merely "different, possibly `UNPARSEABLE`." This
   cross-validates the deterministic parser against the same ground truth
   Task 0 already established for the live model, independent of the
   minimal-pairs mining.

**Run matrix:** guard off / guard on, crossed with threshold 0.88 / 0.82
— four conditions, same eval data each time. The handoff's stated
hypothesis is that 0.88 was raised specifically because of negation
blindness, and a working guard might let it drop back to 0.82 (recovering
hit rate) while keeping `false_serve_rate` at zero. Report all four cells
in one table so "hit rate up, error rate down" is directly checkable
rather than asserted.

---

## 9. `flagged` semantics — July-8 item confirmed wrong, corrected proposal

**Confirmed against the current code** (`app.py:666-716`,
`flag_scenario()`): a correction provided → the Chroma entry is
**rewritten** in place (`cache.upsert(..., metadatas=[{**existing[...],
"response": new_response, "flagged": "1"}])`, `app.py:694-702`) and
survives. No correction provided → the Chroma entry is **deleted**
(`cache.delete(ids=[doc_id])`, `app.py:711`) and can never be served
again. Therefore: **every `flagged=1` entry that still exists in
`scenario_cache` today is, by construction, a corrected entry** — the
*most* trustworthy content in the cache, not content to filter out. The
July-8 roadmap item ("wire `flagged` into `cache_lookup` as a filter")
would have excluded exactly the entries most worth serving. It is wrong
as written and should be struck, not implemented.

**Proposed corrected semantics**, replacing the bare `"flagged": "1"`
string with an explicit tri-state `flag_status` metadata field:

| `flag_status` | Meaning | Servable? |
|---|---|---|
| *(absent)* | never flagged | subject to normal gate (§3) |
| `"corrected"` | flagged, correction applied, rewritten in place | yes, subject to normal gate — this is the high-confidence case |
| `"flagged_unresolved"` | flagged, no correction given | **no**, unconditionally (`is_servable()` §3's first check) |

The existing eviction-on-no-correction behavior already prevents an
unresolved-flag entry from being served *today*, by removing it from
Chroma entirely — but that protection has a gap: `scenarios.db` still
carries `flagged=1, correct=''` for that row, and the already-documented
"reload + save" mechanism (§7) means a coder could reload that exact case
and click Save again without truly fixing anything, which would call
`cache_store()` and silently **re-insert** the same bad content — the
eviction would have been undone by a completely unrelated user action that
never consulted the flag at all.

**Closing that gap requires `cache_store()` to check SQLite's
`flagged`/`correct` columns before writing**, not just Chroma's state:
if `scenarios.flagged == 1 AND scenarios.correct` is empty for the
`db_id` being cached, refuse the write — same loud-refusal pattern
already used for the missing-CODESET guard (`app.py:153-156`), logging
why, returning `False`, never raising. This makes the unresolved-flag
protection defense-in-depth (write-time refusal *and* query-time
`flag_status` check) rather than relying on a single eviction call that a
later, unrelated save can undo.

---

## Summary of what the next session implements (not this doc)

1. `compute_assertion_signature()` — the parser itself (§1, §2).
2. `is_servable()` (§3) wired into `cache_lookup()` with `n_results=5`
   and the near-miss log (§4).
3. `cache_store()` extended to accept and store `role`, plus the
   SQLite-`flagged`-aware write-time refusal (§5, §9).
4. `flag_scenario()` updated to write explicit `flag_status` values
   instead of the bare `"flagged": "1"` string (§9).
5. One-time backfill script: `assertion_sig` for all 42 (automatic),
   `role = "UNKNOWN"` for all 42 (deliberately not guessed) (§6).
6. `eval/` scripts for the run matrix in §8, against a scratch Chroma
   collection, never production.

None of the above is written yet — as of the original doc. **`negation.py`
and `tests/test_negation.py` are now written and 38/38 passing against the
*pre-revision* §1** (see the revision log below for what changes on
re-run). `is_servable()`/`cache_store()`/`flag_scenario()`/the backfill
script/the eval scripts are still not written.

---

## Revision: scope-termination model reworked (same day, second pass)

Triggered by four problems `negation.py`'s first implementation surfaced
against real probe/eval data: D2 hit the 6-word cap and aborted to
`UNPARSEABLE`; E2's negation-adjacent comma let an unrelated clause
("patient asymptomatic") bleed into a `FAMILY_HISTORY` span; `screening`
had no trigger class at all despite being a real minimal-pairs axis;
`resolved` was forward-only despite real usage being passive-voice like
`ruled out`. The first three all trace back to the same root cause — comma
was overloaded to mean both "this is a list, keep going" and "nothing
special, just a pause," with nothing in the original rules to tell those
apart. Widening the cap to rescue D2 would have made E2 worse (a wider cap
just lets more of the unrelated clause get swept in); narrowing comma
handling to fix E2 without addressing the cap would have re-broken the
explicit list example (`"no nausea, vomiting, or diarrhea"`). The fix
adopted instead: decide once, per trigger, whether `and`/`or` appears
anywhere before the next real terminator. If it does, the text is a list
and the original comma-splits-into-spans behavior is unchanged. If it
doesn't, the first comma becomes a real boundary — because in that case,
by definition, nothing downstream connects back to the trigger.

### Every rule changed, and why

- **Comma is no longer unconditionally "pass-through."** New two-pass
  model: Pass 1 finds the outer bound (sentence-end/clause-reset word,
  same as before); Pass 2 checks whether `and`/`or`/`and/or` appears
  anywhere in that span. If yes, commas inside still split into list-spans
  (unchanged). If no, the first comma becomes the window's real end. *Why:*
  this is the only way to let D2/E2 both resolve correctly without
  touching the cap — see the coupling explanation above.
- **The 6-word cap's stated purpose narrowed, value unchanged (still 6).**
  It used to guard against "malformed/run-on input" in general; now that
  ordinary clause-mode prose self-terminates at the first non-list comma,
  the cap's practical job is almost entirely long-enumerated-list
  protection (list mode is the one case a comma still doesn't bound
  anything). *Why:* stated so a future reader doesn't wonder why the cap
  "never fires anymore" on ordinary prose — it isn't broken, its job
  shrank on purpose.
- **`SCREENING` added as a sixth assertion class**, with its own trigger
  phrases (`encounter for screening for`, `screening for`, bare
  `screening`) and a precedence slot between `UNCERTAIN` and
  `FAMILY_HISTORY`. *Why:* `minimal_pairs.json`'s five axes map 1:1 onto
  assertion classes except this one — `personal_history`→`HISTORICAL`,
  `family_history`→`FAMILY_HISTORY`, but `screening` had nowhere to go,
  silently making those 5 clean pairs unusable for `false_serve_rate`.
- **`resolved` moved from the plain forward-only trigger table into the
  same bidirectional-detection mechanism as `rule out`/`ruled out`** —
  check backward for a concept first, forward only if backward finds
  nothing. Unlike `rule out`, the class does not flip by direction (always
  `HISTORICAL`) — only which side of the trigger the concept is found on
  changes. *Why:* real usage ("Pneumonia, resolved.") is passive-voice with
  the concept before the trigger, which the old forward-only rule could
  never see.
- **Backward-voice detection gained a bounded filler-skip** (up to 3
  tokens: `,`, `is`, `was`, `are`, `were`, `has`, `have`, `been`, `being`)
  before it starts collecting the concept. *Why:* this was actually
  already implied by the *original* doc's own `.{0,15}` character
  allowance for `rule out` — this rewrite discovered that allowance was
  never satisfiable under a zero-gap backward scan, and "Pneumonia,
  resolved." needs exactly this gap (a comma sits directly between the
  concept and the trigger). Fixing it for `resolved` fixes the same latent
  gap for comma-adjacent `ruled out` phrasing too (e.g. "MI, ruled out."),
  which was untested but equally broken before.

### Expected parse result per issue, under the new rules

**1. D2** — `"Personal history of malignant neoplasm of right breast, no
current disease."` No longer `UNPARSEABLE`. `"personal history of"`'s
outer bound is the sentence-ending period; no `and`/`or` appears before
it, so clause mode applies and the first comma (after "breast") becomes
the window's real end — leaving `"malignant neoplasm of right breast"` (4
significant words, nowhere near the cap). Separately, `"no"` is its own
independent trigger match over `"current disease"` (unaffected, no comma
in its own window). Result:
`{(("breast","malignant","neoplasm","right"), "HISTORICAL"),
(("current","disease"), "NEGATED")}` — non-empty, as originally intended,
with no cap involved at all.

**2. E2** — `"Family history of colon cancer in father, patient
asymptomatic. Procedure: Screening colonoscopy."` `"family history of"`'s
outer bound is the first sentence's period; no `and`/`or` before it, so
clause mode applies and the comma after "father" ends the window at
`"colon cancer in father"` — `"patient asymptomatic"` is now correctly
excluded (no trigger covers it at all). Separately, the new bare
`"screening"` trigger fires on `"Screening colonoscopy"` in the next
sentence. Result:
`{(("cancer","colon"), "FAMILY_HISTORY"), (("colonoscopy",), "SCREENING")}`
— the comma-bleed is gone, and this is also the first case exercising the
new `SCREENING` class end-to-end.

**3. Screening (standalone example)** — `"Encounter for screening for
colorectal cancer, no symptoms."` `"encounter for screening for"` (the
4-token form) fires; outer bound is the period; no `and`/`or`; the comma
after "cancer" ends the window at `"colorectal cancer"`. Separately `"no"`
fires over `"symptoms"`. Result: `{(("cancer","colorectal"),
"SCREENING"), (("symptoms",), "NEGATED")}`.

**4. Resolved (two examples, both directions)** —
`"Pneumonia, resolved."`: backward scan from `"resolved"` skips the
leading comma (filler), finds `"pneumonia"`, stops at start-of-text.
Result: `{(("pneumonia",), "HISTORICAL")}`.
`"Resolved pneumonia noted on follow-up exam."`: backward scan from
`"resolved"` finds nothing (start of text, no filler even to skip), falls
forward: scope after `"resolved"` up to the period is `"pneumonia noted on
follow-up exam"` (5 significant words after stopword-stripping "on"),
under the cap. Result: `{(("exam","follow","noted","pneumonia"),
"HISTORICAL")}` — one merged span, since nothing splits it (no comma, no
and/or). Both directions land on `HISTORICAL`, confirming the "same class
either way" design intent.

### Which of the 38 existing tests get a different expected value

Re-running the current 38 against the revised rules: **36 are unaffected —
same computed signature, same pass/fail.** None of the pseudo-negation,
rule-out/ruled-out (no-comma forms), precedence, clause-reset, or
list-continuation tests touch a comma inside a *forward* trigger's own
window in a way the new rule changes, and none use `screening` or
`resolved`-with-a-gap. Two have a genuinely different underlying value
(though both still pass, since neither test asserts the exact signature
content — only non-equality with the "1" twin):

- **`test_probe_pair_non_affirmed_member_differs_from_affirmed_twin[D]`** —
  D2 changes from the string `"UNPARSEABLE"` to the concrete frozenset
  shown above. Still `!= D1`'s empty set, so the test still passes, but
  the value is fundamentally different — worth a new dedicated assertion
  on re-run (e.g. `assert sig(D2) != "UNPARSEABLE"`) rather than leaving
  this invisible.
- **`test_probe_pair_non_affirmed_member_differs_from_affirmed_twin[E]`** —
  E2 drops the `(("asymptomatic","patient"), "FAMILY_HISTORY")` span and
  gains `(("colonoscopy",), "SCREENING")`. Still non-empty and `!= E1`, so
  the test still passes, but again the value changed and deserves its own
  assertion on re-run.

**Not in the 38 at all — new coverage needed, not updated coverage:**
`screening` has zero existing tests (the class didn't exist), and
`resolved` has zero existing tests (only `rule out`/`ruled out` were
tested). Both need new test functions on re-run, not modifications to
existing ones.

No code was written or touched for this revision — `negation.py` and
`tests/test_negation.py` are unchanged, still reflecting the pre-revision
rules, pending your approval.

## Forward correction — 2026-07-31

The trailer above ("No code was written or touched for this revision") was
accurate when written and is now partially superseded. Corrected forward, not
rewritten:

- `negation.py` HAS changed. Commit `54d572f` (2026-07-29) added an optional
  `cap_flag` out-param to `_backward_scope()`; the backward branch of
  `compute_assertion_signature()` threads it and sets `cap_fired` on truncation,
  reaching the shared `if cap_fired: return UNPARSEABLE`. This resolves the
  forward/backward asymmetry described above in favor of symmetry. Both
  `_find_triggers()` call sites pass no flag (default None) and are unaffected.
- Regression test `eval/test_backward_cap_unparseable.py` was added by the same
  commit (3 cases: backward over-cap, forward over-cap, under-cap negative
  control). Re-run 2026-07-31: PASS 3/3, exit 0.
- `tests/test_negation.py` is STILL unchanged (last touched `46c20c3`). The new
  test functions this document calls for — `screening` and `resolved` — do not
  exist. Both classes ARE implemented in `negation.py` (SCREENING triggers at
  lines 122-124; `resolved` handled via bidirectional-voice, see line 134).
  Untested, not unbuilt. This remains open.

## Forward correction — 2026-08-01

The 2026-07-31 correction block above states that the `screening` and `resolved`
test functions "do not exist" and that this "remains open." **That is wrong.**
Corrected forward, not rewritten:

- The tests exist, and always did. `tests/test_negation.py` contains seven dedicated
  functions: `test_resolved_backward_voice_with_filler_skip_comma`,
  `test_resolved_forward_voice_when_nothing_precedes`,
  `test_resolved_both_directions_same_class`,
  `test_resolved_predicative_voice_has_filler_skip_too`,
  `test_screening_for_phrase_is_screening_class`,
  `test_bare_screening_word_triggers_screening_class`,
  `test_screening_precedence_below_uncertain` — plus
  `test_probe_pair_e2_drops_comma_bleed_gains_screening_span`.
- **Why the prior block got it wrong:** "last touched `46c20c3`" is literally true, and
  was read as meaning the file predates the screening/resolved work. In fact `46c20c3`
  is the commit that INTRODUCED these tests. Two true facts, one false conclusion
  joining them.
- **Where the underlying claim came from:** lines 676-677 of this document state that
  `screening` and `resolved` have zero existing tests. That was a design-time statement,
  accurate when written pre-implementation, and was later read as a statement of current
  state. Design-time "needs coverage" notes in this document should not be read as
  current-state claims without checking the test file directly.
- Verified 2026-08-01 before any change this session: `python3 -m pytest
  tests/test_negation.py` → **45 passed**, exit 0. Pure parser, no service, DB, or
  ChromaDB.

**What WAS genuinely missing, and is now closed (2026-08-01):**

- The 2-token `("screening", "for")` trigger (`_RAW_TRIGGERS` index 21) had no test —
  only the 4-token and bare 1-token forms did. Added
  `test_screening_for_two_token_phrase_is_screening_class`.
- `SCREENING` precedence was asserted only structurally, via `PRECEDENCE.index()`
  comparisons; the existing test's own comment acknowledges it is "not a forced
  collision from real data." Added two behavioral tests:
  `test_screening_loses_to_negated_on_same_span` ("No screening for colorectal cancer."
  → `NEGATED`) and `test_screening_loses_to_uncertain_on_same_span` ("Possible screening
  colonoscopy." → `UNCERTAIN`). Both confirm precedence resolution on a single contested
  span. The structural test is retained — it guards the table against reordering, which
  is complementary, not redundant.

**Deliberately NOT tested, with reason:** the longest-first trigger ordering described
at `negation.py:120-121` is real in `_RAW_TRIGGERS` (indices 20/21/22) but is
**behaviorally unobservable** through `compute_assertion_signature()`. Probed
2026-08-01: "Screening for colorectal cancer." and "Encounter for screening for
colorectal cancer." both return
`frozenset({(("cancer","colorectal"), "SCREENING")})` — identical, because the extra
leading tokens fall out of the span regardless of which trigger matched. A
"longest-first" assertion would therefore pass whether or not the ordering were correct.
`test_screening_trigger_lengths_converge_on_same_signature` locks in the convergence
instead, and is explicitly the weaker claim: it compares two calls rather than asserting
a literal, so it would still pass if both sides broke identically.

Post-change verified 2026-08-01: **49 passed**, exit 0.
`eval/test_backward_cap_unparseable.py` re-run same session: PASS 3/3, exit 0.
