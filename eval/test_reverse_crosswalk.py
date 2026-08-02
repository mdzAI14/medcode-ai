#!/usr/bin/env python3
"""
eval/test_reverse_crosswalk.py — regression test for the reverse mednec
crosswalk, determine_covered_procedures() (2026-07-30 session).

WHAT THIS LOCKS (see docs/design/reverse_crosswalk_design.md):
  1. The procedures_found return shape, and the coupling between an empty
     citations list and policy_not_nameable=True.
  2. The citation-render path — "L"+lcd_id with a real mn_lcd title — and,
     critically, that no citation names an lcd_id absent from mn_lcd. The
     design's §8 footguns are 66 articles with DANGLING r_lcd_ids and 12 with
     EMPTY-STRING r_lcd_ids; the citation predicate (lcd_resolved==1 AND
     truthy r_lcd_id, mirroring forward mednec.py:86) must keep both from
     fabricating an L-number.
  3. The dx_not_found guard shape.
  4. Reverse<->forward round-trip agreement: a CPT returned for a dx must,
     run back through determine_medical_necessity(), match that dx.

Design choice A (structure-only): every assertion is a stable invariant that
survives a mednec.db re-ingest — NO hardcoded dx, L-number, or CPT count.
Fixtures are discovered from the DB at runtime, so a quarterly refresh cannot
silently rot this test into a false pass.

Reads mednec.db READ-ONLY; the functions under test only SELECT. No ChromaDB,
no service, no API, no DB writes. Run standalone:
    python3 eval/test_reverse_crosswalk.py
Exit 0 = pass, exit 1 = fail.
"""

import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from mednec import determine_covered_procedures, determine_medical_necessity

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(ROOT, "mednec.db")

# A dx that must not exist in mn_article_dx; verified absent before use.
BOGUS_DX = "ZZ999"


def _canon(code):
    """Match mednec._canon_dx's comparison form (dotless, upper)."""
    return str(code).replace(".", "").upper()


def _lcd_exists(con, lcd_id):
    return con.execute(
        "SELECT 1 FROM mn_lcd WHERE CAST(lcd_id AS TEXT) = CAST(? AS TEXT)",
        (lcd_id,),
    ).fetchone() is not None


def _citation_failures(con, citations, ctx):
    """Invariants every rendered citation must satisfy, in either branch."""
    out = []
    for c in citations:
        if not str(c.get("lcd", "")).startswith("L"):
            out.append(f"{ctx}: citation lcd not L-prefixed: {c!r}")
        if not _lcd_exists(con, c.get("lcd_id")):
            out.append(
                f"{ctx}: lcd_id {c.get('lcd_id')!r} absent from mn_lcd "
                f"— FABRICATED L-number: {c!r}"
            )
        if not c.get("title"):
            out.append(f"{ctx}: resolved citation has empty title: {c!r}")
    return out


def main():
    failures = []
    passed = []
    skipped = []

    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        # --- fixture discovery (drift-tolerant; absence is an ABORT, not a
        #     test failure — it means the vintage cannot exercise the path) ---
        row_any = con.execute(
            """SELECT ad.dx_canonical FROM mn_article_dx ad
               JOIN mn_article a     ON a.article_id = ad.article_id
               JOIN mn_article_cpt c ON c.article_id = ad.article_id
               WHERE a.status = 'A'
               ORDER BY ad.dx_canonical LIMIT 1"""
        ).fetchone()
        if not row_any:
            print("ABORT — no active dx with covered CPTs on this vintage; "
                  "cannot run reverse crosswalk test.")
            sys.exit(1)
        dx_any = row_any[0]

        row_cited = con.execute(
            """SELECT ad.dx_canonical FROM mn_article_dx ad
               JOIN mn_article a     ON a.article_id = ad.article_id
               JOIN mn_article_cpt c ON c.article_id = ad.article_id
               WHERE a.status = 'A' AND a.lcd_resolved = 1
                 AND a.r_lcd_id IS NOT NULL AND a.r_lcd_id != ''
               ORDER BY ad.dx_canonical LIMIT 1"""
        ).fetchone()
        dx_cited = row_cited[0] if row_cited else None

        if con.execute(
            "SELECT 1 FROM mn_article_dx WHERE dx_canonical = ?", (BOGUS_DX,)
        ).fetchone():
            print(f"ABORT — bogus fixture {BOGUS_DX} unexpectedly present in "
                  f"mn_article_dx; choose another sentinel.")
            sys.exit(1)

        # --- Case 1: procedures_found shape + uncited<->not-nameable coupling ---
        case1 = []
        r = determine_covered_procedures(dx_any)
        if r.get("outcome") != "procedures_found":
            case1.append(
                f"CASE 1 (dx={dx_any}): expected outcome 'procedures_found', "
                f"got {r.get('outcome')!r}"
            )
        else:
            cpts = r.get("covered_cpts")
            if not isinstance(cpts, list) or not cpts:
                case1.append(f"CASE 1 (dx={dx_any}): covered_cpts empty or not a list: {cpts!r}")
            if r.get("covered_cpt_count") != len(cpts or []):
                case1.append(
                    f"CASE 1 (dx={dx_any}): covered_cpt_count "
                    f"{r.get('covered_cpt_count')!r} != len(covered_cpts) {len(cpts or [])}"
                )
            if _canon(r.get("dx")) != _canon(dx_any):
                case1.append(
                    f"CASE 1: echoed dx {r.get('dx')!r} does not canonicalize to {dx_any!r}"
                )
            aids = r.get("article_ids")
            if not isinstance(aids, list) or not aids:
                case1.append(f"CASE 1 (dx={dx_any}): article_ids empty or not a list: {aids!r}")
            # The load-bearing coupling: no citations <=> policy_not_nameable.
            if (len(r.get("citations") or []) == 0) != (r.get("policy_not_nameable") is True):
                case1.append(
                    f"CASE 1 (dx={dx_any}): citations/policy_not_nameable coupling broken — "
                    f"{len(r.get('citations') or [])} citations, "
                    f"policy_not_nameable={r.get('policy_not_nameable')!r}"
                )
            case1.extend(_citation_failures(con, r.get("citations") or [], f"CASE 1 (dx={dx_any})"))
        failures.extend(case1)
        if not case1:
            passed.append(f"procedures_found shape + citation coupling (dx={dx_any})")

        # --- Case 2: citation render on a resolved-LCD fixture ---
        if dx_cited:
            case2 = []
            rc = determine_covered_procedures(dx_cited)
            if rc.get("outcome") != "procedures_found":
                case2.append(
                    f"CASE 2 (dx={dx_cited}): expected 'procedures_found', got {rc.get('outcome')!r}"
                )
            if not rc.get("citations"):
                case2.append(f"CASE 2 (dx={dx_cited}): resolved-LCD fixture produced no citations")
            if rc.get("policy_not_nameable") is not False:
                case2.append(
                    f"CASE 2 (dx={dx_cited}): resolved LCD but "
                    f"policy_not_nameable={rc.get('policy_not_nameable')!r}"
                )
            case2.extend(_citation_failures(con, rc.get("citations") or [], f"CASE 2 (dx={dx_cited})"))
            failures.extend(case2)
            if not case2:
                passed.append(f"citation render, no fabricated L-number (dx={dx_cited})")
        else:
            skipped.append("citation-render path: no resolved-LCD fixture on this vintage")

        # --- Case 3: bogus dx -> dx_not_found guard ---
        case3 = []
        g = determine_covered_procedures(BOGUS_DX)
        if g.get("outcome") != "dx_not_found":
            case3.append(f"CASE 3: expected outcome 'dx_not_found', got {g.get('outcome')!r}")
        if g.get("policy_not_nameable") is not False:
            case3.append(
                f"CASE 3: dx_not_found must set policy_not_nameable False, "
                f"got {g.get('policy_not_nameable')!r}"
            )
        if g.get("covered_cpts") != [] or g.get("citations") != [] or g.get("covered_cpt_count") != 0:
            case3.append(f"CASE 3: guard payload not empty: {g!r}")
        failures.extend(case3)
        if not case3:
            passed.append("dx_not_found guard shape")

        # --- Case 4: reverse<->forward round-trip agreement ---
        case4 = []
        if r.get("covered_cpts"):
            cpt = r["covered_cpts"][0]
            f = determine_medical_necessity(cpt, [dx_any])
            back = {_canon(x) for x in (f.get("matched_dx") or [])}
            if _canon(dx_any) not in back:
                case4.append(
                    f"CASE 4: round-trip broken — forward({cpt!r}, [{dx_any!r}]) "
                    f"matched_dx={f.get('matched_dx')!r} does not contain {dx_any!r}"
                )
            failures.extend(case4)
            if not case4:
                passed.append(f"round-trip agreement (cpt={cpt} <-> dx={dx_any})")
        else:
            skipped.append("round-trip: case 1 returned no covered_cpts to probe")
    finally:
        con.close()

    if failures:
        print("FAIL — reverse crosswalk regression test:")
        for f in failures:
            print(f"  - {f}")
        sys.exit(1)

    print(f"PASS — reverse crosswalk regression ({len(passed)}/{len(passed)} checks):")
    for i, p in enumerate(passed, 1):
        print(f"  {i}. {p}")
    for s in skipped:
        print(f"  SKIP: {s}")
    sys.exit(0)


if __name__ == "__main__":
    main()
