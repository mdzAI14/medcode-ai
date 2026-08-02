#!/usr/bin/env python3
"""
One-time migration: add 'source' column to scenarios table.
Tags all existing rows as 'warmup'.
Run ONCE from the repository root:
    python3 migrate_source.py
"""

import sqlite3
import os

DB_PATH = os.path.join(os.path.dirname(__file__), "scenarios.db")

def migrate():
    con = sqlite3.connect(DB_PATH)
    cur = con.cursor()

    # Check if column already exists
    cur.execute("PRAGMA table_info(scenarios)")
    columns = [row[1] for row in cur.fetchall()]

    if "source" in columns:
        print("✅  'source' column already exists — nothing to do.")
        con.close()
        return

    print("Adding 'source' column...")
    cur.execute("ALTER TABLE scenarios ADD COLUMN source TEXT DEFAULT 'warmup'")

    print("Tagging all existing rows as 'warmup'...")
    cur.execute("UPDATE scenarios SET source = 'warmup'")
    affected = cur.rowcount

    con.commit()
    con.close()
    print(f"✅  Done — {affected} existing scenarios tagged as 'warmup'.")
    print("    New queries going forward will be tagged 'live' automatically.")

if __name__ == "__main__":
    migrate()
