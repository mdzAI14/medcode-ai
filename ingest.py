#!/usr/bin/env python3
"""
ingest.py — Load ICD-10-CM codes into ChromaDB vector store.

Run once for each code set (codeset.py names it: its year, its collection and
its order file):
    python ingest.py

It builds the collection codeset.COLLECTION from
data/code-descriptions/<codeset.ORDER_FILE>, and leaves every other
collection alone, so the collection of an earlier year stays as it was. It
refuses an order file whose sha256 or number of codes is not the one
codeset.py names. A collection that already holds every code is left as it
is (--force builds it again); one that holds fewer, as after a run that was
stopped, is built again.

The order file has:
  SEQ  CODE  BILLABLE  SHORT_DESC  LONG_DESC
  e.g.:
  00002 A000    1 Cholera due to Vibrio cholerae 01...
"""

import os
import re
import sys
import time
import hashlib
import chromadb
from chromadb.utils import embedding_functions

import codeset

# ── Paths ─────────────────────────────────────────────────────────────────────
BASE_DIR   = os.path.dirname(os.path.abspath(__file__))
ORDER_FILE = os.path.join(BASE_DIR, "data", "code-descriptions", codeset.ORDER_FILE)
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
    Parse the CDC order file into a list of code dicts.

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
        print(f"    Put the CDC order file of {codeset.LABEL} there as {codeset.ORDER_FILE}")
        print("    (it is in the CDC's code descriptions ZIP of that year).")
        sys.exit(1)
    with open(ORDER_FILE, "rb") as f:
        got = hashlib.sha256(f.read()).hexdigest()
    if got != codeset.ORDER_FILE_SHA256:
        print(f"\n❌  {ORDER_FILE} is not the order file of {codeset.LABEL}")
        print(f"    (sha256 {got}, expected {codeset.ORDER_FILE_SHA256}). Nothing was changed.")
        sys.exit(1)

    print(f"\n{'='*60}")
    print(f"  MedCode AI — {codeset.LABEL} ingestion")
    print(f"{'='*60}")
    print(f"  Source : {ORDER_FILE}")
    print(f"  Store  : {CHROMA_DIR}, collection {codeset.COLLECTION}")
    print()

    # ── Parse ──────────────────────────────────────────────────────────────
    print("📂  Parsing order file...")
    codes = parse_order_file(ORDER_FILE)
    billable = [c for c in codes if c["billable"]]
    print(f"  Billable codes : {len(billable):,}")
    print(f"  Header codes   : {len(codes) - len(billable):,}")
    if len(codes) != codeset.CODE_COUNT or len(billable) != codeset.BILLABLE_COUNT:
        print(f"\n❌  Expected {codeset.CODE_COUNT:,} codes, {codeset.BILLABLE_COUNT:,} of them billable. Nothing was changed.")
        sys.exit(1)

    # ── ChromaDB ───────────────────────────────────────────────────────────
    print("\n🗄️   Connecting to ChromaDB...")
    os.makedirs(CHROMA_DIR, exist_ok=True)
    client = chromadb.PersistentClient(path=CHROMA_DIR)

    # Check if already ingested
    existing = client.list_collections()
    existing_names = [c.name for c in existing]

    if codeset.COLLECTION in existing_names:
        col = client.get_collection(codeset.COLLECTION, embedding_function=EMBED_FN)
        count = col.count()
        if count == codeset.CODE_COUNT and not force:
            print(f"\n✅  Collection '{codeset.COLLECTION}' already holds all {count:,} codes.")
            print("    Run with --force to build it again.\n")
            return
        print(f"  Deleting the collection '{codeset.COLLECTION}' ({count:,} docs) to build it again...")
        client.delete_collection(codeset.COLLECTION)

    col = client.create_collection(
        name=codeset.COLLECTION,
        embedding_function=EMBED_FN,
        metadata={"fiscal_year": codeset.YEAR, "source": "CDC NCHS"},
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
    count = col.count()
    if count != codeset.CODE_COUNT:
        print(f"\n\n❌  The collection '{codeset.COLLECTION}' holds {count:,} codes, not {codeset.CODE_COUNT:,}.")
        sys.exit(1)
    print(f"\n\n✅  Done!  {count:,} codes ingested in {elapsed:.1f}s")
    print(f"    ChromaDB stored at: {CHROMA_DIR}, collection {codeset.COLLECTION}\n")


if __name__ == "__main__":
    force = "--force" in sys.argv
    ingest(force=force)
