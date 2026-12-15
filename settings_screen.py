"""Settings screen: one page, /settings, for the values the app opens on.

It shows where the API key comes from and takes a new one (app_keys.py),
and the local model server (providers.py): its address, the models it
offers (read from the server when asked) and the ones ticked for the main
page's model picker, and its context length. Then it shows and saves, in
one form with one Save button:

- for the coding assistant on the main page: the output format, the coder
  role and the model it opens on (app_settings.py keeps them);
- for "Run a note" on the Pipeline page: the effort a run starts on
  (app_settings.py), and the two money limits, for one note and for one
  month (pipeline_run.py keeps them, beside the runs).

Every value is checked before anything is saved; one value that cannot be
taken means nothing is saved, and the page says which and why. A form sent
by another site's page is refused, as on the Pipeline page.

The blueprint also gives every page of the app four names: medcode_start (the
values the main page opens on), settings_url (the address of this page), and
local_models and local_here (the ticked local models, and whether the local
server's address is this machine). The main page reads the first when it
opens and puts the local models into its model picker; both pages show a
link to this one when settings_url is there.

No model call. The one network request is the button that asks the local
server for its list of models (and Check of the key, in app_keys.py).
"""

from flask import Blueprint, current_app, redirect, render_template, request, url_for

import app_keys
import app_settings
import providers

bp = Blueprint("settings_screen", __name__)

LABELS = {
    "format": {"full": "Full detail", "quick": "Quick codes", "checklist": "Checklist",
               "denial": "Denial risk"},
    "role": {"outpatient": "Outpatient", "inpatient": "Inpatient", "auditor": "Auditor"},
    "model": {"sonnet": "Sonnet", "opus": "Opus", "fable": "Fable"},
    "effort": {"high": "high", "medium": "medium (as the stored run was measured)"},
}


@bp.app_context_processor
def _for_every_page():
    try:
        url = url_for("settings_screen.settings_page")
    except Exception:
        url = None
    try:
        local = providers.load()[0]
        local_models, local_here = list(local["models"]), providers.on_this_machine(local["url"])
    except Exception:
        local_models, local_here = [], True
    return {"medcode_start": app_settings.start_values(), "settings_url": url,
            "local_models": local_models, "local_here": local_here}


def _home_url():
    return url_for("index") if "index" in current_app.view_functions else None


def _key_rows():
    rows = []
    for provider, info in app_keys.PROVIDERS.items():
        where, tail = app_keys.where(provider)
        rows.append({"provider": provider, "label": info["label"], "where": where, "tail": tail})
    return rows


def _local_rows(local, offered):
    """The tick boxes of the local section: the models the server offered
    when asked, then any ticked model it did not offer."""
    names = list(offered or []) + [m for m in local["models"] if m not in (offered or [])]
    return [{"name": n, "ticked": n in local["models"], "offered": offered is None or n in offered}
            for n in names]


def _page(values=None, month_text=None, note_text=None, problem="", saved=False, status=200,
          key_note="", key_ok=False, key_problem="", local=None, offered=None, local_note="",
          local_problem=""):
    import pipeline_run
    stored, settings_problem = app_settings.load()
    saved_local, local_read_problem = providers.load()
    local = dict(saved_local, **(local or {}))
    labels = dict(LABELS, model=dict(LABELS["model"], **{
        providers.choice(m): m + " (local)" for m in saved_local["models"]}))
    limits_problem = ""
    try:
        note_usd, month_usd = pipeline_run.caps()
    except pipeline_run.Refused as exc:
        note_usd = month_usd = None
        limits_problem = str(exc)
    shown = dict(stored, **(values or {}))
    if month_text is None:
        month_text = "" if month_usd is None else "%.2f" % month_usd
    if note_text is None:
        note_text = "" if note_usd is None else "%.2f" % note_usd
    return render_template(
        "settings.html", values=shown, choices=app_settings.choices(), labels=labels,
        month_text=month_text, note_text=note_text,
        month_max=pipeline_run.MONTH_USD_MAX, note_min=pipeline_run.NOTE_USD_MIN,
        note_max=pipeline_run.NOTE_USD_MAX, problem=problem, saved=saved,
        settings_problem=settings_problem, limits_problem=limits_problem,
        key_rows=_key_rows(), key_note=key_note, key_ok=key_ok, key_problem=key_problem,
        key_done={"saved": "The key is saved.", "removed": "The key saved on this page is removed."}
        .get(request.args.get("key"), ""),
        local=local, local_rows=_local_rows(local, offered), local_here=providers.on_this_machine(local["url"]),
        local_note=local_note, local_problem=local_problem or local_read_problem,
        local_done="The settings of the local model server are saved." if request.args.get("local") == "saved" else "",
        local_max=providers.MAX_MODELS, context_min=providers.CONTEXT_MIN, context_max=providers.CONTEXT_MAX,
        url_default=providers.URL_DEFAULT,
        home_url=_home_url(), pipeline_url=url_for("pipeline_screen.pipeline_list")
        if "pipeline_screen.pipeline_list" in current_app.view_functions else None), status


@bp.route("/settings")
def settings_page():
    return _page(saved=request.args.get("saved") == "1")


@bp.route("/settings", methods=["POST"])
def settings_save():
    """Check every value of the form, then save them all, or none."""
    import pipeline_run
    from pipeline_screen import _from_this_app
    form = request.form
    typed = {k: form.get(k) for k in app_settings.KEYS if isinstance(form.get(k), str)}
    month_text, note_text = form.get("month_usd", ""), form.get("note_usd", "")
    try:
        if not _from_this_app():
            raise app_settings.Refused("The request did not come from this app's own page.")
        values = app_settings.check(form)
        month_usd, note_usd = pipeline_run.check_limits(month_text, note_text)
    except (app_settings.Refused, pipeline_run.Refused) as exc:
        allowed = app_settings.choices()
        kept = {k: v for k, v in typed.items() if v in allowed[k]}
        return _page(values=kept, month_text=month_text, note_text=note_text,
                     problem=str(exc), status=400)
    app_settings.save(values)
    pipeline_run.save_limits(month_usd, note_usd)
    return redirect(url_for("settings_screen.settings_page", saved="1"), code=303)


@bp.route("/settings/key")
@bp.route("/settings/local")
def settings_back():
    """These addresses take only the forms' POST; opened by their address they lead to the page."""
    return redirect(url_for("settings_screen.settings_page"), code=303)


@bp.route("/settings/local", methods=["POST"])
def settings_local():
    """Ask the local server for its models (nothing is saved), or save the
    local server's address, the ticked models and its context length."""
    from pipeline_screen import _from_this_app
    form, action = request.form, request.form.get("action", "")
    typed = {"url": form.get("url", ""), "context": form.get("context", ""),
             "models": form.getlist("model")}
    shown = dict(typed, models=[m for m in typed["models"] if isinstance(m, str)])
    if not _from_this_app():
        return _page(local_problem="The request did not come from this app's own page.", status=400)
    if action not in ("list", "save"):
        return _page(local_problem="That is not something this page does.", status=400)
    try:
        url = providers.check_url(typed["url"])
    except providers.Refused as exc:
        return _page(local=shown, local_problem=str(exc), status=400)
    if action == "list":
        ok, found = providers.list_models(url)
        if not ok:
            return _page(local=dict(shown, url=url), local_problem=found, status=200)
        note = "The server at %s offers %d model(s). Tick the ones the coding assistant may use, then Save." % (url, len(found))
        return _page(local=dict(shown, url=url), offered=found, local_note=note)
    try:
        providers.save({"url": url, "models": typed["models"], "context": typed["context"]})
    except providers.Refused as exc:
        return _page(local=shown, local_problem=str(exc), status=400)
    return redirect(url_for("settings_screen.settings_page", local="saved"), code=303)


@bp.route("/settings/key", methods=["POST"])
def settings_key():
    """Save, check or remove the API key of one provider. The key typed is
    never put into a page, a message or a log."""
    from pipeline_screen import _from_this_app
    provider, action = request.form.get("provider", ""), request.form.get("action", "")
    if not _from_this_app():
        return _page(key_problem="The request did not come from this app's own page.", status=400)
    if provider not in app_keys.PROVIDERS or action not in ("save", "check", "remove"):
        return _page(key_problem="That is not something this page does.", status=400)
    if action == "check":
        ok, sentence = app_keys.check(provider)
        return _page(key_note=sentence, key_ok=ok)
    if action == "remove":
        app_keys.remove(provider)
        return redirect(url_for("settings_screen.settings_page", key="removed"), code=303)
    try:
        app_keys.save(provider, request.form.get("key", ""))
    except app_keys.Refused as exc:
        return _page(key_problem=str(exc), status=400)
    return redirect(url_for("settings_screen.settings_page", key="saved"), code=303)
