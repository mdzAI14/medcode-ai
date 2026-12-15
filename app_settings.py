"""Settings: the values MedCode AI opens on, kept in one small file.

What this module keeps (in SETTINGS_FILE):

- format, role, model: what the coding assistant on the main page opens on,
  and what it goes back to with New Case (the model may be one of the three
  Anthropic models or a local model ticked on the Settings page, see
  providers.py; a local model that is no longer ticked gives the default);
- effort: the effort that the Pipeline page's box for a note starts on, and
  the effort that the box under an answer sends.

The two money limits of "Run a note" are not kept here: pipeline_run.py
keeps them in its runs folder, and the Settings page shows and saves them
through that module, so that the page and the Pipeline page show one value.

The file is settings.json beside this module unless the environment
variable MEDCODE_SETTINGS_FILE names another; git ignores it. Without a
file, every value is its default (the app as it was before this module).
A file that cannot be read also gives the defaults, and the Settings page
says so; the app itself is never stopped by it.

No network, no model call, nothing but the standard library and three of
this app's own modules (for the values that may be chosen).
"""

import json
import os
from pathlib import Path

FILE_ENV = "MEDCODE_SETTINGS_FILE"
FILE_DEFAULT = Path(__file__).resolve().parent / "settings.json"

# The values the main page offers, in the order of its buttons.
FORMATS = ("full", "quick", "checklist", "denial")
ROLES = ("outpatient", "inpatient", "auditor")
KEYS = ("format", "role", "model", "effort")


class Refused(Exception):
    """The settings were not saved. The message says why."""


def choices():
    """{key: the values that may be chosen}, in the order the page shows them."""
    import model_select
    import pipeline_run
    import providers
    models = tuple(model_select.MODELS) + tuple(providers.choice(m) for m in providers.models())
    return {"format": FORMATS, "role": ROLES, "model": models,
            "effort": tuple(pipeline_run.EFFORTS)}


def defaults():
    """The value of each setting when none was saved: the app as it was."""
    import model_select
    import pipeline_run
    return {"format": "full", "role": "outpatient", "model": model_select.DEFAULT,
            "effort": pipeline_run.EFFORT_DEFAULT}


def path():
    raw = os.environ.get(FILE_ENV, "").strip()
    return Path(raw).expanduser() if raw else FILE_DEFAULT


def load():
    """(values, problem). values holds every key: the saved value where it is
    one that may be chosen, else the default. problem is "" or one sentence
    for the Settings page about what could not be read."""
    values, allowed = defaults(), choices()
    p = path()
    if not p.exists():
        return values, ""
    try:
        with open(p, encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = None
    if not isinstance(saved, dict):
        return values, "The saved settings cannot be read, so the defaults are shown. Save them again."
    bad = sorted(k for k in saved if k not in KEYS or not isinstance(saved[k], str)
                 or saved[k] not in allowed[k])
    for key in KEYS:
        if key in saved and key not in bad:
            values[key] = saved[key]
    if bad:
        return values, ("Some saved settings cannot be read (%s); the defaults are used for them. "
                        "Save them again." % ", ".join(bad))
    return values, ""


def start_values():
    """What the pages open on. Never raises: on any failure, {} (a page then
    keeps its own built-in values)."""
    try:
        return load()[0]
    except Exception:
        return {}


def check(form):
    """The four values from a form, each one checked, or Refused."""
    allowed, out = choices(), {}
    names = {"format": "output format", "role": "coder role", "model": "model", "effort": "effort"}
    for key in KEYS:
        value = form.get(key)
        if not isinstance(value, str) or value not in allowed[key]:
            raise Refused("Choose the %s: %s." % (names[key], ", ".join(allowed[key])))
        out[key] = value
    return out


def save(values):
    """Write the four checked values (from check) in one step, and return them."""
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fresh = p.with_name(p.name + ".new")
    fresh.write_text(json.dumps({k: values[k] for k in KEYS}, sort_keys=True, indent=2) + "\n",
                     encoding="utf-8")
    os.replace(fresh, p)
    return values
