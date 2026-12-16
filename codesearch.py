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
   deleted or became a header gets a note naming the header's own billable
   codes and the new codes whose titles match the question.

3. A second look at an answer (second_look). The model often names the
   condition in full in its own answer ("arrhythmogenic right ventricular
   cardiomyopathy") while giving the code it remembers (I42.8, a header since
   October 1, 2026). When an answer gives a code that is not billable in the
   code set, or its own words and the question's hold every word of the title
   of a code new that day which it did not give, second_look returns a
   message for the model listing those codes; app.live_answer asks the model
   once more with it, and the model decides.

4. Codes with a letter in the second place (letter_codes_note). FY2027 adds
   categories such as QA1 (Lynch syndrome is QA1.71); a model that knows only
   older code sets takes such a code for a mistake and sets it aside. The
   prompt, and a second look that offers one, say that they are real.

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
# Words of a title that an answer need not repeat for the title to match it.
FILLER = frozenset({"not", "elsewhere", "classified", "unspecified", "specified", "nec"})
# A header with more billable codes under it than this has none of them listed.
MAX_CHILDREN = 12
# At most this many codes are put to the model in a second look.
MAX_OFFERED = 10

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
        self.letter_codes = [c for c, _, _ in rows if len(c) >= 3 and c[1].isalpha()]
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

    def children(self, code):
        """The billable codes under a code of the order file, in its order."""
        i = self.by_code.get(code)
        if i is None:
            return []
        out = []
        for c, billable, title in self.rows[i + 1:]:
            if not c.startswith(code):
                break
            if billable:
                out.append((c, billable, title))
        return out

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


def _norm(code):
    return (code or "").replace(".", "").strip().upper()


def _question_codes(s, new_codes, question, old_title, k):
    """New billable codes whose titles share a rare word with the question and a
    word with the title of the changed code (so "sinus" in "coronary sinus
    rhythm" does not bring odontogenic sinusitis under I49.8)."""
    old = set(words(old_title))
    return [r for r in s["titles"].search(question, k=40, only=new_codes)
            if s["titles"].rare_shared(question, r[0]) and old & s["titles"].words[s["titles"].by_code[r[0]]]][:k]


def _whole_titles(s, new_codes, seen, skip=()):
    """New billable codes every word of whose title (FILLER aside) is in seen."""
    t = s["titles"]
    out = []
    for c in sorted(new_codes):
        i = t.by_code.get(c)
        if i is None or c in skip:
            continue
        need = t.words[i] - FILLER
        if need and need <= seen:
            out.append(t.rows[i])
    return out


def change_notes(codes, question, k=4):
    """
    One sentence for each answer code that was deleted or became a header on
    the day the code set took effect: a header's own billable codes, then the
    new billable codes whose titles share a rare word with the question and a
    word with the changed code's title. [] when nothing applies.
    """
    s = load()
    if not s["changes"] or not s["titles"]:
        return []
    kinds, titles = s["changes"]
    new_codes = {c for c, kind in kinds.items() if kind in ("new", "became billable")}
    notes = []
    for code in codes:
        nd = _norm(code)
        kind = kinds.get(nd)
        if kind not in ("became header", "deleted", "deleted header"):
            continue
        old = titles[nd][0]
        if kind == "became header":
            head = (f"{dotted(nd)} ({old}) was billable in {codeset.PREVIOUS} and has been a header since "
                    f"{codeset.EFFECTIVE}.")
            kids = s["titles"].children(nd)
            kids = kids if len(kids) <= MAX_CHILDREN else []
            if kids:
                head += (f" Its billable codes in {codeset.SHORT}: "
                         + "; ".join(f"{dotted(c)} {t}" for c, _, t in kids) + ".")
        else:
            head = f"{dotted(nd)} ({old}) was deleted on {codeset.EFFECTIVE}."
            kids = []
        shown = {c for c, _, _ in kids}
        found = [] if kind == "became header" else _whole_titles(s, new_codes, set(words(old)) | set(words(question)))
        found += [r for r in _question_codes(s, new_codes, question, old, k) if r[0] not in shown | {c for c, _, _ in found}]
        found = found[:k]
        if found:
            head += (f" New codes since then whose titles match this question: "
                     + "; ".join(f"{dotted(c)} {t}" for c, _, t in found) + ".")
        elif not kids:
            head += " No new code of that date matches the words of this question; look the condition up."
        notes.append(head)
    return notes


def letter_codes_note():
    """
    One sentence for the model when the order file holds codes with a letter
    in the second place (FY2027: the categories QA0 and QA1): they are real
    codes of the code set. "" when it holds none or is not loaded.
    """
    s = load()
    t = s["titles"]
    if not t or not t.letter_codes:
        return ""
    cats = sorted({c[:3] for c in t.letter_codes})
    kinds = s["changes"][0] if s["changes"] else {}
    new = all(kinds.get(c) in ("new", "new header") for c in t.letter_codes)
    return (f"{codeset.SHORT} also has codes with a letter in the second place, in the "
            f"categor{'y' if len(cats) == 1 else 'ies'} {', '.join(cats)}"
            + (f", all new on {codeset.EFFECTIVE}" if new else "")
            + f": they are real {codeset.SHORT} codes, so do not set one aside for its form.")


def second_look(codes, answer, question):
    """
    None, or {"ask": the message for the model, "offered": [codes]} when the
    answer's DX codes include one that is not billable in the code set, or when
    the words of the answer and the question hold every word (FILLER aside) of
    the title of a code new on the day the code set took effect that the answer
    did not give and that is not in the category of a new code it gave.
    """
    s = load()
    if not s["changes"] or not s["titles"]:
        return None
    t = s["titles"]
    kinds, titles = s["changes"]
    new_codes = {c for c, kind in kinds.items() if kind in ("new", "became billable")}
    given = [_norm(c) for c in codes if _norm(c)]
    if not given:
        return None
    problems, offered = [], {}
    for nd in given:
        i = t.by_code.get(nd)
        if i is not None and t.rows[i][1]:
            continue
        if i is not None:
            problems.append(f"{dotted(nd)} ({t.rows[i][2]}) is a header in {codeset.SHORT}, not a billable code.")
            kids = t.children(nd)
            for c, _, title in kids if len(kids) <= MAX_CHILDREN else []:
                offered.setdefault(c, title)
        elif kinds.get(nd) in ("deleted", "deleted header"):
            problems.append(f"{dotted(nd)} is not a code in {codeset.SHORT}: it was deleted on {codeset.EFFECTIVE}.")
        else:
            problems.append(f"{dotted(nd)} is not a code in {codeset.SHORT}.")
    seen = set(words(answer)) | set(words(question))
    new_cats = {c[:3] for c in given if c in new_codes}
    skip = set(given) | {c for c in new_codes if c[:3] in new_cats}
    for c, _, title in _whole_titles(s, new_codes, seen, skip):
        offered.setdefault(c, title)
    for nd in given:
        if nd in titles and kinds.get(nd) in ("became header", "deleted", "deleted header"):
            for c, _, title in _question_codes(s, new_codes, question, titles[nd][0], 4):
                offered.setdefault(c, title)
    if not problems and not offered:
        return None
    lines = [f"Automatic check of your answer against the {codeset.SHORT} ICD-10-CM code set (effective "
             f"{codeset.EFFECTIVE}). Your own knowledge of ICD-10-CM may be older than {codeset.SHORT}."]
    lines += ["- " + p for p in problems]
    pick = list(offered.items())[:MAX_OFFERED]
    if pick:
        lines.append(f"These {codeset.SHORT} codes may fit what is documented:")
        for c, title in pick:
            m = mark(c)
            lines.append(f"  {dotted(c)}  {title}" + (f"  ({m})" if m else ""))
        lines.append("Read the documentation again. If one of these codes describes the documented condition "
                     "more accurately than a code you gave, give it in place of yours; if your codes are right, "
                     "keep them.")
    else:
        lines.append(f"Find the {codeset.SHORT} code for the documented condition.")
    if any(len(c) >= 2 and c[1].isalpha() for c, _ in pick):
        lines.append(letter_codes_note())
    lines.append("Give no header and no code that is not in the code set. Answer again in full, in the same format "
                 "as before, ending with the CODESET block.")
    return {"ask": "\n".join(lines), "offered": [c for c, _ in pick]}


def second_look_note(first, final, offered):
    """The sentence under an answer that had a second look."""
    a = ", ".join(dotted(c) for c in first) or "no code"
    b = ", ".join(dotted(c) for c in final) or "no code"
    shown = ", ".join(dotted(c) for c in offered)
    shown = f"shown {codeset.SHORT} codes {shown}" if shown else f"told its code is not billable in {codeset.SHORT}"
    if [_norm(c) for c in first] == [_norm(c) for c in final]:
        return f"Second look: {shown}, the model kept {b}."
    return f"Second look: the first answer gave {a}; {shown}, the model now gives {b}."
