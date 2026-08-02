# Reverse Crosswalk Design — dx → covered procedures

**Status:** DESIGN APPROVED, UNBUILT. This is a build spec for a future session; no code in `mednec.py` or `app.py` implements it yet as of this writing (2026-07-30).
> CORRECTION (2026-07-30): BUILT. determine_covered_procedures() in mednec.py and route /api/mednec/reverse in app.py implemented and verified live this session; regression eval/test_reverse_crosswalk.py passing 4/4. Original UNBUILT status above retained for history.
> CORRECTION (2026-07-31): FRONTEND BUILT. A standalone "Covered Procedures Lookup" panel was added
> to templates/index.html this session, wiring the shipped POST route (literal name /api/mednec/reverse
> — supersedes the "(name TBD)" placeholder still shown in §9 above). The panel is toggled by a
> muted-blue chip in the focus-chips row (bright blue when open), opening a dx input + results block.
> DIVERGENCE FROM §7: §7 envisioned a full pill-layout / bidirectional-expand redesign before UI
> exposure, keyed to a 21-citation reference width. Shipped instead: a flat CPT-pill list with a
> progressive-disclosure toggle (15 shown + "+N more / show less"). Verified live against the real
> wide case A04.3 (172 covered CPTs, ~8x the reference) plus narrow E11.9 (17) and not-found ZZZ.9;
> the disclosure pattern handles the fan-out cleanly, so the heavier redesign was judged unnecessary.
> Original §7/§9 text retained above for history (corrections-go-forward).
**Data vintage this spec was written against:** mn_meta data_as_of 2026-07-19, ingested 2026-07-27 (WPS J5 A/B). All counts below verified against the live `mednec.db` during the 2026-07-30 session.
**Companion:** mirrors the existing forward crosswalk in `mednec.py` (`determine_medical_necessity`, `/api/mednec/check`). Read that module first; this spec deliberately reuses its conventions.

---

## 1. Purpose

The forward crosswalk answers: *"given a CPT (and dx context), is it medically necessary / supported?"* The reverse crosswalk answers the coder's other real question: *"given a diagnosis, which procedures does coverage list for it, and under which policy?"* Same tables, same join graph, opposite entry point.

## 2. Reverse join path (all hops index-backed — no migration required)

```
mn_article_dx  (WHERE dx_canonical = ?)      -- entry; idx_dx on dx_canonical
  -> article_id
mn_article     (WHERE status = 'A')          -- active-article filter; PK autoindex
  -> r_lcd_id, lcd_resolved  (parent LCD + citation predicate)
mn_article_cpt (WHERE article_id IN (...))   -- covered CPT union; PK autoindex, article_id leftmost
  -> cpt_code
mn_lcd         (lcd_id IN (...))             -- citation titles; status NOT filtered (see §5)
```

Verified index coverage: `idx_dx` on `mn_article_dx(dx_canonical)` exists (built at ingest, symmetric with `idx_cpt` on `mn_article_cpt(cpt_code)`). Every subsequent hop rides a PK autoindex with `article_id` leftmost. **No new index and no schema change is needed in either direction.**

## 3. Coverage semantics

Input: one diagnosis code (dotted or undotted, any case).
Output: the set of CPT codes listed by any **active** article that lists that dx, plus the set of parent LCDs to cite.

- An article "covers" the dx if a row exists in `mn_article_dx` with the canonicalized dx and that article's `status = 'A'`.
- The covered-procedure set is the DISTINCT union of `cpt_code` across all such articles.
- Citation is the set of parent LCDs (`r_lcd_id`) of those articles, subject to the citation predicate in §8, rendered as L-numbers (see §5).

This is a UNION model, matching the forward direction. Per-CPT-line dx strictness is explicitly **not** in scope — the source data carries no per-line dx↔CPT linkage (a known, data-blocked future refinement, unchanged by this design).

## 4. Canonicalization (the asymmetric trap — do not reuse the CPT canonicalizer)

`mednec.py` has two canonicalizers and they differ on purpose:
- `_canon_dx`  — uppercases **and strips dots** (matches `dx_canonical` storage).
- `_canon_cpt` — uppercases only.

The reverse endpoint takes a **dx** as input, so it MUST run the input through `_canon_dx` before comparing to `dx_canonical`. Using `_canon_cpt` (or no stripping) would silently miss every dotted input (e.g. `M16.12` would never match stored `M1612`). `dx_source` retains the dotted form and is the correct field for display/audit echo, never for matching.

## 5. Status filtering (mirror the forward rule exactly)

- Filter `status = 'A'` on **`mn_article` only** — never on `mn_lcd`. This reproduces the forward query's behavior: 95 `mn_lcd` rows are `status='P'` and remain reachable through citation lookup by design. The reverse must not add an `mn_lcd` status filter.
- 13 `mn_article` rows are `status='P'` and are therefore inert in both directions — correct.
- L-numbers are derived as `"L" + lcd_id`. `mn_lcd.display_id` is unusable and must not be read: its non-emptiness correlates exactly with status (empty in all 852 status='A' rows, populated in all 95 status='P' rows), so it is never available for the active LCDs a citation would name.
- **Proposed-policy citations are possible and this is intentional (faithful to forward).** The citation lookup applies no `mn_lcd` status filter, so a resolved `r_lcd_id` pointing at a status='P' row will cite a *proposed* policy. This matches existing forward behavior; the mirror is faithful. Stated explicitly here rather than left implicit.

## 6. The defensive empty-set guard (build it now, though it can't fire on this vintage)

The forward direction guards the CPT-only-article case: an article with CPTs but zero dx yields an empty covered-dx set, which resolves to `no_policy`, **never** `not_supported` (mednec.py safety rule). The reverse analogue is a **dx-only article** (dx rows, zero CPT): it would yield an empty covered-*procedure* set.

On the current vintage that count is **0** — all 128 dx-bearing articles also carry CPTs (`with_dx = 128`, `with_both = 128`), so the reverse empty-set branch is unreachable today. **Build the guard anyway.** It is cheap, and a future MCD vintage or the deferred multi-MAC load could introduce dx-only articles; without the guard, such a dx would silently resolve to a bare "no procedures" that a coder could misread as "not covered." Symmetric with the forward safety rule, and consistent with the north star (a silent wrong answer is the most expensive failure).

Rule: empty covered-procedure set with ≥1 matching active article → an explicit `no_procedures_listed` state, distinct from "dx not found in any article."

## 7. Fan-out characteristics (a UI concern, not a query concern)

Reverse fan-out is structurally wider than forward. Forward keys on one of 1,784 distinct CPTs; reverse keys on one of **19,856 distinct dx** spread over only **128 articles**, so a single common dx can pull a large article set and, through it, a large CPT union.

- Query cost is bounded and safe: the `article_id IN (...)` union takes at most **128** bind variables (≤ 128 distinct dx-bearing articles), far under SQLite's variable limit — no chunking needed despite the 36,135-row table.
- **The frontend must expect a wide result.** Precedent: fixture-d produced a 21-citation forward result (July28 session 2) that required a full pill-layout / bidirectional-expand redesign. A reverse result should be assumed at least that wide and the render planned for it before the endpoint is exposed in the UI.

## 8. Reverse query (concrete — mirror forward's citation predicate, mednec.py:85-87, verbatim)

The citation predicate is the part most easily gotten wrong. Query 1 MUST fetch `lcd_resolved`, and the citation set MUST filter on BOTH `lcd_resolved == 1` AND a truthy `r_lcd_id` — mirroring forward's `if row[2] == 1 and row[1]` (mednec.py:86). Two live footguns this guards against on the current vintage:
- 66 articles carry a non-empty but DANGLING r_lcd_id (52 distinct lcd_ids absent from mn_lcd); citing them fabricates L-numbers for policies not in the snapshot.
- 12 articles store r_lcd_id as EMPTY STRING (not NULL); an `is not None` check passes '' and emits a bare "L". Use a truthiness check.

```
dx = _canon_dx(raw_dx_input)

# 1. active articles listing this dx — fetch lcd_resolved for the citation predicate
rows = con.execute(
    "SELECT DISTINCT ad.article_id, a.r_lcd_id, a.lcd_resolved "
    "FROM mn_article_dx ad "
    "JOIN mn_article a ON a.article_id = ad.article_id "
    "WHERE ad.dx_canonical = ? AND a.status = 'A'",
    (dx,)
).fetchall()

if not rows:
    return { ... "state": "dx_not_found" ... }

article_ids = [r[0] for r in rows]
# citation predicate mirrors forward mednec.py:86 — resolved AND truthy r_lcd_id
lcd_ids = sorted(
    { r[1] for r in rows if r[2] == 1 and r[1] },
    key=lambda x: int(x)                         # numeric sort, mirrors mednec.py:87
)
# articles whose citation is missing/dangling get caveated (policy_not_nameable),
# never a fabricated L-number — see forward :83-105.

# 2. covered CPT union
ph = ",".join("?" * len(article_ids))
cpts = con.execute(
    f"SELECT DISTINCT cpt_code FROM mn_article_cpt WHERE article_id IN ({ph})",
    article_ids
).fetchall()

if not cpts:
    return { ... "state": "no_procedures_listed" ... }   # §6 guard

# 3. citation: render lcd_ids as "L"+id, pull titles from mn_lcd (NO status filter, §5).
#    Any matched article lacking a citable LCD -> policy_not_nameable caveat, not a fake cite.
```

## 9. Module + endpoint contract

- New function in `mednec.py`, e.g. `determine_covered_procedures(dx)`, returning a dict in the same shape family as the forward determination (a `state`, the covered CPT list, a citation block). Reuse the forward module's connection open/close and parameterization verbatim.
- New route `/api/mednec/reverse` (name TBD) in `app.py`, a ~20-line validate-and-delegate mirror of `/api/mednec/check` (app.py:1194-1214): `request.get_json() or {}`, two type guards returning `{"error": ...}, 400`, then `jsonify(...)` of the module dict. No response envelope, matching the existing route's shape.

## 10. Out of scope / forward-notes

- **Per-CPT-line dx strictness:** data-blocked (no per-line linkage in source). Not addressed.
- **Multi-MAC:** `contractor_type` is empty across all 2,373 `mn_article_contractor` rows; the single-jurisdiction (WPS J5) assumption holds for this design. A multi-MAC reverse would need contractor scoping — future.
- **`date_retired` loose thread (recorded forward, not chased):** July27 recon (lines 35-36) specified carrying a `date_retired` no-op guard column on `mn_lcd`. It does not appear in the approved schema block (July27:56-68) and is absent from every table in the live DB — dropped between recon and schema with no recorded decision. Not a blocker for this design (reverse doesn't depend on it), noted here so the thread isn't lost.
- Any richer LCD-status modeling must **add a second flag** rather than reinterpret `lcd_resolved` (which intentionally collapses "dangling" and "no r_lcd_id" into 0) — per the standing schema-evolution instruction.
