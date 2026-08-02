#!/usr/bin/env python3
"""
generate_scenarios.py — Pre-load ambulatory surgery scenarios into scenarios.db

Generates realistic coding scenarios for:
  - Pain clinic (injections, SCS, chronic pain management)
  - Wound clinic (debridements, ulcers, wound VAC, grafts)
  - Hematology/Oncology (solid tumors, staging, infusion/chemo)

Run:
    python3 generate_scenarios.py

Takes ~10-15 minutes. Saves directly to scenarios.db.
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

# ── Scenario definitions ──────────────────────────────────────────────────────
SCENARIOS = [

  # ════════════════════════════════════════════════════════
  # PAIN CLINIC
  # ════════════════════════════════════════════════════════

  # Injections
  { "title": "Lumbar epidural steroid injection — lumbar radiculopathy",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Patient presents to ambulatory surgery pain clinic for lumbar epidural steroid injection. Diagnosis is lumbar radiculopathy with lumbar disc herniation at L4-L5. Single level injection performed under fluoroscopic guidance. Generate full ICD-10-CM and CPT coding with sequencing, guideline rationale, and quick-reference code list." },

  { "title": "Cervical epidural steroid injection — cervical radiculopathy",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Patient comes to pain clinic for cervical epidural steroid injection. Cervical disc herniation C5-C6 with cervical radiculopathy. Injection performed with fluoroscopic guidance. Code the procedure and diagnoses with sequencing and rationale." },

  { "title": "Lumbar facet joint injection bilateral — lumbar spondylosis",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Pain clinic patient receives bilateral lumbar facet joint injections at L3-L4 and L4-L5. Diagnosis is lumbar spondylosis without myelopathy. Fluoroscopic guidance used. Provide ICD-10-CM and CPT codes, sequencing, and rationale with guideline citations." },

  { "title": "Medial branch nerve block lumbar — facet syndrome",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Patient in ambulatory pain clinic receives lumbar medial branch nerve blocks bilaterally at L3, L4, and L5 for lumbar facet syndrome (lumbar spondylosis). Fluoroscopic guidance. Code the procedure and diagnosis with full rationale." },

  { "title": "Sacroiliac joint injection — SI joint dysfunction",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Patient receives left sacroiliac joint injection in pain clinic. Diagnosis is sacroiliac joint dysfunction/subluxation. Fluoroscopic guidance used. Provide ICD-10-CM and CPT codes with sequencing, rationale, and quick-reference code list." },

  { "title": "Celiac plexus nerve block — chronic abdominal pain",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Pain clinic patient receives celiac plexus nerve block for chronic intractable abdominal pain secondary to chronic pancreatitis. Fluoroscopic guidance. Code procedure and diagnoses with full rationale and sequencing." },

  { "title": "Trigger point injections multiple sites — myofascial pain",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Patient in pain clinic receives trigger point injections to 3 muscle groups (bilateral trapezius, right paraspinal) for myofascial pain syndrome. Code the procedure and diagnosis with sequencing, rationale, and quick-reference code list." },

  { "title": "Genicular nerve block — chronic knee pain osteoarthritis",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Patient receives genicular nerve blocks right knee for chronic pain due to severe primary osteoarthritis right knee. Pain clinic ambulatory visit. Code with ICD-10-CM and CPT, sequencing and rationale." },

  { "title": "Occipital nerve block — occipital neuralgia",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Pain clinic patient receives bilateral greater occipital nerve blocks for occipital neuralgia. Code the procedure and diagnosis with full ICD-10-CM and CPT coding, sequencing, rationale, and quick-reference list." },

  # Spinal Cord Stimulator
  { "title": "Spinal cord stimulator trial — failed back surgery syndrome",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Patient undergoes spinal cord stimulator trial (percutaneous electrode placement) in ambulatory surgery for failed back surgery syndrome with chronic intractable low back and leg pain. Code the procedure and diagnoses with full rationale, sequencing, and quick-reference code list." },

  { "title": "Spinal cord stimulator permanent implant — CRPS type I",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Patient has successful SCS trial and returns for permanent spinal cord stimulator implantation (generator and electrodes) for complex regional pain syndrome type I of the right lower extremity. Ambulatory surgery. Full ICD-10-CM and CPT coding with rationale." },

  { "title": "Spinal cord stimulator revision — lead migration",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Patient with existing spinal cord stimulator returns to ambulatory surgery for electrode revision due to lead migration. Underlying diagnosis is chronic intractable back pain. Code the revision procedure and diagnoses with sequencing and rationale." },

  { "title": "Spinal cord stimulator removal — infection",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Patient requires removal of spinal cord stimulator pulse generator and leads due to pocket site infection (MRSA). Ambulatory surgery case. Code removal procedure, infection diagnosis, and MRSA organism code with full rationale." },

  # Chronic Pain Management
  { "title": "Intrathecal drug delivery system implant — chronic cancer pain",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Patient with chronic intractable cancer pain (metastatic lung cancer to spine) receives intrathecal drug delivery pump implantation in ambulatory surgery. Code the procedure, primary cancer, metastatic site, and pain diagnosis with sequencing and rationale." },

  { "title": "Intrathecal pump refill — chronic non-cancer pain",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Pain clinic visit for intrathecal pump refill and reprogramming. Patient has chronic intractable low back pain with failed back surgery syndrome. Not a surgical case — outpatient clinic visit. Code the E&M or procedure and diagnoses." },

  { "title": "Radiofrequency ablation lumbar medial branch — spondylosis",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Patient undergoes lumbar radiofrequency ablation (neurotomy) bilaterally at L3, L4, L5 medial branches in ambulatory surgery. Diagnosis is lumbar spondylosis without myelopathy, chronic low back pain. Fluoroscopic guidance. Full CPT and ICD-10-CM coding with rationale." },

  { "title": "Radiofrequency ablation cervical medial branch — cervical spondylosis",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Ambulatory surgery patient receives cervical radiofrequency ablation bilaterally at C3-C4, C4-C5, C5-C6 medial branches. Diagnosis cervical spondylosis without myelopathy. Code with full rationale and quick-reference list." },

  { "title": "Stellate ganglion block — hyperhidrosis",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Pain clinic patient receives right stellate ganglion block for primary focal hyperhidrosis of upper extremity. Code the procedure and diagnosis with ICD-10-CM and CPT, sequencing and rationale." },

  { "title": "Chronic pain — opioid dependent patient management visit",
    "tags": ["dx"], "group": "Pain",
    "query": "Pain clinic E&M visit for chronic pain management. Patient has chronic low back pain (lumbar disc degeneration), is opioid dependent (not abuse — long-term use), and has comorbid depression and hypertension. Code the visit diagnoses with sequencing, rationale, and distinction between opioid dependence vs abuse vs long-term use guidelines." },

  { "title": "Kyphoplasty — osteoporotic vertebral compression fracture",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Patient undergoes percutaneous kyphoplasty at T12 in ambulatory surgery for osteoporotic vertebral compression fracture. Age-related osteoporosis with current pathological fracture. Code the procedure and diagnosis with full ICD-10-CM sequencing rules for pathological fractures and CPT rationale." },

  { "title": "Piriformis injection — piriformis syndrome",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Pain clinic patient receives left piriformis muscle injection under fluoroscopic guidance for piriformis syndrome causing sciatic nerve irritation. Code the procedure and diagnoses with ICD-10-CM and CPT, sequencing and rationale." },

  { "title": "Peripheral nerve stimulator trial — chronic shoulder pain",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Patient undergoes peripheral nerve stimulator trial for suprascapular nerve for chronic intractable right shoulder pain following rotator cuff repair. Ambulatory surgery. Code procedure and diagnoses with full rationale." },

  { "title": "Sympathetic nerve block lumbar — peripheral vascular disease pain",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Patient receives lumbar sympathetic nerve block for chronic limb pain due to peripheral artery disease right lower extremity. Pain clinic ambulatory. Code with ICD-10-CM and CPT, sequencing and rationale." },

  { "title": "Intercostal nerve block — post-thoracotomy pain syndrome",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Patient receives intercostal nerve blocks at T4-T7 for post-thoracotomy pain syndrome (chronic pain following thoracic surgery). Ambulatory pain clinic. Code procedure and diagnoses with full coding rationale." },

  { "title": "Hip joint injection — osteoarthritis chronic pain",
    "tags": ["dx","cpt"], "group": "Pain",
    "query": "Pain clinic ambulatory patient receives left hip intra-articular steroid injection under fluoroscopic guidance for primary osteoarthritis left hip with chronic pain. Code procedure and diagnosis with CPT and ICD-10-CM, rationale and quick-reference list." },

  # ════════════════════════════════════════════════════════
  # WOUND CLINIC
  # ════════════════════════════════════════════════════════

  { "title": "Diabetic foot ulcer debridement — type 2 DM",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Wound clinic patient with type 2 diabetes mellitus undergoes debridement of a chronic diabetic foot ulcer, right plantar surface, 4.5 cm, with skin and subcutaneous tissue removed. No osteomyelitis. Code the debridement CPT, diabetic ulcer ICD-10-CM, diabetes code, and any sequencing rules per ICD-10-CM Chapter 4 guidelines. Include quick-reference code list." },

  { "title": "Diabetic foot ulcer with osteomyelitis — right foot",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Patient with type 2 diabetes has chronic right foot ulcer with underlying osteomyelitis confirmed on MRI. Wound debridement including bone performed. Code debridement, diabetic ulcer, osteomyelitis, and diabetes with full sequencing rationale and ICD-10-CM guideline citations." },

  { "title": "Pressure ulcer debridement — stage 3 sacral",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Wound clinic patient undergoes debridement of stage 3 pressure ulcer of the sacral region. Patient is paraplegic following spinal cord injury. Code the debridement, pressure ulcer with stage, paraplegia, and sequencing with full rationale." },

  { "title": "Pressure ulcer — stage 4 right heel, partial thickness excision",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Ambulatory wound clinic: debridement of stage 4 pressure ulcer right heel with partial thickness excision through subcutaneous tissue. Patient has diabetes type 2 and peripheral vascular disease. Code all diagnoses and procedure with sequencing and rationale." },

  { "title": "Venous stasis ulcer debridement — chronic venous insufficiency",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Wound clinic patient with chronic venous insufficiency bilateral lower extremities has venous stasis ulcer left lower leg debrided. 6 cm ulcer, skin and subcutaneous tissue debridement. Code the debridement CPT, venous ulcer ICD-10-CM, chronic venous insufficiency, and sequencing with rationale." },

  { "title": "Arterial ulcer — peripheral artery disease right foot",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Patient with peripheral artery disease right lower extremity presents to wound clinic with arterial ulcer right great toe. Debridement performed. Atherosclerosis of native artery. Code all diagnoses and debridement procedure with sequencing and rationale per ICD-10-CM guidelines." },

  { "title": "Wound VAC application — complex post-surgical wound",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Wound clinic: application of negative pressure wound therapy (wound VAC) to a complex post-surgical abdominal wound dehiscence following colectomy. Wound measures 8x5 cm. Code the procedure, wound dehiscence, and surgical complication diagnosis with CPT and ICD-10-CM, rationale included." },

  { "title": "Wound VAC change — infected sternal wound post-CABG",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Patient with post-CABG sternal wound infection returns to wound clinic for wound VAC dressing change. Wound is infected — MRSA positive culture. Code VAC change CPT, postoperative wound infection, MRSA organism, and cardiac surgery history with full rationale." },

  { "title": "Split thickness skin graft — venous ulcer",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Ambulatory surgery wound case: split thickness skin graft to left lower leg venous ulcer, 40 sq cm recipient site, donor site right thigh. Patient has chronic venous insufficiency. Code STSG CPT (recipient and donor), diagnoses, and sequencing with full rationale." },

  { "title": "Pinch graft — diabetic foot ulcer",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Wound clinic ambulatory surgery: pinch grafting to diabetic foot ulcer right heel, type 2 diabetes, ulcer size 3 cm. Code the graft procedure CPT, diabetic ulcer ICD-10-CM, diabetes code with sequencing and rationale." },

  { "title": "Wound debridement — necrotizing fasciitis post-op",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Ambulatory surgery: surgical debridement of necrotizing fasciitis right thigh, post-operative wound following hip arthroplasty. Extensive debridement including skin, subcutaneous tissue, and fascia. Code the necrotizing fasciitis, postoperative complication, debridement CPT, and any organism codes. Full rationale." },

  { "title": "Non-healing surgical wound — excision and primary closure",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Wound clinic ambulatory surgery: excision of non-healing post-surgical wound right knee with primary closure following total knee arthroplasty. Wound disruption, no infection identified. Code procedure and diagnoses with CPT and ICD-10-CM, sequencing and rationale." },

  { "title": "Burn wound debridement — partial thickness burn",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Wound clinic: debridement of partial thickness (second degree) burn wound right forearm, 5% TBSA. Code the burn ICD-10-CM (site, degree, TBSA), debridement CPT, and sequencing with full rationale including burn coding guidelines." },

  { "title": "Hyperbaric oxygen therapy — diabetic wound",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Wound clinic patient with type 2 diabetes and non-healing plantar ulcer left foot undergoes hyperbaric oxygen therapy session. Code HBO CPT, diabetic ulcer, diabetes, and diagnoses with sequencing and rationale." },

  { "title": "Wound closure — complex laceration repair",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Wound clinic ambulatory: complex repair of chronic non-healing laceration right lower leg, 4.5 cm, requiring layered closure. Patient has chronic venous insufficiency. Code repair CPT by complexity and length, diagnoses with ICD-10-CM, and rationale." },

  { "title": "Biological skin substitute application — venous ulcer",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Wound clinic: application of a cellular and/or tissue-based skin substitute (Apligraf or similar) to a chronic venous leg ulcer left lower extremity, 20 sq cm. Patient has chronic venous insufficiency. Code the skin substitute application CPT, ulcer, and venous insufficiency with rationale." },

  { "title": "Wound debridement — infected diabetic heel ulcer type 1 DM",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Type 1 diabetic patient undergoes debridement of infected right heel ulcer in wound clinic. Culture positive for Staph aureus. Code debridement, type 1 diabetic ulcer, infection, organism, and sequencing per Chapter 4 guidelines. Full rationale and quick-reference list." },

  { "title": "Maggot debridement therapy — chronic wound",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Wound clinic: maggot debridement therapy (larval therapy) application to chronic non-healing venous ulcer right lower leg. Patient has chronic venous insufficiency with varicose veins. Code the therapy, diagnoses with ICD-10-CM, and rationale." },

  { "title": "Debridement — pyoderma gangrenosum wound",
    "tags": ["dx"], "group": "Wound",
    "query": "Wound clinic patient with pyoderma gangrenosum has wound debridement of left lower extremity ulcer. Associated with ulcerative colitis. Code the pyoderma gangrenosum, ulcerative colitis, and wound debridement with full ICD-10-CM sequencing and rationale." },

  { "title": "Post-radiation wound — debridement and wound care",
    "tags": ["dx","cpt"], "group": "Wound",
    "query": "Wound clinic: debridement of post-radiation necrotic wound right breast area following breast cancer radiation therapy. Patient has history of breast cancer, currently in remission. Code wound debridement, radiation-induced wound, breast cancer history, and sequencing with full rationale." },

  # ════════════════════════════════════════════════════════
  # HEMATOLOGY / ONCOLOGY
  # ════════════════════════════════════════════════════════

  { "title": "Chemotherapy infusion — breast cancer, HER2 positive",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Patient with HER2-positive right breast cancer (female, upper outer quadrant, primary) presents to ambulatory hematology/oncology for IV chemotherapy infusion (initial 1-hour infusion, followed by additional sequential infusion). Code chemotherapy administration CPT, breast cancer ICD-10-CM with laterality and site, and sequencing with rationale per ICD-10-CM Chapter 2 guidelines. Quick-reference list included." },

  { "title": "Immunotherapy infusion — non-small cell lung cancer",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Patient with stage IIIA non-small cell lung cancer right upper lobe presents for immunotherapy (checkpoint inhibitor) IV infusion in ambulatory oncology. Code immunotherapy administration CPT, lung cancer ICD-10-CM with site and histology, staging, and sequencing with full rationale." },

  { "title": "Chemotherapy — colorectal cancer with liver metastasis",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Ambulatory oncology patient with colon cancer (sigmoid) with liver metastasis receives IV chemotherapy. Code chemotherapy administration, primary colon cancer, secondary liver malignancy, and sequencing per Chapter 2 guidelines. Include rationale for primary vs secondary sequencing and quick-reference code list." },

  { "title": "Infusion — ovarian cancer post-surgical chemotherapy",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Patient with Stage IIIC ovarian cancer (epithelial, right ovary) post-debulking surgery presents to ambulatory oncology for adjuvant IV chemotherapy infusion. Code chemo administration CPT, ovarian cancer ICD-10-CM, and sequencing with full rationale." },

  { "title": "Chemotherapy — prostate cancer with bone metastasis",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Male patient with prostate cancer with bone metastasis (lumbar spine) receives IV chemotherapy in ambulatory oncology. Code chemo administration, primary prostate cancer, secondary malignant bone neoplasm, and bone pain with sequencing and full rationale per Chapter 2." },

  { "title": "Targeted therapy infusion — CML chronic phase",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Patient with chronic myeloid leukemia in chronic phase presents for targeted therapy IV infusion in ambulatory hematology. Code the infusion CPT, CML ICD-10-CM, and sequencing with rationale. Include distinction between chronic, accelerated, and blast phases in coding notes." },

  { "title": "Monoclonal antibody infusion — multiple myeloma",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Patient with multiple myeloma (not having achieved remission) presents to ambulatory hematology/oncology for monoclonal antibody IV infusion. Code infusion administration CPT, multiple myeloma ICD-10-CM with remission status, and sequencing with full rationale." },

  { "title": "Chemotherapy — pancreatic cancer, unresectable",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Patient with unresectable pancreatic head adenocarcinoma receives IV chemotherapy in ambulatory oncology. Patient also has diabetes mellitus due to pancreatic cancer (secondary diabetes). Code chemo administration, pancreatic cancer, secondary DM, and sequencing with Chapter 2 and Chapter 4 guideline rationale." },

  { "title": "Iron infusion — chemotherapy-induced anemia",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Cancer patient (non-Hodgkin lymphoma, in remission) presents to ambulatory oncology for IV iron infusion for chemotherapy-induced anemia. Code IV infusion CPT, anemia due to antineoplastic chemotherapy, lymphoma remission status, and sequencing with full rationale." },

  { "title": "Neulasta/Neupogen injection — chemotherapy-induced neutropenia",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Patient with breast cancer presents to ambulatory oncology for pegfilgrastim (Neulasta) injection following chemotherapy for chemotherapy-induced neutropenia prophylaxis. Code the injection CPT, breast cancer, chemotherapy-induced neutropenia, and sequencing with rationale." },

  { "title": "Blood transfusion — anemia secondary to GI malignancy",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Patient with gastric cancer (lesser curvature) presents to ambulatory hematology for packed red blood cell transfusion for anemia due to neoplasm. Code transfusion CPT, anemia due to malignant neoplasm, gastric cancer ICD-10-CM, and sequencing with full rationale." },

  { "title": "Port-a-cath access for chemotherapy — breast cancer",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Ambulatory oncology: patient with left breast cancer (lower outer quadrant, female) has implanted port accessed for chemotherapy administration. Code the port access/infusion CPT, breast cancer, and sequencing. Include note on coding the device access vs infusion." },

  { "title": "Bone marrow biopsy — staging Hodgkin lymphoma",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Patient with newly diagnosed classical Hodgkin lymphoma undergoes bone marrow biopsy in ambulatory hematology for staging. Code the biopsy CPT, Hodgkin lymphoma ICD-10-CM with type, and staging encounter coding rationale per Chapter 2 guidelines." },

  { "title": "Zoledronic acid infusion — bone metastasis pain",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Patient with breast cancer with bone metastasis receives IV zoledronic acid (bisphosphonate) infusion in ambulatory oncology for bone metastasis management and pain. Code IV infusion CPT, secondary malignant neoplasm of bone, primary breast cancer, bone pain, and sequencing with rationale." },

  { "title": "Chemotherapy — bladder cancer, intravesical BCG",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Patient with non-muscle invasive bladder cancer (transitional cell, bladder wall) receives intravesical BCG instillation in ambulatory urology/oncology. Code the instillation CPT, bladder cancer ICD-10-CM with site, and sequencing with rationale. Include note on intravesical vs IV chemotherapy coding." },

  { "title": "Palliative chemotherapy — metastatic NSCLC, hospice not elected",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Patient with metastatic non-small cell lung cancer (bilateral lung involvement, brain metastasis) receives palliative chemotherapy in ambulatory oncology. Patient not on hospice. Code chemo administration, primary lung cancer, metastatic sites, and palliative care encounter with sequencing and Chapter 2 rationale." },

  { "title": "Supportive care visit — cancer patient, nausea and dehydration",
    "tags": ["dx"], "group": "HemOnc",
    "query": "Oncology patient with colon cancer on active chemotherapy presents to ambulatory oncology for supportive IV hydration and antiemetics for chemotherapy-induced nausea and vomiting with mild dehydration. Code the IV hydration CPT, nausea/vomiting due to antineoplastic chemo, dehydration, colon cancer, and sequencing with full rationale." },

  { "title": "Tumor marker follow-up visit — colon cancer surveillance",
    "tags": ["dx"], "group": "HemOnc",
    "query": "Patient with history of sigmoid colon cancer, surgically resected, no current evidence of disease, presents to oncology for surveillance visit with CEA tumor marker check. Code the encounter, personal history of colon cancer, and surveillance coding rationale per Chapter 2 guidelines." },

  { "title": "Second opinion consultation — newly diagnosed lung cancer",
    "tags": ["dx"], "group": "HemOnc",
    "query": "Patient with newly diagnosed right upper lobe lung mass (biopsy confirmed adenocarcinoma, stage IIA) presents to oncology for second opinion consultation and treatment planning. Code the encounter type, lung cancer ICD-10-CM, and staging with rationale for new vs established patient and consultation coding." },

  { "title": "Chemotherapy — cervical cancer, concurrent chemoradiation",
    "tags": ["dx","cpt"], "group": "HemOnc",
    "query": "Patient with stage IIB cervical cancer (squamous cell) receives weekly cisplatin IV chemotherapy concurrent with radiation therapy in ambulatory oncology. Code chemo administration CPT, cervical cancer ICD-10-CM, and sequencing. Include note on coding concurrent chemoradiation vs standalone chemo." },

]

# ── DB setup ──────────────────────────────────────────────────────────────────
def init_db():
    con = sqlite3.connect(DB_PATH)
    con.execute("""
        CREATE TABLE IF NOT EXISTS scenarios (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            title    TEXT NOT NULL,
            query    TEXT NOT NULL,
            response TEXT NOT NULL,
            codes    TEXT,
            tags     TEXT,
            flagged  INTEGER DEFAULT 0,
            correct  TEXT,
            created  TEXT DEFAULT (datetime('now'))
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
For each code provide:
- **CODE** — Full official description
  - Rationale: [why this code, guideline citation if applicable]

### CPT Procedure Codes  
For each code provide:
- **CODE** — Full official description
  - Rationale: [why this code, any modifiers needed]

## Sequencing
[Principal diagnosis first, then secondary diagnoses in order, with explanation of sequencing rules applied]

## Guideline Notes
[Key coding guidelines, common errors to avoid, documentation requirements]

---
## Quick Reference
| Code | Description | Type |
|------|-------------|------|
[table of all codes]

Be precise. Use FY2026 ICD-10-CM codes only. Flag any codes that changed in FY2026."""


def generate_scenario(scenario: dict, index: int, total: int) -> str:
    print(f"\n  [{index}/{total}] {scenario['title']}")
    print(f"         Group: {scenario['group']}")

    response = client.messages.create(
        model="claude-sonnet-4-20250514",
        max_tokens=1500,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": scenario["query"]}]
    )
    return response.content[0].text


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    init_db()

    total    = len(SCENARIOS)
    skipped  = 0
    saved    = 0
    failed   = 0

    groups   = {}
    for s in SCENARIOS:
        groups.setdefault(s["group"], 0)
        groups[s["group"]] += 1

    print(f"\n{'='*60}")
    print(f"  MedCode AI — Ambulatory Surgery Scenario Generator")
    print(f"{'='*60}")
    print(f"  Total scenarios : {total}")
    for g, count in groups.items():
        print(f"    {g:<20} {count}")
    print(f"  Output          : {DB_PATH}")
    print(f"{'='*60}\n")

    for i, scenario in enumerate(SCENARIOS, 1):
        title = scenario["title"]

        if already_exists(title):
            print(f"  [{i}/{total}] SKIP (already exists): {title[:55]}")
            skipped += 1
            continue

        try:
            response = generate_scenario(scenario, i, total)
            save_scenario(title, scenario["query"], response, scenario["tags"])
            saved += 1
            print(f"         ✅ Saved")

            # Brief pause to avoid rate limiting
            if i < total:
                time.sleep(1.5)

        except anthropic.RateLimitError:
            print(f"         ⚠️  Rate limited — waiting 30s...")
            time.sleep(30)
            try:
                response = generate_scenario(scenario, i, total)
                save_scenario(title, scenario["query"], response, scenario["tags"])
                saved += 1
                print(f"         ✅ Saved (after retry)")
            except Exception as e:
                print(f"         ❌ Failed after retry: {e}")
                failed += 1

        except Exception as e:
            print(f"         ❌ Error: {e}")
            failed += 1

    print(f"\n{'='*60}")
    print(f"  Done!")
    print(f"  Saved   : {saved}")
    print(f"  Skipped : {skipped} (already existed)")
    print(f"  Failed  : {failed}")
    print(f"\n  Restart the app to see scenarios in the sidebar:")
    print(f"  sudo systemctl restart icd10")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    main()
