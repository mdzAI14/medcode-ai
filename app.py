from flask import Flask, request, jsonify, render_template
import anthropic
import json
import os
import re
import sqlite3
import chromadb
from chromadb.utils import embedding_functions
from datetime import datetime
from dotenv import load_dotenv
from ncci_checker import ncci_check
from mednec import determine_medical_necessity, determine_covered_procedures
from negation import compute_assertion_signature, is_servable, UNPARSEABLE
from pipeline_screen import bp as pipeline_bp
from settings_screen import bp as settings_bp
import app_keys
import codesearch
import codeset
import local_only
import providers
from model_select import DEFAULT as DEFAULT_MODEL, EFFORT, NotSetUp, reply_text, route as route_model

load_dotenv()

app = Flask(__name__)
local_only.init(app)       # answers only requests addressed to this machine by name
app.register_blueprint(pipeline_bp)
app.register_blueprint(settings_bp)


@app.context_processor
def _code_set_for_every_page():
    # The code set the coding assistant looks codes up in, for the words of
    # every page (codeset.py names it).
    return {"code_set": codeset.SHORT, "code_set_effective": codeset.EFFECTIVE,
            "code_set_count": f"{codeset.CODE_COUNT:,}"}

# ── Paths ─────────────────────────────────────────────────────────────────────
BASE_DIR   = os.path.dirname(os.path.abspath(__file__))
DB_PATH    = os.path.join(BASE_DIR, "scenarios.db")
CHROMA_DIR = os.path.join(BASE_DIR, "chromadb")

# Assertion-gate near-miss log (eval/assertion_design.md §4) — one JSON-line
# record per cache_lookup() call, win or lose. This is the eval data and the
# production monitor in one artifact.
NEAR_MISS_LOG_PATH = os.path.join(BASE_DIR, "logs", "cache_near_miss.jsonl")
os.makedirs(os.path.dirname(NEAR_MISS_LOG_PATH), exist_ok=True)

# ── Anthropic client ──────────────────────────────────────────────────────────
# The key is the one saved on the Settings page, else ANTHROPIC_API_KEY of the
# environment (.env). It is looked up for every question, so a key saved on
# the page counts at once; the client is made again only when the key changes.
NO_KEY = "No Anthropic API key yet. Add one on the Settings page (⚙ Settings in the top bar)."
_clients = {}


def anthropic_client():
    key = app_keys.get("anthropic")
    if key not in _clients:
        _clients.clear()
        _clients[key] = anthropic.Anthropic(api_key=key)
    return _clients[key]

# ── ChromaDB collections (lazy-loaded) ───────────────────────────────────────
_embed_fn      = None
_chroma_client = None
_icd_col       = None   # ICD-10-CM code lookup
_cache_col     = None   # scenario cache / semantic similarity
_icd_index     = None   # structural prefix-child index over the code set (billable-vs-header v2)

CACHE_THRESHOLD = 0.88  # cosine similarity — above this we return cached answer


def get_embed_fn():
    global _embed_fn
    if _embed_fn is None:
        _embed_fn = embedding_functions.SentenceTransformerEmbeddingFunction(
            model_name="all-MiniLM-L6-v2"
        )
    return _embed_fn


def get_chroma_client():
    global _chroma_client
    if _chroma_client is None and os.path.exists(CHROMA_DIR):
        _chroma_client = chromadb.PersistentClient(path=CHROMA_DIR)
    return _chroma_client


def get_icd_col():
    global _icd_col
    if _icd_col is not None:
        return _icd_col
    c = get_chroma_client()
    if c is None:
        return None
    try:
        cols = [x.name for x in c.list_collections()]
        if codeset.COLLECTION not in cols:
            return None
        _icd_col = c.get_collection(codeset.COLLECTION, embedding_function=get_embed_fn())
        print(f"  ✅  ChromaDB loaded — {_icd_col.count():,} {codeset.LABEL} codes available for RAG")
        return _icd_col
    except Exception as e:
        print(f"  ⚠️  ICD ChromaDB error: {e}")
        return None


def get_icd_index():
    """
    Structural prefix-child index over the code set (codeset.COLLECTION), built once per process
    (billable-vs-header v2 child-suggestion drill-down).

    Returns {"children": {code: [child_code, ...] sorted},
             "meta":     {code: {"billable": bool, "short_desc": str, "long_desc": str}}}
    or None if the collection is unavailable or the build fails — never
    raises into the caller. Same failure contract as get_icd_col().

    Parent rule (NOT "+1 char"): each code's parent is the LONGEST proper
    prefix (len-1, len-2, ... down to 3 chars) that is ITSELF a stored id.
    This is required because ~11k codes have a 7th-character X-placeholder
    gap in the length ladder (e.g. S7221XA's len-1 prefix "S7221X" is not a
    stored row — its real parent is the 5-char "S7221", a +2 jump). Codes
    with no stored proper prefix are roots (the ~1,918 3-char categories).
    """
    global _icd_index
    if _icd_index is not None:
        return _icd_index

    col = get_icd_col()
    if col is None:
        return None

    try:
        ids, metadatas = [], []
        offset, batch = 0, 5000
        while True:
            r = col.get(include=["metadatas"], limit=batch, offset=offset)
            if not r["ids"]:
                break
            ids += r["ids"]
            metadatas += r["metadatas"]
            offset += batch

        idset = set(ids)
        by_id = {i: m for i, m in zip(ids, metadatas)}

        children = {i: [] for i in ids}
        for i in ids:
            parent = None
            for L in range(len(i) - 1, 2, -1):
                p = i[:L]
                if p in idset:
                    parent = p
                    break
            if parent is not None:
                children[parent].append(i)
        for kids in children.values():
            kids.sort()

        meta = {
            i: {
                "billable": by_id[i].get("billable") == "True",
                "short_desc": by_id[i].get("short_desc", ""),
                "long_desc": by_id[i].get("long_desc", ""),
            }
            for i in ids
        }

        _icd_index = {"children": children, "meta": meta}
        print(f"  ✅  ICD prefix-child index built — {len(ids):,} codes indexed")
        return _icd_index

    except Exception as e:
        print(f"  ⚠️  get_icd_index build error: {e} — index unavailable")
        return None


def get_cache_col():
    """Scenario cache collection — created on first use."""
    global _cache_col
    if _cache_col is not None:
        return _cache_col
    c = get_chroma_client()
    if c is None:
        print("  ⚠️  Cache collection unavailable — Chroma client is None")
        return None
    try:
        cols = [x.name for x in c.list_collections()]
        if "scenario_cache" in cols:
            _cache_col = c.get_collection("scenario_cache", embedding_function=get_embed_fn())
        else:
            _cache_col = c.create_collection("scenario_cache", embedding_function=get_embed_fn())
            print("  ✅  Scenario cache collection created")
        print(f"  ✅  Scenario cache ready — {_cache_col.count():,} cached queries")
        return _cache_col
    except Exception as e:
        print(f"  ⚠️  Cache collection error: {e}")
        return None


# ── Codeset contract check ──────────────────────────────────────────────────
# Single source of truth for "does this response have a usable CODESET block".
# Mirrors extractCodes() in templates/index.html exactly — same block regex,
# same requirement that the DX or CPT line have at least one non-empty code.
# Used to gate cache writes (cache_store, cache_warmup.py) and to compute the
# codeset_parsed flag returned to the frontend on every /api/query response.
_CODESET_BLOCK_RE = re.compile(r"CODESET:\s*\n([\s\S]*?)(?:\n\n|$)")
_DX_LINE_RE  = re.compile(r"^DX:\s*(.+)$", re.MULTILINE)
_CPT_LINE_RE = re.compile(r"^CPT:\s*(.+)$", re.MULTILINE)


def has_parseable_codeset(text: str) -> bool:
    m = _CODESET_BLOCK_RE.search(text or "")
    if not m:
        return False
    block = m.group(1)
    dx  = _DX_LINE_RE.search(block)
    cpt = _CPT_LINE_RE.search(block)
    has_dx  = bool(dx)  and any(c.strip() for c in dx.group(1).split(","))
    has_cpt = bool(cpt) and any(c.strip() for c in cpt.group(1).split(","))
    return has_dx or has_cpt


# ── Deterministic billable-vs-header validation of assigned DX codes ───────
# Flag-only v1 (no child-code suggestion — that needs a structural
# prefix-descent primitive that doesn't exist yet). Only DX: line codes are
# looked up against the code set (codeset.COLLECTION); CPT: line codes are enumerated only to be
# skipped — never format-sniffed, the block's own DX:/CPT: line separation
# is the sole signal (a HCPCS code like V2632 on the CPT: line would
# collide with the ICD-10-CM V-code external-cause space by format alone).
def validate_codeset_billability(response_text: str) -> dict:
    """
    Returns {"status": "ok"|"unavailable", "flags": [...]}.

    status="unavailable" means the lookup machinery itself failed (no
    collection, connection error, etc.) and ALWAYS pairs with flags==[] —
    never presented as a partial or completed check. A response with no
    CODESET block, or a CODESET with no DX: line, is a legitimate state,
    not a failure: that returns status="ok", flags=[].
    """
    try:
        m = _CODESET_BLOCK_RE.search(response_text or "")
        if not m:
            return {"status": "ok", "flags": []}

        block = m.group(1)
        dx  = _DX_LINE_RE.search(block)
        cpt = _CPT_LINE_RE.search(block)

        # Enumerated only so the CPT/HCPCS line is provably never looked up
        # against the code set — this list is otherwise unused.
        _cpt_codes = [c.strip() for c in cpt.group(1).split(",") if c.strip()] if cpt else []

        if not dx:
            return {"status": "ok", "flags": []}
        dx_codes = [c.strip() for c in dx.group(1).split(",") if c.strip()]
        if not dx_codes:
            return {"status": "ok", "flags": []}

        col = get_icd_col()
        if col is None:
            print(f"  ⚠️  validate_codeset_billability: {codeset.COLLECTION} collection unavailable — check skipped")
            return {"status": "unavailable", "flags": []}

        flags = []
        for code in dx_codes:
            code_nodot = code.replace('.', '')  # mirrors app.py's /api/code dot-strip

            r = col.get(ids=[code_nodot], include=["metadatas"])
            if r["ids"]:
                if r["metadatas"][0].get("billable") != "True":
                    flags.append({
                        "code": code, "line": "DX", "ruling": "header",
                        "message": f"{code} is a category header — code to higher specificity to bill.",
                    })
                continue  # found & billable → pass, not added to flags

            # Not found — no retry. The real X-placeholder mechanic (e.g.
            # H211X1) is already handled by the direct lookup above since
            # it's part of the literal stored ID. A trailing-X rstrip retry
            # was tried and dropped: 0 billable codes end in X (confirmed
            # against the full order file), so it could only ever resolve
            # a malformed code down to a header — mislabeling likely-garbage
            # input as a legitimate-but-underspecified category instead of
            # flagging it as unverified.
            flags.append({
                "code": code, "line": "DX", "ruling": "unverified",
                "message": f"Could not verify {code} against the {codeset.SHORT} code set — check the code.",
            })

        return {"status": "ok", "flags": flags}

    except Exception as e:
        print(f"  ⚠️  validate_codeset_billability error: {e} — check skipped")
        return {"status": "unavailable", "flags": []}


# ── Full-format contract check (cache-write gate only) ─────────────────────
# Confirmed against all 24 real Task 0 responses (eval/probe_results_
# 20260715_065011.json): every genuine "full"-format response contains all
# five of these headers, 24/24 individually and jointly — no relaxation
# needed. "quick"-format responses (and the pre-existing saveScenario()
# display-text gap, which stores post-applyFormat() text) are missing most
# of these and are correctly refused. This does NOT gate SQLite saves —
# only cache_store()'s write to scenario_cache; see cache_store().
_FULL_FORMAT_HEADER_RES = [
    re.compile(r"^##\s*Clinical Interpretation", re.MULTILINE | re.IGNORECASE),
    re.compile(r"^##\s*Recommended Codes", re.MULTILINE | re.IGNORECASE),
    re.compile(r"^##\s*Sequencing", re.MULTILINE | re.IGNORECASE),
    re.compile(r"^##\s*Guideline Notes?", re.MULTILINE | re.IGNORECASE),
    re.compile(r"^##\s*Quick Reference", re.MULTILINE | re.IGNORECASE),
]


def has_full_format_sections(text: str) -> bool:
    text = text or ""
    return all(rx.search(text) for rx in _FULL_FORMAT_HEADER_RES)


# ── Cache helpers ─────────────────────────────────────────────────────────────
def _log_near_miss(record: dict):
    # Logging must never break a live request — any failure here is
    # swallowed and printed, never raised or allowed to affect the caller.
    try:
        with open(NEAR_MISS_LOG_PATH, "a") as f:
            f.write(json.dumps(record) + "\n")
    except Exception as e:
        print(f"  ⚠️  Near-miss log write failed: {e}")


def cache_lookup(query: str, role: str = "outpatient", asked: str = None):
    """
    Search scenario cache for a semantically similar, assertion-matched,
    role-matched past query. Returns (cached_response, similarity, scenario_id,
    answer_model, code_set) or (None, similarity_or_0, None, "", "").

    asked is the model the question is for (an Anthropic model ID, or
    local:NAME). A saved answer of a local model is served only to that same
    local model (providers.may_serve_cached); answer_model is the model that
    wrote the served answer, "" when it was not recorded; code_set is the code
    set it was saved under, "" when it was not recorded (codeset.saved_under
    reads "" as FY2026, the code set of every answer saved before it was).

    Per eval/assertion_design.md §3/§4: n_results=5 (was 1), every candidate
    is post-filtered through is_servable() rather than trusting similarity
    alone, and every call — hit, miss, or unparseable query — produces one
    near-miss log record.

    Fail-open: query_sig is computed inside this function's existing
    try/except, same block that already wraps the ChromaDB call. If
    compute_assertion_signature() raises (no known path today, but not
    guaranteed forever) or if it returns the "UNPARSEABLE" sentinel,
    is_servable() refuses every candidate (query_sig == UNPARSEABLE is
    checked first, before any other candidate field) and this function
    falls through to (None, 0, None, "", "") exactly like a cache miss — it never
    raises, and the caller (query()) always proceeds to the live path.
    """
    col = get_cache_col()
    if col is None or col.count() == 0:
        return None, 0, None, "", ""
    try:
        query_sig = compute_assertion_signature(query)

        results = col.query(
            query_texts=[query], n_results=5,
            include=["documents", "metadatas", "distances"],
        )
        ids = results["ids"][0]
        if not ids:
            return None, 0, None, "", ""

        record = {
            "timestamp":  datetime.now().isoformat(timespec="seconds"),
            "query_text": query,
            "query_sig":  sorted(query_sig) if query_sig != UNPARSEABLE else UNPARSEABLE,
            "query_role": role,
            "candidates": [],
        }

        served = None
        for i, distance in enumerate(results["distances"][0]):
            similarity = max(0, 1 - distance / 2)  # cosine: 0=identical, 2=opposite
            meta = results["metadatas"][0][i]

            candidate = {
                "flag_status":   meta.get("flag_status"),
                "similarity":    similarity,
                "role":          meta.get("role"),
                "assertion_sig": meta.get("assertion_sig"),
            }
            servable, reason = is_servable(candidate, query_sig, role, threshold=CACHE_THRESHOLD)
            if servable and not providers.may_serve_cached(meta.get("answer_model"), asked):
                servable, reason = False, "local_answer_other_model"

            record["candidates"].append({
                "db_id":          meta.get("db_id"),
                "similarity":     round(similarity, 4),
                "servable":       servable,
                "reason":         reason,
                "candidate_sig":  candidate["assertion_sig"],
                "candidate_role": candidate["role"],
            })

            if servable and served is None:
                served = (meta.get("response", ""), similarity, meta.get("db_id"),
                          meta.get("answer_model") or "", meta.get("code_set") or "")

        record["served_db_id"]        = served[2] if served else None
        record["fell_through_to_live"] = served is None
        _log_near_miss(record)

        if served:
            return served
        top_similarity = max(0, 1 - results["distances"][0][0] / 2)
        return None, top_similarity, None, "", ""
    except Exception as e:
        print(f"  ⚠️  Cache lookup error: {e}")
        return None, 0, None, "", ""


def cache_store(query: str, response: str, db_id: int, title: str, role: str,
                answer_model: str = "") -> bool:
    """
    Add a query+response to the semantic cache. No restart needed — live update.
    Returns True if the response was actually written to the cache, False if it
    was refused (no parseable CODESET block, flagged-unresolved in SQLite, or a
    write error occurred). A failed or refused cache write never raises — it
    must not break the caller's request.

    Per eval/assertion_design.md §5/§6: computes and stores assertion_sig
    (over the query text) and role alongside the existing fields. role has no
    default here — callers must pass "UNKNOWN" explicitly if they don't have a
    real one yet (§6/§7: never silently guess a role).

    answer_model, when the page sent it, is the model that wrote the answer
    (an Anthropic model ID, or local:NAME); it is kept beside the answer so
    that a cache hit can say who wrote it, and so that a local model's answer
    is served only to that model (see cache_lookup). The code set the answer
    was given under (codeset.SHORT) is kept with it too, so that an answer
    saved under another year says so when it is served.
    """
    global _cache_col
    col = get_cache_col()
    if col is None:
        return False
    if not has_parseable_codeset(response):
        print(f"  ⚠️⚠️  REFUSING to cache db_id={db_id} ('{title}') — no parseable "
              f"CODESET block found. response_len={len(response)}")
        return False

    # Cache-write gate only — does not touch the SQLite save, which already
    # happened before this function was ever called (save_scenario()/
    # save_case() both write to scenarios.db first, unconditionally, then
    # call cache_store() after). Refuses a "quick"-format live response from
    # reaching scenario_cache, and also closes a pre-existing gap where
    # saveScenario() caches the post-applyFormat() display text rather than
    # the raw response — either way, a stripped response must never be
    # servable to a future "full" query. See has_full_format_sections().
    if not has_full_format_sections(response):
        print(f"  ⚠️⚠️  REFUSING to cache db_id={db_id} ('{title}') — response is "
              f"missing one or more full-format sections (not cacheable as a "
              f"full-detail entry). response_len={len(response)}")
        return False

    # Defense-in-depth (§9): flag_scenario() already evicts an
    # unresolved-flag entry from Chroma, but scenarios.db still carries
    # flagged=1/correct='' for that row — a later reload+save could silently
    # re-insert the same bad content via this exact call path, which never
    # otherwise consults the flag. Refuse here too, and refuse (don't guess)
    # if the SQLite check itself fails.
    try:
        con = sqlite3.connect(DB_PATH)
        row = con.execute("SELECT flagged, correct FROM scenarios WHERE id=?", (db_id,)).fetchone()
        con.close()
    except Exception as e:
        print(f"  ⚠️  REFUSING to cache db_id={db_id} — could not check flagged status: {e}")
        return False
    if row and row[0] == 1 and not (row[1] or "").strip():
        print(f"  ⚠️⚠️  REFUSING to cache db_id={db_id} ('{title}') — flagged with no "
              f"correction in scenarios.db (flag_status=flagged_unresolved)")
        return False

    assertion_sig = compute_assertion_signature(query)
    assertion_sig_stored = (
        UNPARSEABLE if assertion_sig == UNPARSEABLE else json.dumps(sorted(assertion_sig))
    )

    metadata = {
        "response":       response,  # no truncation — was silently dropping the trailing CODESET: block
        "db_id":          str(db_id),
        "title":          title[:100],
        "role":           role,
        "assertion_sig":  assertion_sig_stored,
        "code_set":       codeset.SHORT,
    }
    answer_model = providers.clean_answer_model(answer_model)
    if answer_model:
        metadata["answer_model"] = answer_model
    try:
        doc_id = f"sc_{db_id}"
        col.upsert(
            ids=[doc_id],
            documents=[query],
            metadatas=[metadata]
        )
        # Keep _cache_col reference live — ChromaDB PersistentClient
        # writes through immediately so the same object sees the new entry.
        # No restart needed.
        print(f"  💾  Cache updated live — {col.count()} total cached scenarios")
        return True
    except Exception as e:
        print(f"  ⚠️  Cache store error: {e}")
        return False


# ── ICD code retrieval (RAG) ──────────────────────────────────────────────────
# Two searches over the same code set, because they miss different things:
# the vector store by meaning (n codes), then the words of the question over
# every title (codesearch.py; up to n_words more codes the first did not
# find). Each code that changed on the day the code set took effect carries
# its mark (new, a header since, title changed), from the CDC's addenda file.
def _retrieved_line(code: str, desc: str, billable: bool) -> str:
    mark = codesearch.mark(code)
    tag = "✓ billable" if billable else "header only"
    return f"  {code}  {desc}  [{tag}]" + (f"  ({mark})" if mark else "")


def retrieve_codes(query: str, n: int = 12, n_words: int = 8) -> str:
    body, seen = [], set()
    col = get_icd_col()
    if col is not None:
        try:
            results = col.query(query_texts=[query], n_results=n)
            for m in results["metadatas"][0] or []:
                seen.add(m["code"])
                body.append(_retrieved_line(m["code"], m["long_desc"], m.get("billable") == "True"))
        except Exception as e:
            print(f"  ⚠️  RAG retrieval error: {e}")
    try:
        for code, billable, title in codesearch.word_search(query, k=n_words, skip=seen):
            body.append(_retrieved_line(code, title, billable))
    except Exception as e:
        print(f"  ⚠️  word search error: {e}")
    if not body:
        return ""
    lines = [f"Relevant ICD-10-CM codes retrieved from the {codeset.SHORT} code set:\n"] + body
    return "\n".join(lines)


def _dx_codes(response_text: str) -> list:
    """The codes of the DX: line of an answer's CODESET block, as written."""
    m = _CODESET_BLOCK_RE.search(response_text or "")
    dx = _DX_LINE_RE.search(m.group(1)) if m else None
    return [c.strip() for c in dx.group(1).split(",") if c.strip()] if dx else []


def _with_change_notes(note: str, response_text: str, question: str) -> str:
    """The answer's note, followed by a sentence for each of its codes that was
    deleted or became a header on the day the code set took effect."""
    try:
        extra = codesearch.change_notes(_dx_codes(response_text), question)
    except Exception as e:
        print(f"  ⚠️  change notes error: {e}")
        extra = []
    return " ".join([x for x in [note] + extra if x])


# ── Live answer path (RAG + prompt assembly + a model call) ───────────────────
# Extracted from /api/query so it can be called independently of the cache.
# Does NOT call cache_lookup() or cache_store() — caller owns caching on
# either side of this call. The model is Anthropic's or a local server's
# (model_select.route, providers.py); the prompt is the same for both.
# Raises anthropic.APIError, providers.Failed or model_select.NotSetUp on
# failure; callers are responsible for converting that into an HTTP response.
#
# The second look: when the answer gives a DX code that is not billable in the
# code set, or its own words and the question's hold the whole title of a code
# new on the day the code set took effect that it did not give
# (codesearch.second_look), the same model is asked once more, with its first
# answer and the list of those codes, by a second call of this function
# (second_look holds the first answer and the message). The second answer is
# kept if it has a CODESET block; the note under it says what changed. A second
# answer that fails or has no CODESET block leaves the first one, with a note.
def live_answer(user_message: str, role: str = "outpatient",
                 model_choice: str = DEFAULT_MODEL, focus_opts=None, history=None,
                 output_fmt: str = "full", second_look=None) -> dict:
    if focus_opts is None:
        focus_opts = []
    if history is None:
        history = []

    # ── RAG: retrieve relevant ICD codes ───────────────────────────────
    rag_context = retrieve_codes(user_message)
    letters = codesearch.letter_codes_note()
    rag_note = (
        f"You have access to the {codeset.SHORT} ICD-10-CM code set via the retrieved codes below. "
        "Prioritize these retrieved codes in your answer. "
        f"Your own knowledge of ICD-10-CM may be older than {codeset.SHORT}: a code marked new, a header "
        f"since or title changed on {codeset.EFFECTIVE} changed in {codeset.SHORT}. Where a retrieved code, "
        "its title, its billable status or its mark disagrees with what you remember, the retrieved code "
        "set is right: do not give a code that the list shows as a header only, and when the list holds "
        "a newer or more specific code for the documented condition, give that code."
        + (" " + letters if letters else "") + "\n\n" + rag_context
        if rag_context
        else "Note: The local ICD-10-CM code database is not yet loaded. Answering from training knowledge only."
    )

    provider, model_id, max_tokens = route_model(model_choice, providers.models())
    focus_str = ", ".join(focus_opts) if focus_opts else "ICD-10-CM diagnosis codes, CPT procedure codes"

    ROLE_PROMPTS = {
        "outpatient": """You are coding for an AMBULATORY SURGERY CENTER (ASC). Focus on:
- CPT procedure codes with correct modifiers (59, XU, 25, bilateral modifiers)
- ASC-approved procedures and facility fee billing
- Medical necessity documentation requirements
- Bundling rules and NCCI edits
- Outpatient diagnosis coding (first-listed diagnosis, not principal)""",
        "inpatient": """You are coding for an INPATIENT hospital stay. Focus on:
- MS-DRG assignment and optimization
- Principal diagnosis selection per UHDDS guidelines
- MCC and CC identification and impact on DRG weight
- POA (Present on Admission) status
- Sequencing per ICD-10-CM Official Guidelines for inpatient""",
        "auditor": """You are a CODING COMPLIANCE AUDITOR. Focus on:
- Documentation gaps that would fail a RAC or OIG audit
- Unbundling risks and NCCI violations
- Upcoding or downcoding flags
- Missing specificity (laterality, severity, etiology)
- Common denial reasons for these code combinations
- Corrective action recommendations""",
    }

    FORMAT_PROMPTS = {
        "full": """Structure your response with:
## Clinical Interpretation
## Recommended Codes with Rationale (ICD-10-CM then CPT, each with rationale)
## Sequencing (principal dx first with explanation)
## Guideline Notes
## Quick Reference (markdown table: Code | Description | Type)""",
        "quick": """Return ONLY a quick reference table — no prose, no rationale:
## Quick Reference
| Code | Description | Type | Billable |
|------|-------------|------|----------|
After the table, one line only: "Principal Dx: [code] — [description]" """,
        "checklist": """Format as a DOCUMENTATION CHECKLIST:
## Codes Applied
(brief code list)
## Documentation Checklist
Use ✅ Met | ❌ Missing | ⚠️ Verify for each item.
Check: diagnosis specificity, laterality, severity, imaging guidance, organism, staging, medical necessity, modifier needs.
## Audit Risk: Low / Medium / High (one sentence explanation)""",
        "denial": """Lead with DENIAL PREVENTION:
## Top Denial Risks
(numbered list of 3 most likely denial reasons)
## Recommended Codes
(code list with descriptions)
## How to Prevent Each Denial
(specific documentation or modifier strategies)
## Payer Notes
(Medicare LCD or known payer-specific issues)""",
    }

    role_prompt = ROLE_PROMPTS.get(role, ROLE_PROMPTS["outpatient"])

    # "quick" is the only non-"full" format wired to the live model — it still
    # produces a ## Quick Reference table, so extractCodes()/
    # parseQuickReferenceDescs() keep working. "checklist"/"denial" are NOT
    # wired here: their compact prompts drop the ## Quick Reference table and
    # the sections applyFormat() depends on client-side, so honoring them here
    # would degrade CPT descriptions and the checklist/denial views. Every
    # other value (including "full" and any unrecognized string) falls
    # through to full, unchanged from before.
    format_prompt = FORMAT_PROMPTS["quick"] if output_fmt == "quick" else FORMAT_PROMPTS["full"]

    system_prompt = f"""You are a highly experienced medical coding specialist with deep expertise in ICD-10-CM and CPT coding. You follow {codeset.SHORT} ICD-10-CM guidelines, CMS rules, and AHA Coding Clinic guidance.

{role_prompt}

Active focus: {focus_str}

{rag_note}

{format_prompt}

Critical coding rules:
- NEGATION IS BINDING: "non-pressure ulcer", "not", "without", "no history of" completely change the code. Never assign a code for a condition that is explicitly negated.
- LATERALITY IS EXACT: left and right are not interchangeable. Never return codes for the opposite side from what is documented.
- SPECIFICITY REQUIRED: match the highest level of specificity documented (site, depth, stage, laterality, encounter type).
- If the query contradicts a cached or similar scenario, ignore the prior scenario and code only what is documented.
- CODE ALL DOCUMENTED DIAGNOSES: if a condition is explicitly listed as a diagnosis in the query, assign it a code. Do not defer or hedge — if necrosis is documented, code it (I96 or site-specific necrosis code). If callus is documented, code it (L84).
- ASC DEBRIDEMENT CPT RULE: In an ASC setting with fat layer exposed, use 11042 (subcutaneous tissue debridement) NOT 97597. 97597 is active wound care for open wounds in wound care/outpatient settings. 11042 = subcutaneous tissue depth, billed per the surgical depth documented. Use 11045 as add-on if area exceeds 20 sq cm.
Be precise. Use {codeset.SHORT} ICD-10-CM codes (effective {codeset.EFFECTIVE}) only.

At the very end of every response, after all prose and tables, output a CODESET block listing ONLY your primary recommended codes - not alternatives, not conditional codes, not category-level codes. Format exactly:
CODESET:
DX: [comma-separated ICD-10-CM codes]
CPT: [comma-separated CPT codes]
If no CPT codes apply, omit the CPT line. Only include codes you are actively recommending for this specific case."""

    clean_history = [
        {"role": m.get("role"), "content": m.get("content")}
        for m in history
        if isinstance(m, dict) and m.get("role") and m.get("content") is not None
    ]
    messages = clean_history + [{"role": "user", "content": user_message}]
    if second_look is not None:
        messages += [{"role": "assistant", "content": second_look["reply"]},
                     {"role": "user", "content": second_look["ask"]}]

    if provider == "local":
        local = providers.ask(model_id, system_prompt, messages)
        reply, stop_reason, note = local["text"], local["stop_reason"], local["note"]
        answered_by = providers.choice(model_id)
    else:
        client = anthropic_client()
        api_response = client.messages.create(
            model=model_id,
            max_tokens=max_tokens,
            output_config={"effort": EFFORT},
            system=system_prompt,
            messages=messages,
        )
        reply, stop_reason, note = reply_text(api_response), api_response.stop_reason, ""
        answered_by = model_id

    result = {
        "response":    reply,
        "model":       answered_by,
        "rag_used":    bool(rag_context),
        "rag_codes":   len(rag_context.splitlines()) - 1 if rag_context else 0,
        "from_cache":  False,
        "source":      "live",
        "served_by":   None,
        "stop_reason": stop_reason,
        "answered_by": answered_by,
        "answered_by_label": providers.label(answered_by),
        "note":        note,
    }
    if second_look is not None or stop_reason == "max_tokens":
        return result
    first = _dx_codes(reply)
    try:
        look = codesearch.second_look(first, reply.split("CODESET:")[0], user_message)
    except Exception as e:
        print(f"  ⚠️  second look error: {e}")
        look = None
    if not look:
        return result
    try:
        again = live_answer(user_message, role, model_choice, focus_opts, history, output_fmt,
                            second_look={"reply": reply, "ask": look["ask"]})
    except Exception as e:
        print(f"  ⚠️  second look: the second answer failed: {e}")
        again = None
    if again is None or not has_parseable_codeset(again["response"]):
        result["note"] = " ".join(x for x in [note, "Second look: the second answer failed or had no code "
                                              "list, so the first answer is shown."] if x)
        result["second_look"] = {"offered": look["offered"], "first": first, "kept": "first"}
        return result
    final = _dx_codes(again["response"])
    again["note"] = " ".join(x for x in [again.get("note", ""),
                                         codesearch.second_look_note(first, final, look["offered"])] if x)
    again["second_look"] = {"offered": look["offered"], "first": first, "kept": "second",
                            "first_response": reply}
    return again


# ── SQLite ────────────────────────────────────────────────────────────────────
def init_db():
    con = sqlite3.connect(DB_PATH)
    con.execute("""
        CREATE TABLE IF NOT EXISTS scenarios (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            title    TEXT NOT NULL,
            query    TEXT NOT NULL,
            response TEXT NOT NULL,
            codes    TEXT,
            tags     TEXT,
            flagged  INTEGER DEFAULT 0,
            correct  TEXT,
            hit_count INTEGER DEFAULT 1,
            created  TEXT DEFAULT (datetime('now')),
            last_hit TEXT DEFAULT (datetime('now'))
        )
    """)
    # Add hit_count / last_hit columns if upgrading from older schema
    try:
        con.execute("ALTER TABLE scenarios ADD COLUMN hit_count INTEGER DEFAULT 1")
    except Exception:
        pass
    try:
        con.execute("ALTER TABLE scenarios ADD COLUMN last_hit TEXT DEFAULT (datetime('now'))")
    except Exception:
        pass
    con.commit()
    con.close()


def db_save_scenario(title, query, response, tags) -> int:
    """Save to SQLite and return the new row id."""
    con = sqlite3.connect(DB_PATH)
    cur = con.execute(
        "INSERT INTO scenarios (title, query, response, codes, tags) VALUES (?,?,?,?,?)",
        (title[:80], query, response, json.dumps([]), json.dumps(tags))
    )
    new_id = cur.lastrowid
    con.commit()
    con.close()
    return new_id


def db_increment_hit(db_id: int):
    con = sqlite3.connect(DB_PATH)
    try:
        con.execute(
            "UPDATE scenarios SET hit_count = hit_count + 1, last_hit = datetime('now') WHERE id = ?",
            (db_id,)
        )
    except sqlite3.OperationalError:
        con.execute(
            "UPDATE scenarios SET hit_count = hit_count + 1 WHERE id = ?",
            (db_id,)
        )
    con.commit()
    con.close()


# ── Routes ────────────────────────────────────────────────────────────────────
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/status")
def status():
    icd   = get_icd_col()
    cache = get_cache_col()
    return jsonify({
        "rag_ready":    icd is not None,
        "code_count":   icd.count() if icd else 0,
        "cache_count":  cache.count() if cache else 0,
        "code_set":     codeset.SHORT,
        "word_search":  codesearch.ready()["word_search"],
        "code_changes": codesearch.ready()["changes"],
        "key":          bool(app_keys.get("anthropic")),
        "local_models": providers.models(),
    })


@app.route("/api/query", methods=["POST"])
def query():
    data         = request.get_json()
    user_message = data.get("message", "").strip()
    model_choice = data.get("model", DEFAULT_MODEL)
    focus_opts   = data.get("focus", [])
    history      = data.get("history", [])
    role         = data.get("role", "outpatient")
    output_fmt   = data.get("output_format", "full")

    if not user_message:
        return jsonify({"error": "No message provided"}), 400
    try:
        provider, model_id, _ = route_model(model_choice, providers.models())
    except NotSetUp as e:
        return jsonify({"error": str(e)}), 400
    asked = providers.choice(model_id) if provider == "local" else model_id

    # ── 1. Check semantic cache first ─────────────────────────────────────
    cached_response, similarity, cached_db_id, answer_model, saved_code_set = cache_lookup(user_message, role, asked)
    if cached_response:
        print(f"  💾  Cache hit (similarity={similarity:.2f}) — skipping API call")
        if cached_db_id:
            db_increment_hit(int(cached_db_id))
        _billability = validate_codeset_billability(cached_response)
        return jsonify({
            "response":       cached_response,
            "model":          "cache",
            "rag_used":       False,
            "rag_codes":      0,
            "from_cache":     True,
            "similarity":     round(similarity, 2),
            "source":         "cache",
            "served_by":      f"sc_{cached_db_id}" if cached_db_id else None,
            "codeset_parsed": has_parseable_codeset(cached_response),
            # Generation-time fact — no stop_reason exists for historical
            # cached text, so this can't be inferred retroactively.
            "truncated":      False,
            "code_flags":     _billability["flags"],
            "billable_check": _billability["status"],
            "answered_by":    answer_model,
            "answered_by_label": providers.label(answer_model),
            "note":           _with_change_notes(codeset.note_for_cached(saved_code_set),
                                                 cached_response, user_message),
        })

    # ── 2. Live answer (RAG + prompt assembly + model call) ───────────────
    if provider == "anthropic" and not app_keys.get("anthropic"):
        return jsonify({"error": NO_KEY}), 400
    try:
        result = live_answer(user_message, role, model_choice, focus_opts, history, output_fmt)
    except anthropic.APIError as e:
        return jsonify({"error": str(e)}), 500
    except (providers.Failed, NotSetUp) as e:
        return jsonify({"error": str(e)}), 502

    result["codeset_parsed"] = has_parseable_codeset(result["response"])
    result["truncated"] = result.get("stop_reason") == "max_tokens"
    _billability = validate_codeset_billability(result["response"])
    result["code_flags"] = _billability["flags"]
    result["billable_check"] = _billability["status"]
    result["note"] = _with_change_notes(result.get("note", ""), result["response"], user_message)
    if result["truncated"]:
        print(f"  🛑🛑  TRUNCATED — model hit max_tokens on a live query "
              f"(role={role}, model={result['model']}, response_len={len(result['response'])})")
    return jsonify(result)


@app.route("/api/codeset/check", methods=["POST"])
def codeset_check():
    """
    Read-only text check: does each given string have a parseable CODESET block?
    Used by the frontend to re-derive codeset_parsed for a case reloaded from
    SQLite, where the original per-turn flag was never persisted. Same
    has_parseable_codeset() used to gate cache writes — one implementation.
    """
    data  = request.get_json() or {}
    texts = data.get("texts", [])
    if not isinstance(texts, list):
        return jsonify({"error": "texts must be a list"}), 400
    return jsonify({"parsed": [has_parseable_codeset(t) for t in texts]})


@app.route("/api/scenarios", methods=["GET"])
def get_scenarios():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT * FROM scenarios ORDER BY created DESC LIMIT 200"
    ).fetchall()
    con.close()

    # Cheap local ID listing — no embedding call, no per-row query — so the
    # frontend can show cache state (instant vs. live) without a second round trip.
    cache = get_cache_col()
    cached_ids = set(cache.get(include=[])["ids"]) if cache else set()

    return jsonify([
        {**dict(r), "cached": f"sc_{r['id']}" in cached_ids}
        for r in rows
    ])


@app.route("/api/scenarios/flagged", methods=["GET"])
def get_flagged_scenarios():
    """Return all flagged scenarios for the Corrections Library view."""
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        """SELECT id, title, query, correct, created, codes
           FROM scenarios
           WHERE flagged=1
           ORDER BY created DESC"""
    ).fetchall()
    con.close()
    result = []
    for r in rows:
        codes = []
        try:
            codes = json.loads(r["codes"]) if r["codes"] else []
        except Exception:
            pass
        result.append({
            "id":       r["id"],
            "title":    r["title"],
            "query":    r["query"],
            "correct":  r["correct"] or "",
            "created":  r["created"],
            "codes":    codes,
        })
    return jsonify(result)


@app.route("/api/scenarios", methods=["POST"])
def save_scenario():
    """Manual save endpoint (still available but auto-save handles most cases)."""
    data  = request.get_json()
    title = data.get("title", "Untitled")[:80]
    query_text = data.get("query", "")
    response   = data.get("response", "")
    tags       = data.get("tags", [])
    role       = data.get("role", "UNKNOWN")  # don't guess (§6) — frontend may not send it yet
    answer_model = providers.clean_answer_model(data.get("answer_model", ""))
    new_id = db_save_scenario(title, query_text, response, tags)
    if query_text and response:
        cached_ok = cache_store(query_text, response, new_id, title, role, answer_model)
        if not cached_ok:
            print(f"  ⚠️  Scenario #{new_id} saved to SQLite but NOT cached — see reason above")
    return jsonify({"status": "saved", "id": new_id})


@app.route("/api/code/<path:code>")
def code_detail(code):
    """Look up a single ICD-10-CM or CPT code from ChromaDB."""
    code     = code.upper().strip()
    col      = get_icd_col()
    # Trust the type hint from frontend query param — don't guess
    code_type = request.args.get('type', '').lower()  # 'dx' or 'cpt'
    is_cpt    = code_type == 'cpt' or (code.isdigit() and len(code) == 5)

    if col and not is_cpt:
        # CDC file stores codes WITHOUT dots — M16.12 → M1612
        code_nodot = code.replace('.', '')

        # Strategy 1: direct lookup without dot
        try:
            r = col.get(ids=[code_nodot], include=["metadatas"])
            if r["ids"]:
                m = r["metadatas"][0]
                # Find nearby/alternative codes in same category
                alts = []
                try:
                    alt_results = col.query(
                        query_texts=[m.get("long_desc", code)],
                        n_results=6
                    )
                    for am in alt_results["metadatas"][0]:
                        ac = am.get("code","")
                        if ac != code_nodot and am.get("billable") == "True":
                            alts.append({
                                "code": ac,
                                "desc": am.get("short_desc","")
                            })
                    alts = alts[:4]
                except Exception:
                    pass

                return jsonify({
                    "code":       code,
                    "short_desc": m.get("short_desc", ""),
                    "long_desc":  m.get("long_desc", ""),
                    "billable":   m.get("billable") == "True",
                    "source":     "local_db",
                    "alternatives": alts,
                })
        except Exception:
            pass

        # Strategy 2: X placeholder codes — strip trailing X
        base = code_nodot.rstrip('X')
        if base != code_nodot and base:
            try:
                r = col.get(ids=[base], include=["metadatas"])
                if r["ids"]:
                    m = r["metadatas"][0]
                    return jsonify({
                        "code":       code,
                        "short_desc": m.get("short_desc", ""),
                        "long_desc":  m.get("long_desc", "") +
                                     f"\n\nNote: '{code}' uses 'X' as an ICD-10-CM placeholder. "
                                     f"Closest stored code: {m.get('code', base)}.",
                        "billable":   m.get("billable") == "True",
                        "source":     "local_db",
                        "alternatives": [],
                    })
            except Exception:
                pass

        # Strategy 3: semantic search
        try:
            results = col.query(query_texts=[f"ICD-10-CM {code_nodot}"], n_results=6)
            metas   = results["metadatas"][0]
            for m in metas:
                stored = m.get("code", "").upper()
                if stored == code_nodot or stored.startswith(code_nodot[:4]):
                    alts = [{"code": am.get("code",""), "desc": am.get("short_desc","")}
                            for am in metas if am.get("code","") != stored and am.get("billable") == "True"][:4]
                    return jsonify({
                        "code":       code,
                        "short_desc": m.get("short_desc", ""),
                        "long_desc":  m.get("long_desc", ""),
                        "billable":   m.get("billable") == "True",
                        "source":     "local_db",
                        "alternatives": alts,
                    })
        except Exception:
            pass

    # CPT code — query Claude for details about the CPT code
    if is_cpt:
        # Try to get CPT alternatives from the cache/scenarios
        return jsonify({
            "code":       code,
            "short_desc": "CPT Procedure Code",
            "long_desc":  "CPT codes are published by the AMA and require a license — not included in the free CDC file.",
            "billable":   True,
            "source":     "cpt",
            "alternatives": [],
        })

    return jsonify({
        "code":       code,
        "short_desc": "Code not found",
        "long_desc":  "May be a 7th character extension or placeholder code.",
        "billable":   None,
        "source":     "not_found",
        "alternatives": [],
    })


def _dotify(code_nodot: str) -> str:
    """Re-insert the ICD-10-CM display dot: after the 3rd char when len>3.
    M1611 -> M16.11, S7221XE -> S72.21XE, M16 -> M16 (unchanged, 3 chars)."""
    return code_nodot if len(code_nodot) <= 3 else f"{code_nodot[:3]}.{code_nodot[3:]}"


@app.route("/api/children/<path:code>")
def code_children(code):
    """
    Immediate structural children of an ICD-10-CM code (billable-vs-header v2
    child-suggestion drill-down). Pure enumerator over the get_icd_index()
    prefix-child index — no semantic .query(), deliberately separate from
    /api/code (which is a detail lookup with different caching/failure shape).

    status="unavailable" means the index itself is unreachable/failed to
    build and ALWAYS pairs with children==[] — never a partial result. A
    billable/terminal code (nothing to drill) is a legitimate "ok" with
    children==[], same distinction validate_codeset_billability() makes.
    """
    code_in = code.upper().strip()
    code_nodot = code_in.replace('.', '')

    idx = get_icd_index()
    if idx is None:
        print("  ⚠️  /api/children: get_icd_index() unavailable — check skipped")
        return jsonify({
            "code": code_in, "billable": None, "is_header": None,
            "short_desc": "", "long_desc": "",
            "children": [], "status": "unavailable",
        })

    meta = idx["meta"].get(code_nodot)
    if meta is None:
        # Not a stored code at all — legitimate empty, not an index failure.
        return jsonify({
            "code": code_in, "billable": None, "is_header": None,
            "short_desc": "", "long_desc": "",
            "children": [], "status": "ok",
        })

    kids = []
    for child_nodot in idx["children"].get(code_nodot, []):
        cm = idx["meta"][child_nodot]
        kids.append({
            "code": _dotify(child_nodot),
            "billable": cm["billable"],
            "is_header": not cm["billable"],
            "short_desc": cm["short_desc"],
            "long_desc": cm["long_desc"],
        })

    return jsonify({
        "code": _dotify(code_nodot),
        "billable": meta["billable"],
        "is_header": not meta["billable"],
        "short_desc": meta["short_desc"],
        "long_desc": meta["long_desc"],
        "children": kids,
        "status": "ok",
    })


@app.route("/api/scenarios/<int:sid>/rename", methods=["POST"])
def rename_scenario(sid):
    data  = request.get_json()
    title = data.get("title", "").strip()[:80]
    if not title:
        return jsonify({"error": "Title required"}), 400
    con = sqlite3.connect(DB_PATH)
    con.execute("UPDATE scenarios SET title=? WHERE id=?", (title, sid))
    con.commit()
    con.close()
    # Update cache metadata too
    cache = get_cache_col()
    if cache:
        try:
            cache.upsert(
                ids=[f"sc_{sid}"],
                metadatas=[{"title": title}]
            )
        except Exception:
            pass
    return jsonify({"status": "renamed"})


@app.route("/api/scenarios/<int:sid>/flag", methods=["POST"])
def flag_scenario(sid):
    data       = request.get_json()
    correction = data.get("correction", "").strip()

    # ── SQLite: mark flagged and store correction text ─────────────────────
    con = sqlite3.connect(DB_PATH)
    con.execute(
        "UPDATE scenarios SET flagged=1, correct=? WHERE id=?",
        (correction, sid),
    )
    con.commit()
    con.close()

    # ── ChromaDB: update or evict the cache entry ──────────────────────────
    cache = get_cache_col()
    doc_id = f"sc_{sid}"
    if cache:
        if correction:
            # Correction provided — rewrite the CODESET block in the cached
            # response so future cache hits return the corrected codes.
            try:
                existing = cache.get(ids=[doc_id], include=["documents", "metadatas"])
                if existing["ids"]:
                    old_response = existing["metadatas"][0].get("response", "")
                    # Strip the old CODESET block (everything from "CODESET:" to end)
                    # and replace with the user-supplied correction.
                    base = old_response.split("\nCODESET:")[0].rstrip()
                    new_response = base + "\nCODESET:\n" + correction
                    cache.upsert(
                        ids=[doc_id],
                        documents=existing["documents"],  # keep original query text
                        metadatas=[{
                            **existing["metadatas"][0],
                            "response":    new_response,
                            "flag_status": "corrected",  # §9 — replaces the bare "flagged": "1"
                        }]
                    )
                    print(f"  ✏️   Cache entry {doc_id} rewritten with corrected CODESET")
                else:
                    print(f"  ⚠️  Cache entry {doc_id} not found — nothing to rewrite")
            except Exception as e:
                print(f"  ⚠️  Cache rewrite error for {doc_id}: {e}")
        else:
            # No correction — evict so future similar queries go live
            try:
                cache.delete(ids=[doc_id])
                print(f"  🗑️   Cache entry {doc_id} evicted (flagged, no correction)")
            except Exception as e:
                print(f"  ⚠️  Cache evict error for {doc_id}: {e}")

    return jsonify({"status": "flagged"})


@app.route("/api/scenarios/<int:sid>", methods=["DELETE"])
def delete_scenario(sid):
    con = sqlite3.connect(DB_PATH)
    con.execute("DELETE FROM scenarios WHERE id=?", (sid,))
    con.commit()
    con.close()
    # Also remove from cache
    try:
        cache = get_cache_col()
    except Exception as e:
        print(f"  ⚠️  get_cache_col() raised while deleting scenario "
              f"{sid}, ChromaDB cleanup skipped: {e}")
        cache = None
    if cache:
        try:
            cache.delete(ids=[f"sc_{sid}"])
            try:
                still_present = cache.get(ids=[f"sc_{sid}"])
                if still_present and still_present.get("ids"):
                    print(f"  ⚠️  Cache delete no-op — sc_{sid} still "
                          f"present after delete() raised no exception")
            except Exception as e:
                print(f"  ⚠️  Cache delete verification read failed for sc_{sid}, cannot confirm delete: {e}")
        except Exception as e:
            print(f"  ⚠️  Cache delete error for sc_{sid}: {e}")
    else:
        print(f"  ⚠️  Cache unavailable — skipped ChromaDB delete "
              f"for sc_{sid}")
    return jsonify({"status": "deleted"})


@app.route("/api/cases/save", methods=["POST"])
def save_case():
    """
    Save a finalized case: full conversation transcript + user-edited codeset.
    Body: {
      title:        str,
      conversation: [ {role, content}, ... ],
      final_codes:  [ {code, desc, type}, ... ],
      tags:         [ str, ... ]
    }
    """
    data         = request.get_json()
    title        = (data.get("title") or "Untitled Case")[:80]
    conversation = data.get("conversation", [])
    final_codes  = data.get("final_codes", [])
    tags         = data.get("tags", ["dx"])
    case_id      = data.get("case_id")  # present when re-finalizing an already-saved case
    role         = data.get("role", "UNKNOWN")  # don't guess (§6) — frontend may not send it yet

    payload = json.dumps({
        "conversation": conversation,
        "final_codes":  final_codes,
    })

    first_user = next((m["content"] for m in conversation if m.get("role") == "user"), title)

    con = sqlite3.connect(DB_PATH)
    if case_id:
        con.execute(
            "UPDATE scenarios SET title=?, query=?, response=?, codes=?, tags=? WHERE id=?",
            (title, first_user[:500], payload, json.dumps(final_codes), json.dumps(tags), case_id)
        )
        new_id = case_id
    else:
        cur = con.execute(
            "INSERT INTO scenarios (title, query, response, codes, tags, source) VALUES (?,?,?,?,?,?)",
            (title, first_user[:500], payload, json.dumps(final_codes), json.dumps(tags), "live")
        )
        new_id = cur.lastrowid
    con.commit()
    con.close()

    last = next((m for m in reversed(conversation) if isinstance(m, dict) and m.get("role") == "assistant"), {})
    last_assistant = last.get("content", "")
    # The model that wrote that answer, as the page kept it in the conversation
    # (answered_by); kept beside the answer in the cache (see cache_store).
    cached_ok = cache_store(first_user, last_assistant, new_id, title, role,
                            providers.clean_answer_model(last.get("answered_by", "")))
    if not cached_ok:
        print(f"  ⚠️  Case #{new_id} saved to SQLite but NOT cached — see reason above")
    print(f"  ✅  Case #{new_id} saved — '{title}' ({len(final_codes)} final codes)")

    return jsonify({"status": "saved", "id": new_id})


@app.route("/api/ncci/check", methods=["POST"])
def ncci_check_endpoint():
    """
    Check a set of billed CPT codes for NCCI PTP bundling conflicts and
    MUE unit-limit overages.
    Body: {
      codes: [str, ...],           required
      units: {code: int, ...}      optional — billed units per code
    }
    NOTE: NCCI is the Medicare/Medicaid standard; commercial payers usually
    but not universally follow it. Absence of an MUE row does not imply
    unlimited units — some MUE values are unpublished by CMS.
    """
    data       = request.get_json() or {}
    codes      = data.get("codes", [])
    units_map  = data.get("units")

    if not codes or not isinstance(codes, list):
        return jsonify({"error": "codes must be a non-empty list"}), 400

    findings = ncci_check(codes, units_map)
    return jsonify({"findings": findings})


@app.route("/api/mednec/check", methods=["POST"])
def mednec_check_endpoint():
    """
    Check whether WPS J5 medical-necessity policy supports a CPT given a
    case's diagnosis codes.
    Body: {
      cpt: str,           required
      dx:  [str, ...]     required (case diagnosis codes, dotted or dotless)
    }
    """
    data = request.get_json() or {}
    cpt  = data.get("cpt")
    dx   = data.get("dx", [])

    if not cpt or not isinstance(cpt, str):
        return jsonify({"error": "cpt must be a non-empty string"}), 400
    if not isinstance(dx, list):
        return jsonify({"error": "dx must be a list"}), 400

    result = determine_medical_necessity(cpt, dx)
    return jsonify(result)


@app.route("/api/mednec/reverse", methods=["POST"])
def mednec_reverse_endpoint():
    """
    Reverse crosswalk: given one diagnosis code, which procedures does WPS J5
    coverage policy list for it, and under which LCD?
    Body: {
      dx: str,            required (dotted or dotless diagnosis code)
    }
    """
    data = request.get_json() or {}
    dx   = data.get("dx")

    if not dx or not isinstance(dx, str):
        return jsonify({"error": "dx must be a non-empty string"}), 400

    result = determine_covered_procedures(dx)
    return jsonify(result)


if __name__ == "__main__":
    init_db()
    get_icd_col()
    get_cache_col()
    print("\n  MedCode AI → http://localhost:%d\n" % local_only.port())
    # On this machine only unless MEDCODE_HOST says otherwise (see local_only.py).
    app.run(host=local_only.host(), port=local_only.port(), debug=True)
