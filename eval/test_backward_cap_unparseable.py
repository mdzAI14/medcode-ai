#!/usr/bin/env python3
"""
eval/test_backward_cap_unparseable.py — regression test locking the fix for
the backward-scope cap asymmetry (2026-07-29 session).

THE BUG (pre-fix): compute_assertion_signature()'s forward scope path returned
the UNPARSEABLE sentinel when a scope window overran the 6-word cap without a
natural terminator, per the cap->UNPARSEABLE contract in
eval/assertion_design.md (the cap firing means "cannot confidently compute a
signature" -> fall through to live rather than gate on a guess). The BACKWARD
scope path silently truncated to ~6 words and returned a confident (but
guessed) signature instead — the single failure mode assertion_design.md's
north star names as most expensive (serving stale/wrong content). "ruled out"
(NEGATED, backward) and "resolved" (HISTORICAL, backward) are the affected
backward-voice triggers.

THE FIX: _backward_scope() gained an optional cap_flag out-param; the backward
branch of compute_assertion_signature() threads a flag through and sets
cap_fired when the backward window is truncated by the cap, reaching the same
shared `if cap_fired: return UNPARSEABLE` the forward path already used. The
two _find_triggers() call sites pass no flag (default None) and are unaffected.

These three cases are the exact probe inputs used to verify the fix in-session.
Pure parser only — no ChromaDB, no service, no API, no DB. Run standalone:
    python3 eval/test_backward_cap_unparseable.py
Exit 0 = pass, exit 1 = fail.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from negation import compute_assertion_signature, UNPARSEABLE


def main():
    failures = []

    # Case 1: backward-voice trigger ("ruled out") whose scope overruns the
    # 6-word cap. Pre-fix this silently truncated (dropping "chronic") and
    # returned a confident NEGATED signature. Post-fix it must refuse.
    text_bwd_over = (
        "chronic obstructive pulmonary disease acute bacterial pneumonia ruled out"
    )
    sig = compute_assertion_signature(text_bwd_over)
    if sig != UNPARSEABLE:
        failures.append(
            f"BACKWARD over-cap: expected UNPARSEABLE, got {sig!r}\n"
            f"  input: {text_bwd_over}"
        )

    # Case 2: forward analog at comparable length must ALSO be UNPARSEABLE.
    # Guards against a regression that would only fix backward by breaking
    # forward, or vice versa — the two paths must stay symmetric.
    text_fwd_over = (
        "history of chronic obstructive pulmonary disease acute bacterial pneumonia"
    )
    sig = compute_assertion_signature(text_fwd_over)
    if sig != UNPARSEABLE:
        failures.append(
            f"FORWARD over-cap: expected UNPARSEABLE, got {sig!r}\n"
            f"  input: {text_fwd_over}"
        )

    # Case 3: NEGATIVE control — a backward-voice trigger UNDER the cap must
    # still parse to its normal signature. This is the guard against
    # over-refusing: the fix must fire ONLY on truncation, never on ordinary
    # short backward scopes.
    text_bwd_under = "acute pneumonia ruled out"
    sig = compute_assertion_signature(text_bwd_under)
    expected = frozenset({(("acute", "pneumonia"), "NEGATED")})
    if sig != expected:
        failures.append(
            f"BACKWARD under-cap control: expected {expected!r}, got {sig!r}\n"
            f"  input: {text_bwd_under}"
        )

    if failures:
        print("FAIL — backward cap regression test:")
        for f in failures:
            print(f"  - {f}")
        sys.exit(1)

    print("PASS — backward cap UNPARSEABLE regression (3/3 cases):")
    print("  1. backward over-cap  -> UNPARSEABLE")
    print("  2. forward over-cap   -> UNPARSEABLE (symmetric)")
    print("  3. backward under-cap -> normal signature (no over-refusal)")
    sys.exit(0)


if __name__ == "__main__":
    main()
