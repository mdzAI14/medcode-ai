"""
mednec.py — WPS-J5 medical-necessity (LCD/Article) crosswalk determination.

Queries mednec.db (see scripts/ingest_mednec.py) READ-ONLY to answer: given a
CPT and a case's diagnosis codes, does WPS J5 coverage policy support medical
necessity for that CPT with those dx?

Determination (CPT C, case dx set D — all dx compared canonical/dotless/UPPER):
Contributing articles = mn_article rows with status='A' whose article_id
appears in mn_article_cpt for CPT C. (The whole DB is already WPS J5 —
no separate jurisdiction filter needed.)
Covered-dx union U = DISTINCT dx_canonical across all contributing articles'
mn_article_dx rows.
  1. No contributing article covers C            -> "no_policy"
  2. Contributing article(s) exist but U is EMPTY -> "no_policy"
     (CPT-only-article safety rule: an empty covered set is NEVER "not_supported")
  3. U non-empty AND (D intersect U) != empty     -> "supported"
  4. U non-empty AND (D intersect U) == empty     -> "not_supported"

Citation is resolved separately from outcome (serve-the-soft-uncited-negative):
among contributing articles, cite ALL distinct r_lcd_id where lcd_resolved=1,
sorted ascending by numeric lcd_id. If none are resolved, citations is empty
and policy_not_nameable=True — the outcome itself is unchanged by citability.
"""

import os
import sqlite3

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MEDNEC_DB_PATH = os.path.join(BASE_DIR, "mednec.db")
MEDNEC_DB_URI = f"file:{MEDNEC_DB_PATH}?mode=ro"


def _get_con():
    """Read-only connection — mode=ro means SQLite refuses any write at the
    OS/file level, not just by convention. Caller closes."""
    return sqlite3.connect(MEDNEC_DB_URI, uri=True)


def _canon_dx(code: str) -> str:
    return code.strip().upper().replace(".", "")


def _canon_cpt(code: str) -> str:
    return code.strip().upper()


def determine_medical_necessity(cpt: str, dx_codes: list) -> dict:
    cpt = _canon_cpt(cpt)
    case_dx = {_canon_dx(c) for c in dx_codes if c and c.strip()}

    con = _get_con()
    try:
        article_rows = con.execute(
            """SELECT a.article_id, a.r_lcd_id, a.lcd_resolved
               FROM mn_article_cpt c
               JOIN mn_article a ON a.article_id = c.article_id
               WHERE c.cpt_code = ? AND a.status = 'A'""",
            (cpt,),
        ).fetchall()

        article_ids = [row[0] for row in article_rows]

        if not article_ids:
            return {
                "outcome": "no_policy",
                "cpt": cpt,
                "matched_dx": [],
                "citations": [],
                "policy_not_nameable": False,
                "covered_dx_count": 0,
                "article_ids": [],
            }

        placeholders = ",".join("?" * len(article_ids))
        dx_rows = con.execute(
            f"""SELECT DISTINCT dx_canonical FROM mn_article_dx
                WHERE article_id IN ({placeholders})""",
            article_ids,
        ).fetchall()
        covered_dx = {row[0] for row in dx_rows}

        # Citation: distinct resolved r_lcd_id among contributing articles,
        # sorted ascending by numeric lcd_id.
        resolved_lcd_ids = sorted({
            row[1] for row in article_rows if row[2] == 1 and row[1]
        }, key=lambda x: int(x))

        citations = []
        if resolved_lcd_ids:
            lcd_placeholders = ",".join("?" * len(resolved_lcd_ids))
            lcd_rows = con.execute(
                f"""SELECT lcd_id, title FROM mn_lcd
                    WHERE lcd_id IN ({lcd_placeholders})""",
                resolved_lcd_ids,
            ).fetchall()
            lcd_titles = {row[0]: row[1] for row in lcd_rows}
            for lcd_id in resolved_lcd_ids:
                citations.append({
                    "lcd": f"L{lcd_id}",
                    "lcd_id": int(lcd_id),
                    "title": lcd_titles.get(lcd_id, ""),
                })

        policy_not_nameable = len(citations) == 0

        if not covered_dx:
            outcome = "no_policy"
            matched_dx = []
        else:
            matched_dx = sorted(case_dx & covered_dx)
            outcome = "supported" if matched_dx else "not_supported"

        return {
            "outcome": outcome,
            "cpt": cpt,
            "matched_dx": matched_dx,
            "citations": citations,
            "policy_not_nameable": policy_not_nameable,
            "covered_dx_count": len(covered_dx),
            "article_ids": article_ids,
        }
    finally:
        con.close()


def determine_covered_procedures(dx: str) -> dict:
    """Reverse crosswalk (see docs/design/reverse_crosswalk_design.md): given
    one diagnosis code, which procedures does WPS J5 coverage policy list for
    it, and under which LCD?

    Matching articles = mn_article rows with status='A' whose article_id
    appears in mn_article_dx for the canonicalized dx.
      1. No matching article lists the dx          -> "dx_not_found"
      2. Matching article(s) exist but the covered
         CPT union is EMPTY                        -> "no_procedures_listed"
         (dx-only-article safety rule, mirroring the forward CPT-only rule;
         unreachable on the 2026-07-19 vintage but built as a guard)
      3. Covered CPT union non-empty               -> "procedures_found"

    Citation is resolved separately from outcome, exactly as in the forward
    direction: cite ALL distinct r_lcd_id where lcd_resolved=1 AND r_lcd_id is
    truthy, sorted ascending by numeric lcd_id. That predicate keeps dangling
    r_lcd_ids and empty-string r_lcd_ids from fabricating L-numbers; when it
    yields nothing, citations is empty and policy_not_nameable=True while the
    outcome itself is unchanged.
    """
    dx = _canon_dx(dx)

    con = _get_con()
    try:
        article_rows = con.execute(
            """SELECT DISTINCT ad.article_id, a.r_lcd_id, a.lcd_resolved
               FROM mn_article_dx ad
               JOIN mn_article a ON a.article_id = ad.article_id
               WHERE ad.dx_canonical = ? AND a.status = 'A'""",
            (dx,),
        ).fetchall()

        if not article_rows:
            return {
                "outcome": "dx_not_found",
                "dx": dx,
                "covered_cpts": [],
                "citations": [],
                "policy_not_nameable": False,
                "covered_cpt_count": 0,
                "article_ids": [],
            }

        article_ids = [row[0] for row in article_rows]

        # Citation: distinct resolved r_lcd_id among matching articles,
        # sorted ascending by numeric lcd_id.
        resolved_lcd_ids = sorted({
            row[1] for row in article_rows if row[2] == 1 and row[1]
        }, key=lambda x: int(x))

        citations = []
        if resolved_lcd_ids:
            lcd_placeholders = ",".join("?" * len(resolved_lcd_ids))
            lcd_rows = con.execute(
                f"""SELECT lcd_id, title FROM mn_lcd
                    WHERE lcd_id IN ({lcd_placeholders})""",
                resolved_lcd_ids,
            ).fetchall()
            lcd_titles = {row[0]: row[1] for row in lcd_rows}
            for lcd_id in resolved_lcd_ids:
                citations.append({
                    "lcd": f"L{lcd_id}",
                    "lcd_id": int(lcd_id),
                    "title": lcd_titles.get(lcd_id, ""),
                })

        policy_not_nameable = len(citations) == 0

        placeholders = ",".join("?" * len(article_ids))
        cpt_rows = con.execute(
            f"""SELECT DISTINCT cpt_code FROM mn_article_cpt
                WHERE article_id IN ({placeholders})""",
            article_ids,
        ).fetchall()
        covered_cpts = sorted({row[0] for row in cpt_rows})

        if not covered_cpts:
            return {
                "outcome": "no_procedures_listed",
                "dx": dx,
                "covered_cpts": [],
                "citations": citations,
                "policy_not_nameable": policy_not_nameable,
                "covered_cpt_count": 0,
                "article_ids": article_ids,
            }

        return {
            "outcome": "procedures_found",
            "dx": dx,
            "covered_cpts": covered_cpts,
            "citations": citations,
            "policy_not_nameable": policy_not_nameable,
            "covered_cpt_count": len(covered_cpts),
            "article_ids": article_ids,
        }
    finally:
        con.close()
