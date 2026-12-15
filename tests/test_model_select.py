"""Tests for model_select.py and for how app.py and the main page use it.

model_select.py is tested directly: it needs no key, no database and no
network. app.py and templates/index.html are read as text, because app.py
needs an API key to be imported. No model is called.
"""
import os
import re
import sys
from types import SimpleNamespace as NS

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

import model_select  # noqa: E402
from model_select import pick, reply_text  # noqa: E402


def read(*parts):
    with open(os.path.join(BASE_DIR, *parts), encoding="utf-8") as f:
        return f.read()


def reply(blocks, stop_reason="end_turn"):
    return NS(content=blocks, stop_reason=stop_reason)


def text(t):
    return NS(type="text", text=t)


def thinking(t="working it out"):
    return NS(type="thinking", thinking=t, signature="s")


# ── which model a button stands for ──────────────────────────────────────────

def test_each_button_calls_the_current_model_of_its_family():
    assert pick("sonnet") == ("claude-sonnet-5-5", 16000)
    assert pick("opus") == ("claude-opus-5-5", 16000)
    assert pick("fable") == ("claude-fable-5-2", 16000)


def test_no_button_calls_a_model_of_the_generation_before():
    for model in model_select.MODELS.values():
        assert re.fullmatch(r"claude-(sonnet|opus|fable)-5-[0-9]", model["id"]), model["id"]


def test_every_button_has_the_same_room_for_thinking_and_answer():
    # All three models think before they answer, and the thinking counts
    # toward the output limit.
    assert {model["max_tokens"] for model in model_select.MODELS.values()} == {16000}


def test_every_question_is_asked_at_high_effort():
    assert model_select.EFFORT == "high"


def test_opus_is_the_default_model():
    assert model_select.DEFAULT == "opus"
    assert pick("opus") != pick("sonnet") and pick("opus") != pick("fable")


def test_any_other_value_gets_the_default_model():
    for value in ("", "haiku", "FABLE", "OPUS", None, 7, ["fable"], {"a": 1}):
        assert pick(value) == pick("opus")


def test_there_are_exactly_three_buttons_worth_of_models():
    assert sorted(model_select.MODELS) == ["fable", "opus", "sonnet"]
    assert model_select.DEFAULT in model_select.MODELS


def test_no_output_limit_is_too_high_for_a_plain_request():
    # The API library refuses a plain (non-streaming) request whose output
    # limit could take more than ten minutes; its rule of thumb puts that
    # line a little above 21,000 tokens.
    for model in model_select.MODELS.values():
        assert 1000 <= model["max_tokens"] <= 20000


# ── reading the answer out of a reply ────────────────────────────────────────

def test_a_reply_of_one_text_block_is_that_text_unchanged():
    answer = "## Recommended Codes\n\nE11.9  \n"
    assert reply_text(reply([text(answer)])) == answer


def test_thinking_before_the_text_is_passed_over():
    assert reply_text(reply([thinking(), text("the answer")])) == "the answer"


def test_blocks_of_other_types_are_passed_over_wherever_they_stand():
    blocks = [NS(type="redacted_thinking", data="x"), text("one "), thinking(),
              NS(type="server_tool_use", name="n"), text("two")]
    assert reply_text(reply(blocks)) == "one two"


def test_a_block_is_judged_by_its_type_not_by_having_a_text_field():
    blocks = [NS(type="thinking", thinking="t", text="HIDDEN"), text("shown")]
    assert reply_text(reply(blocks)) == "shown"


def test_blocks_may_be_plain_dicts():
    r = {"content": [{"type": "thinking", "thinking": "t"}, {"type": "text", "text": "ok"}],
         "stop_reason": "end_turn"}
    assert reply_text(r) == "ok"


def test_a_thinking_block_is_never_shown_as_the_answer():
    r = reply([thinking("PRIVATE REASONING")], stop_reason="max_tokens")
    assert "PRIVATE REASONING" not in reply_text(r)


def test_no_text_because_the_limit_ran_out_says_so():
    out = reply_text(reply([thinking()], stop_reason="max_tokens"))
    assert "output limit" in out and "choose another model" in out


def test_no_text_because_the_model_declined_says_so():
    out = reply_text(reply([], stop_reason="refusal"))
    assert "declined" in out and "refusal" in out and "choose another model" in out


def test_no_text_for_another_reason_names_the_reason():
    assert reply_text(reply([], stop_reason="end_turn")) == "The model returned no text (stop reason: end_turn)."
    assert "stop reason: None" in reply_text(NS(content=None, stop_reason=None))


def test_white_space_alone_counts_as_no_text():
    assert "output limit" in reply_text(reply([text("  \n")], stop_reason="max_tokens"))


def test_a_refusal_after_some_text_keeps_the_text_and_says_it_is_incomplete():
    out = reply_text(reply([text("E11.9 is")], stop_reason="refusal"))
    assert out.startswith("E11.9 is") and "incomplete" in out and "refusal" in out


def test_a_cut_off_answer_is_returned_as_it_is():
    # app.py already flags a reply that stopped at the limit; the text stays as it came.
    assert reply_text(reply([thinking(), text("partial")], stop_reason="max_tokens")) == "partial"


def test_a_text_block_without_text_is_passed_over():
    assert reply_text(reply([NS(type="text", text=None), text("x")])) == "x"


# ── how app.py uses it (read as text: app.py needs a key) ────────────────────

def test_app_py_takes_the_model_and_the_limit_from_this_module():
    src = read("app.py")
    assert src.count("from model_select import DEFAULT as DEFAULT_MODEL, EFFORT, NotSetUp, reply_text, route as route_model\n") == 1
    assert src.count("    provider, model_id, max_tokens = route_model(model_choice, providers.models())\n") == 1
    assert src.count("            max_tokens=max_tokens,\n") == 1
    assert "max_tokens=4500" not in src and "pick_model" not in src


def test_app_py_reads_the_answer_by_block_type():
    src = read("app.py")
    assert src.count("reply_text(api_response)") == 1
    assert "content[0]" not in src


def test_app_py_names_no_model_id_itself():
    assert re.findall(r"claude-[a-z]+-[0-9]", read("app.py")) == []


def the_call(src):
    call = src[src.index("client.messages.create("):]
    return call[:call.index("\n        )\n")]


def test_app_py_sends_no_sampling_setting():
    # These models take no temperature, top_p or top_k; the call never had
    # them. Thinking is left to the model, which has it on by itself.
    call = the_call(read("app.py"))
    assert re.findall(r"\b(temperature|top_p|top_k|thinking|betas)\b", call) == []


def test_app_py_sends_the_effort_with_every_question():
    src = read("app.py")
    call = the_call(src)
    assert call.count('            output_config={"effort": EFFORT},\n') == 1
    assert call.count("output_config") == 1 and src.count("output_config") == 1
    assert re.findall(r"\b(low|medium|high|xhigh|max)\b", call.replace("max_tokens", "")) == []


def test_app_py_takes_the_default_model_from_this_module():
    src = read("app.py")
    assert src.count('    model_choice = data.get("model", DEFAULT_MODEL)\n') == 1
    assert src.count("                 model_choice: str = DEFAULT_MODEL, focus_opts=None, history=None,\n") == 1
    assert re.findall(r"""["'](sonnet|opus|fable)["']""", src) == []


# ── route(): Anthropic or the local server ───────────────────────────────────

def test_a_ticked_local_model_goes_to_the_local_server():
    assert model_select.route("local:qwen3:4b", ["qwen3:4b", "x"]) == ("local", "qwen3:4b", None)
    assert model_select.route("local:hf.co/a/b:Q4", ["hf.co/a/b:Q4"]) == ("local", "hf.co/a/b:Q4", None)


def test_a_local_model_that_is_not_ticked_never_becomes_a_paid_one():
    for value, ticked in (("local:x", []), ("local:", ["x"]), ("local:qwen3:4b", ["qwen3:0.6b"]), ("local:X", ["x"])):
        try:
            model_select.route(value, ticked)
        except model_select.NotSetUp as exc:
            assert "Settings page" in str(exc)
        else:
            raise AssertionError(value)


def test_every_other_value_goes_to_anthropic_as_pick_gives_it():
    for value in ("sonnet", "opus", "fable", "", "haiku", "LOCAL:x", "local", None, 7, ["local:x"]):
        assert model_select.route(value, ["x"]) == ("anthropic",) + pick(value)
    assert model_select.LOCAL_PREFIX == "local:"


# ── the model picker on the main page ────────────────────────────────────────

def topbar():
    page = read("templates", "index.html")
    start = page.index('<div class="topbar-center">')
    return page[start:page.index("\n  </div>\n", start)]


def test_the_top_bar_has_one_picker_with_the_three_anthropic_models_in_order():
    bar = topbar()
    assert bar.count('<select id="model-pick" class="model-pick" onchange="setModel(this.value)"') == 1
    assert re.findall(r'<option value="([a-z]+)"', bar) == ["sonnet", "opus", "fable"]
    assert "Fable" in bar and '<optgroup label="Anthropic (API key)">' in bar
    assert "model-btn" not in read("templates", "index.html")


def test_the_picker_offers_the_local_models_ticked_on_the_settings_page():
    bar = topbar()
    assert '<optgroup label="Local server (no key)">' in bar
    assert bar.count('{% for m in local_models %}<option value="local:{{ m }}">') == 1
    assert bar.count('<option value="" disabled>None set up: see ⚙ Settings</option>') == 1


def test_the_page_opens_on_the_default_model():
    page = read("templates", "index.html")
    assert re.findall(r'<option value="([a-z]+)" selected>', topbar()) == [model_select.DEFAULT]
    assert re.findall(r"let currentModel\s*=\s*'([a-z]*)';", page) == [model_select.DEFAULT]
    # set in two places only: the start value and setModel()
    assert len(re.findall(r"\bcurrentModel\s*=[^=]", page)) == 2


def test_choosing_a_model_sets_the_picker_and_says_where_the_question_goes():
    page = read("templates", "index.html")
    start = page.index("function setModel(m) {")
    body = page[start:page.index("\n}\n", start)]
    assert body.index("if (!modelValues().includes(m)) return;") < body.index("currentModel = m;")
    assert "document.getElementById('model-pick').value = m;" in body
    assert "'to Anthropic'" in body and "'to the local server, on this machine'" in body
    assert "const LOCAL_HERE = {{ (local_here is defined and local_here)|tojson }};" in page


def test_the_page_sends_the_picker_value_not_a_model_id():
    page = read("templates", "index.html")
    assert "model:         currentModel," in page
    assert re.findall(r"claude-[a-z]+-[0-9]", page) == []


def test_every_anthropic_name_on_the_page_is_a_model_this_module_knows():
    names = set(re.findall(r'<option value="([a-z]+)"', topbar()))
    assert names == set(model_select.MODELS)
