#!/usr/bin/env python3
"""
ingest.py — Load ICD-10-CM codes into ChromaDB vector store.

Run once (and re-run whenever you get new annual files):
    python ingest.py

Uses the icd10cm-order-2026.txt file which has:
  SEQ  CODE  BILLABLE  SHORT_DESC  LONG_DESC
  e.g.:
  00002 A000    1 Cholera due to Vibrio cholerae 01...
"""

import os
import re
import sys
import time
import chromadb
from chromadb.utils import embedding_functions

# ── Paths ─────────────────────────────────────────────────────────────────────
BASE_DIR   = os.path.dirname(os.path.abspath(__file__))
ORDER_FILE = os.path.join(BASE_DIR, "data", "code-descriptions", "icd10cm-order-2026.txt")
CHROMA_DIR = os.path.join(BASE_DIR, "chromadb")

# ── ChromaDB setup ────────────────────────────────────────────────────────────
# Uses sentence-transformers all-MiniLM-L6-v2 (downloads ~80MB on first run,
# then cached locally — no API key needed for embeddings)
EMBED_FN = embedding_functions.SentenceTransformerEmbeddingFunction(
    model_name="all-MiniLM-L6-v2"
)

BATCH_SIZE = 500   # codes per ChromaDB upsert call


def parse_order_file(path: str) -> list[dict]:
    """
    Parse icd10cm-order-2026.txt into a list of code dicts.

    Format (fixed-width):
      cols  1-5:  sequence number
      col   6:    space
      cols  7-13: code (left-justified, space-padded)
      col  14:    space
      col  15:    billable flag (0 = header, 1 = billable)
      col  16:    space
      cols 17-76: short description (60 chars, space-padded)
      col  77:    space
      cols 78+:   long description
    """
    codes = []
    skipped = 0

    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if len(line) < 77:
                skipped += 1
                continue

            seq       = line[0:5].strip()
            code      = line[6:13].strip()
            billable  = line[14].strip()
            short_desc = line[16:76].strip()
            long_desc  = line[77:].strip() if len(line) > 77 else short_desc

            if not code:
                skipped += 1
                continue

            codes.append({
                "seq":        seq,
                "code":       code,
                "billable":   billable == "1",
                "short_desc": short_desc,
                "long_desc":  long_desc or short_desc,
            })

    print(f"  Parsed {len(codes):,} codes ({skipped} lines skipped)")
    return codes


def build_document(c: dict) -> str:
    """
    Build a rich text document for embedding.
    Combining code + descriptions gives better semantic search.
    """
    billable_note = "Billable code" if c["billable"] else "Category/header (not directly billable)"
    return (
        f"ICD-10-CM Code: {c['code']}\n"
        f"Short description: {c['short_desc']}\n"
        f"Full description: {c['long_desc']}\n"
        f"Status: {billable_note}"
    )


def ingest(force: bool = False):
    if not os.path.exists(ORDER_FILE):
        print(f"\n❌  File not found: {ORDER_FILE}")
        print("    Make sure you've unzipped icd10cm-Code-Descriptions-2026.zip into data/code-descriptions/")
        sys.exit(1)

    print(f"\n{'='*60}")
    print("  MedCode AI — ICD-10-CM Ingestion")
    print(f"{'='*60}")
    print(f"  Source : {ORDER_FILE}")
    print(f"  Store  : {CHROMA_DIR}")
    print()

    # ── Parse ──────────────────────────────────────────────────────────────
    print("📂  Parsing order file...")
    codes = parse_order_file(ORDER_FILE)
    billable = [c for c in codes if c["billable"]]
    print(f"  Billable codes : {len(billable):,}")
    print(f"  Header codes   : {len(codes) - len(billable):,}")

    # ── ChromaDB ───────────────────────────────────────────────────────────
    print("\n🗄️   Connecting to ChromaDB...")
    os.makedirs(CHROMA_DIR, exist_ok=True)
    client = chromadb.PersistentClient(path=CHROMA_DIR)

    # Check if already ingested
    existing = client.list_collections()
    existing_names = [c.name for c in existing]

    if "icd10cm_2026" in existing_names:
        col = client.get_collection("icd10cm_2026", embedding_function=EMBED_FN)
        count = col.count()
        if count > 0 and not force:
            print(f"\n✅  Collection 'icd10cm_2026' already exists with {count:,} codes.")
            print("    Run with --force to re-ingest.\n")
            return
        else:
            print(f"  Deleting existing collection ({count:,} docs)...")
            client.delete_collection("icd10cm_2026")

    col = client.create_collection(
        name="icd10cm_2026",
        embedding_function=EMBED_FN,
        metadata={"fiscal_year": "2026", "source": "CDC NCHS"},
    )

    # ── Embed & upsert in batches ───────────────────────────────────────────
    # We ingest ALL codes (billable + headers) so lookups work for categories too
    print(f"\n🔢  Embedding {len(codes):,} codes in batches of {BATCH_SIZE}...")
    print("    (First run downloads ~80MB sentence-transformer model — please wait)\n")

    total   = len(codes)
    batches = (total + BATCH_SIZE - 1) // BATCH_SIZE
    t0      = time.time()

    for i in range(batches):
        batch  = codes[i * BATCH_SIZE : (i + 1) * BATCH_SIZE]
        ids    = [c["code"] for c in batch]
        docs   = [build_document(c) for c in batch]
        metas  = [
            {
                "code":       c["code"],
                "short_desc": c["short_desc"],
                "long_desc":  c["long_desc"],
                "billable":   str(c["billable"]),
            }
            for c in batch
        ]

        col.upsert(ids=ids, documents=docs, metadatas=metas)

        pct  = (i + 1) / batches * 100
        done = i + 1
        bar  = "█" * int(pct / 2) + "░" * (50 - int(pct / 2))
        elapsed = time.time() - t0
        eta = (elapsed / done) * (batches - done) if done else 0
        print(f"\r  [{bar}] {pct:5.1f}%  batch {done}/{batches}  ETA {eta:.0f}s  ", end="", flush=True)

    elapsed = time.time() - t0
    print(f"\n\n✅  Done!  {col.count():,} codes ingested in {elapsed:.1f}s")
    print(f"    ChromaDB stored at: {CHROMA_DIR}\n")


if __name__ == "__main__":
    force = "--force" in sys.argv
    ingest(force=force)
