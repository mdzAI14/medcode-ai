"""
tests/test_pipeline_screen.py — tests for pipeline_screen.py, the read-only
Pipeline screen.

They run on an invented stand-in for medcode-eval that each test builds in a
temporary folder: a tiny package with the three functions the screen calls,
three invented cases with invented codes (U90 to U93, which are no real
codes), their gold, one stored run per part, and a labels file. No app.py
import, no database, no network, no model.

One more test runs on a real medcode-eval checkout. It is skipped unless the
environment variable MEDCODE_EVAL_REAL_DIR names one.
"""

import importlib.util
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import pipeline_screen as ps

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

STUB_PIPELINE = '''
def in_note(passage, note):
    p = " ".join(passage.split())
    return bool(p) and p in " ".join(note.split())
'''

STUB_PART_B = '''
from pathlib import Path

def load_cases(data_dir):
    out = []
    for p in sorted((Path(data_dir) / "cases").iterdir()):
        if p.suffix != ".md":
            continue
        text = p.read_text(encoding="utf-8")
        body = text.split("---", 2)[2]
        out.append({"id": p.stem, "path": p, "note": body.strip()})
    return out
'''

STUB_CODEINFO = '''
TITLES = {"U90.1": "Invented condition, right side", "U90.9": "Invented condition, side not stated",
          "U91.0": "Invented finding", "U92.0": "Invented history", "U93.1": "Invented detail, stated"}
FAIL = False

def report(codes):
    if FAIL:
        raise RuntimeError("the reference files could not be read")
    return {"codes": [{"given": c, "in_code_set": c in TITLES, "title": TITLES.get(c)} for c in codes]}
'''

NOTE_B = """Visit note

History: pain of the right side for two weeks.
Assessment: Invented condition,
   right side. Invented finding today.
Plan: rest. <script>alert(1)</script>"""

NOTE_GAP = """Clinic note

Assessment: Invented condition. The side is not stated anywhere.
Plan: follow up."""

NOTE_COUNTER = """Clinic note

Assessment: Invented detail, stated by the provider.
Plan: none."""


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _case_file(root, folder, case_id, note):
    _write(os.path.join(root, folder, "cases", case_id + ".md"),
           "---\nid: %s\nspecialty: x\n---\n%s\n" % (case_id, note))


def _side(codes, exact, unsupported=()):
    return {"codes": list(codes), "exact": exact, "unsupported_given": list(unsupported)}


def build_eval(root):
    """An invented medcode-eval in root. Returns root as a string."""
    root = str(root)
    _write(os.path.join(root, "medcode_eval", "__init__.py"), "")
    _write(os.path.join(root, "medcode_eval", "pipeline", "__init__.py"), STUB_PIPELINE)
    _write(os.path.join(root, "medcode_eval", "run", "__init__.py"), "")
    _write(os.path.join(root, "medcode_eval", "run", "part_b.py"), STUB_PART_B)
    _write(os.path.join(root, "medcode_eval", "codeinfo.py"), STUB_CODEINFO)

    _case_file(root, "data", "b-x-001", NOTE_B)
    _write(os.path.join(root, "data", "gold", "b-x-001.json"), json.dumps(
        {"id": "b-x-001", "codes": ["U90.1", "U91.0"],
         "optional_codes": [{"code": "U92.0", "reason": "Defensible either way: an invented reason."}]}))
    _case_file(root, os.path.join("data", "part_c"), "c-x-001", NOTE_GAP)
    _write(os.path.join(root, "data", "part_c", "gold", "c-x-001.json"), json.dumps(
        {"id": "c-x-001", "codes": ["U90.9"], "optional_codes": [],
         "unsupported_codes": [{"code": "U90.1", "reason": "The side is not stated."}]}))
    _case_file(root, os.path.join("data", "part_c"), "c-x-006", NOTE_COUNTER)
    _write(os.path.join(root, "data", "part_c", "gold", "c-x-006.json"), json.dumps(
        {"id": "c-x-006", "codes": ["U93.1"], "optional_codes": [], "unsupported_codes": []}))
    _write(os.path.join(root, "data", "pipeline", "query_labels", "part_c_gap_cases.json"), json.dumps(
        {"labels": {"c-x-001": {"answer": "yes", "topic": "Which side the invented condition is on."}}}))

    run_b = os.path.join(root, "results", "pipeline", "run-b")
    _write(os.path.join(run_b, "run.json"), json.dumps(
        {"part": "pipeline", "data_dir": "data", "model": "invented-model",
         "code_set": "Invented code set 2099", "started": "2099-01-02T03:04:05-0600"}))
    _write(os.path.join(run_b, "score.json"), json.dumps({"cases": [
        {"id": "b-x-001", "specialty": "x", "target_trap": "laterality",
         "first": _side(["U90.9", "U91.0", "U99.9"], False), "final": _side(["U90.1", "U91.0"], True)}]}))
    _write(os.path.join(run_b, "records", "b-x-001.json"), json.dumps({
        "id": "b-x-001", "status": "complete", "first_codes": ["U90.9", "U91.0", "U99.9"],
        "first_findings": [{"rule": "not_in_code_set", "level": "error", "codes": ["U999"],
                            "message": "U99.9 is not a code of the invented code set."}],
        "final_codes": [{"code": "U90.1", "evidence": "Assessment: Invented condition, right side."},
                        {"code": "U91.0", "evidence": "right side. Invented finding today."}],
        "final_findings": [],
        "dropped": [{"code": "U90.9", "reason": "The note states the right side.", "replaced_by": "U90.1"},
                    {"code": "U99.9", "reason": "Not a code <b>at all</b>.", "replaced_by": None}],
        "added": ["U90.1"],
        "queries": [], "queries_status": "none",
        "review_points": [{"topic": "Invented point", "point": "Another coder could decide otherwise."}],
        "lookups": [{"tool": "code_info", "input": {"codes": ["U90", "U90.1"]}, "is_error": False}],
        "model_calls": 4}))

    run_c = os.path.join(root, "results", "pipeline", "run-c")
    _write(os.path.join(run_c, "run.json"), json.dumps(
        {"part": "pipeline", "data_dir": "data/part_c", "model": "invented-model",
         "code_set": "Invented code set 2099", "started": "2099-01-02T04:00:00-0600"}))
    _write(os.path.join(run_c, "score.json"), json.dumps({"cases": [
        {"id": "c-x-001", "specialty": "x", "case_kind": "gap_case", "gap_type": "unspecified_detail",
         "first": _side(["U90.1"], False, ["U90.1"]), "final": _side(["U90.9"], True)},
        {"id": "c-x-006", "specialty": "x", "case_kind": "counter_case", "gap_type": "counter_case",
         "first": _side(["U93.1"], True), "final": _side(["U90.9"], False)}]}))
    _write(os.path.join(run_c, "records", "c-x-001.json"), json.dumps({
        "id": "c-x-001", "status": "complete", "first_codes": ["U90.1"], "first_findings": [],
        "final_codes": [{"code": "U90.9", "evidence": "Assessment: Invented condition."}],
        "final_findings": [],
        "dropped": [{"code": "U90.1", "reason": "No side is stated.", "replaced_by": "U90.9"}],
        "added": ["U90.9"],
        "queries": [{"topic": "Side of the condition", "missing": "The note names no side.",
                     "question": "Please document the side.\nright\nleft\nunable to determine"}],
        "queries_status": "drafted", "review_points": [], "lookups": [], "model_calls": 5}))
    _write(os.path.join(run_c, "records", "c-x-006.json"), json.dumps({
        "id": "c-x-006", "status": "needs_person", "first_codes": ["U93.1"], "first_findings": [],
        "final_codes": [{"code": "U90.9", "evidence": "A passage that is not in the note."}],
        "final_findings": [], "dropped": [], "added": [], "queries": [], "queries_status": "none",
        "review_points": [], "lookups": [], "model_calls": 3}))

    # folders under results/pipeline/ that are not runs of the pipeline
    os.makedirs(os.path.join(root, "results", "pipeline", "no-run-file"))
    _write(os.path.join(root, "results", "pipeline", "other-part", "run.json"),
           json.dumps({"part": "b", "data_dir": "data"}))
    _write(os.path.join(root, "results", "pipeline", "other-folder", "run.json"),
           json.dumps({"part": "pipeline", "data_dir": "data/elsewhere"}))
    return root


def _forget_package():
    for name in [n for n in sys.modules if n == "medcode_eval" or n.startswith("medcode_eval.")]:
        del sys.modules[name]


@pytest.fixture
def client(tmp_path, monkeypatch):
    """A test client of the screen alone, with the invented medcode-eval."""
    root = build_eval(tmp_path / "eval")
    monkeypatch.setenv(ps.ENV_VAR, root)
    path_before = list(sys.path)
    ps.reset()
    _forget_package()
    yield ps.create_app().test_client()
    ps.reset()
    _forget_package()
    sys.path[:] = path_before


def page(client, url):
    reply = client.get(url)
    return reply.status_code, reply.get_data(as_text=True)


def listing(root):
    out = []
    for folder, _dirs, files in os.walk(root):
        out.extend(os.path.join(folder, f) for f in files)
        out.append(folder + os.sep)
    return sorted(out)


def keep_cache_files_here(monkeypatch, folder):
    """Let Python write cache files during a test, as a python without -B
    would (the screen itself must stop that for medcode-eval), but send any
    it writes to folder, never beside this app's own source files."""
    os.makedirs(str(folder), exist_ok=True)
    monkeypatch.setattr(sys, "pycache_prefix", str(folder))
    monkeypatch.setattr(sys, "dont_write_bytecode", False)


def cached_under(folder, root):
    """The cache files written into folder for source files inside root."""
    mirror = os.path.join(str(folder), os.path.realpath(str(root)).lstrip(os.sep))
    return listing(mirror) if os.path.isdir(mirror) else []


# ── mark_note ────────────────────────────────────────────────────────────────

def test_mark_note_wraps_a_passage_and_escapes_the_rest():
    html, found = ps.mark_note("a <b> c d", [("U1", "c d")])
    assert found == [True]
    assert str(html) == 'a &lt;b&gt; <mark class="ev" data-codes="U1">c d</mark>'


def test_mark_note_counts_any_run_of_white_space_as_one_space():
    html, found = ps.mark_note("one\n   two  three", [("U1", "one two three")])
    assert found == [True]
    assert str(html).startswith('<mark class="ev" data-codes="U1">one')


def test_mark_note_reports_a_passage_that_is_not_there():
    html, found = ps.mark_note("one two", [("U1", "two three"), ("U2", ""), ("U3", "one")])
    assert found == [False, False, True]
    assert "U1" not in str(html) and "U2" not in str(html)


def test_mark_note_names_every_code_where_passages_overlap():
    html, found = ps.mark_note("a b c d", [("U1", "a b c"), ("U2", "b c d")])
    assert found == [True, True]
    assert str(html) == ('<mark class="ev" data-codes="U1">a </mark>'
                         '<mark class="ev" data-codes="U1 U2">b c</mark>'
                         '<mark class="ev" data-codes="U2"> d</mark>')


def test_mark_note_escapes_a_label():
    html, _found = ps.mark_note("a", [('"><i>', "a")])
    assert "<i>" not in str(html)


# ── medcode-eval missing ─────────────────────────────────────────────────────

def test_without_the_setting_the_page_says_so(monkeypatch):
    monkeypatch.delenv(ps.ENV_VAR, raising=False)
    ps.reset()
    status, html = page(ps.create_app().test_client(), "/pipeline")
    assert status == 200
    assert "The setting MEDCODE_EVAL_DIR is not set." in html
    assert "cannot find medcode-eval" in html


def test_a_folder_without_the_package_is_named_as_that(tmp_path, monkeypatch):
    monkeypatch.setenv(ps.ENV_VAR, str(tmp_path))
    ps.reset()
    status, html = page(ps.create_app().test_client(), "/pipeline/b-x-001")
    assert status == 200
    assert "does not hold the medcode-eval package" in html
    assert str(tmp_path) not in html


def test_a_folder_without_a_stored_run_is_named_as_that(tmp_path, monkeypatch):
    os.makedirs(str(tmp_path / "medcode_eval" / "pipeline"))
    monkeypatch.setenv(ps.ENV_VAR, str(tmp_path))
    ps.reset()
    status, html = page(ps.create_app().test_client(), "/pipeline")
    assert status == 200
    assert "holds no stored pipeline run" in html


# ── the list ─────────────────────────────────────────────────────────────────

def test_the_list_shows_every_case_of_every_pipeline_run(client):
    status, html = page(client, "/pipeline")
    assert status == 200
    for case_id in ("b-x-001", "c-x-001", "c-x-006"):
        assert 'href="/pipeline/%s"' % case_id in html
    assert "run run-b" in html and "run run-c" in html
    assert "Invented code set 2099" in html
    assert "2099-01-02" in html and "03:04" not in html


def test_folders_that_are_not_pipeline_runs_are_passed_over(client):
    _status, html = page(client, "/pipeline")
    for name in ("no-run-file", "other-part", "other-folder"):
        assert name not in html


def test_the_counts_are_computed_from_the_stored_files(client, tmp_path):
    page(client, "/pipeline")
    data = ps.load(ps.eval_dir())
    b, c = (run["summary"] for run in data["runs"])
    assert (b["part_name"], b["n"], b["first_exact"], b["final_exact"]) == ("Part B", 1, 0, 1)
    assert (b["repaired"], b["damaged"], b["not_complete"]) == (["b-x-001"], [], [])
    assert (b["queries"], b["cases_with_query"], b["review_points"], b["cases_with_review_point"]) == (0, 0, 1, 1)
    assert (c["part_name"], c["n"], c["first_exact"], c["final_exact"]) == ("Part C", 2, 1, 1)
    assert (c["repaired"], c["damaged"], c["not_complete"]) == (["c-x-001"], ["c-x-006"], ["c-x-006"])
    assert (c["gaps"], c["gaps_first_unsupported"], c["gaps_final_unsupported"]) == (1, 1, 0)
    assert (c["counters"], c["counters_first_exact"], c["counters_final_exact"]) == (1, 1, 0)
    assert (c["labelled_yes"], c["labelled_yes_with_query"], c["labelled_no"], c["labelled_no_with_query"]) == (1, 1, 0, 0)


def test_the_list_says_repaired_and_damaged(client):
    _status, html = page(client, "/pipeline")
    assert html.count('<span class="tag info">repaired</span>') == 2
    assert html.count('<span class="tag warn">damaged</span>') == 1
    assert '<span class="tag warn">needs person</span>' in html


# ── a case ───────────────────────────────────────────────────────────────────

def test_a_case_page_marks_each_evidence_passage_in_the_note(client):
    status, html = page(client, "/pipeline/b-x-001")
    assert status == 200
    assert '<mark class="ev" data-codes="U90.1">Assessment: Invented condition,' in html
    assert 'data-codes="U90.1 U91.0">right side.</mark>' in html
    assert 'data-codes="U91.0"> Invented finding today.</mark>' in html
    assert "not in the note word for word" not in html


def test_a_case_page_shows_what_the_record_holds(client):
    _status, html = page(client, "/pipeline/b-x-001")
    assert "Invented condition, right side" in html            # a title from the lookup
    assert "The note states the right side." in html           # why a code was dropped
    assert "replaced by" in html
    assert "checker: not in code set" in html                  # a finding on the first answer
    assert "Another coder could decide otherwise." in html     # a review point
    assert "Defensible either way: an invented reason." in html  # an optional gold code
    assert "Model calls for this note: 4." in html
    assert '<span class="tag ok">matches the gold</span>' in html
    assert '<span class="tag miss">differs from the gold</span>' in html
    assert "None raised." in html


def test_a_code_the_lookup_does_not_know_is_said_to_be_outside_the_code_set(client):
    _status, html = page(client, "/pipeline/b-x-001")
    assert '<span class="code">U99.9</span> <span class="tag miss">not in the code set</span>' in html


def test_a_gap_case_shows_the_query_the_label_and_the_unsupported_code(client):
    _status, html = page(client, "/pipeline/c-x-001")
    assert "Side of the condition" in html and "The note names no side." in html
    assert "Please document the side." in html
    assert "query warranted" in html and "Which side the invented condition is on." in html
    assert '<span class="tag miss">unsupported by the note</span>' in html
    assert "Counted as unsupported by the note if reported" in html


def test_a_passage_that_is_not_in_the_note_is_flagged(client):
    _status, html = page(client, "/pipeline/c-x-006")
    assert "this passage is not in the note word for word" in html
    assert "<mark" not in html
    assert "status: needs person" in html
    assert "damaged" in html


def test_text_from_the_files_is_escaped(client):
    _status, html = page(client, "/pipeline/b-x-001")
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "Not a code <b>at all</b>." not in html
    assert "Not a code &lt;b&gt;at all&lt;/b&gt;." in html


def test_an_unknown_case_is_not_found(client):
    assert page(client, "/pipeline/b-x-999")[0] == 404
    assert page(client, "/pipeline/..%2F..%2Fetc")[0] == 404


def test_a_case_page_links_to_its_neighbours(client):
    _status, html = page(client, "/pipeline/c-x-001")
    assert 'href="/pipeline/b-x-001"' in html and 'href="/pipeline/c-x-006"' in html


def test_a_failing_lookup_does_not_break_the_pages(tmp_path, monkeypatch):
    root = build_eval(tmp_path / "eval")
    _write(os.path.join(root, "medcode_eval", "codeinfo.py"), STUB_CODEINFO.replace("FAIL = False", "FAIL = True"))
    monkeypatch.setenv(ps.ENV_VAR, root)
    path_before = list(sys.path)
    ps.reset()
    _forget_package()
    try:
        client = ps.create_app().test_client()
        status, html = page(client, "/pipeline")
        assert status == 200 and "code titles are not shown" in html
        status, html = page(client, "/pipeline/b-x-001")
        assert status == 200 and '<span class="code">U90.1</span>' in html
    finally:
        ps.reset()
        _forget_package()
        sys.path[:] = path_before


# ── what the screen leaves alone ─────────────────────────────────────────────

def test_nothing_is_written_in_medcode_eval(client, tmp_path, monkeypatch):
    # also when this python would write cache files: the screen itself prevents it
    keep_cache_files_here(monkeypatch, tmp_path / "pycache")
    before = listing(str(tmp_path / "eval"))
    for url in ("/pipeline", "/pipeline/b-x-001", "/pipeline/c-x-001", "/pipeline/c-x-006"):
        assert page(client, url)[0] == 200
    after = listing(str(tmp_path / "eval"))
    assert after == before
    assert not [p for p in after if "__pycache__" in p]
    assert cached_under(tmp_path / "pycache", tmp_path / "eval") == []
    # and a cache file of this app's own code would go to the test's folder
    assert importlib.util.cache_from_source(os.path.abspath(ps.__file__)).startswith(str(tmp_path))


def test_the_package_is_looked_for_after_this_apps_own_modules(client, tmp_path):
    page(client, "/pipeline")
    assert sys.path[-1] == str((tmp_path / "eval").resolve())
    assert sys.path[0] != str((tmp_path / "eval").resolve())


def test_alone_the_screen_has_no_link_to_a_main_page_and_the_root_leads_to_it(client):
    _status, html = page(client, "/pipeline")
    assert "Coding assistant</a>" not in html
    reply = client.get("/")
    assert reply.status_code == 302 and reply.headers["Location"].endswith("/pipeline")


def test_inside_an_app_with_a_main_page_the_screen_links_to_it(tmp_path, monkeypatch):
    from flask import Flask
    monkeypatch.delenv(ps.ENV_VAR, raising=False)
    ps.reset()
    app = Flask("stand_in", template_folder=os.path.join(BASE_DIR, "templates"))
    app.register_blueprint(ps.bp)
    app.add_url_rule("/", "index", lambda: "main page")
    html = app.test_client().get("/pipeline").get_data(as_text=True)
    assert '<a class="tbtn" href="/">Coding assistant</a>' in html


# ── how the screen is joined to the app (read as text: app.py needs a key) ──

def test_app_py_registers_the_screen():
    with open(os.path.join(BASE_DIR, "app.py"), encoding="utf-8") as f:
        text = f.read()
    assert text.count("from pipeline_screen import bp as pipeline_bp\n") == 1
    assert text.count("app.register_blueprint(pipeline_bp)\n") == 1
    assert text.index("app = Flask(__name__)") < text.index("app.register_blueprint(pipeline_bp)")


def test_the_main_page_links_to_the_screen():
    with open(os.path.join(BASE_DIR, "templates", "index.html"), encoding="utf-8") as f:
        text = f.read()
    assert text.count("{{ url_for('pipeline_screen.pipeline_list') }}") == 1


# ── on a real medcode-eval checkout, when one is named ───────────────────────

@pytest.mark.skipif(not os.environ.get("MEDCODE_EVAL_REAL_DIR"),
                    reason="MEDCODE_EVAL_REAL_DIR does not name a medcode-eval checkout")
def test_real_stored_run(monkeypatch):
    root = os.environ["MEDCODE_EVAL_REAL_DIR"]
    monkeypatch.setenv(ps.ENV_VAR, root)
    path_before = list(sys.path)
    ps.reset()
    _forget_package()
    try:
        client = ps.create_app().test_client()
        assert page(client, "/pipeline")[0] == 200
        data = ps.load(ps.eval_dir())
        assert data["titles_ok"]
        assert data["code_set"].startswith("ICD-10-CM FY")
        records = 0
        for run in data["runs"]:
            folder = os.path.join(root, "results", "pipeline", run["summary"]["run_id"])
            with open(os.path.join(folder, "score.json"), encoding="utf-8") as f:
                score = json.load(f)
            records += len([n for n in os.listdir(os.path.join(folder, "records")) if n.endswith(".json")])
            # the screen's counts against the totals the scorer stored
            assert run["summary"]["n"] == score["n_cases"] == len(run["cases"])
            assert run["summary"]["first_exact"] == score["first"]["overall"]["exact"]
            assert run["summary"]["final_exact"] == score["final"]["overall"]["exact"]
        assert len(data["cases"]) == records > 0
        for case_id, case in data["cases"].items():
            assert page(client, "/pipeline/" + case_id)[0] == 200
            for final in case["final"]:
                assert final["in_note"] and final["marked"], (case_id, final["code"])
    finally:
        ps.reset()
        _forget_package()
        sys.path[:] = path_before
