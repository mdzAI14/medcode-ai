"""
ncci_checker.py — NCCI PTP bundling conflicts + MUE unit-limit checks.

Queries ncci.db (see ingest_ncci.py) to flag likely billing issues before
a claim goes out:
  - PTP: two CPT codes that CMS says shouldn't be billed together
         (modifier_indicator=0), or only with an appropriate modifier
         and clinical justification (modifier_indicator=1).
  - MUE: a single CPT code billed with more units than CMS allows
         per line/date of service.

CAVEAT (surface this to users, not just developers): NCCI edits are the
Medicare/Medicaid standard. Commercial payers usually but do not
universally adopt them — findings should be read as "likely per NCCI,"
not a guarantee for every payer. Absence of an MUE row does not mean
unlimited units are allowed; some MUE values are unpublished by CMS.
"""

import itertools
import os
import sqlite3

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
NCCI_DB_PATH = os.path.join(BASE_DIR, "ncci.db")

MUE_STRICTNESS = {
    1: "may be appealable with supporting documentation",
    2: "absolute cap — not appealable",
    3: "may be appealable with supporting documentation",
}


def _get_ptp_edit(con, code_a, code_b):
    """Active PTP edit between two codes, checked in both directions.
    At most one active edit can exist per unordered pair (verified against
    the CMS data — the ingest enforces this with a partial unique index)."""
    row = con.execute(
        """SELECT column1_code, column2_code, modifier_indicator, rationale
           FROM ptp_edits
           WHERE deletion_date IS NULL
             AND ((column1_code=? AND column2_code=?)
                  OR (column1_code=? AND column2_code=?))""",
        (code_a, code_b, code_b, code_a),
    ).fetchone()
    return row


def _get_mue(con, code):
    return con.execute(
        "SELECT mue_value, mai, adjudication_indicator FROM mue_edits WHERE hcpcs_cpt_code=?",
        (code,),
    ).fetchone()


def ncci_check(cpt_codes: list, units_map: dict = None) -> list:
    """
    Check a list of billed CPT codes for NCCI PTP conflicts and MUE overages.

    Args:
        cpt_codes: list of CPT/HCPCS code strings billed together.
        units_map: optional dict of {code: billed_units} to check against MUE.

    Returns:
        list of finding dicts:
          {
            "type":     "ptp" | "mue",
            "severity": "error" | "warning",
            "codes":    [code, ...],
            "message":  str,
            ...type-specific fields
          }
    """
    findings = []
    codes = [c.strip().upper() for c in cpt_codes if c and c.strip()]

    con = sqlite3.connect(NCCI_DB_PATH)
    con.row_factory = sqlite3.Row

    # --- PTP pairwise checks ---
    for code_a, code_b in itertools.combinations(sorted(set(codes)), 2):
        edit = _get_ptp_edit(con, code_a, code_b)
        if edit is None:
            continue

        modifier_indicator = edit["modifier_indicator"]
        if modifier_indicator == 9:
            # Not a real edit for bundling purposes.
            continue

        comprehensive_code = edit["column1_code"]
        denied_code = edit["column2_code"]

        if modifier_indicator == 0:
            findings.append({
                "type": "ptp",
                "severity": "error",
                "codes": [comprehensive_code, denied_code],
                "comprehensive_code": comprehensive_code,
                "denied_code": denied_code,
                "modifier_indicator": 0,
                "message": (
                    f"{comprehensive_code} and {denied_code} are billed together, but NCCI "
                    f"disallows this pair under any modifier — {denied_code} is the "
                    f"'Column 2' (denied) code and will not be separately reimbursed "
                    f"when billed with {comprehensive_code}."
                ),
                "rationale": edit["rationale"],
            })
        elif modifier_indicator == 1:
            findings.append({
                "type": "ptp",
                "severity": "warning",
                "codes": [comprehensive_code, denied_code],
                "comprehensive_code": comprehensive_code,
                "denied_code": denied_code,
                "modifier_indicator": 1,
                "message": (
                    f"{comprehensive_code} and {denied_code} have an NCCI edit that allows "
                    f"separate reimbursement only with an appropriate modifier (e.g. 59 or "
                    f"one of the X{{EPSU}} modifiers) AND only if the services are clinically "
                    f"distinct. Do not append a modifier automatically — confirm clinical "
                    f"distinctness first."
                ),
                "rationale": edit["rationale"],
            })

    # --- MUE unit checks ---
    if units_map:
        for code, units in units_map.items():
            code = code.strip().upper()
            mue = _get_mue(con, code)
            if mue is None:
                # No MUE row does not mean unlimited units are allowed —
                # some MUE values are unpublished by CMS.
                continue
            mue_value = mue["mue_value"]
            if units is None or units <= mue_value:
                continue

            mai = mue["mai"]
            strictness = MUE_STRICTNESS.get(mai, "strictness unknown — verify manually")
            severity = "error" if mai == 2 else "warning"

            findings.append({
                "type": "mue",
                "severity": severity,
                "codes": [code],
                "billed_units": units,
                "mue_value": mue_value,
                "mai": mai,
                "message": (
                    f"{code} billed at {units} units exceeds the MUE maximum of "
                    f"{mue_value} (MAI {mai}: {strictness})."
                ),
                "rationale": mue["adjudication_indicator"],
            })

    con.close()
    return findings
