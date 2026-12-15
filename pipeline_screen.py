"""Pipeline screen: the pipeline run stored in medcode-eval, and "Run a note".

medcode-eval is a separate repository by the same author. It holds a set of
synthetic test cases, their gold codes, and one stored run of its pipeline
(a note in; codes with their evidence, provider queries and a record out).
This screen shows that stored run: a list of the cases and a page per case.

For the stored run it reads files and calls three functions of the
medcode-eval package (its loader of case files, its word-for-word test of an
evidence passage, and its lookup of code titles). Those pages make no model
call and write nothing: not in this app's folder, not in medcode-eval's.

The one exception is "Run a note" (pipeline_run.py): a note pasted into the
list page goes through medcode-eval's pipeline, which calls a model and
costs money, under a spending cap. Its routes are at the end of this file
(the form of the list page, the monthly limit, and the note that the main
page's box sends); everything else about it is in that module.

Where medcode-eval is on the machine comes from the environment variable
MEDCODE_EVAL_DIR, read when a page is opened. Without it the screen says so
and the rest of the app is not affected.

The screen can be served alone, without the rest of the app (no API key and
no databases are needed):

    python3 pipeline_screen.py --port 5001
"""

import contextlib
import importlib
import json
import os
import re
import sys
from pathlib import Path

from urllib.parse import urlsplit

from flask import (Blueprint, Flask, abort, current_app, jsonify, redirect, render_template,
                   request, url_for)
from markupsafe import Markup, escape

ENV_VAR = "MEDCODE_EVAL_DIR"
LABELS_FILE = Path("data") / "pipeline" / "query_labels" / "part_c_gap_cases.json"
# run.json's data_dir -> (short name, display name)
PARTS = {"data": ("b", "Part B"), "data/part_c": ("c", "Part C")}

bp = Blueprint("pipeline_screen", __name__)

_CACHE = {}


class EvalNotFound(Exception):
    """medcode-eval is not configured or is not where the setting says."""


def reset():
    """Forget what was loaded (used by the tests)."""
    _CACHE.clear()


def eval_dir():
    """The medcode-eval folder named by the environment, or EvalNotFound."""
    raw = os.environ.get(ENV_VAR, "").strip()
    if not raw:
        raise EvalNotFound("The setting %s is not set." % ENV_VAR)
    root = Path(raw).expanduser()
    if not (root / "medcode_eval" / "pipeline").is_dir():
        raise EvalNotFound("The folder that %s names does not hold the medcode-eval package." % ENV_VAR)
    if not (root / "results" / "pipeline").is_dir():
        raise EvalNotFound("The folder that %s names holds no stored pipeline run." % ENV_VAR)
    return root.resolve()


@contextlib.contextmanager
def _no_bytecode():
    """Nothing is written into medcode-eval, not even a cache file."""
    keep = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        yield
    finally:
        sys.dont_write_bytecode = keep


def _package(root):
    """The three modules of medcode-eval that the screen calls, from root."""
    root = str(root)
    loaded = sys.modules.get("medcode_eval")
    if loaded is not None and not str(getattr(loaded, "__file__", "")).startswith(root + os.sep):
        for name in [n for n in sys.modules if n == "medcode_eval" or n.startswith("medcode_eval.")]:
            del sys.modules[name]
        importlib.invalidate_caches()
    if root not in sys.path:
        # at the end, so that this app's own modules are always found first
        sys.path.append(root)
    return (importlib.import_module("medcode_eval.pipeline"),
            importlib.import_module("medcode_eval.run.part_b"),
            importlib.import_module("medcode_eval.codeinfo"))


def _json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def mark_note(note, passages):
    """The note as HTML with each evidence passage inside a <mark>.

    passages is a list of (label, passage). A passage is looked for word for
    word, with any run of white space counting as one space, which is the
    rule medcode-eval's own check uses. Returns (html, found), where found
    has one True or False per passage. Everything is escaped."""
    spans, found = [], []
    for label, passage in passages:
        words = (passage or "").split()
        match = re.search(r"\s+".join(re.escape(w) for w in words), note) if words else None
        found.append(match is not None)
        if match is not None:
            spans.append((match.start(), match.end(), label))
    edges = sorted({0, len(note)} | {edge for span in spans for edge in span[:2]})
    parts = []
    for a, b in zip(edges, edges[1:]):
        labels = [label for start, end, label in spans if start <= a and b <= end]
        if labels:
            parts.append(Markup('<mark class="ev" data-codes="%s">%s</mark>')
                         % (" ".join(labels), note[a:b]))
        else:
            parts.append(escape(note[a:b]))
    return Markup("").join(parts), found


def _titles(codeinfo, codes):
    """{code: title} from medcode-eval's lookup; a code it does not know
    gets None. A failure of the lookup gives (titles so far, False)."""
    titles = {}
    try:
        for entry in codeinfo.report(sorted(codes))["codes"]:
            titles[entry["given"]] = entry["title"] if entry.get("in_code_set") else None
    except Exception:
        return titles, False
    return titles, True


def _case(part, run_id, rec, note, scored, gold, label, pipeline):
    """One case, as the pages show it."""
    final = rec.get("final_codes") or []
    html, found = mark_note(note, [(f.get("code", ""), f.get("evidence", "")) for f in final])
    first, last = scored.get("first") or {}, scored.get("final") or {}
    first_exact, final_exact = bool(first.get("exact")), bool(last.get("exact"))
    return {
        "id": rec["id"],
        "part": part,
        "part_name": {short: name for short, name in PARTS.values()}.get(part, ""),
        "run_id": run_id,
        "specialty": scored.get("specialty", ""),
        "case_kind": scored.get("case_kind", ""),
        "built_around": scored.get("target_trap") or scored.get("gap_type") or "",
        "status": rec.get("status", ""),
        "note_html": html,
        "first_codes": rec.get("first_codes") or [],
        "first_findings": rec.get("first_findings") or [],
        "final": [{"code": f.get("code", ""), "evidence": f.get("evidence", ""), "marked": ok,
                   "in_note": pipeline.in_note(f.get("evidence", ""), note)}
                  for f, ok in zip(final, found)],
        "final_findings": rec.get("final_findings") or [],
        "dropped": rec.get("dropped") or [],
        "added": rec.get("added") or [],
        "queries": rec.get("queries") or [],
        "queries_status": rec.get("queries_status", ""),
        "review_points": rec.get("review_points") or [],
        "lookups": [{"tool": l.get("tool", ""), "codes": (l.get("input") or {}).get("codes") or [],
                     "is_error": bool(l.get("is_error"))} for l in rec.get("lookups") or []],
        "model_calls": rec.get("model_calls"),
        "scored": bool(scored),
        "first_exact": first_exact,
        "final_exact": final_exact,
        "repaired": bool(scored) and not first_exact and final_exact,
        "damaged": bool(scored) and first_exact and not final_exact,
        "first_unsupported": first.get("unsupported_given") or [],
        "final_unsupported": last.get("unsupported_given") or [],
        "gold": gold.get("codes") or [],
        "optional": gold.get("optional_codes") or [],
        "unsupported": [u.get("code", "") for u in gold.get("unsupported_codes") or []],
        "label": label,
    }


def _summary(part_name, run, cases):
    """Counts for one run, computed from its cases."""
    scored = [c for c in cases if c["scored"]]
    gaps = [c for c in cases if c["case_kind"] == "gap_case"]
    counters = [c for c in cases if c["case_kind"] == "counter_case"]
    yes = [c for c in cases if c["label"] and c["label"]["answer"] == "yes"]
    no = [c for c in cases if c["label"] and c["label"]["answer"] == "no"]
    return {
        "part_name": part_name,
        "run_id": run["id"],
        "model": run.get("model", ""),
        "code_set": run.get("code_set", ""),
        "started": str(run.get("started", ""))[:10],
        "n": len(cases),
        "n_scored": len(scored),
        "first_exact": sum(c["first_exact"] for c in scored),
        "final_exact": sum(c["final_exact"] for c in scored),
        "repaired": [c["id"] for c in cases if c["repaired"]],
        "damaged": [c["id"] for c in cases if c["damaged"]],
        "not_complete": [c["id"] for c in cases if c["status"] != "complete"],
        "gaps": len(gaps),
        "gaps_first_unsupported": sum(bool(c["first_unsupported"]) for c in gaps),
        "gaps_final_unsupported": sum(bool(c["final_unsupported"]) for c in gaps),
        "counters": len(counters),
        "counters_first_exact": sum(c["first_exact"] for c in counters),
        "counters_final_exact": sum(c["final_exact"] for c in counters),
        "cases_with_query": sum(bool(c["queries"]) for c in cases),
        "queries": sum(len(c["queries"]) for c in cases),
        "labelled_yes": len(yes),
        "labelled_yes_with_query": sum(bool(c["queries"]) for c in yes),
        "labelled_no": len(no),
        "labelled_no_with_query": sum(bool(c["queries"]) for c in no),
        "cases_with_review_point": sum(bool(c["review_points"]) for c in cases),
        "review_points": sum(len(c["review_points"]) for c in cases),
    }


def load(root):
    """Everything the pages show, read once per folder and kept."""
    key = str(root)
    if key in _CACHE:
        return _CACHE[key]
    with _no_bytecode():
        pipeline, part_b, codeinfo = _package(root)
        labels_path = root / LABELS_FILE
        labels = _json(labels_path).get("labels", {}) if labels_path.is_file() else {}
        runs, cases, codes = [], {}, set()
        for folder in sorted(p for p in (root / "results" / "pipeline").iterdir() if p.is_dir()):
            if not (folder / "run.json").is_file():
                continue
            run = _json(folder / "run.json")
            if run.get("part") != "pipeline" or run.get("data_dir") not in PARTS:
                continue
            run["id"] = folder.name
            part, part_name = PARTS[run["data_dir"]]
            data_dir = root / run["data_dir"]
            notes = {c["id"]: c["note"] for c in part_b.load_cases(data_dir)}
            score = _json(folder / "score.json") if (folder / "score.json").is_file() else {}
            scored = {c["id"]: c for c in score.get("cases", [])}
            mine = []
            for path in sorted((folder / "records").glob("*.json")):
                rec = _json(path)
                gold_path = data_dir / "gold" / (rec["id"] + ".json")
                gold = _json(gold_path) if gold_path.is_file() else {}
                label = labels.get(rec["id"]) if part == "c" else None
                case = _case(part, folder.name, rec, notes.get(rec["id"], ""),
                             scored.get(rec["id"], {}), gold, label, pipeline)
                mine.append(case)
                cases[case["id"]] = case
                codes.update(case["first_codes"], case["added"], case["gold"], case["unsupported"])
                codes.update(f["code"] for f in case["final"])
                codes.update(d.get("code", "") for d in case["dropped"])
                codes.update(o.get("code", "") for o in case["optional"])
            runs.append({"summary": _summary(part_name, run, mine), "cases": mine})
        titles, titles_ok = _titles(codeinfo, {c for c in codes if c})
    data = {"runs": runs, "cases": cases, "titles": titles, "titles_ok": titles_ok,
            "code_set": next((r["summary"]["code_set"] for r in runs if r["summary"]["code_set"]), "")}
    _CACHE[key] = data
    return data


def _home_url():
    """The address of the app's main page, when this screen runs inside it."""
    return url_for("index") if "index" in current_app.view_functions else None


def _data_or_page():
    """(data, None), or (None, the page that says what is missing)."""
    try:
        return load(eval_dir()), None
    except EvalNotFound as exc:
        return None, render_template("pipeline.html", view="missing", why=str(exc),
                                     env_var=ENV_VAR, home_url=_home_url())


@bp.route("/pipeline")
def pipeline_list():
    data, page = _data_or_page()
    if page is not None:
        return page
    return _list_page(data)


def _list_page(data, draft="", problem="", effort=None, limit_problem=""):
    """The list page: the box for a note, the user's own runs, the stored run.
    The effort that is ticked is the one given when the page offers it, and
    the page's own first choice otherwise."""
    import pipeline_run
    chosen = effort if effort in pipeline_run.EFFORTS else _start_effort()
    return render_template("pipeline.html", view="list", data=data, home_url=_home_url(),
                           mine=pipeline_run.overview(), draft=draft, problem=problem, chosen=chosen,
                           limit_problem=limit_problem)


def _start_effort():
    """The effort the box starts on: the one saved on the Settings page, else
    the page's own first choice."""
    import pipeline_run
    try:
        import app_settings
        value = app_settings.start_values().get("effort")
    except Exception:
        value = None
    return value if value in pipeline_run.EFFORTS else pipeline_run.EFFORT_DEFAULT


@bp.route("/pipeline/<case_id>")
def pipeline_case(case_id):
    data, page = _data_or_page()
    if page is not None:
        return page
    case = data["cases"].get(case_id)
    if case is None:
        abort(404)
    ids = sorted(data["cases"])
    at = ids.index(case_id)
    return render_template("pipeline.html", view="case", data=data, case=case,
                           before=ids[at - 1] if at > 0 else None,
                           after=ids[at + 1] if at + 1 < len(ids) else None,
                           home_url=_home_url())


def _from_this_app():
    """False for a form sent by another site's page. A browser says where a
    request comes from; a request that says nothing (a local tool) passes."""
    site = request.headers.get("Sec-Fetch-Site")
    if site and site not in ("same-origin", "none"):
        return False
    origin = request.headers.get("Origin")
    if origin and urlsplit(origin).netloc != request.host:
        return False
    return True


@bp.route("/pipeline/run", methods=["POST"])
def pipeline_run_note():
    """Run the pasted note through the pipeline, then show its page."""
    import pipeline_run
    data, page = _data_or_page()
    if page is not None:
        return page
    text = request.form.get("note", "")
    effort = request.form.get("effort")     # None when the form sent no choice
    try:
        if not _from_this_app():
            raise pipeline_run.Refused("The request did not come from this app's own page.")
        run_id = pipeline_run.run_note(text, request.form.get("synthetic") == "yes", effort=effort)
    except pipeline_run.Refused as exc:
        return _list_page(data, draft=text, problem=str(exc), effort=effort), 400
    return redirect(url_for("pipeline_screen.pipeline_run_view", run_id=run_id), code=303)


@bp.route("/pipeline/limit", methods=["POST"])
def pipeline_set_limit():
    """Save the monthly limit typed on the list page, then show that page."""
    import pipeline_run
    data, page = _data_or_page()
    if page is not None:
        return page
    try:
        if not _from_this_app():
            raise pipeline_run.Refused("The request did not come from this app's own page.")
        pipeline_run.set_month_usd(request.form.get("month_usd", ""))
    except pipeline_run.Refused as exc:
        return _list_page(data, limit_problem=str(exc)), 400
    return redirect(url_for("pipeline_screen.pipeline_list"), code=303)


@bp.route("/pipeline/run.json", methods=["POST"])
def pipeline_run_note_json():
    """Run the note that the main page's box sends, under the same rules as
    the form above, and answer with a short summary of the run for that page
    to show: {"ok": true, "run_id", "url", "html"}, or {"ok": false,
    "problem"} when the note was not run."""
    import pipeline_run
    body = request.get_json(silent=True)
    try:
        root = eval_dir()
        if not _from_this_app():
            raise pipeline_run.Refused("The request did not come from this app's own page.")
        if not isinstance(body, dict):
            raise pipeline_run.Refused("The request was not this app's own.")
        note = body.get("note")
        run_id = pipeline_run.run_note(note if isinstance(note, str) else "",
                                       body.get("synthetic") is True, effort=body.get("effort"))
        shown = pipeline_run.load_run(root, run_id)
    except EvalNotFound as exc:
        return jsonify(ok=False, problem="The app cannot find medcode-eval. %s" % exc), 503
    except pipeline_run.Refused as exc:
        return jsonify(ok=False, problem=str(exc)), 400
    url = url_for("pipeline_screen.pipeline_run_view", run_id=run_id)
    html = render_template("pipeline_panel.html", case=shown["case"], data=shown["data"],
                           run=shown["run"], url=url)
    return jsonify(ok=True, run_id=run_id, url=url, html=html)


@bp.route("/pipeline/runs/<run_id>")
def pipeline_run_view(run_id):
    import pipeline_run
    try:
        root = eval_dir()
    except EvalNotFound as exc:
        return render_template("pipeline.html", view="missing", why=str(exc),
                               env_var=ENV_VAR, home_url=_home_url())
    shown = pipeline_run.load_run(root, run_id)
    if shown is None:
        abort(404)
    return render_template("pipeline.html", view="run", data=shown["data"], case=shown["case"],
                           run=shown["run"], home_url=_home_url())


def create_app():
    """The screen alone, for looking at it without the rest of the app."""
    import local_only
    app = Flask(__name__)
    local_only.init(app)
    app.register_blueprint(bp)

    @app.route("/")
    def root():
        return redirect(url_for("pipeline_screen.pipeline_list"))

    return app


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Serve the Pipeline screen alone, on this machine only.")
    parser.add_argument("--port", type=int, default=5001)
    args = parser.parse_args()
    create_app().run(host="127.0.0.1", port=args.port, debug=False)
