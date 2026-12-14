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

def test_sonnet_and_opus_are_what_they_were():
    assert pick("sonnet") == ("claude-sonnet-4-6", 4500)
    assert pick("opus") == ("claude-opus-4-5", 4500)


def test_fable_has_its_own_id_and_a_higher_output_limit():
    assert pick("fable") == ("claude-fable-5-2", 16000)


def test_any_other_value_gets_the_default_model():
    for value in ("", "haiku", "FABLE", None, 7, ["fable"], {"a": 1}):
        assert pick(value) == pick("sonnet")


def test_there_are_exactly_three_buttons_worth_of_models():
    assert sorted(model_select.MODELS) == ["fable", "opus", "sonnet"]
    assert model_select.DEFAULT == "sonnet"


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
    assert src.count("from model_select import pick as pick_model, reply_text\n") == 1
    assert src.count("    model_id, max_tokens = pick_model(model_choice)\n") == 1
    assert src.count("        max_tokens=max_tokens,\n") == 1
    assert "max_tokens=4500" not in src


def test_app_py_reads_the_answer_by_block_type():
    src = read("app.py")
    assert src.count("    reply = reply_text(api_response)\n") == 1
    assert "content[0]" not in src


def test_app_py_names_no_model_id_itself():
    assert re.findall(r"claude-[a-z]+-[0-9]", read("app.py")) == []


def test_app_py_sends_no_sampling_setting():
    # Fable takes no temperature, top_p or top_k; the call never had them.
    src = read("app.py")
    call = src[src.index("client.messages.create("):]
    call = call[:call.index(")\n") + 1]
    assert re.findall(r"\b(temperature|top_p|top_k|thinking)\b", call) == []


# ── the buttons on the main page ─────────────────────────────────────────────

def test_the_top_bar_has_the_three_buttons_in_order():
    page = read("templates", "index.html")
    start = page.index('<div class="topbar-center">')
    bar = page[start:page.index("</div>", start)]
    assert re.findall(r'id="btn-([a-z]+)" onclick="setModel\(\'([a-z]+)\'\)"', bar) == [
        ("sonnet", "sonnet"), ("opus", "opus"), ("fable", "fable")]
    assert "Fable" in bar
    assert bar.count("active-") == 1 and 'class="model-btn active-sonnet" id="btn-sonnet"' in bar


def test_choosing_a_model_lights_its_button_and_only_its_button():
    page = read("templates", "index.html")
    start = page.index("function setModel(m) {")
    body = page[start:page.index("\n}\n", start)]
    for name in ("sonnet", "opus", "fable"):
        assert re.search(r"getElementById\('btn-%s'\)\.className\s*=\s*'model-btn' \+ "
                         r"\(m==='%s'\s*\? ' active-%s'\s*: ''\);" % (name, name, name), body), name
    assert body.count("getElementById(") == 3


def test_the_lit_fable_button_has_its_own_colours():
    page = read("templates", "index.html")
    assert len(re.findall(r"\.model-btn\.active-fable\s*\{[^}]*background:[^}]*border-color:[^}]*color:[^}]*\}", page)) == 1


def test_the_page_sends_the_button_name_not_a_model_id():
    page = read("templates", "index.html")
    assert "model:         currentModel," in page
    assert re.findall(r"claude-[a-z]+-[0-9]", page) == []


def test_every_button_name_on_the_page_is_a_model_this_module_knows():
    page = read("templates", "index.html")
    names = set(re.findall(r"setModel\('([a-z]+)'\)", page))
    assert names == set(model_select.MODELS)
