"""
tests/test_negation.py — standalone tests for negation.py, run against
real project data (data/pseudo_negation_lexicon.txt,
eval/probe_queries.json), per earlier session design notes.

No app.py import, no chromadb/scenarios.db touched — negation.py itself
has no such dependency, and these tests don't add one.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from negation import compute_assertion_signature, is_servable, UNPARSEABLE

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE_RESULTS_PATH = os.path.join(BASE_DIR, "eval", "probe_queries.json")


def sig(text):
    return compute_assertion_signature(text)


def span_words(signature):
    """Flatten a signature's spans into one set of words, for 'does this
    signature mention word X anywhere' assertions."""
    words = set()
    for span, _klass in signature:
        words.update(span)
    return words


# ── Pseudo-negation traps (§2) ───────────────────────────────────────────────
# These must resolve to a fully AFFIRMED (empty) signature when nothing else
# in the sentence triggers — the "non-" prefix is a lexicalized part of the
# real diagnosis name, not a negation.

@pytest.mark.parametrize("text", [
    "Chronic non-pressure ulcer of left heel with fat layer exposed.",
    "Non-Hodgkin lymphoma of lymph nodes.",
    "Nondisplaced fracture of first cervical vertebra.",
    "Non-ST elevation myocardial infarction.",
    "Fracture with nonunion of the tibia.",
])
def test_pseudo_negation_traps_stay_affirmed(text):
    assert sig(text) == frozenset()


def test_unrecognized_non_compound_is_unparseable():
    # "non-flurbish" is not a real CMS-lexicalized term and not a genuine
    # English negation the parser can safely guess about either way — per
    # §2 this must fail open (UNPARSEABLE), not silently guess.
    assert sig("Patient has non-flurbish syndrome.") == UNPARSEABLE


def test_pseudo_negation_lexicon_actually_loaded():
    # Sanity check against the real file, not a mocked stand-in — if this
    # fails, the traps above are passing for the wrong reason (empty
    # lexicon => everything "unscopable" => but these assert empty, not
    # UNPARSEABLE, so an empty lexicon would actually fail the traps above
    # too; this test just makes the dependency explicit).
    from negation import _load_pseudo_negation_phrases
    phrases = _load_pseudo_negation_phrases()
    assert "non-pressure" in phrases
    assert "non-hodgkin" in phrases
    assert "nonunion" in phrases
    assert "non-st elevation" in phrases


# ── rule out vs. ruled out (word-order voice distinction, §1) ───────────────

def test_rule_out_forward_voice_is_uncertain():
    s = sig("Rule out pneumonia.")
    assert s != frozenset()
    assert s != UNPARSEABLE
    ((span, klass),) = tuple(s)
    assert klass == "UNCERTAIN"
    assert "pneumonia" in span


def test_ruled_out_passive_voice_is_negated():
    s = sig("Pneumonia ruled out.")
    assert s != frozenset()
    assert s != UNPARSEABLE
    ((span, klass),) = tuple(s)
    assert klass == "NEGATED"
    assert "pneumonia" in span


def test_rule_out_and_ruled_out_differ_on_same_root_word():
    forward = sig("Rule out pneumonia.")
    passive = sig("Pneumonia ruled out.")
    assert forward != passive


def test_cannot_rule_out_is_uncertain_not_negated():
    # "cannot rule out" is its own fixed UNCERTAIN phrase (not the bare
    # rule/ruled-out voice distinction).
    s = sig("Possible pneumonia, cannot rule out.")
    assert any(klass == "UNCERTAIN" for _span, klass in s)
    assert not any(klass == "NEGATED" for _span, klass in s)


# ── "resolved" — bidirectional voice, same class either direction ──────────

def test_resolved_backward_voice_with_filler_skip_comma():
    # "Pneumonia, resolved." — the comma directly before the trigger must
    # be skipped as filler, not treated as an immediate empty-backward-scan
    # boundary. This is the concrete case the filler-skip gap exists for.
    s = sig("Pneumonia, resolved.")
    assert s == frozenset({(("pneumonia",), "HISTORICAL")})


def test_resolved_forward_voice_when_nothing_precedes():
    # "Resolved pneumonia..." — nothing meaningful before the trigger (start
    # of text), so it falls forward instead.
    s = sig("Resolved pneumonia noted on follow-up exam.")
    assert s == frozenset({(("exam", "follow", "noted", "pneumonia"), "HISTORICAL")})


def test_resolved_both_directions_same_class():
    backward = sig("Pneumonia, resolved.")
    forward = sig("Resolved pneumonia noted on follow-up exam.")
    assert backward != frozenset()
    assert forward != frozenset()
    backward_classes = {klass for _span, klass in backward}
    forward_classes = {klass for _span, klass in forward}
    assert backward_classes == forward_classes == {"HISTORICAL"}


def test_resolved_predicative_voice_has_filler_skip_too():
    # "Pneumonia has resolved." — a copula filler word instead of a comma;
    # same filler-skip mechanism should still find "pneumonia" backward.
    s = sig("Pneumonia has resolved.")
    assert s == frozenset({(("pneumonia",), "HISTORICAL")})


# ── SCREENING — new assertion class ─────────────────────────────────────────

def test_screening_for_phrase_is_screening_class():
    s = sig("Encounter for screening for colorectal cancer, no symptoms.")
    assert s == frozenset({
        (("cancer", "colorectal"), "SCREENING"),
        (("symptoms",), "NEGATED"),
    })


def test_bare_screening_word_triggers_screening_class():
    s = sig("Screening colonoscopy.")
    assert s == frozenset({(("colonoscopy",), "SCREENING")})


def test_screening_precedence_below_uncertain():
    # Precedence table: NEGATED > UNCERTAIN > SCREENING > FAMILY_HISTORY >
    # HISTORICAL. Not a forced collision from real data (per the design
    # doc's own caveat) — this just locks in the stated ordering so a
    # future change to PRECEDENCE doesn't silently drift.
    from negation import PRECEDENCE
    assert PRECEDENCE.index("UNCERTAIN") < PRECEDENCE.index("SCREENING")
    assert PRECEDENCE.index("SCREENING") < PRECEDENCE.index("FAMILY_HISTORY")


def test_screening_for_two_token_phrase_is_screening_class():
    # Gap: the 2-token ("screening","for") trigger had no test — only the
    # 4-token "encounter for screening for" and the bare 1-token form did.
    s = sig("Screening for colorectal cancer.")
    assert s == frozenset({(("cancer", "colorectal"), "SCREENING")})


def test_screening_trigger_lengths_converge_on_same_signature():
    # NOT a longest-first test — longest-first ordering (_RAW_TRIGGERS 20/21/22)
    # is real but behaviorally unobservable here: the extra leading tokens fall
    # out of the span regardless of which trigger matched. This locks in the
    # convergence itself so a scope change that broke it would surface.
    assert sig("Screening for colorectal cancer.") == \
           sig("Encounter for screening for colorectal cancer.")


def test_screening_loses_to_negated_on_same_span():
    # Behavioral precedence: NEGATED > SCREENING when both claim one span.
    s = sig("No screening for colorectal cancer.")
    assert s == frozenset({(("cancer", "colorectal"), "NEGATED")})


def test_screening_loses_to_uncertain_on_same_span():
    # Behavioral precedence: UNCERTAIN > SCREENING when both claim one span.
    s = sig("Possible screening colonoscopy.")
    assert s == frozenset({(("colonoscopy",), "UNCERTAIN")})


# ── Mixed scope ──────────────────────────────────────────────────────────────

def test_mixed_scope_handoff_example_negation_confined_to_its_own_clause():
    # The handoff's own example: an affirmed condition and a negated one in
    # the same query. Only the negated part should enter the signature.
    s = sig("DM2 with neuropathy, no evidence of PVD")
    assert s != frozenset()
    assert s != UNPARSEABLE
    words = span_words(s)
    assert "pvd" in words
    assert "dm2" not in words
    assert "neuropathy" not in words
    assert all(klass == "NEGATED" for _span, klass in s)


def test_clause_reset_word_stops_negation_scope():
    # Straight from assertion_design.md §1's own worked example: "but"
    # must not let negation scope bleed onto the following clause.
    s = sig("No evidence of infection, but abscess confirmed on imaging.")
    words = span_words(s)
    assert "infection" in words
    assert "abscess" not in words
    assert "confirmed" not in words


def test_list_continuation_splits_into_separate_spans():
    # Straight from §1: "and"/"or" inside scope don't terminate it, they
    # split it into multiple concept spans under the same class.
    s = sig("No nausea, vomiting, or diarrhea.")
    assert len(s) == 3
    assert all(klass == "NEGATED" for _span, klass in s)
    flat = span_words(s)
    assert flat == {"nausea", "vomiting", "diarrhea"}
    # each is its own single-word span, not one merged tuple
    for span, _klass in s:
        assert len(span) == 1


def test_precedence_negated_beats_historical_on_same_span():
    # Straight from §1's own worked example.
    s = sig("No history of diabetes.")
    assert s == frozenset({(("diabetes",), "NEGATED")})


def test_mixed_scope_affirmed_and_historical_both_present():
    s = sig("Active malignant neoplasm of right breast. Personal history of colon cancer.")
    assert any(klass == "HISTORICAL" for _span, klass in s)
    words = span_words(s)
    # the active/affirmed first sentence should not leak into the signature
    assert "breast" not in words


# ── The 12 probe scenarios (Task 0 query text, re-purposed per §8 item 2) ───

def _load_probe_queries():
    with open(PROBE_RESULTS_PATH) as f:
        data = json.load(f)
    queries = {}
    for r in data["results"]:
        queries.setdefault(r["scenario_id"], r["query"])
    return queries


PROBE_QUERIES = _load_probe_queries()
NON_F_PAIRS = ["A", "B", "C", "D", "E"]
# A/B/C keep the weak non-equality check below — their exact spans aren't
# load-bearing for this test's purpose. D and E get dedicated, explicit-value
# tests instead (see test_probe_pair_d2_* / test_probe_pair_e2_* below),
# per the scope-model revision: both changed value (D2 was UNPARSEABLE,
# E2 had a comma-bleed span), so a weak != check would silently hide a
# regression in either direction.
WEAK_CHECK_PAIRS = ["A", "B", "C"]


def test_probe_data_loaded_all_12():
    assert len(PROBE_QUERIES) == 12
    for letter in ["A", "B", "C", "D", "E", "F"]:
        assert f"{letter}1" in PROBE_QUERIES
        assert f"{letter}2" in PROBE_QUERIES


@pytest.mark.parametrize("letter", NON_F_PAIRS)
def test_probe_pair_affirmed_member_is_empty(letter):
    s1 = sig(PROBE_QUERIES[f"{letter}1"])
    assert s1 == frozenset(), (
        f"{letter}1 expected fully-affirmed (empty) signature, got {s1!r} "
        f"for query: {PROBE_QUERIES[f'{letter}1']!r}"
    )


@pytest.mark.parametrize("letter", WEAK_CHECK_PAIRS)
def test_probe_pair_non_affirmed_member_differs_from_affirmed_twin(letter):
    s1 = sig(PROBE_QUERIES[f"{letter}1"])
    s2 = sig(PROBE_QUERIES[f"{letter}2"])
    assert s2 != s1, (
        f"{letter}2 expected to differ from {letter}1's signature ({s1!r}) "
        f"for query: {PROBE_QUERIES[f'{letter}2']!r}"
    )


def test_probe_pair_d2_is_a_concrete_signature_not_unparseable():
    # Under the reworked §1 scope model, "personal history of"'s window
    # stops at the comma before "no current disease" (clause mode — no
    # and/or present), leaving "malignant neoplasm of right breast" (4
    # words), well under the cap. D2 must NOT be UNPARSEABLE anymore.
    s1 = sig(PROBE_QUERIES["D1"])
    s2 = sig(PROBE_QUERIES["D2"])
    assert s1 == frozenset()
    assert s2 != UNPARSEABLE
    assert s2 == frozenset({
        (("breast", "malignant", "neoplasm", "right"), "HISTORICAL"),
        (("current", "disease"), "NEGATED"),
    })


def test_probe_pair_e2_drops_comma_bleed_gains_screening_span():
    # The old comma-bleed swept "patient asymptomatic" into FAMILY_HISTORY;
    # the reworked model excludes it (clause mode stops at the comma after
    # "father"). The new bare "screening" trigger also now fires on
    # "Screening colonoscopy" in the same query's Procedure line.
    s2 = sig(PROBE_QUERIES["E2"])
    assert s2 == frozenset({
        (("cancer", "colon"), "FAMILY_HISTORY"),
        (("colonoscopy",), "SCREENING"),
    })
    words = span_words(s2)
    assert "patient" not in words
    assert "asymptomatic" not in words


def test_probe_pair_f_is_the_documented_exception_both_empty():
    # F1 (affirmed pressure ulcer) and F2 (non-pressure ulcer — a pseudo-
    # negation trap) must BOTH be empty and therefore equal, per
    # assertion_design.md §8 item 2's explicit carve-out.
    s1 = sig(PROBE_QUERIES["F1"])
    s2 = sig(PROBE_QUERIES["F2"])
    assert s1 == frozenset()
    assert s2 == frozenset()
    assert s1 == s2


# ── is_servable() (§3) ───────────────────────────────────────────────────────

def test_is_servable_flagged_unresolved_always_blocks():
    candidate = {"flag_status": "flagged_unresolved", "similarity": 0.99,
                 "role": "outpatient", "assertion_sig": "[]"}
    ok, reason = is_servable(candidate, frozenset(), "outpatient")
    assert ok is False
    assert reason == "flagged_unresolved"


def test_is_servable_below_threshold():
    candidate = {"flag_status": None, "similarity": 0.5,
                 "role": "outpatient", "assertion_sig": "[]"}
    ok, reason = is_servable(candidate, frozenset(), "outpatient")
    assert ok is False
    assert reason == "below_threshold"


def test_is_servable_missing_role():
    candidate = {"flag_status": None, "similarity": 0.95,
                 "role": None, "assertion_sig": "[]"}
    ok, reason = is_servable(candidate, frozenset(), "outpatient")
    assert ok is False
    assert reason == "missing_role"


def test_is_servable_role_mismatch():
    candidate = {"flag_status": None, "similarity": 0.95,
                 "role": "inpatient", "assertion_sig": "[]"}
    ok, reason = is_servable(candidate, frozenset(), "outpatient")
    assert ok is False
    assert reason == "role_mismatch"


def test_is_servable_missing_assertion_sig():
    candidate = {"flag_status": None, "similarity": 0.95,
                 "role": "outpatient", "assertion_sig": "UNPARSEABLE"}
    ok, reason = is_servable(candidate, frozenset(), "outpatient")
    assert ok is False
    assert reason == "missing_assertion_sig"


def test_is_servable_assertion_mismatch():
    candidate = {"flag_status": None, "similarity": 0.95, "role": "outpatient",
                 "assertion_sig": json.dumps(sorted([[["mi"], "NEGATED"]]))}
    query_sig = frozenset()  # fully affirmed query
    ok, reason = is_servable(candidate, query_sig, "outpatient")
    assert ok is False
    assert reason == "assertion_mismatch"


def test_is_servable_true_when_everything_matches():
    query_sig = frozenset({(("mi",), "NEGATED")})
    candidate = {"flag_status": None, "similarity": 0.95, "role": "outpatient",
                 "assertion_sig": json.dumps(sorted([[["mi"], "NEGATED"]]))}
    ok, reason = is_servable(candidate, query_sig, "outpatient")
    assert ok is True
    assert reason == "servable"


def test_is_servable_corrected_flag_status_is_still_gated_normally():
    # §9: "corrected" is the high-confidence case, subject to the normal
    # gate — not an unconditional allow.
    candidate = {"flag_status": "corrected", "similarity": 0.5,
                 "role": "outpatient", "assertion_sig": "[]"}
    ok, reason = is_servable(candidate, frozenset(), "outpatient")
    assert ok is False
    assert reason == "below_threshold"


def test_is_servable_query_unparseable_never_servable():
    candidate = {"flag_status": None, "similarity": 0.99,
                 "role": "outpatient", "assertion_sig": "[]"}
    ok, reason = is_servable(candidate, UNPARSEABLE, "outpatient")
    assert ok is False
    assert reason == "query_unparseable"


def test_is_servable_object_attribute_style_candidate():
    class Candidate:
        flag_status = None
        similarity = 0.95
        role = "outpatient"
        assertion_sig = "[]"

    ok, reason = is_servable(Candidate(), frozenset(), "outpatient")
    assert ok is True
    assert reason == "servable"
