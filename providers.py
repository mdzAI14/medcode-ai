"""Providers: where a question to the coding assistant goes.

Two providers answer the coding assistant on the main page:

- Anthropic, through its own API library, with the three models of
  model_select.py and the key of app_keys.py, as before.
- A local model server that speaks the OpenAI-compatible Chat Completions
  API (Ollama, LM Studio, the server of llama.cpp and others), at an
  address set on the Settings page; by default Ollama on this machine. It
  needs no key. The models it offers are read from the server's own list
  when the user asks for it on the Settings page, and the user ticks the
  ones the main page offers. No model name is written into this app.

The pipeline is not touched by any of this: it always runs on Anthropic
(pipeline_run.py).

A small local model is for trying the app without a key and for keeping
the text on this machine. It is not for coding that has to be right.

What is kept: the server's address, the ticked models and the server's
context length, in providers.json beside this module (MEDCODE_PROVIDERS_FILE
names another file). Git ignores it. The context length is used for one
thing only: to say on an answer when the server's context was full, since a
server cuts a question that does not fit without saying so.

Nothing but the standard library. The network requests are list_models()
(on the user's click on the Settings page) and ask() (a question). Neither
sends a key.
"""

import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

FILE_ENV = "MEDCODE_PROVIDERS_FILE"
FILE_DEFAULT = Path(__file__).resolve().parent / "providers.json"

LOCAL_PREFIX = "local:"
URL_DEFAULT = "http://127.0.0.1:11434/v1"
CONTEXT_DEFAULT = 4096
CONTEXT_MIN, CONTEXT_MAX = 512, 1048576
MAX_MODELS = 8
MAX_TOKENS = 4096           # the output limit sent with a question
TIMEOUT = 900               # seconds: a small model on a CPU can take minutes
LIST_TIMEOUT = 15
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
LOCAL_NAMES = ("localhost", "127.0.0.1", "::1")

NO_TEXT = {
    "max_tokens": ("The local model used up its output limit before it wrote an answer. "
                   "Ask again, or choose another model."),
}
CUT = ("The local server's context ({context:,} tokens, as set on the Settings page) was full "
       "for this question ({used:,} tokens), so it may have left out part of the question "
       "or of the conversation before it. Treat this answer with care; the README says how "
       "to give the server a longer context.")


class Refused(Exception):
    """A value from the Settings page was not taken. The message says why."""


class Failed(Exception):
    """The local server did not answer. The message says why, in one sentence."""


def path():
    raw = os.environ.get(FILE_ENV, "").strip()
    return Path(raw).expanduser() if raw else FILE_DEFAULT


def defaults():
    return {"url": URL_DEFAULT, "models": [], "context": CONTEXT_DEFAULT}


def load():
    """(values, problem). values holds url, models and context; a value that
    cannot be read is its default, and problem says so in one sentence."""
    values = defaults()
    p = path()
    if not p.exists():
        return values, ""
    try:
        with open(p, encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = None
    if not isinstance(saved, dict):
        return values, "The saved local server settings cannot be read, so the defaults are shown."
    bad = []
    try:
        values["url"] = check_url(saved.get("url", URL_DEFAULT))
    except Refused:
        bad.append("address")
    try:
        values["context"] = check_context(saved.get("context", CONTEXT_DEFAULT))
    except Refused:
        bad.append("context length")
    try:
        values["models"] = check_models(saved.get("models", []))
    except Refused:
        bad.append("models")
    if bad:
        return values, ("Some saved local server settings cannot be read (%s); the defaults are "
                        "used for them." % ", ".join(bad))
    return values, ""


def models():
    """The ticked local models; [] on any failure."""
    try:
        return list(load()[0]["models"])
    except Exception:
        return []


def check_url(text):
    """The server's address, made plain (no trailing slash), or Refused."""
    raw = text.strip() if isinstance(text, str) else ""
    try:
        u = urllib.parse.urlsplit(raw)
        host = u.hostname
        u.port                  # a port that is not a number raises here
    except ValueError:
        u = host = None
    if (u is None or not raw or len(raw) > 200 or u.scheme not in ("http", "https") or not host
            or u.username or u.password or u.query or u.fragment or any(c.isspace() for c in raw)):
        raise Refused("Give the server's address as http://host:port/v1, for example %s." % URL_DEFAULT)
    return urllib.parse.urlunsplit((u.scheme, u.netloc, u.path.rstrip("/"), "", ""))


def check_context(value):
    text = str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    if not text.isdigit() or not CONTEXT_MIN <= int(text) <= CONTEXT_MAX:
        raise Refused("The context length is a whole number of tokens from %d to %d." % (CONTEXT_MIN, CONTEXT_MAX))
    return int(text)


def check_models(names):
    if not isinstance(names, (list, tuple)):
        raise Refused("The models are a list of names.")
    out = []
    for name in names:
        if not isinstance(name, str) or not MODEL_NAME.fullmatch(name):
            raise Refused("A model name can hold letters, digits and . _ : / @ + - only.")
        if name not in out:
            out.append(name)
    if len(out) > MAX_MODELS:
        raise Refused("Tick at most %d models." % MAX_MODELS)
    return out


def save(values):
    """Write checked values (url, models, context) in one step, and return them."""
    clean = {"url": check_url(values["url"]), "models": check_models(values["models"]),
             "context": check_context(values["context"])}
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fresh = p.with_name(p.name + ".new")
    fresh.write_text(json.dumps(clean, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    os.replace(fresh, p)
    return clean


def on_this_machine(url):
    """Whether the address names this machine, so that text sent there stays here."""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in LOCAL_NAMES or host.startswith("127.")


def choice(name):
    """The value the main page sends for a local model."""
    return LOCAL_PREFIX + name


def label(answer_model):
    """How an answer's model is named on the page."""
    if not isinstance(answer_model, str) or not answer_model:
        return "model not recorded"
    if answer_model.startswith(LOCAL_PREFIX):
        return answer_model[len(LOCAL_PREFIX):] + " (local server)"
    return answer_model


def clean_answer_model(value):
    """An answer's model as the page sends it back when a case is saved; "" if it is not one."""
    if not isinstance(value, str):
        return ""
    name = value[len(LOCAL_PREFIX):] if value.startswith(LOCAL_PREFIX) else value
    return value if MODEL_NAME.fullmatch(name) else ""


def may_serve_cached(answer_model, asked):
    """Whether a saved answer may be served from the cache to a question asked
    of the model `asked` (a model ID of Anthropic, or local:NAME). An answer
    saved from a local model is served only to that same local model; any
    other saved answer, and one whose model is not recorded, is served to all."""
    if isinstance(answer_model, str) and answer_model.startswith(LOCAL_PREFIX):
        return answer_model == asked
    return True


def strip_think(text):
    """The answer without the thinking a model writes into it between
    <think> and </think>. Thinking that was cut off before its end tag
    leaves nothing of the answer."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    if "<think>" in text:
        text = text[:text.index("<think>")]
    return text.strip()


def _send(method, url, body, timeout):
    """(status, text) of one request. Addresses on this machine are asked
    directly, never through a proxy of the environment."""
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    handlers = [urllib.request.ProxyHandler({})] if on_this_machine(url) else []
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def _why(text):
    """The server's own reason from an error answer, short and on one line."""
    try:
        data = json.loads(text)
        err = data.get("error") if isinstance(data, dict) else None
        msg = err.get("message") if isinstance(err, dict) else err
    except ValueError:
        msg = text
    msg = " ".join(str(msg or "").split())
    return msg[:200]


def list_models(url, transport=None):
    """(ok, names or one sentence): the models the server offers, in its own order."""
    send = transport or _send
    try:
        status, text = send("GET", url + "/models", None, LIST_TIMEOUT)
    except (OSError, socket.timeout) as exc:
        return False, "The server at %s could not be reached (%s). Is it running?" % (url, type(exc).__name__)
    if status != 200:
        return False, "The server at %s answered with HTTP %d: %s" % (url, status, _why(text))
    try:
        data = json.loads(text)
        names = [m["id"] for m in data["data"]]
    except (ValueError, KeyError, TypeError):
        return False, "The server at %s did not answer with a list of models." % url
    names = [n for n in names if isinstance(n, str) and MODEL_NAME.fullmatch(n)]
    if not names:
        return False, "The server at %s offers no models. Pull or load one there first." % url
    return True, names


def ask(model, system, messages, transport=None):
    """One question to a local model. Returns text, stop_reason ("end_turn"
    or "max_tokens"), usage and note (a sentence for the page, or "").
    Raises Failed with one sentence when the server does not answer."""
    values = load()[0]
    url, context = values["url"], values["context"]
    body = {"model": model, "stream": False, "max_tokens": MAX_TOKENS,
            "messages": [{"role": "system", "content": system}] + list(messages)}
    send = transport or _send
    try:
        status, text = send("POST", url + "/chat/completions", body, TIMEOUT)
    except (OSError, socket.timeout) as exc:
        raise Failed("The local model server at %s could not be reached (%s). Is it running?"
                     % (url, type(exc).__name__))
    if status != 200:
        raise Failed("The local model server at %s answered with HTTP %d: %s" % (url, status, _why(text)))
    try:
        data = json.loads(text)
        first = data["choices"][0]
        content = first["message"].get("content") or ""
        finish = first.get("finish_reason")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise Failed("The local model server at %s gave an answer this app cannot read." % url)
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    stop = "max_tokens" if finish == "length" else "end_turn"
    answer = strip_think(content if isinstance(content, str) else "")
    if not answer:
        answer = NO_TEXT.get(stop, "The local model returned no answer (finish reason: %s)." % finish)
    used = sum(v for v in (usage.get("prompt_tokens"), usage.get("completion_tokens")) if isinstance(v, int))
    note = CUT.format(context=context, used=used) if used >= context else ""
    return {"text": answer, "stop_reason": stop, "usage": usage, "note": note}
