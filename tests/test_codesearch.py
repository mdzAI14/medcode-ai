"""
tests/test_codesearch.py: codesearch.py (the search by the words of a
question over every title of the order file, and what changed on the day the
code set took effect, from the CDC's addenda file), and that app.py uses both:
the retrieved list, its marks, the prompt's rule, the change notes under an
answer, and the status.

The first tests run on small order and addenda files written in the CDC's
layout in a temporary folder. No app.py import, no database, no network, no
model. More tests run on the real FY2027 files in a medcode-eval checkout and
are skipped unless the environment variable MEDCODE_EVAL_REAL_DIR names one.
"""

import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

try:  # so that before codesearch.py exists each test fails on its own, not the module
    import codesearch
except ImportError:
    codesearch = None
import codeset

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def text_of(*names):
    with open(os.path.join(BASE_DIR, *names), encoding="utf-8") as f:
        return f.read()


def order_line(n, code, billable, title):
    return "%05d %-7s %s %-60s %s" % (n, code, "1" if billable else "0", title[:60], title)


def addenda_line(kind, billable, code, title):
    return "%-13s%s %-7s %-60s %s" % (kind + ":", "1" if billable else "0", code, title[:60], title)


ORDER = [
    ("M67A", False, "Plantar fasciitis"),
    ("M67A0", False, "Plantar fasciitis, foot"),
    ("M67A01", True, "Plantar fasciitis, right foot"),
    ("M67A02", True, "Plantar fasciitis, left foot"),
    ("M67A09", True, "Plantar fasciitis, unspecified foot"),
    ("M722", False, "Plantar fascial fibromatosis"),
    ("M7220", True, "Plantar fascial fibromatosis, unspecified foot"),
    ("M7221", True, "Plantar fascial fibromatosis, right foot"),
    ("M7222", True, "Plantar fascial fibromatosis, left foot"),
    ("M79671", True, "Pain in right foot"),
    ("M79672", True, "Pain in left foot"),
    ("S95102A", True, "Unspecified injury of plantar artery of left foot, initial encounter"),
    ("I4982", True, "Ventricular bigeminy"),
    ("R002", True, "Palpitations"),
    ("L02232", True, "Carbuncle of back [any part, except buttock and flank]"),
    ("E1122", True, "Type 2 diabetes mellitus with diabetic chronic kidney disease"),
]
ADDENDA = [
    ("Add", False, "M67A", "Plantar fasciitis"),
    ("Add", False, "M67A0", "Plantar fasciitis, foot"),
    ("Add", True, "M67A01", "Plantar fasciitis, right foot"),
    ("Add", True, "M67A02", "Plantar fasciitis, left foot"),
    ("Add", True, "M67A09", "Plantar fasciitis, unspecified foot"),
    ("Delete", True, "M722", "Plantar fascial fibromatosis"),
    ("Add", False, "M722", "Plantar fascial fibromatosis"),
    ("Add", True, "M7220", "Plantar fascial fibromatosis, unspecified foot"),
    ("Add", True, "M7221", "Plantar fascial fibromatosis, right foot"),
    ("Add", True, "M7222", "Plantar fascial fibromatosis, left foot"),
    ("Add", True, "I4982", "Ventricular bigeminy"),
    ("Delete", True, "S23420A", "Sprain of sternoclavicular (joint) (ligament), initial encounter"),
    ("Delete", False, "S2342", "Sprain of sternoclavicular joint"),
    ("Revise from", True, "L02232", "Carbuncle of back [any part, except buttock]"),
    ("Revise to", True, "L02232", "Carbuncle of back [any part, except buttock and flank]"),
]

PLANTAR = ("Outpatient visit. 52-year-old woman with three months of sharp heel pain on her first steps in "
           "the morning, tender over the medial calcaneal tubercle of the left heel. Assessment: plantar "
           "fasciitis, left foot. Plan: calf stretching, night splint, follow up in six weeks. "
           "What ICD-10-CM code?")


@pytest.fixture
def files(tmp_path):
    order = "\r\n".join(order_line(i + 1, *r) for i, r in enumerate(ORDER)) + "\r\n"
    addenda = "\r\n".join(addenda_line(*a) for a in ADDENDA) + "\r\n\r\nCodes\r\n    190 additions\r\n"
    op, ap = tmp_path / "order.txt", tmp_path / "addenda.txt"
    op.write_bytes(order.encode())
    ap.write_bytes(addenda.encode())
    sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    codesearch.reset()
    codesearch.load(str(op), str(ap), sha(op), sha(ap))
    yield op, ap
    codesearch.reset()


# ── the two files ────────────────────────────────────────────────────────────

def test_the_codeset_names_the_addenda_file():
    assert codeset.ADDENDA_FILE == "icd10cm-order-addenda-2027.txt"
    assert codeset.ADDENDA_FILE_SHA256 == "d64c57ef4534e4f90336decf27a34ba42979c31cd88f6ea923b5b5edd3da6384"
    assert codeset.PREVIOUS == "FY2026"


def test_the_addenda_are_read_into_kinds_of_change(files):
    kinds, titles = codesearch.load()["changes"]
    assert kinds["M67A02"] == "new" and kinds["M67A0"] == "new header"
    assert kinds["M722"] == "became header" and kinds["S23420A"] == "deleted"
    assert kinds["S2342"] == "deleted header" and kinds["L02232"] == "retitled"
    assert titles["L02232"] == ("Carbuncle of back [any part, except buttock]",
                                "Carbuncle of back [any part, except buttock and flank]")
    assert "M79672" not in kinds and len(kinds) == 13


def test_a_file_that_is_not_the_expected_one_turns_both_off(tmp_path):
    p = tmp_path / "order.txt"
    p.write_text(order_line(1, "I4982", True, "Ventricular bigeminy") + "\n")
    codesearch.reset()
    s = codesearch.load(str(p), str(tmp_path / "absent.txt"), "0" * 64, "0" * 64)
    assert s["titles"] is None and s["changes"] is None
    assert codesearch.word_search("bigeminy") == [] and codesearch.mark("I4982") == ""
    assert codesearch.change_notes(["M72.2"], PLANTAR) == []
    assert codesearch.ready() == {"word_search": False, "changes": 0}
    codesearch.reset()


def test_without_the_files_in_the_app_folder_nothing_breaks(monkeypatch, tmp_path):
    monkeypatch.setattr(codesearch, "DATA_DIR", str(tmp_path))
    codesearch.reset()
    assert codesearch.ready() == {"word_search": False, "changes": 0}
    assert codesearch.word_search(PLANTAR) == []
    codesearch.reset()


# ── the search by words ──────────────────────────────────────────────────────

def test_the_words_of_the_question_find_the_new_code_first(files):
    # (on these few titles "pain" weighs more than among all 98,403; the real files are tested below)
    found = codesearch.word_search("Assessment: plantar fasciitis, left foot.")
    assert found[0] == ("M67A02", True, "Plantar fasciitis, left foot")
    assert {"M67A0", "M67A01", "M67A09"} <= {c for c, _, _ in found[1:6]}
    assert "M67A02" in [c for c, _, _ in codesearch.word_search(PLANTAR)[:3]]
    assert codesearch.word_search("Ventricular bigeminy on the monitor")[0][0] == "I4982"


def test_the_search_skips_codes_already_found_and_keeps_to_k(files):
    found = codesearch.word_search(PLANTAR, k=3, skip={"M67A02", "M67A0"})
    assert len(found) == 3 and "M67A02" not in [c for c, _, _ in found]


def test_words_that_say_nothing_find_nothing(files):
    assert codesearch.word_search("What ICD-10-CM code for this patient visit?") == []
    assert codesearch.words("The patient, a 52-year-old woman, plantar FASCIITIS!") == ["52", "plantar", "fasciitis"]


def test_dotted():
    assert codesearch.dotted("M67A02") == "M67.A02" and codesearch.dotted("m72.2") == "M72.2"
    assert codesearch.dotted("I10") == "I10"


# ── marks and notes ──────────────────────────────────────────────────────────

def test_each_changed_code_carries_its_mark(files):
    assert codesearch.mark("M67A02") == "new on October 1, 2026"
    assert codesearch.mark("M67.A0") == "new header on October 1, 2026"
    assert codesearch.mark("M722") == "billable in FY2026, a header since October 1, 2026"
    assert codesearch.mark("L02232") == "title changed on October 1, 2026"
    assert codesearch.mark("M79672") == "" and codesearch.mark("") == ""


def test_a_code_that_became_a_header_is_noted_with_the_new_codes_of_the_question(files):
    notes = codesearch.change_notes(["M72.2"], PLANTAR)
    assert len(notes) == 1 and notes[0].startswith(
        "M72.2 (Plantar fascial fibromatosis) was billable in FY2026 and has been a header since "
        "October 1, 2026. New codes since then whose titles match this question: "
        "M67.A02 Plantar fasciitis, left foot; ")
    listed = notes[0].split("match this question: ")[1].rstrip(".").split("; ")
    assert len(listed) == 4 and "M67.A01 Plantar fasciitis, right foot" in listed
    assert all(not x.startswith(("M79.", "S95.", "I49.")) for x in listed)  # only new codes
    assert all(x.split()[0] not in ("M67.A", "M67.A0", "M72.2") for x in listed)  # and only billable ones


def test_a_deleted_code_is_noted_and_unchanged_codes_are_not(files):
    notes = codesearch.change_notes(["M67.A02", "M79.672", "S23.420A"], "sprain of the chest wall")
    assert notes == ["S23.420A (Sprain of sternoclavicular (joint) (ligament), initial encounter) was deleted on "
                     "October 1, 2026. No new code of that date matches the words of this question; look the "
                     "condition up."]
    assert codesearch.change_notes([], PLANTAR) == [] and codesearch.change_notes(["M67.A02"], PLANTAR) == []


def test_a_new_code_is_offered_only_for_a_distinctive_shared_word(files, monkeypatch):
    monkeypatch.setattr(codesearch, "RARE_DF", 0)
    assert codesearch.change_notes(["M72.2"], PLANTAR)[0].endswith(
        "No new code of that date matches the words of this question; look the condition up.")


# ── app.py (read as text) ────────────────────────────────────────────────────

def test_app_retrieves_by_meaning_then_by_words_and_marks_each_code():
    src = text_of("app.py")
    assert "import codesearch\n" in src
    ret = src[src.index("def retrieve_codes("):src.index("def _dx_codes(")]
    assert "def retrieve_codes(query: str, n: int = 12, n_words: int = 8) -> str:" in ret
    assert ret.index("col.query(query_texts=[query], n_results=n)") < ret.index(
        "codesearch.word_search(query, k=n_words, skip=seen)")
    line = src[src.index("def _retrieved_line("):src.index("def retrieve_codes(")]
    assert "mark = codesearch.mark(code)" in line and '(f"  ({mark})" if mark else "")' in line


def test_app_tells_the_model_that_the_list_wins_over_its_memory():
    src = text_of("app.py")
    live = src[src.index("def live_answer("):src.index("# ── SQLite")]
    assert "Your own knowledge of ICD-10-CM may be older than {codeset.SHORT}" in live
    assert "the retrieved code \"\n        \"set is right: do not give a code that the list shows as a header only" in live
    assert "give that code.\\n\\n\" + rag_context" in live


def test_app_notes_changed_codes_under_every_answer():
    src = text_of("app.py")
    q = src[src.index("def query():"):src.index("@app.route", src.index("def query():"))]
    hit = q[q.index("if cached_response:"):q.index("# ── 2. Live answer")]
    assert "_with_change_notes(codeset.note_for_cached(saved_code_set),\n" in hit
    live = q[q.index("# ── 2. Live answer"):]
    assert 'result["note"] = _with_change_notes(result.get("note", ""), result["response"], user_message)' in live
    helper = src[src.index("def _with_change_notes("):src.index("def live_answer(")]
    assert "codesearch.change_notes(_dx_codes(response_text), question)" in helper
    assert '" ".join([x for x in [note] + extra if x])' in helper
    st = src[src.index("def status():"):]
    assert '"word_search":  codesearch.ready()["word_search"],' in st
    assert '"code_changes": codesearch.ready()["changes"],' in st


def test_the_readme_says_what_the_model_is_given():
    readme = text_of("README.md")
    assert "**What the model is given, and what is checked after it.**" in readme
    assert "codesearch.py          The search by words over every title; what changed on October 1, 2026" in readme
    assert "`data/code-descriptions/icd10cm-order-addenda-2027.txt`" in readme


# ── on the real FY2027 files of a medcode-eval checkout, when one is named ────

REAL = os.environ.get("MEDCODE_EVAL_REAL_DIR")
needs_real = pytest.mark.skipif(not REAL, reason="MEDCODE_EVAL_REAL_DIR does not name a medcode-eval checkout")


@pytest.fixture
def real():
    d = os.path.join(REAL, "refdata", "icd10cm_fy2027")
    codesearch.reset()
    codesearch.load(os.path.join(d, "icd10cm_order_2027.txt"), os.path.join(d, "icd10cm_order_addenda_2027.txt"))
    yield
    codesearch.reset()


@needs_real
def test_real_files_are_read_whole(real):
    s = codesearch.load()
    assert len(s["titles"].rows) == codeset.CODE_COUNT
    kinds = list(s["changes"][0].values())
    assert {k: kinds.count(k) for k in set(kinds)} == {
        "new": 190, "new header": 48, "became header": 15, "deleted": 15, "deleted header": 6, "retitled": 4}


@needs_real
def test_real_word_search_finds_what_the_meaning_search_missed(real):
    for question, code in ((PLANTAR, "M67A02"), ("Plantar fasciitis, left foot", "M67A02"),
                           ("Ventricular bigeminy seen on the monitor; palpitations for a week.", "I4982"),
                           ("History of Clostridioides difficile infection, treated last year, resolved.", "Z8617")):
        assert codesearch.word_search(question)[0][0] == code, question
    assert codesearch.mark("M67A02") == "new on October 1, 2026"
    assert codesearch.mark("M722") == "billable in FY2026, a header since October 1, 2026"


@needs_real
def test_real_note_for_the_answer_a_model_gave(real):
    notes = codesearch.change_notes(["M72.2"], PLANTAR)
    assert len(notes) == 1 and notes[0].startswith(
        "M72.2 (Plantar fascial fibromatosis) was billable in FY2026 and has been a header since October 1, 2026. "
        "New codes since then whose titles match this question: M67.A02 Plantar fasciitis, left foot;")
    assert "M67.A0 " not in notes[0] and "M67.A " not in notes[0]
