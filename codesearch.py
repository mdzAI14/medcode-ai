"""
codesearch.py: two things the coding assistant takes from the CDC's own files
of its code set (codeset.py names them), with no model and no vector store.

1. A search by the words of a question over the titles of every code in the
   order file. The vector store's search goes by meaning; its small embedding
   model places some terms badly (it never found "plantar fasciitis", whose
   codes are new in FY2027, among its first 50). The two searches miss
   different things, so app.retrieve_codes uses both.

2. What changed on the day the code set took effect, from the CDC's order
   addenda file: codes added, deleted, turned from billable into headers, or
   retitled. A model's own knowledge may predate the change, so the list the
   model is given marks these codes, and an answer that gives a code which was
   deleted or became a header gets a note naming the new codes whose titles
   match the question.

Both files are read once, on first use, and only if their sha256 is the one
codeset.py names; otherwise the functions return nothing and the app works as
before. Nothing here writes anything or sends anything anywhere.
"""

import hashlib
import math
import os
import re
import threading

import codeset

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data", "code-descriptions")

# Words that say nothing about which code fits.
STOP = frozenset("""
a an and the of or in on with without to for by at as is was are be been from this that these those it its
what which who whom how when where why code codes icd cm icd10 icd10cm dx diagnosis diagnoses
patient patients pt visit visits encounter outpatient inpatient clinic office presents presented seen
year years old yo month months week weeks day days hour hours time times first steps morning evening night
woman women man men male female boy girl child adult she he her his him they their there here
over under into onto after before during since about per via plan follow up assessment history hpi exam
note notes reports report states state stated noted shows show showing also other than then very
""".split())

TOKEN_RE = re.compile(r"[a-z0-9]+")

# The longest-title penalty: a title that says much more than the question
# ranks below one that says only what was asked.
EXTRA_WORD = 0.15
# A new code is offered under a changed one only if it shares with the
# question at least one word this rare among all titles.
RARE_DF = 200

_lock = threading.Lock()
_state = {"loaded": False, "titles": None, "changes": None}


def dotted(code):
    """M67A02 -> M67.A02; a code of three characters is left as it is."""
    code = (code or "").replace(".", "").strip().upper()
    return code if len(code) <= 3 else code[:3] + "." + code[3:]


def words(text):
    return [w for w in TOKEN_RE.findall((text or "").lower()) if w not in STOP and len(w) > 1]


def _read_checked(path, sha):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    if hashlib.sha256(data).hexdigest() != sha:
        print(f"  ⚠️  codesearch: {path} is not the expected file (sha256) — not used")
        return None
    return data.decode("utf-8", "replace")


def parse_order(text):
    """[(code, billable, long title)] from an order file (the layout ingest.py reads)."""
    rows = []
    for line in text.splitlines():
        if len(line) < 77 or not line[6:13].strip():
            continue
        rows.append((line[6:13].strip(), line[14] == "1", line[77:].strip() or line[16:76].strip()))
    return rows


def parse_addenda(text):
    """
    {code: kind} with kind one of "new" (a new billable code), "new header",
    "became header" (billable before, a header now), "became billable",
    "deleted" (a billable code taken out), "deleted header", "retitled";
    and {code: (old title, new title or "")}.
    """
    events = {}
    for line in text.splitlines():
        for kind in ("Add:", "Delete:", "Revise from:", "Revise to:"):
            if line.startswith(kind) and len(line) > 23:
                code = line[15:23].strip()
                events.setdefault(code, []).append((kind[:-1], line[13], line[84:].strip()))
    kinds, titles = {}, {}
    for code, ev in events.items():
        seen = [(k, f) for k, f, _ in ev]
        if seen == [("Add", "1")]:
            kind = "new"
        elif seen == [("Add", "0")]:
            kind = "new header"
        elif seen == [("Delete", "1"), ("Add", "0")]:
            kind = "became header"
        elif seen == [("Delete", "0"), ("Add", "1")]:
            kind = "became billable"
        elif seen == [("Delete", "1")]:
            kind = "deleted"
        elif seen == [("Delete", "0")]:
            kind = "deleted header"
        elif [k for k, _ in seen] == ["Revise from", "Revise to"]:
            kind = "retitled"
        else:
            continue
        kinds[code] = kind
        titles[code] = (ev[0][2], ev[-1][2] if len(ev) > 1 else "")
    return kinds, titles


class Titles:
    """An index of the words of every title of the order file."""

    def __init__(self, rows):
        self.rows = rows
        self.by_code = {c: i for i, (c, _, _) in enumerate(rows)}
        self.words = [frozenset(words(t)) for _, _, t in rows]
        self.posting = {}
        for i, ws in enumerate(self.words):
            for w in ws:
                self.posting.setdefault(w, []).append(i)
        n = len(rows)
        self.idf = {w: math.log(n / (1 + len(p))) for w, p in self.posting.items()}

    def search(self, text, k=8, skip=(), only=None):
        """The k best titles for the words of text: [(code, billable, title)]."""
        q = set(words(text)) & set(self.idf)
        scores = {}
        for w in q:
            for i in self.posting[w]:
                scores[i] = scores.get(i, 0.0) + self.idf[w]
        ranked = []
        for i, s in scores.items():
            code, billable, title = self.rows[i]
            if code in skip or (only is not None and code not in only):
                continue
            ranked.append((s - EXTRA_WORD * len(self.words[i] - q), not billable, code, i))
        ranked.sort()
        ranked.sort(key=lambda r: -r[0])
        return [self.rows[i] for _, _, _, i in ranked[:k]]

    def rare_shared(self, text, code):
        i = self.by_code.get(code)
        if i is None:
            return False
        return any(len(self.posting[w]) <= RARE_DF for w in self.words[i] & set(words(text)))


def load(order_path=None, addenda_path=None, order_sha=None, addenda_sha=None):
    """Reads both files once (or again, with paths given, as the tests do)."""
    with _lock:
        if _state["loaded"] and order_path is None and addenda_path is None:
            return _state
        order = _read_checked(order_path or os.path.join(DATA_DIR, codeset.ORDER_FILE),
                              order_sha or codeset.ORDER_FILE_SHA256)
        addenda = _read_checked(addenda_path or os.path.join(DATA_DIR, codeset.ADDENDA_FILE),
                                addenda_sha or codeset.ADDENDA_FILE_SHA256)
        _state["titles"] = Titles(parse_order(order)) if order else None
        _state["changes"] = parse_addenda(addenda) if addenda else None
        _state["loaded"] = True
        return _state


def reset():
    with _lock:
        _state.update(loaded=False, titles=None, changes=None)


def ready():
    s = load()
    return {"word_search": s["titles"] is not None, "changes": len(s["changes"][0]) if s["changes"] else 0}


def word_search(text, k=8, skip=()):
    t = load()["titles"]
    return t.search(text, k=k, skip=set(skip)) if t else []


def mark(code):
    """What changed about a code on the day the code set took effect, or ""."""
    ch = load()["changes"]
    kind = ch[0].get((code or "").replace(".", "").upper()) if ch else None
    day = codeset.EFFECTIVE
    return {
        "new": f"new on {day}",
        "new header": f"new header on {day}",
        "became header": f"billable in {codeset.PREVIOUS}, a header since {day}",
        "became billable": f"a header in {codeset.PREVIOUS}, billable since {day}",
        "retitled": f"title changed on {day}",
    }.get(kind, "")


def change_notes(codes, question, k=4):
    """
    One sentence for each answer code that was deleted or became a header on
    the day the code set took effect, with the new billable codes whose titles
    share a rare word with the question. [] when nothing applies.
    """
    s = load()
    if not s["changes"] or not s["titles"]:
        return []
    kinds, titles = s["changes"]
    new_codes = {c for c, kind in kinds.items() if kind in ("new", "became billable")}
    notes = []
    for code in codes:
        nd = (code or "").replace(".", "").strip().upper()
        kind = kinds.get(nd)
        if kind not in ("became header", "deleted", "deleted header"):
            continue
        old = titles[nd][0]
        if kind == "became header":
            head = (f"{dotted(nd)} ({old}) was billable in {codeset.PREVIOUS} and has been a header since "
                    f"{codeset.EFFECTIVE}.")
        else:
            head = f"{dotted(nd)} ({old}) was deleted on {codeset.EFFECTIVE}."
        found = [r for r in s["titles"].search(question, k=40, only=new_codes)
                 if s["titles"].rare_shared(question, r[0])][:k]
        if found:
            head += (f" New codes since then whose titles match this question: "
                     + "; ".join(f"{dotted(c)} {t}" for c, _, t in found) + ".")
        else:
            head += " No new code of that date matches the words of this question; look the condition up."
        notes.append(head)
    return notes
