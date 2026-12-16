"""
tests/test_keys.py — tests for the API key on the Settings page (app_keys.py
and its part of settings_screen.py), for "the app answers on this machine
only" (local_only.py), and for how app.py uses both (app.py is read as text).

Every key here is a made-up string. No request leaves the test: the check of
a key gets a stand-in for the network. No app.py import, no database, no
model.
"""

import json
import os
import re
import stat
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import flask
import pytest

import pipeline_run as pr
import pipeline_screen as ps
import test_pipeline_screen as base

try:
    import app_keys as ak
    import local_only as lo
    import settings_screen
except ImportError:      # without the change every test below fails, each on its own
    ak = lo = settings_screen = None

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE_KEY = "made-up-key-for-the-page-0123456789-WXYZ"
ENV_KEY = "made-up-key-of-the-environment-0123-ENVK"


def full_app():
    app = flask.Flask(__name__, template_folder=os.path.join(BASE_DIR, "templates"))
    lo.init(app)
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
    e.keys = tmp_path / "conf" / "keys.json"
    e.root = base.build_eval(tmp_path / "eval")
    monkeypatch.setenv(ak.FILE_ENV, str(e.keys))
    monkeypatch.setenv("MEDCODE_SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setenv("MEDCODE_PROVIDERS_FILE", str(tmp_path / "providers.json"))
    monkeypatch.setenv(pr.RUNS_DIR_ENV, str(tmp_path / "runs"))
    monkeypatch.setenv(ps.ENV_VAR, e.root)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    for name in (lo.HOST_ENV, lo.PORT_ENV, lo.ALLOWED_ENV):
        monkeypatch.delenv(name, raising=False)
    path_before = list(sys.path)
    ps.reset()
    base._forget_package()
    e.client = full_app().test_client()
    yield e
    ps.reset()
    base._forget_package()
    sys.path[:] = path_before


def post_key(env, action, key=None, provider="anthropic", headers=None):
    data = {"provider": provider, "action": action}
    if key is not None:
        data["key"] = key
    reply = env.client.post("/settings/key", data=data, headers=headers or {})
    return reply.status_code, reply.headers.get("Location"), reply.get_data(as_text=True)


def text_of(*names):
    with open(os.path.join(BASE_DIR, *names), encoding="utf-8") as f:
        return f.read()


# ── the key ──────────────────────────────────────────────────────────────────

def test_without_a_saved_key_the_environments_key_is_used(env, monkeypatch):
    assert ak.get("anthropic") == "" and ak.where("anthropic") == ("", "")
    monkeypatch.setenv("ANTHROPIC_API_KEY", " " + ENV_KEY + " ")
    assert ak.get("anthropic") == ENV_KEY and ak.where("anthropic") == ("environment", "ENVK")
    assert not env.keys.exists()


def test_a_saved_key_takes_the_place_of_the_environments_and_is_kept_for_the_user_alone(env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_KEY)
    ak.save("anthropic", "  " + PAGE_KEY + "\n")
    assert ak.get("anthropic") == PAGE_KEY and ak.where("anthropic") == ("page", "WXYZ")
    assert json.loads(env.keys.read_text()) == {"anthropic": PAGE_KEY}
    assert stat.S_IMODE(os.stat(env.keys).st_mode) == 0o600
    assert sorted(os.listdir(env.keys.parent)) == ["keys.json"]
    ak.save("anthropic", PAGE_KEY.replace("WXYZ", "ABCD"))
    assert ak.where("anthropic") == ("page", "ABCD") and stat.S_IMODE(os.stat(env.keys).st_mode) == 0o600
    ak.remove("anthropic")
    assert ak.get("anthropic") == ENV_KEY and json.loads(env.keys.read_text()) == {}
    ak.remove("anthropic")                                  # nothing to remove: no error


def test_something_that_is_not_a_key_is_refused_and_never_repeated(env):
    for bad in ("", "   ", "short", "made up with space inside 0123456789", "x" * 301,
                "made-up-0123456789<script>", "ключ-0123456789-0123456789", None, 5):
        with pytest.raises(ak.Refused) as caught:
            ak.save("anthropic", bad)
        message = str(caught.value)
        assert "Nothing was saved" in message and (not isinstance(bad, str) or not bad.strip() or bad.strip() not in message)
    with pytest.raises(ak.Refused):
        ak.save("openai", PAGE_KEY)
    assert not env.keys.exists()


def test_a_keys_file_that_cannot_be_read_counts_as_none(env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_KEY)
    for bad in ("not json", "[1]", json.dumps({"anthropic": 5}), json.dumps({"anthropic": "short"}),
                json.dumps({"other": PAGE_KEY})):
        base._write(str(env.keys), bad)
        assert ak.get("anthropic") == ENV_KEY and ak.where("anthropic")[0] == "environment", bad
    ak.save("anthropic", PAGE_KEY)                          # saving puts it right
    assert ak.get("anthropic") == PAGE_KEY


def test_the_check_asks_for_the_list_of_models_and_never_says_the_key(env):
    seen = []

    def answer(status):
        def send(url, headers):
            seen.append((url, headers))
            if isinstance(status, Exception):
                raise status
            return status
        return send

    assert ak.check("anthropic", answer(200)) == (False, "There is no Anthropic key to check.") and seen == []
    ak.save("anthropic", PAGE_KEY)
    ok, sentence = ak.check("anthropic", answer(200))
    assert ok and "takes the key" in sentence and "no cost" in sentence
    assert seen == [("https://api.anthropic.com/v1/models?limit=1", {"x-api-key": PAGE_KEY, "anthropic-version": "2023-06-01"})]
    for status, words in ((401, "refused the key (HTTP 401)"), (403, "refused the key (HTTP 403)"),
                          (500, "answered with HTTP 500"), (OSError("no route " + PAGE_KEY), "could not be reached (OSError)")):
        ok, sentence = ak.check("anthropic", answer(status))
        assert not ok and words in sentence and PAGE_KEY not in sentence and "WXYZ" not in sentence, status


def test_the_keys_file_is_beside_the_app_unless_named_and_git_ignores_it(monkeypatch):
    monkeypatch.delenv(ak.FILE_ENV, raising=False)
    assert str(ak.path()) == os.path.join(BASE_DIR, "keys.json")
    lines = text_of(".gitignore").splitlines()
    assert "keys.json" in lines and "keys.json.new" in lines and "settings.json.new" in lines


# ── the key on the Settings page ─────────────────────────────────────────────

def test_the_page_says_where_the_key_comes_from(env, monkeypatch):
    _status, html = base.page(env.client, "/settings")
    assert "<h2>API key</h2>" in html and "No key yet." in html
    assert 'type="password" name="key" autocomplete="off"' in html
    assert 'value="check"' not in html and 'value="remove"' not in html
    monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_KEY)
    _status, html = base.page(env.client, "/settings")
    assert "The key comes from the environment (.env), ending …ENVK." in html
    assert 'value="check"' in html and 'value="remove"' not in html and ENV_KEY not in html


def test_saving_a_key_on_the_page_and_removing_it(env):
    status, location, _html = post_key(env, "save", PAGE_KEY)
    assert (status, location) == (303, "/settings?key=saved") and ak.get("anthropic") == PAGE_KEY
    _status, html = base.page(env.client, location)
    assert "The key is saved." in html and "A key is saved on this page, ending …WXYZ." in html
    assert PAGE_KEY not in html and 'value="remove"' in html
    status, location, _html = post_key(env, "remove")
    assert (status, location) == (303, "/settings?key=removed") and ak.get("anthropic") == ""
    assert "The key saved on this page is removed." in base.page(env.client, location)[1]


def test_a_key_that_is_not_one_is_not_saved_and_not_shown(env):
    typed = "made up not a key 0123456789 SECRETBITS"
    status, _location, html = post_key(env, "save", typed)
    assert status == 400 and '<span class="tag miss">key not saved</span>' in html
    assert "SECRETBITS" not in html and not env.keys.exists()
    status, _location, html = post_key(env, "save")
    assert status == 400 and not env.keys.exists()


def test_the_check_on_the_page(env, monkeypatch):
    ak.save("anthropic", PAGE_KEY)
    monkeypatch.setattr(ak, "_send", lambda url, headers: 401)
    status, _location, html = post_key(env, "check")
    assert status == 200 and '<span class="tag warn">check</span> Anthropic refused the key (HTTP 401).' in html
    monkeypatch.setattr(ak, "_send", lambda url, headers: 200)
    html = post_key(env, "check")[2]
    assert '<span class="tag ok">check</span> Anthropic takes the key' in html and PAGE_KEY not in html


def test_the_key_routes_take_only_this_apps_own_forms(env, monkeypatch):
    for headers in ({"Sec-Fetch-Site": "cross-site"}, {"Origin": "http://elsewhere.invalid"}, {"Origin": "null"}):
        status, _location, html = post_key(env, "save", PAGE_KEY, headers=headers)
        assert status == 400 and "did not come from this app" in html, headers
    for provider, action in (("openai", "save"), ("anthropic", "show"), ("", "")):
        assert post_key(env, action, PAGE_KEY, provider=provider)[0] == 400
    r = env.client.get("/settings/key")       # opened by its address: back to the page
    assert r.status_code == 303 and r.headers["Location"].endswith("/settings")
    assert not env.keys.exists()


def test_no_page_of_the_app_holds_the_key(env, monkeypatch):
    ak.save("anthropic", PAGE_KEY)
    monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_KEY)
    for url in ("/", "/settings", "/pipeline", "/settings?key=saved"):
        html = base.page(env.client, url)[1]
        assert PAGE_KEY not in html and ENV_KEY not in html, url


# ── on this machine only ─────────────────────────────────────────────────────

def test_the_app_listens_on_this_machine_unless_told_otherwise(monkeypatch):
    for name in (lo.HOST_ENV, lo.PORT_ENV):
        monkeypatch.delenv(name, raising=False)
    assert (lo.host(), lo.port()) == ("127.0.0.1", 5000)
    monkeypatch.setenv(lo.HOST_ENV, "0.0.0.0")
    monkeypatch.setenv(lo.PORT_ENV, "5050")
    assert (lo.host(), lo.port()) == ("0.0.0.0", 5050)
    for bad in ("abc", "0", "70000", "-1", " "):
        monkeypatch.setenv(lo.PORT_ENV, bad)
        assert lo.port() == 5000, bad


def test_only_requests_addressed_to_this_machine_are_answered(env, monkeypatch):
    for good in ("localhost", "localhost:5000", "127.0.0.1:5000", "[::1]:5000", "LOCALHOST:5000"):
        assert env.client.get("/settings", headers={"Host": good}).status_code == 200, good
    for bad in ("evil.example:5000", "192.168.1.20:5000", "localhost.evil.example", "127.0.0.1.nip.io:5000", ""):
        reply = env.client.get("/settings", headers={"Host": bad})
        assert reply.status_code == 403 and "only on this machine" in reply.get_data(as_text=True), bad
    status = env.client.post("/settings/key", data={"provider": "anthropic", "action": "save", "key": PAGE_KEY},
                             headers={"Host": "evil.example:5000"}).status_code
    assert status == 403 and not env.keys.exists()
    monkeypatch.setenv(lo.ALLOWED_ENV, " MedBox.LAN , 192.168.1.20 ")
    assert env.client.get("/settings", headers={"Host": "192.168.1.20:5000"}).status_code == 200
    assert env.client.get("/settings", headers={"Host": "medbox.lan"}).status_code == 200
    assert env.client.get("/settings", headers={"Host": "evil.example"}).status_code == 403


def test_the_pipeline_screen_alone_is_on_this_machine_only_too(env):
    alone = ps.create_app().test_client()
    assert alone.get("/pipeline", headers={"Host": "evil.example"}).status_code == 403
    assert alone.get("/pipeline").status_code == 200


# ── app.py ───────────────────────────────────────────────────────────────────

def test_app_py_answers_on_this_machine_only_and_sends_no_cors_header():
    src = text_of("app.py")
    assert "CORS" not in src and "flask_cors" not in src
    assert "flask-cors" not in text_of("requirements.txt")
    assert src.index("app = Flask(__name__)\nlocal_only.init(app)") < src.index("app.register_blueprint(pipeline_bp)")
    assert src.count("app.run(host=local_only.host(), port=local_only.port(), debug=True)") == 1
    assert "0.0.0.0" not in src and src.count("app.run(") == 1


def test_app_py_takes_the_key_from_the_settings_page_for_every_question():
    src = text_of("app.py")
    assert "anthropic.Anthropic()" not in src and src.count("anthropic.Anthropic(api_key=key)") == 1
    assert src.count("    key = app_keys.get(\"anthropic\")\n") == 1
    call = src.index("api_response = client.messages.create(")
    assert src.rindex("client = anthropic_client()", 0, call) > src.rindex("def live_answer(", 0, call)


def test_app_py_says_when_there_is_no_key_before_any_model_call():
    src = text_of("app.py")
    route = src[src.index("def query():"):src.index("@app.route", src.index("def query():"))]
    guard = '    if provider == "anthropic" and not app_keys.get("anthropic"):\n        return jsonify({"error": NO_KEY}), 400\n'
    assert route.count(guard) == 1
    assert route.index("cache_lookup(") < route.index(guard) < route.index("live_answer(")
    assert 'NO_KEY = "No Anthropic API key yet. Add one on the Settings page' in src
    assert '"key":          bool(app_keys.get("anthropic")),' in src


def test_the_main_page_says_when_there_is_no_key():
    page = text_of("templates", "index.html")
    assert page.count("if (data.key === false) txt.textContent += ' · No Anthropic API key yet: add one on ⚙ Settings';") == 1


# ── the pipeline ─────────────────────────────────────────────────────────────

def test_the_pipeline_is_called_with_the_key_saved_on_the_page(env, monkeypatch, tmp_path):
    import test_pipeline_run as tpr
    root = tpr.build(env.root + "-run")
    monkeypatch.setenv(ps.ENV_VAR, root)
    ps.reset()
    base._forget_package()
    monkeypatch.setattr(pr, "_today", lambda: tpr.TODAY)
    base.keep_cache_files_here(monkeypatch, tmp_path / "pycache")
    with pytest.raises(pr.Refused) as caught:
        pr.run_note(tpr.NOTE, True, transport=tpr.good_script())
    assert "no Anthropic API key. Add one on the Settings page." in str(caught.value)
    monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_KEY)
    ak.save("anthropic", PAGE_KEY)
    script = tpr.good_script()
    pr.run_note(tpr.NOTE, True, transport=script)
    assert [c["headers"]["x-api-key"] for c in script.calls] == [PAGE_KEY, PAGE_KEY]
    for folder, _dirs, files in os.walk(os.environ[pr.RUNS_DIR_ENV]):
        for name in files:
            text = open(os.path.join(folder, name), encoding="utf-8").read()
            assert PAGE_KEY not in text and ENV_KEY not in text, name
