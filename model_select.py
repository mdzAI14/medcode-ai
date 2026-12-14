"""Which model answers a question, and how its reply is read.

The coding assistant's top bar has one button per model. This module holds
what each button stands for (the model ID sent to the Anthropic API and the
output limit of one answer) and reads the answer text out of a reply.

Two things differ between the models, and both are handled here:

- Claude Fable always thinks before it answers. Its thinking counts toward
  the output limit, so Fable gets a higher limit than the other two.
- A reply can hold thinking blocks before its text. The answer is therefore
  taken from the text blocks, wherever they stand, never from "the first
  block".

No network, no model call, nothing but the standard library: app.py makes
the call, this module only says with what and reads what comes back.
"""

# button name -> model ID and output limit (in tokens) of one answer
MODELS = {
    "sonnet": {"id": "claude-sonnet-4-6", "max_tokens": 4500},
    "opus":   {"id": "claude-opus-4-5",   "max_tokens": 4500},
    "fable":  {"id": "claude-fable-5-2",  "max_tokens": 16000},
}
DEFAULT = "sonnet"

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
