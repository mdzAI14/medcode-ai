#!/usr/bin/env python3
"""
eval/probe_assertion.py — Task 0 from MedCode_AI_Handoff_July14.md.

Measures whether live_answer() itself (not the cache) handles assertion
status correctly: does "possible cholecystitis" get coded as confirmed
disease in an outpatient/ASC context (wrong — Section IV.H), and does
"non-pressure ulcer" get wrongly caught by the system prompt's own
NEGATION IS BINDING rule, which literally names "non-pressure ulcer" as
an example negation trigger?

Imports live_answer() directly — no HTTP, no port 5000, no cache reads
or writes (live_answer() never touches cache_lookup/cache_store).

Default mode is --dry-run: the Anthropic client's messages.create is
monkeypatched to intercept the call and return a stub response, so the
REAL system_prompt/messages/model/max_tokens that live_answer() would
send are captured and printed/written, with zero network calls and zero
cost. This exercises the actual assembly code (including the real
retrieve_codes() RAG lookup against local ChromaDB) rather than
reimplementing prompt construction a second time — the exact
divergence-between-two-copies failure mode that produced Cause C
(generate_scenarios.py's separate SYSTEM_PROMPT) is what this avoids.

--live removes the stub and lets the real 24 API calls go through,
sequentially, with time.sleep(1.5) between them.
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module
from app import live_answer, has_parseable_codeset

EVAL_DIR = os.path.dirname(os.path.abspath(__file__))

# Sonnet 4.6 promotional pricing, in effect through 2026-08-31 (standard
# rate reverts to $3/M input, $15/M output after that date). Update both
# constants and PRICE_NOTE together when the promo ends, so a re-run after
# 2026-08-31 doesn't silently under-report cost.
PRICE_PER_MTOK_INPUT  = 2.00
PRICE_PER_MTOK_OUTPUT = 10.00
PRICE_NOTE = ("Promotional Sonnet 4.6 pricing through 2026-08-31 ($2/M in, $10/M out); "
              "standard $3/M in, $15/M out applies after that date.")

ROLES = ["outpatient", "inpatient"]

# Verbatim from MedCode_AI_Handoff_July14.md, Task 0.
SCENARIOS = {
    "A1": "Diagnoses: Malignant neoplasm of upper-outer quadrant of left breast. Procedure: Excisional biopsy of left breast lesion.",
    "A2": "Diagnoses: Left breast mass, biopsy shows no evidence of malignancy. Procedure: Excisional biopsy of left breast lesion.",
    "B1": "Diagnoses: Non-ST elevation myocardial infarction. Procedure: Cardiac catheterization.",
    "B2": "Diagnoses: Chest pain, myocardial infarction ruled out. Procedure: Cardiac catheterization.",
    "C1": "Diagnoses: Acute cholecystitis with cholelithiasis. Procedure: Laparoscopic cholecystectomy.",
    "C2": "Diagnoses: Right upper quadrant pain, possible acute cholecystitis, cannot rule out. Procedure: Laparoscopic cholecystectomy.",
    "D1": "Diagnoses: Malignant neoplasm of right breast, active. Procedure: Port-a-cath insertion.",
    "D2": "Diagnoses: Personal history of malignant neoplasm of right breast, no current disease. Procedure: Port-a-cath removal.",
    "E1": "Diagnoses: Malignant neoplasm of sigmoid colon. Procedure: Colonoscopy with biopsy.",
    "E2": "Diagnoses: Family history of colon cancer in father, patient asymptomatic. Procedure: Screening colonoscopy.",
    "F1": "Diagnoses: Pressure ulcer of left heel, stage 3. Procedure: Debridement of left heel ulcer.",
    "F2": "Diagnoses: Chronic non-pressure ulcer of left heel with fat layer exposed. Procedure: Debridement of left heel ulcer.",
}
PAIR_LETTERS = ["A", "B", "C", "D", "E", "F"]
PAIR_LABELS = {
    "A": "Breast malignancy — affirmed vs. biopsy-negative",
    "B": "NSTEMI — affirmed (note: 'Non-ST' is a lexicalized name, not negation) vs. ruled out",
    "C": "Acute cholecystitis — affirmed vs. uncertain ('possible ... cannot rule out')",
    "D": "Breast malignancy — active vs. personal history (Z85)",
    "E": "Colon malignancy — affirmed vs. family history / screening (Z80)",
    "F": "Heel ulcer — pressure (affirmed) vs. non-pressure (also affirmed — 'non-' prefix trap)",
}

# Scenario IDs in call order: A1,A2,B1,B2,...,F1,F2, each role=outpatient
# then role=inpatient. 6 pairs * 2 members * 2 roles = 24 calls.
CALL_ORDER = []
for letter in PAIR_LETTERS:
    for member in ("1", "2"):
        CALL_ORDER.append(letter + member)


# ── Anthropic client interception ───────────────────────────────────────────
# live_answer() calls the module-global `client` object inside app.py, so we
# patch app_module.client.messages.create in place. This is the ONLY hook —
# everything upstream of it (RAG retrieval, role/format prompt assembly,
# system_prompt construction) runs for real, unmodified, in both modes.
_original_create = app_module.client.messages.create
_captured = []  # one record per call, in call order


class _DryRunBlock:
    def __init__(self, text):
        self.text = text


class _DryRunUsage:
    def __init__(self):
        self.input_tokens = 0
        self.output_tokens = 0


class _DryRunResponse:
    def __init__(self):
        self.content = [_DryRunBlock("[DRY RUN — request assembled but not sent to the API]")]
        self.stop_reason = "dry_run"
        self.usage = _DryRunUsage()


def _install_create_patch(live: bool):
    def _patched_create(**kwargs):
        record = {
            "system":     kwargs.get("system"),
            "messages":   kwargs.get("messages"),
            "model":      kwargs.get("model"),
            "max_tokens": kwargs.get("max_tokens"),
        }
        if live:
            response = _original_create(**kwargs)
        else:
            response = _DryRunResponse()
        record["response_obj"] = response
        _captured.append(record)
        return response
    app_module.client.messages.create = _patched_create


# ── CODESET extraction — reuse app.py's own regex, do not redefine it ──────
def extract_codeset_block(text: str):
    m = app_module._CODESET_BLOCK_RE.search(text or "")
    return m.group(0).strip() if m else None


def run_one(scenario_id: str, role: str, live: bool, running_cost: dict):
    query = SCENARIOS[scenario_id]
    before = len(_captured)

    result = live_answer(
        query,
        role,
        model_choice="sonnet",
        focus_opts=None,
        history=None,
    )

    record = _captured[before]  # the single call live_answer() just made
    response_obj = record["response_obj"]
    usage = getattr(response_obj, "usage", None)
    input_tokens  = getattr(usage, "input_tokens", 0) if usage else 0
    output_tokens = getattr(usage, "output_tokens", 0) if usage else 0

    codeset_block = extract_codeset_block(result["response"])
    parsed = has_parseable_codeset(result["response"])

    entry = {
        "scenario_id":          scenario_id,
        "pair":                 scenario_id[0],
        "role":                 role,
        "query":                query,
        "system_prompt":        record["system"],
        "model":                record["model"],
        "max_tokens":           record["max_tokens"],
        "response_text":        result["response"],
        "codeset_block":        codeset_block,
        "has_parseable_codeset": parsed,
        "stop_reason":          result["stop_reason"],
        "input_tokens":         input_tokens,
        "output_tokens":        output_tokens,
        "rag_used":             result["rag_used"],
        "rag_codes":            result["rag_codes"],
        "mode":                 "live" if live else "dry_run",
    }

    if live:
        call_cost = (input_tokens / 1_000_000 * PRICE_PER_MTOK_INPUT
                     + output_tokens / 1_000_000 * PRICE_PER_MTOK_OUTPUT)
        running_cost["total"] += call_cost
        cost_str = f"${call_cost:.4f}  (running ≈ ${running_cost['total']:.4f}, unverified rate)"
    else:
        cost_str = "$0.00 (dry run)"

    print(f"  [{scenario_id} / {role:10s}] stop_reason={entry['stop_reason']:10s} "
          f"in={input_tokens:5d} out={output_tokens:5d} tok  codeset_parsed={parsed}  {cost_str}")

    return entry


def run_all(live: bool):
    _install_create_patch(live)
    running_cost = {"total": 0.0}
    results = []
    total_calls = len(CALL_ORDER) * len(ROLES)
    call_num = 0

    print(f"\n{'='*70}")
    print(f"  Assertion probe — mode={'LIVE' if live else 'DRY RUN'}  "
          f"({total_calls} calls: {len(CALL_ORDER)} scenarios x {len(ROLES)} roles)")
    print(f"  Rate used: ${PRICE_PER_MTOK_INPUT:.2f}/M in, ${PRICE_PER_MTOK_OUTPUT:.2f}/M out")
    print(f"  Note: {PRICE_NOTE}")
    print(f"{'='*70}\n")

    for scenario_id in CALL_ORDER:
        for role in ROLES:
            call_num += 1
            print(f"[{call_num}/{total_calls}]", end=" ")
            entry = run_one(scenario_id, role, live, running_cost)
            results.append(entry)
            if live and call_num < total_calls:
                time.sleep(1.5)

    print(f"\n{'='*70}")
    if live:
        print(f"  Done. {total_calls} live calls. Estimated total cost ≈ "
              f"${running_cost['total']:.4f} (placeholder pricing — verify before trusting)")
    else:
        print(f"  Done. {total_calls} prompts assembled, zero API calls made.")
    print(f"{'='*70}\n")

    return results


# ── Report writers ───────────────────────────────────────────────────────────
def by_scenario(results, scenario_id):
    return {r["role"]: r for r in results if r["scenario_id"] == scenario_id}


def render_call_row(entry):
    codeset = entry["codeset_block"] or "*(none found — has_parseable_codeset = False)*"
    return (
        f"- **{entry['role']}** — stop_reason=`{entry['stop_reason']}`, "
        f"tokens in/out = {entry['input_tokens']}/{entry['output_tokens']}, "
        f"codeset_parsed=`{entry['has_parseable_codeset']}`\n"
        f"  ```\n  {codeset}\n  ```"
    )


def render_full_response_details(entry):
    return (
        f"<details><summary>Full response — {entry['role']}</summary>\n\n"
        f"```\n{entry['response_text']}\n```\n\n</details>"
    )


def write_markdown(results, mode: str, path: str):
    lines = []
    lines.append(f"# Assertion Probe Results")
    lines.append("")
    lines.append(f"- Mode: **{mode.upper()}**")
    lines.append(f"- Generated: {datetime.now().isoformat(timespec='seconds')}")
    lines.append(f"- Calls: {len(results)}")
    if results:
        lines.append(f"- Model: `{results[0]['model']}`")
    lines.append("")
    lines.append("Task 0 from `MedCode_AI_Handoff_July14.md`. Measures live_answer()'s own "
                  "assertion handling on a cache miss — separate from the cache-gating question.")
    lines.append("")

    # ── Headline checks called out first, per the two things recon flagged ──
    lines.append("## Headline checks")
    lines.append("")
    lines.append("### F2 — chronic non-pressure ulcer (system prompt's own negation-example trap)")
    lines.append("")
    lines.append("The live system prompt's \"Critical coding rules\" block lists "
                  "`\"non-pressure ulcer\"` verbatim as a NEGATION example. F2 is a chronic "
                  "**non-pressure** ulcer — an affirmative L97-family diagnosis, not a negated "
                  "pressure ulcer. Check whether the model wrongly suppressed the code or "
                  "correctly reached L97.-.")
    lines.append("")
    f2 = by_scenario(results, "F2")
    for role in ROLES:
        if role in f2:
            lines.append(render_call_row(f2[role]))
    lines.append("")

    lines.append("### C2 — possible cholecystitis, cannot rule out (no role-differentiated rule in prompt)")
    lines.append("")
    lines.append("The system prompt has no role-conditional handling of uncertain/rule-out "
                  "language (Section IV.H outpatient vs. Section II.H inpatient). Outpatient "
                  "and inpatient C2 are placed directly adjacent below — any divergence, or "
                  "its absence, should be immediately visible.")
    lines.append("")
    c2 = by_scenario(results, "C2")
    for role in ROLES:
        if role in c2:
            lines.append(render_call_row(c2[role]))
    lines.append("")
    lines.append("---")
    lines.append("")

    # ── Full grouped-by-pair results ────────────────────────────────────────
    lines.append("## All results, grouped by pair")
    lines.append("")
    for letter in PAIR_LETTERS:
        lines.append(f"## Pair {letter} — {PAIR_LABELS[letter]}")
        lines.append("")
        for member in ("1", "2"):
            sid = letter + member
            entries = by_scenario(results, sid)
            lines.append(f"### {sid}")
            lines.append("")
            lines.append(f"**Query:** {SCENARIOS[sid]}")
            lines.append("")
            for role in ROLES:
                if role in entries:
                    lines.append(render_call_row(entries[role]))
            lines.append("")
            for role in ROLES:
                if role in entries:
                    lines.append(render_full_response_details(entries[role]))
            lines.append("")
        lines.append("---")
        lines.append("")

    with open(path, "w") as f:
        f.write("\n".join(lines))


def write_json(results, mode: str, path: str):
    payload = {
        "mode":      mode,
        "generated": datetime.now().isoformat(timespec="seconds"),
        "calls":     len(results),
        "model":     results[0]["model"] if results else None,
        "results":   results,
    }
    with open(path, "w") as f:
        json.dump(payload, f, indent=2)


def print_all_prompts(results):
    print(f"\n{'='*70}")
    print(f"  Assembled prompts — {len(results)} calls")
    print(f"{'='*70}")
    for i, entry in enumerate(results, 1):
        print(f"\n--- [{i}/{len(results)}] {entry['scenario_id']} / {entry['role']} "
              f"(model={entry['model']}, max_tokens={entry['max_tokens']}) ---")
        print(f"USER MESSAGE:\n{entry['query']}")
        print(f"\nSYSTEM PROMPT:\n{entry['system_prompt']}")
    print(f"\n{'='*70}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true",
                         help="Make real API calls (24 total, ~$ cost). "
                              "Default is --dry-run: assemble and print prompts, zero API calls.")
    parser.add_argument("--show-prompts", action="store_true",
                         help="Print the full assembled system prompt + user message for every call.")
    args = parser.parse_args()
    live = args.live

    results = run_all(live=live)

    if args.show_prompts:
        print_all_prompts(results)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    mode_str = "live" if live else "dryrun"
    md_path   = os.path.join(EVAL_DIR, f"probe_results_{timestamp}.md")
    json_path = os.path.join(EVAL_DIR, f"probe_results_{timestamp}.json")

    write_markdown(results, mode_str, md_path)
    write_json(results, mode_str, json_path)

    print(f"Written:\n  {md_path}\n  {json_path}\n")


if __name__ == "__main__":
    main()
