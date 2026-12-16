# MedCode AI

A local coding-assistant for medical claims: it takes a clinical scenario, retrieves
candidate ICD-10-CM and CPT codes, drafts an assignment with rationale, and runs
deterministic checks on the result before a coder sends the claim out. It is built
around the failure mode that actually costs an ambulatory surgery center (ASC) money —
a claim denied for a non-specific or unbillable code — rather than around chat quality.

It was written by a working ASC coder (RHIA-certified) as a portfolio project, so the
domain framing is deliberate: the interesting decisions here are about *coding rules*,
not about the LLM. The model drafts; the deterministic layer is what you can trust.

---

## The problem it solves

In an ASC, the first-listed diagnosis and every procedure line have to be coded to the
specificity the payer requires, or the claim bounces. Two of the most common,
most avoidable denials are:

- **A category header submitted as if it were billable.** `M16` ("Osteoarthritis of
  hip") or `S72` ("Fracture of femur") are real ICD-10-CM codes, but they are *headers* —
  you cannot bill them. They require more characters (site, laterality, encounter) before
  they resolve to a billable leaf like `M16.11` or `S72.90XA`. A coder who submits the
  header gets a guaranteed denial.
- **Two procedure codes that CMS says can't be billed together** (an NCCI PTP edit), or a
  single code billed with more units than allowed (an MUE overage).

A general-purpose LLM will happily produce a plausible-looking codeset that contains
exactly these mistakes. MedCode AI uses the model for the parts models are good at —
reading the scenario, proposing candidates, explaining rationale — and then validates the
output against the current ICD-10-CM code set (FY2027) and the CMS NCCI tables before a human signs off.

---

## Architecture

```
Browser (single-page UI, templates/index.html)
    │  POST /api/query  {message, role, model, output_format, history}
    ▼
Flask (app.py)
    │
    ├─ 1. cache_lookup()  ──►  ChromaDB: scenario_cache
    │        semantic match (cosine ≥ 0.88), then post-filtered by
    │        assertion signature + role.  Hit ⇒ return cached response.
    │
    └─ 2. live_answer()  (on cache miss)
             ├─ retrieve_codes()  ──►  ChromaDB: icd10cm_2027   (RAG, top-12, by meaning)
             │                    ──►  codesearch.py: the words of the question over
             │                         every title (up to 8 more), each code marked
             │                         if it changed on October 1, 2026
             ├─ assemble prompt   (role prompt + format prompt + retrieved codes)
             ├─ Anthropic API  ──►  Claude (Sonnet, Opus or Fable)
             │    or a local model server (OpenAI-compatible)  ──►  a model ticked in Settings
             ├─ validate_codeset_billability()  ──►  ChromaDB: icd10cm_2027
             │        flags header / unverified DX codes (advisory)
             └─ change notes  ──►  codesearch.py (the CDC's addenda file)
                      a DX code deleted or turned into a header on October 1, 2026
                      gets a note with the new codes whose titles match the question

Deterministic checks available to the UI, independent of the model:
    /api/children/<code>   structural drill-down     ──► in-memory prefix-child index
    /api/ncci/check        PTP bundling + MUE limits  ──► SQLite: ncci.db
    /api/code/<code>       single-code lookup         ──► ChromaDB: icd10cm_2027

Persistence:
    SQLite: scenarios.db   saved cases / scenario library (source-tagged)
```

**Stack, as configured on disk:**

- **Flask** (`app.py`, ~1,180 lines) serving a single-page UI (`templates/index.html`,
  ~3,090 lines). Runs on port 5000 under a long-lived systemd service.
- **ChromaDB** (persistent, local) with two production collections:
  - `icd10cm_2027` — the full ICD-10-CM FY2027 code set (October 1, 2026 release;
    **98,403** codes, of which **74,879** are billable; `ingest.py` checks both counts). Embedded with
    `sentence-transformers` `all-MiniLM-L6-v2`. Used for RAG retrieval, single-code
    lookup, and billability validation.
  - `scenario_cache` — embedded past queries + their responses, for the semantic cache.
- **SQLite**, two databases:
  - `scenarios.db` — the saved-case / scenario library (`scenarios` table).
  - `ncci.db` — CMS National Correct Coding Initiative data: `ptp_edits`
    (**2,633,389** procedure-to-procedure edit rows, **1,728,585** currently active) and
    `mue_edits` (**15,162** medically-unlikely-edit unit caps). Row counts and the ingest
    date are recorded in the `ncci_meta` table.
- **Claude via the Anthropic API.** The model IDs are pinned in `model_select.py`, one
  per Anthropic entry of the model picker in the top bar, each the current model of its family: Opus
  (`claude-opus-5-5`) by default, Sonnet (`claude-sonnet-5-5`) or Fable
  (`claude-fable-5-2`) when selected. Every question is asked at the effort level
  `high`. All three models think before they answer and the thinking counts toward
  the output limit, so all three have the same limit of 16,000 tokens. A reply's
  answer is read from its text blocks, since thinking blocks can stand before them.
  A question the semantic cache already holds is answered from the cache, whichever
  model is picked, except that an answer saved from a local model is served only to that
  same local model; every cached answer says which model wrote it. (Note to future self:
  the IDs and the effort level are in one place and worth bumping when newer models ship.)
- **Or a local model server**, optional: any server that speaks the OpenAI-compatible
  Chat Completions API, such as Ollama on the same machine. See *Choosing a provider*.

### A query, end to end

1. The browser POSTs the scenario to `/api/query` with a role (`outpatient` / `inpatient`
   / `auditor`) and an output format.
2. `cache_lookup()` embeds the query and pulls the top 5 candidates from `scenario_cache`.
   Similarity alone is not trusted — each candidate is post-filtered through
   `is_servable()`, which requires the cached entry's **assertion signature** (a
   negation/affirmation fingerprint from `negation.py`) and **role** to match. Every
   lookup, hit or miss, writes one line to a near-miss log. A cache hit returns
   immediately.
3. On a miss, `live_answer()` runs RAG: `retrieve_codes()` pulls the top-12 semantically
   relevant ICD-10-CM codes (each tagged billable vs. header) and injects them into the
   prompt, alongside a role-specific system prompt and a format-specific structure prompt.
4. Claude returns a structured response ending in a machine-parseable `CODESET:` block
   (`DX:` / `CPT:` lines).
5. `validate_codeset_billability()` parses that block and looks each `DX:` code up in
   `icd10cm_2027`, attaching advisory flags (see below). The response, flags, and cache
   metadata go back to the UI.

---

## Design decisions worth reading about

### ICD-10-CM codes are stored dotless as the key

The CDC distributes codes without the display dot (`M1612`, not `M16.12`), and that dotless
form is what the app stores and keys on in ChromaDB. Every lookup normalizes by stripping
dots before hitting the collection, and a `_dotify()` helper re-inserts the dot for display
(after the third character). Keeping one canonical key form removes an entire class of
"is it `M16.12` or `M1612`?" mismatch bugs, and it matches the source data instead of
fighting it.

### The parent rule is the longest existing stored-id prefix — not "+1 character"

The child-drill-down feature needs to know each code's parent. The obvious rule — "parent
is this code minus its last character" — is **wrong**, and quietly so.

ICD-10-CM uses `X` as a 7th-character placeholder, which creates gaps in the length ladder.
Codes are stored dotless, so length is counted on the dotless form. `S72.21XA` (dotless
`S7221XA`, 7 characters) has no stored `S7221X` row; its real parent is the 5-character
dotless `S7221`, shown as `S72.21` — a two-character jump. A naive "minus one char" walker
dead-ends at the non-existent `S7221X` rung and reports zero children.

The actual rule: **a code's parent is the longest proper prefix that is itself a stored
code.** This was not a theoretical concern — **11,153** codes in the FY2027 set have exactly
this length-ladder gap, and in **100%** of those cases the missing intermediate rung ends in
`X` (measured on the FY2027 order file the `icd10cm_2027` collection is built from; first
measured as 11,125 against the FY2026 collection). A "+1 char" implementation would have
silently dropped all 11,153 from the tree.

### The billable ⟺ terminal-leaf invariant, and what the UI builds on it

In this code set, two properties turn out to be equivalent across **all 98,403 codes, with
zero exceptions** (measured on the FY2027 order file; first measured against all 98,186
codes of the FY2026 collection, with the same result): a code is
**billable if and only if it is a terminal leaf** (has no children), and a code is a
**header if and only if it has at least one child**.

The drill-down UI depends on this duality holding exactly. The collapse rule is: if *every*
child of a code is billable, render a single labeled **picker** (e.g. `S72.21` → its 16
encounter-type leaves); otherwise render a **row-list** where billable children are
copy-only leaves and header children get their own nested drill arrow. Because the rule
keys on composition (are all children billable?) rather than on depth or chapter, it
behaves correctly whether the branching axis is 5th-character laterality (`M16.1` →
`.10`/`.11`/`.12`) or 7th-character encounter (`S72.121` → `A`…`S`).

### Billability validation is advisory — it never changes a code

`validate_codeset_billability()` can rule a `DX:` code `header` (found, not billable),
`unverified` (not found in the FY2027 set at all), or pass it silently. When it flags
something, the UI drops the confidence pill to "review recommended" and surfaces the
reason — **but it never rewrites, substitutes, or suppresses the model's code.** The coder
decides. An assistant that silently "corrects" a code is worse than useless in a billing
context: it hides exactly the judgment call a certified coder is there to make. The tool's
job is to make the header visible, not to guess the right leaf.

(One deliberate non-feature that lives in the commit history: an `rstrip('X')` "retry" that
would collapse an unmatched code onto an ancestor by stripping trailing `X`s. It was
removed and stays removed — **0** of the 74,879 billable codes of FY2027 (and of the 74,719
of FY2026) end in a literal trailing
`X`, so the retry could only ever map a malformed code onto a header, mislabeling likely
garbage as a plausible category instead of flagging it `unverified`.)

### CPT descriptions come from the model's own output, not a local table

CPT is AMA-licensed. This project does not redistribute the CPT descriptor set, so the
local database does not carry real CPT long descriptions. Instead, the frontend parses CPT
descriptions out of the **model's own `## Quick Reference` table** in each response
(`parseQuickReferenceDescs()`), and uses those for display and for the code chips. This
keeps the repo clear of licensed descriptor text while still showing the coder a readable
description — the model already had to state it to do the work. (The same constraint is why
`icd10cm_2027` is ICD-only: ICD-10-CM is public-domain CDC data; CPT is not.)

---

## What's verified vs. what isn't

This project's credibility depends on being honest about that line.

**Verified (measured on disk):**
- The structural facts above — 98,403 codes, 74,879 billable, 11,153 X-placeholder
  length-ladder gaps (100% ending in `X`), and the billable⟺leaf invariant holding with
  zero exceptions — were measured on the FY2027 order file the `icd10cm_2027` collection is
  built from. They were first measured directly against the FY2026 collection
  (`icd10cm_2026`: 98,186 codes, 74,719 billable, 11,125 gaps) in an isolated read-only
  process.
- The NCCI tables are populated: 2,633,389 PTP rows / 1,728,585 active, 15,162 MUE rows.
- The drill-down UI (mixed row-list, picker collapse on both the laterality and encounter
  axes, the longest-prefix parent rule across an X-placeholder gap, and the advisory-flag
  gating) was exercised in-browser against a running instance.
- The semantic cache's assertion-signature + role guard, and its near-miss logging, are in
  the request path (`cache_lookup()` / `is_servable()`).

**Not verified / explicit limits:**
- **There is no measured coding-accuracy benchmark.** Nothing here claims a denial-rate
  reduction or a code-assignment accuracy number, because none has been measured on a real
  claim sample. The value proposition is the deterministic checks catching a known class of
  error, not a headline accuracy figure.
- The billability flags are only as current as the ingested FY2027 code set, and the NCCI
  findings are the Medicare/Medicaid standard — commercial payers usually but do not
  universally adopt NCCI edits, and some MUE values are unpublished. Findings should be read
  as "likely per NCCI," not a guarantee for every payer.
- One reload-path branch (rendering a *persisted* header flag on a reloaded saved case) has
  been verified by code review but not yet exercised end-to-end in the browser.

Development was tracked in a dated engineering log — decisions made, alternatives tried
and rejected, open items carried forward — kept alongside the code but not published here.

---

## Screenshots

![Drill-down picker: Z98.89 category header expanded into its billable children](docs/images/drilldown-picker-z9889.png)

*A live response flagging `Z98.89` as a category header. Expanding the flag lists every child
of the category — `Z98.890` and `Z98.891` — so the coder picks the one the documentation
supports. The Quick Reference table above shows bundled CPT codes struck through as DO NOT
BILL. Header flags fire where ICD-10-CM offers no billable "unspecified" leaf; for most vague
documentation the model returns a valid unspecified code directly (`M16.9`, `M17.9`), so the
flag is a targeted correction rather than a routine one. Excerpted from a longer response.*

![The model picker in the top bar, set to a local model](docs/images/main-model-picker.png)

*The model picker in the top bar: Sonnet, Opus and Fable for Anthropic, then the local
models ticked on the Settings page (here `qwen3:4b`). The words beside it say where the next
question goes; the section Choosing a provider has the details.*

![The Settings page with the local model server section](docs/images/settings-local-server.png)

*The Settings page: the Anthropic API key (none saved in this picture), the local model
server with the model ticked from the list the server gave and its context length, the
values the coding assistant opens on, and the pipeline's effort and spending limits.*

![One stored case of medcode-eval's final run on the Pipeline page](docs/images/pipeline-case-c-ophtho-002.png)

*The Pipeline page for `c-ophtho-002`, one of the 30 Part C cases of medcode-eval's final
pipeline run, shown as stored: the note with the passage the final code rests on marked,
the first answer (`H40.1133`, a stage the note does not state) and the final code after the
lookups (`H40.1130`, the gold), the dropped code with its reason, the drafted provider query,
the review points and the lookups.*

These three pictures were made with a headless browser from the code in this repository,
with no saved cases, no API key and a stand-in local model server; the stored case is
medcode-eval's own record.

---

## The Pipeline screen

The app has a second page, `/pipeline`. It shows the stored run of the pipeline
from [medcode-eval](https://github.com/mdzAI14/medcode-eval), a separate
repository by the same author: a test set that measures how language models
handle ICD-10-CM coding, and a pipeline that takes a note to codes with the
passage of the note each code rests on, provider queries and review points.
The page lists that run's synthetic test cases and shows each one: the note
with every evidence passage marked, the model's first answer, the final codes,
what was dropped and why, the drafted queries, the review points and the gold
codes.

The pages of the stored run only read. They call no model and write nothing.
They use the medcode-eval package for three things (loading the case files,
testing that a passage stands in the note word for word, and looking up code
titles) and read everything else from that repository's files.

Two things to know:

- The run it shows is on ICD-10-CM FY2027 (October 1, 2026 release), the
  code set the coding assistant on the main page looks codes up in too.
- It needs a checkout of medcode-eval (v0.3.0 or later) on the same machine.
  Set `MEDCODE_EVAL_DIR` to that folder, for example in `.env`. Without it the
  page says what is missing and the rest of the app works as before.

To look at the stored run alone, with no API key and no databases:
`MEDCODE_EVAL_DIR=/path/to/medcode-eval python3 pipeline_screen.py --port 5001`,
then open http://127.0.0.1:5001/pipeline.

### Run a note

The same page has a box for a note of your own. Paste a synthetic note, tick
the line that says it is synthetic, and the note goes through medcode-eval's
pipeline: a first answer, the rules check, the check of every code against the
note with lookups in the code set's files, and drafts of provider queries. The
result is a page like a stored case's, without a gold answer: nothing on it is
scored.

This part calls a model and costs money, so it has limits:

- The model is that of the stored run (`claude-opus-5-5`), called with this
  app's own key (`ANTHROPIC_API_KEY`). One setting is a choice on the page,
  the effort: `high`, which is ticked when the page opens, or `medium`, as
  the stored run was measured. A run at `high` lets the model think longer
  and costs more; it is not a repeat of that measurement, and its page says
  so. Every run's page and the list of runs show the effort it was made at.
- One note may cost up to its limit, 0.75 USD to begin with, and all notes
  started in one calendar month together up to the monthly limit, 5.00 USD
  to begin with. A run stops
  before a request that could pass the note's limit, and a note is not
  started unless its whole limit still fits under what is left of the month.
  The monthly limit is changed on the page itself or on the Settings page,
  from 0 to 50.00 USD (0 switches the runs off); the limit for one note on
  the Settings page, from 0.75 to 3.00 USD. The values saved there are kept
  in the runs folder. The count starts again at nothing on the first of each month, by
  this machine's date; the page shows what this month and all notes together
  have cost. `MEDCODE_PIPELINE_NOTE_USD` changes the limit for a note, and
  `MEDCODE_PIPELINE_MONTH_USD` the monthly limit the page starts with. A run
  made before months were counted carries no month and counts in the
  all-time sum only.
- Synthetic notes only, never a real patient's. The page cannot check that;
  the rule is the user's to keep. A note that is one of medcode-eval's own
  test cases is refused.
- Diagnosis codes only, for ICD-10-CM FY2027.
- One note at a time, and only from the app's own pages.
- What a run writes (the note, the record, the text of the model's replies
  and the ledger of its cost) stays in `pipeline_runs/` beside the app, which
  git ignores; `MEDCODE_PIPELINE_RUNS_DIR` names another place. Nothing is
  written into medcode-eval.

The coding assistant on the main page has the same thing as a button. Under
an answer, **Pipeline** opens a small box that sends the text that answer
replied to through the pipeline, after the same tick, at the effort set on
the Settings page (`high` to begin with) and under the same limits. The box then shows the final codes with their
passages, any provider queries and a link to the run's full page. Nothing
runs by itself: every run is one tick and one click. The two can differ in
what they find; both work in ICD-10-CM FY2027.

The open case stays when you leave the main page for the Pipeline page or
the Settings page and come back, or reload it: the conversation, its codes
and the summaries of its runs are kept for that browser tab until New Case
(or until the tab is closed). Nothing of it leaves the browser.

### Settings

`/settings` (the ⚙ Settings button in the top bar) holds the values the app
opens on, in one form with one Save button:

- for the coding assistant: the output format, the coder role and the model
  the main page opens on, and goes back to at New Case. A case that is open
  keeps what it has;
- for the Pipeline: the effort a run starts on (also what the Pipeline
  button under an answer sends), the monthly limit and the limit for one
  note.

Above that form, two sections of their own: the Anthropic API key (see *Setup
and run*) and the local model server (see *Choosing a provider*).

Every value is checked before anything is saved; if one cannot be taken,
nothing is saved and the page says why. The first four are kept in
`settings.json` beside the app (`MEDCODE_SETTINGS_FILE` names another
place), the two limits beside the runs; git ignores both. Without a saved
value the app opens as it always has: Full detail, Outpatient, Opus, effort
`high`.

## Choosing a provider

The coding assistant is answered by Anthropic's models or by a model on a local model
server. Pick one in the model picker of the top bar; the words beside it say where the
next question goes.

| | Anthropic | Local model server |
|---|---|---|
| Needs | an Anthropic API key (Settings, *API key*) | a server that speaks the OpenAI-compatible Chat Completions API: Ollama, LM Studio, the server of llama.cpp and others |
| Costs | billed by Anthropic for each question | nothing per question; your computer's time |
| Where the question goes | to Anthropic's API | to the server's address; with the default address it stays on this machine |
| Models | Sonnet, Opus and Fable, pinned in `model_select.py` | the ones you tick on the Settings page, from the list the server gives that day |

To set up a local model with Ollama: pull a model with Ollama (`ollama pull` and its
name), open ⚙ Settings, and under *Local model server* keep the address
`http://127.0.0.1:11434/v1` (Ollama on this machine), click **Ask the server for its
models**, tick one or more and click **Save the local server**. The ticked models join
the picker. The address, the ticked models and the context length are kept in
`providers.json` beside the app (`MEDCODE_PROVIDERS_FILE` names another place); git
ignores it. No key is sent to the local server, and this app's Anthropic key is never sent
there.

Things to know:

- **A small local model is for trying the app, not for coding that has to be right.** It
  lets you use the app without a key, or keep what you ask on your machine. On the
  companion test set medcode-eval, a 4-billion-parameter model run this way was exact on
  none of the 30 cases of its Part C. On a computer without a graphics card one answer
  can take minutes.
- **Context length.** Ollama gives a model a context of 4096 tokens unless told
  otherwise, and it leaves out what does not fit without saying so. The app's own
  instructions take about a thousand of those tokens, and a long note or a long
  conversation can fill the rest. Give the server a longer context (for Ollama run as a
  systemd service: `sudo systemctl edit ollama.service`, add the two lines `[Service]` and
  `Environment="OLLAMA_CONTEXT_LENGTH=16384"`, then `sudo systemctl restart ollama`; a
  longer context needs more memory) and enter the same number on the Settings page. The
  app uses that number only to say on an answer when the context was full.
- **Who can reach Ollama.** Ollama listens on this machine only unless `OLLAMA_HOST` says
  otherwise. Set to `0.0.0.0`, it serves everyone on your network.
- The thinking some models write into their answers (between `<think>` and `</think>`)
  is taken out before the answer is shown.
- **The pipeline always runs on Anthropic.** It is medcode-eval's pipeline, built on
  Anthropic's tool use and measured on Opus; the Pipeline button under an answer runs it
  there whatever model gave the answer.

---

## Setup and run

Prerequisites: Python 3, and the packages in `requirements.txt`
(`anthropic`, `flask`, `chromadb`, `sentence-transformers`, `python-dotenv`).

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

**API key.** Start the app, open http://localhost:5000, click ⚙ Settings and paste your
Anthropic API key under *API key*; **Check** asks Anthropic whether it takes the key, at no
cost. The key is kept in `keys.json` beside the app (`MEDCODE_KEYS_FILE` names another
place), readable only by the user who runs the app, and git ignores it. It is never shown
again: the page shows only its last four characters. Until a key is saved there, the app
uses `ANTHROPIC_API_KEY` from the environment or from a `.env` file, as before. Answers
the semantic cache already holds are served without a key; a new question needs one, and
without it the page says so. API use is billed by Anthropic, apart from any Claude plan.

**Data the repo does not ship.** The large, machine-generated stores are gitignored
(`scenarios.db`, `ncci.db`, `chromadb/`, `data/` (except the pseudo-negation lexicon, see
below), `logs/`). On a fresh checkout they must
be built or copied over before the app is useful:

- `data/code-descriptions/icd10cm-order-addenda-2027.txt`, the CDC's list of what changed on
  October 1, 2026 (from the same ZIP as the order file; in medcode-eval as
  `refdata/icd10cm_fy2027/icd10cm_order_addenda_2027.txt`), is read by `codesearch.py`
  together with the order file. Without either file, or with a file whose sha256 is not the
  one `codeset.py` names, the word search and the change marks and notes are off and the
  rest of the app works as before.
- `ingest.py` builds the `icd10cm_2027` ChromaDB collection from the CDC FY2027 order file
  (`data/code-descriptions/icd10cm-order-2027.txt`, from the CDC's code descriptions ZIP of
  that year). It refuses a file whose sha256 or number of codes is not the one `codeset.py`
  names, and it leaves the collection of any other year alone. See *The code set* below.
- `ingest_ncci.py` builds `ncci.db` from the CMS NCCI PTP and MUE source files.
- `scenario_cache` is populated as cases are saved through the running app (see
  `cache_warmup.py` for seeding).
- `data/pseudo_negation_lexicon.txt` (832 phrases, mined from the FY2026 ICD-10-CM long
  descriptions) is tracked, unlike the rest of `data/` — it backs the semantic cache's
  negation guard, and the test suite depends on it. It holds phrases, not codes, and was
  not mined again for FY2027. `eval/mine_pseudo_negation.py` regenerates it from the
  FY2026 collection `icd10cm_2026`, so that collection must be there.
  If the file is absent, this does **not** crash the app and does not affect coding
  correctness: `negation.py` guards the read with `os.path.exists()`, so a missing file
  loads as an empty phrase set. The consequence is silent over-conservatism in the cache
  only — with no lexicon, every scenario containing a `non-` compound word (e.g.
  "nondisplaced", "non-pressure") fails the pseudo-negation check, forcing its assertion
  signature to `UNPARSEABLE`, which makes the cache refuse to serve that query and fall
  through to a live model call. Answers stay correct; the cache just stops helping for that
  whole class of queries.

**Run (development):**

```bash
python app.py     # serves on 127.0.0.1:5000 with Flask debug + auto-reload
```

**Who can reach it.** The app calls paid models with your key, so it answers on this
machine only: it listens on `127.0.0.1`, and it answers only requests addressed to
`localhost`, `127.0.0.1` or `::1`, which stops another web page from reaching it through a
name of its own that points at your machine. It sends no CORS header, so other sites' pages
cannot read its answers either. To use it from another device you have to say so:
`MEDCODE_HOST=0.0.0.0` (every network interface) and `MEDCODE_ALLOWED_HOSTS` with the
names or addresses the other device uses; then anyone who can reach that address can use
the app and your key. `MEDCODE_PORT` changes the port (5000).

**The code set.** The coding assistant looks codes up in ICD-10-CM FY2027 (October 1, 2026
release), the code set medcode-eval's pipeline uses, so the main page and the Pipeline page
give codes of the same year. `codeset.py` names it in one place: its year, the collection
`icd10cm_2027`, the order file and its sha256, the number of codes, and the words the pages
use. The app moved from FY2026 to FY2027 in December 2026; the FY2026 collection
`icd10cm_2026` was left in the store beside the new one, unused by the app. An answer the
semantic cache saved before the move is still served, with a note that it was saved under
FY2026, and its codes are checked against FY2027 like every answer (`cache_warmup.py` records
no code set, so an answer it seeds is shown as saved under FY2026 too). The scripts that made
the app's past evaluations (`eval/`, `generate_scenarios*.py`) are kept as they ran, on
FY2026. The NCCI and medical-necessity tables are CMS's own and follow their own schedule,
not the code set's year.

**What the model is given, and what is checked after it.** The models' own knowledge of
ICD-10-CM can be older than the code set: asked about plantar fasciitis of the left foot, a
model answered `M72.2`, which became a header on October 1, 2026, while FY2027 has
`M67.A02`. So the model is not asked to remember the code set but given it, two ways. The
vector store's search goes by meaning, and its small embedding model places some terms badly
(it did not put `M67.A02` among its first 50 for "Plantar fasciitis, left foot"); so
`retrieve_codes()` adds up to 8 codes found by the words of the question over every title of
the order file (`codesearch.py`), which found it first. Each code in that list that changed
on October 1, 2026 is marked (new; a header since; title changed), from the CDC's addenda
file, and the prompt tells the model that where the list and its memory disagree, the list
is right. Then the answer gets a second look. The model often names the condition in full
in its own answer ("arrhythmogenic right ventricular cardiomyopathy") while giving the code it
remembers (`I42.8`, a header since October 1, 2026). So when an answer gives a DX code that
is not billable in FY2027, or the words of the answer and the question hold the whole title
of a code new that day which the answer did not give, the same model is asked once more,
shown its first answer and those codes (a header's own billable codes and the new codes
whose titles match), and it decides; the note under the answer says what it was shown and
what it kept or changed. Most answers get no second look and cost nothing more; one that
does costs about twice as much. Replayed on the 240 answers of two measurements (120
questions, each asked with and without these changes), the rule asked again for 30 of the 38
wrong answers, showed the right code in all 30, and asked again for none of the 202 right
ones. Last, a DX code that was deleted or became a header on that day gets a note naming the
header's own billable codes and the new codes whose titles match. FY2027 also has codes
with a letter in the second place (the categories `QA0` and `QA1`; Lynch syndrome is
`QA1.71`), which a model that knows only older code sets takes for a mistake, so the prompt,
and a second look that offers one, say that they are real. None of this makes the
model right every time: it is still a model's answer, and the Pipeline button, which looks
each code up in the files and checks it against the note, is the stronger check.

In deployment it runs as a long-lived systemd service on the same port. Note that Flask's
debug auto-reloader picks up source edits without a manual restart — but
ChromaDB's similarity index is loaded **per-process** and does not hot-reload when a
*different* process writes to the store. After an ingest or an out-of-process cache write,
the running app keeps its stale index until it is restarted.

---

## Repository layout

```
app.py                 Flask app: routes, cache, RAG, prompt assembly, validation
templates/index.html   Single-page UI (chat, code chips, drill-down, case library)
pipeline_screen.py     Pipeline screen: medcode-eval's stored run, and the routes of "Run a note"
pipeline_run.py        Run a note: a pasted note through medcode-eval's pipeline, under a spending cap
model_select.py        The Anthropic models of the model picker, where a question goes, how a reply is read
providers.py           The local model server: its settings (providers.json), its list of models, a question to it
templates/pipeline.html  Pipeline screen pages (the list, one page per case, one per run of a note)
templates/pipeline_panel.html  The short summary of a run that the main page shows under an answer
app_settings.py        The values the app opens on, kept in settings.json
app_keys.py            The API key saved on the Settings page, kept in keys.json (mode 600)
local_only.py          The app answers on this machine only (127.0.0.1, local host names)
settings_screen.py     The Settings page (/settings), and the values it gives every page
templates/settings.html  The Settings page
negation.py            Assertion-signature / pseudo-negation logic for the cache guard
ncci_checker.py        PTP bundling + MUE unit-limit checks against ncci.db
codeset.py             The ICD-10-CM code set: its year, collection, order file and words
codesearch.py          The search by words over every title; what changed on October 1, 2026
ingest.py              Build the code set's ChromaDB collection (CDC source)
ingest_ncci.py         Build ncci.db (CMS NCCI source)
cache_warmup.py        Seed the scenario cache
generate_scenarios*.py Scenario generation for warmup/eval
eval/                  Assertion-guard eval harness and fixtures
```
