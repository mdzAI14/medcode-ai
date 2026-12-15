"""
tests/test_providers.py — tests for the local model server as a second
provider of the coding assistant: providers.py, its section of the Settings
page, the model picker of the main page, and how app.py and the page use it
(app.py and templates/index.html read as text: app.py needs its databases).

Every request to a server goes to a stand-in given as the transport; no
test sends anything anywhere. Every file is written under pytest's
temporary folder. No model is called.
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
    import providers as pv
    import app_settings as st
    import settings_screen
except ImportError:      # without the change every test below fails, each on its own
    pv = st = settings_screen = None

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
URL = "http://127.0.0.1:11434/v1"
REAL_SEND = pv._send if pv else None     # the env fixture replaces it with a guard


def text_of(*names):
    with open(os.path.join(BASE_DIR, *names), encoding="utf-8") as f:
        return f.read()


def full_app():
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
    e.file = tmp_path / "conf" / "providers.json"
    e.root = base.build_eval(tmp_path / "eval")
    monkeypatch.setenv(pv.FILE_ENV, str(e.file))
    monkeypatch.setenv("MEDCODE_SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setenv("MEDCODE_KEYS_FILE", str(tmp_path / "keys.json"))
    monkeypatch.setenv(pr.RUNS_DIR_ENV, str(tmp_path / "runs"))
    monkeypatch.setenv(ps.ENV_VAR, e.root)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    e.sent = []

    def nothing_leaves(*args, **kwargs):
        raise AssertionError("a test sent a request: %r" % (args,))
    monkeypatch.setattr(pv, "_send", nothing_leaves)
    path_before = list(sys.path)
    ps.reset()
    base._forget_package()
    e.client = full_app().test_client()
    yield e
    ps.reset()
    base._forget_package()
    sys.path[:] = path_before


def server(env, status=200, body=None, models=("qwen3:4b", "qwen3:0.6b", "nomic-embed-text:latest")):
    """A stand-in for the local server: records each request, answers as told."""
    def send(method, url, data, timeout):
        env.sent.append({"method": method, "url": url, "body": data, "timeout": timeout})
        if method == "GET":
            return status, json.dumps({"object": "list", "data": [{"id": m, "object": "model"} for m in models]})
        return status, json.dumps(body) if not isinstance(body, str) else body
    return send


def chat(content, finish="stop", prompt=41, completion=236):
    return {"choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": finish}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}}


# ── the values and the file ──────────────────────────────────────────────────

def test_without_a_file_the_local_server_is_ollama_here_with_nothing_ticked(env):
    assert pv.load() == ({"url": URL, "models": [], "context": 4096}, "")
    assert pv.models() == [] and not env.file.exists()
    assert st.choices()["model"] == ("sonnet", "opus", "fable")


def test_saved_values_come_back_and_the_file_is_plain_json(env):
    pv.save({"url": URL + "/", "models": ["qwen3:4b", "qwen3:4b", "cogito:3b"], "context": "8192"})
    assert pv.load() == ({"url": URL, "models": ["qwen3:4b", "cogito:3b"], "context": 8192}, "")
    assert json.loads(env.file.read_text()) == {"context": 8192, "models": ["qwen3:4b", "cogito:3b"], "url": URL}
    assert not env.file.with_name("providers.json.new").exists()


def test_a_file_that_cannot_be_read_gives_the_defaults_and_says_so(env):
    env.file.parent.mkdir(parents=True)
    env.file.write_text("{not json")
    values, problem = pv.load()
    assert values == pv.defaults() and "cannot be read" in problem
    env.file.write_text(json.dumps({"url": "ftp://x", "models": ["ok:1"], "context": 9}))
    values, problem = pv.load()
    assert values == {"url": URL, "models": ["ok:1"], "context": 4096}
    assert "address" in problem and "context length" in problem and "models" not in problem


def test_the_address_must_be_a_plain_http_address(env):
    for good, plain in ((URL, URL), (URL + "/", URL), (" http://localhost:1234/v1 ", "http://localhost:1234/v1"),
                        ("https://models.example.invalid/v1", "https://models.example.invalid/v1"),
                        ("http://[::1]:11434/v1", "http://[::1]:11434/v1")):
        assert pv.check_url(good) == plain
    for bad in ("", "localhost:11434/v1", "ftp://127.0.0.1/v1", "http://", "http://u:p@127.0.0.1/v1",
                "http://127.0.0.1:11434/v1?x=1", "http://127.0.0.1:11434/v1#a", "http://127.0.0.1:port/v1",
                "http://127.0.0.1 :11434/v1", "http://" + "a" * 200 + "/v1", None, 7):
        with pytest.raises(pv.Refused):
            pv.check_url(bad)


def test_the_context_length_and_the_model_names_are_checked(env):
    assert pv.check_context("4096") == 4096 and pv.check_context(512) == 512 and pv.check_context(1048576) == 1048576
    for bad in ("511", "1048577", "4k", "", "-1", None, True, 4096.0):
        with pytest.raises(pv.Refused):
            pv.check_context(bad)
    assert pv.check_models(["qwen3:4b", "hf.co/user/m:Q4_K_M", "a@b+c-d.e"]) == ["qwen3:4b", "hf.co/user/m:Q4_K_M", "a@b+c-d.e"]
    for bad in (["two words"], ["<b>"], [""], [":x"], "qwen3:4b", [7], ["x" * 129]):
        with pytest.raises(pv.Refused):
            pv.check_models(bad)
    with pytest.raises(pv.Refused):
        pv.check_models(["m%d" % i for i in range(pv.MAX_MODELS + 1)])
    assert len(pv.check_models(["m%d" % i for i in range(pv.MAX_MODELS)])) == pv.MAX_MODELS


def test_which_addresses_are_this_machine(env):
    for here in (URL, "http://localhost:1234/v1", "http://LOCALHOST/v1", "http://[::1]:8080/v1", "http://127.0.0.2/v1"):
        assert pv.on_this_machine(here), here
    for there in ("http://192.168.1.20:11434/v1", "https://models.example.invalid/v1", "http://localhost.example.invalid/v1"):
        assert not pv.on_this_machine(there), there


# ── the server's list of models ──────────────────────────────────────────────

def test_the_list_of_models_is_read_from_the_server_and_costs_one_get(env):
    ok, names = pv.list_models(URL, transport=server(env))
    assert ok and names == ["qwen3:4b", "qwen3:0.6b", "nomic-embed-text:latest"]
    assert env.sent == [{"method": "GET", "url": URL + "/models", "body": None, "timeout": pv.LIST_TIMEOUT}]


def test_a_server_that_does_not_answer_well_gets_one_plain_sentence(env):
    def down(*a):
        raise ConnectionRefusedError("[Errno 111] Connection refused")
    assert pv.list_models(URL, transport=down) == (
        False, "The server at %s could not be reached (ConnectionRefusedError). Is it running?" % URL)
    ok, why = pv.list_models(URL, transport=lambda *a: (404, "404 page not found"))
    assert not ok and why == "The server at %s answered with HTTP 404: 404 page not found" % URL
    ok, why = pv.list_models(URL, transport=lambda *a: (200, "<html>"))
    assert not ok and "did not answer with a list of models" in why
    ok, why = pv.list_models(URL, transport=server(env, models=()))
    assert not ok and "offers no models" in why
    ok, names = pv.list_models(URL, transport=server(env, models=("ok:1", "not a name", "<script>")))
    assert ok and names == ["ok:1"]


# ── a question to a local model ──────────────────────────────────────────────

def test_a_question_is_one_chat_completion_with_the_apps_own_prompt_and_no_key(env):
    pv.save({"url": URL, "models": ["qwen3:4b"], "context": 4096})
    send = server(env, body=chat("<think>\nlet me see\n</think>\n\nThe answer. CODESET:\nDX: J18.9"))
    got = pv.ask("qwen3:4b", "SYSTEM PROMPT", [{"role": "user", "content": "earlier"},
                                               {"role": "assistant", "content": "reply"},
                                               {"role": "user", "content": "the note"}], transport=send)
    assert got == {"text": "The answer. CODESET:\nDX: J18.9", "stop_reason": "end_turn",
                   "usage": {"prompt_tokens": 41, "completion_tokens": 236, "total_tokens": 277}, "note": ""}
    [req] = env.sent
    assert req["method"] == "POST" and req["url"] == URL + "/chat/completions" and req["timeout"] == pv.TIMEOUT == 900
    assert req["body"] == {"model": "qwen3:4b", "stream": False, "max_tokens": 4096, "messages": [
        {"role": "system", "content": "SYSTEM PROMPT"}, {"role": "user", "content": "earlier"},
        {"role": "assistant", "content": "reply"}, {"role": "user", "content": "the note"}]}
    assert not any(k in json.dumps(req).lower() for k in ("api_key", "authorization", "bearer", "x-api-key"))


def test_the_thinking_a_model_writes_into_its_answer_is_taken_out(env):
    assert pv.strip_think("<think>\n\n</think>\n\nOK") == "OK"
    assert pv.strip_think("before <think>a</think> middle <think>b\nc</think> after") == "before  middle  after"
    assert pv.strip_think("<think>cut off in the middle of thinking") == ""
    assert pv.strip_think("An answer that mentions <thinking> is kept") == "An answer that mentions <thinking> is kept"
    assert pv.strip_think("  plain  ") == "plain"


def test_an_answer_cut_off_by_its_limit_says_so(env):
    got = pv.ask("qwen3:4b", "s", [], transport=server(env, body=chat("partial", finish="length")))
    assert got["text"] == "partial" and got["stop_reason"] == "max_tokens"
    got = pv.ask("qwen3:4b", "s", [], transport=server(env, body=chat("<think>still thinking", finish="length")))
    assert got["text"] == pv.NO_TEXT["max_tokens"] and got["stop_reason"] == "max_tokens"
    got = pv.ask("qwen3:4b", "s", [], transport=server(env, body=chat("<think>x</think>", finish="stop")))
    assert got["text"] == "The local model returned no answer (finish reason: stop)."


def test_a_full_context_is_said_on_the_answer(env):
    # As seen on Ollama: a question longer than the context comes back with
    # prompt_tokens equal to the context length, and no word of the cut.
    got = pv.ask("qwen3:4b", "s", [], transport=server(env, body=chat("OK", prompt=4096, completion=6)))
    assert got["note"] == pv.CUT.format(context=4096, used=4102)
    assert "4,096 tokens" in got["note"] and "4,102 tokens" in got["note"] and "README" in got["note"]
    got = pv.ask("qwen3:4b", "s", [], transport=server(env, body=chat("OK", prompt=3000, completion=1096)))
    assert got["note"] != ""
    got = pv.ask("qwen3:4b", "s", [], transport=server(env, body=chat("OK", prompt=3000, completion=1095)))
    assert got["note"] == ""
    pv.save({"url": URL, "models": [], "context": 8192})
    got = pv.ask("qwen3:4b", "s", [], transport=server(env, body=chat("OK", prompt=4096, completion=6)))
    assert got["note"] == ""
    body = chat("OK"); del body["usage"]
    assert pv.ask("qwen3:4b", "s", [], transport=server(env, body=body))["note"] == ""


def test_a_server_that_fails_gets_one_plain_sentence_and_nothing_else(env):
    def down(*a):
        raise TimeoutError("timed out")
    with pytest.raises(pv.Failed, match=r"^The local model server at http://127\.0\.0\.1:11434/v1 could not be reached \(TimeoutError\)\. Is it running\?$"):
        pv.ask("qwen3:4b", "s", [], transport=down)

    def refused(*a):
        raise ConnectionRefusedError("[Errno 111] Connection refused")
    with pytest.raises(pv.Failed, match=r"could not be reached \(ConnectionRefusedError\)\. Is it running\?$"):
        pv.ask("qwen3:4b", "s", [], transport=refused)
    with pytest.raises(pv.Failed, match=r"answered with HTTP 404: model 'nope' not found$"):
        pv.ask("nope", "s", [], transport=server(env, 404, {"error": {"message": "model 'nope' not found"}}))
    with pytest.raises(pv.Failed, match=r"answered with HTTP 500: " + "x" * 200 + "$"):
        pv.ask("m", "s", [], transport=server(env, 500, {"error": "x" * 300}))
    for broken in ("<html>", {"choices": []}, {"choices": [{"text": "old style"}]}, {"x": 1}):
        with pytest.raises(pv.Failed, match="gave an answer this app cannot read"):
            pv.ask("m", "s", [], transport=server(env, body=broken))


def test_this_machine_is_asked_directly_never_through_a_proxy(env, monkeypatch):
    seen = []

    class Opener:
        def __init__(self, handlers):
            self.handlers = handlers

        def open(self, req, timeout):
            seen.append((req.full_url, [type(h).__name__ for h in self.handlers],
                         [getattr(h, "proxies", None) for h in self.handlers]))
            raise ConnectionRefusedError()
    monkeypatch.setattr(pv.urllib.request, "build_opener", lambda *h: Opener(h))
    for url in (URL, "https://models.example.invalid/v1"):
        with pytest.raises(ConnectionRefusedError):
            REAL_SEND("GET", url + "/models", None, 5)
    assert seen == [(URL + "/models", ["ProxyHandler"], [{}]), ("https://models.example.invalid/v1/models", [], [])]


# ── answers kept in the cache ────────────────────────────────────────────────

def test_a_saved_answer_of_a_local_model_is_served_only_to_that_model(env):
    may = pv.may_serve_cached
    assert may("local:qwen3:4b", "local:qwen3:4b")
    for asked in ("claude-opus-5-5", "claude-fable-5-2", "local:qwen3:0.6b", None):
        assert not may("local:qwen3:4b", asked), asked
    for answer in ("claude-opus-5-5", "claude-opus-4-5", "", None):
        for asked in ("claude-opus-5-5", "local:qwen3:4b"):
            assert may(answer, asked), (answer, asked)


def test_the_answering_model_is_named_and_checked(env):
    assert pv.label("local:qwen3:4b") == "qwen3:4b (local server)"
    assert pv.label("claude-opus-5-5") == "claude-opus-5-5"
    assert pv.label("") == pv.label(None) == "model not recorded"
    assert pv.choice("qwen3:4b") == "local:qwen3:4b"
    for good in ("claude-opus-5-5", "local:qwen3:4b", "local:hf.co/a/b:Q4"):
        assert pv.clean_answer_model(good) == good
    for bad in ("", "local:", "<b>", "two words", None, 7, "local:<x>"):
        assert pv.clean_answer_model(bad) == ""


# ── the Settings page ────────────────────────────────────────────────────────

def local_post(env, data, headers=None):
    r = env.client.post("/settings/local", data=data, headers=headers or {})
    return r.status_code, r.headers.get("Location"), r.get_data(as_text=True)


def test_the_settings_page_shows_the_local_server_with_nothing_ticked(env):
    html = env.client.get("/settings").get_data(as_text=True)
    assert "<h2>Local model server</h2>" in html and 'value="%s"' % URL in html
    assert "None yet. Ask the server for its models" in html and 'type="checkbox"' not in html
    assert "This address is on this machine: what you ask a local model stays here." in html
    assert 'name="context" min="512" max="1048576" step="1" value="4096"' in html
    assert "The pipeline always runs on Anthropic." in html
    assert '<button class="go small" type="submit" name="action" value="list" formnovalidate>Ask the server for its models</button>' in html
    assert '<button class="go" type="submit" name="action" value="save">Save the local server</button>' in html
    assert html.index("<h2>API key</h2>") < html.index("<h2>Local model server</h2>") < html.index("<h2>Coding assistant</h2>")


def test_asking_the_server_for_its_models_shows_them_and_saves_nothing(env, monkeypatch):
    monkeypatch.setattr(pv, "_send", server(env))
    status, _loc, html = local_post(env, {"action": "list", "url": URL + "/", "context": "4096"})
    assert status == 200 and not env.file.exists()
    assert "The server at %s offers 3 model(s). Tick the ones the coding assistant may use, then Save." % URL in html
    for name in ("qwen3:4b", "qwen3:0.6b", "nomic-embed-text:latest"):
        assert '<input type="checkbox" name="model" value="%s">' % name in html
    assert env.sent == [{"method": "GET", "url": URL + "/models", "body": None, "timeout": pv.LIST_TIMEOUT}]


def test_ticked_models_are_saved_and_join_the_picker(env, monkeypatch):
    status, loc, _ = local_post(env, {"action": "save", "url": URL, "context": "8192", "model": ["qwen3:4b", "cogito:3b"]})
    assert status == 303 and loc.endswith("/settings?local=saved")
    assert pv.load()[0] == {"url": URL, "models": ["qwen3:4b", "cogito:3b"], "context": 8192}
    html = env.client.get("/settings?local=saved").get_data(as_text=True)
    assert "The settings of the local model server are saved." in html
    assert '<input type="checkbox" name="model" value="qwen3:4b" checked> qwen3:4b</label>' in html
    assert st.choices()["model"] == ("sonnet", "opus", "fable", "local:qwen3:4b", "local:cogito:3b")
    assert '<input type="radio" name="model" value="local:qwen3:4b"> qwen3:4b (local)</label>' in html
    page = env.client.get("/").get_data(as_text=True)
    assert '<option value="local:qwen3:4b">▣ qwen3:4b</option>' in page and '<option value="local:cogito:3b">▣ cogito:3b</option>' in page
    assert "None set up: see ⚙ Settings" not in page and "const LOCAL_HERE = true;" in page
    assert env.sent == []          # saving asks the server nothing


def test_a_ticked_model_the_server_no_longer_offers_is_shown_as_such(env, monkeypatch):
    pv.save({"url": URL, "models": ["gone:1"], "context": 4096})
    monkeypatch.setattr(pv, "_send", server(env, models=("qwen3:4b",)))
    html = local_post(env, {"action": "list", "url": URL, "context": "4096", "model": ["gone:1"]})[2]
    assert '<input type="checkbox" name="model" value="qwen3:4b"> qwen3:4b</label>' in html
    assert '<input type="checkbox" name="model" value="gone:1" checked> gone:1 (not offered by the server now)</label>' in html


def test_a_saved_opening_model_may_be_a_ticked_local_model(env):
    pv.save({"url": URL, "models": ["qwen3:4b"], "context": 4096})
    reply = env.client.post("/settings", data={"format": "full", "role": "outpatient", "model": "local:qwen3:4b",
                                               "effort": "high", "month_usd": "5", "note_usd": "0.75"})
    assert reply.status_code == 303 and st.load()[0]["model"] == "local:qwen3:4b"
    assert '"model": "local:qwen3:4b"' in env.client.get("/").get_data(as_text=True)
    pv.save({"url": URL, "models": [], "context": 4096})       # unticked later: the default again
    values, problem = st.load()
    assert values["model"] == "opus" and "model" in problem


def test_what_the_local_form_refuses(env, monkeypatch):
    for data in ({"action": "save", "url": "localhost:11434", "context": "4096"},
                 {"action": "save", "url": URL, "context": "100"},
                 {"action": "save", "url": URL, "context": "4096", "model": ["two words"]},
                 {"action": "save", "url": URL, "context": "4096", "model": ["m%d" % i for i in range(9)]},
                 {"action": "list", "url": "ftp://x/v1", "context": "4096"},
                 {"action": "delete", "url": URL, "context": "4096"}):
        status, _loc, html = local_post(env, data)
        assert status == 400 and '<span class="tag miss">local server</span>' in html, data
    for headers in ({"Sec-Fetch-Site": "cross-site"}, {"Origin": "http://elsewhere.invalid"}):
        status, _loc, html = local_post(env, {"action": "save", "url": URL, "context": "4096", "model": ["x"]}, headers)
        assert status == 400 and "did not come from this app" in html
    assert not env.file.exists() and env.sent == []


def test_a_server_that_is_down_is_said_on_the_page(env, monkeypatch):
    def down(*a):
        raise ConnectionRefusedError()
    monkeypatch.setattr(pv, "_send", down)
    status, _loc, html = local_post(env, {"action": "list", "url": URL, "context": "4096"})
    assert status == 200 and "could not be reached (ConnectionRefusedError). Is it running?" in html
    assert not env.file.exists()


def test_an_address_elsewhere_is_said_to_send_the_text_there(env):
    pv.save({"url": "http://192.168.1.20:11434/v1", "models": ["m:1"], "context": 4096})
    html = env.client.get("/settings").get_data(as_text=True)
    assert "This address is not this machine: what you ask a local model is sent there." in html
    assert "const LOCAL_HERE = false;" in env.client.get("/").get_data(as_text=True)


def test_the_two_form_addresses_opened_by_their_address_lead_to_the_page(env):
    for path in ("/settings/key", "/settings/local"):
        r = env.client.get(path)
        assert r.status_code == 303 and r.headers["Location"].endswith("/settings"), path


def test_without_the_settings_blueprint_the_main_page_still_draws(env):
    app = flask.Flask(__name__, template_folder=os.path.join(BASE_DIR, "templates"))
    app.register_blueprint(ps.bp)

    @app.route("/")
    def index():
        return flask.render_template("index.html")
    page = app.test_client().get("/").get_data(as_text=True)
    assert "const LOCAL_HERE = false;" in page and "None set up: see ⚙ Settings" in page


# ── app.py (read as text) ────────────────────────────────────────────────────

def test_app_py_routes_each_question_before_the_cache_and_never_falls_back_to_a_paid_model():
    src = text_of("app.py")
    q = src[src.index("def query():"):src.index("@app.route", src.index("def query():"))]
    route = "        provider, model_id, _ = route_model(model_choice, providers.models())\n"
    assert q.count(route) == 1 and q.count("    except NotSetUp as e:\n        return jsonify({\"error\": str(e)}), 400\n") == 1
    assert q.index(route) < q.index("cache_lookup(user_message, role, asked)") < q.index("live_answer(")
    assert '    asked = providers.choice(model_id) if provider == "local" else model_id\n' in q
    assert "    except (providers.Failed, NotSetUp) as e:\n        return jsonify({\"error\": str(e)}), 502\n" in q


def test_app_py_asks_the_local_server_with_the_same_prompt():
    src = text_of("app.py")
    live = src[src.index("def live_answer("):src.index("# ── SQLite")]
    assert live.count("    provider, model_id, max_tokens = route_model(model_choice, providers.models())\n") == 1
    assert live.count("        local = providers.ask(model_id, system_prompt, messages)\n") == 1
    assert live.index('    if provider == "local":') < live.index("client = anthropic_client()")
    assert '"answered_by": answered_by,' in live and '"note":        note,' in live
    assert "providers.label(answered_by)" in live


def test_app_py_keeps_the_answering_model_with_the_cache_and_applies_the_rule():
    src = text_of("app.py")
    look = src[src.index("def cache_lookup("):src.index("def cache_store(")]
    assert 'def cache_lookup(query: str, role: str = "outpatient", asked: str = None):' in look
    assert ('            if servable and not providers.may_serve_cached(meta.get("answer_model"), asked):\n'
            '                servable, reason = False, "local_answer_other_model"\n') in look
    assert look.count('return None, 0, None, ""') == 3 and look.count("return None, top_similarity, None, \"\"") == 1
    store = src[src.index("def cache_store("):src.index("def retrieve_codes(")]
    assert '        metadata["answer_model"] = answer_model\n' in store and "providers.clean_answer_model(answer_model)" in store
    case = src[src.index("def save_case():"):src.index("@app.route", src.index("def save_case():"))]
    assert 'providers.clean_answer_model(last.get("answered_by", ""))' in case
    scen = src[src.index("def save_scenario():"):src.index("@app.route", src.index("def save_scenario():"))]
    assert 'providers.clean_answer_model(data.get("answer_model", ""))' in scen
    assert '"answered_by":    answer_model,' in src and '"local_models": providers.models(),' in src


# ── the main page (read as text) ─────────────────────────────────────────────

def test_the_page_keeps_names_and_shows_the_model_and_the_note_of_each_answer():
    page = text_of("templates", "index.html")
    assert "answered_by: data.answered_by || '', answered_by_label: data.answered_by_label || '', note: data.note || ''," in page
    assert page.count("data.billable_check, data.answered_by || '', data.answered_by_label || '', data.note || '');") == 1
    assert page.count("m.billable_check ?? undefined, m.answered_by ?? '', m.answered_by_label ?? '', m.note ?? '');") == 1
    assert "codeFlags, billableCheck, answeredBy, answeredByLabel, note) {" in page
    assert "answered by ${escHtml(answeredByLabel)}" in page and "🟢 Live${answeredByLabel ? ` · ${escHtml(answeredByLabel)}` : ''}" in page
    assert "${note ? `<div class=\"answer-note\"" in page and "⚠ ${escHtml(note)}" in page
    assert "div.dataset.answeredBy = answeredBy || '';" in page
    assert "answer_model: el ? (el.dataset.answeredBy || '') : ''" in page
    assert "The pipeline always runs on Anthropic (Opus) with this app's Anthropic key, whatever model gave this answer." in page


# ── the repository ───────────────────────────────────────────────────────────

def test_git_ignores_the_local_server_settings():
    lines = text_of(".gitignore").splitlines()
    assert "providers.json" in lines and "providers.json.new" in lines


def test_the_readme_says_how_to_choose_a_provider():
    readme = text_of("README.md")
    assert "## Choosing a provider" in readme
    for words in ("OLLAMA_CONTEXT_LENGTH", "is never sent", "The pipeline always runs on Anthropic",
                  "providers.json", "OLLAMA_HOST", "exact on\n  none of the 30 cases"):
        assert words in readme, words
