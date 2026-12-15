"""Which model answers a question, and how its reply is read.

The coding assistant's top bar has one model picker. Its three Anthropic
entries are the three names of MODELS; this module holds what each stands
for (the model ID sent to the Anthropic API and the output limit of one
answer) and reads the answer text out of a reply. The picker's other
entries are the local models ticked on the Settings page (providers.py);
route() says which provider a value of the picker goes to.

Each button stands for the current model of its family, and every question
is asked at the same effort level, "high". Two things follow, and both are
handled here:

- All three models think before they answer, and the thinking counts toward
  the output limit. So all three have the same limit, with room for both.
- A reply can hold thinking blocks before its text. The answer is therefore
  taken from the text blocks, wherever they stand, never from "the first
  block".

Opus is the default: its button is lit when the page opens, and it answers
a request that names no model or a name this module does not know.

No network, no model call, nothing but the standard library: app.py makes
the call, this module only says with what and reads what comes back.
"""

# button name -> model ID and output limit (in tokens) of one answer
MODELS = {
    "sonnet": {"id": "claude-sonnet-5-5", "max_tokens": 16000},
    "opus":   {"id": "claude-opus-5-5",   "max_tokens": 16000},
    "fable":  {"id": "claude-fable-5-2",  "max_tokens": 16000},
}
DEFAULT = "opus"

# The effort level sent with every question (the API's output_config.effort).
# Sonnet and Fable use "high" when nothing is sent; Opus would use "medium".
EFFORT = "high"

NO_TEXT = {
    "refusal": ("The model declined to answer this question (stop reason: refusal). "
                "Nothing is wrong with the app. Ask it another way, or choose another model."),
    "max_tokens": ("The model used up its output limit before it wrote an answer. "
                   "Ask again, or choose another model."),
}
REFUSED_AFTER_TEXT = ("\n\n**The model stopped here: it declined to go on (stop reason: refusal). "
                      "Treat the answer above as incomplete.**")


def pick(choice):
    """The model ID and the output limit for a button's name.

    Any value that is not one of the names in MODELS gets the default, as
    the app has always done for a value it does not know.
    """
    model = MODELS.get(choice) if isinstance(choice, str) else None
    if model is None:
        model = MODELS[DEFAULT]
    return model["id"], model["max_tokens"]


# A local model's value in the picker: this prefix and the model's name.
LOCAL_PREFIX = "local:"


class NotSetUp(Exception):
    """The page asked for a local model that is not ticked on the Settings page."""


def route(choice, local_models):
    """Where a question goes.

    ("local", name, None) for "local:NAME" when NAME is one of the ticked
    local_models; ("anthropic", model ID, output limit) for anything else,
    exactly as pick() gives it. A local model that is not ticked raises
    NotSetUp: a question meant for a free local model never goes to a paid
    one instead.
    """
    if isinstance(choice, str) and choice.startswith(LOCAL_PREFIX):
        name = choice[len(LOCAL_PREFIX):]
        if name and name in local_models:
            return "local", name, None
        raise NotSetUp("The local model %s is not set up. Tick it on the Settings page, "
                       "or choose another model." % (name or "(no name)"))
    model_id, max_tokens = pick(choice)
    return "anthropic", model_id, max_tokens


def _field(block, name):
    if isinstance(block, dict):
        return block.get(name)
    return getattr(block, name, None)


def reply_text(response):
    """The answer text of one API reply.

    The text blocks are joined in their order; blocks of any other type
    (thinking, for one) are passed over. A reply with no text at all gives
    one plain sentence that says why, so the page never shows an empty
    answer or an error for it. A reply that was refused part-way keeps its
    text and gets one line that says so.
    """
    parts = []
    for block in _field(response, "content") or []:
        if _field(block, "type") == "text":
            text = _field(block, "text")
            if isinstance(text, str):
                parts.append(text)
    text = "".join(parts)
    reason = _field(response, "stop_reason")
    if not text.strip():
        return NO_TEXT.get(reason, "The model returned no text (stop reason: %s)." % reason)
    if reason == "refusal":
        return text + REFUSED_AFTER_TEXT
    return text
