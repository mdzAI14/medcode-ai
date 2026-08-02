#!/usr/bin/env python3
"""
cache_warmup.py — Push all existing SQLite scenarios into the ChromaDB semantic cache.

Run once:
    python3 cache_warmup.py

Safe to re-run — skips anything already in cache.
"""

import os
import sys
import sqlite3
import chromadb
from chromadb.utils import embedding_functions
from dotenv import load_dotenv

load_dotenv()

# Reuse app.py's single implementation of the codeset-parseability check —
# not a second copy. Importing app.py only constructs its Flask/Anthropic
# client objects in this process; it does not call app.run() (guarded by
# __main__) and does not touch the running service or its cache.
from app import has_parseable_codeset

BASE_DIR   = os.path.dirname(os.path.abspath(__file__))
DB_PATH    = os.path.join(BASE_DIR, "scenarios.db")
CHROMA_DIR = os.path.join(BASE_DIR, "chromadb")

embed_fn = embedding_functions.SentenceTransformerEmbeddingFunction(
    model_name="all-MiniLM-L6-v2"
)

def main():
    if not os.path.exists(DB_PATH):
        print("❌  scenarios.db not found"); sys.exit(1)
    if not os.path.exists(CHROMA_DIR):
        print("❌  chromadb directory not found"); sys.exit(1)

    # Load scenarios from SQLite
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT id, title, query, response FROM scenarios WHERE query != '' AND response != ''"
    ).fetchall()
    con.close()

    print(f"\n{'='*55}")
    print(f"  MedCode AI — Scenario Cache Warmup")
    print(f"{'='*55}")
    print(f"  Scenarios in DB : {len(rows)}")

    # Connect to ChromaDB cache collection
    client = chromadb.PersistentClient(path=CHROMA_DIR)
    cols   = [c.name for c in client.list_collections()]

    if "scenario_cache" in cols:
        col = client.get_collection("scenario_cache", embedding_function=embed_fn)
    else:
        col = client.create_collection("scenario_cache", embedding_function=embed_fn)

    existing = set(col.get()["ids"]) if col.count() > 0 else set()
    print(f"  Already cached  : {len(existing)}")

    candidates = [r for r in rows if f"sc_{r['id']}" not in existing]

    # ── Guard: refuse to cache anything with no parseable CODESET block ────
    to_cache = []
    skipped  = []
    for r in candidates:
        if has_parseable_codeset(r['response'] or ''):
            to_cache.append(r)
        else:
            skipped.append(r)
            print(f"  ⚠️⚠️  SKIPPING id={r['id']} ('{r['title']}') — no parseable "
                  f"CODESET block found. response_len={len(r['response'] or '')}")

    print(f"  To cache        : {len(to_cache)}")
    print(f"  Skipped (no CODESET): {len(skipped)}")
    print(f"{'='*55}\n")

    if not to_cache:
        print(f"✅  Nothing new to cache. ({len(skipped)} skipped for missing CODESET.)\n")
        return

    # Batch upsert into ChromaDB
    BATCH = 50
    total   = len(to_cache)
    batches = (total + BATCH - 1) // BATCH
    cached  = 0

    for i in range(batches):
        batch = to_cache[i*BATCH:(i+1)*BATCH]
        ids   = [f"sc_{r['id']}"   for r in batch]
        docs  = [r['query'] or r['title'] for r in batch]
        metas = [{
            "response": (r['response'] or ''),
            "db_id":    str(r['id']),
            "title":    (r['title'] or '')[:100],
        } for r in batch]

        col.upsert(ids=ids, documents=docs, metadatas=metas)
        cached += len(batch)

        pct = cached / total * 100
        bar = "█" * int(pct/2) + "░" * (50-int(pct/2))
        print(f"\r  [{bar}] {pct:5.1f}%  {cached}/{total}", end="", flush=True)

    print(f"\n\n✅  Done! {cached} scenarios now in semantic cache. {len(skipped)} skipped for missing CODESET.")
    print(f"   Total cached: {col.count()}")
    print(f"\n   Restart the service to pick up the new cache:")
    print(f"   sudo systemctl restart icd10\n")

if __name__ == "__main__":
    main()
