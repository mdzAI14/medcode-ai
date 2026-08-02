#!/usr/bin/env python3
"""Ingest MCD Article/LCD CSVs -> mednec.db (WPS J5 A/B medical-necessity crosswalk).
Quarterly refresh: point SRC dirs at the new durable copy and re-run against a fresh (absent) DB.
Idempotency: refuses to overwrite an existing DB unless --force is passed."""
import os, sys, csv, re, sqlite3, argparse
csv.field_size_limit(sys.maxsize)

WPS = {143,144,145,146,147,148,149,151,268}
ICD = re.compile(r'^[A-Z][0-9A-Z]{2}(\.[0-9A-Z]{1,4})?$')

def canonical(code):
    return str(code or "").strip().upper().replace(".", "")

def is_placeholder(code):
    c = str(code or "").strip().upper()
    if not c: return True
    if c.startswith("XX"): return True
    return ICD.match(c) is None

def dictrows(path):
    with open(path, newline="", encoding="utf-8", errors="replace") as fh:
        for row in csv.DictReader(fh):
            yield row

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--article-dir", required=True)
    ap.add_argument("--lcd-dir", required=True)
    ap.add_argument("--db", required=True)
    ap.add_argument("--data-as-of", default="2026-07-19")
    ap.add_argument("--released", default="2026-07-23")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()

    if os.path.exists(a.db) and not a.force:
        print("REFUSING: %s exists (pass --force to overwrite)" % a.db); sys.exit(1)

    A = lambda n: os.path.join(a.article_dir, n)
    L = lambda n: os.path.join(a.lcd_dir, n)

    art_contractor = []
    wps_articles = set()
    for r in dictrows(A("article_x_contractor.csv")):
        aid = (r.get("article_id") or "").strip()
        try: cid = int((r.get("contractor_id") or "").strip())
        except: continue
        if cid in WPS and aid:
            wps_articles.add(aid)
            art_contractor.append((aid, cid))

    art_core = {}
    for r in dictrows(A("article.csv")):
        aid = (r.get("article_id") or "").strip()
        if aid in wps_articles:
            art_core[aid] = ((r.get("title") or "").strip(), (r.get("status") or "").strip())

    art_lcd = {}
    for r in dictrows(A("article_related_documents.csv")):
        aid = (r.get("article_id") or "").strip()
        rl  = (r.get("r_lcd_id") or "").strip()
        if aid in wps_articles and rl and aid not in art_lcd:
            art_lcd[aid] = rl

    art_cpt = []
    for r in dictrows(A("article_x_hcpc_code.csv")):
        aid = (r.get("article_id") or "").strip()
        cpt = (r.get("hcpc_code_id") or "").strip()
        if aid in wps_articles and cpt:
            art_cpt.append((aid, cpt))

    art_dx = []
    dropped_placeholder = 0
    for r in dictrows(A("article_x_icd10_covered.csv")):
        aid = (r.get("article_id") or "").strip()
        raw = (r.get("icd10_code_id") or "").strip()
        if aid not in wps_articles: continue
        if is_placeholder(raw):
            dropped_placeholder += 1
            continue
        art_dx.append((aid, canonical(raw), raw))

    lcd_rows = {}
    for r in dictrows(L("lcd.csv")):
        lid = (r.get("lcd_id") or "").strip()
        if lid:
            lcd_rows[lid] = ((r.get("title") or "").strip(),
                             (r.get("display_id") or "").strip(),
                             (r.get("status") or "").strip())
    lcd_id_set = set(lcd_rows.keys())

    con = sqlite3.connect(a.db)
    c = con.cursor()
    c.executescript("""
      CREATE TABLE mn_meta(key TEXT PRIMARY KEY, value TEXT);
      CREATE TABLE mn_article(article_id TEXT PRIMARY KEY, title TEXT, status TEXT,
                              r_lcd_id TEXT, lcd_resolved INTEGER);
      CREATE TABLE mn_article_cpt(article_id TEXT, cpt_code TEXT,
                              PRIMARY KEY(article_id, cpt_code));
      CREATE INDEX idx_cpt ON mn_article_cpt(cpt_code);
      CREATE TABLE mn_article_dx(article_id TEXT, dx_canonical TEXT, dx_source TEXT,
                              PRIMARY KEY(article_id, dx_canonical));
      CREATE INDEX idx_dx ON mn_article_dx(dx_canonical);
      CREATE TABLE mn_lcd(lcd_id TEXT PRIMARY KEY, title TEXT, display_id TEXT, status TEXT);
      CREATE TABLE mn_article_contractor(article_id TEXT, contractor_id INTEGER,
                              jurisdiction TEXT, contractor_type TEXT,
                              PRIMARY KEY(article_id, contractor_id));
    """)

    c.executemany("INSERT OR IGNORE INTO mn_lcd VALUES(?,?,?,?)",
                  [(lid, t, d, s) for lid,(t,d,s) in lcd_rows.items()])

    for aid in sorted(wps_articles):
        title, status = art_core.get(aid, ("", ""))
        rl = art_lcd.get(aid, "")
        resolved = 1 if (rl and rl in lcd_id_set) else 0
        c.execute("INSERT OR IGNORE INTO mn_article VALUES(?,?,?,?,?)",
                  (aid, title, status, rl, resolved))

    c.executemany("INSERT OR IGNORE INTO mn_article_cpt VALUES(?,?)", art_cpt)
    c.executemany("INSERT OR IGNORE INTO mn_article_dx VALUES(?,?,?)", art_dx)
    c.executemany("INSERT OR IGNORE INTO mn_article_contractor VALUES(?,?,?,?)",
                  [(aid, cid, "WPS_J5", "") for (aid,cid) in art_contractor])

    meta = {
        "data_as_of": a.data_as_of, "released": a.released,
        "ingested_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "source_article_dir": a.article_dir, "source_lcd_dir": a.lcd_dir,
        "jurisdiction": "WPS J5 A/B (contractor_ids 143-151,268; types 8/9)",
        "placeholder_dx_dropped": str(dropped_placeholder),
    }
    c.executemany("INSERT OR REPLACE INTO mn_meta VALUES(?,?)", list(meta.items()))
    con.commit(); con.close()
    print("INGEST COMPLETE -> %s (placeholder dx dropped: %d)" % (a.db, dropped_placeholder))

if __name__ == "__main__":
    main()
