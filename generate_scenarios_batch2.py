#!/usr/bin/env python3
"""
generate_scenarios_batch2.py — Add mastectomy/reconstruction and EBUS bronchoscopy scenarios.

Run:
    python3 generate_scenarios_batch2.py

Safe to re-run — skips anything already in DB by title.
"""

import anthropic
import sqlite3
import json
import os
import time
import sys
from dotenv import load_dotenv
from datetime import datetime

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH  = os.path.join(BASE_DIR, "scenarios.db")

client = anthropic.Anthropic()

SCENARIOS = [

  # ════════════════════════════════════════════════════════
  # MASTECTOMY & BREAST RECONSTRUCTION — HemOnc
  # ════════════════════════════════════════════════════════

  { "title": "Simple mastectomy — invasive ductal carcinoma right breast",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": """Ambulatory surgery: Female patient undergoes simple (total) mastectomy right breast for invasive ductal carcinoma, right breast, upper outer quadrant. No lymph node dissection performed. Sentinel lymph node biopsy was performed at same operative session — negative.

Provide full ICD-10-CM and CPT coding including:
- Breast cancer code with correct site, laterality, and histology
- Mastectomy CPT code (simple vs modified radical vs radical distinction)
- Sentinel lymph node biopsy CPT
- Sequencing per ICD-10-CM Chapter 2 guidelines
- Any staging encounter considerations
- Quick reference code table""" },

  { "title": "Modified radical mastectomy — HER2+ breast cancer with ALND",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": """Ambulatory surgery: Female patient undergoes modified radical mastectomy left breast with axillary lymph node dissection (ALND) for HER2-positive invasive ductal carcinoma, left breast, lower inner quadrant, Stage IIB. 12 lymph nodes removed, 2 positive.

Provide full ICD-10-CM and CPT coding including:
- Primary breast cancer ICD-10-CM with all required specificity
- Lymph node metastasis coding
- Modified radical mastectomy CPT (with vs without immediate reconstruction distinction)
- ALND CPT coding
- Sequencing and Chapter 2 guideline rationale
- Quick reference code table""" },

  { "title": "Skin-sparing mastectomy with immediate tissue expander — breast cancer",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": """Ambulatory surgery (may require inpatient): Female patient with invasive lobular carcinoma right breast, upper inner quadrant undergoes skin-sparing mastectomy with immediate tissue expander placement for first stage breast reconstruction.

Provide full ICD-10-CM and CPT coding including:
- Breast cancer diagnosis with histology specificity
- Skin-sparing mastectomy CPT
- Tissue expander placement CPT (insertion code, not exchange)
- Whether to code reconstruction separately or as bundled
- Sequencing rationale
- Guideline notes on coding immediate vs delayed reconstruction
- Quick reference code table""" },

  { "title": "Tissue expander to implant exchange — breast reconstruction post-mastectomy",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": """Ambulatory surgery: Female patient returns for second stage breast reconstruction — exchange of right breast tissue expander for permanent silicone implant following prior mastectomy for breast cancer. Personal history of right breast cancer, currently no evidence of disease.

Provide full ICD-10-CM and CPT coding including:
- How to code personal history of breast cancer vs active cancer
- Acquired absence of breast (status code)
- Tissue expander to implant exchange CPT code
- Distinction between CPT for exchange vs initial insertion
- Sequencing — what is first-listed diagnosis for reconstruction visit
- Z-code usage for breast reconstruction status
- Quick reference code table""" },

  { "title": "Nipple-sparing mastectomy with immediate implant — prophylactic BRCA1",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": """Ambulatory surgery: Female patient with BRCA1 gene mutation undergoes bilateral prophylactic nipple-sparing mastectomies with immediate bilateral implant-based reconstruction. No active cancer — risk-reducing procedure.

Provide full ICD-10-CM and CPT coding including:
- BRCA1 gene mutation ICD-10-CM code
- Prophylactic mastectomy diagnosis (Z-code vs other)
- Bilateral nipple-sparing mastectomy CPT with bilateral modifier
- Bilateral immediate implant placement CPT
- How coding differs from therapeutic mastectomy for cancer
- Sequencing for prophylactic/risk-reducing procedures
- Quick reference code table""" },

  # ════════════════════════════════════════════════════════
  # EBUS BRONCHOSCOPY — HemOnc / Pulmonology
  # ════════════════════════════════════════════════════════

  { "title": "EBUS-TBNA — mediastinal lymph node staging, lung cancer",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": """Ambulatory surgery: Patient with right upper lobe lung mass (known NSCLC, adenocarcinoma) undergoes endobronchial ultrasound with transbronchial needle aspiration (EBUS-TBNA) of mediastinal lymph nodes (stations 4R and 7) for staging. Samples sent for cytology.

Provide full ICD-10-CM and CPT coding including:
- Primary lung cancer ICD-10-CM with site and histology
- EBUS-TBNA CPT code (correct bronchoscopy with US guidance code)
- Multiple lymph node station sampling — how many CPT units
- Staging encounter coding per Chapter 2 guidelines
- Distinction between EBUS-TBNA CPT vs standard bronchoscopy with biopsy
- Any fluoroscopy or guidance add-on codes needed
- Quick reference code table""" },

  { "title": "EBUS bronchoscopy — transbronchial lung biopsy, interstitial lung disease",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": """Ambulatory surgery: Patient with suspected interstitial lung disease / pulmonary fibrosis undergoes bronchoscopy with endobronchial ultrasound guidance and transbronchial lung biopsy (TBLB) of right lower lobe. Bronchoalveolar lavage (BAL) also performed for cell differential and culture.

Provide full ICD-10-CM and CPT coding including:
- ILD / pulmonary fibrosis ICD-10-CM — unspecified vs specific type
- Bronchoscopy with TBLB CPT code
- BAL CPT code — coded separately or bundled?
- EBUS guidance add-on CPT if applicable
- Sequencing for diagnostic bronchoscopy encounter
- Quick reference code table with all codes""" },

  { "title": "Bronchoscopy with BAL and protected brush biopsy — pneumonia workup",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": """Ambulatory surgery: Immunocompromised patient (on chemotherapy for lymphoma) undergoes diagnostic bronchoscopy with bronchoalveolar lavage (BAL) and protected specimen brush (PSB) biopsy for workup of pneumonia / suspected opportunistic infection. No EBUS performed.

Provide full ICD-10-CM and CPT coding including:
- Pneumonia ICD-10-CM — unspecified organism vs organism-specific coding
- Immunocompromised status and lymphoma coding in context of encounter
- Bronchoscopy with BAL CPT
- Protected brush biopsy CPT — separate code or bundled with BAL?
- Sequencing — is pneumonia or lymphoma first listed?
- Quick reference code table""" },

  { "title": "EBUS with cryobiopsy — sarcoidosis diagnosis",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": """Ambulatory surgery: Patient with bilateral hilar adenopathy and suspected sarcoidosis undergoes bronchoscopy with EBUS guidance and transbronchial cryobiopsy of right lower lobe parenchyma plus EBUS-TBNA of station 11R lymph node.

Provide full ICD-10-CM and CPT coding including:
- Sarcoidosis ICD-10-CM — how to code when not yet confirmed vs suspected
- Bilateral hilar adenopathy code if sarcoidosis not confirmed
- Bronchoscopy with cryobiopsy CPT — how does this differ from standard TBLB
- EBUS-TBNA of lymph node CPT
- When multiple bronchoscopy procedures performed same session — bundling rules
- Quick reference code table""" },

  { "title": "Flexible bronchoscopy — foreign body removal, aspiration",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": """Ambulatory surgery: Patient presents with right lower lobe atelectasis and aspiration of food foreign body. Flexible bronchoscopy performed with foreign body removal from right bronchus intermedius using forceps. Post-aspiration pneumonitis also documented.

Provide full ICD-10-CM and CPT coding including:
- Foreign body in bronchus ICD-10-CM with laterality
- Aspiration pneumonitis ICD-10-CM
- Bronchoscopy with foreign body removal CPT
- Atelectasis as additional diagnosis — yes or no?
- Sequencing — foreign body vs pneumonitis as first-listed
- Quick reference code table""" },

]

# ── DB helpers ────────────────────────────────────────────────────────────────
def init_db():
    con = sqlite3.connect(DB_PATH)
    con.execute("""
        CREATE TABLE IF NOT EXISTS scenarios (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            title     TEXT NOT NULL,
            query     TEXT NOT NULL,
            response  TEXT NOT NULL,
            codes     TEXT,
            tags      TEXT,
            flagged   INTEGER DEFAULT 0,
            correct   TEXT,
            hit_count INTEGER DEFAULT 1,
            created   TEXT DEFAULT (datetime('now'))
        )
    """)
    con.commit()
    con.close()


def already_exists(title: str) -> bool:
    con = sqlite3.connect(DB_PATH)
    row = con.execute("SELECT id FROM scenarios WHERE title=?", (title,)).fetchone()
    con.close()
    return row is not None


def save_scenario(title, query, response, tags):
    con = sqlite3.connect(DB_PATH)
    con.execute(
        "INSERT INTO scenarios (title, query, response, codes, tags, created) VALUES (?,?,?,?,?,?)",
        (title[:80], query, response, json.dumps([]), json.dumps(tags),
         datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    )
    con.commit()
    con.close()


SYSTEM_PROMPT = """You are a highly experienced medical coding specialist with deep expertise in ICD-10-CM and CPT coding for ambulatory surgery centers. You follow FY2026 ICD-10-CM guidelines (effective October 1, 2025), CMS rules, and AHA Coding Clinic guidance.

For each scenario, provide a response in this exact format:

## Clinical Interpretation
[2-3 sentence summary of what is being coded and why]

## Recommended Codes with Rationale

### ICD-10-CM Diagnosis Codes
For each code:
- **CODE** — Full official description
  - Rationale: [why this code, guideline citation if applicable]

### CPT Procedure Codes
For each code:
- **CODE** — Full official description
  - Rationale: [why this code, any modifiers needed]

## Sequencing
[Principal diagnosis first, then secondary in order, with explanation]

## Guideline Notes
[Key coding guidelines, common errors, documentation requirements, audit flags]

---
## Quick Reference
| Code | Description | Type |
|------|-------------|------|
[table of all codes]

Be precise. Use FY2026 ICD-10-CM codes only."""


def generate_scenario(scenario: dict, index: int, total: int) -> str:
    print(f"\n  [{index}/{total}] {scenario['title']}")
    response = client.messages.create(
        model="claude-sonnet-4-20250514",
        max_tokens=1500,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": scenario["query"]}]
    )
    return response.content[0].text


def main():
    init_db()

    total   = len(SCENARIOS)
    saved   = 0
    skipped = 0
    failed  = 0

    print(f"\n{'='*60}")
    print(f"  MedCode AI — Batch 2 Scenario Generator")
    print(f"{'='*60}")
    print(f"  Mastectomy/Reconstruction : 5")
    print(f"  EBUS Bronchoscopy         : 5")
    print(f"  Total                     : {total}")
    print(f"{'='*60}\n")

    for i, scenario in enumerate(SCENARIOS, 1):
        title = scenario["title"]

        if already_exists(title):
            print(f"  [{i}/{total}] SKIP (exists): {title[:55]}")
            skipped += 1
            continue

        try:
            response = generate_scenario(scenario, i, total)
            save_scenario(title, scenario["query"], response, scenario["tags"])
            saved += 1
            print(f"         ✅ Saved")
            if i < total:
                time.sleep(1.5)

        except anthropic.RateLimitError:
            print(f"         ⚠️  Rate limited — waiting 30s...")
            time.sleep(30)
            try:
                response = generate_scenario(scenario, i, total)
                save_scenario(title, scenario["query"], response, scenario["tags"])
                saved += 1
                print(f"         ✅ Saved (retry)")
            except Exception as e:
                print(f"         ❌ Failed: {e}")
                failed += 1

        except Exception as e:
            print(f"         ❌ Error: {e}")
            failed += 1

    print(f"\n{'='*60}")
    print(f"  Done! Saved: {saved}  Skipped: {skipped}  Failed: {failed}")
    print(f"\n  Now run cache warmup to make them instantly searchable:")
    print(f"  python3 cache_warmup.py")
    print(f"\n  Then restart the service:")
    print(f"  sudo systemctl restart icd10")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    main()
