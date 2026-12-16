"""
tests/test_codesearch.py: codesearch.py (the search by the words of a
question over every title of the order file, what changed on the day the
code set took effect, from the CDC's addenda file, and the second look at an
answer), and that app.py uses them: the retrieved list, its marks, the
prompt's rule, the second look, the change notes under an answer, and the
status.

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
    ("I493", True, "Ventricular premature depolarization"),
    ("I498", False, "Other specified cardiac arrhythmias"),
    ("I4981", True, "Brugada syndrome"),
    ("I4982", True, "Ventricular bigeminy"),
    ("I4989", True, "Other specified cardiac arrhythmias not elsewhere classified"),
    ("J34830", True, "Odontogenic sinusitis, maxillary sinus"),
    ("R002", True, "Palpitations"),
    ("L02232", True, "Carbuncle of back [any part, except buttock and flank]"),
    ("E1122", True, "Type 2 diabetes mellitus with diabetic chronic kidney disease"),
    ("QA1", False, "Genetic disorders associated with neoplasms, not elsewhere classified"),
    ("QA171", True, "Lynch syndrome"),
    ("QA1792", True, "Li Fraumeni syndrome"),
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
    ("Delete", True, "I498", "Other specified cardiac arrhythmias"),
    ("Add", False, "I498", "Other specified cardiac arrhythmias"),
    ("Add", True, "I4981", "Brugada syndrome"),
    ("Add", True, "I4982", "Ventricular bigeminy"),
    ("Add", True, "I4989", "Other specified cardiac arrhythmias not elsewhere classified"),
    ("Add", True, "J34830", "Odontogenic sinusitis, maxillary sinus"),
    ("Delete", True, "S23420A", "Sprain of sternoclavicular (joint) (ligament), initial encounter"),
    ("Delete", False, "S2342", "Sprain of sternoclavicular joint"),
    ("Revise from", True, "L02232", "Carbuncle of back [any part, except buttock]"),
    ("Revise to", True, "L02232", "Carbuncle of back [any part, except buttock and flank]"),
    ("Add", False, "QA1", "Genetic disorders associated with neoplasms, not elsewhere classified"),
    ("Add", True, "QA171", "Lynch syndrome"),
    ("Add", True, "QA1792", "Li Fraumeni syndrome"),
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
    assert "M79672" not in kinds and len(kinds) == 20 and kinds["I498"] == "became header"


def test_a_file_that_is_not_the_expected_one_turns_both_off(tmp_path):
    p = tmp_path / "order.txt"
    p.write_text(order_line(1, "I4982", True, "Ventricular bigeminy") + "\n")
    codesearch.reset()
    s = codesearch.load(str(p), str(tmp_path / "absent.txt"), "0" * 64, "0" * 64)
    assert s["titles"] is None and s["changes"] is None
    assert codesearch.word_search("bigeminy") == [] and codesearch.mark("I4982") == ""
    assert codesearch.change_notes(["M72.2"], PLANTAR) == []
    assert codesearch.second_look(["M72.2"], "Plantar fascial fibromatosis", PLANTAR) is None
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


def test_a_code_that_became_a_header_is_noted_with_its_own_codes_and_the_new_codes_of_the_question(files):
    notes = codesearch.change_notes(["M72.2"], PLANTAR)
    assert len(notes) == 1 and notes[0].startswith(
        "M72.2 (Plantar fascial fibromatosis) was billable in FY2026 and has been a header since "
        "October 1, 2026. Its billable codes in FY2027: M72.20 Plantar fascial fibromatosis, unspecified foot; "
        "M72.21 Plantar fascial fibromatosis, right foot; M72.22 Plantar fascial fibromatosis, left foot. "
        "New codes since then whose titles match this question: M67.A02 Plantar fasciitis, left foot; ")
    listed = notes[0].split("match this question: ")[1].rstrip(".").split("; ")
    assert len(listed) == 3 and "M67.A01 Plantar fasciitis, right foot" in listed
    assert all(not x.startswith(("M79.", "S95.", "I49.", "M72.")) for x in listed)  # only new codes, not its own
    assert all(x.split()[0] not in ("M67.A", "M67.A0", "M72.2") for x in listed)  # and only billable ones


def test_a_question_word_alone_brings_no_unrelated_code_into_a_note(files):
    # "sinus" of "coronary sinus rhythm" is in J34.830's title, but in nothing of I49.8's
    notes = codesearch.change_notes(["I49.8"], "ECG: coronary sinus rhythm, rate 58, asymptomatic.")
    assert notes == ["I49.8 (Other specified cardiac arrhythmias) was billable in FY2026 and has been a header "
                     "since October 1, 2026. Its billable codes in FY2027: I49.81 Brugada syndrome; I49.82 "
                     "Ventricular bigeminy; I49.89 Other specified cardiac arrhythmias not elsewhere classified."]


def test_a_deleted_code_is_noted_and_unchanged_codes_are_not(files):
    notes = codesearch.change_notes(["M67.A02", "M79.672", "S23.420A"], "sprain of the chest wall")
    assert notes == ["S23.420A (Sprain of sternoclavicular (joint) (ligament), initial encounter) was deleted on "
                     "October 1, 2026. No new code of that date matches the words of this question; look the "
                     "condition up."]
    assert codesearch.change_notes([], PLANTAR) == [] and codesearch.change_notes(["M67.A02"], PLANTAR) == []


def test_a_new_code_is_offered_only_for_a_distinctive_shared_word(files, monkeypatch):
    monkeypatch.setattr(codesearch, "RARE_DF", 0)
    assert codesearch.change_notes(["M72.2"], PLANTAR)[0].endswith(
        "M72.22 Plantar fascial fibromatosis, left foot.")
    assert codesearch.change_notes(["S23.420A"], "sprain of the right sternoclavicular joint")[0].endswith(
        "No new code of that date matches the words of this question; look the condition up.")


def test_a_header_with_too_many_codes_under_it_lists_none(files, monkeypatch):
    monkeypatch.setattr(codesearch, "MAX_CHILDREN", 2)
    note = codesearch.change_notes(["I49.8"], "coronary sinus rhythm")[0]
    assert "Its billable codes" not in note and note.endswith("look the condition up.")
    look = codesearch.second_look(["I49.8"], "I49.8", "coronary sinus rhythm")
    assert look["offered"] == [] and "Find the FY2027 code for the documented condition." in look["ask"]
    # the words of the answer still bring the code whose whole title they hold
    look = codesearch.second_look(["I49.8"], "Other specified cardiac arrhythmias", "coronary sinus rhythm")
    assert look["offered"] == ["I4989"]


# ── the second look ──────────────────────────────────────────────────────────

ARVC_LIKE = "ECG: coronary sinus rhythm, rate 58, asymptomatic. What ICD-10-CM code?"


def test_a_right_answer_gets_no_second_look(files):
    assert codesearch.second_look(["M67.A02"], "M67.A02 Plantar fasciitis, left foot", PLANTAR) is None
    assert codesearch.second_look(["M79.672"], "Pain in left foot", "Pain in the left foot") is None
    assert codesearch.second_look([], "no code given", PLANTAR) is None


def test_a_header_answer_is_shown_its_own_codes_and_the_new_codes_that_match(files):
    look = codesearch.second_look(["M72.2"], "M72.2 Plantar fascial fibromatosis (plantar fasciitis)", PLANTAR)
    assert look["offered"][:3] == ["M7220", "M7221", "M7222"] and "M67A02" in look["offered"]
    assert "M67A01" not in look["offered"] or look["offered"].index("M67A02") < look["offered"].index("M67A01")
    ask = look["ask"].splitlines()
    assert ask[0] == ("Automatic check of your answer against the FY2027 ICD-10-CM code set (effective "
                      "October 1, 2026). Your own knowledge of ICD-10-CM may be older than FY2027.")
    assert ask[1] == "- M72.2 (Plantar fascial fibromatosis) is a header in FY2027, not a billable code."
    assert ask[2] == "These FY2027 codes may fit what is documented:"
    assert "  M67.A02  Plantar fasciitis, left foot  (new on October 1, 2026)" in ask
    assert ask[-1] == ("Give no header and no code that is not in the code set. Answer again in full, in the "
                       "same format as before, ending with the CODESET block.")


def test_only_billable_codes_under_a_header_are_offered(files):
    look = codesearch.second_look(["M67.A"], "Plantar fasciitis", PLANTAR)
    assert look["offered"][:3] == ["M67A01", "M67A02", "M67A09"] and "M67A0" not in look["offered"]


def test_a_billable_answer_is_shown_a_new_code_its_own_words_name(files):
    look = codesearch.second_look(["I49.3"], "I49.3 Ventricular premature depolarization (ventricular bigeminy)",
                                  "Holter: every other beat a PVC. PVCs in a bigeminal pattern.")
    assert look["offered"] == ["I4982"]
    assert look["ask"].splitlines()[1] == "These FY2027 codes may fit what is documented:"
    assert "  I49.82  Ventricular bigeminy  (new on October 1, 2026)" in look["ask"]
    # one word of the title missing: no second look
    assert codesearch.second_look(["I49.3"], "I49.3 Ventricular premature depolarization", "bigeminal PVCs") is None


def test_filler_words_of_a_title_need_not_be_in_the_answer(files):
    look = codesearch.second_look(["I49.8"], "Other specified cardiac arrhythmias (coronary sinus rhythm)", ARVC_LIKE)
    assert look["offered"] == ["I4981", "I4982", "I4989"]
    assert "J34830" not in look["offered"]


def test_a_new_code_of_the_answer_keeps_its_category_from_the_second_look(files):
    # the answer gave a new code of M67: the other new codes of M67 do not bring a second look
    assert codesearch.second_look(["M67.A01"], "Plantar fasciitis, right foot; left foot not involved",
                                  PLANTAR) is None


def test_a_deleted_or_unknown_code_gets_a_second_look(files):
    look = codesearch.second_look(["S23.420A"], "Sprain of sternoclavicular joint", "sprain, chest")
    assert look["ask"].splitlines()[1] == "- S23.420A is not a code in FY2027: it was deleted on October 1, 2026."
    assert look["offered"] == [] and "Find the FY2027 code for the documented condition." in look["ask"]
    look = codesearch.second_look(["Q99.99"], "nothing", "nothing")
    assert look["ask"].splitlines()[1] == "- Q99.99 is not a code in FY2027."


def test_no_more_than_ten_codes_are_offered(files, monkeypatch):
    monkeypatch.setattr(codesearch, "MAX_OFFERED", 2)
    look = codesearch.second_look(["M72.2"], "Plantar fascial fibromatosis plantar fasciitis", PLANTAR)
    assert look["offered"] == ["M7220", "M7221"]
    assert codesearch.MAX_OFFERED == 2 and codesearch.MAX_CHILDREN == 12


LETTERS = ("FY2027 also has codes with a letter in the second place, in the category QA1, all new on "
           "October 1, 2026: they are real FY2027 codes, so do not set one aside for its form.")


def test_codes_with_a_letter_in_the_second_place_are_named_for_the_model(files):
    assert codesearch.letter_codes_note() == LETTERS


def test_the_letter_codes_are_called_new_only_when_the_addenda_say_so(files, tmp_path):
    op, ap = files
    sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    codesearch.reset()
    codesearch.load(str(op), str(tmp_path / "absent.txt"), sha(op), "0" * 64)
    assert codesearch.letter_codes_note() == (
        "FY2027 also has codes with a letter in the second place, in the category QA1: they are real FY2027 "
        "codes, so do not set one aside for its form.")
    plain = tmp_path / "plain.txt"
    plain.write_bytes(b"".join(l + b"\r\n" for l in op.read_bytes().splitlines() if b" QA" not in l[:14]))
    codesearch.reset()
    codesearch.load(str(plain), str(ap), sha(plain), sha(ap))
    assert codesearch.letter_codes_note() == ""
    codesearch.reset()
    codesearch.load(str(tmp_path / "absent.txt"), str(ap), "0" * 64, sha(ap))
    assert codesearch.letter_codes_note() == ""


def test_a_second_look_that_offers_a_letter_code_vouches_for_it(files):
    look = codesearch.second_look(["Z15.09"], "Z15.09 Genetic susceptibility to other malignant neoplasm "
                                  "(Li-Fraumeni syndrome)", "TP53 germline pathogenic variant; Li-Fraumeni syndrome.")
    assert look["offered"] == ["QA1792"]
    ask = look["ask"].splitlines()
    assert "  QA1.792  Li Fraumeni syndrome  (new on October 1, 2026)" in ask
    assert ask[-2] == LETTERS and ask[-1].startswith("Give no header")
    look = codesearch.second_look(["I49.3"], "I49.3 Ventricular premature depolarization (ventricular bigeminy)",
                                  "PVCs in a bigeminal pattern.")
    assert LETTERS not in look["ask"]


def test_the_note_of_a_second_look(files):
    assert codesearch.second_look_note(["I42.8"], ["I42.81"], ["I4281", "I4289"]) == (
        "Second look: the first answer gave I42.8; shown FY2027 codes I42.81, I42.89, the model now gives I42.81.")
    assert codesearch.second_look_note(["I49.3"], ["I49.3"], ["I4982"]) == (
        "Second look: shown FY2027 codes I49.82, the model kept I49.3.")
    assert codesearch.second_look_note(["I49.3"], ["I493"], ["I4982"]) == (  # the same code, written without the dot
        "Second look: shown FY2027 codes I49.82, the model kept I49.3.")
    assert codesearch.second_look_note(["S23.420A"], ["S43.61XA"], []) == (
        "Second look: the first answer gave S23.420A; told its code is not billable in FY2027, the model now "
        "gives S43.61XA.")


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
    assert ("give that code.\"\n        + (\" \" + letters if letters else \"\") + \"\\n\\n\" + rag_context") in live
    assert live.index("    letters = codesearch.letter_codes_note()\n") < live.index("    rag_note = (")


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


def test_app_asks_the_model_once_more_when_the_second_look_applies():
    src = text_of("app.py")
    live = src[src.index("def live_answer("):src.index("# ── SQLite")]
    assert ('                 output_fmt: str = "full", second_look=None) -> dict:\n') in live
    assert ('    if second_look is not None:\n'
            '        messages += [{"role": "assistant", "content": second_look["reply"]},\n'
            '                     {"role": "user", "content": second_look["ask"]}]\n') in live
    assert live.index("messages += [") < live.index('    if provider == "local":')
    assert live.count("client.messages.create(") == 1 and src.count("client.messages.create(") == 1
    tail = live[live.index("    result = {"):]
    assert '    if second_look is not None or stop_reason == "max_tokens":\n        return result\n' in tail
    assert 'look = codesearch.second_look(first, reply.split("CODESET:")[0], user_message)' in tail
    assert ('        again = live_answer(user_message, role, model_choice, focus_opts, history, output_fmt,\n'
            '                            second_look={"reply": reply, "ask": look["ask"]})\n') in tail
    assert tail.count("live_answer(") == 1
    assert '    if again is None or not has_parseable_codeset(again["response"]):\n' in tail
    assert 'codesearch.second_look_note(first, final, look["offered"])' in tail
    assert tail.index("except Exception as e:") < tail.index("again = live_answer(") < tail.rindex("except Exception as e:")
    assert tail.rstrip().endswith("return again")


def test_the_readme_says_what_the_model_is_given():
    readme = text_of("README.md")
    assert "**What the model is given, and what is checked after it.**" in readme
    assert "codesearch.py          The search by words over every title; what changed on October 1, 2026" in readme
    assert "`data/code-descriptions/icd10cm-order-addenda-2027.txt`" in readme
    assert "Then the answer gets a second look." in readme
    assert ("FY2027 also has codes\nwith a letter in the second place (the categories `QA0` and `QA1`; Lynch syndrome is\n"
            "`QA1.71`), which a model that knows only older code sets takes for a mistake, so the prompt,\n"
            "and a second look that offers one, say that they are real.") in readme
    assert "showed the right code in all 30, and asked again for none of the 202 right\nones." in readme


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
        "Its billable codes in FY2027: M72.20 Plantar fascial fibromatosis, unspecified foot; M72.21 Plantar "
        "fascial fibromatosis, right foot; M72.22 Plantar fascial fibromatosis, left foot. "
        "New codes since then whose titles match this question: M67.A02 Plantar fasciitis, left foot;")
    assert "M67.A0 " not in notes[0] and "M67.A " not in notes[0]


@needs_real
def test_real_second_look_on_answers_a_model_gave(real):
    # (answer text, question, code the second look must offer), from the Z14 measurement
    cases = [
        ("I42.8 Other cardiomyopathies (arrhythmogenic right ventricular cardiomyopathy/dysplasia [ARVC/ARVD])",
         "Palpitations, epsilon waves on ECG, MRI shows fibrofatty replacement of the RV. ARVC.", ["I42.8"], "I4281"),
        ("I49.3 Ventricular premature depolarization (PVCs in a bigeminal pattern, ventricular bigeminy)",
         "Holter: every other beat a PVC for long stretches. PVCs in a bigeminal pattern.", ["I49.3"], "I4982"),
        ("K76.89 Other specified diseases of liver (intestinal failure-associated liver disease, IFALD)",
         "Child with short bowel on long-term parenteral nutrition, rising bilirubin; IFALD.", ["K76.89"], "K7683"),
        ("T65.891A Toxic effect of other specified substances, accidental (unintentional), initial encounter "
         "(HDI, hexamethylene diisocyanate)", "Auto body painter, acute cough after spraying HDI clear coat; "
         "first visit.", ["T65.891A"], "T59821A"),
        ("T52.8X2A Toxic effect of other organic solvents, intentional self-harm, initial encounter",
         "Deliberately drank turpentine; ED, first visit.", ["T52.8X2A"], "T52892A"),
        ("M86.8X6 Other osteomyelitis, lower leg (Brodie abscess, left distal tibia)",
         "MRI left distal tibia: Brodie abscess.", ["M86.8X6"], "M868X62"),
    ]
    for answer, question, dx, code in cases:
        look = codesearch.second_look(dx, answer, question)
        assert look and code in look["offered"], (dx, code)
    for answer, question, dx in [
        ("I42.00 Dilated cardiomyopathy, unspecified; I42.0 Dilated cardiomyopathy, header only",
         "Echo: dilated LV, EF 25%. Dilated cardiomyopathy.", ["I42.00"]),
        ("S83.231A Complex tear of medial meniscus, current injury, right knee, initial encounter",
         "MRI right knee: complex tear of the medial meniscus.", ["S83.231A", "Y99.0"]),
        ("M72.21 Plantar fascial fibromatosis, right foot (Ledderhose disease)",
         "Firm nodules along the plantar fascia of the right foot. Ledderhose disease.", ["M72.21"])]:
        assert codesearch.second_look(dx, answer, question) is None, dx


@needs_real
def test_real_note_names_no_unrelated_code(real):
    note = codesearch.change_notes(["I49.8"], "ECG: coronary sinus rhythm, rate 58, asymptomatic.")[0]
    assert "J34." not in note and "I49.89 Other specified cardiac arrhythmias not elsewhere classified" in note
    note = codesearch.change_notes(["T52.8X2A"], "Deliberately drank turpentine; ED, first visit.")[0]
    assert "T52.892A Toxic effect of other organic solvents, intentional self-harm, initial encounter" in note


@needs_real
def test_real_letter_codes_and_the_li_fraumeni_answer(real):
    assert codesearch.letter_codes_note() == (
        "FY2027 also has codes with a letter in the second place, in the categories QA0, QA1: they are real "
        "FY2027 codes, so do not set one aside for its form.")
    look = codesearch.second_look(
        ["Z15.09"], "Z15.09 Genetic susceptibility to other malignant neoplasm (TP53 germline pathogenic variant / "
        "Li-Fraumeni syndrome)", "TP53 germline pathogenic variant; Li-Fraumeni syndrome. What ICD-10-CM code?")
    assert look["offered"] == ["QA1792"] and codesearch.letter_codes_note() in look["ask"].splitlines()
