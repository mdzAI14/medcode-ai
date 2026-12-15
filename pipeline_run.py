"""Run a note: one pasted note through medcode-eval's pipeline, under a
spending cap.

The Pipeline screen (pipeline_screen.py) shows the stored run of
medcode-eval's pipeline. This module is the one part of that screen that
calls a model and writes files: it takes a note pasted into the page, runs
medcode-eval's own pipeline on it, and keeps what came out.

What it uses of medcode-eval, unchanged: `medcode_eval.pipeline.run` (the
steps: first answer, rules check, support check with lookups, grounding,
query drafts, record), its model backend and its spending stop. medcode-eval
is found through MEDCODE_EVAL_DIR, as for the rest of the screen, and
nothing is written into it.

Rules, all checked before anything is sent:

- Synthetic notes only. The page asks for a tick; this module refuses
  without it. It cannot tell a synthetic note from a real one, so the rule
  is the user's to keep.
- A note that is one of medcode-eval's test cases is refused: that pipeline
  is not run on its own test set.
- Two limits in US dollars. A note may cost up to the limit for one note
  (the run stops before a request that could pass it; medcode-eval's ledger
  does that), and all notes started in one calendar month together up to
  the monthly limit: a note is not started unless the whole per-note limit
  still fits under what is left of the month. Each limit is the one saved
  on a page (the monthly limit on the Pipeline page or the Settings page,
  0 to MONTH_USD_MAX; the limit for one note on the Settings page,
  NOTE_USD_MIN to NOTE_USD_MAX; both kept in LIMIT_FILE of the runs folder),
  else its setting (MONTH_USD_ENV, NOTE_USD_ENV), else its default
  (MONTH_USD_DEFAULT, NOTE_USD_DEFAULT). A run counts in the month
  it was started in, by this machine's date, noted in its folder before
  anything is sent; a run with no such note counts in the sum of all time
  only.
- One note at a time.
- The effort of a run is one of EFFORTS, chosen on the page. Anything else
  is refused.

The key is this app's own, the one its model buttons use: the key saved on
the Settings page, else the variable KEY_ENV of its environment (app_keys.py).
It is read when a request is made and is never part of a message or a file
of a run.

Everything a run writes goes into one folder per note under RUNS_DIR
(pipeline_runs/ beside this file unless MEDCODE_PIPELINE_RUNS_DIR names
another place); git ignores it.
"""

import datetime
import importlib
import json
import os
import re
import threading
from pathlib import Path

import app_keys
import pipeline_screen as ps

# The settings of medcode-eval's stored run, so that a note run here is
# comparable with the cases the screen shows. Prices are USD per million
# tokens and are what the spending stop counts with.
MODEL = "claude-opus-5-5"
EFFORT = "medium"
MAX_TOKENS = 16000

# The effort is the one setting the page lets the user choose: EFFORT, as
# the stored run was measured, or high. A run at high is not a repeat of
# that measurement, and the page says so. The first of EFFORTS is the one a
# run gets when the page sends no choice.
EFFORTS = ("high", EFFORT)
EFFORT_DEFAULT = EFFORTS[0]
KEY_ENV = "ANTHROPIC_API_KEY"
PRICE_IN = 4.0
PRICE_OUT = 20.0

NOTE_USD_ENV = "MEDCODE_PIPELINE_NOTE_USD"
NOTE_USD_DEFAULT = 0.75
NOTE_USD_MIN = 0.75             # the least the Settings page takes for one note: two
NOTE_USD_MAX = 3.00             # worst-case requests must fit under it, or no note could finish
MONTH_USD_ENV = "MEDCODE_PIPELINE_MONTH_USD"
MONTH_USD_DEFAULT = 5.00
MONTH_USD_MAX = 50.00           # the most the page takes as a monthly limit
LIMIT_FILE = "limit.json"       # in the runs folder: the limits saved on a page
STARTED_FILE = "started.json"   # in a run's folder: the month the run was started in
RUNS_DIR_ENV = "MEDCODE_PIPELINE_RUNS_DIR"
RUNS_DIR_DEFAULT = Path(__file__).resolve().parent / "pipeline_runs"

MIN_CHARS = 40
MAX_CHARS = 20000
RUN_ID = re.compile(r"r\d{4,}")

_LOCK = threading.Lock()
_RUNNING = None     # the id of the note being run now, if any
_TRANSPORT = None   # the tests put a stand-in here; None means the real API


class Refused(Exception):
    """The note was not run. The message says why. Nothing was sent and
    nothing was spent."""


def runs_dir():
    raw = os.environ.get(RUNS_DIR_ENV, "").strip()
    return Path(raw).expanduser() if raw else RUNS_DIR_DEFAULT


def _usd(name, default):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = None
    if value is None or not 0 < value < 1000:
        raise Refused("The setting %s must be a number of US dollars above 0." % name)
    return value


def _today():
    return datetime.date.today()


def this_month():
    """The calendar month of this machine's date, written like 2026-12."""
    return _today().strftime("%Y-%m")


LIMIT_RANGES = {"month_usd": (0.0, MONTH_USD_MAX), "note_usd": (NOTE_USD_MIN, NOTE_USD_MAX)}


def saved_limits():
    """{"month_usd": ..., "note_usd": ...} as saved on a page; either may be
    absent, and {} means that none was saved. A saved file that does not
    hold them raises Refused."""
    path = runs_dir() / LIMIT_FILE
    if not path.exists():
        return {}
    saved = _read_json(path)
    if (not saved or set(saved) - set(LIMIT_RANGES)
            or any(isinstance(v, bool) or not isinstance(v, (int, float))
                   or not LIMIT_RANGES[k][0] <= v <= LIMIT_RANGES[k][1] for k, v in saved.items())):
        raise Refused("The saved limits cannot be read. Save them again on the Settings page.")
    return {k: float(v) for k, v in saved.items()}


def saved_month_usd():
    """The monthly limit saved on a page, or None when none was saved."""
    return saved_limits().get("month_usd")


def _dollars(text, low, high, what, example):
    raw = text.strip() if isinstance(text, str) else ""
    if not re.fullmatch(r"[0-9]{1,3}(\.[0-9]{1,2})?", raw) or not low <= float(raw) <= high:
        raise Refused("%s must be a number of US dollars from %s to %.2f, with at most two "
                      "decimals (for example %s)." % (what, ("%.2f" % low) if low else "0", high, example))
    return float(raw)


def check_limits(month_text, note_text):
    """(the monthly limit, the limit for one note) typed on a page, each one
    checked, or Refused."""
    return (_dollars(month_text, 0.0, MONTH_USD_MAX, "The monthly limit", "10 or 7.50"),
            _dollars(note_text, NOTE_USD_MIN, NOTE_USD_MAX, "The limit for one note", "1 or 1.50"))


def _write_limits(**new):
    """Save the limits given, keeping a saved one that is not given."""
    try:
        current = saved_limits()
    except Refused:
        current = {}
    current.update(new)
    folder = runs_dir()
    folder.mkdir(parents=True, exist_ok=True)
    fresh = folder / (LIMIT_FILE + ".new")
    _write_json(fresh, current)
    os.replace(fresh, folder / LIMIT_FILE)


def set_month_usd(text):
    """Save the monthly limit typed on the page, and return it. Refused, with
    nothing saved, unless it is a number from 0 to MONTH_USD_MAX."""
    value = _dollars(text, 0.0, MONTH_USD_MAX, "The monthly limit", "10 or 7.50")
    _write_limits(month_usd=value)
    return value


def save_limits(month_usd, note_usd):
    """Save both limits (as checked by check_limits) in one step."""
    _write_limits(month_usd=month_usd, note_usd=note_usd)


def caps():
    """(the limit for one note, the limit for one month), in US dollars."""
    saved = saved_limits()
    note_usd = saved["note_usd"] if "note_usd" in saved else _usd(NOTE_USD_ENV, NOTE_USD_DEFAULT)
    month_usd = saved["month_usd"] if "month_usd" in saved else _usd(MONTH_USD_ENV, MONTH_USD_DEFAULT)
    return note_usd, month_usd


def _run_folders(folder):
    if not folder.is_dir():
        return []
    return sorted(d for d in folder.iterdir() if d.is_dir() and RUN_ID.fullmatch(d.name))


def _ledger_total(path):
    """The cost recorded in one ledger file; 0 when there is none. A line
    that cannot be read raises ValueError: the total would not be known."""
    if not path.is_file():
        return 0.0
    total = 0.0
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            cost = json.loads(line)["cost_usd"]
            if isinstance(cost, bool) or not isinstance(cost, (int, float)) or cost < 0:
                raise ValueError("cost_usd is not a number")
            total += float(cost)
    return total


def _month(run_dir):
    """What a run's folder notes as the month the run was started in; None
    for a run with no such note (one made before months were counted)."""
    return (_read_json(run_dir / STARTED_FILE) or {}).get("month")


def spent(folder=None, month=None):
    """What the notes have cost, from their ledgers: all of them, or those
    started in the month given. Every ledger is read either way."""
    folder = runs_dir() if folder is None else folder
    total = 0.0
    try:
        for run_dir in _run_folders(folder):
            cost = _ledger_total(run_dir / "ledger.jsonl")
            if month is None or _month(run_dir) == month:
                total += cost
    except (OSError, ValueError, KeyError, TypeError):
        raise Refused("A ledger file under %s cannot be read, so what has been spent "
                      "is not known. Nothing is run until that is put right." % folder.name)
    return total


def one_space(text):
    return " ".join(text.split())


def which_test_case(root, note, part_b):
    """The id of the medcode-eval test case that the note is, or None. The
    note is that case when, with runs of white space counting as one space
    and letter case ignored, it holds the case's whole note or is a long
    piece of it."""
    mine = one_space(note).casefold()
    for data_dir in ps.PARTS:
        if not (root / data_dir / "cases").is_dir():
            continue
        for case in part_b.load_cases(root / data_dir):
            theirs = one_space(case["note"]).casefold()
            if theirs and (theirs in mine or (len(mine) >= 200 and mine in theirs)):
                return case["id"]
    return None


def next_id(folder):
    numbers = [int(d.name[1:]) for d in _run_folders(folder)]
    return "r%04d" % (max(numbers, default=0) + 1)


def _backend(model, runner, env_file, transport, effort):
    """medcode-eval's model backend with one thing changed: the key comes
    from this app's environment instead of from a .env file."""
    if not callable(getattr(model.ToolBackend, "_headers", None)) or not hasattr(runner, "API_VERSION"):
        raise Refused("This version of medcode-eval is not one this page can run a note with.")

    class AppKeyBackend(model.ToolBackend):
        def _headers(self):
            key = app_keys.get("anthropic")
            if not key:
                raise runner.RemoteAbort("no Anthropic API key in this app")
            return {"x-api-key": key, "anthropic-version": runner.API_VERSION,
                    "content-type": "application/json"}

    # env_file names a file that does not exist: were the change above ever
    # not used, there would be no key rather than another folder's key.
    extra = {} if transport is None else {"transport": transport}
    return AppKeyBackend(MODEL, KEY_ENV, effort=effort, max_tokens=MAX_TOKENS,
                         env_file=str(env_file), **extra)


def _write_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def run_note(text, synthetic, effort=None, transport=None):
    """Run one note at the effort given (None: EFFORT_DEFAULT). Returns the
    id of its run folder, whatever the run's outcome was; the outcome is in
    that folder. Raises Refused when the note is not run at all, and
    ps.EvalNotFound without medcode-eval."""
    if not synthetic:
        raise Refused("Tick the box first: only synthetic notes are run here, never a "
                      "real patient's.")
    note = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(note) < MIN_CHARS:
        raise Refused("The note is too short to code (under %d characters)." % MIN_CHARS)
    if len(note) > MAX_CHARS:
        raise Refused("The note is too long (over %d characters)." % MAX_CHARS)
    if effort is None:
        effort = EFFORT_DEFAULT
    if not isinstance(effort, str) or effort not in EFFORTS:
        raise Refused("Choose the effort for the run: %s." % " or ".join(EFFORTS))
    root = ps.eval_dir()
    note_usd, month_usd = caps()
    folder = runs_dir()
    global _RUNNING
    if not _LOCK.acquire(blocking=False):
        raise Refused("Another note is being run. Wait until it has finished.")
    try:
        month = this_month()
        already = spent(folder, month)
        if already + note_usd > month_usd + 1e-9:
            raise Refused("The limit for this month is reached: %.4f of %.2f USD is spent in %s "
                          "and one note may cost up to %.2f USD. Raise the monthly limit on the "
                          "Pipeline page to go on, or wait for the next month."
                          % (already, month_usd, month, note_usd))
        if not app_keys.get("anthropic"):
            raise Refused("This app has no Anthropic API key. Add one on the Settings page.")
        with ps._no_bytecode():
            pipeline, part_b, _codeinfo = ps._package(root)
            model = importlib.import_module("medcode_eval.pipeline.model")
            spend = importlib.import_module("medcode_eval.run.spend")
            runner = importlib.import_module("medcode_eval.run.runner")
            case_id = which_test_case(root, note, part_b)
            if case_id:
                raise Refused("This note is test case %s of medcode-eval. The pipeline is not "
                              "run on its own test cases." % case_id)
            run_id = next_id(folder)
            run_dir = folder / run_id
            backend = _backend(model, runner, run_dir / "no-such.env",
                               _TRANSPORT if transport is None else transport, effort)
            _RUNNING = run_id
            (run_dir / "cases").mkdir(parents=True)
            _write_json(run_dir / STARTED_FILE, {"month": month})
            (run_dir / "cases" / (run_id + ".md")).write_text(
                "---\nid: %s\norigin: pasted into the Pipeline screen of MedCode AI; "
                "synthetic by the page's rule\n---\n%s\n" % (run_id, note), encoding="utf-8")
            ledger = spend.Ledger(run_dir / "ledger.jsonl", PRICE_IN, PRICE_OUT, note_usd, run_id)
            outcome = {"id": run_id, "model": MODEL, "effort": effort, "note_usd": note_usd,
                       "month": month, "month_usd": month_usd, "status": "failed", "message": ""}
            try:
                pipeline.run(run_dir, run_dir, backend, ledger=ledger)
                if (run_dir / "records" / (run_id + ".json")).is_file():
                    outcome["status"] = "finished"
                elif ledger.stopped:
                    outcome.update(status="stopped_by_limit", message=str(ledger.stopped))
                else:
                    outcome["message"] = "The pipeline ended without a record for the note."
            except runner.RemoteAbort as exc:
                outcome.update(status="aborted", message=str(exc)[:500])
            except Exception as exc:   # whatever went wrong is shown, not raised
                outcome["message"] = ("%s: %s" % (type(exc).__name__, exc))[:500]
            _write_json(run_dir / "outcome.json", outcome)
        return run_id
    finally:
        _RUNNING = None
        _LOCK.release()


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            value = json.load(f)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _state(run_dir):
    """(status, message, record or None, cost or None) of one run folder."""
    outcome = _read_json(run_dir / "outcome.json") or {}
    record = _read_json(run_dir / "records" / (run_dir.name + ".json"))
    status = outcome.get("status") or "interrupted"
    message = outcome.get("message") or ""
    if status == "interrupted" and run_dir.name == _RUNNING:
        status, message = "running", "This note is being run now. Open this page again in a minute."
    elif status == "interrupted":
        message = "The run did not come to an end (the app was stopped while it ran)."
    if record is not None and status == "finished":
        status = record.get("status") or "finished"
        if record.get("error"):
            message = str(record["error"])
    try:
        cost = _ledger_total(run_dir / "ledger.jsonl")
    except (OSError, ValueError, KeyError, TypeError):
        cost = None
    return status, message, record, cost


def _effort(run_dir):
    """The effort a run was made with: what medcode-eval's own run file
    says, else what this module noted beside it, else nothing."""
    settings = (_read_json(run_dir / "run.json") or {}).get("settings")
    value = settings.get("effort") if isinstance(settings, dict) else None
    if not isinstance(value, str):
        value = (_read_json(run_dir / "outcome.json") or {}).get("effort")
    return value if isinstance(value, str) and re.fullmatch(r"[a-z]{1,12}", value) else ""


def _first_line(run_dir):
    try:
        text = (run_dir / "cases" / (run_dir.name + ".md")).read_text(encoding="utf-8")
    except OSError:
        return ""
    body = text.split("\n---\n", 1)[-1].strip()
    line = body.splitlines()[0].strip() if body else ""
    return line[:77] + "..." if len(line) > 80 else line


def overview():
    """What the list page shows: the limits, what is spent this month and in
    all, and the runs, newest first. It reads only; it makes no folder."""
    out = {"model": MODEL, "runs": [], "problem": "", "note_usd": None, "month_usd": None,
           "month": this_month(), "month_spent": None, "month_max": MONTH_USD_MAX,
           "spent": None, "can_run": False, "min_chars": MIN_CHARS, "max_chars": MAX_CHARS,
           "efforts": list(EFFORTS), "effort_default": EFFORT_DEFAULT, "effort_measured": EFFORT}
    folder = runs_dir()
    for run_dir in reversed(_run_folders(folder)):
        status, message, record, cost = _state(run_dir)
        record = record or {}
        out["runs"].append({
            "id": run_dir.name, "status": status, "message": message, "cost": cost,
            "effort": _effort(run_dir), "first_line": _first_line(run_dir),
            "first_codes": record.get("first_codes") or [],
            "final_codes": [f.get("code", "") for f in record.get("final_codes") or []],
            "queries": len(record.get("queries") or [])})
    try:
        out["note_usd"], out["month_usd"] = caps()
        out["spent"] = spent(folder)
        out["month_spent"] = spent(folder, out["month"])
        out["can_run"] = out["month_spent"] + out["note_usd"] <= out["month_usd"] + 1e-9
    except Refused as exc:
        out["problem"] = str(exc)
    return out


def load_run(root, run_id):
    """What the page of one run shows, or None when there is no such run."""
    if not RUN_ID.fullmatch(run_id or ""):
        return None
    run_dir = runs_dir() / run_id
    if not (run_dir / "cases" / (run_id + ".md")).is_file():
        return None
    status, message, record, cost = _state(run_dir)
    with ps._no_bytecode():
        pipeline, part_b, codeinfo = ps._package(root)
        notes = [c["note"] for c in part_b.load_cases(run_dir) if c["id"] == run_id]
        shown = dict(record or {"id": run_id})
        shown["status"] = status
        case = ps._case("", run_id, shown, notes[0] if notes else "", {}, {}, None, pipeline)
        codes = set(case["first_codes"]) | set(case["added"])
        codes.update(f["code"] for f in case["final"])
        codes.update(d.get("code", "") for d in case["dropped"])
        titles, titles_ok = ps._titles(codeinfo, {c for c in codes if c})
    run_file = _read_json(run_dir / "run.json") or {}
    return {"case": case,
            "data": {"titles": titles, "titles_ok": titles_ok,
                     "code_set": (record or {}).get("code_set") or run_file.get("code_set") or ""},
            "run": {"id": run_id, "status": status, "message": message, "cost": cost,
                    "model": run_file.get("model") or MODEL, "has_record": record is not None,
                    "effort": _effort(run_dir), "effort_measured": EFFORT}}
