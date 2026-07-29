#!/usr/bin/env python3
"""Accuracy tests for every graph in the app.

Each test recomputes the figure INDEPENDENTLY from the lakehouse — a second path to the
same number — and asserts the app agrees. A test that called the same function it is
testing would only prove the function is deterministic, which is not the question. So the
comparisons here go back to lance and pandas directly wherever it is practical.

Run:  ~/reversing/bri/.venv/bin/python tests/test_charts.py
"""
from __future__ import annotations

import os
import sys
import traceback

import re

import lance
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import data  # noqa: E402

LH = data.LH
FAIL = []


def check(name, got, want, tol=0.0):
    """tol is absolute; 0 means exact."""
    ok = (abs(got - want) <= tol) if isinstance(want, (int, float)) and want is not None else got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}: got {got!r} want {want!r}"
          + (f" (±{tol})" if tol else ""))
    if not ok:
        FAIL.append(name)


def raw(table, cols=None):
    return lance.dataset(f"{LH}/{table}.lance").to_table(columns=cols).to_pandas()


# ---------------------------------------------------------------- Market page
def test_transactions_per_year():
    """The line must be RESIDENTIAL only. It used to sum every typology, so 2025 read
    26,192 against a residential 16,645, the balance being parking spaces."""
    print("\nMarket · residential transactions per year")
    t = raw("re_transactions", ["any", "nombre", "suppressed", "tipologia_desc"])
    res = t[(t.suppressed == False) &
            t.tipologia_desc.fillna("").str.contains("esidencial", case=False)]
    want = int(res[res["any"] == 2025].nombre.sum())
    years, vals = data.tx_by_year()
    check("2025 residential", vals[years.index("2025")], want)
    # and prove the contamination would have been visible
    allt = int(t[(t.suppressed == False) & (t["any"] == 2025)].nombre.sum())
    print(f"  note  all typologies would give {allt:,}, a {allt/want-1:+.0%} inflation")
    check("excludes parking", vals[years.index("2025")] != allt, True)


def test_cedula_line():
    print("\nMarket · cedules granted per year")
    c = raw("bcn_real_estate_certificate_occupancy", ["municipi", "data_resolucio"])
    c = c[c.municipi == "Barcelona"]
    d = pd.to_datetime(c.data_resolucio.astype(str).str.slice(0, 10), errors="coerce").dropna()
    want = int((d.dt.year == 2025).sum())
    got = data.cedula_yearly()
    check("2025 grants", got["granted"][got["years"].index("2025")], want)


def test_absorption():
    """months of inventory = live stock / (transactions per month)."""
    print("\nMarket · absorption")
    a = data.absorption_city()
    check("months = listings / (tx/12)", round(a["listings"] / (a["tx12m"] / 12), 1),
          a["months"], tol=0.05)
    rows = data.absorption_by_barri()
    r = rows[0]
    check(f"barri {r['barri']}", round(r["listings"] / (r["tx12m"] / 12), 1), r["months"], tol=0.05)


def test_leads():
    """prospects per rival listing = (expiring + in process) / listings."""
    print("\nMarket · listing prospects")
    ced = raw("re_cedula_barri", ["codi_barri", "in_process", "expiring"])
    rows = data.listing_leads()
    r = rows[0]
    src = ced[ced.codi_barri == r["codi_barri"]].iloc[0]
    check("expiring matches source", r["expiring"], int(src.expiring))
    check("in_process matches source", r["in_process"], int(src.in_process))
    check("ratio", round((r["expiring"] + r["in_process"]) / r["listed"], 2), r["per_listing"],
          tol=0.01)


# ---------------------------------------------------------------- Heat map
def test_map_barri_ppm2():
    print("\nHeat map · median €/m² by barri")
    cells = data.map_barri("ppm2")
    code, cell = next(iter(cells.items()))
    lf = data._scope(data._t("listings_fact", ("codi_barri", "transaction_type", "property_type",
                                               "price_per_m2", "built_m2")))
    sub = lf[(lf.transaction_type == "sale") & (lf.codi_barri == code)]
    check(f"barri {code} median", cell["value"], round(float(sub.price_per_m2.median()), 1),
          tol=0.6)
    check(f"barri {code} n", cell["n"], len(sub))
    check("min cell size honoured", all(v["n"] >= data.MIN_CELL for v in cells.values()), True)


def test_map_intent_postcode():
    print("\nHeat map · sale intent per postcode")
    pts = data.map_postcode("intent_ratio")
    rows = {r["postcode"]: r for r in data.intent_by_postcode()}
    p = pts[0]
    check(f"{p['postcode']} ratio", p["value"], rows[p["postcode"]]["ratio"], tol=0.01)


# ---------------------------------------------------------------- ACM page
def test_acm_valuation():
    print("\nACM · valuation at 08002")
    v = data.acm_valuation("08002")
    lf = data._t("listings_fact", ("postcode", "transaction_type", "price_per_m2", "built_m2"))
    c = lf[(lf.postcode == "08002") & (lf.transaction_type == "sale") &
           (lf.price_per_m2 > 1000) & (lf.price_per_m2 < 20000) & (lf.built_m2 > 20)]
    check("n comps", v["n_comps"], len(c))
    check("median €/m²", v["median_ppm2"], round(float(c.price_per_m2.median())))
    check("estimate = m² × median", v["estimate"],
          round(v["subject_m2"] * v["median_ppm2"], -3), tol=1000)
    check("IQR low < estimate < high", v["low"] <= v["estimate"] <= v["high"], True)


# ---------------------------------------------------------------- Property page
PK = "3cd3d8f8ea76faa2a5928d25"


def test_competition_set():
    print("\nProperty · competition set")
    c = data.competition_set(PK)
    lf = data._scope(data._t("listings_fact", ("property_key", "codi_barri", "property_type",
                                               "price_per_m2", "built_m2")))
    me = lf[lf.property_key == PK].iloc[0]
    lo, hi = me.built_m2 * 0.75, me.built_m2 * 1.25
    rivals = lf[(lf.codi_barri == me.codi_barri) & (lf.property_type == me.property_type) &
                (lf.built_m2.between(lo, hi)) & (lf.property_key != PK)]
    check("rival count", c["n_rivals"], len(rivals))
    check("rival median", c["rival_median"], int(rivals.price_per_m2.median()))
    check("rank = cheaper + 1", c["rank"],
          int((rivals.price_per_m2 < me.price_per_m2).sum()) + 1)
    check("direction", c["vs_dir"], "above" if me.price_per_m2 > rivals.price_per_m2.median() else "below")


def test_investment_score_bounds():
    print("\nSourcing · investment score")
    s = data.investment_scores()
    vals = [v["score"] for v in s.values()]
    check("all scores within 0-100", min(vals) >= 0 and max(vals) <= 100, True)
    bands = {v["v_band"] for v in s.values()}
    check("verdict bands are the three expected", bands <= {"good", "mid", "bad"}, True)
    # discount sign convention: positive must mean CHEAPER than peers
    v = max(s.values(), key=lambda x: x["disc_pct"])
    check("positive disc_pct means below peers", v["disc_dir"], "below")


def test_decision_reserve():
    print("\nProperty · decision and reserve")
    d = data.investment_decision(PK)
    check("reserve = anchor €/m² × m²", d["reserve"], int(d["anchor_ppm2"] * d["m2"]), tol=1)
    check("gap = reserve - ask", d["gap"], d["reserve"] - d["ask"])
    check("slow barri uses the quartile anchor",
          d["anchor_basis"], "cheapest quarter of peers" if d["slow"] else "peer median")
    check("decision is one of three", d["decision"] in ("Offer", "Investigate", "Pass"), True)


def test_no_fabricated_price_history():
    """No asking-price series exists for the app to plot, so nothing may claim one.

    This used to measure listing_observation directly, and that stopped being the right
    table. An archival idealista backfill now sits in it: 17,892 snapshots of 4,241
    listings spanning 2015 to 2024, tagged crawl_run_id 'archive:*', contract_version 1,
    postcode null throughout, and with rent and sale conflated in one price_per_m2 column
    — the 2021 median there is 19, which is a monthly rent per m2, not a sale price.

    The app does not read any of it. build_listings_fact has an INCLUDE_ARCHIVAL flag,
    it is off, and listings_fact holds only the live crawl. What has to stay true is the
    thing every median on every page depends on: each row plotted was seen in the current
    crawl. If someone turns that flag on, this fails — which is the point, because the
    charts would then be folding a 2015 asking price into a median of today's market
    without a single line of code saying so.
    """
    print("\nGuard · no price history exists to plot")
    o = raw("listing_observation", ["observed_at", "crawl_run_id"])
    arch = o.crawl_run_id.astype(str).str.startswith("archive:")
    print(f"  note  {int(arch.sum()):,} archival observations sit unread in listing_observation")

    lf = data._scope(raw("listings_fact", ["property_key", "property_type", "price_per_m2",
                                           "built_m2", "last_seen_at", "first_seen_at"]))
    seen = pd.to_datetime(lf.last_seen_at.astype(str).str.slice(0, 19), errors="coerce")
    first = pd.to_datetime(lf.first_seen_at.astype(str).str.slice(0, 19), errors="coerce")
    hours = (seen.max() - first.min()).total_seconds() / 3600
    print(f"  note  every plotted row was seen inside {hours:.1f} hours")
    check("plotted rows all come from the current crawl", hours < 24 * 14, True)
    check("no archival column has been switched on",
          "currently_listed" in lf.columns, False)




# ---------------------------------------------------------------- implication lines
def test_chart_notes_arithmetic():
    """The sentences under each chart must agree with the numbers in the chart."""
    print("\nProperty · implication lines")
    n = data.chart_notes(PK)
    c = data.property_charts(PK)
    p = data.property_detail(PK)
    check("a line exists for each of the four charts",
          all(k in n for k in ("bench", "type", "size", "dist")), True)
    # the size line must quote the band this property is actually in
    band = next((k for k, _v, _cnt, mine in c["by_size"] if mine), None)
    check("size line names the property's own band", band in n["size"], True)
    # and the target price it quotes must equal band median x m2
    bv = next((v for _k, v, _cnt, mine in c["by_size"] if mine), None)
    check("size line target = band median × m²", f"{int(bv*p['surface']):,}" in n["size"], True)
    # the distribution line must quote the true percentile
    check("dist line quotes the real percentile", f"{c['pct_rank']}%" in n["dist"], True)


def test_prediction_interval():
    """outside_95 must agree with a fresh 2.5/97.5 computation on the same values."""
    print("\nProperty · 95% prediction interval")
    n = data.chart_notes(PK)
    c = data.property_charts(PK)
    p = data.property_detail(PK)
    s = pd.Series(c["dist"]["values"])
    lo, hi = float(s.quantile(0.025)), float(s.quantile(0.975))
    check("outside_95 matches a fresh quantile computation",
          n["outside_95"], bool(p["ppm2"] > hi or p["ppm2"] < lo))


def test_explanation_evidence_is_real():
    """Every claim in the mispricing column must be checkable against the record."""
    print("\nProperty · price-explanation evidence")
    e = data.price_explanation(PK)
    comp = data.competition_set(PK)
    p = data.property_detail(PK)
    joined = " ".join(e["for_h1"] + e["for_h2"])
    if comp["dom"] and comp["rival_dom"]:
        if comp["dom"] / comp["rival_dom"] >= 2:
            check("cites the real day counts",
                  f"{comp['dom']} days" in joined and f"{comp['rival_dom']}" in joined, True)
    if p["n_sources"] == 1:
        check("single-portal claim only when n_sources is 1", "single portal" in joined, True)
    check("lean is one of three", e["lean"] in ("mispriced", "quality", "unclear"), True)


# ---------------------------------------------------------------- ACM intervals
def test_bootstrap_interval_properties():
    """A cluster bootstrap must be reproducible, contain its own point estimate, and
    refuse to speak when the evidence is thin. Those three are the whole contract."""
    print("\nACM · cluster bootstrap intervals")
    import numpy as np
    v = np.array([3000, 3200, 3400, 3600, 3800, 4000, 4200, 4400, 5000, 5200], float)
    c = np.array(list("ABCDEFGHIJ"))                      # 10 distinct locations
    a = data._cluster_bootstrap_median(v, c)
    b = data._cluster_bootstrap_median(v, c)
    check("fixed seed makes it reproducible", a, b)
    med = float(np.median(v))
    check("interval contains the point estimate", a[0] <= med <= a[1], True)
    check("interval is ordered", a[0] < a[1], True)

    # below the floors it must return None rather than a shrugging interval
    check("refuses under 8 listings", data._cluster_bootstrap_median(v[:6], c[:6]), None)
    few = np.array(list("AABBCCDDEE"))                    # 10 rows, only 5 blocks
    check("accepts exactly 5 distinct blocks",
          data._cluster_bootstrap_median(v, few) is not None, True)
    fewer = np.array(list("AABBCCDDDD"))                  # 4 blocks
    check("refuses under 5 distinct blocks",
          data._cluster_bootstrap_median(v, fewer), None)


def test_group_intervals_against_source():
    """Every drawn row must match a direct recomputation, and nothing thin may be drawn."""
    print("\nACM · group intervals at 08002")
    ch = data.acm_charts("08002")
    lf = data._scope(data._t("listings_fact",
                             ("postcode", "transaction_type", "property_type", "price_per_m2",
                              "built_m2", "block_key")))
    here = lf[(lf.postcode == "08002") & (lf.transaction_type == "sale")]
    rows = ch.get("type_ci") or []
    if not rows:
        print("  skip  no type groups drawn at this postcode")
        return
    r = rows[0]
    g = here[here.property_type.map(data._type_label) == r["label"]]
    check(f"{r['label']} n", r["n"], len(g))
    check(f"{r['label']} distinct blocks", r["blocks"], int(g.block_key.nunique()))
    check(f"{r['label']} median", r["median"], int(round(float(g.price_per_m2.median()))))
    check("median sits inside its own interval", r["lo"] <= r["median"] <= r["hi"], True)
    check("every drawn row clears both floors",
          all(x["n"] >= 8 and x["blocks"] >= 5 for x in rows), True)
    thin = ch.get("type_thin") or []
    check("nothing thin was drawn",
          all(t["label"] not in {x["label"] for x in rows} for t in thin), True)
    check("width_pct = (hi-lo)/median",
          r["width_pct"], round(100.0 * (r["hi"] - r["lo"]) / r["median"], 1), tol=0.6)


# ---------------------------------------------------------------- decision coverage
def test_decision_across_all_three_outcomes():
    """The rule set must actually produce Bid, Investigate AND Pass on real stock, and
    each verdict must agree with the numbers that produced it."""
    print("\nProperty · decision rules across the market")
    scores = data.investment_scores()
    seen, checked = {}, 0
    for pk in list(scores)[:400]:
        d = data.investment_decision(pk)
        if not d or d["decision"] in seen:
            continue
        seen[d["decision"]] = (pk, d)
        if len(seen) == 3:
            break
    check("all three outcomes occur in real stock", sorted(seen), ["Investigate", "Offer", "Pass"])
    for name, (pk, d) in seen.items():
        c = data.competition_set(pk)
        check(f"{name}: reserve = anchor × m²", d["reserve"], int(d["anchor_ppm2"] * d["m2"]), tol=1)
        inv = scores[pk]
        check(f"{name}: anchor comes from the shared peer set", d["anchor_ppm2"],
              inv["anchor_ppm2"], tol=0)
        if name == "Pass":
            check("Pass only when at or above peers, or thin discount",
                  c["vs_dir"] == "above" or c["vs_abs"] < 10, True)
        if name == "Offer":
            check("Bid only when clearly below peers and the exit is not slow",
                  c["vs_dir"] == "below" and c["vs_abs"] >= 10 and not d["slow"], True)
        checked += 1
    check("verified every outcome found", checked, len(seen))


# ---------------------------------------------------------------- grid ordering
def test_opportunity_sort_leads_with_good():
    """Regression. A grid headed "best investment opportunity" once led with amber:
    34 of the top 40 by score said "Check why", because the score's pressure term
    rewarded the same staleness the verdict warns about. Ordering is verdict first,
    score within it, and page 1 must therefore be the best verdict available."""
    print("\nSourcing · opportunity ordering")
    items, pg = data.listings(limit=24, sort="opportunity")
    bands = [i["inv"]["v_band"] for i in items if i.get("inv")]
    rank = {"good": 0, "mid": 1, "bad": 2}
    check("page 1 carries verdicts", len(bands), 24)
    check("page 1 is the best verdict in the market", set(bands), {"good"})
    check("verdict rank never improves down the page",
          all(rank[a] <= rank[b] for a, b in zip(bands, bands[1:])), True)
    scores = [i["inv"]["score"] for i in items if i.get("inv")]
    check("score is non-increasing inside one verdict band",
          all(a >= b - 0.05 for a, b in zip(scores, scores[1:])), True)
    # and the tail must be the unscored stock, not silently dropped
    last, _ = data.listings(limit=24, page=pg["pages"], sort="opportunity")
    check("unscored stock sorts last, not out", any(i.get("inv") is None for i in last), True)


def test_pressure_term_stops_paying_at_2x():
    """The fix behind that regression: seller pressure must stop rewarding staleness
    beyond twice the barri's median, or the ranking fights the verdict again."""
    print("\nSourcing · pressure term is capped")
    s = data.investment_scores()
    stale = [v for v in s.values() if v.get("dom_x") and v["dom_x"] >= 4 and v["cuts"] == 0]
    mid = [v for v in s.values() if v.get("dom_x") and 1.9 <= v["dom_x"] <= 2.1 and v["cuts"] == 0]
    if stale and mid:
        check("4x-stale scores no higher on pressure than 2x-stale",
              max(v["parts"]["pressure"] for v in stale)
              <= max(v["parts"]["pressure"] for v in mid) + 0.001, True)
    else:
        print("  skip  not enough uncut listings at both staleness levels")


# ---------------------------------------------------------------- ACM implications
def test_acm_notes_match_their_charts():
    """The ACM sentences must quote the same numbers the charts are drawn from."""
    print("\nACM · implication lines")
    pc = "08002"
    n = data.acm_notes(pc)
    ch = data.acm_charts(pc)
    s = pd.Series(ch["dist"]["values"])
    check("dist line quotes the real quartiles",
          f"{int(s.quantile(.25)):,}" in n["dist"] and f"{int(s.quantile(.75)):,}" in n["dist"], True)
    ci = ch["type_ci"]
    widest = max(ci, key=lambda r: r["width_pct"])
    tightest = min(ci, key=lambda r: r["width_pct"])
    check("type line names the widest interval", widest["label"] in n["type"], True)
    check("type line names the tightest interval", tightest["label"] in n["type"], True)
    check("type line counts the thin groups honestly",
          (f"{len(ch['type_thin'])} more type" in n["type"]) if ch["type_thin"] else True, True)
    if ch.get("street_ci"):
        check("street line counts only streets that cleared the floor",
              f"{len(ch['street_ci'])} street" in n["street"], True)
    t = ch["tenancy"]
    if t.get("discount_pct"):
        check("tenancy line quotes the real discount",
              f"{abs(t['discount_pct'])}%" in n["tenancy"], True)


def test_acm_notes_hold_across_postcodes():
    """No postcode may produce a sentence with a missing or nonsensical number."""
    print("\nACM · implications across postcodes")
    bad = []
    for row in data.acm_postcodes():
        pc = row["postcode"]
        n = data.acm_notes(pc) or {}
        for key, text in n.items():
            # word boundaries matter: a naive "nan" substring matches te-NAN-t, which is
            # how this test first failed on every postcode while the sentences were fine
            if re.search(r"\b(None|nan|NaN)\b", text) or "€0" in text or "±nan" in text:
                bad.append(f"{pc}:{key}")
    check("no postcode emits None, nan or a zero price", bad, [])


# ---------------------------------------------------------------- Market implications
def test_market_notes_match_their_panels():
    """City-level readings must quote the same figures the panels are drawn from."""
    print("\nMarket · implication lines")
    n = data.market_notes()
    a = data.absorption_city()
    L = data.listing_leads()
    p = data.demand_pipeline()
    c = data.cedula_pipeline()
    check("absorption line quotes the city figure", f"{a['months']} months" in n["absorption"], True)
    check("absorption line names the fastest barri",
          a["fastest"][0]["barri"] in n["absorption"], True)
    check("absorption line names the slowest barri",
          a["slowest"][-1]["barri"] in n["absorption"], True)
    check("absorption verdict matches the number",
          ("buyer's market" in n["absorption"]) == (a["months"] > 6), True)
    check("leads line names the top barri", L[0]["barri"] in n["leads"], True)
    check("leads line quotes its ratio", str(L[0]["per_listing"]) in n["leads"], True)
    check("demand line quotes the 90-day filings", f"{p['sale90']:,}" in n["demand"], True)
    check("demand line quotes the expiring cedules",
          f"{c['expiring_12m']:,}" in n["demand"], True)
    check("supply verdict matches the ratio",
          ("building faster" in n["demand"]) == (p["ratio"] > 0.5), True)


def test_no_reading_contradicts_its_own_number():
    """A reading may never say the opposite of the figure beside it. Cheap to assert,
    and the failure it guards against — a threshold edited in one place — is silent."""
    print("\nGuard · readings agree with their numbers")
    n = data.market_notes()
    a = data.absorption_city()
    bad = []
    if a["months"] > 6 and "balanced" in n["absorption"] and "buyer" not in n["absorption"]:
        bad.append("absorption calls a 7+ month market balanced")
    if a["months"] <= 6 and "buyer's market" in n["absorption"]:
        bad.append("absorption calls a balanced market a buyer's market")
    check("no contradiction between reading and figure", bad, [])


# ---------------------------------------------------------------- one reserve everywhere
def test_reserve_is_identical_on_every_surface():
    """The grid, the map and the property page must quote ONE reserve per property.
    This codebase has already shipped two listing counts and two transaction totals from
    exactly this kind of divergence, so it is asserted rather than assumed."""
    print("\nGuard · a single reserve per property")
    scores = data.investment_scores()
    # pick a barri with scored stock and compare all three paths on the same properties
    rows = data.map_properties(barri=11, transaction="sale")
    checked = 0
    for r in rows[:8]:
        inv = scores.get(r["id"])
        if not inv or not inv.get("reserve"):
            continue
        check(f"map == score ({r['id'][:8]})", r["reserve"], inv["reserve"])
        d = data.investment_decision(r["id"])
        if d:
            check(f"property page == score ({r['id'][:8]})", d["reserve"], inv["reserve"])
        checked += 1
        if checked == 3:
            break
    check("compared at least one property across all three", checked >= 1, True)


def test_reserve_arithmetic_and_anchor_rule():
    """reserve = anchor x m2, and the anchor is the quartile only when the exit is slow."""
    print("\nGuard · reserve arithmetic")
    scores = data.investment_scores()
    bad_math, bad_rule = [], []
    for pk, v in list(scores.items())[:2000]:
        if not v.get("reserve"):
            continue
        if abs(v["reserve"] - v["anchor_ppm2"] * v["m2"]) > 1:
            bad_math.append(pk)
        want = "cheapest quarter of peers" if v["slow"] else "peer median"
        # the string may carry ", adjusted for tenanted stock"; the RULE is the prefix
        if not v["anchor_basis"].startswith(want):
            bad_rule.append(pk)
        if v["slow"] and v["months"] is not None and v["months"] <= 6:
            bad_rule.append(pk)
    check("reserve = anchor × m² for every scored property", bad_math, [])
    check("anchor basis follows the six-month rule", bad_rule, [])
    check("map rows carry a move_pct consistent with the reserve",
          all(abs((r["reserve"] / r["price"] - 1) * 100 - r["move_pct"]) < 0.11
              for r in data.map_properties(barri=11, transaction="sale")[:20]
              if r.get("reserve") and r.get("price")), True)


# ---------------------------------------------------------------- agent agrees with page
def test_agent_context_carries_the_page_conclusion():
    """The analyst must be TOLD the reserve, not left to derive one.

    Before this, listing_context held the comparables and none of the conclusion, so asked
    "what should I bid" the model computed its own figure from the working and quoted a
    number that differed from the reserve printed inches above it on the same screen. One
    property, one reserve, whether it is read or spoken.
    """
    print("\nAgent · context carries the page conclusion")
    d = data.investment_decision(PK)
    ctx = data.listing_context(PK)
    check("context exists", bool(ctx), True)
    check("quotes the reserve verbatim", f"{d['reserve']:,}" in ctx, True)
    check("states the verdict", d["decision"].upper() in ctx, True)
    check("gives the anchor so the arithmetic can be repeated",
          f"{d['anchor_ppm2']:,}" in ctx and d["anchor_basis"] in ctx, True)
    check("quotes the ask", f"{d['ask']:,}" in ctx, True)
    check("tells the model not to derive its own",
          "do not derive your own" in ctx.lower(), True)


def test_agent_context_reserve_matches_every_surface():
    """Whatever the analyst is told must equal what the grid and map would show."""
    print("\nAgent · spoken reserve equals the printed one")
    scores = data.investment_scores()
    checked = 0
    for pk in list(scores)[:150]:
        inv = scores[pk]
        if not inv.get("reserve"):
            continue
        ctx = data.listing_context(pk)
        if not ctx:
            continue
        check(f"context quotes the shared reserve ({pk[:8]})",
              f"{inv['reserve']:,}" in ctx, True)
        checked += 1
        if checked == 3:
            break
    check("verified on at least three properties", checked >= 3, True)


# ---------------------------------------------------------------- tenancy bias
def test_tenancy_adjustment_is_measured_within_peer_groups():
    """The tenant's discount must not read as investment value.

    Before this fix tenanted stock showed a median 12.3% discount against its peers while
    vacant showed -0.4%, and 15.1% of tenanted listings scored good against 10.6% of vacant:
    the score was flagging an entire class as cheap because it was tenanted, which for a
    client who buys tenanted assets is the worst error available.

    The correction must come from WITHIN peer groups. Applying the citywide 31.9% gap
    over-corrected to -28.9% and a 2.1% good rate, because most of that gap is composition —
    tenanted stock sits in cheaper barris and different types.
    """
    print("\nSourcing · tenancy does not read as value")
    lf = data._investment_frame()
    ok = lf[(lf.peer_n >= 8) & lf.peer_med.notna()].copy()
    f = data._tenancy_factor(ok)
    check("factor is a discount, not a premium", 0.6 <= f <= 1.0, True)
    check("factor is nearer the within-group 0.84 than the citywide 0.68", f > 0.75, True)

    s = data.investment_scores()
    ten = dict(zip(lf.property_key, lf.is_rented_with_tenants.fillna(False)))
    t = [v["disc_pct"] for k, v in s.items() if ten.get(k)]
    v = [v["disc_pct"] for k, v in s.items() if k in ten and not ten.get(k)]
    if len(t) >= 50 and len(v) >= 50:
        import statistics as st
        gap = st.median(t) - st.median(v)
        # before the fix this gap was +12.7 points in favour of tenanted stock
        check("tenanted no longer looks systematically cheaper than vacant", gap < 5.0, True)
        print(f"  note  median discount gap tenanted vs vacant: {gap:+.1f} points "
              f"(was +12.7 before the adjustment)")


def test_tenancy_adjustment_flows_into_the_reserve():
    """A tenanted listing's reserve must use the adjusted expectation and say so."""
    print("\nProperty · tenanted reserve is adjusted and labelled")
    s = data.investment_scores()
    ten = [v for v in s.values() if v.get("tenancy_adjusted")]
    check("some tenanted stock is scored", len(ten) > 0, True)
    if ten:
        r = ten[0]
        check("anchor basis names the adjustment",
              "adjusted for tenanted stock" in r["anchor_basis"], True)
        check("reserve still equals anchor × m²",
              abs(r["reserve"] - r["anchor_ppm2"] * r["m2"]) <= 1, True)
    untouched = [v for v in s.values() if not v.get("tenancy_adjusted")]
    check("vacant stock is not adjusted",
          all("adjusted" not in v["anchor_basis"] for v in untouched[:200]), True)


# ------------------------------------------------------------- observed concession
def test_cut_curve_matches_the_archive():
    """Every figure in the cut curve, recomputed from lance rather than trusted."""
    print("\nConcession · the curve is what the archive says")
    o = raw("listing_observation", ["observed_at", "crawl_run_id", "source_listing_id",
                                    "price", "transaction_type"])
    a = o[o.crawl_run_id.astype(str).str.startswith("archive:") &
          (o.transaction_type == "sale")].dropna(subset=["price"])
    a = a.assign(ts=pd.to_datetime(a.observed_at.astype(str).str.slice(0, 19), errors="coerce"))
    a = a.dropna(subset=["ts"]).sort_values("ts")
    g = a.groupby("source_listing_id").agg(first=("price", "first"), last=("price", "last"),
                                           t0=("ts", "min"), t1=("ts", "max"), n=("price", "size"))
    g = g[g.n > 1].copy()
    g["span"] = (g.t1 - g.t0).dt.days
    g["chg"] = (g["last"] / g["first"] - 1) * 100

    curve = data.cut_curve()
    check("a band exists for every exposure bucket", len(curve), len(data._CUT_BANDS))
    for b in curve:
        mine = g[(g.span >= b["lo"]) & (g.span < b["hi"])]
        cuts = mine[mine.chg < -0.5]
        check(f"{b['label']}: units watched", b["n"], int(len(mine)))
        check(f"{b['label']}: units that cut", b["n_cuts"], int(len(cuts)))
        check(f"{b['label']}: share who cut",
              b["p_cut"], round(len(cuts) / len(mine) * 100, 1))
        if len(cuts):
            check(f"{b['label']}: median cut",
                  b["med_cut"], round(float(-cuts.chg.median()), 1))


def test_the_exposure_bias_is_the_whole_point():
    """Pooling every unit says sellers hold firm. They do not; the pool is short windows.

    This is the finding the panel exists to carry, so it is pinned rather than described:
    the naive pooled rate must stay far below the long-exposure rate, and the rate must
    rise with exposure. If a future crawl changes that, the chart's whole argument has
    changed and this should fail rather than quietly redraw.
    """
    print("\nConcession · pooling hides the behaviour")
    curve = data.cut_curve()
    pooled_n = sum(b["n"] for b in curve)
    pooled_cuts = sum(b["n_cuts"] for b in curve)
    naive = pooled_cuts / pooled_n * 100
    long = [b for b in curve if b["lo"] >= 30]
    print(f"  note  pooled across all windows: {naive:.1f}% of sellers cut")
    print(f"  note  watched a month or more:   {sum(b['n_cuts'] for b in long) / sum(b['n'] for b in long) * 100:.1f}%")
    check("the pooled rate understates by more than 3x",
          sum(b["n_cuts"] for b in long) / sum(b["n"] for b in long) * 100 > naive * 3, True)
    usable = [b for b in curve if b["usable"]]
    check("the short band is never quoted as a rate",
          all(b["lo"] >= 7 for b in usable), True)
    # the cut deepens with exposure: 30-90d, 90-365d, 365+
    deep = [b["med_cut"] for b in usable if b["lo"] >= 30]
    check("the cut deepens the longer stock sits", deep, sorted(deep))


def test_concession_arithmetic():
    """The implied price and the reachability share must be checkable by hand."""
    print("\nConcession · arithmetic on one listing")
    s = data.investment_scores()
    pk = next((k for k, v in s.items()
               if v.get("dom") and 30 <= v["dom"] < 90 and v.get("ask") and v.get("reserve")), None)
    check("a listing exists in a usable band", pk is not None, True)
    v = s[pk]
    c = data.concession(v["dom"], v["ask"], v["reserve"])
    b = next(x for x in data.cut_curve() if x["lo"] <= v["dom"] < x["hi"])
    check("band chosen by days on market", c["label"], b["label"])
    check("implied = ask x (1 - median cut)",
          c["implied"], int(round(v["ask"] * (1 - b["med_cut"] / 100))))
    need = round((1 - v["reserve"] / v["ask"]) * 100, 1)
    check("required cut = gap from ask to comparable value", c["need_pct"], need)
    if need > 0:
        want = int(round(sum(1 for d in b["depths"] if d >= need) / len(b["depths"]) * 100))
        check("share = observed cuts at least that deep", c["share"], want)


def test_thin_bands_state_nothing():
    """'Nobody watched stock this new for long' must not read as 'sellers hold firm'."""
    print("\nConcession · a thin band refuses to speak")
    short = next(b for b in data.cut_curve() if b["lo"] == 0)
    check("the under-a-week band is marked unusable", short["usable"], False)
    check("...and it is thin because of the events, not the units",
          short["n"] >= data._CUT_MIN_N and short["n_cuts"] < data._CUT_MIN_EVENTS, True)
    c = data.concession(3, 500000, 450000)
    check("a 3-day-old listing gets a thin marker", c["thin"], True)
    check("...and no rate, implied price or share",
          all(k not in c for k in ("p_cut", "implied", "share", "read")), True)


def test_concession_corroborates_the_verdict():
    """Two independent sources, one question: do they agree on what is worth pursuing?

    The verdict comes from today's cross-section of asking prices. The concession comes
    from an archive of listings that resolved between 2015 and 2024. Nothing connects
    them in code, so agreement is evidence and disagreement would be a defect worth
    finding.
    """
    print("\nConcession · agrees with the verdict it never saw")
    s = data.investment_scores()
    hit = {"good": [], "bad": []}
    for v in s.values():
        if v.get("v_band") not in hit or v.get("dom") is None or not v.get("ask"):
            continue
        c = data.concession(v["dom"], v["ask"], v["reserve"])
        if c and not c.get("thin") and c.get("share") is not None:
            hit[v["v_band"]].append(c["share"] >= 50)
    for k in ("good", "bad"):
        check(f"enough {k} listings to compare", len(hit[k]) > 100, True)
    g = sum(hit["good"]) / len(hit["good"]) * 100
    b = sum(hit["bad"]) / len(hit["bad"]) * 100
    print(f"  note  comparable value is reachable for {g:.1f}% of good listings, {b:.1f}% of bad")
    check("good listings are far likelier to be reachable", g > b * 3, True)
    check("almost every good listing is reachable", g > 80, True)


def test_the_router_can_reach_seller_behaviour():
    """The concession data is useless to the market analyst if the router cannot find it.

    The main chat agent answered "not sourced" to every negotiation question while the
    numbers sat in the model, because a tool nothing routes to is a tool that does not
    exist. These are the phrasings an investor actually uses.
    """
    print("\nAgent · negotiation questions reach the concession tool")
    import app as _app
    check("the tool is in the router's vocabulary", "seller_behaviour" in _app.TOOLS, True)
    check("...and has a human label", "seller_behaviour" in _app.TOOL_LABEL, True)
    txt, chart = _app._run_tool("seller_behaviour", None, "")
    for want in ("FLOOR", "one to three months", "5.7", "10.1", "never an achieved sale"):
        check(f"context carries {want!r}", want in txt, True)
    check("the thin band is named as a gap, not a rate",
          "NOT because those sellers" in txt, True)
    check("a chart comes with it", chart.startswith("<div class=\"chartcard\""), True)
    # the numbers spoken must be the numbers drawn
    curve = data.cut_curve()
    for b in curve:
        if b["usable"]:
            check(f"{b['label']} median appears verbatim", f"{b['med_cut']}%" in txt, True)


# ------------------------------------------------------- why is it priced away from peers
def _pick_by_discount():
    """One listing asking above its peers, one below and clean, one below and flagged."""
    sc = data.investment_scores()
    lf = data._t("listings_fact", ("property_key", "title", "description", "is_auctioned"))
    flagged = set(lf[data._enc_mask(lf)].property_key)
    disc = {k: v["disc_pct"] for k, v in sc.items()}
    def first(pool):
        for k in pool:
            e = data.price_explanation(k)
            if e:
                return k, e
        return None, None
    return (first(sorted((k for k in disc if disc[k] < -15), key=lambda k: disc[k])),
            first(sorted((k for k in disc if k not in flagged and disc[k] >= 50),
                         key=lambda k: -disc[k])),
            first(sorted((k for k in flagged if disc.get(k, 0) >= 50),
                         key=lambda k: -disc[k])))


def test_the_hypotheses_flip_with_the_direction_of_the_price():
    """A reason a price is too HIGH cannot explain a price that is too LOW.

    The panel used to print one fixed pair of headings, written for stock asking above its
    peers, over a listing 68% BELOW them: it offered "seller optimism" and "no urgency to
    sell" as explanations for a discount. Both are reasons an ask is too high.
    """
    print("\nProperty · the two hypotheses read the way the price points")
    (dk, de), (ck, ce), _ = _pick_by_discount()
    check("a listing exists on each side", bool(de and ce), True)
    check("above peers, H1 is about optimism", de["h1_title"], "Mispriced")
    check("above peers, H2 is about being better", de["h2_title"], "Unobserved quality")
    check("below peers, H1 is about a seller who wants out", ce["h1_title"], "Priced to move")
    check("below peers, H2 is about being worse", ce["h2_title"], "Unobserved defect")
    for bad in ("no urgency", "optimism", "premium"):
        check(f"below peers never says {bad!r}", bad in ce["h1_sub"].lower(), False)
    check("below peers, H2 says the discount is the compensation",
          "compensation" in ce["h2_sub"], True)


def test_the_evidence_flips_too():
    """A seller who keeps cutting is coming toward you, or being refused, depending which
    side of its peers the ask sits. Same fact, opposite meaning."""
    print("\nProperty · evidence is signed by direction")
    sc = data.investment_scores()
    dear = [k for k, v in sc.items() if v["disc_pct"] < -10 and v.get("cuts", 0) > 0]
    cheap = [k for k, v in sc.items() if v["disc_pct"] > 15 and v.get("cuts", 0) > 0]
    for pool, side, want_in in ((dear, "above", "for_h1"), (cheap, "below", "for_h2")):
        for k in pool:
            e = data.price_explanation(k)
            if not e:
                continue
            hit = [x for x in e[want_in] if "price cut" in x]
            check(f"{side} peers: cuts argue in the {want_in[-2:].upper()} column",
                  bool(hit), True)
            other = "for_h2" if want_in == "for_h1" else "for_h1"
            check(f"{side} peers: and not in the other column",
                  any("price cut" in x for x in e[other]), False)
            break


def test_encumbrance_rate_climbs_with_the_discount():
    """The deeper the discount, the likelier it is a defect. Pinned, because the panel now
    quotes this rate at the reader as the reason to distrust a deep discount."""
    print("\nProperty · a deep discount is mostly a defect")
    r = data.encumbrance_rates()
    check("a base rate exists for stock asking above peers", r["base"] is not None, True)
    pcts = [b["pct"] for b in r["bands"]]
    print("  note  flagged share by depth: " +
          ", ".join(f"{b['lo']}%+ {b['pct']}%" for b in r["bands"]))
    print(f"  note  stock asking ABOVE its peers: {r['base']}%")
    check("the rate never falls as the discount deepens", pcts, sorted(pcts))
    check("the deepest band is many times the above-peers base rate",
          pcts[-1] > r["base"] * 5, True)
    check("even the shallowest discount band beats the base rate", pcts[0] > r["base"], True)


def test_deep_discounts_carry_their_own_warning():
    """A 50%-below listing with no stated encumbrance must not read as a bargain."""
    print("\nProperty · the discount is evidence about itself")
    _, (ck, ce), (fk, fe) = _pick_by_discount()
    check("an unflagged deep discount exists", ce is not None, True)
    check("it carries the depth evidence", ce["deep"] is not None, True)
    check("...in the defect column", any(x == ce["deep"] for x in ce["for_h2"]), True)
    check("...and it does not lean 'bargain'", ce["lean"], "quality")
    check("the warning names the missing-disclosure problem",
          "never do" in ce["deep"], True)
    if fe:
        check("a flagged listing leans defect, not bargain", fe["lean"], "quality")
        check("...and names which encumbrance", fe["enc"]["kind"] in
              [k for k, _r, _w in data._ENCUMBRANCE], True)
        # it has to reach the reader somewhere, and the place they act on is the checklist
        dec = data.investment_decision(fk)
        if dec:
            check("...and it leads the diligence list",
                  dec["diligence"][0].startswith("Title:"), True)
            check("...naming the kind", fe["enc"]["kind"] in dec["diligence"][0], True)
    # a modest discount must NOT be smeared with it
    sc = data.investment_scores()
    for k, v in sc.items():
        if 10 < v["disc_pct"] < 20:
            e = data.price_explanation(k)
            if e and not e["enc"]:
                check("a modest discount carries no depth warning", e["deep"], None)
                break

if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        try:
            t()
        except Exception:
            FAIL.append(t.__name__)
            print(f"  ERROR in {t.__name__}")
            traceback.print_exc(limit=2)
    print(f"\n{'=' * 60}\n{len(tests)} groups run · "
          + (f"{len(FAIL)} FAILING: {FAIL}" if FAIL else "all assertions passed"))
    sys.exit(1 if FAIL else 0)
