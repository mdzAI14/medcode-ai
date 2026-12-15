"""
tests/test_settings.py — tests for the Settings page: app_settings.py,
settings_screen.py, templates/settings.html, the values the main page opens
on, and the open case kept for the tab (templates/index.html, read as text
and drawn without app.py).

They run on the invented stand-in for medcode-eval that
tests/test_pipeline_screen.py builds. Every file is written under pytest's
temporary folder. No app.py import, no database, no network, no model.
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import flask
import pytest

import pipeline_run as pr
import pipeline_screen as ps
import test_pipeline_screen as base

try:
    import app_settings as st
    import settings_screen
except ImportError:      # without the Settings page every test below fails, each on its own
    st = settings_screen = None

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULTS = {"format": "full", "role": "outpatient", "model": "opus", "effort": "high"}
MINE = {"format": "quick", "role": "inpatient", "model": "fable", "effort": "medium"}


def full_app():
    """The two screens with a main page, as app.py puts them together."""
    app = flask.Flask(__name__, template_folder=os.path.join(BASE_DIR, "templates"))
    app.register_blueprint(ps.bp)
    app.register_blueprint(settings_screen.bp)

    @app.route("/")
    def index():
        return flask.render_template("index.html")

    return app


class Env:
    pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env()
    e.file = tmp_path / "conf" / "settings.json"
    e.runs = tmp_path / "runs"
    e.root = base.build_eval(tmp_path / "eval")
    monkeypatch.setenv(st.FILE_ENV, str(e.file))
    monkeypatch.setenv("MEDCODE_KEYS_FILE", str(tmp_path / "keys.json"))
    monkeypatch.setenv("MEDCODE_PROVIDERS_FILE", str(tmp_path / "providers.json"))
    monkeypatch.setenv(pr.RUNS_DIR_ENV, str(e.runs))
    monkeypatch.setenv(ps.ENV_VAR, e.root)
    monkeypatch.delenv(pr.NOTE_USD_ENV, raising=False)
    monkeypatch.delenv(pr.MONTH_USD_ENV, raising=False)
    path_before = list(sys.path)
    ps.reset()
    base._forget_package()
    e.client = full_app().test_client()
    yield e
    ps.reset()
    base._forget_package()
    sys.path[:] = path_before


def form(**more):
    data = dict(MINE, month_usd="12.5", note_usd="1.25")
    data.update(more)
    return {k: v for k, v in data.items() if v is not None}


def post(env, data, headers=None):
    reply = env.client.post("/settings", data=data, headers=headers or {})
    return reply.status_code, reply.headers.get("Location"), reply.get_data(as_text=True)


def start_of(html):
    found = re.search(r"\nconst START = (.*);\n", html)
    assert found, "no START line"
    return json.loads(found.group(1))


def index_text():
    with open(os.path.join(BASE_DIR, "templates", "index.html"), encoding="utf-8") as f:
        return f.read()


def js_function(page, name):
    found = re.search(r"\n(?:async )?function %s\(.*?\n}\n" % re.escape(name), page, re.S)
    assert found, name
    return found.group(0)


# ── the values and the file ──────────────────────────────────────────────────

def test_without_a_file_every_value_is_the_app_as_it_was(env):
    assert st.load() == (DEFAULTS, "") and st.start_values() == DEFAULTS
    assert not env.file.exists()


def test_the_choices_are_those_of_the_main_page_and_the_pipeline():
    assert st.choices() == {"format": ("full", "quick", "checklist", "denial"),
                            "role": ("outpatient", "inpatient", "auditor"),
                            "model": ("sonnet", "opus", "fable"), "effort": ("high", "medium")}   # no local model ticked
    page = index_text()
    for v in st.FORMATS:
        assert 'id="fmt-%s"' % v in page and "\n  %s: {" % v in page
    for v in st.ROLES:
        assert 'id="role-%s"' % v in page and "\n  %s: {" % v in page
    for v in st.choices()["model"]:
        assert '<option value="%s"' % v in page


def test_the_file_is_beside_the_app_unless_named_and_git_ignores_it(monkeypatch):
    monkeypatch.delenv(st.FILE_ENV, raising=False)
    assert str(st.path()) == os.path.join(BASE_DIR, "settings.json")
    with open(os.path.join(BASE_DIR, ".gitignore"), encoding="utf-8") as f:
        assert "settings.json" in f.read().splitlines()


def test_saved_values_are_the_ones_the_app_opens_on(env):
    assert st.save(st.check(MINE)) == MINE
    assert json.loads(env.file.read_text()) == MINE
    assert sorted(os.listdir(env.file.parent)) == ["settings.json"]          # nothing left beside it
    assert st.load() == (MINE, "") and st.start_values() == MINE


def test_a_file_that_cannot_be_read_gives_the_defaults_and_says_so(env):
    for bad in ("not json", "[1]", '"quick"', "null", ""):
        base._write(str(env.file), bad)
        values, problem = st.load()
        assert values == DEFAULTS and "cannot be read" in problem, bad
        assert st.start_values() == DEFAULTS


def test_a_value_that_cannot_be_taken_falls_back_alone_and_is_named(env):
    base._write(str(env.file), json.dumps(dict(MINE, model="gpt", effort=5, colour="red")))
    values, problem = st.load()
    assert values == dict(MINE, model="opus", effort="high")
    assert "(colour, effort, model)" in problem
    base._write(str(env.file), json.dumps({"format": "quick"}))
    assert st.load() == (dict(DEFAULTS, format="quick"), "")


def test_check_takes_only_values_that_may_be_chosen(env):
    assert st.check(dict(MINE, other="x")) == MINE
    for key, bad in (("format", "Quick"), ("format", None), ("role", "coder"), ("model", "opus "),
                     ("model", "claude-opus-5-5"), ("effort", "max"), ("effort", ["high"]),
                     ("role", "__proto__")):
        with pytest.raises(st.Refused) as caught:
            st.check(dict(MINE, **{key: bad}))
        assert "Choose the" in str(caught.value), (key, bad)
    assert not env.file.exists()


def test_start_values_never_raise(env, monkeypatch):
    def broken():
        raise RuntimeError("no")
    monkeypatch.setattr(st, "choices", broken)
    assert st.start_values() == {}


# ── the page ─────────────────────────────────────────────────────────────────

def test_the_page_shows_the_values_and_saves_nothing(env):
    status, html = base.page(env.client, "/settings")
    assert status == 200 and "<h1>Settings</h1>" in html
    for key, v in DEFAULTS.items():
        assert '<input type="radio" name="%s" value="%s" checked>' % (key, v) in html
    assert html.count(" checked>") == 4
    assert 'name="month_usd" min="0" max="50.00" step="0.01" value="5.00" required>' in html
    assert 'name="note_usd" min="0.75" max="3.00" step="0.01" value="0.75" required>' in html
    assert '<a class="tbtn" href="/pipeline">Pipeline</a>' in html and '<a class="tbtn" href="/">Coding assistant</a>' in html
    assert "not saved" not in html and "The settings are saved." not in html and "cannot be read" not in html
    assert not env.file.exists() and not env.runs.exists()


def test_saving_the_form_saves_every_value(env):
    status, location, _html = post(env, form())
    assert (status, location) == (303, "/settings?saved=1")
    assert json.loads(env.file.read_text()) == MINE
    assert json.loads((env.runs / pr.LIMIT_FILE).read_text()) == {"month_usd": 12.5, "note_usd": 1.25}
    assert pr.caps() == (1.25, 12.5)
    status, html = base.page(env.client, location)
    assert '<span class="tag ok">saved</span> The settings are saved.' in html
    for key, v in MINE.items():
        assert '<input type="radio" name="%s" value="%s" checked>' % (key, v) in html
    assert 'value="12.50" required>' in html and 'value="1.25" required>' in html


def test_one_value_that_cannot_be_taken_means_nothing_is_saved(env):
    for more, why in (({"format": "x"}, "Choose the output format"), ({"role": None}, "Choose the coder role"),
                      ({"model": "gpt"}, "Choose the model"), ({"effort": "max"}, "Choose the effort"),
                      ({"month_usd": "51"}, "from 0 to 50.00"), ({"month_usd": ""}, "from 0 to 50.00"),
                      ({"note_usd": "0.74"}, "from 0.75 to 3.00"), ({"note_usd": "3.01"}, "from 0.75 to 3.00"),
                      ({"note_usd": "1.255"}, "from 0.75 to 3.00"), ({"note_usd": None}, "from 0.75 to 3.00")):
        status, _location, html = post(env, form(**more))
        assert status == 400 and '<span class="tag miss">not saved</span>' in html and why in html, more
        assert not env.file.exists() and not env.runs.exists(), more
    post(env, form())
    saved = (env.file.read_text(), (env.runs / pr.LIMIT_FILE).read_text())
    status, _location, html = post(env, form(format="full", note_usd="9"))
    assert status == 400 and (env.file.read_text(), (env.runs / pr.LIMIT_FILE).read_text()) == saved
    # what was typed comes back: the choice made, and the amount as typed
    assert '<input type="radio" name="format" value="full" checked>' in html and 'value="9" required>' in html


def test_a_form_sent_from_another_sites_page_is_not_saved(env):
    for headers in ({"Sec-Fetch-Site": "cross-site"}, {"Origin": "http://elsewhere.invalid"}, {"Origin": "null"}):
        status, _location, html = post(env, form(), headers=headers)
        assert status == 400 and "did not come from this app" in html, headers
    assert not env.file.exists() and not env.runs.exists()
    assert post(env, form(), headers={"Sec-Fetch-Site": "same-origin", "Origin": "http://localhost"})[0] == 303


def test_saved_files_that_cannot_be_read_are_said_and_saving_puts_them_right(env):
    base._write(str(env.file), "not json")
    base._write(str(env.runs / pr.LIMIT_FILE), "not json")
    _status, html = base.page(env.client, "/settings")
    assert html.count('<span class="tag warn">cannot be read</span>') == 2
    assert "The saved limits cannot be read" in html and 'name="month_usd" min="0" max="50.00" step="0.01" value="" required>' in html
    assert post(env, form())[0] == 303
    _status, html = base.page(env.client, "/settings")
    assert "cannot be read" not in html and pr.caps() == (1.25, 12.5)


def test_the_monthly_limit_is_one_value_for_both_pages(env):
    post(env, form())
    env.client.post("/pipeline/limit", data={"month_usd": "20"})
    assert pr.caps() == (1.25, 20.0)                     # the note's limit is kept
    assert 'value="20.00" required>' in base.page(env.client, "/settings")[1]
    assert 'value="20.00" required>' in base.page(env.client, "/pipeline")[1]


# ── every page of the app ────────────────────────────────────────────────────

def test_the_main_page_opens_on_the_saved_values(env):
    _status, html = base.page(env.client, "/")
    assert start_of(html) == DEFAULTS
    post(env, form())
    _status, html = base.page(env.client, "/")
    assert start_of(html) == MINE
    assert ('<a class="tbtn" href="/settings" style="text-decoration:none" title="The values the app opens on">'
            '⚙ Settings</a>') in html


def test_without_the_settings_page_the_main_page_keeps_its_own_values(env):
    app = ps.create_app()
    with app.test_request_context("/"):
        html = flask.render_template("index.html")
    assert start_of(html) == {} and "⚙ Settings</a>" not in html
    assert "let currentModel  = 'opus';" in html and "let currentFormat = 'full';" in html


def test_the_pipeline_page_links_to_the_settings_and_starts_on_the_saved_effort(env):
    _status, html = base.page(env.client, "/pipeline")
    assert '<a class="tbtn" href="/settings">⚙ Settings</a>' in html
    assert '<input type="radio" name="effort" value="high" checked> high</label>' in html
    post(env, form())
    _status, html = base.page(env.client, "/pipeline")
    assert '<input type="radio" name="effort" value="medium" checked> medium' in html
    reply = env.client.post("/pipeline/run", data={"note": "too short", "effort": "high"})
    assert '<input type="radio" name="effort" value="high" checked> high</label>' in reply.get_data(as_text=True)
    alone = ps.create_app().test_client()
    assert "⚙ Settings" not in base.page(alone, "/pipeline")[1]


def test_app_py_registers_the_settings_page():
    with open(os.path.join(BASE_DIR, "app.py"), encoding="utf-8") as f:
        text = f.read()
    assert text.count("from settings_screen import bp as settings_bp\n") == 1
    assert text.count("app.register_blueprint(settings_bp)\n") == 1
    assert text.index("app = Flask(__name__)") < text.index("app.register_blueprint(settings_bp)")
    rules = sorted((r.rule, r.endpoint, sorted(r.methods - {"HEAD", "OPTIONS"}))
                   for r in full_app().url_map.iter_rules() if r.endpoint.startswith("settings_screen."))
    assert rules == [("/settings", "settings_screen.settings_page", ["GET"]),
                     ("/settings", "settings_screen.settings_save", ["POST"]),
                     ("/settings/key", "settings_screen.settings_back", ["GET"]),
                     ("/settings/key", "settings_screen.settings_key", ["POST"]),
                     ("/settings/local", "settings_screen.settings_back", ["GET"]),
                     ("/settings/local", "settings_screen.settings_local", ["POST"])]


# ── the main page: the values it opens on, and the open case kept ────────────

def test_the_main_page_takes_the_saved_values_when_no_case_is_kept():
    page = index_text()
    assert page.count("const START = {{ (medcode_start or {}) | tojson }};") == 1
    assert page.count("document.addEventListener('DOMContentLoaded', () => { if (!restoreCase()) openOn(START); });") == 1
    opening = js_function(page, "openOn")
    assert "Object.prototype.hasOwnProperty.call(o, k)" in opening and "flashBtn" not in opening
    assert "if (typeof v.model === 'string') setModel(v.model);" in opening


def test_every_message_has_its_own_id():
    page = index_text()
    assert page.count("const msgId = 'msg-' + Date.now() + '-' + (++msgSeq);") == 1
    assert "'msg-' + Date.now();" not in page


def test_everything_the_conversation_shows_is_recorded():
    page = index_text()
    assert "record({ t: 'msg', role, text });" in js_function(page, "appendMsg")
    assert "div.dataset.log      = record({ t: 'ai', a: Array.prototype.slice.call(arguments) });" in js_function(page, "appendAIMsg")
    assert "record({ t: 'banner', codes });" in js_function(page, "renderFinalizedBanner")
    assert "record({ t: 'line', html, color });" in js_function(page, "appendLine")
    assert "record({ t: 'pl', ai: Number(box.closest('.msg')?.dataset.log), html: data.html });" in js_function(page, "runPipelineNote")
    assert "appendLine(" in js_function(page, "saveCase") and "appendLine(" in js_function(page, "discardCase")
    assert page.count("record({") == 5


def test_the_case_is_kept_for_the_tab_and_dropped_at_new_case():
    page = index_text()
    keep = js_function(page, "keepCase")
    assert "sessionStorage.setItem(CASE_KEY" in keep and "localStorage" not in keep
    assert "if (!caseLog.length) { sessionStorage.removeItem(CASE_KEY); return; }" in keep
    assert page.count("window.addEventListener('pagehide', keepCase);") == 1
    assert page.count("function newCase() { forgetCase(); history = [];") == 1
    load = js_function(page, "loadCase")
    assert load.index("msgs.innerHTML = '';") < load.index("forgetCase();") < load.index("conversation.forEach")
    assert load.rstrip().endswith("keepCase();\n}")
    assert js_function(page, "sendQuery").rstrip().endswith("keepCase();\n}")
    assert "localStorage.setItem(CASE_KEY" not in page and page.count("CASE_KEY") == 5


def test_the_kept_case_is_drawn_again_without_being_recorded_twice():
    page = index_text()
    rec = js_function(page, "record")
    assert rec.index("if (replayAt >= 0) return replayAt;") < rec.index("caseLog.push(entry);")
    restore = js_function(page, "restoreCase")
    for line in ("if (e.t === 'msg') appendMsg(e.role, e.text);",
                 "else if (e.t === 'ai' && Array.isArray(e.a)) ids[i] = appendAIMsg(...e.a);",
                 "else if (e.t === 'banner') renderFinalizedBanner(e.codes || []);",
                 "else if (e.t === 'line') appendLine(e.html, e.color);",
                 "else if (e.t === 'pl' && ids[e.ai]) showPipelineResult(ids[e.ai], e.html);"):
        assert line in restore, line
    assert restore.index("replayAt = i;") < restore.index("replayAt = -1;") < restore.index("caseLog = kept.log;")
    assert restore.index("caseLog = kept.log;") < restore.index("document.getElementById('finalize-bar').style.display = kept.finalizeBar")
    assert "openOn({ role: kept.role, format: kept.format, model: kept.model });" in restore


def test_the_box_under_an_answer_comes_into_view_and_sends_the_saved_effort():
    page = index_text()
    box = js_function(page, "togglePipelineBox")
    assert box.count("scrollIntoView({ block: 'nearest', behavior: 'smooth' })") == 2
    assert "at effort ${escHtml(START.effort || 'high')}" in box
    run = js_function(page, "runPipelineNote")
    assert "body: JSON.stringify({ note: note, synthetic: true, effort: START.effort })," in run
    assert run.rstrip().endswith("out.scrollIntoView({ block: 'nearest', behavior: 'smooth' });\n}")
