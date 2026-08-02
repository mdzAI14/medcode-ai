#!/usr/bin/env python3
"""
eval/mine_pseudo_negation.py — mine the FY2026 ICD-10-CM tabular (98,186
descriptions, already in ChromaDB as icd10cm_2026) for phrases that LOOK
like assertion triggers (negation/uncertainty/history/screening language)
but are actually lexicalized parts of real, codeable diagnosis names.

Per MedCode_AI_Handoff_July14.md: a hand-rolled ConText-style negation
parser needs a pseudo-negation exception list, or it will wrongly flag
things like "non-Hodgkin lymphoma" or "non-ST elevation MI" as negated —
they are not negations, they are the actual disease names. This script
builds that exception list from the tabular itself rather than by hand,
so it's derived from CMS's own text, not guessed.

Read-only: opens the existing icd10cm_2026 ChromaDB collection via
app.get_icd_col() (a plain col.get() paginated read — no embedding calls,
no network calls, no writes). Does not touch scenario_cache, scenarios.db,
or make any Anthropic API call.

Output: data/pseudo_negation_lexicon.txt — every mined phrase, sorted by
code-count descending, each with 2 example code|description provenance
lines.
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import get_icd_col

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(BASE_DIR, "data", "pseudo_negation_lexicon.txt")

# The 9 root trigger strings a hand-rolled assertion parser would key off
# of. Everything mined below is a phrase that CONTAINS one of these roots
# but is itself a codeable concept, not a genuine negation/uncertainty
# trigger.
ROOTS = [
    "non-", "without", "absence", "absent", "negative",
    "no evidence", "screening", "history of", "family history",
]

# Required-to-appear compounds under the "non-" root, per spec. If any of
# these are missing from the mined output, the script prints why instead
# of forcing a match.
REQUIRED_NON_PHRASES = [
    "non-pressure", "non-hodgkin", "non-displaced",
    "nonunion", "non-insulin-dependent", "non-st elevation",
]

# "non-" is a prefix, not a standalone word — it attaches directly to the
# next word (with or without a hyphen: "non-pressure", "nonunion"), and
# occasionally two segments are hyphen-chained ("non-insulin-dependent").
# One additional space-separated word is allowed through only for the
# small set of fixed clinical compounds where the qualifier is a separate
# word ("non-ST elevation") — this is a targeted, inspectable exception,
# not a generic grammar rule.
_NON_RE = re.compile(r"\bnon-?[a-z]+(?:-[a-z]+)*(?:\s+elevation)?\b")


def extract_non_phrases(desc_lower: str):
    return set(_NON_RE.findall(desc_lower))


def extract_context_phrases(desc_lower: str, root: str, before: int, after: int):
    """
    Find every occurrence of `root` (a plain word or space-separated
    phrase) in desc_lower and return the surrounding window of `before`
    words + root + `after` words, as a single phrase string. Punctuation
    is stripped by tokenizing on [a-z0-9']+ first, so windows are clean
    words only.
    """
    words = re.findall(r"[a-z0-9']+", desc_lower)
    root_words = root.split()
    n = len(root_words)
    phrases = set()
    for i in range(len(words) - n + 1):
        if words[i:i + n] == root_words:
            start = max(0, i - before)
            end = min(len(words), i + n + after)
            phrases.add(" ".join(words[start:end]))
    return phrases


# (root, before, after) — window sizes chosen per root's typical position
# in ICD-10-CM prose (most of these roots precede their object: "history
# of X", "screening for X", "without X"; window sizes are generous enough
# to reach the object without swallowing the whole sentence).
CONTEXT_CONFIG = {
    "without":         (0, 3),
    "absence":         (0, 3),
    "absent":          (0, 2),
    "negative":        (2, 2),   # can precede OR follow its subject (e.g. "Rh negative")
    "no evidence":     (0, 3),
    "screening":       (0, 3),
    "history of":      (0, 3),
    "family history":  (0, 4),
}


def fetch_all_metadatas(col, batch_size=5000):
    total = col.count()
    all_ids, all_metas = [], []
    offset = 0
    while offset < total:
        res = col.get(include=["metadatas"], limit=batch_size, offset=offset)
        ids = res["ids"]
        if not ids:
            break
        all_ids.extend(ids)
        all_metas.extend(res["metadatas"])
        offset += len(ids)
    return all_ids, all_metas


def main():
    col = get_icd_col()
    if col is None:
        print("❌  icd10cm_2026 collection not available — cannot mine.")
        sys.exit(1)

    total_expected = col.count()
    print(f"Fetching all {total_expected:,} ICD-10-CM entries from ChromaDB (paginated, read-only)...")
    ids, metas = fetch_all_metadatas(col)
    print(f"Fetched {len(metas):,} entries.\n")

    # phrase -> {code: long_desc}   (dict de-dupes by code automatically,
    # and preserves a representative description per code for provenance)
    phrase_codes: dict[str, dict[str, str]] = {}

    for meta in metas:
        code = meta.get("code", "")
        long_desc = meta.get("long_desc", "") or ""
        # long_desc only — short_desc is character-capped by the CDC file
        # and truncates mid-word ("nondisplaced" -> "nondisp"), which
        # pollutes phrase mining with fragments that are never real text
        # a coder would type. long_desc is untruncated, so this is
        # self-correcting on every future CMS quarterly refresh without
        # needing a fragment blocklist.
        text = long_desc.strip()
        if not text or not code:
            continue
        lower = text.lower()

        found_phrases = set()

        if "non-" in lower or re.search(r"\bnon[a-z]", lower):
            found_phrases |= extract_non_phrases(lower)

        for root, (before, after) in CONTEXT_CONFIG.items():
            if root in lower:
                found_phrases |= extract_context_phrases(lower, root, before, after)

        display_desc = long_desc
        for phrase in found_phrases:
            phrase = phrase.strip()
            if not phrase:
                continue
            phrase_codes.setdefault(phrase, {})
            if code not in phrase_codes[phrase]:
                phrase_codes[phrase][code] = display_desc

    # ── Sort by code-count descending ───────────────────────────────────
    ranked = sorted(phrase_codes.items(), key=lambda kv: len(kv[1]), reverse=True)

    # ── Write full lexicon to disk ──────────────────────────────────────
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w") as f:
        f.write("# Pseudo-negation lexicon — mined from FY2026 ICD-10-CM tabular\n")
        f.write(f"# {len(metas):,} descriptions scanned, {len(ranked):,} distinct phrases found\n")
        f.write("# Format: phrase | code_count\n")
        f.write("#   example: CODE | description\n")
        f.write("#   example: CODE | description\n\n")
        for phrase, codes in ranked:
            examples = list(codes.items())[:2]
            f.write(f"{phrase} | {len(codes)}\n")
            for code, desc in examples:
                f.write(f"  example: {code} | {desc}\n")
        f.write("\n")

    print(f"Written: {OUT_PATH}\n")

    # ── Required-phrase check ───────────────────────────────────────────
    print("=" * 70)
    print("  Required 'non-' compound check")
    print("=" * 70)
    for req in REQUIRED_NON_PHRASES:
        if req in phrase_codes:
            n = len(phrase_codes[req])
            ex_code, ex_desc = next(iter(phrase_codes[req].items()))
            print(f"  ✅  '{req}' — {n} code(s). e.g. {ex_code} | {ex_desc}")
        else:
            print(f"  ⚠️   '{req}' — NOT FOUND in mined phrases.")
    print()

    # ── Top 40 by count ──────────────────────────────────────────────────
    print("=" * 70)
    print("  Top 40 phrases by code count")
    print("=" * 70)
    for i, (phrase, codes) in enumerate(ranked[:40], 1):
        examples = list(codes.items())[:2]
        print(f"\n{i:2d}. \"{phrase}\"  —  {len(codes)} code(s)")
        for code, desc in examples:
            print(f"      {code} | {desc}")


if __name__ == "__main__":
    main()
