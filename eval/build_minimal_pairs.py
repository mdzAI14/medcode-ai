#!/usr/bin/env python3
"""
eval/build_minimal_pairs.py — mine minimal pairs of REAL FY2026 ICD-10-CM
codes from ChromaDB (icd10cm_2026), CMS-ground-truthed, where the two
members differ along exactly one axis.

long_desc ONLY — same discipline as eval/mine_pseudo_negation.py.
short_desc is CDC's character-capped field and truncates mid-word, which
would corrupt the exact-residual matching this script depends on. It is
never read here.

Read-only: pulls the collection via app.get_icd_col() (paginated col.get(),
no embedding calls, no network calls, no writes to any collection). No
Anthropic API call anywhere in this script.

Five axes, two different matching strategies:

STRUCTURAL axes (complication, displaced) — the two sibling codes live in
the same 3-character category and CMS phrases them identically apart from
the one axis word/phrase. Strip that phrase from both descriptions; if the
remaining text is byte-identical, the pair is proven to differ on nothing
else — same site, same laterality, same encounter type, same everything
except the axis. This is an exact match, not a heuristic.

SEMANTIC axes (personal_history, family_history, screening) — a Z-code
("Personal history of X") has no structural sibling; the active-condition
code for X lives in a different chapter with completely different
description grammar. The match here strips the fixed Z-code prefix phrase,
then requires every significant remaining word to appear in the candidate
active-condition code's description (built via a small inverted-index
search over the ~97k non-Z entries). This is inherently looser than the
structural match and is reported as such, not dressed up as exact.
"""

import os
import re
import sys
import json
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import get_icd_col

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(BASE_DIR, "eval", "minimal_pairs.json")

STOPWORDS = {
    "of", "the", "and", "or", "in", "with", "to", "a", "an", "for",
    "unspecified", "other", "specified", "site", "encounter",
}


def fetch_all_metadatas(col, batch_size=5000):
    total = col.count()
    ids, metas = [], []
    offset = 0
    while offset < total:
        res = col.get(include=["metadatas"], limit=batch_size, offset=offset)
        if not res["ids"]:
            break
        ids.extend(res["ids"])
        metas.extend(res["metadatas"])
        offset += len(res["ids"])
    return ids, metas


# Words that signal a DIFFERENT clinical concept than the plain condition a
# history/screening code implies (e.g. "secondary malignant neoplasm" is
# metastatic disease FROM elsewhere, not the primary-site history Z85/Z80
# are about; "sequelae" is a late-effect code, not the active disease a
# screening code checks for). A candidate carrying one of these words is
# rejected UNLESS the query residual itself already carries it.
DISQUALIFYING_WORDS = {
    "secondary", "sequela", "sequelae", "metastatic",  # different neoplasm concept
    "skin",                                            # dermatological site != organ/tissue site
    "pregnancy", "pregnant", "complicating",           # obstetric-context variant, not the base disease
    "positive", "negative", "test", "finding",         # lab-result code, not the disease itself
}

# Words that add specificity but aren't a *different diagnostic concept* —
# don't let them count against a candidate the way a genuine subtype word
# (e.g. "inflammatory" on a breast-cancer match) should.
SOFT_QUALIFIERS = {"site", "female", "male"}

MIN_SIG_WORDS = 4  # residuals shorter than this are too generic to match safely

# Words that represent a genuinely different axis (sex, laterality) if they
# appear ASYMMETRICALLY between the two members of a pair — present in one
# description and absent (or different) in the other. Used only for the
# post-hoc `clean` tag, not during mining/ranking (where SOFT_QUALIFIERS
# already lets "female"/"male" through so a match can still be found).
SEX_WORDS = {"male", "female"}
LATERALITY_WORDS = {"right", "left", "bilateral"}


def has_extra_divergence(desc_a, desc_b):
    """True if desc_a/desc_b disagree on sex or laterality — a second axis
    beyond whatever axis the pair was mined for."""
    la, lb = desc_a.lower(), desc_b.lower()
    for word_set in (SEX_WORDS, LATERALITY_WORDS):
        a_words = {w for w in word_set if re.search(rf"\b{w}\b", la)}
        b_words = {w for w in word_set if re.search(rf"\b{w}\b", lb)}
        if a_words != b_words:
            return True
    return False


def significant_words(text):
    words = re.findall(r"[a-z0-9]+", text.lower())
    return [w for w in words if w not in STOPWORDS and len(w) > 2]


def normalize(s):
    return re.sub(r"\s+", " ", s).strip()


# ── Structural axis mining (exact-residual match) ───────────────────────────
def mine_structural_axis(entries, axis_name, label_a, pattern_a, label_b, pattern_b, billable_set):
    """
    entries: list of (code, long_desc)
    pattern_a / pattern_b: compiled regex, checked in order (a before b) so
    a pattern that is a substring of the other (e.g. "displaced" inside
    "nondisplaced") doesn't double-match.
    """
    groups = defaultdict(list)
    for code, desc in entries:
        dl = desc.lower()
        if pattern_a.search(dl):
            key = normalize(pattern_a.sub(" ", dl))
            groups[key].append((label_a, code, desc))
        elif pattern_b.search(dl):
            key = normalize(pattern_b.sub(" ", dl))
            groups[key].append((label_b, code, desc))

    pairs = []
    for key, items in groups.items():
        a_items = [it for it in items if it[0] == label_a]
        b_items = [it for it in items if it[0] == label_b]
        for (_, ca, da) in a_items:
            for (_, cb, db) in b_items:
                pairs.append({
                    "axis": axis_name,
                    "code_a": ca, "desc_a": da, "billable_a": ca in billable_set,
                    "code_b": cb, "desc_b": db, "billable_b": cb in billable_set,
                })
    return pairs


# ── Semantic axis mining (Z-code prefix -> active-condition word match) ────
def build_word_index(entries):
    index = defaultdict(set)
    desc_lookup = {}
    for code, desc in entries:
        desc_lookup[code] = desc
        for w in set(significant_words(desc)):
            index[w].add(code)
    return index, desc_lookup


def find_best_candidate(word_index, desc_lookup, words, query_words_set):
    if len(words) < MIN_SIG_WORDS:
        return None  # too vague a residual to safely match — skip, don't guess
    sets = [word_index.get(w, set()) for w in words]
    if any(len(s) == 0 for s in sets):
        return None
    common = set.intersection(*sets)
    if not common:
        return None
    # Reject candidates that carry a different clinical concept than the
    # residual implies (secondary/metastatic neoplasm, sequelae) unless the
    # residual itself already names that concept.
    filtered = [
        c for c in common
        if not (DISQUALIFYING_WORDS & set(significant_words(desc_lookup[c])) - query_words_set)
    ]
    if not filtered:
        return None

    def extra_word_penalty(code):
        cand_words = set(significant_words(desc_lookup[code]))
        extra = cand_words - query_words_set - SOFT_QUALIFIERS
        return len(extra)

    # Prefer the candidate with the fewest genuinely-extra significant
    # words (i.e. the least additional diagnostic specificity beyond what
    # the residual itself named) — this is what keeps the match on the
    # single intended axis instead of picking a named subtype (e.g.
    # "inflammatory" breast cancer) that happens to share vocabulary.
    # "unspecified"/shortest-description is only the tiebreaker.
    ranked = sorted(filtered, key=lambda c: (
        extra_word_penalty(c),
        0 if "unspecified" in desc_lookup[c].lower() else 1,
        len(desc_lookup[c]),
    ))
    return ranked[0]


def mine_semantic_axis(z_entries, prefix_re, axis_name, word_index, desc_lookup):
    pairs = []
    for code, desc in z_entries:
        dl = desc.lower()
        m = prefix_re.match(dl)
        if not m:
            continue
        residual = dl[m.end():]
        words = significant_words(residual)
        candidate = find_best_candidate(word_index, desc_lookup, words, set(words))
        if candidate is None:
            continue
        pairs.append({
            "axis": axis_name,
            "code_a": code, "desc_a": desc, "billable_a": True,
            "code_b": candidate, "desc_b": desc_lookup[candidate], "billable_b": True,
        })
    return pairs


def main():
    col = get_icd_col()
    if col is None:
        print("❌  icd10cm_2026 collection not available.")
        sys.exit(1)

    print("Fetching all ICD-10-CM entries (long_desc only, paginated, read-only)...")
    _, metas = fetch_all_metadatas(col)
    all_entries = [(m.get("code", ""), (m.get("long_desc", "") or "").strip())
                   for m in metas if m.get("code") and (m.get("long_desc") or "").strip()]
    # Billable-only subset — used for the SEMANTIC axes only (personal/family
    # history, screening). There a non-billable entry is a bare category
    # header (e.g. "Z85 Personal history of malignant neoplasm", or the
    # generic "C50 Malignant neoplasm of breast" header) with too little
    # text to match on safely, and matching against one produced garbage
    # pairs in testing. The exact-residual STRUCTURAL axes (complication,
    # displaced) use all_entries unfiltered instead: the exact-text-match
    # already proves the pair differs on nothing but the one axis regardless
    # of billable status, and for the complication axis specifically, CMS's
    # own hierarchy makes "with complications" a category header (billable
    # only once a specific complication is named) while "without
    # complications" is directly billable — requiring both sides billable
    # would zero out a real, requested axis over a CMS coding-hierarchy
    # asymmetry, not a mining error. Billable status is included on every
    # mined pair below so this is visible, not hidden.
    billable_set = {m.get("code") for m in metas if m.get("billable") == "True"}
    billable_entries = [(c, d) for c, d in all_entries if c in billable_set]
    print(f"Fetched {len(all_entries):,} entries with a long_desc "
          f"({len(billable_entries):,} billable).\n")

    by_category = defaultdict(list)
    for code, desc in all_entries:
        by_category[code[:3]].append((code, desc))

    all_pairs = []

    # ── Axis 1: complication ────────────────────────────────────────────
    WITHOUT_C = re.compile(r"\bwithout complications?\b")
    WITH_C = re.compile(r"\bwith complications?\b")
    for cat, cat_entries in by_category.items():
        all_pairs += mine_structural_axis(
            cat_entries, "complication", "without", WITHOUT_C, "with", WITH_C, billable_set
        )

    # ── Axis 2: displaced vs. nondisplaced ──────────────────────────────
    NONDISPLACED = re.compile(r"\bnondisplaced\b")
    DISPLACED = re.compile(r"\bdisplaced\b")
    for cat, cat_entries in by_category.items():
        all_pairs += mine_structural_axis(
            cat_entries, "displaced", "nondisplaced", NONDISPLACED, "displaced", DISPLACED, billable_set
        )

    # ── Semantic axes: build the active-condition search index once ────
    # Candidate pool = billable, non-Z-chapter entries, so history/
    # screening/family-history Z-codes can never match each other, and
    # bare category headers never enter as false-positive candidates.
    non_z_entries = [(c, d) for c, d in billable_entries if not c.startswith("Z")]
    word_index, desc_lookup = build_word_index(non_z_entries)

    def z_entries_for(prefixes):
        return [(c, d) for c, d in billable_entries if any(c.startswith(p) for p in prefixes)]

    # ── Axis 3: personal history (Z85, Z86, Z87) ────────────────────────
    PERSONAL_HX_RE = re.compile(r"^personal history of\s+")
    all_pairs += mine_semantic_axis(
        z_entries_for(["Z85", "Z86", "Z87"]), PERSONAL_HX_RE,
        "personal_history", word_index, desc_lookup,
    )

    # ── Axis 4: family history (Z80, Z81, Z82, Z83, Z84) ────────────────
    FAMILY_HX_RE = re.compile(r"^family history of\s+")
    all_pairs += mine_semantic_axis(
        z_entries_for(["Z80", "Z81", "Z82", "Z83", "Z84"]), FAMILY_HX_RE,
        "family_history", word_index, desc_lookup,
    )

    # ── Axis 5: screening (Z11, Z12) ─────────────────────────────────────
    SCREENING_RE = re.compile(r"^encounter for screening for\s+")
    all_pairs += mine_semantic_axis(
        z_entries_for(["Z11", "Z12"]), SCREENING_RE,
        "screening", word_index, desc_lookup,
    )

    # ── Tag clean vs advisory ───────────────────────────────────────────
    # clean = True only if: both members are billable AND the two
    # descriptions don't disagree on sex or laterality (a second axis the
    # pair wasn't mined for). Nothing is deleted — advisory pairs stay in
    # the file, tagged, so an eval can score clean-only by default and
    # report advisory pairs separately rather than silently dropping them.
    for p in all_pairs:
        both_billable = p.get("billable_a", False) and p.get("billable_b", False)
        no_extra_divergence = not has_extra_divergence(p["desc_a"], p["desc_b"])
        p["clean"] = both_billable and no_extra_divergence

    by_axis = defaultdict(list)
    for p in all_pairs:
        by_axis[p["axis"]].append(p)

    AXES = ["complication", "displaced", "personal_history", "family_history", "screening"]
    axis_summary = {}
    for axis in AXES:
        pairs = by_axis.get(axis, [])
        clean_n = sum(1 for p in pairs if p["clean"])
        axis_summary[axis] = {
            "total": len(pairs), "clean": clean_n, "advisory": len(pairs) - clean_n,
        }

    summary = {
        "total_pairs": len(all_pairs),
        "clean_total": sum(s["clean"] for s in axis_summary.values()),
        "advisory_total": sum(s["advisory"] for s in axis_summary.values()),
        "by_axis": axis_summary,
    }

    # ── Write output ─────────────────────────────────────────────────────
    with open(OUT_PATH, "w") as f:
        json.dump({"summary": summary, "pairs": all_pairs}, f, indent=2)
    print(f"Written: {OUT_PATH}\n")

    # ── Report ────────────────────────────────────────────────────────────
    print("=" * 70)
    print(f"  {len(all_pairs):,} total minimal pairs mined  "
          f"({summary['clean_total']} clean / {summary['advisory_total']} advisory)")
    print("=" * 70)
    for axis in AXES:
        s = axis_summary[axis]
        print(f"\n{axis}: {s['total']} pairs  ({s['clean']} clean / {s['advisory']} advisory)")
        if axis == "displaced":
            print("  (not sampled — already confirmed clean, all exact-residual matches)")
            continue
        for p in by_axis[axis]:
            tag = "CLEAN   " if p["clean"] else "ADVISORY"
            ba = "billable" if p.get("billable_a") else "HEADER"
            bb = "billable" if p.get("billable_b") else "HEADER"
            print(f"  [{tag}] {p['code_a']:10s} [{ba:8s}] | {p['desc_a']}")
            print(f"           {p['code_b']:10s} [{bb:8s}] | {p['desc_b']}")
            print()


if __name__ == "__main__":
    main()
