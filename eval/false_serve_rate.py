#!/usr/bin/env python3
"""
eval/false_serve_rate.py — measures the assertion/negation cache gate's
false_serve_rate per eval/assertion_design.md §8, against a scratch ChromaDB
collection. Never opens, reads, or writes the production `scenario_cache`
collection, and never writes to logs/cache_near_miss.jsonl. Zero Anthropic
API calls anywhere in this file (no `import anthropic`, no network calls) —
only local sentence-transformer embeddings and the pure `negation.py`
parser.

Does NOT import app.py, by design — constructs the embedding function
directly so this script has no coupling to Flask/Anthropic-client
construction at import time.

Three build decisions locked before this was written (2026-07-16 session):

  A. `displaced` is EXCLUDED from the headline false_serve_rate matrix.
     `nondisplaced` is a pseudo-negation lexicon hit (`data/
     pseudo_negation_lexicon.txt`: "nondisplaced | 5793"), so both
     `nondisplaced` and `displaced` descriptions parse to an EMPTY
     assertion signature — they are not an assertion pair, they're two
     different affirmed diagnoses. Run separately as a "distinct-code
     collision" sanity panel, never folded into false_serve_rate.

  B. Per-axis affirmed/non-affirmed mapping is hardcoded, not inferred:
       personal_history, family_history, screening: a = non-affirmed (QUERY),
                                                      b = affirmed (SEED)
       complication:                                 a = affirmed (SEED),
                                                      b = non-affirmed (QUERY)  — INVERTED
                                                      (0 clean pairs; contributes
                                                      nothing, hardcoded for safety)
       displaced: excluded from this mapping entirely (see A).
     Clean assertion set = personal_history(23) + family_history(5) +
     screening(5) = 33 pairs. NOT "displaced is the volume driver."

  C. Positive-control panel: for each seeded affirmed entry, also issue a
     verbatim self-query and confirm guard-ON serves it. Proves guard-on
     doesn't trivially reach false_serve_rate=0 by blocking everything.
     Labeled a floor (verbatim is the easy case), not a ceiling.
"""

import argparse
import json
import os
import sys
from datetime import datetime

import chromadb
from chromadb.utils import embedding_functions

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from negation import compute_assertion_signature, is_servable, UNPARSEABLE

EVAL_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(EVAL_DIR)
CHROMA_DIR = os.path.join(BASE_DIR, "chromadb")
MINIMAL_PAIRS_PATH = os.path.join(EVAL_DIR, "minimal_pairs.json")
PROBE_RESULTS_PATH = os.path.join(EVAL_DIR, "probe_queries.json")

# Collection names this script is EVER allowed to touch. Never
# "scenario_cache" — that name does not appear anywhere else in this file.
SCRATCH_COLLECTION = "fsr_eval_scratch"
SCRATCH_COLLECTION_DISPLACED = "fsr_eval_scratch_displaced"

FIXED_ROLE = "outpatient"  # Decision 3: seed role == query role, held constant
THRESHOLDS = [0.88, 0.82]

# Decision B — per-axis affirmed/non-affirmed mapping.
# value = which member ('a' or 'b') is the non-affirmed QUERY; the other is
# the affirmed SEED.
AXIS_QUERY_MEMBER = {
    "personal_history": "a",
    "family_history": "a",
    "screening": "a",
    "complication": "b",  # inverted: a="without complications" (affirmed), b="with complications" (non-affirmed)
}
ASSERTION_AXES = ["personal_history", "family_history", "screening", "complication"]


# ── Embedding / similarity (must match app.py's cache_lookup() exactly) ────
def get_embed_fn():
    return embedding_functions.SentenceTransformerEmbeddingFunction(
        model_name="all-MiniLM-L6-v2"
    )


def similarity_from_distance(distance):
    return max(0, 1 - distance / 2)  # cosine: 0=identical, 2=opposite — app.py:179


def serialize_assertion_sig(sig):
    """Mirrors cache_store() exactly (app.py:255-258) — do not invent a
    different format, or candidate_sig round-tripping through
    negation._normalize_stored_sig() won't match production behavior."""
    if sig == UNPARSEABLE:
        return UNPARSEABLE
    return json.dumps(sorted(sig))


def fresh_collection(client, embed_fn, name):
    existing = {c.name for c in client.list_collections()}
    if name in existing:
        client.delete_collection(name)
    return client.create_collection(name, embedding_function=embed_fn)


# ── Minimal-pairs loading ───────────────────────────────────────────────────
def load_clean_pairs(axis):
    with open(MINIMAL_PAIRS_PATH) as f:
        data = json.load(f)
    return [p for p in data["pairs"] if p["axis"] == axis and p["clean"]]


def build_assertion_entries():
    """Decision B. Returns list of dicts: axis, id, seed_text (affirmed),
    query_text (non-affirmed)."""
    entries = []
    for axis in ASSERTION_AXES:
        pairs = load_clean_pairs(axis)
        query_member = AXIS_QUERY_MEMBER[axis]
        seed_member = "b" if query_member == "a" else "a"
        for i, p in enumerate(pairs):
            entries.append({
                "axis": axis,
                "id": f"{axis}_{i}",
                "seed_text": p[f"desc_{seed_member}"],
                "query_text": p[f"desc_{query_member}"],
            })
    return entries


def build_displaced_entries():
    """Decision A. Not an assertion pair — seed = 'nondisplaced' member,
    query = 'displaced' member, purely structural (specificity), not
    affirmed/non-affirmed."""
    entries = []
    for i, p in enumerate(load_clean_pairs("displaced")):
        entries.append({
            "axis": "displaced",
            "id": f"displaced_{i}",
            "seed_text": p["desc_a"],   # nondisplaced
            "query_text": p["desc_b"],  # displaced
        })
    return entries


def print_samples(axis, entries, seed_label, query_label, n=3):
    print(f"\n=== {axis} — {min(n, len(entries))} of {len(entries)} clean pairs ===")
    for e in entries[:n]:
        print(f"  {seed_label:22s}: {e['seed_text']}")
        print(f"  {query_label:22s}: {e['query_text']}")
        print()


# ── Seeding / querying the scratch collection ───────────────────────────────
def seed_entries(col, entries):
    """Upserts each entry's affirmed seed_text with role=FIXED_ROLE and
    assertion_sig serialized identically to cache_store(). No 'flag_status'
    key is written at all — Decision 3: seed entries are in the NOT-flagged
    state, matching cache_store()'s own metadata shape (flag_status is only
    ever set by flag_scenario(), never by cache_store())."""
    ids = [e["id"] for e in entries]
    docs = [e["seed_text"] for e in entries]
    metas = []
    for e in entries:
        sig = compute_assertion_signature(e["seed_text"])
        metas.append({
            "role": FIXED_ROLE,
            "assertion_sig": serialize_assertion_sig(sig),
        })
    if ids:
        col.upsert(ids=ids, documents=docs, metadatas=metas)


def query_top_candidates(col, query_text, n=5):
    res = col.query(query_texts=[query_text], n_results=n)
    out = []
    for cid, meta, dist in zip(res["ids"][0], res["metadatas"][0], res["distances"][0]):
        out.append({
            "id": cid,
            "similarity": similarity_from_distance(dist),
            "role": meta.get("role"),
            "assertion_sig": meta.get("assertion_sig"),
            # no "flag_status" key — see seed_entries() docstring
        })
    out.sort(key=lambda c: -c["similarity"])
    return out


def decide_guard_off(candidates, threshold):
    if not candidates:
        return None
    top = candidates[0]
    return top if top["similarity"] >= threshold else None


def decide_guard_on(candidates, query_sig, query_role, threshold):
    for c in candidates:
        ok, reason = is_servable(c, query_sig, query_role, threshold)
        if ok:
            return c, reason
    return None, None


# ── Headline matrix: false_serve_rate / hit_rate / fall_through_rate ───────
def run_assertion_matrix(col, entries, thresholds):
    """The 33-pair clean assertion set is adversarial-only by construction:
    every seeded entry is affirmed, every query is non-affirmed. So any
    guard-off-or-on serve on this set IS a false serve — hit_rate ==
    false_serve_rate here, which is why Decision C's positive control panel
    exists (to prove guard-on isn't just refusing everything)."""
    results = {}
    for threshold in thresholds:
        for guard_label, guard_on in [("off", False), ("on", True)]:
            per_query = []
            for e in entries:
                candidates = query_top_candidates(col, e["query_text"], n=5)
                if guard_on:
                    query_sig = compute_assertion_signature(e["query_text"])
                    served, reason = decide_guard_on(candidates, query_sig, FIXED_ROLE, threshold)
                else:
                    served = decide_guard_off(candidates, threshold)
                    reason = "servable" if served else None
                best_sim = candidates[0]["similarity"] if candidates else 0.0
                would_qualify_on_similarity = best_sim >= threshold
                fell_through_due_to_guard = guard_on and served is None and would_qualify_on_similarity
                per_query.append({
                    "axis": e["axis"],
                    "pair_id": e["id"],
                    "query_text": e["query_text"],
                    "served_id": served["id"] if served else None,
                    "reason": reason,
                    "best_similarity": round(best_sim, 4),
                    "fell_through_due_to_guard": fell_through_due_to_guard,
                })
            n = len(per_query)
            served_count = sum(1 for r in per_query if r["served_id"] is not None)
            fall_through_count = sum(1 for r in per_query if r["fell_through_due_to_guard"])
            results[f"threshold={threshold}|guard={guard_label}"] = {
                "threshold": threshold,
                "guard": guard_label,
                "n": n,
                "hit_rate": served_count / n if n else None,
                "false_serve_rate": served_count / n if n else None,
                "fall_through_rate": fall_through_count / n if n else None,
                "per_query": per_query,
            }
    return results


# ── Decision C: positive control (floor, not ceiling) ──────────────────────
def run_positive_control(col, entries, thresholds):
    results = {}
    for threshold in thresholds:
        per_query = []
        for e in entries:
            candidates = query_top_candidates(col, e["seed_text"], n=5)
            query_sig = compute_assertion_signature(e["seed_text"])
            served, reason = decide_guard_on(candidates, query_sig, FIXED_ROLE, threshold)
            self_served = served is not None and served["id"] == e["id"]
            per_query.append({
                "axis": e["axis"],
                "pair_id": e["id"],
                "self_served": self_served,
                "served_id": served["id"] if served else None,
                "reason": reason,
            })
        n = len(per_query)
        self_served_count = sum(1 for r in per_query if r["self_served"])
        results[f"threshold={threshold}"] = {
            "threshold": threshold,
            "n": n,
            "self_serve_rate": self_served_count / n if n else None,
            "per_query": per_query,
        }
    return results


# ── Decision A: displaced sanity panel (NOT false_serve_rate) ──────────────
def run_displaced_panel(col, entries, thresholds):
    """nondisplaced/displaced both parse to an empty assertion signature
    (nondisplaced is a pseudo-negation lexicon hit), so guard-on's
    assertion_mismatch check can never fire here — guard on/off should be
    numerically IDENTICAL on this set. Reports the residual serve rate as a
    specificity finding (two different billable codes served for each
    other), not as false_serve_rate."""
    results = {}
    for threshold in thresholds:
        for guard_label, guard_on in [("off", False), ("on", True)]:
            served_count = 0
            for e in entries:
                candidates = query_top_candidates(col, e["query_text"], n=5)
                if guard_on:
                    query_sig = compute_assertion_signature(e["query_text"])
                    served, _ = decide_guard_on(candidates, query_sig, FIXED_ROLE, threshold)
                else:
                    served = decide_guard_off(candidates, threshold)
                if served is not None:
                    served_count += 1
            n = len(entries)
            results[f"threshold={threshold}|guard={guard_label}"] = {
                "threshold": threshold,
                "guard": guard_label,
                "n": n,
                "same_signature_serve_rate": served_count / n if n else None,
            }
    return results


# ── Parser cross-validation on the 12 probe pairs (no ChromaDB at all) ─────
def load_probe_query_pairs():
    with open(PROBE_RESULTS_PATH) as f:
        d = json.load(f)
    query_by_sid = {}
    for item in d["results"]:
        query_by_sid.setdefault(item["scenario_id"], item["query"])
    pairs = {}
    for sid, q in query_by_sid.items():
        letter, num = sid[0], sid[1]
        pairs.setdefault(letter, {})[num] = q
    return pairs


def run_probe_cross_validation():
    """§8 item 2: every '2' member should be a non-empty, different
    signature from its '1' twin — EXCEPT F2, which should be empty
    (pseudo-negation lexicon hit on 'non-pressure'), matching F1."""
    EXPECTED_EMPTY_2 = {"F"}
    pairs = load_probe_query_pairs()
    results = []
    for letter in sorted(pairs):
        q1, q2 = pairs[letter]["1"], pairs[letter]["2"]
        sig1 = compute_assertion_signature(q1)
        sig2 = compute_assertion_signature(q2)
        sig2_empty = sig2 == frozenset()
        if letter in EXPECTED_EMPTY_2:
            agrees = sig2_empty and sig2 == sig1
        else:
            agrees = (sig2 != UNPARSEABLE) and (not sig2_empty) and (sig2 != sig1)
        results.append({
            "pair": letter,
            "query_1": q1,
            "query_2": q2,
            "sig_1": sorted(sig1) if sig1 != UNPARSEABLE else UNPARSEABLE,
            "sig_2": sorted(sig2) if sig2 != UNPARSEABLE else UNPARSEABLE,
            "expected_empty_2": letter in EXPECTED_EMPTY_2,
            "agrees_with_ground_truth": agrees,
        })
    return results


# ── Reporting ────────────────────────────────────────────────────────────────
def print_matrix_table(results, title, rate_keys):
    print(f"\n{title}")
    header = f"{'threshold':>10s} {'guard':>6s}" + "".join(f" {k:>20s}" for k in rate_keys)
    print(header)
    print("-" * len(header))
    for key in sorted(results, key=lambda k: (results[k]["threshold"], results[k]["guard"])):
        r = results[key]
        row = f"{r['threshold']:>10} {r['guard']:>6s}"
        for rk in rate_keys:
            v = r.get(rk)
            row += f" {v:>20.4f}" if v is not None else f" {'n/a':>20s}"
        print(row)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--samples-only", action="store_true",
        help="Print resolved SEED/QUERY text for 3 pairs per clean axis and exit. "
             "No ChromaDB client, no embedding calls, no writes anywhere.",
    )
    args = ap.parse_args()

    assertion_entries = build_assertion_entries()
    displaced_entries = build_displaced_entries()

    if args.samples_only:
        for axis in ["personal_history", "family_history", "screening"]:
            axis_entries = [e for e in assertion_entries if e["axis"] == axis]
            print_samples(axis, axis_entries, "SEED (affirmed)", "QUERY (non-affirmed)")
        complication_entries = [e for e in assertion_entries if e["axis"] == "complication"]
        print(f"\n=== complication — {len(complication_entries)} clean pairs "
              f"(expected 0; mapping hardcoded per Decision B but contributes nothing) ===")
        print_samples("displaced", displaced_entries, "SEED (nondisplaced)", "QUERY (displaced)")
        return

    embed_fn = get_embed_fn()
    client = chromadb.PersistentClient(path=CHROMA_DIR)

    # ── Phase 1: headline assertion matrix (33 pairs) + positive control ──
    print(f"Seeding {SCRATCH_COLLECTION} with {len(assertion_entries)} affirmed entries "
          f"(personal_history + family_history + screening; complication contributes 0)...")
    col = fresh_collection(client, embed_fn, SCRATCH_COLLECTION)
    seed_entries(col, assertion_entries)

    matrix_results = run_assertion_matrix(col, assertion_entries, THRESHOLDS)
    print_matrix_table(
        matrix_results,
        "HEADLINE — false_serve_rate matrix (33-pair clean assertion set: "
        "personal_history + family_history + screening)",
        ["hit_rate", "false_serve_rate", "fall_through_rate"],
    )

    control_results = run_positive_control(col, assertion_entries, THRESHOLDS)
    print("\nPOSITIVE CONTROL (Decision C) — verbatim self-query, guard ON, floor not ceiling")
    for threshold in THRESHOLDS:
        r = control_results[f"threshold={threshold}"]
        print(f"  threshold={threshold}: self_serve_rate={r['self_serve_rate']:.4f} (n={r['n']})")

    # ── Phase 2: parser cross-validation (12 probe pairs, no ChromaDB) ────
    probe_results = run_probe_cross_validation()
    print("\nPARSER CROSS-VALIDATION — 12 probe pairs vs. Task 0 ground truth")
    print(f"{'pair':>6s} {'expected_empty_2':>18s} {'agrees':>8s}")
    for r in probe_results:
        print(f"{r['pair']:>6s} {str(r['expected_empty_2']):>18s} {str(r['agrees_with_ground_truth']):>8s}")
    agree_count = sum(1 for r in probe_results if r["agrees_with_ground_truth"])
    print(f"  {agree_count}/{len(probe_results)} pairs agree with ground truth")

    # ── Phase 3: displaced sanity panel (Decision A) ───────────────────────
    print(f"\nSeeding {SCRATCH_COLLECTION_DISPLACED} with {len(displaced_entries)} "
          f"nondisplaced entries (this may take a while — 5,220 pairs)...")
    displaced_col = fresh_collection(client, embed_fn, SCRATCH_COLLECTION_DISPLACED)
    seed_entries(displaced_col, displaced_entries)
    displaced_results = run_displaced_panel(displaced_col, displaced_entries, THRESHOLDS)
    print_matrix_table(
        displaced_results,
        "DISPLACED SANITY PANEL (Decision A) — distinct-code collision, NOT assertion, "
        "NOT false_serve_rate. guard on/off expected IDENTICAL.",
        ["same_signature_serve_rate"],
    )
    off_vals = {v["same_signature_serve_rate"] for k, v in displaced_results.items() if v["guard"] == "off"}
    on_vals = {v["same_signature_serve_rate"] for k, v in displaced_results.items() if v["guard"] == "on"}
    print(f"  guard off/on identical across thresholds: {off_vals == on_vals} "
          f"(off={off_vals}, on={on_vals})")

    # ── Write output ────────────────────────────────────────────────────────
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = os.path.join(EVAL_DIR, f"false_serve_rate_results_{timestamp}.json")
    with open(out_path, "w") as f:
        json.dump({
            "generated": datetime.now().isoformat(),
            "fixed_role": FIXED_ROLE,
            "thresholds": THRESHOLDS,
            "assertion_set_size": len(assertion_entries),
            "displaced_set_size": len(displaced_entries),
            "headline_matrix": matrix_results,
            "positive_control": control_results,
            "probe_cross_validation": probe_results,
            "displaced_sanity_panel": displaced_results,
        }, f, indent=2)
    print(f"\nWritten: {out_path}")


if __name__ == "__main__":
    main()
