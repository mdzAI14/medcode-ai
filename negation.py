"""
negation.py — deterministic assertion/negation signature parser.

Standalone module per eval/assertion_design.md. Computes a symmetric
assertion signature for clinical query text so a future cache gate (not
wired into app.py by this module) can refuse to serve a semantically
similar but assertion-mismatched cached answer.

Does NOT import app.py and has no ChromaDB/SQLite/network dependency —
it is a pure text function, importable and testable in isolation. The
only file it reads is data/pseudo_negation_lexicon.txt (lazy, cached
after first read).

Two things a caller needs, both specified in eval/assertion_design.md:

    compute_assertion_signature(text) -> frozenset[(span, class)] | "UNPARSEABLE"
    is_servable(candidate, query_sig, query_role, threshold=None) -> (bool, reason)
"""

import json
import os
import re

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LEXICON_PATH = os.path.join(BASE_DIR, "data", "pseudo_negation_lexicon.txt")

UNPARSEABLE = "UNPARSEABLE"
CACHE_THRESHOLD = 0.88  # mirrors app.py's current constant; not imported from it

_MISSING = object()

# ── Concept-span normalization ───────────────────────────────────────────────
# Identical STOPWORDS / significant_words() logic to eval/build_minimal_pairs.py
# (assertion_design.md §1: "reuses the exact significant_words() ... same
# STOPWORDS set, same lowercase-and-tokenize approach"). Duplicated here
# rather than imported: build_minimal_pairs.py does `from app import
# get_icd_col` at module level, which has import-time side effects (creates
# the Flask app, instantiates the Anthropic client) that a standalone parser
# must not trigger just by being imported. Keep the two copies in sync by
# hand if either changes.
STOPWORDS = {
    "of", "the", "and", "or", "in", "with", "to", "a", "an", "for",
    "unspecified", "other", "specified", "site", "encounter",
}


def significant_words(text):
    words = re.findall(r"[a-z0-9]+", text.lower())
    return [w for w in words if w not in STOPWORDS and len(w) > 2]


# ── Pseudo-negation lexicon (non- exception list, §2) ────────────────────────
_NON_TOKEN_RE = re.compile(r"^non-?[a-z]+(?:-[a-z]+)*$")

_pseudo_negation_phrases = None


def _load_pseudo_negation_phrases():
    global _pseudo_negation_phrases
    if _pseudo_negation_phrases is not None:
        return _pseudo_negation_phrases
    phrases = set()
    if os.path.exists(LEXICON_PATH):
        with open(LEXICON_PATH) as f:
            for line in f:
                if line.startswith("#") or line.startswith("  example:") or not line.strip():
                    continue
                phrase = line.split("|", 1)[0].strip()
                if phrase:
                    phrases.add(phrase)
    _pseudo_negation_phrases = phrases
    return phrases


# ── Tokenizer ────────────────────────────────────────────────────────────────
# Words (internal hyphen/slash/apostrophe joins allowed, so "non-pressure",
# "r/o", "s/p" stay single tokens) plus "." ";" as their own tokens (sentence
# terminators) and "," as its own token (list-continuation splitter). Any
# other punctuation is simply not tokenized (treated as whitespace).
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[-'/][a-z0-9]+)*|[.;]|,")


def _tokenize(text):
    text = text.lower().replace("\n", ".")
    return _TOKEN_RE.findall(text)


SENTENCE_END_TOKENS = {".", ";"}
CLAUSE_RESET_WORDS = {"but", "however", "although", "except"}
MAX_SCOPE_WORDS = 6

# ── Trigger tables (§1) ──────────────────────────────────────────────────────
# Each entry: (tuple of tokens, assertion class). Checked longest-first so
# e.g. "no longer present" is matched before bare "no" at the same start
# token. "rule out" / "ruled out" are handled separately below (§1's
# word-order-dependent voice distinction) rather than as fixed entries here.
_RAW_TRIGGERS = [
    # NEGATED
    (("no",), "NEGATED"),
    (("not",), "NEGATED"),
    (("without",), "NEGATED"),
    (("absent",), "NEGATED"),
    (("absence", "of"), "NEGATED"),
    (("denies",), "NEGATED"),
    (("denied",), "NEGATED"),
    (("negative", "for"), "NEGATED"),
    # UNCERTAIN
    (("possible",), "UNCERTAIN"),
    (("probable",), "UNCERTAIN"),
    (("suspected",), "UNCERTAIN"),
    (("likely",), "UNCERTAIN"),
    (("questionable",), "UNCERTAIN"),
    (("cannot", "rule", "out"), "UNCERTAIN"),
    (("can", "not", "rule", "out"), "UNCERTAIN"),
    (("r/o",), "UNCERTAIN"),
    (("differential", "includes"), "UNCERTAIN"),
    (("working", "diagnosis", "of"), "UNCERTAIN"),
    (("compatible", "with"), "UNCERTAIN"),
    (("consistent", "with"), "UNCERTAIN"),
    # SCREENING (checked longest-first so the 4-token phrase wins over the
    # 2-token phrase, which wins over the bare 1-token form)
    (("encounter", "for", "screening", "for"), "SCREENING"),
    (("screening", "for"), "SCREENING"),
    (("screening",), "SCREENING"),
    # HISTORICAL
    (("no", "longer", "present"), "HISTORICAL"),  # must precede bare "no"
    (("personal", "history", "of"), "HISTORICAL"),  # must precede bare "history of"
    (("history", "of"), "HISTORICAL"),
    (("h/o",), "HISTORICAL"),
    (("hx", "of"), "HISTORICAL"),
    (("status", "post"), "HISTORICAL"),
    (("s/p",), "HISTORICAL"),
    (("previously", "diagnosed"), "HISTORICAL"),
    # "resolved" is NOT here — it gets the same bidirectional-voice handling
    # as "rule out"/"ruled out" (see _find_triggers), since real usage is
    # commonly passive ("Pneumonia, resolved.") with the concept before the
    # trigger. Unlike rule/ruled out, its class doesn't flip by direction —
    # always HISTORICAL either way.
    # FAMILY_HISTORY
    (("family", "history", "of"), "FAMILY_HISTORY"),
    (("fh", "of"), "FAMILY_HISTORY"),
    (("maternal", "history", "of"), "FAMILY_HISTORY"),
    (("paternal", "history", "of"), "FAMILY_HISTORY"),
    (("mother", "has"), "FAMILY_HISTORY"),
    (("mother", "had"), "FAMILY_HISTORY"),
    (("father", "has"), "FAMILY_HISTORY"),
    (("father", "had"), "FAMILY_HISTORY"),
    (("sibling", "has"), "FAMILY_HISTORY"),
    (("sibling", "had"), "FAMILY_HISTORY"),
]
# Longest phrase first so same-start-token ambiguities (e.g. "no" vs.
# "no longer present") resolve to the more specific match.
_TRIGGERS = sorted(_RAW_TRIGGERS, key=lambda t: -len(t[0]))

PRECEDENCE = ["NEGATED", "UNCERTAIN", "SCREENING", "FAMILY_HISTORY", "HISTORICAL"]

# Words that are part of the grammar of a trigger phrase itself, not part of
# the concept being asserted about. Stripped from concept spans in addition
# to STOPWORDS — this is what makes "no history of diabetes" resolve both
# the "no" trigger's span and the "history of" trigger's span to the same
# ("diabetes",) tuple, so the §1 precedence rule ("caught by more than one
# trigger... same span") has a matching span to apply precedence to at all.
TRIGGER_VOCAB = {"rule", "ruled", "rules", "out", "cannot", "can", "resolved"}
for _toks, _klass in _RAW_TRIGGERS:
    TRIGGER_VOCAB.update(_toks)


def _concept_words(tokens):
    text = " ".join(tokens)
    return [w for w in significant_words(text) if w not in TRIGGER_VOCAB]


def _split_segments(tokens):
    """Split a token list on ',' / 'and' / 'or' (list continuation, §1)."""
    segments = []
    current = []
    for tok in tokens:
        if tok in (",", "and", "or"):
            if current:
                segments.append(current)
                current = []
        else:
            current.append(tok)
    if current:
        segments.append(current)
    return segments


def _forward_scope(tokens, start):
    """
    Return (window_end_exclusive, cap_fired) for a scope window starting at
    `start`, per §1's reworked two-pass termination model.

    Pass 1 finds the outer bound: the first sentence terminator or
    clause-reset word (unchanged from the original rule) — commas are not
    considered yet.

    Pass 2 decides whether the span between `start` and the outer bound is
    a LIST (contains a bare 'and'/'or'/'and/or' token) or an ordinary
    CLAUSE. List mode keeps the full outer-bound window — commas inside
    still split into separate concept spans downstream (unchanged
    behavior for e.g. "no nausea, vomiting, or diarrhea"). Clause mode ends
    the window at the *first* comma instead, since — by definition of
    "no and/or found" — nothing after that comma grammatically connects
    back to the trigger. This is what stops "...right breast, no current
    disease" (D2) and "...in father, patient asymptomatic" (E2) from
    sweeping the unrelated clause into the trigger's span.

    The 6-word cap applies to whichever window results, counting only
    non-comma tokens. Its practical role is now almost entirely
    list-mode run-on protection (a long enumerated list), since clause-mode
    windows self-terminate at the first comma well before 6 words in
    ordinary prose.
    """
    n = len(tokens)

    outer_end = start
    while outer_end < n:
        tok = tokens[outer_end]
        if tok in SENTENCE_END_TOKENS or tok in CLAUSE_RESET_WORDS:
            break
        outer_end += 1

    is_list = any(tokens[k] in ("and", "or", "and/or") for k in range(start, outer_end))

    if is_list:
        window_end = outer_end
    else:
        window_end = outer_end
        for k in range(start, outer_end):
            if tokens[k] == ",":
                window_end = k
                break

    word_count = sum(1 for k in range(start, window_end) if tokens[k] != ",")
    cap_fired = word_count > MAX_SCOPE_WORDS
    return window_end, cap_fired


# Filler tokens a backward scan may skip over (up to MAX_FILLER_SKIP of
# them) before it starts collecting the actual concept — the bounded
# version of §1's original ".{0,15}" character gap allowance for
# "X ruled out", which turned out to also be exactly what "resolved" needs
# ("Pneumonia, resolved." has a comma directly before the trigger).
FILLER_TOKENS = {",", "is", "was", "are", "were", "has", "have", "been", "being"}
MAX_FILLER_SKIP = 3


def _backward_scope(tokens, before, cap_flag=None):
    """Return the concept token slice preceding index `before` (exclusive)
    for a backward-voice trigger ("X ruled out", "X, resolved."). Skips up
    to MAX_FILLER_SKIP leading filler tokens immediately adjacent to the
    trigger, then collects backward until the nearest ',' / sentence
    terminator / clause-reset word / start of text / MAX_SCOPE_WORDS. A
    comma reached *after* real concept words have started collecting is a
    genuine clause boundary and still stops the scan — the filler-skip only
    forgives a leading gap, not an earlier one."""
    i = before - 1
    skipped = 0
    while i >= 0 and skipped < MAX_FILLER_SKIP and tokens[i] in FILLER_TOKENS:
        i -= 1
        skipped += 1

    collected = []
    word_count = 0
    while i >= 0:
        tok = tokens[i]
        if tok in SENTENCE_END_TOKENS or tok == "," or tok in CLAUSE_RESET_WORDS:
            break
        collected.append(tok)
        word_count += 1
        i -= 1
        if word_count >= MAX_SCOPE_WORDS:
            if cap_flag is not None:
                cap_flag.append(True)
            break
    collected.reverse()
    return collected


def _find_non_lexicon_gap(tokens):
    """Return True if any 'non-' rooted token in `tokens` fails to verify
    against the pseudo-negation lexicon (§2) — the unscopable-trigger case
    that forces the whole signature to UNPARSEABLE."""
    lexicon = _load_pseudo_negation_phrases()
    n = len(tokens)
    for idx, tok in enumerate(tokens):
        if not _NON_TOKEN_RE.match(tok):
            continue
        if idx + 1 < n and tokens[idx + 1] == "elevation":
            combined = f"{tok} elevation"
            if combined in lexicon:
                continue
        if tok in lexicon:
            continue
        return True  # genuine lexicon miss on a non- compound
    return False


def _find_triggers(tokens):
    """Pass A: scan the full token stream left-to-right for every trigger
    occurrence (fixed-table entries + the special bare rule/ruled/rules-out
    voice distinction). Returns a list of (start, end, class, direction)
    where direction is 'forward' or 'backward'."""
    n = len(tokens)
    found = []
    i = 0
    while i < n:
        matched = False
        for toks, klass in _TRIGGERS:
            k = len(toks)
            if tokens[i:i + k] == list(toks):
                found.append((i, i + k, klass, "forward"))
                i += k
                matched = True
                break
        if matched:
            continue
        if tokens[i] in ("rule", "ruled", "rules") and i + 1 < n and tokens[i + 1] == "out":
            backward = _backward_scope(tokens, i)
            if _concept_words(backward):
                found.append((i, i + 2, "NEGATED", "backward"))
            elif tokens[i] == "rule":
                found.append((i, i + 2, "UNCERTAIN", "forward"))
            i += 2
            continue
        if tokens[i] == "resolved":
            # Bidirectional like rule/ruled out, but the class never flips —
            # "Pneumonia, resolved." and "Resolved pneumonia..." mean the
            # same thing, just with the concept on opposite sides.
            backward = _backward_scope(tokens, i)
            if _concept_words(backward):
                found.append((i, i + 1, "HISTORICAL", "backward"))
            else:
                found.append((i, i + 1, "HISTORICAL", "forward"))
            i += 1
            continue
        i += 1
    return found


def compute_assertion_signature(text):
    """
    Compute the deterministic assertion signature for `text` (a clinical
    query/scenario description). Returns either:

      - the sentinel string "UNPARSEABLE" (an unscopable trigger was found —
        either a 'non-' compound not verified in the pseudo-negation
        lexicon, or a scope window that hit the 6-word safety cap before a
        natural terminator — per §1/§2 the caller must fall through to live
        rather than gate on a guess), or

      - a frozenset of (concept_span, assertion_class) tuples, where
        concept_span is itself a sorted tuple of significant words and
        assertion_class is one of NEGATED / UNCERTAIN / HISTORICAL /
        FAMILY_HISTORY. AFFIRMED concepts never appear — an empty frozenset
        means "fully affirmed, as far as this parser can tell."
    """
    if not text:
        return frozenset()

    tokens = _tokenize(text)

    if _find_non_lexicon_gap(tokens):
        return UNPARSEABLE

    triggers = _find_triggers(tokens)

    raw_spans = []  # list of (span_tuple, klass)
    cap_fired = False

    for start, end, klass, direction in triggers:
        if direction == "backward":
            bwd_cap = []
            words = _concept_words(_backward_scope(tokens, start, bwd_cap))
            if bwd_cap:
                cap_fired = True
            if words:
                raw_spans.append((tuple(sorted(words)), klass))
            continue

        scope_end, fired = _forward_scope(tokens, end)
        if fired:
            cap_fired = True
        for segment in _split_segments(tokens[end:scope_end]):
            words = _concept_words(segment)
            if words:
                raw_spans.append((tuple(sorted(words)), klass))

    if cap_fired:
        return UNPARSEABLE

    # Precedence resolution (§1): when the same span is caught by more than
    # one trigger, NEGATED > UNCERTAIN > FAMILY_HISTORY > HISTORICAL wins.
    best = {}
    for span, klass in raw_spans:
        if span not in best or PRECEDENCE.index(klass) < PRECEDENCE.index(best[span]):
            best[span] = klass

    return frozenset(best.items())


# ── is_servable() (§3) ───────────────────────────────────────────────────────
def _get(obj, key):
    if isinstance(obj, dict):
        return obj.get(key, _MISSING)
    return getattr(obj, key, _MISSING)


def _normalize_stored_sig(raw):
    if isinstance(raw, str):
        raw = json.loads(raw)
    return frozenset((tuple(span), klass) for span, klass in raw)


def is_servable(candidate, query_sig, query_role, threshold=None):
    """
    is_servable(candidate, query_sig, query_role) -> (bool, reason)

    Exact predicate per eval/assertion_design.md §3. `candidate` may be a
    dict or an object; it must expose flag_status, similarity, role, and
    assertion_sig (the last as stored: a JSON string, "UNPARSEABLE", or
    already-deserialized list/frozenset of [span, class] pairs).

    Addition beyond the literal §3 pseudocode: if `query_sig` itself is
    "UNPARSEABLE" (the query was unscopable), this refuses immediately —
    the design doc says the *caller* should fall through to live in that
    case, but guarding here too costs nothing and fails the same way if a
    caller forgets to check first.
    """
    if threshold is None:
        threshold = CACHE_THRESHOLD

    if query_sig == UNPARSEABLE:
        return False, "query_unparseable"

    flag_status = _get(candidate, "flag_status")
    if flag_status == "flagged_unresolved":
        return False, "flagged_unresolved"

    similarity = _get(candidate, "similarity")
    if similarity is _MISSING or similarity is None or similarity < threshold:
        return False, "below_threshold"

    role = _get(candidate, "role")
    if role is _MISSING or role is None:
        return False, "missing_role"
    if role != query_role:
        return False, "role_mismatch"

    raw_sig = _get(candidate, "assertion_sig")
    if raw_sig is _MISSING or raw_sig is None or raw_sig == UNPARSEABLE:
        return False, "missing_assertion_sig"

    candidate_sig = _normalize_stored_sig(raw_sig)
    if candidate_sig != query_sig:
        return False, "assertion_mismatch"

    return True, "servable"
