"""API keys: the keys the app calls paid models with, kept in one small file.

A key is entered on the Settings page. It is kept in KEYS_FILE (keys.json
beside this module unless MEDCODE_KEYS_FILE names another), which git
ignores and which only the user who runs the app can read (mode 600). A
key saved there takes the place of the one in the environment (.env);
without one, the environment's key is used, as before.

A key is never shown again once it is saved: the page shows where the key
comes from and its last four characters. It is never written to a log, a
run folder or an answer, and it goes to one place only, the provider's API.
check() asks that API for its list of models, which costs nothing, to say
whether the provider takes the key.

No model call. The one network request is check(), on the user's click.
"""

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

FILE_ENV = "MEDCODE_KEYS_FILE"
FILE_DEFAULT = Path(__file__).resolve().parent / "keys.json"

# provider: its name on the page, the environment variable that holds its key
# otherwise, and the free request that tells whether it takes a key.
PROVIDERS = {
    "anthropic": {"label": "Anthropic", "env": "ANTHROPIC_API_KEY",
                  "check_url": "https://api.anthropic.com/v1/models?limit=1",
                  "headers": lambda key: {"x-api-key": key, "anthropic-version": "2023-06-01"}},
}
KEY_FORM = re.compile(r"[A-Za-z0-9_\-.]{20,300}")


class Refused(Exception):
    """The key was not saved. The message says why; it never holds the key."""


def path():
    raw = os.environ.get(FILE_ENV, "").strip()
    return Path(raw).expanduser() if raw else FILE_DEFAULT


def _saved():
    """{provider: key} from the file; {} when there is none or it cannot be read."""
    try:
        with open(path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {p: k for p, k in data.items() if p in PROVIDERS and isinstance(k, str) and KEY_FORM.fullmatch(k)}


def get(provider):
    """The key to call the provider with: the saved one, else the environment's, else ""."""
    return _saved().get(provider) or os.environ.get(PROVIDERS[provider]["env"], "").strip()


def where(provider):
    """("page" | "environment" | "", the key's last four characters or "")."""
    saved = _saved().get(provider)
    if saved:
        return "page", saved[-4:]
    env = os.environ.get(PROVIDERS[provider]["env"], "").strip()
    return ("environment", env[-4:]) if env else ("", "")


def _write(data):
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fresh = p.with_name(p.name + ".new")
    if fresh.exists():
        fresh.unlink()
    fd = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, sort_keys=True, indent=2) + "\n")
    os.replace(fresh, p)
    os.chmod(p, 0o600)


def save(provider, text):
    """Save the key typed on the page for the provider. Refused, with nothing
    saved, unless it looks like a key."""
    if provider not in PROVIDERS:
        raise Refused("There is no such provider.")
    key = text.strip() if isinstance(text, str) else ""
    if not KEY_FORM.fullmatch(key):
        raise Refused("That does not look like an API key (20 to 300 letters, digits, - _ or .). "
                      "Nothing was saved.")
    data = _saved()
    data[provider] = key
    _write(data)


def remove(provider):
    """Forget the key saved on the page for the provider (the environment's stays)."""
    data = _saved()
    if data.pop(provider, None) is not None:
        _write(data)


def check(provider, transport=None):
    """(ok, one sentence): whether the provider takes the key it would be called
    with. Asks for its list of models, which costs nothing."""
    key = get(provider)
    label = PROVIDERS[provider]["label"]
    if not key:
        return False, "There is no %s key to check." % label
    send = transport or _send
    try:
        status = send(PROVIDERS[provider]["check_url"], PROVIDERS[provider]["headers"](key))
    except Exception as exc:                    # the reason, never the key
        return False, "%s could not be reached (%s)." % (label, type(exc).__name__)
    if status == 200:
        return True, "%s takes the key: it answered with its list of models (no cost)." % label
    if status in (401, 403):
        return False, "%s refused the key (HTTP %d)." % (label, status)
    return False, "%s answered with HTTP %d; the key was not confirmed." % (label, status)


def _send(url, headers):
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
