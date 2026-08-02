#!/usr/bin/env python3
"""
backfill_assertion_metadata.py — one-time backfill of `assertion_sig` and
`role` onto every existing entry in the `scenario_cache` ChromaDB collection,
per eval/assertion_design.md §6/§7.

This WRITES to the production cache (chromadb/) — unlike everything under
eval/, which is read-only. Back up chromadb/ before running this.

- `assertion_sig`: fully automatic. Computed by negation.py's
  compute_assertion_signature() over each entry's stored query text (the
  `documents` field cache_store() upserts). Deterministic, no human review
  needed. Stored as either the sentinel string "UNPARSEABLE" (parser hit an
  unscopable trigger) or a JSON-encoded sorted list of [span, class] pairs —
  never an empty signature standing in for "couldn't parse," per §6's
  distinction between "empty = fully affirmed" and "UNPARSEABLE = unknown."

- `role`: deliberately NOT guessed. Every entry gets role="UNKNOWN", never
  "outpatient" — none of these 43 entries have a recorded role today, and
  defaulting to outpatient could silently misroute content that was actually
  generated in an inpatient/auditor context. This means is_servable() will
  refuse all of them (missing_role) until each is individually re-tagged,
  either by hand or by the reload-and-save path now that the frontend sends
  a real role. That is the intended, temporary trade — see §6.

- Metadata is always written as {**existing_metadata, "assertion_sig": ...,
  "role": ...} — ChromaDB's own merge semantics mean omitting a key doesn't
  clear it, but spreading explicitly here removes any dependence on that and
  keeps every existing field (response, db_id, title, flagged, flag_status)
  untouched and intact. This is the platform gotcha every metadata-writing
  call site in this project has to respect.

- Uses collection.update(), not upsert(): passing only `metadatas` (no
  `documents`/`embeddings`) means this never touches vector embeddings or
  re-embeds anything — a pure metadata patch, nothing else.

Standalone: does not import app.py (avoids its Flask/Anthropic app-init side
effects) — connects to the same on-disk chromadb/ directory directly, same
embedding function construction app.py uses for this collection.

Idempotent: safe to re-run — computation is deterministic, and each run just
recomputes and rewrites the same two fields.
"""

import json
import os
import sys

import chromadb
from chromadb.utils import embedding_functions

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from negation import compute_assertion_signature, UNPARSEABLE

BASE_DIR   = os.path.dirname(os.path.abspath(__file__))
CHROMA_DIR = os.path.join(BASE_DIR, "chromadb")


def get_cache_collection():
    client = chromadb.PersistentClient(path=CHROMA_DIR)
    embed_fn = embedding_functions.SentenceTransformerEmbeddingFunction(
        model_name="all-MiniLM-L6-v2"
    )
    return client.get_collection("scenario_cache", embedding_function=embed_fn)


def main():
    col = get_cache_collection()
    total = col.count()
    print(f"scenario_cache: {total} entries found.\n")

    existing = col.get(include=["documents", "metadatas"])
    ids       = existing["ids"]
    documents = existing["documents"]
    metadatas = existing["metadatas"]

    new_metadatas = []
    unparseable_count = 0
    empty_count = 0
    nonempty_count = 0
    skipped_count = 0

    for doc_id, query_text, meta in zip(ids, documents, metadatas):
        existing_role = meta.get("role")
        if existing_role is not None and existing_role != "UNKNOWN":
            # Already has a REAL role (e.g. sc_130, written live through the
            # now-wired cache_store() during Stage B verification) — this is
            # exactly the entry the backfill must not clobber back to
            # "UNKNOWN". Leave both role and assertion_sig untouched.
            skipped_count += 1
            new_metadatas.append(meta)
            print(f"  {doc_id:>8}  db_id={meta.get('db_id', '?'):>4}  "
                  f"SKIPPED — already has real role {existing_role!r}, not backfilling")
            continue

        sig = compute_assertion_signature(query_text or "")
        if sig == UNPARSEABLE:
            stored_sig = UNPARSEABLE
            unparseable_count += 1
            tag = "UNPARSEABLE"
        else:
            stored_sig = json.dumps(sorted(sig))
            if sig:
                nonempty_count += 1
                tag = f"{len(sig)} span(s)"
            else:
                empty_count += 1
                tag = "empty (fully affirmed)"

        # Critical: spread existing metadata forward explicitly. Omitting a
        # key does not clear it under Chroma's merge semantics, but this
        # makes that fact irrelevant rather than relied upon.
        new_meta = {**meta, "assertion_sig": stored_sig, "role": "UNKNOWN"}
        new_metadatas.append(new_meta)

        print(f"  {doc_id:>8}  db_id={meta.get('db_id', '?'):>4}  "
              f"assertion_sig={tag:<28}  role: "
              f"{meta.get('role', '(absent)')!r} -> 'UNKNOWN'")

    col.update(ids=ids, metadatas=new_metadatas)

    backfilled = total - skipped_count
    print(f"\nDone. {total} entries seen, {backfilled} backfilled, {skipped_count} skipped "
          f"(already had a real role).")
    print(f"  assertion_sig — empty (fully affirmed): {empty_count}")
    print(f"  assertion_sig — non-empty (real spans):  {nonempty_count}")
    print(f"  assertion_sig — UNPARSEABLE:              {unparseable_count}")
    print(f"  role — {backfilled} set to 'UNKNOWN' (deliberately not guessed, per §6); "
          f"{skipped_count} left untouched")
    print("\nRestart icd10.service to pick this up — the running app's ChromaDB "
          "client handle is a separate process from this script and won't see "
          "these writes until restarted (documented singleton-staleness gotcha).")


if __name__ == "__main__":
    main()
