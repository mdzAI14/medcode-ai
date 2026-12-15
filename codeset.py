"""
codeset.py: the ICD-10-CM code set the coding assistant looks codes up in.

One place for its year, the collection in the vector store that holds it,
the order file ingest.py builds that collection from, and the words the app
uses for it. medcode-eval's pipeline (the Pipeline page) uses the same code
set, so the two give codes of the same year.

Moving to another year is a change here, a new order file under
data/code-descriptions/, a run of ingest.py (which builds the new collection
beside the old one and leaves the old one alone), and a test run.
"""

import re

YEAR = "2027"
SHORT = "FY2027"
LABEL = "ICD-10-CM FY2027 (October 1, 2026 release)"
EFFECTIVE = "October 1, 2026"

# The collection in chromadb/ that ingest.py builds and app.py reads.
COLLECTION = "icd10cm_2027"

# The CDC order file it is built from, under data/code-descriptions/, as the
# CDC distributes it (the same file is in medcode-eval as
# refdata/icd10cm_fy2027/icd10cm_order_2027.txt).
ORDER_FILE = "icd10cm-order-2027.txt"
ORDER_FILE_SHA256 = "38981fb2c1226e2b92393cef7d921d2293494dd184b5ad039dde08e4b364265f"

# The CDC order addenda file of the same release: what changed on the day
# the code set took effect (codesearch.py reads it), under
# data/code-descriptions/ (in medcode-eval as
# refdata/icd10cm_fy2027/icd10cm_order_addenda_2027.txt).
ADDENDA_FILE = "icd10cm-order-addenda-2027.txt"
ADDENDA_FILE_SHA256 = "d64c57ef4534e4f90336decf27a34ba42979c31cd88f6ea923b5b5edd3da6384"

# The code set before this one, as the addenda compare them.
PREVIOUS = "FY2026"

# Rows of the order file: every code, billable or a header.
CODE_COUNT = 98403
BILLABLE_COUNT = 74879

# What every answer saved to the cache before the code set was recorded
# with it was saved under.
BEFORE_RECORDED = "FY2026"

_SHORT_RE = re.compile(r"FY\d{4}")


def saved_under(value):
    """The code set a cached answer was saved under, from its stored value."""
    value = value if isinstance(value, str) else ""
    return value if _SHORT_RE.fullmatch(value) else BEFORE_RECORDED


def note_for_cached(value):
    """
    The note shown with an answer served from the cache: "" when it was saved
    under this code set, otherwise one sentence saying which code set it was
    saved under. The answer's codes are checked against this code set either
    way (validate_codeset_billability in app.py).
    """
    was = saved_under(value)
    if was == SHORT:
        return ""
    return ("Saved under ICD-10-CM %s. The app now uses %s, and the codes of this answer "
            "are checked against %s." % (was, SHORT, SHORT))
