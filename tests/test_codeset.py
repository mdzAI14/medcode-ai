"""
tests/test_codeset.py: the coding assistant's code set (codeset.py), and that
ingest.py, app.py and the pages take it from there: the collection, the order
file and its checks, the words of the pages and prompts, and the note on an
answer served from the cache that was saved under another code set.

No app.py import, no ingest.py import (both load ChromaDB and an embedding
model), no database, no network, no model: app.py, ingest.py and the
templates are read as text, and the main page is drawn by a bare Flask app.

Two more tests run on a real medcode-eval checkout. They are skipped unless
the environment variable MEDCODE_EVAL_REAL_DIR names one.
"""

import glob
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import flask
import pytest

import pipeline_screen as ps

try:  # so that before codeset.py exists each test fails on its own, not the module
    import codeset
except ImportError:
    codeset = None

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def text_of(*names):
    with open(os.path.join(BASE_DIR, *names), encoding="utf-8") as f:
        return f.read()


# ── codeset.py ───────────────────────────────────────────────────────────────

def test_the_code_set_is_fy2027_in_every_name():
    assert codeset.YEAR == "2027"
    assert codeset.SHORT == "FY2027"
    assert codeset.LABEL == "ICD-10-CM FY2027 (October 1, 2026 release)"
    assert codeset.EFFECTIVE == "October 1, 2026"
    assert codeset.COLLECTION == "icd10cm_2027"
    assert codeset.ORDER_FILE == "icd10cm-order-2027.txt"
    assert codeset.ORDER_FILE_SHA256 == "38981fb2c1226e2b92393cef7d921d2293494dd184b5ad039dde08e4b364265f"
    assert (codeset.CODE_COUNT, codeset.BILLABLE_COUNT) == (98403, 74879)
    assert codeset.BEFORE_RECORDED == "FY2026"


def test_what_a_cached_answer_was_saved_under():
    assert codeset.saved_under("FY2027") == "FY2027"
    assert codeset.saved_under("FY2028") == "FY2028"
    for nothing in ("", None, "2027", "fy2027", "FY27", "FY2027 ", 2027, ["FY2027"]):
        assert codeset.saved_under(nothing) == "FY2026", nothing


def test_the_note_on_a_cached_answer():
    assert codeset.note_for_cached("FY2027") == ""
    expected = ("Saved under ICD-10-CM FY2026. The app now uses FY2027, and the codes of this "
                "answer are checked against FY2027.")
    assert codeset.note_for_cached("") == expected
    assert codeset.note_for_cached(None) == expected
    assert codeset.note_for_cached("FY2026") == expected
    assert codeset.note_for_cached("FY2028").startswith("Saved under ICD-10-CM FY2028. ")


# ── ingest.py (read as text) ─────────────────────────────────────────────────

def test_ingest_builds_the_collection_codeset_names_from_its_order_file():
    src = text_of("ingest.py")
    assert "import codeset\n" in src
    assert 'ORDER_FILE = os.path.join(BASE_DIR, "data", "code-descriptions", codeset.ORDER_FILE)' in src
    assert "icd10cm_20" not in src and "order-2026" not in src
    assert src.count("name=codeset.COLLECTION,") == 1
    assert 'metadata={"fiscal_year": codeset.YEAR, "source": "CDC NCHS"},' in src
    # only its own collection is ever deleted
    assert src.count("delete_collection(") == 1 and "client.delete_collection(codeset.COLLECTION)" in src


def test_ingest_refuses_another_file_and_rebuilds_a_collection_that_is_not_whole():
    src = text_of("ingest.py")
    run = src[src.index("def ingest("):]
    sha = run.index("if got != codeset.ORDER_FILE_SHA256:")
    counts = run.index("if len(codes) != codeset.CODE_COUNT or len(billable) != codeset.BILLABLE_COUNT:")
    connect = run.index("client = chromadb.PersistentClient(path=CHROMA_DIR)")
    assert sha < counts < connect
    assert "        if count == codeset.CODE_COUNT and not force:\n" in run
    assert "    if count != codeset.CODE_COUNT:\n" in run
    assert run.count("sys.exit(1)") == 4


# ── app.py (read as text) ────────────────────────────────────────────────────

def test_app_reads_the_collection_codeset_names_and_no_other():
    src = text_of("app.py")
    assert "import codeset\n" in src
    assert "icd10cm_20" not in src
    assert '        if codeset.COLLECTION not in cols:\n' in src
    assert "c.get_collection(codeset.COLLECTION, embedding_function=get_embed_fn())" in src


def test_app_names_the_code_set_in_its_prompts_and_messages():
    src = text_of("app.py")
    assert src.count("FY2026") == 1  # the docstring of cache_lookup, on older saved answers
    assert 'lines = [f"Relevant ICD-10-CM codes retrieved from the {codeset.SHORT} code set:\\n"]' in src
    assert 'f"You have access to the {codeset.SHORT} ICD-10-CM code set via the retrieved codes below. "' in src
    live = src[src.index("def live_answer("):src.index("# ── SQLite")]
    assert "You follow {codeset.SHORT} ICD-10-CM guidelines, CMS rules" in live
    assert "Be precise. Use {codeset.SHORT} ICD-10-CM codes (effective {codeset.EFFECTIVE}) only." in live
    assert "against the {codeset.SHORT} code set — check the code." in src
    assert '"code_set":     codeset.SHORT,' in src[src.index("def status():"):]


def test_app_keeps_the_code_set_with_a_saved_answer_and_notes_an_older_one():
    src = text_of("app.py")
    store = src[src.index("def cache_store("):src.index("def retrieve_codes(")]
    assert '        "code_set":       codeset.SHORT,\n' in store
    look = src[src.index("def cache_lookup("):src.index("def cache_store(")]
    assert 'meta.get("answer_model") or "", meta.get("code_set") or "")' in look
    assert look.count('return None, 0, None, "", ""') == 3
    assert look.count('return None, top_similarity, None, "", ""') == 1
    q = src[src.index("def query():"):src.index("@app.route", src.index("def query():"))]
    assert ("cached_response, similarity, cached_db_id, answer_model, saved_code_set = "
            "cache_lookup(user_message, role, asked)") in q
    hit = q[q.index("if cached_response:"):q.index("# ── 2. Live answer")]
    assert ('"note":           _with_change_notes(codeset.note_for_cached(saved_code_set),\n'
            '                                                 cached_response, user_message),') in hit
    assert "_billability = validate_codeset_billability(cached_response)" in hit


def test_app_gives_every_page_the_code_set():
    src = text_of("app.py")
    assert "@app.context_processor\ndef _code_set_for_every_page():" in src
    assert ('    return {"code_set": codeset.SHORT, "code_set_effective": codeset.EFFECTIVE,\n'
            '            "code_set_count": f"{codeset.CODE_COUNT:,}"}') in src


# ── the pages ────────────────────────────────────────────────────────────────

def test_the_main_page_takes_every_name_of_the_code_set_from_the_app():
    page = text_of("templates", "index.html")
    assert "FY2026" not in page and "98,186" not in page and "October 1, 2025" not in page
    assert page.count("{{ code_set }}") == 10
    assert page.count("{{ code_set_count }}") == 1 and page.count("{{ code_set_effective }}") == 1


def test_the_main_page_draws_with_the_code_set():
    app = flask.Flask(__name__, template_folder=os.path.join(BASE_DIR, "templates"))
    app.register_blueprint(ps.bp)

    @app.context_processor
    def values():
        return {"code_set": codeset.SHORT, "code_set_effective": codeset.EFFECTIVE,
                "code_set_count": f"{codeset.CODE_COUNT:,}"}

    @app.route("/")
    def index():
        return flask.render_template("index.html")
    page = app.test_client().get("/").get_data(as_text=True)
    assert '<span class="logo-sub">ICD-10-CM &amp; CPT · FY2027</span>' in page
    assert "Backed by 98,403 FY2027 ICD-10-CM codes loaded locally." in page
    assert "What new ICD-10-CM codes were added in FY2027 for mental health?" in page
    assert "You follow FY2027 ICD-10-CM guidelines (effective October 1, 2026), CMS rules" in page
    assert "codes from FY2027 DB" in page and "codes retrieved from local FY2027 database" in page
    assert "{{" not in page


def test_the_pipeline_page_says_both_use_the_same_code_set():
    page = text_of("templates", "pipeline.html")
    assert "FY2026" not in page
    assert "The coding assistant on this app's main page uses the same code set." in page


def test_the_readme_names_the_new_collection():
    readme = text_of("README.md")
    assert readme.count("icd10cm_2027") >= 8
    assert "**The code set.** The coding assistant looks codes up in ICD-10-CM FY2027" in readme
    assert "codeset.py             The ICD-10-CM code set: its year, collection, order file and words" in readme
    # the FY2026 collection is named only as history and as the lexicon's source
    assert [l for l in readme.splitlines() if "icd10cm_2026" in l] == [
        "  (`icd10cm_2026`: 98,186 codes, 74,719 billable, 11,125 gaps) in an isolated read-only",
        "  FY2026 collection `icd10cm_2026`, so that collection must be there.",
        "`icd10cm_2026` was left in the store beside the new one, unused by the app. An answer the",
    ]


# ── on a real medcode-eval checkout, when one is named ───────────────────────

REAL = os.environ.get("MEDCODE_EVAL_REAL_DIR")
needs_real = pytest.mark.skipif(not REAL, reason="MEDCODE_EVAL_REAL_DIR does not name a medcode-eval checkout")


@needs_real
def test_real_order_file_is_the_one_codeset_names():
    path = os.path.join(REAL, "refdata", "icd10cm_fy2027", "icd10cm_order_2027.txt")
    with open(path, "rb") as f:
        assert hashlib.sha256(f.read()).hexdigest() == codeset.ORDER_FILE_SHA256
    # parsed the way ingest.py parses it
    rows = [l for l in open(path, encoding="utf-8", errors="replace") if len(l) >= 77 and l[6:13].strip()]
    assert len(rows) == codeset.CODE_COUNT
    assert sum(1 for l in rows if l[14] == "1") == codeset.BILLABLE_COUNT


@needs_real
def test_real_pipeline_runs_are_on_the_same_code_set():
    runs = sorted(glob.glob(os.path.join(REAL, "results", "pipeline", "*", "run.json")))
    assert runs
    for path in runs:
        with open(path, encoding="utf-8") as f:
            assert json.load(f)["code_set"] == codeset.LABEL, path
