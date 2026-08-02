#!/usr/bin/env python3
"""
ingest_ncci.py — Load CMS NCCI PTP edits and MUE values into ncci.db.

Source files (from CMS, quarterly release) live in data/ncci/:
  PTP (tab-delimited .TXT, 4 files): Column 1, Column 2, *=in existence
    prior to 1996, Effective Date, Deletion Date, Modifier Indicator,
    PTP Edit Rationale
  MUE (comma-delimited .csv, 1 file): HCPCS/CPT Code, Practitioner
    Services MUE Values, MUE Adjudication Indicator, MUE Rationale

Run (rebuilds ncci.db from scratch every time — safe for quarterly refresh):
    python3 ingest_ncci.py
"""

import csv
import glob
import os
import sqlite3
import sys
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data", "ncci")
DB_PATH = os.path.join(BASE_DIR, "ncci.db")

PTP_HEADER_LINES = 6
MUE_HEADER_LINES = 2
BATCH_SIZE = 5000


def find_ptp_files() -> list[str]:
    files = sorted(glob.glob(os.path.join(DATA_DIR, "*.TXT"))) + sorted(
        glob.glob(os.path.join(DATA_DIR, "*.txt"))
    )
    if not files:
        print(f"\n❌  No PTP .TXT files found in {DATA_DIR}")
        sys.exit(1)
    return files


def find_mue_file() -> str:
    matches = glob.glob(os.path.join(DATA_DIR, "*MUE*.csv"))
    if not matches:
        print(f"\n❌  No MUE .csv file found in {DATA_DIR}")
        sys.exit(1)
    return matches[0]


def parse_ptp_date(raw: str) -> int | None:
    """'*' means no data (still active / no deletion). Real dates are YYYYMMDD."""
    raw = raw.strip()
    if raw in ("", "*"):
        return None
    return int(raw)


def parse_ptp_file(path: str):
    """Yield (col1, col2, effective_date, deletion_date, modifier, prior_1996, rationale)."""
    filename = os.path.basename(path)
    with open(path, encoding="cp1252", errors="replace") as f:
        for _ in range(PTP_HEADER_LINES):
            f.readline()
        for line in f:
            line = line.rstrip("\r\n")
            if not line:
                continue
            fields = line.split("\t")
            if len(fields) < 7:
                continue
            col1, col2, prior96, eff, deleted, modifier, rationale = fields[:7]
            if not col1.strip() or not col2.strip():
                continue
            yield (
                col1.strip(),
                col2.strip(),
                parse_ptp_date(eff),
                parse_ptp_date(deleted),
                int(modifier.strip()),
                1 if prior96.strip() == "*" else 0,
                rationale.strip() or None,
                filename,
            )


def parse_mue_file(path: str):
    """Yield (code, mue_value, mai, adjudication_indicator, rationale)."""
    with open(path, encoding="cp1252", newline="") as f:
        reader = csv.reader(f)
        rows = list(reader)
    for row in rows[MUE_HEADER_LINES:]:
        if len(row) < 4 or not row[0].strip():
            continue
        code, mue_value, indicator, rationale = row[0], row[1], row[2], row[3]
        indicator = indicator.strip()
        mai = None
        if indicator[:1].isdigit():
            mai = int(indicator[0])
        yield (
            code.strip(),
            int(mue_value.strip()),
            mai,
            indicator or None,
            rationale.strip() or None,
        )


def init_schema(con: sqlite3.Connection):
    con.executescript(
        """
        DROP TABLE IF EXISTS ptp_edits;
        DROP TABLE IF EXISTS mue_edits;
        DROP TABLE IF EXISTS ncci_meta;

        CREATE TABLE ptp_edits (
            id                      INTEGER PRIMARY KEY AUTOINCREMENT,
            column1_code            TEXT    NOT NULL,
            column2_code            TEXT    NOT NULL,
            effective_date          INTEGER NOT NULL,
            deletion_date           INTEGER,
            modifier_indicator      INTEGER NOT NULL,
            in_existence_prior_1996 INTEGER NOT NULL DEFAULT 0,
            rationale               TEXT,
            source_file             TEXT
        );

        CREATE INDEX idx_ptp_col1 ON ptp_edits(column1_code, column2_code);
        CREATE INDEX idx_ptp_col2 ON ptp_edits(column2_code, column1_code);
        CREATE UNIQUE INDEX idx_ptp_active_pair
            ON ptp_edits(column1_code, column2_code)
            WHERE deletion_date IS NULL;

        CREATE TABLE mue_edits (
            hcpcs_cpt_code         TEXT    PRIMARY KEY,
            mue_value              INTEGER NOT NULL,
            mai                    INTEGER,
            adjudication_indicator TEXT    NOT NULL,
            rationale              TEXT
        );

        CREATE TABLE ncci_meta (
            key   TEXT PRIMARY KEY,
            value TEXT
        );
        """
    )
    con.commit()


def ingest_ptp(con: sqlite3.Connection, files: list[str]) -> int:
    total = 0
    for path in files:
        filename = os.path.basename(path)
        print(f"  Parsing {filename}...")
        batch = []
        file_rows = 0
        for row in parse_ptp_file(path):
            batch.append(row)
            file_rows += 1
            if len(batch) >= BATCH_SIZE:
                con.executemany(
                    """INSERT INTO ptp_edits
                       (column1_code, column2_code, effective_date, deletion_date,
                        modifier_indicator, in_existence_prior_1996, rationale, source_file)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    batch,
                )
                batch.clear()
        if batch:
            con.executemany(
                """INSERT INTO ptp_edits
                   (column1_code, column2_code, effective_date, deletion_date,
                    modifier_indicator, in_existence_prior_1996, rationale, source_file)
                   VALUES (?,?,?,?,?,?,?,?)""",
                batch,
            )
        con.commit()
        print(f"    {file_rows:,} rows")
        total += file_rows
    return total


def ingest_mue(con: sqlite3.Connection, path: str) -> int:
    print(f"  Parsing {os.path.basename(path)}...")
    batch = list(parse_mue_file(path))
    con.executemany(
        """INSERT INTO mue_edits
           (hcpcs_cpt_code, mue_value, mai, adjudication_indicator, rationale)
           VALUES (?,?,?,?,?)""",
        batch,
    )
    con.commit()
    print(f"    {len(batch):,} rows")
    return len(batch)


def write_meta(con: sqlite3.Connection, ptp_total: int, mue_total: int):
    active = con.execute(
        "SELECT COUNT(*) FROM ptp_edits WHERE deletion_date IS NULL"
    ).fetchone()[0]
    meta = {
        "ptp_total_rows": str(ptp_total),
        "ptp_active_rows": str(active),
        "mue_rows": str(mue_total),
        "ingested_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    con.executemany(
        "INSERT OR REPLACE INTO ncci_meta (key, value) VALUES (?,?)",
        list(meta.items()),
    )
    con.commit()
    return meta


def ingest():
    if not os.path.isdir(DATA_DIR):
        print(f"\n❌  Source directory not found: {DATA_DIR}")
        sys.exit(1)

    ptp_files = find_ptp_files()
    mue_file = find_mue_file()

    print(f"\n{'=' * 60}")
    print("  MedCode AI — NCCI/MUE Ingestion")
    print(f"{'=' * 60}")
    print(f"  Source : {DATA_DIR}")
    print(f"  Store  : {DB_PATH}")
    print(f"  PTP files : {[os.path.basename(f) for f in ptp_files]}")
    print(f"  MUE file  : {os.path.basename(mue_file)}\n")

    con = sqlite3.connect(DB_PATH)
    t0 = time.time()

    print("\U0001f5c4️   Building schema...")
    init_schema(con)

    print("\n\U0001f4c2  Ingesting PTP edits...")
    ptp_total = ingest_ptp(con, ptp_files)

    print("\n\U0001f4c2  Ingesting MUE values...")
    mue_total = ingest_mue(con, mue_file)

    print("\n\U0001f4dd  Writing metadata...")
    meta = write_meta(con, ptp_total, mue_total)

    con.close()
    elapsed = time.time() - t0
    print(f"\n✅  Done in {elapsed:.1f}s")
    print(f"    ptp_edits: {ptp_total:,} rows ({meta['ptp_active_rows']} active)")
    print(f"    mue_edits: {mue_total:,} rows")


if __name__ == "__main__":
    ingest()
