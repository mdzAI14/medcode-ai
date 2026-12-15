"""
tests/test_pipeline_run.py — tests for "Run a note": pipeline_run.py and its
two routes in pipeline_screen.py.

They run on the invented stand-in for medcode-eval that
tests/test_pipeline_screen.py builds, with four more stand-in pieces: a
pipeline that makes two model calls per note, a model backend, a spending
ledger and the error that ends a run. Every model reply comes from a script
in the test; there is no network code in the stand-in at all. The API key is
a made-up word. No app.py import, no database, no network, no model.

Three more tests run on a real medcode-eval checkout, with scripted replies
in the place of the API. They are skipped unless the environment variable
MEDCODE_EVAL_REAL_DIR names one.
"""

import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

import pipeline_run as pr
import pipeline_screen as ps
import test_pipeline_screen as base

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL_DIR = os.environ.get("MEDCODE_EVAL_REAL_DIR")
real = pytest.mark.skipif(not REAL_DIR, reason="MEDCODE_EVAL_REAL_DIR is not set")
KEY = "made-up-key-for-the-tests"

STUB_PIPELINE_RUN = '''
import json
from pathlib import Path

from medcode_eval.run import part_b, spend

def run(data_dir, run_dir, backend, ids=None, limit=None, log=None, checker_data=None, ledger=None):
    if ledger is None:
        raise ValueError("a remote run needs a ledger (the spending stop)")
    run_dir = Path(run_dir)
    (run_dir / "records").mkdir(parents=True, exist_ok=True)
    (run_dir / "run.json").write_text(json.dumps({
        "model": backend.model, "code_set": "Invented code set 2099",
        "settings": {"key_env": backend.key_env, "effort": backend.effort,
                     "max_tokens": backend.max_tokens, "env_file": str(backend.env_file)},
        "spend": ledger.describe("ledger.jsonl")}))
    done = 0
    for case in part_b.load_cases(data_dir):
        replies = []
        try:
            for step in ("coder", "support"):
                messages = [{"role": "user", "content": step + "\\n" + case["note"]}]
                chars = len(json.dumps(messages))
                ledger.check(chars, backend.max_tokens)
                out = backend.call(messages, None)
                if isinstance(out.get("usage"), dict):
                    ledger.record(case["id"], len(replies) + 1, out["usage"], chars)
                replies.append(json.loads(out["raw"]))
        except spend.SpendStop:
            break
        first, final = replies
        record = {"id": case["id"], "code_set": "Invented code set 2099",
                  "status": final.get("status", "complete"), "error": final.get("error"),
                  "first_codes": first, "first_findings": [],
                  "final_codes": final.get("final_codes"), "final_findings": [],
                  "dropped": final.get("dropped", []), "added": final.get("added", []),
                  "queries": final.get("queries", []), "queries_status": "none",
                  "review_points": final.get("review_points", []), "lookups": [],
                  "model_calls": len(replies)}
        (run_dir / "records" / (case["id"] + ".json")).write_text(json.dumps(record))
        done += 1
    return done
'''

STUB_MODEL = '''
import json

from medcode_eval.run.runner import RemoteAbort

class ToolBackend:
    name = "remote"

    def __init__(self, model, key_env, effort, max_tokens, env_file=None, transport=None):
        self.model, self.key_env, self.effort, self.max_tokens = model, key_env, effort, max_tokens
        self.env_file, self.transport = env_file, transport

    def _headers(self):
        # the stand-in for "the key of the file env_file": there is none
        raise RemoteAbort("no value for %s in %s" % (self.key_env, self.env_file))

    def call(self, messages, tools=None):
        headers = self._headers()
        body = json.dumps({"model": self.model, "max_tokens": self.max_tokens,
                           "output_config": {"effort": self.effort}, "messages": messages})
        status, _headers, data = self.transport("https://api.invalid/v1/messages", headers,
                                                body.encode("utf-8"), 300)
        if status in (400, 401, 403, 404):
            raise RemoteAbort("HTTP %d: invented_error: the stand-in said no" % status)
        out = json.loads(data.decode("utf-8"))
        return {"raw": "".join(b["text"] for b in out["content"] if b["type"] == "text"),
                "content": out["content"], "usage": out.get("usage"),
                "stop_reason": out.get("stop_reason")}
'''

STUB_SPEND = '''
import json
from pathlib import Path

class SpendStop(Exception):
    pass

class Ledger:
    def __init__(self, path, price_in, price_out, max_usd, run_id):
        self.path, self.price_in, self.price_out = Path(path), float(price_in), float(price_out)
        self.max_usd, self.run_id, self.stopped = float(max_usd), run_id, None

    def describe(self, name):
        return {"price_in_usd_per_mtok": self.price_in, "price_out_usd_per_mtok": self.price_out,
                "max_usd": self.max_usd, "ledger": name}

    def total(self):
        if not self.path.is_file():
            return 0.0
        return sum(json.loads(line)["cost_usd"] for line in self.path.read_text().splitlines() if line.strip())

    def check(self, request_chars, max_tokens):
        worst = (request_chars / 3 * self.price_in + max_tokens * self.price_out) / 1e6
        if self.total() + worst > self.max_usd:
            self.stopped = "spending stop: spent %.4f USD; the next request was not sent" % self.total()
            raise SpendStop(self.stopped)

    def record(self, item_id, turn, usage, request_chars):
        cost = (usage.get("input_tokens", 0) * self.price_in + usage.get("output_tokens", 0) * self.price_out) / 1e6
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"run_id": self.run_id, "item_id": item_id, "turn": turn,
                                 "usage": usage, "cost_usd": cost}) + "\\n")
'''

STUB_RUNNER = '''
API_VERSION = "2099-01-01"

class RemoteAbort(Exception):
    pass
'''

NOTE = """Clinic note, invented for a test

History: pain of the left side for three days. <script>alert(2)</script>
Assessment: Invented condition, side stated as left by the provider.
Plan: rest and follow up in two weeks."""

FIRST = ["U90.9"]
FINAL = {"final_codes": [{"code": "U90.1", "evidence": "Assessment: Invented condition, side stated as left"}],
         "dropped": [{"code": "U90.9", "reason": "The note states a side.", "replaced_by": "U90.1"}],
         "added": ["U90.1"],
         "queries": [{"topic": "Invented topic", "missing": "An invented gap.", "question": "Please document it."}],
         "review_points": [{"topic": "Invented point", "point": "Another coder could decide otherwise."}]}


def api_reply(value, tokens_in=1000, tokens_out=500):
    """An API reply body with one text block and a usage object."""
    text = value if isinstance(value, str) else json.dumps(value)
    return json.dumps({"id": "msg_invented", "model": pr.MODEL, "stop_reason": "end_turn",
                       "content": [{"type": "thinking", "thinking": "not shown"},
                                   {"type": "text", "text": text}],
                       "usage": {"input_tokens": tokens_in, "output_tokens": tokens_out}}).encode("utf-8")


class Script:
    """The stand-in for the API: gives the scripted replies in order and
    keeps every request it was sent."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, url, headers, body, timeout):
        self.calls.append({"url": url, "headers": dict(headers), "body": json.loads(body.decode("utf-8"))})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return reply, {}, b'{"type": "error", "error": {"type": "invented_error", "message": "no"}}'
        return 200, {}, reply


def good_script():
    return Script(api_reply(FIRST), api_reply(FINAL))


def build(root):
    """The invented medcode-eval of test_pipeline_screen, able to run a note."""
    root = base.build_eval(root)
    base._write(os.path.join(root, "medcode_eval", "pipeline", "__init__.py"),
                base.STUB_PIPELINE + STUB_PIPELINE_RUN)
    base._write(os.path.join(root, "medcode_eval", "pipeline", "model.py"), STUB_MODEL)
    base._write(os.path.join(root, "medcode_eval", "run", "spend.py"), STUB_SPEND)
    base._write(os.path.join(root, "medcode_eval", "run", "runner.py"), STUB_RUNNER)
    return root


class Env:
    pass


def _env(tmp_path, monkeypatch, root):
    env = Env()
    env.root = str(root)
    env.runs = tmp_path / "runs"
    monkeypatch.setenv(ps.ENV_VAR, env.root)
    monkeypatch.setenv(pr.RUNS_DIR_ENV, str(env.runs))
    monkeypatch.setenv(pr.KEY_ENV, KEY)
    monkeypatch.delenv(pr.NOTE_USD_ENV, raising=False)
    monkeypatch.delenv(pr.TOTAL_USD_ENV, raising=False)
    monkeypatch.setattr(pr, "_TRANSPORT", None)
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    env.path_before = list(sys.path)
    ps.reset()
    base._forget_package()
    env.client = ps.create_app().test_client()
    return env


def _leave(env):
    ps.reset()
    base._forget_package()
    sys.path[:] = env.path_before


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = _env(tmp_path, monkeypatch, build(tmp_path / "eval"))
    yield e
    _leave(e)


def files_under(folder):
    return sorted(os.path.relpath(os.path.join(d, f), folder) for d, _dirs, fs in os.walk(folder) for f in fs)


def seed_ledger(env, run_id, cost):
    base._write(str(env.runs / run_id / "ledger.jsonl"), json.dumps({"cost_usd": cost}) + "\n")


def refused(text=NOTE, synthetic=True, script=None, **more):
    script = script or good_script()
    with pytest.raises(pr.Refused) as caught:
        pr.run_note(text, synthetic, transport=script, **more)
    assert script.calls == []            # nothing was sent
    return str(caught.value)


# ── the settings ─────────────────────────────────────────────────────────────

def test_the_settings_are_those_of_the_stored_run_and_the_agreed_limits():
    assert (pr.MODEL, pr.EFFORT, pr.MAX_TOKENS, pr.KEY_ENV) == ("claude-opus-5-5", "medium", 16000, "ANTHROPIC_API_KEY")
    assert (pr.PRICE_IN, pr.PRICE_OUT) == (4.0, 20.0)
    assert (pr.NOTE_USD_DEFAULT, pr.TOTAL_USD_DEFAULT) == (0.75, 5.00)


def test_the_effort_is_a_choice_of_two_and_starts_on_high():
    # EFFORT stays the stored run's effort, "as measured"; the page offers it
    # beside high, and high is the one a run gets when nothing is chosen.
    assert pr.EFFORTS == ("high", "medium") and pr.EFFORT in pr.EFFORTS
    assert pr.EFFORT_DEFAULT == "high" and pr.EFFORT == "medium"


def test_one_worst_case_request_fits_under_the_limit_for_a_note_twice():
    # The stop refuses a request whose worst case would pass the limit. With
    # room for only one such request no note could ever finish.
    output = pr.MAX_TOKENS * pr.PRICE_OUT / 1e6
    assert 2 * output < pr.NOTE_USD_DEFAULT
    # a request three times the longest note allowed, counted as the stop counts it
    assert 3 * pr.MAX_CHARS / 3 * pr.PRICE_IN / 1e6 + output < pr.NOTE_USD_DEFAULT


def test_the_limits_can_be_set_and_a_bad_value_is_refused(env, monkeypatch):
    assert pr.caps() == (0.75, 5.00)
    monkeypatch.setenv(pr.NOTE_USD_ENV, " 1.5 ")
    monkeypatch.setenv(pr.TOTAL_USD_ENV, "20")
    assert pr.caps() == (1.5, 20.0)
    for bad in ("abc", "0", "-1", "nan", "inf", "1e9"):
        monkeypatch.setenv(pr.TOTAL_USD_ENV, bad)
        assert pr.TOTAL_USD_ENV in refused()
    assert not env.runs.exists()


# ── a run that goes well ─────────────────────────────────────────────────────

def test_a_note_is_run_and_everything_is_kept_in_its_own_folder(env):
    script = good_script()
    run_id = pr.run_note(NOTE, True, transport=script)
    assert run_id == "r0001"
    assert files_under(env.runs) == ["r0001/cases/r0001.md", "r0001/ledger.jsonl", "r0001/outcome.json",
                                     "r0001/records/r0001.json", "r0001/run.json"]
    outcome = json.loads((env.runs / "r0001" / "outcome.json").read_text())
    assert outcome["status"] == "finished" and outcome["message"] == ""
    assert outcome["note_usd"] == 0.75 and outcome["total_usd"] == 5.0
    assert outcome["effort"] == "high"
    record = json.loads((env.runs / "r0001" / "records" / "r0001.json").read_text())
    assert record["first_codes"] == FIRST and record["final_codes"] == FINAL["final_codes"]
    assert len(script.calls) == 2


def test_the_note_reaches_the_pipeline_whole_and_unchanged(env):
    script = good_script()
    pr.run_note("  \r\n" + NOTE.replace("\n", "\r\n") + "\n\n", True, transport=script)
    assert script.calls[0]["body"]["messages"][0]["content"] == "coder\n" + NOTE
    case_file = (env.runs / "r0001" / "cases" / "r0001.md").read_text()
    assert case_file.startswith("---\nid: r0001\norigin: ") and case_file.endswith("---\n" + NOTE + "\n")


def test_each_request_uses_the_stored_runs_settings_and_this_apps_key(env):
    script = good_script()
    pr.run_note(NOTE, True, transport=script)
    for call in script.calls:
        assert call["headers"] == {"x-api-key": KEY, "anthropic-version": "2099-01-01",
                                   "content-type": "application/json"}
        assert call["body"]["model"] == "claude-opus-5-5"
        assert call["body"]["max_tokens"] == 16000
        assert call["body"]["output_config"] == {"effort": "high"}


def test_every_request_of_a_run_is_sent_at_the_effort_chosen_for_it(env):
    for effort, run_id in (("medium", "r0001"), ("high", "r0002"), (None, "r0003")):
        script = good_script()
        assert pr.run_note(NOTE, True, effort=effort, transport=script) == run_id
        want = effort or "high"
        assert [call["body"]["output_config"] for call in script.calls] == [{"effort": want}] * 2
        assert json.loads((env.runs / run_id / "outcome.json").read_text())["effort"] == want
        assert json.loads((env.runs / run_id / "run.json").read_text())["settings"]["effort"] == want
        assert pr.load_run(ps.eval_dir(), run_id)["run"]["effort"] == want
    assert [run["effort"] for run in pr.overview()["runs"]] == ["high", "high", "medium"]


def test_an_effort_the_page_does_not_offer_is_refused_and_nothing_is_sent(env):
    for value in ("", "max", "xhigh", "low", "HIGH", " high", "high\n", 7, ["high"], True):
        assert "effort" in refused(effort=value)
    assert not env.runs.exists()


def test_the_effort_shown_is_what_the_run_file_says_else_what_was_noted(env):
    pr.run_note(NOTE, True, effort="medium", transport=good_script())
    run_dir = env.runs / "r0001"
    outcome = json.loads((run_dir / "outcome.json").read_text())
    # a run made before the choice existed: its outcome file names no effort
    del outcome["effort"]
    (run_dir / "outcome.json").write_text(json.dumps(outcome))
    assert pr.overview()["runs"][0]["effort"] == "medium"
    # the run file wins over the note in the outcome file
    outcome["effort"] = "high"
    (run_dir / "outcome.json").write_text(json.dumps(outcome))
    assert pr.load_run(ps.eval_dir(), "r0001")["run"]["effort"] == "medium"
    # without a run file, what this module noted is shown
    (run_dir / "run.json").unlink()
    assert pr.overview()["runs"][0]["effort"] == "high"
    # and a value that is not a plain word is not shown at all
    for bad in ("<b>high</b>", 7, None, "x" * 13):
        outcome["effort"] = bad
        (run_dir / "outcome.json").write_text(json.dumps(outcome))
        assert pr.overview()["runs"][0]["effort"] == ""


def test_the_key_is_in_no_file_and_no_other_folders_env_file_is_named(env):
    pr.run_note(NOTE, True, transport=good_script())
    for name in files_under(env.runs):
        assert KEY not in (env.runs / name).read_text()
    settings = json.loads((env.runs / "r0001" / "run.json").read_text())["settings"]
    assert settings["key_env"] == "ANTHROPIC_API_KEY"
    env_file = settings["env_file"]
    assert env_file.startswith(str(env.runs / "r0001")) and not os.path.exists(env_file)
    assert not env_file.startswith(env.root)


def test_the_cost_is_counted_from_the_replies_usage(env):
    pr.run_note(NOTE, True, transport=Script(api_reply(FIRST, 1000, 500), api_reply(FINAL, 3000, 2000)))
    expected = (1000 * 4 + 500 * 20 + 3000 * 4 + 2000 * 20) / 1e6
    assert pr.spent() == pytest.approx(expected)
    shown = pr.overview()
    assert shown["spent"] == pytest.approx(expected) and shown["runs"][0]["cost"] == pytest.approx(expected)


def test_nothing_is_written_into_medcode_eval_or_outside_the_runs_folder(env, tmp_path):
    before_eval = base.listing(env.root)
    before_all = sorted(os.listdir(tmp_path))
    pr.run_note(NOTE, True, transport=good_script())
    pr.overview()
    pr.load_run(ps.eval_dir(), "r0001")
    assert base.listing(env.root) == before_eval
    assert sorted(os.listdir(tmp_path)) == sorted(before_all + ["runs"])


def test_runs_are_numbered_in_order_and_listed_newest_first(env):
    assert pr.run_note(NOTE, True, transport=good_script()) == "r0001"
    assert pr.run_note(NOTE + "\nAddendum: none.", True, transport=good_script()) == "r0002"
    os.makedirs(env.runs / "not-a-run")
    os.makedirs(env.runs / "r0009")
    assert pr.next_id(env.runs) == "r0010"
    assert [r["id"] for r in pr.overview()["runs"]] == ["r0009", "r0002", "r0001"]


# ── notes that are refused: nothing is sent, nothing is made ─────────────────

def test_without_the_tick_nothing_is_run(env):
    assert "synthetic" in refused(synthetic=False)
    assert not env.runs.exists()


def test_a_note_that_is_too_short_or_too_long_is_refused(env):
    assert "too short" in refused("   short   \n")
    assert "too short" in refused(None)
    assert "too long" in refused("word " * 5000)
    assert not env.runs.exists()


def test_a_test_case_of_medcode_eval_is_refused_however_it_is_spaced_or_cased(env):
    for text in (base.NOTE_B, base.NOTE_GAP, "  " + base.NOTE_B.replace("\n", " \n\n  ").upper(),
                 "Pasted from somewhere:\n" + base.NOTE_COUNTER + "\nEnd."):
        why = refused(text)
        assert "test case" in why and ("b-x-001" in why or "c-x-00" in why)
    assert not env.runs.exists()


def test_a_long_piece_of_a_test_case_is_refused_and_a_short_common_phrase_is_not(env):
    long_note = "Clinic note\n\n" + "\n".join("Line %d of an invented long test note." % i for i in range(40))
    base._case_file(env.root, "data", "b-x-009", long_note)
    piece = "\n".join(long_note.splitlines()[5:20])
    assert len(piece) >= 200 and "b-x-009" in refused(piece)
    pr.run_note("Assessment: Invented condition. " + NOTE, True, transport=good_script())   # runs


def test_without_a_key_nothing_is_run(env, monkeypatch):
    monkeypatch.delenv(pr.KEY_ENV)
    assert "ANTHROPIC_API_KEY" in refused()
    monkeypatch.setenv(pr.KEY_ENV, "")
    assert "no API key" in refused()
    assert not env.runs.exists()


def test_a_medcode_eval_whose_backend_takes_its_key_another_way_is_refused(env):
    path = os.path.join(env.root, "medcode_eval", "pipeline", "model.py")
    base._write(path, STUB_MODEL.replace("def _headers(self):", "def _key_headers(self):"))
    assert "version of medcode-eval" in refused()
    assert not env.runs.exists()


def test_only_one_note_runs_at_a_time(env):
    assert pr._LOCK.acquire(blocking=False)
    try:
        assert "Another note" in refused()
    finally:
        pr._LOCK.release()
    pr.run_note(NOTE, True, transport=good_script())


# ── the two limits ───────────────────────────────────────────────────────────

def test_a_note_is_not_started_unless_its_whole_limit_fits_under_the_total(env):
    seed_ledger(env, "r0001", 4.2501)
    why = refused()
    assert "limit for all notes" in why and "4.2501 of 5.00" in why and pr.TOTAL_USD_ENV in why
    assert files_under(env.runs) == ["r0001/ledger.jsonl"]


def test_a_note_is_started_when_its_limit_just_fits(env):
    seed_ledger(env, "r0001", 4.25)
    assert pr.run_note(NOTE, True, transport=good_script()) == "r0002"


def test_raising_the_total_lets_a_note_run_again(env, monkeypatch):
    seed_ledger(env, "r0001", 4.9)
    refused()
    monkeypatch.setenv(pr.TOTAL_USD_ENV, "6")
    assert pr.run_note(NOTE, True, transport=good_script()) == "r0002"


def test_the_total_can_never_be_passed(env, monkeypatch):
    # every note spends as much as its limit lets it; the sum stays under the total
    monkeypatch.setenv(pr.TOTAL_USD_ENV, "2")
    for _ in range(6):
        try:
            pr.run_note(NOTE, True, transport=Script(api_reply(FIRST, 1000, 21000), api_reply(FINAL)))
        except pr.Refused:
            break
    assert 0 < pr.spent() <= 2.0
    assert "limit for all notes" in refused()


def test_a_run_stops_before_the_request_that_could_pass_the_notes_limit(env):
    script = Script(api_reply(FIRST, 1000, 25000), api_reply(FINAL))
    run_id = pr.run_note(NOTE, True, transport=script)
    assert len(script.calls) == 1                       # the second request was never sent
    outcome = json.loads((env.runs / run_id / "outcome.json").read_text())
    assert outcome["status"] == "stopped_by_limit" and "spending stop" in outcome["message"]
    assert not (env.runs / run_id / "records" / "r0001.json").exists()
    assert pr.spent() == pytest.approx((1000 * 4 + 25000 * 20) / 1e6)
    assert pr.overview()["runs"][0]["status"] == "stopped_by_limit"


def test_a_ledger_that_cannot_be_read_stops_everything(env):
    for bad in ("not json\n", json.dumps({"cost": 1}) + "\n", json.dumps({"cost_usd": "1"}) + "\n",
                json.dumps({"cost_usd": -1}) + "\n", json.dumps({"cost_usd": True}) + "\n"):
        base._write(str(env.runs / "r0001" / "ledger.jsonl"), bad)
        assert "cannot be read" in refused()
        shown = pr.overview()
        assert shown["can_run"] is False and "cannot be read" in shown["problem"]
        assert shown["runs"][0]["cost"] is None


# ── runs that end badly ──────────────────────────────────────────────────────

def test_a_refusal_by_the_api_ends_the_run_and_is_shown_without_the_key(env):
    run_id = pr.run_note(NOTE, True, transport=Script(401))
    outcome = json.loads((env.runs / run_id / "outcome.json").read_text())
    assert outcome["status"] == "aborted" and "HTTP 401" in outcome["message"]
    assert KEY not in json.dumps(outcome)
    assert pr.spent() == 0


def test_an_unexpected_failure_is_kept_as_the_outcome_and_the_next_note_can_run(env):
    run_id = pr.run_note(NOTE, True, transport=Script(RuntimeError("the line dropped")))
    outcome = json.loads((env.runs / run_id / "outcome.json").read_text())
    assert outcome["status"] == "failed" and outcome["message"] == "RuntimeError: the line dropped"
    assert pr.run_note(NOTE, True, transport=good_script()) == "r0002"


def test_a_run_folder_without_an_outcome_is_shown_as_interrupted(env):
    base._write(str(env.runs / "r0001" / "cases" / "r0001.md"), "---\nid: r0001\n---\n" + NOTE + "\n")
    run = pr.overview()["runs"][0]
    assert run["status"] == "interrupted" and "did not come to an end" in run["message"]
    assert pr.load_run(ps.eval_dir(), "r0001")["run"]["status"] == "interrupted"
    assert run["effort"] == ""


def test_a_note_the_pipeline_could_not_settle_keeps_its_status(env):
    final = dict(FINAL, status="needs_person", final_codes=None)
    pr.run_note(NOTE, True, transport=Script(api_reply(FIRST), api_reply(final)))
    assert pr.overview()["runs"][0]["status"] == "needs_person"
    assert pr.load_run(ps.eval_dir(), "r0001")["case"]["final"] == []
    assert "status: needs person" in base.page(env.client, "/pipeline/runs/r0001")[1]


# ── the pages ────────────────────────────────────────────────────────────────

def post(env, note=NOTE, tick=True, headers=None, client=None, effort=None):
    data = {"note": note}
    if tick:
        data["synthetic"] = "yes"
    if effort is not None:
        data["effort"] = effort
    reply = (client or env.client).post("/pipeline/run", data=data, headers=headers or {})
    return reply.status_code, reply.headers.get("Location"), reply.get_data(as_text=True)


def test_the_list_page_has_the_box_the_limits_and_makes_no_folder(env):
    status, html = base.page(env.client, "/pipeline")
    assert status == 200
    assert '<form method="post" action="/pipeline/run"' in html and 'name="synthetic" value="yes" required' in html
    assert "0.75 USD for one note and 5.00 USD for all notes; spent so far: 0.0000 USD" in html
    assert "claude-opus-5-5" in html and "This costs money" in html
    assert "Your runs" not in html and 'id="run-go">Run the pipeline</button>' in html
    assert html.count('type="radio" name="effort"') == 2
    assert '<input type="radio" name="effort" value="high" checked> high</label>' in html
    assert ('<input type="radio" name="effort" value="medium"> medium (as the stored run was measured)</label>'
            in html)
    assert html.index('value="high"') < html.index('value="medium"')
    assert 'href="/pipeline/b-x-001"' in html            # the stored run is still listed
    assert not env.runs.exists()


def test_posting_a_note_runs_it_and_leads_to_its_page(env, monkeypatch):
    script = good_script()
    monkeypatch.setattr(pr, "_TRANSPORT", script)
    status, location, _html = post(env)
    assert (status, location) == (303, "/pipeline/runs/r0001")
    assert len(script.calls) == 2
    status, html = base.page(env.client, "/pipeline/runs/r0001")
    assert status == 200
    assert '<mark class="ev" data-codes="U90.1">Assessment: Invented condition, side stated as left</mark>' in html
    assert "Invented condition, right side" in html                  # a code title from the lookup
    assert "The note states a side." in html and "replaced by" in html
    assert "Please document it." in html and "Another coder could decide otherwise." in html
    assert "Your note, run through the pipeline · claude-opus-5-5 · effort high · cost: 0.0280 USD" in html
    assert "The stored run on the test cases was made at effort medium" in html
    assert [call["body"]["output_config"] for call in script.calls] == [{"effort": "high"}] * 2
    assert "nothing on this page is scored" in html
    assert "matches the gold" not in html and "differs from the gold" not in html
    assert ">Gold</h2>" not in html and "No gold file" not in html
    assert "All cases and your runs" in html
    assert "&lt;script&gt;alert(2)&lt;/script&gt;" in html and "<script>alert(2)</script>" not in html


def test_the_run_is_then_listed_with_its_status_and_cost(env, monkeypatch):
    monkeypatch.setattr(pr, "_TRANSPORT", good_script())
    post(env)
    _status, html = base.page(env.client, "/pipeline")
    assert "Your runs" in html and 'href="/pipeline/runs/r0001"' in html
    assert "Clinic note, invented for a test" in html
    assert '<span class="tag ok">complete</span>' in html and "0.0280" in html
    assert "spent so far: 0.0280 USD" in html
    monkeypatch.setattr(pr, "_TRANSPORT", good_script())
    post(env, note="<b>Bold</b> first line of an invented note\n" + NOTE)
    _status, html = base.page(env.client, "/pipeline")
    assert "&lt;b&gt;Bold&lt;/b&gt; first line of an invented note" in html and "<b>Bold</b>" not in html
    assert html.index('href="/pipeline/runs/r0002"') < html.index('href="/pipeline/runs/r0001"')
    assert "<th>Effort</th>" in html and html.count('<td class="small">high</td>') == 2


def test_the_effort_chosen_on_the_page_is_the_one_the_run_gets(env, monkeypatch):
    script = good_script()
    monkeypatch.setattr(pr, "_TRANSPORT", script)
    status, location, _html = post(env, effort="medium")
    assert (status, location) == (303, "/pipeline/runs/r0001")
    assert [call["body"]["output_config"] for call in script.calls] == [{"effort": "medium"}] * 2
    _status, html = base.page(env.client, "/pipeline/runs/r0001")
    assert "· claude-opus-5-5 · effort medium · cost: 0.0280 USD" in html
    assert "The stored run on the test cases was made at effort medium" not in html
    _status, html = base.page(env.client, "/pipeline")
    assert html.count('<td class="small">medium</td>') == 1
    assert '<input type="radio" name="effort" value="high" checked>' in html   # the box starts on high again


def test_a_form_with_an_effort_the_page_does_not_offer_is_refused(env, monkeypatch):
    script = good_script()
    monkeypatch.setattr(pr, "_TRANSPORT", script)
    for value in ("max", "", "<b>"):
        status, location, html = post(env, effort=value)
        assert status == 400 and location is None and script.calls == []
        assert '<span class="tag miss">not run</span>' in html and "effort" in html
        assert html.count(" checked>") == 1 and 'value="high" checked>' in html
    assert not env.runs.exists()


def test_a_refused_note_comes_back_with_the_effort_that_was_chosen(env, monkeypatch):
    monkeypatch.setattr(pr, "_TRANSPORT", good_script())
    status, _location, html = post(env, tick=False, effort="medium")
    assert status == 400 and "only synthetic notes" in html
    assert '<input type="radio" name="effort" value="medium" checked>' in html
    assert '<input type="radio" name="effort" value="high">' in html and html.count(" checked>") == 1


def test_a_refused_note_comes_back_with_the_reason_and_the_text(env, monkeypatch):
    script = good_script()
    monkeypatch.setattr(pr, "_TRANSPORT", script)
    status, location, html = post(env, note=NOTE, tick=False)
    assert status == 400 and location is None and script.calls == []
    assert '<span class="tag miss">not run</span>' in html and "only synthetic notes" in html
    assert "History: pain of the left side for three days. &lt;script&gt;alert(2)&lt;/script&gt;" in html
    assert "<script>alert(2)</script>" not in html
    status, _location, html = post(env, note=base.NOTE_GAP)
    assert status == 400 and "test case c-x-001" in html and script.calls == []
    assert not env.runs.exists()


def test_a_form_sent_from_another_sites_page_is_refused(env, monkeypatch):
    script = good_script()
    monkeypatch.setattr(pr, "_TRANSPORT", script)
    for headers in ({"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
                    {"Origin": "http://elsewhere.invalid"}, {"Origin": "null"},
                    {"Sec-Fetch-Site": "same-origin", "Origin": "http://elsewhere.invalid"}):
        status, _location, html = post(env, headers=headers)
        assert status == 400 and "did not come from this app" in html, headers
    assert script.calls == [] and not env.runs.exists()
    status, _location, _html = post(env, headers={"Sec-Fetch-Site": "same-origin", "Origin": "http://localhost"})
    assert status == 303


def test_the_button_is_off_when_the_total_is_reached(env):
    seed_ledger(env, "r0001", 4.5)
    _status, html = base.page(env.client, "/pipeline")
    assert 'id="run-go" disabled>' in html and "the limit for all notes is reached" in html
    assert "MEDCODE_PIPELINE_TOTAL_USD" in html
    status, _location, html = post(env)
    assert status == 400 and "limit for all notes" in html


def test_a_run_that_was_stopped_shows_why_on_its_page(env, monkeypatch):
    monkeypatch.setattr(pr, "_TRANSPORT", Script(api_reply(FIRST, 1000, 25000), api_reply(FINAL)))
    _status, location, _html = post(env)
    _status, html = base.page(env.client, location)
    assert '<span class="tag warn">stopped by limit</span> spending stop' in html
    assert "status: stopped by limit" not in html and "cost: 0.5040 USD" in html
    assert "No final code." in html


def test_a_run_that_does_not_exist_is_not_found(env, monkeypatch):
    monkeypatch.setattr(pr, "_TRANSPORT", good_script())
    post(env)
    for run_id in ("r0002", "r1", "x0001", "r0001x", "b-x-001"):
        assert env.client.get("/pipeline/runs/" + run_id).status_code == 404
    assert pr.load_run(ps.eval_dir(), "../r0001") is None and pr.load_run(ps.eval_dir(), None) is None
    # a folder beside the runs folder, laid out so that "../elsewhere" would be found
    os.makedirs(env.runs.parent / "elsewhere" / "cases")
    base._write(str(env.runs.parent / "elsewhere" / "elsewhere.md"), "---\nid: x\n---\n" + NOTE + "\n")
    assert os.path.isfile(env.runs / "../elsewhere" / "cases" / "../elsewhere.md")
    assert pr.load_run(ps.eval_dir(), "../elsewhere") is None
    assert env.client.get("/pipeline/run").status_code == 404     # only a form's POST runs a note
    assert env.client.get("/pipeline/runs/r0001").status_code == 200


def test_without_medcode_eval_the_pages_say_so_and_nothing_is_run(env, monkeypatch):
    script = good_script()
    monkeypatch.setattr(pr, "_TRANSPORT", script)
    monkeypatch.delenv(ps.ENV_VAR)
    status, _location, html = post(env)
    assert status == 200 and "cannot find medcode-eval" in html and script.calls == []
    assert "cannot find medcode-eval" in base.page(env.client, "/pipeline/runs/r0001")[1]
    with pytest.raises(ps.EvalNotFound):
        pr.run_note(NOTE, True, transport=script)
    assert not env.runs.exists()


def test_the_runs_folder_is_beside_the_app_unless_named_and_git_ignores_it(env, monkeypatch):
    monkeypatch.delenv(pr.RUNS_DIR_ENV)
    assert str(pr.runs_dir()) == os.path.join(BASE_DIR, "pipeline_runs")
    with open(os.path.join(BASE_DIR, ".gitignore"), encoding="utf-8") as f:
        assert "pipeline_runs/" in f.read().splitlines()


def test_two_posts_at_once_run_one_note(env, monkeypatch):
    gate, entered = threading.Event(), threading.Event()

    def slow(url, headers, body, timeout):
        entered.set()
        assert gate.wait(10)
        return 200, {}, api_reply(FIRST if '"coder' in body.decode("utf-8") else FINAL)

    monkeypatch.setattr(pr, "_TRANSPORT", slow)
    results = []
    other = ps.create_app().test_client()
    first = threading.Thread(target=lambda: results.append(post(env, client=other)[0]))
    first.start()
    assert entered.wait(10)
    status, _location, html = post(env)
    running = pr.overview()["runs"][0]
    shown = base.page(env.client, "/pipeline/runs/r0001")[1]
    gate.set()
    first.join(10)
    assert status == 400 and "Another note is being run" in html
    assert running["status"] == "running" and "being run now" in shown
    assert pr.overview()["runs"][0]["status"] == "complete" and pr._RUNNING is None
    assert results == [303] and [r["id"] for r in pr.overview()["runs"]] == ["r0001"]


# ── on a real medcode-eval, with scripted replies in the place of the API ────

REAL_NOTE = """Clinic note, invented for a test of the page

History: an invented person with an invented complaint, seen today.
Assessment: first invented statement of the provider. Second invented statement of the provider.
Plan: nothing further."""


@pytest.fixture
def real_env(tmp_path, monkeypatch):
    e = _env(tmp_path, monkeypatch, REAL_DIR)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    yield e
    _leave(e)


def _real_gold():
    with open(os.path.join(REAL_DIR, "data", "gold", "b-gi-001.json"), encoding="utf-8") as f:
        return json.load(f)["codes"]


@real
def test_real_the_settings_equal_those_of_the_stored_runs():
    for name in sorted(os.listdir(os.path.join(REAL_DIR, "results", "pipeline"))):
        path = os.path.join(REAL_DIR, "results", "pipeline", name, "run.json")
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as f:
            run = json.load(f)
        assert run["model"] == pr.MODEL
        assert run["settings"]["effort"] == pr.EFFORT and run["settings"]["max_tokens"] == pr.MAX_TOKENS
        assert run["settings"]["key_env"] == pr.KEY_ENV
        assert run["spend"]["price_in_usd_per_mtok"] == pr.PRICE_IN
        assert run["spend"]["price_out_usd_per_mtok"] == pr.PRICE_OUT


@real
def test_real_a_note_goes_through_the_real_pipeline_with_scripted_replies(real_env):
    codes = _real_gold()
    passages = ["Assessment: first invented statement of the provider.",
                "Second invented statement of the provider."]
    final = {"final_codes": [{"code": c, "evidence": passages[i % 2]} for i, c in enumerate(codes)],
             "dropped": [], "queries": [],
             "review_points": [{"topic": "Invented point", "point": "An invented point for the reader."}]}
    script = Script(api_reply(json.dumps(codes), 1200, 300), api_reply(json.dumps(final), 5000, 900))
    before = base.listing(REAL_DIR)
    run_id = pr.run_note(REAL_NOTE, True, effort="high", transport=script)
    record = json.loads((real_env.runs / run_id / "records" / (run_id + ".json")).read_text())
    assert record["status"] == "complete" and record["model_calls"] == 2
    assert [f["code"] for f in record["final_codes"]] == record["first_codes"] and len(codes) == len(record["first_codes"])
    assert json.loads((real_env.runs / run_id / "outcome.json").read_text())["status"] == "finished"
    assert len(script.calls) == 2
    for call in script.calls:
        assert call["url"] == "https://api.anthropic.com/v1/messages"
        assert call["headers"]["x-api-key"] == KEY and call["headers"]["anthropic-version"]
        assert call["body"]["model"] == pr.MODEL and call["body"]["max_tokens"] == pr.MAX_TOKENS
        assert call["body"]["output_config"] == {"effort": "high"}
    assert REAL_NOTE in script.calls[0]["body"]["messages"][0]["content"]
    assert pr.spent() == pytest.approx((1200 * 4 + 300 * 20 + 5000 * 4 + 900 * 20) / 1e6)
    for name in files_under(real_env.runs):
        assert KEY not in (real_env.runs / name).read_text()
    run_file = json.loads((real_env.runs / run_id / "run.json").read_text())
    assert run_file["model"] == pr.MODEL and run_file["spend"]["max_usd"] == 0.75
    assert run_file["settings"]["effort"] == "high" and run_file["settings"]["max_tokens"] == pr.MAX_TOKENS
    assert pr.load_run(ps.eval_dir(), run_id)["run"]["effort"] == "high"
    status, html = base.page(real_env.client, "/pipeline/runs/" + run_id)
    assert status == 200 and "code titles are not shown" not in html
    assert html.count('<mark class="ev"') >= 1 and "An invented point for the reader." in html
    assert "not in the note word for word" not in html and "not in the code set" not in html
    status, html = base.page(real_env.client, "/pipeline")
    assert status == 200 and 'href="/pipeline/runs/%s"' % run_id in html and "25 of 25" in html
    assert base.listing(REAL_DIR) == before             # nothing was written into medcode-eval


@real
def test_real_a_real_test_case_is_refused(real_env):
    with open(os.path.join(REAL_DIR, "data", "part_c", "cases", "c-ed-002.md"), encoding="utf-8") as f:
        note = f.read().split("\n---\n", 1)[1]
    script = good_script()
    with pytest.raises(pr.Refused) as caught:
        pr.run_note(note, True, transport=script)
    assert "test case c-ed-002" in str(caught.value) and script.calls == []
    assert not real_env.runs.exists()
