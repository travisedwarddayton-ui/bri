"""
Read-only access to the canonical Barcelona RE model in the Deathstar-Lakehouse
(Bartholdi tenant). NEVER writes. Query re_catalog for the entity->table map.

Layers:  0-source -> 1-fact -> 2-dimension -> 3-signal
Sourcing/property read the DEDUPED fact (listings_fact, one row per property_key).
ACM is composed live at POSTCODE grain (the client's "per zip"): comps at postcode,
cadastral benchmarked via the re_postcode_barri bridge (floored per its gotcha) using
the barri x year panel (re_fact_barri_signal), not the layer-mixed re_barri_master.
"""
import functools
import hashlib
import pathlib
import re
import time

import lance
import numpy as np
import pandas as pd

LH = "/mnt/projects/Deathstar-Lakehouse/lance/Bartholdi"

# Tables are cached, but NOT forever. The crawler writes to this lakehouse while the app is
# open: listings_fact went 12,406 -> 16,357 during one session and every page kept serving
# the first number it ever read, because lru_cache has no expiry. A dashboard that silently
# freezes on its first request is worse than a slow one, so entries age out and the next
# reader picks up whatever the crawler has landed since.
_TABLE_TTL = 180
_tcache = {}


def _t(name, cols=None):
    key = (name, tuple(cols) if cols else None)
    hit = _tcache.get(key)
    now = time.time()
    if hit and now - hit[0] < _TABLE_TTL:
        return hit[1]
    ds = lance.dataset(f"{LH}/{name}.lance")
    want = list(cols) if cols else None
    # _scope decides what "on the market" means by reading currently_listed, but the call
    # sites all select explicit column lists, so without this the filter would silently be
    # a no-op on every one of them: the column simply would not be in the frame. Carried
    # here once rather than added to fifteen tuples, and only when the table actually has
    # it, so this works before and after the fact table is rebuilt with archival rows.
    if want and name == "listings_fact":
        have = {f.name for f in ds.schema}
        if "currently_listed" in have and "currently_listed" not in want:
            want.append("currently_listed")
    df = ds.to_table(columns=want).to_pandas()
    _tcache[key] = (now, df)
    return df


def table_rows(name):
    """Live row count straight off disk, no cache: the source ledger must not quote a
    number the app happens to be holding in memory."""
    try:
        return int(lance.dataset(f"{LH}/{name}.lance").count_rows())
    except Exception:
        return None


def last_crawl():
    """When the newest listing in the model was last seen on a portal, as plain text.

    Every listing count on screen is 'as of' something, and the app used to say 'live'
    without ever showing when. The per-row `status` column cannot carry this: it is set
    by comparing a row's own observation timestamp against the single newest timestamp
    in the whole crawl, to the second, so only the last page fetched is ever 'active'
    and 14,402 of 14,458 rows read 'not_seen_last_crawl' whether or not they are still
    advertised. Until the crawler stamps a run id, the honest statement is the corpus
    date, not a per-listing liveness claim.
    """
    try:
        s = _t("listings_fact", ("last_seen_at",)).last_seen_at.max()
        return f"{int(s[8:10])} {_MONTHS[int(s[5:7]) - 1]} {s[:4]}"
    except Exception:
        return "recently"


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

_GRAD = ["linear-gradient(135deg,#2b5bd7,#7aa2f7)", "linear-gradient(135deg,#0e7c66,#4fd1c5)",
         "linear-gradient(135deg,#8b3fbf,#e18bd6)", "linear-gradient(135deg,#d9822b,#f6c177)",
         "linear-gradient(135deg,#2f7d4f,#8fd694)", "linear-gradient(135deg,#c2410c,#fb923c)"]

# ---- photos ----
# NEGATIVE RESULT, recorded so nobody re-derives the false version. Photo count looks like a
# strong listing-quality signal here and is not one:
#
#   0 photos     54 listings, 264 days median on market
#   3 photos  7,895 listings,  82 days
#
# That is OUR crawl, not the market. agents/run.py is invoked with --max-images 3 and
# agents/images.py caps image_urls at 6, so 3 is the capture ceiling and 6 is the URL
# ceiling; capture rates also differ by portal (fotocasa 99%, pisos 86%, habitaclia 28%).
# Listings with few photos are mostly ones we failed to capture, skewed to one portal and to
# older, cheaper stock. Both the download count and the URL count measure the crawler.
#
# To make this usable the contract must extract the portal's OWN gallery length as a field,
# which is a barcelona-re change, not an app one. Until then photo count is not a signal.
# The crawler stores 256px JPEG thumbnails inline (agents/images.py), so photos come
# out of the lakehouse, not off a portal CDN: no hotlinking, and the page still works
# when the source listing is pulled. listings_fact.images is a build-time snapshot, so
# a fact row with none can still resolve against the LIVE observation table, whose ids
# are unprefixed ("188412165") where the fact prefixes the source ("fotocasa:188412165").
_PK_RE = re.compile(r"^[0-9a-fA-F]{6,64}$")
_OBS_IMG_TTL = 300
_obs_img = {"at": 0.0, "ids": frozenset()}


def _bare(source_listing_id):
    return str(source_listing_id).split(":", 1)[-1]


def _obs_image_ids():
    """Bare source_listing_ids that currently hold a thumbnail, from the live crawl
    (listing_observation) and from the URL backfill (listing_image). Refreshed,
    because both are usually still being written while the app is being looked at."""
    now = time.time()
    if now - _obs_img["at"] > _OBS_IMG_TTL or not _obs_img["ids"]:
        ob = lance.dataset(f"{LH}/listing_observation.lance").to_table(
            columns=["source_listing_id", "image_count"]).to_pandas()
        ids = set(ob.loc[ob.image_count > 0, "source_listing_id"].astype(str))
        try:
            bf = lance.dataset(f"{LH}/listing_image.lance").to_table(
                columns=["source_listing_id"]).to_pandas()
            ids |= set(bf.source_listing_id.astype(str))
        except Exception:
            pass                                       # backfill table not created yet
        _obs_img["ids"] = frozenset(ids)
        _obs_img["at"] = now
    return _obs_img["ids"]


def _photo_count(image_count, source_listing_ids):
    n = int(image_count) if pd.notna(image_count) else 0
    if n:
        return n
    ids = _obs_image_ids()
    if any(_bare(x) in ids for x in (source_listing_ids if source_listing_ids is not None else [])):
        return 1                                   # known to exist live; exact count on demand
    return 0


# The crawler keeps every original it fetched in the Fetcher's disk cache on the cold
# tier, keyed by sha256 of the URL. The lakehouse only holds 256px thumbnails, so the
# lightbox reads the original off that cache: full resolution, no second fetch, and
# still nothing hotlinked from the portal.
_IMG_CACHE = pathlib.Path("/mnt/coldtier/barcelona-re/cache")
_CACHE_DIRS = ("fotocasa", "pisos", "habitaclia")
_MAGIC = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG", "image/png"),
          (b"GIF8", "image/gif"), (b"RIFF", "image/webp"))


def _mime(raw):
    for sig, m in _MAGIC:
        if raw.startswith(sig):
            return "image/webp" if (m == "image/webp" and raw[8:12] == b"WEBP") else m
    return "application/octet-stream"


def _image_url(sids, idx):
    """The portal URL behind photo `idx`, from the backfill table or the observation."""
    where = " OR ".join(f"source_listing_id = '{s}'" for s in sids)
    try:
        b = lance.dataset(f"{LH}/listing_image.lance").to_table(
            columns=["image_url"], filter=f"({where}) AND image_idx = {int(idx)}")
        if b.num_rows:
            return b.to_pylist()[0]["image_url"]
    except Exception:
        pass
    obs = lance.dataset(f"{LH}/listing_observation.lance").to_table(
        columns=["image_urls"], filter=where).to_pylist()
    for r in obs:
        urls = r.get("image_urls") or []
        if idx < len(urls):
            return urls[idx]
    return None


def listing_photo_full(pk, idx=0):
    """(bytes, mimetype) of the ORIGINAL photo for the lightbox, thumbnail as fallback."""
    if not _PK_RE.match(pk or "") or idx < 0 or idx > 15:
        return None, None
    t = lance.dataset(f"{LH}/listings_fact.lance").to_table(
        columns=["source_listing_ids"], filter=f"property_key = '{pk}'")
    sids = [_bare(x) for x in (t.to_pylist()[0]["source_listing_ids"] or [])] if t.num_rows else []
    url = _image_url(sids, idx) if sids else None
    if url:
        name = f"img_{hashlib.sha256(url.encode()).hexdigest()[:24]}.bin"
        for d in _CACHE_DIRS:
            p = _IMG_CACHE / d / name
            if p.exists():
                raw = p.read_bytes()
                return raw, _mime(raw)
    thumb = listing_photo(pk, idx)                     # original not cached, thumb still is
    return (thumb, "image/jpeg") if thumb else (None, None)


def _photo_count_exact(image_count, source_listing_ids):
    """Detail-page count: how many photos can actually be served, not just 'any'.
    Worth the extra scan on one property; the 24-card grid uses _photo_count."""
    n = int(image_count) if pd.notna(image_count) else 0
    if n:
        return n
    sids = [_bare(x) for x in (source_listing_ids if source_listing_ids is not None else [])]
    if not sids:
        return 0
    where = " OR ".join(f"source_listing_id = '{s}'" for s in sids)
    obs = lance.dataset(f"{LH}/listing_observation.lance").to_table(
        columns=["images"], filter=where).to_pylist()
    n = max((len(r["images"] or []) for r in obs), default=0)
    if n:
        return n
    try:
        bf = lance.dataset(f"{LH}/listing_image.lance").to_table(
            columns=["image_idx"], filter=where)
    except Exception:
        return 0
    return bf.num_rows


def listing_photo(pk, idx=0):
    """JPEG thumbnail bytes for a property, or None. Fact snapshot first, live crawl second."""
    if not _PK_RE.match(pk or "") or idx < 0 or idx > 15:
        return None
    t = lance.dataset(f"{LH}/listings_fact.lance").to_table(
        columns=["images", "source_listing_ids"], filter=f"property_key = '{pk}'")
    if not t.num_rows:
        return None
    row = t.to_pylist()[0]
    imgs = row.get("images") or []
    if idx < len(imgs):
        return bytes(imgs[idx])
    obs = lance.dataset(f"{LH}/listing_observation.lance")
    sids = [_bare(x) for x in (row.get("source_listing_ids") or [])]
    for sid in sids:
        o = obs.to_table(columns=["images"], filter=f"source_listing_id = '{sid}'")
        for r in o.to_pylist():
            blobs = r.get("images") or []
            if idx < len(blobs):
                return bytes(blobs[idx])
    try:                                               # URL backfill (etl/backfill_images.py)
        bf = lance.dataset(f"{LH}/listing_image.lance")
    except Exception:
        return None
    for sid in sids:
        b = bf.to_table(columns=["thumbnail"],
                        filter=f"source_listing_id = '{sid}' AND image_idx = {int(idx)}")
        if b.num_rows:
            return bytes(b.to_pylist()[0]["thumbnail"])
    return None

# ---- catalog / provenance ----
def catalog(): return _t("re_catalog")
def gaps():
    c = catalog()
    return [dict(entity=r.entity, layer=r.layer, answers=r.answers)
            for _, r in c[c.status == "gap"].sort_values("layer").iterrows()]
def source_count(): return len(_t("re_dim_source"))

# ---- geography ----
@functools.lru_cache(maxsize=1)
def districts():
    g = _t("re_dim_geography", ("level", "codi_districte", "name"))
    d = g[g.level == "district"][["codi_districte", "name"]].dropna()
    return {int(c): n for c, n in zip(d["codi_districte"], d["name"])}

@functools.lru_cache(maxsize=1)
def _panel_cadastral():
    # latest non-null cadastral EUR/m2 per barri from the year panel (layer-correct;
    # identical to re_barri_master but vintage-stamped). {codi_barri: (eur_m2, year)}
    pan = _t("re_fact_barri_signal", ("codi_barri", "year", "cadastral_eur_m2"))
    pan = pan.dropna(subset=["cadastral_eur_m2"]).sort_values("year")
    latest = pan.groupby("codi_barri").tail(1)
    return {int(r.codi_barri): (float(r.cadastral_eur_m2), int(r.year)) for _, r in latest.iterrows()}

def _postcode_barris(pc, floor=0.05):
    # re_postcode_barri gotcha: many-to-many; apply a share floor to drop GPS-scatter tails
    xw = _t("re_postcode_barri", ("postcode", "codi_barri", "nom_barri", "share_of_postcode"))
    return xw[(xw.postcode == pc) & (xw.share_of_postcode >= floor)].sort_values(
        "share_of_postcode", ascending=False)

# ---- Market Trends ----
def market_kpis():
    raw = _t("listings_fact", ("price_per_m2", "days_on_market", "price_cut_count",
                               "property_type", "built_m2", "transaction_type"))
    # the KPI now counts what the rest of the app counts: the in-scope stock. The raw fact
    # total is carried as the caption so the difference is visible instead of contradictory
    lf = _scope(raw)
    bm = _t("re_barri_master", ("tx_recent_12m", "tx_prior_12m"))
    tr, tp = int(bm.tx_recent_12m.sum()), int(bm.tx_prior_12m.sum())
    delta = (tr / tp - 1) * 100 if tp else 0
    reduced = (lf.price_cut_count.fillna(0) > 0).mean() * 100
    # "Active listings" was a claim the model cannot support: nothing here filters on
    # liveness, and the per-row status column that looks like it could is unusable (see
    # last_crawl). The count is what it always was, honestly labelled: residential and
    # small-office stock, sanely priced, as of the last crawl.
    return [
        dict(label="Median asking / m²", value=f"€{lf.price_per_m2.median():,.0f}", delta="de-duplicated listings", tone="neutral"),
        dict(label="Median days on market", value=f"{lf.days_on_market.median():.0f}", delta="de-duplicated listings", tone="neutral"),
        dict(label="Listings in scope", value=f"{len(lf):,}",
             delta=f"of {len(raw):,} de-duplicated, as of {last_crawl()}", tone="neutral"),
        dict(label="Listings price-reduced", value=f"{reduced:.0f}%", delta="de-duplicated listings", tone="bad"),
        dict(label="Transactions (12m)", value=f"{tr:,}", delta="notarial register", tone="neutral"),
        dict(label="Demand momentum", value=f"{delta:+.1f}%", delta="12m vs prior 12m", tone="good" if delta >= 0 else "bad"),
    ]

def barri_price_history(codi_barri=None, postcode=None):
    """Asking EUR/m2 per year for ONE barri, or for a postcode across the barris it spans.

    Read live through _t, so a re-run of etl/bcn_price_series.py that adds years or
    barris shows up on the page within the table cache TTL. Nothing here is baked.

    The postcode form exists because a postcode is not a barri: 145 of 291 span more than
    one, which is why re_postcode_barri carries weights. Years are combined by point
    share, and `covered` reports how much of the postcode actually had a figure that year,
    because a "postcode series" resting on 30% of its area is a different claim from one
    resting on all of it.
    """
    try:
        s = _t("re_fact_price_series", ("metric", "codi_barri", "year", "value"))
    except Exception:
        return None
    s = s[(s.metric == "asking_eur_m2") & (s.codi_barri != 0)]
    if s.empty:
        return None

    if postcode:
        xw = _postcode_barris(postcode)
        if xw.empty:
            return None
        weights = {int(r.codi_barri): float(r.share_of_postcode) for _, r in xw.iterrows()}
        s = s[s.codi_barri.isin(weights)]
        if s.empty:
            return None
        rows, covered = [], []
        for year, grp in s.groupby("year"):
            w = grp.codi_barri.map(weights)
            rows.append((int(year), float((grp.value * w).sum() / w.sum())))
            covered.append(round(w.sum() / sum(weights.values()) * 100))
        rows.sort()
        label = ", ".join(x["barri"] for x in [
            {"barri": r.nom_barri} for _, r in xw.iterrows()][:3])
        return dict(years=[str(y) for y, _ in rows], values=[v for _, v in rows],
                    covered=covered, scope=f"postcode {postcode}", barris=label,
                    n_barris=len(weights))

    if codi_barri is None:
        return None
    s = s[s.codi_barri == int(codi_barri)].sort_values("year")
    if s.empty:
        return None
    return dict(years=[str(int(y)) for y in s.year], values=[float(v) for v in s.value],
                covered=[100] * len(s), scope="barri", barris="", n_barris=1)


def _history_line():
    """The historical series as one grounded line for the analyst.

    Every figure is stated WITH its window and its grain, because the two mistakes
    available here are quoting a 2015 number as if it were current and quoting the
    citywide rent as if it belonged to a barri. The gap between the published series
    and the live crawl is named explicitly so the model cannot bridge it.
    """
    e = price_evolution()
    if not e:
        return ("HISTORY: none loaded. Any figure for a past year is unavailable, "
                "say so rather than estimating.")
    ask = ", ".join(f"{y} EUR{v:,.0f}/m2 (n={n} barris)"
                    for y, v, n in zip(e["years"], e["values"], e["n"]))
    rent = ", ".join(f"{y} EUR{v:,.0f}"
                     for y, v in zip(e["rent_years"], e["rent_values"]))
    return (
        f"HISTORY, citywide asking EUR/m2 by year (published per barri; n is how many "
        f"barris reported, so a low n is a thin year): {ask}. "
        f"HISTORY, registered CONTRACT rent EUR/month, CITYWIDE ONLY, never quote it for "
        f"a barri or a property: {rent}. "
        f"There is NO barri-level asking figure between {e['gap_from']} and "
        f"{e['gap_to']}; the live crawl starts {e['gap_to']}-07. Do not draw a line or a "
        f"percentage across that gap, and do not compare a {e['gap_from']} figure with a "
        f"current one as though they were the same measurement.")


def price_evolution():
    """The evolution of asking price, which this model could not answer until now.

    Citywide asking EUR/m2 by year, from the series the Ajuntament publishes per barri
    (idealista's own figures). Every point carries n, the number of barris reporting that
    year, because a year built on nine barris and a year built on seventy-three are not
    the same measurement and a bare line hides that completely.

    Deliberately NOT joined to the live crawl. The published series stops in 2015 and the
    crawl starts in 2026-07, so drawing them as one line would invent an eleven-year
    trend out of a gap. They are returned separately and the gap is stated on the page.
    """
    try:
        s = _t("re_fact_price_series", ("metric", "codi_barri", "year", "value", "n"))
    except Exception:
        return None
    ask = s[s.metric == "asking_eur_m2"]
    if ask.empty:
        return None
    city = ask[ask.codi_barri == 0].set_index("year").value.to_dict()
    per_barri = ask[ask.codi_barri != 0]
    counts = per_barri.groupby("year").size().to_dict()
    medians = per_barri.groupby("year").value.median().to_dict()
    years = sorted(set(city) | set(medians))
    if not years:
        return None
    rent = s[s.metric == "rent_eur_month"].set_index("year")
    return dict(
        years=[str(y) for y in years],
        # the city row where the publisher gives one, else the median of the barris
        values=[float(city.get(y) or medians.get(y) or 0) for y in years],
        n=[int(counts.get(y, 0)) for y in years],
        first=years[0], last=years[-1],
        rent_years=[str(y) for y in sorted(rent.index)],
        rent_values=[float(rent.loc[y, "value"]) for y in sorted(rent.index)],
        gap_from=years[-1], gap_to=2026)


def asking_by_district():
    lf = _t("listings_fact", ("codi_districte", "price_per_m2"))
    dd = districts()
    lf = lf[(lf.codi_districte.isin(dd)) & (lf.price_per_m2 > 1000) & (lf.price_per_m2 < 20000)]
    g = lf.groupby("codi_districte").price_per_m2.median()
    return sorted([(dd[int(k)], int(v)) for k, v in g.items()], key=lambda r: -r[1])

def tx_by_year():
    """RESIDENTIAL notarial transactions per year.

    It used to sum every typology under a chart headed "Residential transactions per year",
    so 2025 read 26,192 when residential was 16,645: the balance was 32,288 parking spaces
    across the series, plus shops, offices and building plots. That also put the app at odds
    with itself, because the Market KPI reads the residential rolling 12 months from
    re_barri_master (16,434) and the agent quoted the inflated figure back at it.
    """
    tr = _t("re_transactions", ("any", "nombre", "suppressed", "tipologia_desc"))
    res = tr[(tr.suppressed == False) &
             tr.tipologia_desc.fillna("").str.contains("esidencial", case=False)]
    g = res.groupby("any").nombre.sum().dropna()
    g = g[g.index >= 2019]
    return [str(int(y)) for y in g.index], [int(v) for v in g.values]

def momentum_by_district():
    bm = _t("re_barri_master", ("nom_districte", "tx_recent_12m", "tx_prior_12m"))
    g = bm.groupby("nom_districte").agg(r=("tx_recent_12m", "sum"), p=("tx_prior_12m", "sum"))
    return sorted([(d, round((row.r / row.p - 1) * 100, 1)) for d, row in g.iterrows() if row.p],
                  key=lambda r: r[1])

# ---- Sourcing (DEDUPED: one row per property_key) ----
# Sort orders offered on the grid. Price high-to-low stays the default because sourcing
# leads with the largest tickets, but a buyer hunting value needs the inverse and the
# per-m2 orders, and days-on-market is how stale stock surfaces.
SORTS = {
    # investor default: opportunity first, not price. See investment_scores().
    "opportunity": ("Best investment opportunity", None, False),
    "price_desc": ("Price high to low", "current_price", False),
    "price_asc": ("Price low to high", "current_price", True),
    "ppm2_desc": ("€/m² high to low", "price_per_m2", False),
    "ppm2_asc": ("€/m² low to high", "price_per_m2", True),
    "dom_desc": ("Longest on market", "days_on_market", False),
    "cuts_desc": ("Most price cuts", "price_cut_count", False),
}
DEFAULT_SORT = "opportunity"      # investors, not shoppers


CARD_COLS = ("property_key", "n_sources", "transaction_type", "property_type", "nom_barri",
             "district", "postcode", "current_price", "price_per_m2", "built_m2", "rooms",
             "baths", "days_on_market", "is_rented_with_tenants", "is_auctioned",
             "price_cut_count", "image_count", "source_listing_ids", "street")


def _shape_cards(lf, scores):
    """One row shape for every surface that renders a listing card.

    The grid and the saved list have to agree down to the euro. Shaping them in
    two places is how they drift, so there is one function and both call it.
    """
    numc = ["current_price", "price_per_m2", "built_m2", "rooms", "baths",
            "days_on_market", "n_sources", "price_cut_count"]
    lf = lf.copy()
    lf[numc] = lf[numc].fillna(0)
    lf[["is_rented_with_tenants", "is_auctioned"]] = \
        lf[["is_rented_with_tenants", "is_auctioned"]].fillna(False)
    out = []
    for i, r in lf.reset_index(drop=True).iterrows():
        out.append(dict(id=r.property_key, operation=r.transaction_type or "sale",
            property_type=(r.property_type or "Property").title(), price=int(r.current_price),
            price_per_sq_m=int(r.price_per_m2), surface=int(r.built_m2), bedrooms=int(r.rooms),
            bathrooms=int(r.baths), address=(r.nom_barri or r.district or "Barcelona"),
            city=(r.district or "Barcelona"), postcode=(r.postcode or ""),
            n_sources=int(r.n_sources) or 1, is_rented=bool(r.is_rented_with_tenants),
            is_bank=bool(r.is_auctioned), price_reduced=int(r.price_cut_count) > 0,
            dom=int(r.days_on_market), photo=_GRAD[i % len(_GRAD)],
            n_photos=_photo_count(r.image_count, r.source_listing_ids),
            inv=scores.get(r.property_key)))
    return out


def listings_by_keys(keys):
    """Cards for an explicit set of property_keys, in the order given.

    Read only, like everything else here. The saved list is the ONLY user owned
    state in the product and it lives on the device; the server just resolves
    ids back to live rows so a saved card carries today's price, not the price
    on the day it was saved.

    Keys that no longer resolve are dropped rather than rendered as blanks: a
    listing can leave the scope filter or the corpus between visits, and a card
    with an empty price is worse than one fewer card.
    """
    keys = [k for k in dict.fromkeys(keys or []) if k]        # de-dupe, keep order
    if not keys:
        return []
    lf = _scope(_t("listings_fact", CARD_COLS))
    lf = lf[lf.property_key.isin(set(keys))]
    if not len(lf):
        return []
    cards = {c["id"]: c for c in _shape_cards(lf, investment_scores())}
    return [cards[k] for k in keys if k in cards]


def listings(op="", q="", limit=24, sort=DEFAULT_SORT, page=1):
    cols = ("property_key", "n_sources", "transaction_type", "property_type", "nom_barri",
            "district", "postcode", "current_price", "price_per_m2", "built_m2", "rooms",
            "baths", "days_on_market", "is_rented_with_tenants", "is_auctioned", "price_cut_count",
            "image_count", "source_listing_ids", "street")
    # ONE scope definition for the whole app. The grid used to carry its own thresholds
    # (ppm2 < 25000, m2 > 15) while ACM, the map and the demand signal used _scope
    # (< 20000, > 20), so the same product reported 11,192 listings on one page and 11,159
    # on another. Different numbers for the same thing is a bug even when both are right.
    lf = _scope(_t("listings_fact", cols))
    if op:
        lf = lf[lf.transaction_type == op]
    if q:
        # The dashboard folds the query exactly like the typeahead does, otherwise a
        # suggestion promising "54 listings" lands on an empty grid. Street is included
        # for the same reason.
        qt = _tokens(q)
        pc = next((t for t in qt if t.isdigit() and len(t) == 5), None)
        num = next((t for t in qt if t.isdigit() and len(t) < 5), None)
        words = [t for t in qt if not t.isdigit()]
        if pc:
            lf = lf[lf.postcode.fillna("") == pc]
        if words:
            hay = (lf.street.fillna("") + " " + lf.nom_barri.fillna("") + " " +
                   lf.district.fillna("")).map(_fold)
            for w in words:
                lf = lf[hay.loc[lf.index].str.contains(rf"\b{re.escape(w)}", regex=True)]
        if num is not None and "street_number" in lf.columns:
            # a house number is a REFINEMENT, not a wall: portals publish it on a small
            # slice of stock, so when nothing carries it the street result still stands
            exact = lf[lf.street_number.fillna("").astype(str).str.strip() == num]
            if len(exact):
                lf = exact
    matched = len(lf)                              # what the FILTER found, not the page size
    _label, col, asc = SORTS.get(sort, SORTS[DEFAULT_SORT])
    scores = investment_scores()        # tiles carry the position on every sort
    if sort == "opportunity":
        # VERDICT FIRST, then score inside it. Ranking on the raw score put "Check why" at
        # the top of a list headed "best investment opportunity": 34 of the top 40 were amber,
        # because the score's pressure term rewarded the same staleness the verdict warns
        # about. A grid that promises the best must lead with what it itself calls the best.
        # Unscored stock has no peer group, so it sorts last with a reason rather than being
        # dropped from a grid that claims to rank everything.
        rank = {"good": 0, "mid": 1, "bad": 2}
        lf = lf.assign(
            _verdict=lf.property_key.map(
                lambda k: rank.get((scores.get(k) or {}).get("v_band"), 3)),
            _score=lf.property_key.map(lambda k: (scores.get(k) or {}).get("score")))
        lf = lf.sort_values(["_verdict", "_score", "property_key"],
                            ascending=[True, False, True], na_position="last")
        col = None
    # na_position last in both directions: a listing with no days-on-market, no recorded
    # cut or no peer group is missing that fact, and missing is not "lowest"
    # property_key breaks ties so paging is stable: without it two listings at the same
    # price can swap order between requests and one of them is then never shown
    if col:
        lf = lf.sort_values([col, "property_key"], ascending=[asc, True], na_position="last")
    pages = max(1, -(-matched // limit))
    page = min(max(int(page or 1), 1), pages)
    start = (page - 1) * limit
    lf = lf.iloc[start:start + limit].reset_index(drop=True)
    out = _shape_cards(lf, scores)
    # a 517-entry page dropdown is unusable, so the jump list thins out with distance:
    # every page nearby, then a coarsening ladder to the ends
    near = set(range(max(1, page - 3), min(pages, page + 3) + 1))
    step = 10
    while step < pages:
        near.update(n for n in (page - step, page + step) if 1 <= n <= pages)
        step *= 5
    near.update({1, pages})
    return out, dict(matched=matched, page=page, pages=pages, limit=limit,
                     first=start + 1 if out else 0, last=start + len(out),
                     jump=sorted(near))

def listing_count():
    """In-scope stock, the same number every other surface reports."""
    return len(_scope(_t("listings_fact", ("property_key", "property_type", "price_per_m2",
                                           "built_m2"))))


def transaction_types():
    """What the fact table actually holds. The rent filter offers a market we have no
    stock for: the fotocasa rent path serves an interruption page and habitaclia's rent
    list returns no cards, so every rent crawl so far has emitted zero rows."""
    lf = _t("listings_fact", ("transaction_type",))
    return lf.transaction_type.value_counts().to_dict()


# ---- typeahead over the live model (street / barri / district / postcode / reference) ----
_SUGGEST_TTL = 600
_sugg = {"at": 0.0, "rows": []}


def _suggest_index():
    """One flat, ranked vocabulary of everything a user can type in the search box.
    Rebuilt on a timer because the crawler keeps adding streets while the app is open."""
    now = time.time()
    if now - _sugg["at"] > _SUGGEST_TTL or not _sugg["rows"]:
        lf = _t("listings_fact", ("property_key", "street", "nom_barri", "district", "postcode",
                                  "price_per_m2", "source_listing_ids"))
        rows = []
        for kind, col in (("street", "street"), ("barri", "nom_barri"), ("district", "district"),
                          ("postcode", "postcode")):
            s = lf[lf[col].fillna("").astype(str).str.strip() != ""]
            g = s.groupby(s[col].astype(str).str.strip())
            for name, grp in g:
                if kind == "postcode" and not re.match(r"^08\d{3}$", name):
                    continue
                ppm2 = grp.price_per_m2.median()
                rows.append(dict(kind=kind, value=name,
                                 label=name.title() if kind != "postcode" else name,
                                 n=int(len(grp)),
                                 ppm2=int(ppm2) if pd.notna(ppm2) else None))
        rows.sort(key=lambda r: -r["n"])
        _sugg["rows"] = rows
        _sugg["at"] = now
    return _sugg["rows"]


_REF_RE = re.compile(r"^[0-9]{6,12}$")

# People type addresses the way they are written on the street, not the way the portals
# store them. The fact table holds "balmes" and "provenca"; a user types "Carrer de Balmes"
# or "Provença". Both sides are therefore folded to the same shape before matching:
# accents removed, street-type words and articles dropped, then matched token by token.
_STREET_WORDS = {
    # full forms and the abbreviations people actually type on a keyboard
    "carrer", "carre", "calle", "c", "cl", "cr", "carretera", "ctra",
    "avinguda", "avenida", "avda", "av", "avgda", "avd",
    "passeig", "paseo", "pg", "psg", "pss", "passatge", "pge", "ptge",
    "rambla", "ramblas", "rbla", "rmbla", "ronda", "rda",
    "placa", "plaza", "pl", "plc", "plz", "via", "gv",
    "travessera", "travesera", "trav", "tra", "baixada", "bxda",
    "gran", "de", "del", "dels", "d", "la", "el", "les", "los", "las", "i", "y",
}
# the street parser sometimes swallows listing copy ("Piso en Carrer de Balmes, ideal como
# inversion"); these words are dropped so the real street still matches and ranks
_COPY_WORDS = {"piso", "pis", "apartamento", "apartament", "atico", "casa", "venta",
               "alquiler", "lloguer", "en", "junto", "ideal", "como", "inversion",
               "con", "para", "zona", "barrio", "barri"}
_ACCENTS = str.maketrans("àáâãäçèéêëìíîïñòóôõöùúûü", "aaaaaceeeeiiiinooooouuuu")


def _fold(s):
    return re.sub(r"[^a-z0-9\s]", " ", str(s or "").lower().translate(_ACCENTS))


def _tokens(s, keep_numbers=True):
    out = []
    for t in _fold(s).split():
        if t in _STREET_WORDS or t in _COPY_WORDS:
            continue
        if not keep_numbers and t.isdigit():
            continue
        out.append(t)
    return out


def suggest(q, limit=9):
    """Ranked address matches. Exact beats prefix beats all-tokens-present, then by how
    much stock sits behind it, so the canonical street outranks a copy-polluted variant."""
    raw = (q or "").strip()
    if not raw:
        return []
    qt = _tokens(raw)
    if not qt:
        # The whole query is a street-type word or abbreviation: "pg", "c/", "avda",
        # "carrer de". Those say what KIND of street it is, never which one, and the fact
        # table stores none of them, so there is nothing to filter on yet. Offer the
        # busiest streets instead of an empty panel, and let the next letter narrow it.
        return [dict(kind=r["kind"], value=r["value"], label=r["label"], rank=0, n=r["n"],
                     sub=(f"{r['n']} listings" + (f" · median €{r['ppm2']:,}/m²" if r["ppm2"] else "")))
                for r in _suggest_index() if r["kind"] == "street"][:limit]
    number = next((t for t in qt if t.isdigit()), None)
    qwords = [t for t in qt if not t.isdigit()] or qt
    qjoin = " ".join(qwords)

    out = []
    for r in _suggest_index():
        vt = _tokens(r["value"])
        if not vt:
            continue
        vjoin = " ".join(vt)
        if vjoin == qjoin:
            rank = 0
        elif vjoin.startswith(qjoin):
            rank = 1
        elif all(any(v.startswith(w) for v in vt) for w in qwords):
            rank = 2                              # every word typed appears in the name
        elif qjoin in vjoin:
            rank = 3
        else:
            continue
        sub = f"{r['n']} listing{'s' if r['n'] != 1 else ''}"
        if r["ppm2"]:
            sub += f" · median €{r['ppm2']:,}/m²"
        label = r["label"]
        value = r["value"]
        if number and r["kind"] == "street":      # "balmes 45" keeps the number in the filter
            label = f"{label} {number}"
            value = f"{value} {number}"
            sub = f"number {number} · {sub} on this street"
        out.append(dict(kind=r["kind"], value=value, label=label, sub=sub,
                        rank=rank, n=r["n"]))
    out.sort(key=lambda r: (r["rank"], -r["n"]))
    out = out[:limit]

    # a bare number is a portal reference: resolve it straight to the property
    if _REF_RE.match(q):
        lf = _t("listings_fact", ("property_key", "source_listing_ids", "nom_barri", "current_price"))
        for _, r in lf.iterrows():
            ids = r.source_listing_ids if r.source_listing_ids is not None else []
            if any(str(x).split(":", 1)[-1] == q for x in ids):
                out.insert(0, dict(kind="reference", value=r.property_key,
                                   label=f"Reference {q}",
                                   sub=f"{r.nom_barri or 'Barcelona'} · €{int(r.current_price or 0):,}",
                                   rank=0, n=1))
                break
    return out

def property_detail(pk):
    cols = ("property_key", "n_sources", "source_domains", "urls", "source_listing_ids",
            "transaction_type", "property_type", "nom_barri", "district", "postcode",
            "current_price", "first_price", "min_price", "max_price", "price_cut_count",
            "price_per_m2", "built_m2", "rooms", "baths", "days_on_market", "energy_rating",
            "is_rented_with_tenants", "is_auctioned", "image_count")
    lf = _t("listings_fact", cols)
    row = lf[lf.property_key == pk]
    if not len(row):
        return None
    r = row.iloc[0]
    def I(x, d=0): return int(x) if pd.notna(x) else d
    def lst(x): return list(x) if x is not None and len(x) else []
    doms, urls, refs = lst(r.source_domains), lst(r.urls), lst(r.source_listing_ids)
    sources = [dict(domain=doms[j], url=(urls[j] if j < len(urls) else None),
                    ref=(str(refs[j]) if j < len(refs) else "")) for j in range(len(doms))]
    if not sources:
        sources = [dict(domain="portal", url=None, ref="")]
    return dict(id=pk, operation=r.transaction_type or "sale",
        property_type=(r.property_type or "Property").title(), barri=(r.nom_barri or "Barcelona"),
        district=(r.district or "Barcelona"), postcode=(r.postcode or ""),
        price=I(r.current_price), ppm2=I(r.price_per_m2), surface=I(r.built_m2),
        bedrooms=I(r.rooms), bathrooms=I(r.baths),
        energy=(r.energy_rating if pd.notna(r.energy_rating) else None),
        is_rented=bool(r.is_rented_with_tenants) if pd.notna(r.is_rented_with_tenants) else False,
        is_auction=bool(r.is_auctioned) if pd.notna(r.is_auctioned) else False,
        n_sources=I(r.n_sources, len(sources)), first_price=I(r.first_price) or None,
        min_price=I(r.min_price) or None, max_price=I(r.max_price) or None,
        price_cut_count=I(r.price_cut_count), dom=I(r.days_on_market),
        sources=sources, photo=_GRAD[I(r.rooms) % len(_GRAD)],
        n_photos=_photo_count_exact(r.image_count, r.source_listing_ids))

# ---- ACM valuation at POSTCODE grain (per-zip; the client's ask) ----
import re as _re
def _intent_line():
    """The forward-looking line every agent gets, so 'where is this heading' is answerable
    from a legally required filing rather than from the model's imagination."""
    try:
        p = demand_pipeline()
        c = cedula_pipeline()
        top = intent_by_postcode()[:5]
    except Exception:
        return "Forward supply signal: unavailable."
    try:
        a = absorption_city()
        absorb = (f"ABSORPTION: citywide {a['months']} months of inventory "
                  f"({a['listings']:,} listings on the market against {a['tx12m']:,} transactions "
                  f"in 12 months). Balanced is 5-6 months; below that the seller sets terms, above "
                  f"it the buyer does. Fastest-clearing barris: "
                  + ", ".join(f"{r['barri']} {r['months']}mo" for r in a["fastest"])
                  + ". Slowest: " + ", ".join(f"{r['barri']} {r['months']}mo" for r in a["slowest"])
                  + ". NOTE: pricing above peers does NOT predict time on market in this data "
                    "(within a size band the spread is only 69-89 days across the whole premium "
                    "range), so never advise a price cut as a way to sell faster.\n")
    except Exception:
        absorb = ""
    try:
        L = listing_leads()[:6]
        leads = ("LISTING PROSPECTS (cedules d'habitabilitat expiring within 12 months or in "
                 "process, per barri, divided by the listings already competing there — a cedula "
                 "is legally required to sell, so an expiring one is an owner who must act; no "
                 "owner is named and none of this is personal data). Best barris to prospect: "
                 + ", ".join(f"{r['barri']} {r['per_listing']} per rival listing "
                             f"({r['expiring']} expiring, {r['in_process']} in process, "
                             f"{r['listed']} listed, {r['months']}mo inventory)" for r in L)
                 + ".\n")
    except Exception:
        leads = ""
    try:
        t = tourist_pressure()[:5]
        hut = ("TOURIST PRESSURE (HUT licences per 100 listings on the market): "
               + ", ".join(f"{r['barri']} {r['per_100']} ({r['licences']} licences)" for r in t)
               + ". A tourist let earns more per night but Barcelona froze new licences and has "
                 "moved to end them, so treat the premium as contingent on a policy being "
                 "withdrawn, never as durable yield.\n")
    except Exception:
        hut = ""
    try:
        af = affordability()
        cheap, dear = af[:3], af[-3:]
        aff = ("AFFORDABILITY (median asking price divided by median household income in that "
               "barri — this says WHO THE BUYER IS, not how fast stock clears). Local money can "
               "reach: " + ", ".join(f"{r['barri']} {r['pti']}x" for r in cheap)
               + f". LEAST AFFORDABLE of all is {af[-1]['barri']} at {af[-1]['pti']}x; the rest of "
                 "the top three, in order, are: "
               + ", ".join(f"{r['barri']} {r['pti']}x" for r in reversed(dear))
               + ". Measured against months of inventory this correlates only r=0.26, so use it "
                 "to describe the buyer pool and never to forecast a sale.\n")
    except Exception:
        aff = ""
    return (
        absorb + leads + hut + aff +
        "FORWARD SIGNALS. Two DIFFERENT legal instruments — do not conflate them:\n"
        f"(a) ENERGY CERTIFICATE, required to ADVERTISE a dwelling and states whether it is for "
        f"sale or rent, so it leads LISTINGS. Data to {p['latest']}: last 90 days {p['sale90']:,} "
        f"sale-intent ({p['sale_delta']:+.1f}% vs prior 90d) and {p['rent90']:,} rent-intent filings, "
        f"against {p['listed']:,} live listings = {p['ratio']} per listing citywide. Highest "
        "intent-per-listing postcodes (supply forming faster than it has surfaced): "
        + ", ".join(f"{r['postcode']} {r['ratio']}x" for r in top) + ".\n"
        f"(b) CEDULA D'HABITABILITAT, required to COMPLETE a transfer or a letting — the notary "
        f"needs it at the deed — so it leads TRANSACTIONS, and it does NOT distinguish sale from "
        f"rent. Data to {c['latest']}: {c['in_process']:,} applications in process, "
        f"{c['expiring_12m']:,} grants expiring within 12 months (each an owner who must renew "
        f"before they can legally sell or let), {c['applied90']:,} applied in the last 90 days.\n"
        "Neither lag is measured, so never quote a lead time in days or weeks.")


def chat_context(user_msg=""):
    """Grounded system prompt for the local LLM: live Barcelona RE facts + the model's shape."""
    kp = market_kpis()
    ask = asking_by_district()
    mom = momentum_by_district()
    g = gaps()
    lines = [
        "You are Barcelona AI, a real-estate market analyst for an investor buying and selling "
        "individual residential properties (some with tenants, some small office) in Barcelona.",
        "Answer ONLY from the live data below or from figures the user gives. If a number is not "
        "here or would need a gap table, say so plainly. Be concise and quantitative. No markdown headers.",
        "",
        "LIVE DATA (read-only). Never name a table, column or model in your answer; "
        "describe the source in plain words, e.g. 'de-duplicated portal listings' or "
        "'the notarial register':",
        "Market KPIs: " + " | ".join(f"{k['label']} = {k['value']} ({k['delta']})" for k in kp),
        # named explicitly, because the model answered the citywide median with a district
        # figure and called it citywide
        f"The CITYWIDE median asking price is {kp[0]['value']}/m2. The per-district numbers "
        f"below are NOT the citywide figure; do not quote one as the other.",
        "Median asking EUR/m2 by district: " + ", ".join(f"{d} {v}" for d, v in ask),
        "Demand momentum (12m vs prior 12m) by district: " + ", ".join(f"{d} {v}%" for d, v in mom),
        # The history rule in AGENT_SYSTEM was loosened to say these windows exist. That
        # loosening is only safe if the numbers are actually here: permission to answer
        # about the past, with nothing behind it, is the exact setup for an invented
        # figure. So the series ships in the context, or the rule should not have changed.
        _history_line(),
        _intent_line(),
        "Geography: 1 city > 10 districts > 73 barris > 1068 sections; postcode is a weighted BRIDGE, not a level.",
        "ACM valuation is composed live at POSTCODE grain: median asking comps vs cadastral (bridged to "
        "barris), asking/cadastral ~6x is the Barcelona norm.",
        "Named data GAPS (no source yet, so cannot answer): " + ", ".join(x["entity"] for x in g) + ".",
    ]
    m = _re.search(r"\b(08\d{3})\b", user_msg or "")
    if m:
        try:
            v = acm_valuation(m.group(1))
            lines += ["", f"VALUATION for postcode {v['postcode']} (subject {v['subject_m2']} m2): "
                      f"estimate EUR {v['estimate']:,}, range {v['low']:,}-{v['high']:,}, "
                      f"median EUR{v['median_ppm2']}/m2, N={v['n_comps']} comps, confidence {v['confidence']}, "
                      f"asking/cadastral {v['ratio']}x."]
        except Exception:
            pass
    return "\n".join(lines)

_ARTICLES_CA = ("el ", "la ", "els ", "les ", "l'", "es ")


def _barri_short(name, limit=24):
    """Chip-sized barri name. The full name always travels alongside in a title.

    Catalan barri names lead with an article and several run past forty
    characters ("Diagonal Mar i el Front Maritim del Poblenou"), which on a phone
    pushes the postcode off the chip. The article carries no information once the
    name is a label, so it goes first, then a word-boundary trim.
    """
    s = str(name or "").strip()
    low = s.lower()
    for a in _ARTICLES_CA:
        if low.startswith(a):
            s = s[len(a):]
            break
    if len(s) <= limit:
        return s
    cut = s[:limit].rsplit(" ", 1)[0]
    return (cut or s[:limit]).rstrip(" ,") + "…"


def postcode_barris(postcodes, floor=0.05):
    """{postcode: {barri, share, n_barris}} using the dominant barri as the label.

    A postcode is NOT a barri: 145 of 291 span more than one, which is why
    re_postcode_barri carries weights at all. Labelling with the dominant barri is
    a naming convenience, never an allocation, so `n_barris` travels with it and
    the UI says so when the postcode genuinely straddles. Values are still
    allocated proportionally everywhere they are computed.
    """
    want = {str(p) for p in postcodes}
    xw = _t("re_postcode_barri", ("postcode", "codi_barri", "nom_barri", "share_of_postcode"))
    xw = xw[xw.postcode.astype(str).isin(want) & (xw.share_of_postcode >= floor)]
    out = {}
    for pc, g in xw.groupby(xw.postcode.astype(str)):
        g = g.sort_values("share_of_postcode", ascending=False)
        top = g.iloc[0]
        out[pc] = dict(barri=str(top.nom_barri), share=float(top.share_of_postcode),
                       n_barris=int(len(g)))
    return out


def acm_postcodes(n=8):
    lf = _t("listings_fact", ("postcode", "transaction_type", "price_per_m2"))
    s = lf[(lf.transaction_type == "sale") & (lf.price_per_m2 > 1000) & (lf.price_per_m2 < 20000) &
           (lf.postcode.fillna("").str.match(r"^08\d{3}$"))]
    g = s.groupby("postcode").size().sort_values(ascending=False).head(n)
    codes = [str(p) for p in g.index]
    lab = postcode_barris(codes)

    out = []
    for p, v in g.items():
        p = str(p)
        b = lab.get(p) or {}
        name = b.get("barri") or ""
        others = max(int(b.get("n_barris", 1)) - 1, 0)
        out.append(dict(
            postcode=p, n=int(v),
            barri=name,
            barri_short=_barri_short(name) if name else "",
            others=others,
            # spelt out for the tooltip, because "+2" on its own invites the reader
            # to assume the chip is the whole story
            title=(f"{name} · postcode {p} · {int(v):,} listings"
                   + (f" · postcode also covers {others} other "
                      f"barri{'s' if others > 1 else ''}" if others else "")
                   if name else f"postcode {p} · {int(v):,} listings")))
    return out

# The ACM page answers the brief literally. Alejandro's ask, in his words via Arnaud's
# voice memo (2026-07-28) and confirmed in the Bartholdi Real Estate Case thread:
# "evolution of pricing ... per zip code, per square meters, per type of buildings",
# for "individual properties, so with tenants ... residential, or a bit of offices".
# Yves added the street grain the same week ("#2 Alejandro Julia. Property prices by
# street."). Each chart below is one of those clauses; nothing here is decorative.

# His scope filter: residential, plus small office. Portal type vocabularies are messy
# and multilingual, so they are folded to one readable label rather than shown raw.
_TYPE_LABEL = {
    "flat": "Flat", "apartment": "Flat", "piso": "Flat", "atico": "Penthouse",
    "attic": "Penthouse", "ático": "Penthouse", "penthouse": "Penthouse",
    "duplex": "Duplex", "dúplex": "Duplex", "loft": "Loft", "studio": "Studio",
    "estudio": "Studio", "study": "Studio", "house": "House", "casa": "House",
    "house_chalet": "House", "chalet": "House", "semidetachedhouse": "House",
    "countryhouse": "House", "groundfloorwithgarden": "Ground floor",
    "ground_floor": "Ground floor", "office": "Office", "oficina": "Office",
}
_OUT_OF_SCOPE = {"trastero", "garage", "parking", "land", "solar"}   # not what he buys


def _scope(lf):
    """Residential + small office only, priced sanely, real floor area, ON THE MARKET.

    The liveness clause is the one that has to be here rather than at each call site.
    listings_fact can now be built with the archival idealista sightings included
    (INCLUDE_ARCHIVAL in build_listings_fact), which is what gives per-unit asking
    history, and the cost is that the table then also holds properties last advertised
    in 2019. Every current-market surface in this app funnels through _scope, so this
    is the single place that decides what "on the market" means. Written defensively
    because the column only exists once the fact table has been rebuilt with the flag;
    until then nothing is archival and the filter is a no-op.
    """
    t = lf.property_type.fillna("").str.lower()
    out = lf[(~t.isin(_OUT_OF_SCOPE)) & (lf.price_per_m2 > 1000) &
             (lf.price_per_m2 < 20000) & (lf.built_m2 > 20)]
    if "currently_listed" in out.columns:
        out = out[out.currently_listed.fillna(True)]
    return out


def _type_label(v):
    s = str(v or "").strip().lower()
    return _TYPE_LABEL.get(s, s.replace("_", " ").title() or "Other")


# A median drawn as a bare bar claims a precision it does not have. In postcode
# 08025 the loft group is five listings with a standard deviation of 2,464 on a
# median of 3,034: a coin flip, drawn the same weight as the 272-listing flat
# group beside it. So every group estimate here ships with an interval, and the
# interval is what the reader is meant to look at.
#
# Three choices worth stating, because each changes the number:
#
# 1. RESAMPLE CLUSTERS, NOT ROWS. listings_fact holds 12,987 in-scope rows across
#    6,352 distinct block_keys, and block_key is street + area bucket + floor,
#    which resolves to a single physical unit about 86% of the time. Two rows in
#    one block are usually the same flat on two portals that survived dedup, so
#    they are not independent evidence. Resampling rows would narrow every
#    interval by roughly sqrt(2) and the narrowing would be fiction.
# 2. WORK ON THE LOG. Asking price per m2 is right-skewed (skew 1.22); logged it
#    is near symmetric (-0.31). The bootstrap runs on logs and the interval is
#    exponentiated back, so it is multiplicative around the median rather than
#    symmetric in euros.
# 3. A FIXED SEED. The same postcode must produce the same interval on every
#    reload. A confidence interval that twitches between refreshes reads as a
#    bug to anyone watching, and rightly so.
_BOOT = 1500
_MIN_LISTINGS = 8      # same floor the investment score already uses for a peer group
_MIN_BLOCKS = 5        # ...and it must be that many DISTINCT physical locations


def _cluster_bootstrap_median(values, clusters, n_boot=_BOOT, seed=17):
    """Percentile CI for a median, resampling whole clusters with replacement.

    Returns (lo, hi) in the units of `values`, or None when there is not enough
    independent evidence to say anything.
    """
    v = np.asarray(values, dtype="float64")
    c = np.asarray(clusters)
    ok = np.isfinite(v) & (v > 0)
    v, c = v[ok], c[ok]
    uniq = pd.unique(c)
    if len(v) < _MIN_LISTINGS or len(uniq) < _MIN_BLOCKS:
        return None

    logs = np.log(v)
    by_cluster = [logs[c == u] for u in uniq]
    rng = np.random.default_rng(seed)
    k = len(by_cluster)
    draws = rng.integers(0, k, size=(n_boot, k))
    meds = np.empty(n_boot)
    for i in range(n_boot):
        meds[i] = np.median(np.concatenate([by_cluster[j] for j in draws[i]]))
    lo, hi = np.percentile(meds, [2.5, 97.5])
    return float(np.exp(lo)), float(np.exp(hi))


def group_intervals(df, by, label_fn=None, top=None):
    """[{label, n, blocks, median, lo, hi, width_pct}] for groups with enough evidence.

    Groups that cannot clear the floor are NOT drawn with a shrugging interval;
    they are returned separately so the page can say what it is not showing.
    """
    shown, thin = [], []
    for key, g in df.groupby(by):
        label = label_fn(key) if label_fn else str(key)
        n, blocks = len(g), int(g.block_key.nunique())
        med = float(g.price_per_m2.median())
        ci = _cluster_bootstrap_median(g.price_per_m2.values, g.block_key.values)
        if ci is None:
            thin.append(dict(label=label, n=n, blocks=blocks, median=int(med)))
            continue
        lo, hi = ci
        shown.append(dict(label=label, n=n, blocks=blocks, median=int(round(med)),
                          lo=int(round(lo)), hi=int(round(hi)),
                          # how wide the interval is relative to the estimate; this
                          # is the honest "how much should I trust this row" number
                          width_pct=round(100.0 * (hi - lo) / med, 1)))
    shown.sort(key=lambda r: -r["median"])
    thin.sort(key=lambda r: -r["n"])
    if top:
        shown = shown[:top]
    return shown, thin


def acm_charts(postcode="08002", min_n=3, top_streets=8):
    """The four requirement clauses as chart-ready series, all at postcode grain."""
    cols = ("postcode", "transaction_type", "property_type", "price_per_m2", "built_m2",
            "current_price", "days_on_market", "street", "is_rented_with_tenants",
            "price_cut_count", "codi_barri", "block_key")
    lf = _scope(_t("listings_fact", cols))
    sale = lf[lf.transaction_type == "sale"]
    here = sale[sale.postcode == postcode]

    # ---- per type of buildings ----
    ty = here.assign(lbl=here.property_type.map(_type_label))
    by_type = sorted([(f"{k} ({int(v.count())})", int(v.median()))
                      for k, v in ty.groupby("lbl").price_per_m2 if v.count() >= min_n],
                     key=lambda r: -r[1])
    type_ci, type_thin = group_intervals(ty, "lbl")

    # ---- per street (Yves' clause) ----
    st = here[here.street.fillna("").str.strip() != ""]
    stg = st.assign(s=st.street.str.strip().str.title())
    by_street = sorted([(f"{k} ({int(v.count())})", int(v.median()))
                        for k, v in stg.groupby("s").price_per_m2 if v.count() >= 2],
                       key=lambda r: -r[1])[:top_streets]
    street_ci, street_thin = group_intervals(stg, "s", top=top_streets)

    # ---- per square metre: where this postcode's asks actually sit ----
    vals = sorted(here.price_per_m2.tolist())
    dist = dict(values=vals,
                median=int(pd.Series(vals).median()) if vals else 0,
                p25=int(pd.Series(vals).quantile(.25)) if vals else 0,
                p75=int(pd.Series(vals).quantile(.75)) if vals else 0)

    # ---- with tenants: the scope he actually buys in ----
    def seg(df, flag):
        s = df[df.is_rented_with_tenants == flag]
        if not len(s):
            return None
        return dict(n=int(len(s)), ppm2=int(s.price_per_m2.median()),
                    dom=int(s.days_on_market.median()) if s.days_on_market.notna().any() else None)
    tenancy = dict(city_tenanted=seg(sale, True), city_vacant=seg(sale, False),
                   here_tenanted=seg(here, True), here_vacant=seg(here, False))
    if tenancy["city_tenanted"] and tenancy["city_vacant"]:
        a, b = tenancy["city_tenanted"]["ppm2"], tenancy["city_vacant"]["ppm2"]
        tenancy["discount_pct"] = round((a / b - 1) * 100, 1)
        tenancy["dom_gap"] = (tenancy["city_tenanted"]["dom"] or 0) - (tenancy["city_vacant"]["dom"] or 0)

    # ---- evolution: transactions per year, bridged postcode -> barri by point share ----
    # Asking prices have no time depth yet (one crawl window), and the cadastral panel is
    # frozen by law (~1% in 8 years), so neither is an honest trajectory. Realised notarial
    # volume is, and it is the demand signal the brief asks to see move.
    # The panel suppresses small cells, and the upstream write turned those suppressed
    # cells into 0 rather than null: el Barri Gotic reads 0 residential transactions for
    # 2021, 2024 and 2025, which is not credible for the centre of Barcelona. So a 0 here
    # means UNREPORTED, not none. Two consequences, both handled rather than plotted:
    #   - a postcode series is only used when the barris carrying it actually reported;
    #   - the city series is shown per REPORTING barri, because the count of reporting
    #     barris swings 20..58 of 73 by year and a raw total would read as a market crash
    #     in 2023 when it is really a reporting artefact.
    share = _postcode_barris(postcode)
    w = {int(r.codi_barri): float(r.share_of_postcode) for _, r in share.iterrows()}
    tot = sum(w.values()) or 1.0
    pan = _t("re_fact_barri_signal", ("codi_barri", "year", "tx_residencial"))
    pan = pan.assign(tx=pan.tx_residencial.where(pan.tx_residencial > 0))   # 0 == unreported
    local = pan[pan.codi_barri.isin(w)]
    years, tx, cover = [], [], []
    for y, g in local.groupby("year"):
        got = g.dropna(subset=["tx"])
        covered = sum(w.get(int(r.codi_barri), 0) for _, r in got.iterrows()) / tot
        if covered < 0.5:
            continue
        years.append(int(y))
        tx.append(round(sum(float(r.tx) * w.get(int(r.codi_barri), 0) / tot
                            for _, r in got.iterrows()) / covered))
        cover.append(len(got))
    evo_scope = f"postcode {postcode}"
    evo_unit = "transactions"
    if len(years) < 4:                                 # too gappy to read as a trajectory
        rep = pan.dropna(subset=["tx"]).groupby("year")
        years = [int(y) for y in rep.groups]
        tx = [round(float(g.tx.sum()) / len(g)) for _, g in rep]
        cover = [len(g) for _, g in rep]
        evo_scope = "Barcelona, per reporting barri"
        evo_unit = "transactions per barri"
    order = sorted(range(len(years)), key=lambda i: years[i])
    years = [years[i] for i in order]; tx = [tx[i] for i in order]; cover = [cover[i] for i in order]
    partial = years[-1] if years else None            # current year is year-to-date, not a full year

    cut = here.price_cut_count.fillna(0)
    return dict(by_type=by_type, by_street=by_street,
                type_ci=type_ci, type_thin=type_thin,
                street_ci=street_ci, street_thin=street_thin,
                dist=dist, tenancy=tenancy,
                evo_years=[str(y) for y in years], evo_tx=tx, evo_partial=str(partial),
                evo_scope=evo_scope, evo_unit=evo_unit, evo_reporting=cover,
                cut_share=round((cut > 0).mean() * 100) if len(cut) else 0,
                city_cut_share=round((sale.price_cut_count.fillna(0) > 0).mean() * 100),
                n_here=len(here), n_types=len(by_type), n_streets=len(by_street))


def similar_barris(codi_barri, k=5):
    """Barris whose market behaves like this one, by embedding similarity.

    re_barri_profile holds a written profile per barri and its 2048-dim Qwen3 embedding.
    Be precise about what that means: those profiles are generated from transaction VOLUME
    and MOMENTUM, so similarity is similarity of demand regime, not of character, price or
    building stock. A barri that trades like Gracia is not necessarily a barri that looks
    like it, and the label says regime rather than pretending otherwise.
    """
    try:
        p = _t("re_barri_profile", ("codi_barri", "nom_barri", "nom_districte", "profile",
                                    "regime", "delta_pct", "recent_12m", "vector"))
    except Exception:
        return []
    import numpy as np
    row = p[p.codi_barri == int(codi_barri)]
    if not len(row):
        return []
    v = np.asarray(row.iloc[0].vector, dtype=float)
    others = p[p.codi_barri != int(codi_barri)]
    M = np.vstack([np.asarray(x, dtype=float) for x in others.vector])
    sim = (M @ v) / (np.linalg.norm(M, axis=1) * np.linalg.norm(v) + 1e-12)
    idx = np.argsort(-sim)[:k]
    absorb = {r["codi_barri"]: r for r in absorption_by_barri()}
    out = []
    for i in idx:
        r = others.iloc[int(i)]
        a = absorb.get(int(r.codi_barri))
        out.append(dict(codi_barri=int(r.codi_barri), barri=r.nom_barri,
                        district=r.nom_districte, regime=r.regime,
                        delta=round(float(r.delta_pct), 1) if pd.notna(r.delta_pct) else None,
                        tx12m=int(r.recent_12m) if pd.notna(r.recent_12m) else None,
                        similarity=round(float(sim[int(i)]), 3),
                        months=a["months"] if a else None,
                        ppm2=a["ppm2"] if a else None))
    return out


def affordability(min_listings=10):
    """Median asking price against median household income, per barri.

    This answers WHO THE BUYER IS, which changes how a listing is marketed. Stock in
    Pedralbes costs 58.6x local median income and stock in Ciutat Meridiana 7.3x, so the
    first is sold to money from outside the barri and the second to people who live there.

    It is NOT a predictor of how fast stock clears, and the measurement says so: against
    months of inventory the correlation is r=0.256, which is a real direction and a weak
    one, roughly 6% of the variance. Price per m2 (r=0.01) and income alone (r=-0.04) carry
    none at all. Shown as description, never as a forecast.
    """
    m = _t("re_barri_master", ("codi_barri", "nom_barri", "income_median_eur", "gini"))
    lf = _scope(_t("listings_fact", ("codi_barri", "property_type", "price_per_m2",
                                     "built_m2", "current_price")))
    lf = lf[lf.codi_barri.notna()]
    g = lf.groupby(lf.codi_barri.astype(int)).agg(price=("current_price", "median"),
                                                  ppm2=("price_per_m2", "median"),
                                                  n=("current_price", "size"))
    absorb = {r["codi_barri"]: r for r in absorption_by_barri()}
    out = []
    for _, r in m.iterrows():
        c = int(r.codi_barri)
        if c not in g.index or pd.isna(r.income_median_eur) or g.loc[c, "n"] < min_listings:
            continue
        a = absorb.get(c)
        out.append(dict(codi_barri=c, barri=r.nom_barri,
                        income=int(r.income_median_eur), price=int(g.loc[c, "price"]),
                        ppm2=int(g.loc[c, "ppm2"]), listed=int(g.loc[c, "n"]),
                        pti=round(g.loc[c, "price"] / r.income_median_eur, 1),
                        gini=round(float(r.gini), 3) if pd.notna(r.gini) else None,
                        months=a["months"] if a else None))
    return sorted(out, key=lambda r: r["pti"])


def tourist_pressure(min_listings=10):
    """Tourist-use dwelling licences per barri, normalised against the stock on the market.

    This matters to the client's stated scope rather than being trivia. He buys tenanted
    residential, and an HUT licence is both a yield driver (a tourist let earns more per
    night) and a regulatory risk (Barcelona froze new licences and has moved to end them,
    so the premium is contingent on a policy that is being withdrawn).

    Normalised per 100 listings, because 1,783 licences in la Dreta de l'Eixample against
    852 listings is a different market from 573 in el Poble Sec against far fewer.
    """
    m = _t("re_barri_master", ("codi_barri", "nom_barri", "hut_licences", "hut_places"))
    lf = _scope(_t("listings_fact", ("codi_barri", "property_type", "price_per_m2", "built_m2")))
    lf = lf[lf.codi_barri.notna()]
    stock = lf.groupby(lf.codi_barri.astype(int)).size()
    out = []
    for _, r in m.iterrows():
        if pd.isna(r.hut_licences):
            continue
        code = int(r.codi_barri)
        listed = int(stock.get(code, 0))
        if listed < min_listings:
            continue
        out.append(dict(codi_barri=code, barri=r.nom_barri, licences=int(r.hut_licences),
                        places=int(r.hut_places) if pd.notna(r.hut_places) else None,
                        listed=listed, per_100=round(r.hut_licences / listed * 100, 1)))
    return sorted(out, key=lambda r: -r["per_100"])


"""Investment screen.

This grid is for someone buying assets, not someone buying a home, so the default order is
opportunity rather than price. Four components, each from data we actually hold, each shown
on the tile so the number is auditable rather than magic:

  DISCOUNT     its EUR/m2 against the median of its true peers (same barri, same building
               type, same size band, at least 8 of them). Buying below comparable stock is
               value on the day of purchase and does not depend on any forecast.
  PRESSURE     the seller's position: cuts already made, and time on market against the
               barri's own median. A seller 200 days in who has cut twice negotiates
               differently from one who listed last week.
  LIQUIDITY    the barri's months of inventory. This is the exit, and it is the component
               most often ignored: a cheap asset in a barri carrying 20 months of stock is
               not cheap, it is stuck.
  COMPETITION  sale-intent filings per live listing at its postcode. High means more rival
               stock is forming before you would come to sell.

Deliberately NOT in the score, because we cannot see it: condition, legal state, tenancy
terms, achievable rent, and therefore yield. This ranks OPPORTUNITY TO INVESTIGATE. It does
not predict a return, and nothing in the app says it does.
"""
_W = dict(discount=0.40, pressure=0.25, liquidity=0.20, competition=0.15)

# Status bands for the tile. Thresholds live here, once, so the colour on screen can be
# traced to a rule instead of a designer's eye. Colour is SECONDARY: every value keeps its
# number and its label, so the tile still reads correctly in greyscale or with CVD.
#
# Days on market is the one that cuts both ways and is banded honestly as DISTANCE FROM
# NORMAL, not as good or bad: stock sitting at three times its barri's median is leverage
# for a buyer AND a warning that the market has already refused it at this price. The score
# treats that as pressure; the colour treats it as something to check. Both are true.
# The three fixed-threshold bands are absolute because the rule means something in itself:
# 10% under comparable stock is a discount at any point in the cycle, an eight-month exit is
# slow whatever else is happening, and twice the barri's own median is late by construction.
_BANDS = {
    "discount": ((10, "good"), (-5, "mid"), (-1e9, "bad")),       # % below peers
    "months":   ((4, "good"), (8, "mid"), (1e9, "bad")),          # lower is better: exit speed
    "dom_x":    ((1.0, "good"), (2.0, "mid"), (1e9, "bad")),      # lower is better: x barri median
}
# The SCORE has no natural zero, so a fixed cut is arbitrary: at >=70 only 278 of 8,256
# listings scored "good" and 6,489 read as poor, which paints the grid red and tells the eye
# nothing. It is banded against its own distribution instead — top quartile, middle half,
# bottom quartile — so the colour answers "good FOR THIS MARKET", which is the only question
# a screen of one city can honestly answer.
_SCORE_Q = (0.75, 0.25)


# THE TILE VERDICT. Four separately-coloured numbers make the reader integrate them, and
# they routinely disagree: the best-scoring stock in this market is deeply below peers AND
# far past its barri's normal days. A green light on that alone would be dangerous, so the
# verdict is rule-based, states which rule fired, and carries a WORD as well as a colour.
#
#   INVESTIGATE  a real value edge with a workable exit and nothing odd about its age
#   CHECK WHY    the discount is real but something is unexplained: stale or illiquid.
#                Cheap-and-refused is the most common shape of a trap in this data.
#   PASS         no value edge: at or above comparable stock, or barely under it and slow
#
# Thresholds, and why each is where it is:
#   10% below peers  under that the gap sits inside the noise of a median over >=8 peers
#   8 months exit    NEEDS REBASING. It was set when the city ran 5.9 months, so 8+ was
#                    materially worse than balanced. The city now computes 7.7 (10,454
#                    in-scope listings over 16,381 realised transactions, barri median 6.3),
#                    so 8 sits just above the middle of the market and flags 48% of stock as
#                    illiquid, while the 4-month "good" cut catches only 3%. That is the same
#                    degenerate banding the score comment below warns about. The most likely
#                    cause is coverage, not the market: the coordinate backfill took
#                    codi_barri from 61% to 81.5%, which put listings into the numerator
#                    without changing realised transactions. Confirm that before moving the
#                    cuts, because rebasing to a number that moved for a data reason would
#                    bake the artefact in.
#   3x barri days    2x is ordinary (26% of stock); 3x is the tail where "the market has
#                    already refused this at this price" becomes the likeliest reading
VERDICTS = {
    "good": ("Investigate", "below comparable stock, workable exit, nothing odd about its age"),
    "mid":  ("Check why", "the discount is real but it is stale or the exit is slow"),
    "bad":  ("Pass", "no value edge against comparable stock"),
}


def verdict(inv):
    """('good'|'mid'|'bad', label, reason) for one scored listing."""
    if not inv:
        return None
    disc = inv.get("disc_pct")
    months = inv.get("months")
    dom_x = inv.get("dom_x")
    if disc is None:
        return None
    stale = dom_x is not None and dom_x >= 3
    illiquid = months is not None and months >= 8

    if disc < 0:
        return ("bad", *VERDICTS["bad"][:1], "asks above comparable stock")
    if disc < 10:
        if illiquid:
            return ("bad", VERDICTS["bad"][0], "barely under peers and a slow exit")
        return ("mid", VERDICTS["mid"][0], "priced close to comparable stock")
    # a real discount from here on: the question is whether anything explains it
    if stale and illiquid:
        return ("mid", VERDICTS["mid"][0],
                f"{disc:.0f}% under peers but {dom_x:.0f}x the barri's normal days and a "
                f"{months:.0f}-month exit")
    if stale:
        return ("mid", VERDICTS["mid"][0],
                f"{disc:.0f}% under peers but {dom_x:.0f}x the barri's normal days on market")
    if illiquid:
        return ("mid", VERDICTS["mid"][0],
                f"{disc:.0f}% under peers but the barri needs {months:.0f} months to clear")
    exit_txt = f"{months:.0f}-month exit, " if months is not None else ""
    return ("good", VERDICTS["good"][0],
            f"{disc:.0f}% under peers, {exit_txt}normal time on market")


def _band(metric, value, lower_is_better=False):
    if value is None or pd.isna(value):
        return None
    for cut, name in _BANDS[metric]:
        if (value <= cut) if lower_is_better else (value >= cut):
            return name
    return "bad"


def _investment_frame():
    cols = ("property_key", "codi_barri", "nom_barri", "postcode", "property_type",
            "price_per_m2", "built_m2", "current_price", "days_on_market", "price_cut_count",
            "is_rented_with_tenants", "rooms", "baths", "n_sources", "image_count",
            "source_listing_ids", "transaction_type", "street", "is_auctioned")
    lf = _scope(_t("listings_fact", cols))
    lf = lf[lf.codi_barri.notna() & lf.built_m2.notna()].copy()
    lf["band"] = pd.cut(lf.built_m2, [0, 60, 90, 130, 200, 10 ** 9],
                        labels=["<60", "60-90", "90-130", "130-200", "200+"])
    lf["ptype"] = lf.property_type.map(_type_label)
    g = lf.groupby(["codi_barri", "ptype", "band"], observed=True).price_per_m2
    lf["peer_med"] = g.transform("median")
    lf["peer_p25"] = g.transform(lambda x: x.quantile(0.25))
    lf["peer_n"] = g.transform("size")
    lf["barri_dom"] = lf.groupby("codi_barri").days_on_market.transform("median")

    absorb = {r["codi_barri"]: r["months"] for r in absorption_by_barri()}
    intent = {r["postcode"]: r["ratio"] for r in intent_by_postcode()}
    lf["months"] = lf.codi_barri.astype(int).map(absorb)
    lf["intent_ratio"] = lf.postcode.map(intent)
    return lf


@functools.lru_cache(maxsize=1)
def _tenancy_factor_cached(key):
    return key


def _tenancy_factor(ok):
    """Median tenanted/vacant price ratio across peer groups that hold BOTH classes.

    Only groups with both can answer the question, because anything else compares a
    tenanted flat in one barri to a vacant one somewhere else and calls the difference
    tenancy. Returns 1.0 (no adjustment) when too few groups qualify to be worth trusting.
    """
    d = ok.assign(_ten=ok.is_rented_with_tenants.fillna(False).astype(bool))
    g = d.groupby(["codi_barri", "ptype", "band", "_ten"], observed=True).price_per_m2.median()
    try:
        w = g.unstack().dropna()
    except Exception:
        return 1.0
    if True not in w.columns or False not in w.columns or len(w) < 20:
        return 1.0
    return float((w[True] / w[False]).median())


def investment_scores():
    """{property_key: {score, discount, pressure, liquidity, competition, ...}}"""
    lf = _investment_frame()
    ok = lf[(lf.peer_n >= 8) & lf.peer_med.notna()].copy()
    if not len(ok):
        return {}

    # TENANCY-ADJUSTED EXPECTATION. Measured before this fix, tenanted stock showed a median
    # 12.3% "discount" against its peers while vacant showed -0.4%, and 15.1% of tenanted
    # listings scored good against 10.6% of vacant. The score was rewarding tenanted stock
    # for being tenanted: the peer group mixes both, and tenanted trades about a third below
    # vacant citywide, so the tenant's discount was reading as value. For a client who buys
    # tenanted assets that is the worst possible error, because it flags the whole class as
    # cheap. A tenanted listing is now measured against what TENANTED stock costs.
    # The factor is measured WITHIN peer groups, not citywide. The citywide gap is 31.9%,
    # and applying that inside a peer group over-corrected hard: tenanted median swung from
    # +12.3% to -28.9% and the good rate collapsed to 2.1%. Most of the citywide gap is
    # composition — tenanted stock sits in cheaper barris and different types — so only the
    # part that survives holding barri, type and size constant belongs in the adjustment.
    # Across the 153 peer groups holding both classes the ratio is 0.84, a 16% discount.
    _factor = float(min(max(_tenancy_factor(ok), 0.6), 1.0))
    _is_ten = ok.is_rented_with_tenants.fillna(False).astype(bool)
    ok["expected_ppm2"] = ok.peer_med * _is_ten.map({True: _factor, False: 1.0})

    # Value: how far BELOW its true peers, so a positive number is always the good direction.
    # It is never rendered as a bare signed percentage. "+40% vs peers" reads to most people
    # as 40% MORE expensive, which is the opposite of what it meant, and the tile said it in
    # green. Every surface now says "below peers" or "above peers" in words and picks the
    # word from the sign, so there is nothing left to misread.
    ok["disc_pct"] = (1 - ok.price_per_m2 / ok.expected_ppm2) * 100
    disc = ok.disc_pct.clip(-40, 40)
    s_disc = (disc + 40) / 80

    # Seller pressure: a seller who has ALREADY MOVED on price, plus time on market — but the
    # time term stops paying at 2x the barri's median. It used to run to 3x, which meant the
    # score kept rewarding a listing the longer the market refused it, so the highest-scoring
    # stock was systematically the stock the verdict flags as "check why". Beyond ordinary
    # staleness, more days is not more opportunity; it is the same opportunity with more risk,
    # and that belongs in the verdict, not in the ranking.
    cuts = (ok.price_cut_count.fillna(0) > 0).astype(float)
    dom_ratio = (ok.days_on_market / ok.barri_dom.replace(0, pd.NA)).fillna(1).clip(0, 2)
    s_press = (0.6 * cuts + 0.4 * (dom_ratio / 2)).clip(0, 1)

    # exit: fewer months of inventory is easier to sell out of. 12+ months scores zero.
    s_liq = (1 - (ok.months.fillna(ok.months.median()) / 12)).clip(0, 1)

    # forward competition: 3+ filings per live listing scores zero
    s_comp = (1 - (ok.intent_ratio.fillna(ok.intent_ratio.median()) / 3)).clip(0, 1)

    ok["score"] = ((_W["discount"] * s_disc + _W["pressure"] * s_press +
                    _W["liquidity"] * s_liq + _W["competition"] * s_comp) * 100).round(1)

    hi, lo = ok.score.quantile(_SCORE_Q[0]), ok.score.quantile(_SCORE_Q[1])

    def score_band(v):
        return "good" if v >= hi else ("bad" if v <= lo else "mid")

    out = {}
    for r, sd, sp, sl, sc in zip(ok.itertuples(), s_disc, s_press, s_liq, s_comp):
        dom = int(r.days_on_market) if pd.notna(r.days_on_market) else None
        bdom = int(r.barri_dom) if pd.notna(r.barri_dom) else None
        dom_x = (dom / bdom) if (dom is not None and bdom) else None
        months = float(r.months) if pd.notna(r.months) else None
        out[r.property_key] = dict(
            score=float(r.score), disc_pct=round(float(r.disc_pct), 1),
            disc_abs=abs(round(float(r.disc_pct))),
            disc_dir=("below" if r.disc_pct >= 0 else "above"),
            peer_med=int(r.peer_med), peer_n=int(r.peer_n),
            months=months,
            intent_ratio=float(r.intent_ratio) if pd.notna(r.intent_ratio) else None,
            cuts=int(r.price_cut_count) if pd.notna(r.price_cut_count) else 0,
            dom=dom, barri_dom=bdom,
            dom_x=round(dom_x, 1) if dom_x else None,
            # ONE comparable value per property in the whole app. It used to be recomputed on the
            # property page from a slightly different peer set (+/-25% size rather than the
            # size band), which is exactly the divergence that produced two listing counts
            # and two transaction totals earlier in this build.
            anchor_ppm2=int((r.peer_p25 if (r.months is not None and pd.notna(r.months)
                                            and r.months > 6) else r.peer_med)
                            * (_factor if bool(r.is_rented_with_tenants) else 1.0)),
            anchor_basis=(("cheapest quarter of peers"
                           if (r.months is not None and pd.notna(r.months) and r.months > 6)
                           else "peer median")
                          + (", adjusted for tenanted stock" if bool(r.is_rented_with_tenants) else "")),
            tenancy_adjusted=bool(r.is_rented_with_tenants),
            # multiply the ROUNDED anchor, because that is the number the page prints beside
            # it: "83 m2 x EUR 6,310/m2" has to equal it, or the reader can catch the
            # app out with a pocket calculator
            reserve=int(round(int((r.peer_p25 if (r.months is not None and pd.notna(r.months)
                                                  and r.months > 6) else r.peer_med)
                                  * (_factor if bool(r.is_rented_with_tenants) else 1.0))
                              * r.built_m2)),
            m2=int(r.built_m2), ask=int(r.current_price) if pd.notna(r.current_price) else None,
            slow=bool(r.months is not None and pd.notna(r.months) and r.months > 6),
            b_score=score_band(float(r.score)),
            b_disc=_band("discount", float(r.disc_pct)),
            b_months=_band("months", months, lower_is_better=True),
            b_dom=_band("dom_x", dom_x, lower_is_better=True),
            parts=dict(discount=round(float(sd), 3), pressure=round(float(sp), 3),
                       liquidity=round(float(sl), 3), competition=round(float(sc), 3)))
    for k, v in out.items():                       # verdict needs the assembled record
        vd = verdict(v)
        v["v_band"], v["v_label"], v["v_why"] = vd if vd else (None, None, None)
    return out


def competition_set(pk, size_tol=0.25):
    """The listings this one is actually losing to, and where it sits among them.

    A buyer with a budget and a barri in mind sees a shortlist, not the city, so the rival
    set is same barri, same building type, and within +/-25% floor area. Rank inside that
    set is the one lever an agent controls; the barri's absorption rate is the weather.
    """
    cols = ("property_key", "codi_barri", "nom_barri", "property_type", "price_per_m2",
            "built_m2", "current_price", "days_on_market", "price_cut_count", "street",
            "street_number", "image_count", "source_listing_ids")
    lf = _scope(_t("listings_fact", cols))
    me = lf[lf.property_key == pk]
    if not len(me):
        return None
    r = me.iloc[0]
    if pd.isna(r.codi_barri) or pd.isna(r.built_m2):
        return None

    lo, hi = float(r.built_m2) * (1 - size_tol), float(r.built_m2) * (1 + size_tol)
    rivals = lf[(lf.codi_barri == r.codi_barri) &
                (lf.property_type == r.property_type) &
                (lf.built_m2.between(lo, hi)) &
                (lf.property_key != pk)]
    n = len(rivals)
    absorb = next((a for a in absorption_by_barri()
                   if a["codi_barri"] == int(r.codi_barri)), None)
    if not n:
        return dict(pk=pk, n_rivals=0, barri=r.nom_barri, type=_type_label(r.property_type),
                    size_lo=int(lo), size_hi=int(hi), months=absorb["months"] if absorb else None,
                    ppm2=int(r.price_per_m2), cheaper=0, rank=1, pct=0,
                    rival_median=None, rival_cut_share=None, dom=None, rival_dom=None)

    cheaper = int((rivals.price_per_m2 < r.price_per_m2).sum())
    return dict(
        pk=pk, n_rivals=n, barri=r.nom_barri, type=_type_label(r.property_type),
        size_lo=int(lo), size_hi=int(hi),
        months=absorb["months"] if absorb else None,
        ppm2=int(r.price_per_m2),
        rival_median=int(rivals.price_per_m2.median()),
        # same convention as the grid: positive means BELOW the comparison, i.e. cheaper.
        # These two screens used opposite signs for the same idea until this was unified.
        vs_rivals=round((1 - r.price_per_m2 / rivals.price_per_m2.median()) * 100, 1),
        vs_abs=abs(round((1 - r.price_per_m2 / rivals.price_per_m2.median()) * 100)),
        vs_dir=("below" if r.price_per_m2 <= rivals.price_per_m2.median() else "above"),
        cheaper=cheaper, rank=cheaper + 1, pct=round(cheaper / n * 100),
        rival_cut_share=round((rivals.price_cut_count.fillna(0) > 0).mean() * 100),
        dom=int(r.days_on_market) if pd.notna(r.days_on_market) else None,
        rival_dom=int(rivals.days_on_market.median()) if rivals.days_on_market.notna().any() else None,
        undercut_to=int(rivals.price_per_m2.quantile(0.25)),
        undercut_price=int(rivals.price_per_m2.quantile(0.25) * float(r.built_m2)))


"""The decision, not the score.

An investor never decides "77 out of 100". They pass, they view, or they offer a number.
This is private treaty, not auction: there is no reserve, no bidding and no auctioneer, so
the number is what comparable stock supports and an offer is made against it.
So this terminates in one of those three with a comparable value attached, and every step has
to earn its place by changing that number.

  1 comparable value   the tightest grain that still has evidence
  2 locate the ask     effect size in euros and percentile, not a p-value
  3 EXPLAIN THE GAP    mispricing or unobserved quality: opposite actions, and the step
                       nothing else in this app performs
  4 exit test          discount required rises with months of inventory
  5 reserve price      the number you would actually bid
  6 diligence          questions generated from what we cannot see

What it cannot produce, and says so: yield (rent is unsourced and portal asking rents are
legally invalid here), any return or IRR (no closing prices), and condition (the largest
unobserved variable in price). Relative value and a reserve, never a return.
"""
_DILIGENCE_ALWAYS = [
    "Condition and any works needed: the model cannot see inside.",
    "Floor, lift, orientation and light: none of these are published and all move price.",
    "Charges, arrears and the community's state: invisible to every portal.",
]


def market_notes():
    """What the city-level panels imply for someone deciding where to work.

    Market is the only page whose reader is not looking at one asset, so the readings are
    about WHERE, not WHAT. Each states the number and the consequence, and each is written
    so it stays true when the underlying figures move, because they move daily.
    """
    n = {}
    try:
        a = absorption_city()
        fast, slow = a["fastest"][0], a["slowest"][-1]
        n["absorption"] = (
            f"The city carries {a['months']} months of inventory: "
            + ("a buyer's market, so time is on your side and a slow bid costs little."
               if a["months"] > 6 else
               "close to balanced, so stock that is genuinely priced does move.")
            + f" The spread is what matters though — {fast['barri']} clears in "
              f"{fast['months']:.1f} months against {slow['barri']} at {slow['months']:.0f}. "
              f"Buying into the second is buying an exit problem, whatever the discount says.")
    except Exception:
        pass

    try:
        L = listing_leads()
        top = L[0]
        # the pairing is the point: prospects are worth less where stock does not move
        best_both = next((r for r in L if r["months"] and r["months"] <= 4), None)
        n["leads"] = (
            f"{top['barri']} has the most prospects per rival listing ({top['per_listing']}), "
            f"from {top['expiring']} cèdules expiring and {top['in_process']} in process against "
            f"{top['listed']} listings already competing."
            + (f" Read it with inventory: {best_both['barri']} pairs {best_both['per_listing']} "
               f"prospects with a {best_both['months']:.1f}-month exit, which is the combination "
               f"worth farming — a barri rich in prospects but slow to clear wins you a mandate "
               f"you then cannot sell." if best_both else ""))
    except Exception:
        pass

    try:
        p = demand_pipeline()
        c = cedula_pipeline()
        n["demand"] = (
            f"{p['sale90']:,} sale-intent filings in the last 90 days, "
            f"{p['sale_delta']:+.1f}% against the prior 90, against {p['listed']:,} listings on "
            f"the market — {p['ratio']} forming per live listing. "
            + ("Supply is building faster than it has surfaced, which favours a patient buyer."
               if p["ratio"] and p["ratio"] > 0.5 else
               "Little new supply is forming relative to what is already listed.")
            + f" The cèdula register adds {c['expiring_12m']:,} grants expiring within twelve "
              f"months: owners who must renew before they can legally sell.")
    except Exception:
        pass
    return n


def acm_notes(postcode="08002"):
    """What each ACM chart implies for someone deciding at this postcode.

    The captions already explain the method — why the interval is a cluster bootstrap, why
    a street needs 5 distinct locations. What was missing is the reading. At postcode grain
    the useful reading is not "what is it worth" (the KPI answers that) but HOW MUCH THE
    EVIDENCE CAN BEAR: a wide interval is a negotiating fact, not a footnote, because it
    says the market itself has not settled on a price here.
    """
    ch = acm_charts(postcode)
    v = acm_valuation(postcode)
    if not ch or not v:
        return None
    n = {}

    vals = ch["dist"]["values"]
    if vals:
        s = pd.Series(vals)
        p25, p75 = int(s.quantile(.25)), int(s.quantile(.75))
        spread = (p75 / p25 - 1) * 100
        n["dist"] = (
            f"Half the stock here asks between €{p25:,} and €{p75:,}/m², a spread of "
            f"{spread:.0f}%. The valuation uses that middle 50%, so the wider this band the "
            f"less any single asking price tells you — and the more room there is to argue.")

    ci = ch.get("type_ci") or []
    if ci:
        widest = max(ci, key=lambda r: r["width_pct"])
        tightest = min(ci, key=lambda r: r["width_pct"])
        n["type"] = (
            f"{tightest['label']} is the best-evidenced type here (±{tightest['width_pct']:.0f}% "
            f"across {tightest['blocks']} locations), {widest['label']} the weakest "
            f"(±{widest['width_pct']:.0f}%). Treat a {widest['label']} quote as a starting "
            f"point, not a benchmark.")
        thin = ch.get("type_thin") or []
        if thin:
            n["type"] += (f" {len(thin)} more type{'s' if len(thin) > 1 else ''} had listings "
                          f"but too few independent locations to quote.")

    sci = ch.get("street_ci") or []
    if sci:
        best = min(sci, key=lambda r: r["width_pct"])
        n["street"] = (
            f"{len(sci)} street{'s' if len(sci) != 1 else ''} clear the evidence floor here. "
            f"{best['label']} is the firmest at €{best['median']:,}/m² (±{best['width_pct']:.0f}%). "
            f"Street medians move a lot on little evidence, which is why most are not drawn.")
    elif ch.get("street_thin"):
        n["street"] = (f"No street here clears the floor: {len(ch['street_thin'])} had listings "
                       f"but not enough distinct locations. Street-level pricing at this "
                       f"postcode is not yet evidence, it is anecdote.")

    t = ch.get("tenancy") or {}
    if t.get("discount_pct") and t.get("city_tenanted"):
        n["tenancy"] = (
            f"Tenanted stock asks {abs(t['discount_pct'])}% less citywide and sits "
            f"{abs(t['dom_gap'])} days longer. That gap is the price of the tenant: the "
            f"contract, its date and whether it falls under the cap decide whether the "
            f"discount is compensation or a bargain.")
    return n


def chart_notes(pk):
    """One line per chart saying what it means FOR THIS PROPERTY.

    The existing captions explain method — why the interval is drawn the way it is — and
    they stay, because they are why the chart can be trusted. What was missing is the "so
    what": four charts each answering a different question about this asset, in a sentence
    carrying the number. Deliberately factual ("it asks X% above its band") rather than
    verdict-flavoured ("this is overpriced"), because the single verdict lives at the top of
    the page and repeating it four times is nagging, not analysis.

    The distribution note carries the one genuine statistical addition: whether the ask sits
    outside the range holding 95% of comparable stock. That is a prediction-interval question
    about ONE observation, which is the question an investor is asking, and it is what a
    group-means test like ANOVA cannot answer.
    """
    c = property_charts(pk)
    p = property_detail(pk)
    if not c or not p:
        return None
    own = float(p["ppm2"])
    notes = {}

    # 1 · against its market
    bench = {k.split(" (")[0]: v for k, v in c["bench"]}
    pc_med = next((v for k, v in c["bench"] if k.startswith(c["postcode"])), None)
    city = next((v for k, v in c["bench"] if k.startswith("Barcelona")), None)
    if pc_med and city:
        notes["bench"] = (
            f"At €{own:,.0f}/m² this asks {abs(own/pc_med-1)*100:.0f}% "
            f"{'above' if own > pc_med else 'below'} its postcode and "
            f"{abs(own/city-1)*100:.0f}% {'above' if own > city else 'below'} the city. "
            + ("Nothing at this postcode supports the price."
               if own > pc_med * 1.15 else
               "It sits within reach of what this postcode already trades at."))

    # 2 · by building type
    if c["by_type"]:
        ranked = sorted(c["by_type"], key=lambda r: -r[1])
        mine = next((r for r in ranked if r[0] == c["my_type"]), None)
        if mine:
            pos = ranked.index(mine) + 1
            notes["type"] = (
                f"{c['my_type']} is the {_ordinal(pos)} of {len(ranked)} types priced here "
                f"(median €{mine[1]:,}/m² across {mine[2]} listings). This ask is "
                f"{abs(own/mine[1]-1)*100:.0f}% {'above' if own > mine[1] else 'below'} "
                f"its own type.")

    # 3 · by size band — the like-for-like comparison
    band = next(((k, v, n) for k, v, n, m in c["by_size"] if m), None)
    if band:
        k, v, n = band
        target = int(v * p["surface"])
        notes["size"] = (
            f"Its own band is {k} (median €{v:,}/m² across {n}), where this ask is "
            f"{abs(own/v-1)*100:.0f}% {'above' if own > v else 'below'}. "
            f"Matching the band means about €{target:,}. "
            f"€/m² falls as floor area rises, so this is the honest comparison.")

    # 4 · distribution — percentile AND whether it is outside the normal range
    vals = c["dist"]["values"]
    if len(vals) >= 20:
        s = pd.Series(vals)
        lo, hi = float(s.quantile(0.025)), float(s.quantile(0.975))
        outside = own > hi or own < lo
        notes["dist"] = (
            f"It prices above {c['pct_rank']}% of the {c['n_here']} listings here. "
            + (f"That is OUTSIDE the range holding 95% of comparable stock "
               f"(€{lo:,.0f}–€{hi:,.0f}/m²), so it is not simply at the top of the market, "
               f"it is away from it."
               if outside else
               f"That is inside the range holding 95% of comparable stock "
               f"(€{lo:,.0f}–€{hi:,.0f}/m²) — but a postcode mixes every type and size, so that "
               f"range is wide by construction. The tighter test is the peer set above."))
        notes["outside_95"] = outside
    return notes


_ORD = {1: "dearest", 2: "second dearest", 3: "third dearest", 4: "fourth dearest",
        5: "fifth dearest", 6: "sixth dearest"}


def _ordinal(n):
    return _ORD.get(n, f"{n}th dearest")


# A discount is only value if the thing being discounted is the same thing as its peers.
# These three states mean it is not: bare ownership leaves a lifetime usufruct with someone
# else, an occupied flat cannot be entered, and auction stock is bought under a procedure
# with its own risks. None of them is a cheap flat; each is a different instrument that
# happens to be advertised beside flats.
#
# Measured against the peer comparison, the pattern is monotone and impossible to dismiss:
# 3.2% of stock asking ABOVE its peers carries one of these signals, rising through 12.4% at
# 10-30% below, 23.0% at 30-50%, 31.5% at 50-70% and 38.1% past 70% below. Flagged stock
# shows a median 16.9% "discount" against its peers where clean stock shows -1.5%.
#
# Recall is partial and the floor has to be stated: only a third of the deepest discounts
# carry a detectable phrase, because a listing is not obliged to say any of this in its
# title or description. So a clear flag is evidence and a missing flag is not a clearance.
_ENCUMBRANCE = (
    ("bare ownership", r"nuda\s*propiedad|nua\s*propietat|usufruct",
     "Bare ownership: the buyer takes title but someone else keeps the right to live there "
     "for life. Not comparable to the vacant stock beside it at any price."),
    ("occupied", r"\bokupa|ocupada?\s|ocupat|sin posesi|no se puede visitar",
     "Advertised as occupied or not viewable. Recovering possession in Catalonia is a court "
     "matter measured in years, and the discount is the price of that fight."),
    ("auction or bank-owned", r"subasta|embargo|adjudicaci|entidad financiera|procedimiento judicial",
     "Auction, foreclosure or bank-held stock. Bought under a procedure with its own deposit, "
     "timetable and title risk, so the asking figure is not a private-treaty price."),
)


_ENC_BANDS = ((0, 10), (10, 20), (20, 30), (30, 40), (40, 50), (50, 10 ** 6))
_enc_cache = {}


def _enc_mask(lf):
    """Vectorised form of the same test encumbrance() applies to one listing."""
    blob = (lf.title.fillna("") + " " + lf.description.fillna("")).str.lower()
    m = lf.is_auctioned.fillna(False).astype(bool)
    for _kind, rx, _why in _ENCUMBRANCE:
        m = m | blob.str.contains(rx, regex=True, na=False)
    return m


def encumbrance_rates():
    """How often a stated encumbrance turns up, by how far below peers the ask sits.

    This is the number that makes a deep discount readable. The rate climbs monotonically
    and without an inflection — 5.7% within 10% of peers, 11.0%, 14.4%, then 21.6%, 27.6%
    and 32.4% past half — against 3.2% for stock asking ABOVE its peers. There is no depth
    at which a discount stops being more likely to be a defect than a bargain.

    Recall is the reason this is quoted as a rate rather than used as a filter. A listing is
    not obliged to say it is occupied, so most encumbered stock carries no phrase at all and
    the measured rate is a floor on the true one.
    """
    hit = _enc_cache.get("rates")
    if hit and time.time() - hit[0] < _TABLE_TTL:
        return hit[1]
    try:
        lf = _t("listings_fact", ("property_key", "title", "description", "is_auctioned"))
        flagged = set(lf[_enc_mask(lf)].property_key)
        disc = {k: v["disc_pct"] for k, v in investment_scores().items()}
    except Exception:
        return None
    d = pd.DataFrame([dict(disc=v, enc=k in flagged) for k, v in disc.items()])
    if d.empty:
        return None
    above = d[d.disc < 0]
    out = dict(base=round(float(above.enc.mean() * 100), 1) if len(above) else None, bands=[])
    for lo, hi in _ENC_BANDS:
        g = d[(d.disc >= lo) & (d.disc < hi)]
        if len(g) >= 20:
            out["bands"].append(dict(lo=lo, hi=hi, n=int(len(g)),
                                     pct=round(float(g.enc.mean() * 100), 1)))
    _enc_cache["rates"] = (time.time(), out)
    return out


def encumbrance(pk):
    """Signals that this is not the same asset as the peers it is being compared to."""
    p = property_detail(pk)
    if not p:
        return None
    try:
        lf = _t("listings_fact", ("property_key", "title", "description", "is_auctioned"))
        r = lf[lf.property_key == pk]
        if r.empty:
            return None
        r = r.iloc[0]
    except Exception:
        return None
    blob = f"{r.title or ''} {r.description or ''}".lower()
    for kind, rx, why in _ENCUMBRANCE:
        if re.search(rx, blob):
            return dict(kind=kind, why=why)
    if bool(r.is_auctioned):
        return dict(kind="auction or bank-owned", why=_ENCUMBRANCE[2][2])
    return None


def price_explanation(pk):
    """Step 3. Why is this price away from its peers, and which way does the answer point?

    The two hypotheses are NOT symmetric, and writing them as if they were is how this panel
    ended up telling a reader that a listing 68% BELOW its peers might be explained by
    "seller optimism" and "no urgency". Those are reasons a price is too HIGH. Below peers
    the same two hypotheses read the other way round, and so does most of the evidence: a
    seller who keeps cutting is moving toward you when the ask is high and is being refused
    by the market when the ask is already low.

    Cheap stock also gets a third explanation the expensive side does not need. A discount
    is only value if the asset is the same as its peers, and often it is not.
    """
    comp = competition_set(pk)
    inv = investment_scores().get(pk)
    p = property_detail(pk)
    if not comp or not p or comp["n_rivals"] < 5:
        return None
    dearer = comp["vs_dir"] == "above"
    dom_x = (comp["dom"] / comp["rival_dom"]) if (comp["dom"] and comp["rival_dom"]) else None
    cuts = (inv or {}).get("cuts", 0)
    enc = encumbrance(pk)

    if dearer:
        h1 = ("Mispriced", "seller optimism, thin marketing, no urgency to sell — "
                           "an opportunity only if they can be moved")
        h2 = ("Unobserved quality", "genuinely better than its peers — correctly priced, "
                                    "nothing to win")
    else:
        h1 = ("Priced to move", "a motivated seller, an agent who mispriced it, or stock "
                                "nobody has found yet — value you can actually take")
        h2 = ("Unobserved defect", "genuinely worse than its peers — correctly priced, and "
                                   "the discount is the compensation")

    for_h1, for_h2 = [], []
    # Time on market flips meaning with direction. Sitting is the market refusing the price;
    # when the price is already low, that refusal is evidence about the asset, not the ask.
    if dom_x and dom_x >= 2:
        if dearer:
            for_h1.append(f"listed {comp['dom']} days against a rival median of "
                          f"{comp['rival_dom']} ({dom_x:.1f}x): the market has already "
                          f"answered at this price")
        else:
            for_h2.append(f"cheaper than its peers and still listed {comp['dom']} days against "
                          f"a rival median of {comp['rival_dom']} ({dom_x:.1f}x): buyers are "
                          f"seeing something the price already accounts for")
    elif dom_x and dom_x <= 0.6:
        for_h2.append(f"only {comp['dom']} days on market against a rival median of "
                      f"{comp['rival_dom']}: too early to read anything into the price")
    if dearer and not cuts and dom_x and dom_x >= 2:
        for_h1.append("no price cut yet despite the time elapsed: the seller has not listened")
    if cuts:
        if dearer:
            for_h1.append(f"{cuts} price cut{'s' if cuts > 1 else ''} already taken: "
                          f"the seller moves")
        else:
            for_h2.append(f"{cuts} price cut{'s' if cuts > 1 else ''} taken and it is still "
                          f"below its peers: every cut so far has failed to find a buyer")
    # Thin marketing points the same way in both directions: an untested price, or stock
    # nobody has found. This one does not flip.
    if p["n_sources"] == 1:
        for_h1.append("carried by a single portal: thin marketing, not a premium campaign")
    elif p["n_sources"] >= 3:
        for_h2.append(f"carried by {p['n_sources']} portals: fully marketed, so the price has "
                      f"been tested widely")
    if not p.get("n_photos"):
        if dearer:
            for_h1.append("no photography captured: poorly presented stock often prices badly")
        else:
            for_h2.append("no photography captured: cheap stock with nothing shown is usually "
                          "cheap for a reason the listing is not volunteering")
    if p.get("energy"):
        for_h2.append(f"energy rating {p['energy']} is published, which is what a prepared "
                      f"seller does")
    if comp["n_rivals"] < 12:
        for_h2.append(f"only {comp['n_rivals']} true rivals, so the comparable median is itself "
                      f"thin evidence")

    # The size of the discount is itself evidence, and past a point it is the strongest piece
    # on the page. A detector that reads listing text finds an encumbrance in a third of the
    # deepest discounts; it cannot find the ones nobody wrote down, and those do not stop
    # existing. So the base rate is quoted for this listing's own depth rather than a flag
    # being invented or, worse, a clean read being taken as a clearance.
    deep = None
    if not dearer and not enc and comp["vs_abs"] >= 30:
        rates = encumbrance_rates()
        if rates and rates.get("base"):
            band = next((b for b in rates["bands"]
                         if b["lo"] <= comp["vs_abs"] < b["hi"]), None)
            if band and band["pct"] >= rates["base"] * 2:
                deep = (f"the discount itself: at {comp['vs_abs']}% below peers, {band['pct']}% of "
                        f"listings say outright that they are occupied, sold as bare ownership or "
                        f"going through auction, against {rates['base']}% of stock asking ABOVE "
                        f"its peers. Nothing in this listing says so, and most that carry one "
                        f"never do")
                for_h2.append(deep)

    lean = ("quality" if (enc and not dearer) or deep else
            "mispriced" if len(for_h1) > len(for_h2) else
            "quality" if len(for_h2) > len(for_h1) else "unclear")
    return dict(dearer=dearer, lean=lean, for_h1=for_h1, for_h2=for_h2,
                h1_title=h1[0], h1_sub=h1[1], h2_title=h2[0], h2_sub=h2[1],
                enc=enc, deep=deep, pct=comp["vs_abs"], direction=comp["vs_dir"])


# --------------------------------------------------------------- observed concession
# The archival panel is the only place in this model that records what a seller DID rather
# than what they asked. 605 captures of idealista search pages across 115 days between 2015
# and 2024, in which the same unit is seen again: 2,355 sale units, 4.2 sightings each.
# Everything else here, on every page, is a cross-section — one row, one moment — and a
# cross-section cannot tell you whether a price is a position or a starting point.
#
# The naive read of this table is wrong, and spelling out why is the reason the estimate is
# binned by exposure rather than reported as one number. Across all repeat-seen units only
# 9.6% ever changed price, which says sellers hold firm. They do not. The median unit is
# watched for three days, and nobody cuts in three days. Condition on how long the unit was
# actually under observation and the rate inverts: 0.2% under a week, 47.5% at one to three
# months, 56.2% past a year, and the cut deepens from 5.7% to 10.1% as it goes.
#
# Every rate here is a LOWER BOUND, and the UI must never drop the word. The observation
# window is a sample of a listing's life, not the whole life, so a unit that held its price
# while we happened to be watching may have cut the week before or the week after. What can
# be said is "at least this many, by at least this much".
#
# The dense era is 2019 to 2021. That market is not this market, so this is a prior about
# how sellers behave, not a forecast of what this seller will do.
_CUT_BANDS = ((0, 7, "under a week"), (7, 30, "one to four weeks"),
              (30, 90, "one to three months"), (90, 365, "three to twelve months"),
              (365, 10 ** 6, "over a year"))
_CUT_MIN_N = 30                 # a band with less than this states nothing
_CUT_MIN_EVENTS = 5             # ...and neither does one with too few actual cuts
_cut_cache = {}


def cut_curve():
    """Share of sellers who cut, and by how much, by days of market exposure.

    Returns one row per exposure band. `usable` marks the bands with enough behind them
    to put in front of a reader; the thin ones are still returned so the curve can be
    drawn honestly rather than silently truncated at the interesting end.
    """
    hit = _cut_cache.get("curve")
    if hit and time.time() - hit[0] < _TABLE_TTL:
        return hit[1]
    try:
        o = _t("listing_observation", ("observed_at", "crawl_run_id", "source_listing_id",
                                       "price", "transaction_type"))
    except Exception:
        return []
    a = o[o.crawl_run_id.astype(str).str.startswith("archive:") &
          (o.transaction_type == "sale")].dropna(subset=["price"])
    if a.empty:
        return []
    a = a.assign(ts=pd.to_datetime(a.observed_at.astype(str).str.slice(0, 19), errors="coerce"))
    a = a.dropna(subset=["ts"]).sort_values("ts")
    g = a.groupby("source_listing_id").agg(first=("price", "first"), last=("price", "last"),
                                           lo=("price", "min"), hi=("price", "max"),
                                           t0=("ts", "min"), t1=("ts", "max"), n=("price", "size"))
    g = g[g.n > 1].copy()
    g["span"] = (g.t1 - g.t0).dt.days
    # measured on the NET move from first ask to last, not on any dip in between: what a
    # buyer negotiates against is where the price ended up, not the deepest it ever flickered
    g["chg"] = (g["last"] / g["first"] - 1) * 100

    out = []
    for lo, hi, label in _CUT_BANDS:
        b = g[(g.span >= lo) & (g.span < hi)]
        if len(b) < 5:
            continue
        cuts = b[b.chg < -0.5]
        depths = sorted((-cuts.chg).round(1).tolist())
        out.append(dict(
            lo=lo, hi=hi, label=label, n=int(len(b)), n_cuts=int(len(cuts)),
            p_cut=round(len(cuts) / len(b) * 100, 1),
            med_cut=round(float(-cuts.chg.median()), 1) if len(cuts) else None,
            depths=depths,
            usable=bool(len(b) >= _CUT_MIN_N and len(cuts) >= _CUT_MIN_EVENTS)))
    _cut_cache["curve"] = (time.time(), out)
    return out


def concession(dom, ask=None, target=None):
    """What a seller with this much exposure historically conceded, and whether a target
    price is inside that.

    The second half is the part that changes a decision. A reserve is a number until you
    know how many sellers ever moved that far; then it is a probability. `share` is the
    share of observed cuts in this band that went at least as deep as the target requires.
    """
    bands = cut_curve()
    if dom is None or not bands:
        return None
    b = next((x for x in bands if x["lo"] <= dom < x["hi"]), None)
    if not b:
        return None
    if not b["usable"]:
        # named rather than hidden: "nobody has watched stock this new for long enough"
        # is a different statement from "sellers this new do not move"
        return dict(band=b, thin=True)
    out = dict(band=b, thin=False, p_cut=b["p_cut"], med_cut=b["med_cut"],
               n=b["n"], n_cuts=b["n_cuts"], label=b["label"])
    if ask and b["med_cut"]:
        out["implied"] = int(round(ask * (1 - b["med_cut"] / 100)))
    if ask and target and b["depths"]:
        need = round((1 - target / ask) * 100, 1)
        out["need_pct"] = need
        if need <= 0:
            out["reach"] = "already inside the ask"
            out["share"] = 100
            out["read"] = ("The comparable value sits above the ask, so this price needs no "
                           "concession to be justified against its peers.")
        else:
            share = sum(1 for d in b["depths"] if d >= need) / len(b["depths"])
            out["share"] = int(round(share * 100))
            out["reach"] = ("inside the usual concession" if share >= 0.5 else
                            "deeper than most sellers moved" if share >= 0.2 else
                            "deeper than almost anything observed")
            if share >= 0.5:
                out["read"] = (f"Reaching the comparable value needs {need:.0f}% off the ask, "
                               f"and {out['share']}% of observed cuts at this stage went at least "
                               f"that deep. This is an ordinary negotiation, not an exceptional one.")
            elif share >= 0.2:
                out["read"] = (f"Reaching the comparable value needs {need:.0f}% off the ask, "
                               f"deeper than {100 - out['share']}% of what sellers at this stage "
                               f"conceded. It happens, but it is not the way to bet.")
            else:
                out["read"] = (f"Reaching the comparable value needs {need:.0f}% off the ask, and "
                               f"only {out['share']}% of observed cuts at this stage went that deep. "
                               f"Expect the ask to hold above your number unless something about "
                               f"this seller is not in the data.")
    return out


def investment_decision(pk):
    """Steps 4-6: exit test, reserve price, decision, diligence."""
    comp = competition_set(pk)
    inv = investment_scores().get(pk)
    p = property_detail(pk)
    c = property_charts(pk)
    if not comp or not p or not c or comp["n_rivals"] < 5:
        return None
    m2 = p["surface"]
    months = comp["months"]
    band = next(((k, v) for k, v, _n, mine in c["by_size"] if mine), None)

    # The reserve is NOT recomputed here. It comes from investment_scores so the grid, the
    # map and this page can never quote three different numbers for the same property — the
    # failure this codebase already produced twice, with listing counts and with transactions.
    # Anchor: the peer median normally, the cheapest quartile where the exit is slow, because
    # in an illiquid barri you are buying the right to wait and that has to be paid for.
    if not inv or not inv.get("reserve"):
        return None
    slow = inv["slow"]
    anchor_ppm2 = inv["anchor_ppm2"]
    reserve = inv["reserve"]
    gap = reserve - p["price"]
    gap_pct = round(gap / p["price"] * 100, 1)

    if comp["vs_dir"] == "below" and comp["vs_abs"] >= 10 and not slow:
        decision, why = "Offer", (f"already {comp['vs_abs']}% below comparable stock with a "
                                  f"{months:.0f}-month exit")
    elif comp["vs_dir"] == "below" and comp["vs_abs"] >= 10:
        decision, why = "Investigate", (f"{comp['vs_abs']}% below peers, but the barri needs "
                                        f"{months:.0f} months to clear, so the discount is "
                                        f"paying for exit risk")
    elif comp["vs_dir"] == "above" and comp["vs_abs"] >= 15:
        decision, why = "Pass", (f"asks {comp['vs_abs']}% above comparable stock; it would take "
                                 f"a {abs(gap_pct):.0f}% move to reach the level rivals are "
                                 f"already at")
    else:
        decision, why = "Investigate", "priced close to comparable stock, so the answer is in "\
                                       "what the data cannot see"

    # The reserve above is a VALUE number: what this is worth against its peers. The
    # concession is a BEHAVIOUR number from a different source entirely — what sellers with
    # this much exposure actually conceded. Two independent estimates of the same quantity,
    # deliberately not collapsed into one, because their disagreement is the finding: a
    # reserve no observed seller ever reached is a reserve you will not get.
    conc = concession(inv.get("dom"), p["price"], reserve)

    dili = list(_DILIGENCE_ALWAYS)
    # Ranked first when present. If the asset is not the same asset, the comparison that
    # produced the discount is void, and that outranks anything else on the list. Stated as
    # one line to check rather than a panel that explains the concept: the reader buys these
    # for a living. Recall is about a third, so a clear read is never a clearance.
    _enc = encumbrance(pk)
    if _enc and comp["vs_dir"] == "below":
        dili.insert(0, f"Title: this listing reads as {_enc['kind']}. {_enc['why']} Confirm "
                       f"before anything else, because it decides whether the comparable "
                       f"value applies at all.")
    if conc and not conc.get("thin") and conc.get("share") is not None and conc["need_pct"] > 0:
        if conc["share"] < 20:
            dili.insert(0, f"Reserve is {conc['need_pct']:.0f}% below ask, and only "
                           f"{conc['share']}% of observed cuts on stock with this much exposure "
                           f"went that deep. Establish why this seller would, before spending "
                           f"money on the file.")
        elif conc["share"] >= 50:
            dili.append(f"Reserve sits inside the usual concession for stock at this stage "
                        f"({conc['share']}% of observed cuts reached it), so the negotiation is "
                        f"ordinary rather than exceptional.")
    if c["tenanted"]:
        dili.insert(0, "Tenancy: contract date, rent, and whether it is subject to the rent "
                       "cap. Tenanted stock trades about 25% under vacant citywide, and the "
                       "terms are the reason.")
    if slow:
        dili.append(f"Exit: {months:.0f} months of inventory here. Ask what has actually sold "
                    f"in this barri in the last quarter, not what is listed.")
    if comp["rival_cut_share"] >= 35:
        dili.append(f"{comp['rival_cut_share']}% of rivals have already cut, so expect to be "
                    f"negotiating against sellers who are already moving.")

    return dict(decision=decision, why=why, reserve=reserve, ask=p["price"],
                gap=gap, gap_pct=gap_pct, anchor_ppm2=int(anchor_ppm2),
                anchor_basis=inv["anchor_basis"],
                slow=slow, months=months, m2=m2,
                band_ppm2=int(band[1]) if band else None,
                band_label=band[0] if band else None,
                concession=conc,
                diligence=dili)


def listing_context(pk):
    """Everything the analyst needs about ONE listing, as grounded text.

    Deliberately every number the property page draws, plus its postcode valuation and the
    tenanted-stock benchmark, so the answer to 'is this priced fairly' is arithmetic the
    reader can check against the charts above it rather than an opinion.
    """
    p = property_detail(pk)
    c = property_charts(pk)
    if not p or not c:
        return None
    L = [f"THE LISTING (reference {pk}, one physical asset de-duplicated across "
         f"{p['n_sources']} portal listing(s)):",
         f"- {p['property_type']} in {p['barri']}, {p['district']}, postcode {p['postcode']}",
         f"- asking EUR {p['price']:,} for {p['surface']} m2 = EUR {p['ppm2']:,}/m2, "
         f"{p['bedrooms']} bed / {p['bathrooms']} bath",
         f"- {c['dom']} days on market (city median {c['city_dom']}d)" if c["dom"] else "- days on market unknown",
         f"- energy rating {p['energy'] or 'not published'}",
         f"- sold WITH TENANTS in place" if c["tenanted"] else "- vacant possession (no tenant recorded)"]
    m = c["moves"]
    if m["cuts"]:
        L.append(f"- price cut {m['cuts']}x since {m['first_seen']}: EUR {m['first']:,} -> "
                 f"EUR {m['current']:,} ({m['pct']:+.1f}%)")
    else:
        L.append(f"- no price change observed since first seen {m['first_seen']}; the crawl "
                 f"re-runs daily so movement accrues from here")

    L.append(f"\nITS MARKET (postcode {c['postcode']}, {c['n_here']} comparable listings). "
             f"Every gap below is PRE-COMPUTED — quote these, do not divide anything yourself:")
    own = float(p["ppm2"])
    for label, v in c["bench"]:
        if label == "This property":
            L.append(f"- {label}: EUR {v:,}/m2")
        else:
            L.append(f"- {label}: EUR {v:,}/m2 — this ask is {(own / v - 1) * 100:+.0f}% against it "
                     f"(to MATCH it the ask would fall {(v / own - 1) * 100:.0f}%)")
    if c["pct_rank"] is not None:
        L.append(f"- this ask sits above {c['pct_rank']}% of listings at this postcode")
    if c["by_type"]:
        L.append("- by building type: " + "; ".join(f"{k} EUR{v:,}/m2 (n={n})" for k, v, n in c["by_type"]))
    if c["by_size"]:
        L.append("- by size band (EUR/m2 falls as floor area rises, so the band holding this "
                 "property is the like-for-like comparison): "
                 + "; ".join(f"{k} EUR{v:,}/m2 (n={n})" + (" <- THIS PROPERTY" if mine else "")
                             for k, v, n, mine in c["by_size"]))
        mine_band = next(((k, v, n) for k, v, n, m in c["by_size"] if m), None)
        if mine_band:
            bk, band, bn = mine_band
            L.append(f"- LIKE-FOR-LIKE gap: this property's size band is \"{bk}\" (NOT any other "
                     f"band — it is {p['surface']} m2), median EUR {band:,}/m2 across {bn} listings. "
                     f"Against that band this ask is {(own / band - 1) * 100:+.0f}%; matching it "
                     f"means an ask of about EUR {int(band * p['surface']):,}, a "
                     f"{(band / own - 1) * 100:.0f}% move from today. Name the band as \"{bk}\" "
                     f"whenever you quote this figure.")

    try:
        v = acm_valuation(c["postcode"], p["surface"])
        L.append(f"\nACM VALUATION at this postcode for {v['subject_m2']} m2: estimate EUR "
                 f"{v['estimate']:,} (IQR EUR {v['low']:,}-{v['high']:,}), median EUR "
                 f"{v['median_ppm2']:,}/m2, N={v['n_comps']} comps, confidence {v['confidence']} "
                 f"(CoV {v['cov']}%). The ask of EUR {p['price']:,} is "
                 f"{(p['price'] / v['estimate'] - 1) * 100:+.0f}% against that estimate.")
    except Exception:
        pass

    t = acm_charts(c["postcode"])["tenancy"]
    if t.get("discount_pct"):
        # spelled out in one direction only: the model inverted this when it was phrased
        # as a comparison, and told the reader vacant stock was the slower of the two
        L.append(f"\nTENANTED BENCHMARK (citywide, direction matters — read it exactly as "
                 f"written): TENANTED stock is the CHEAPER and SLOWER of the two. It asks EUR "
                 f"{t['city_tenanted']['ppm2']:,}/m2 ({t['discount_pct']}% vs vacant at EUR "
                 f"{t['city_vacant']['ppm2']:,}/m2) and takes {abs(t['dom_gap'])} days LONGER to "
                 f"sell ({t['city_tenanted']['dom']}d vs {t['city_vacant']['dom']}d). VACANT stock "
                 f"is dearer and faster. This property is "
                 f"{'TENANTED' if c['tenanted'] else 'VACANT'}.")
    # THE PAGE'S OWN CONCLUSION, first and marked authoritative. Without this the analyst
    # derived its own bid from the comparables and quoted a number that differed from the
    # reserve printed two inches above it on the same screen. One property, one reserve,
    # whether it is read or spoken.
    dec = investment_decision(pk)
    if dec:
        L.append(
            f"\nTHE DECISION THIS PAGE ALREADY SHOWS — quote these figures, do not derive your "
            f"own: verdict {dec['decision'].upper()} because {dec['why']}. Comparable value EUR "
            f"{dec['reserve']:,}, which is {dec['m2']} m2 x EUR {dec['anchor_ppm2']:,}/m2 taken "
            f"from the {dec['anchor_basis']}. Against an ask of EUR {dec['ask']:,} that is a "
            f"{dec['gap_pct']:+.1f}% move, EUR {abs(dec['gap']):,} "
            f"{'below the ask' if dec['gap'] < 0 else 'above the ask'}. This is a private-treaty "
            f"market: never say bid, reserve or auction. If asked what to offer, the answer is "
            f"the comparable value; if asked whether to buy, the answer is the verdict. Never "
            f"compute a different figure from the comparables below — they are the WORKING, and "
            f"the comparable value is the CONCLUSION.")
        cn = dec.get("concession")
        if cn and not cn.get("thin"):
            # The one source in this model that records what a seller DID. The analyst has to be
            # told it is a separate reading from the comparable value, or it merges the two and
            # reports a single number that is neither.
            L.append(
                f"\nOBSERVED SELLER BEHAVIOUR (a SEPARATE reading from the comparable value above, "
                f"taken from an archive of listings watched repeatedly between 2015 and 2024 — the "
                f"only place in this model that records what a seller DID rather than asked; never "
                f"merge the two into one figure): among units watched {cn['label']}, "
                f"{cn['n_cuts']} of {cn['n']} ({cn['p_cut']}%) cut their asking price, by a median "
                f"of {cn['med_cut']}%. Applied to this ask that median is EUR {cn['implied']:,}."
                + (f" Reaching the comparable value needs {cn['need_pct']:.0f}% off the ask, which "
                   f"{cn['share']}% of observed cuts at this stage reached: {cn['reach']}."
                   if cn.get("share") is not None else "")
                + " Every rate here is a FLOOR, because each listing was watched for part of its "
                  "life and not all of it, so say 'at least' and never state it as the true rate. "
                  "The dense years are 2019 to 2021, so it is a prior about seller behaviour and "
                  "not a forecast about this seller.")

    # who this listing actually loses to, and how fast its barri clears
    comp = competition_set(pk)
    if comp:
        if comp["n_rivals"] < 5:
            L.append(f"\nCOMPETITION: only {comp['n_rivals']} comparable rival(s) in {comp['barri']} "
                     f"({comp['type']}, {comp['size_lo']}-{comp['size_hi']} m2). That is a THIN "
                     f"market: say the sample is too small to rank against rather than quoting a "
                     f"position in it."
                     + (f" The barri carries {comp['months']} months of inventory."
                        if comp["months"] else ""))
        else:
            L.append(
                f"\nCOMPETITION (the shortlist a buyer actually sees: same barri, same type, "
                f"floor area within 25%): {comp['n_rivals']} rivals in {comp['barri']}, "
                f"{comp['type']}, {comp['size_lo']}-{comp['size_hi']} m2. This ask is EUR "
                f"{comp['ppm2']:,}/m2 against a rival median of EUR {comp['rival_median']:,}/m2, "
                f"which is {comp['vs_abs']}% {comp['vs_dir']} them, ranking it {comp['rank']} of "
                f"{comp['n_rivals']+1}, dearer than {comp['pct']}% of the shortlist. "
                + (f"It has been listed {comp['dom']} days against a rival median of "
                   f"{comp['rival_dom']} days. " if comp["dom"] and comp["rival_dom"] else "")
                + f"{comp['rival_cut_share']}% of those rivals have already cut. To enter the "
                  f"cheapest quarter of the shortlist the ask would be about EUR "
                  f"{comp['undercut_price']:,} (EUR {comp['undercut_to']:,}/m2)."
                + (f" The barri clears its stock in {comp['months']} months at the current "
                   f"transaction rate (5-6 is balanced)." if comp["months"] else ""))

    # where else trades like this, for an agent who knows one barri and not another
    try:
        me = _t("listings_fact", ("property_key", "codi_barri"))
        mb = me[me.property_key == pk]
        if len(mb) and pd.notna(mb.iloc[0].codi_barri):
            sim = similar_barris(int(mb.iloc[0].codi_barri), k=4)
            if sim:
                L.append("\nMARKETS THAT TRADE LIKE THIS BARRI (matched on the meaning of written "
                         "market profiles; those profiles are built from transaction VOLUME and "
                         "MOMENTUM, so this is similarity of demand REGIME, not of character, "
                         "price or building stock — quote the numbers, not the resemblance): "
                         + "; ".join(f"{r['barri']} (similarity {r['similarity']}, {r['tx12m']} "
                                     f"transactions, {r['delta']:+.1f}%, {r['months']}mo inventory, "
                                     f"EUR{r['ppm2']:,}/m2)" for r in sim if r["ppm2"]))
    except Exception:
        pass

    # what is coming at this postcode, from filings that legally precede a listing
    try:
        pcrow = next((r for r in intent_by_postcode() if r["postcode"] == c["postcode"]), None)
        if pcrow:
            L.append(f"\nFORWARD SUPPLY AT {c['postcode']} (energy certificates, required by law "
                     f"before a dwelling can be advertised and stating which of sale or rent): "
                     f"{pcrow['sale_intent']} sale-intent and {pcrow['rent_intent']} rent-intent "
                     f"filings in the last 12 months against {pcrow['listed']} listings on the market "
                     f"= {pcrow['ratio']} per listing. Citywide that ratio is "
                     f"{demand_pipeline()['ratio']}. Above it means more competing stock is forming "
                     f"here than has surfaced, which matters to how hard this ask can hold; below it "
                     f"means little new supply is coming. The filing-to-listing lag is NOT measured, "
                     f"so do not state a lead time in days or weeks.")
    except Exception:
        pass

    L.append("\nNOT SOURCED for this property: achievable rent, yield, tenancy terms, and "
             "closing (as opposed to asking) price. Say so if asked rather than estimating.")
    return "\n".join(L)


# ---- map layers ----
# Two grains, drawn differently ON PURPOSE.
#   barri     real published polygons (73), so asking metrics are painted as a choropleth
#   postcode  NO polygons exist for Spanish postcodes here, and the catalog is explicit
#             that asking prices must stay at postcode and never be allocated into barris
#             (el Besos contamination). So postcodes are drawn as proportional circles at
#             the centroid of their own listings, never as painted areas.
MAP_METRICS = {
    "ppm2": ("Median asking €/m²", "€{:,.0f}", "price_per_m2", "median"),
    "price": ("Median asking price", "€{:,.0f}", "current_price", "median"),
    "supply": ("Listings on the market", "{:,.0f}", "property_key", "count"),
    "dom": ("Median days on market", "{:,.0f}d", "days_on_market", "median"),
    "cuts": ("Share with a price cut", "{:.0f}%", "price_cut_count", "cut_share"),
    "size": ("Median size", "{:,.0f} m²", "built_m2", "median"),
    # barri grain: it needs the notarial transaction rate, which resolves at barri
    "absorption": ("Months of inventory", "{:,.1f} mo", None, "absorption"),
    "leads": ("Listing prospects per rival listing", "{:,.2f}", None, "leads"),
    # tourist pressure: a yield driver AND a regulatory risk for tenanted residential,
    # which is exactly the stock the client buys. 10,621 licences, unread until now.
    "hut": ("Tourist licences per 100 listings", "{:,.1f}", None, "hut"),
    "pti": ("Price ÷ local income", "{:,.1f}×", None, "pti"),
    # forward-looking, postcode grain only: the certificates carry a postcode, not a barri,
    # and inventing one by bridging would dress a filing in geography it never had
    "intent_sale": ("Sale intent filed (12m)", "{:,.0f}", None, "intent_sale"),
    "intent_ratio": ("Sale intent per live listing", "{:,.2f}", None, "intent_ratio"),
}
POSTCODE_ONLY = {"intent_sale", "intent_ratio"}
MIN_CELL = 5                                   # below this a median is noise, not a signal


def _agg(df, how, col):
    if how == "count":
        return float(len(df))
    if how == "cut_share":
        return float((df[col].fillna(0) > 0).mean() * 100)
    v = df[col].median()
    return float(v) if pd.notna(v) else None


def map_barri(metric="ppm2", transaction="sale"):
    """Choropleth values keyed by codi_barri, from listings resolved to that barri."""
    _label, _fmt, col, how = MAP_METRICS.get(metric, MAP_METRICS["ppm2"])
    lf = _scope(_t("listings_fact", ("codi_barri", "nom_barri", "transaction_type",
                                     "property_type", "price_per_m2", "current_price",
                                     "days_on_market", "price_cut_count", "built_m2",
                                     "property_key")))
    lf = lf[(lf.transaction_type == transaction) & lf.codi_barri.notna()]
    if how == "absorption":
        return {r["codi_barri"]: dict(value=r["months"], n=r["listings"], name=r["barri"])
                for r in absorption_by_barri()}
    if how == "leads":
        return {r["codi_barri"]: dict(value=r["per_listing"], n=r["listed"], name=r["barri"])
                for r in listing_leads()}
    if how == "hut":
        return {r["codi_barri"]: dict(value=r["per_100"], n=r["licences"], name=r["barri"])
                for r in tourist_pressure()}
    if how == "pti":
        return {r["codi_barri"]: dict(value=r["pti"], n=r["listed"], name=r["barri"])
                for r in affordability()}
    out = {}
    for code, g in lf.groupby(lf.codi_barri.astype(int)):
        if len(g) < MIN_CELL:
            continue
        v = _agg(g, how, col)
        if v is not None:
            out[int(code)] = dict(value=round(v, 2), n=int(len(g)),
                                  name=(g.nom_barri.dropna().iloc[0] if g.nom_barri.notna().any() else ""))
    return out


def map_postcode(metric="ppm2", transaction="sale"):
    """Postcode values as points: the median lat/lon of that postcode's OWN listings."""
    _label, _fmt, col, how = MAP_METRICS.get(metric, MAP_METRICS["ppm2"])
    intent = {r["postcode"]: r for r in intent_by_postcode()} if how.startswith("intent") else {}
    lf = _scope(_t("listings_fact", ("postcode", "lat", "lon", "transaction_type",
                                     "property_type", "price_per_m2", "current_price",
                                     "days_on_market", "price_cut_count", "built_m2",
                                     "property_key")))
    lf = lf[(lf.transaction_type == transaction) &
            lf.postcode.fillna("").str.match(r"^08\d{3}$")]
    out = []
    for pc, g in lf.groupby("postcode"):
        located = g[g.lat.notna() & g.lon.notna()]
        if len(g) < MIN_CELL or not len(located):
            continue
        if how.startswith("intent"):
            row = intent.get(pc)
            if not row:
                continue
            v = float(row["sale_intent"] if how == "intent_sale" else row["ratio"])
        else:
            v = _agg(g, how, col)
        if v is None:
            continue
        out.append(dict(postcode=pc, value=round(v, 2), n=int(len(g)),
                        located=int(len(located)),
                        lat=round(float(located.lat.median()), 6),
                        lon=round(float(located.lon.median()), 6)))
    return sorted(out, key=lambda r: -r["value"])


# ---- demand pipeline: past, present and forming ----
# In Catalonia a dwelling cannot legally be advertised for sale or let without an energy
# certificate, and cannot be transferred or let without a cedula d'habitabilitat. Both are
# filed BEFORE the listing exists, and the energy certificate states WHY it was filed:
# Compravenda / Compraventa (sale) or Lloguer / Alquiler (rent). So a filing is a dated,
# legally required, self-declared statement of intent to transact, roughly a week fresh.
#
# That gives three tenses instead of one:
#   past     notarial transactions, what actually completed
#   present  what is on the market now, and what was filed in the last 90 days
#   forming  intent filed that has NOT yet surfaced as a listing
#
# The lead time from certificate to listing is NOT measured here and is not asserted. What
# is asserted is the ratio: intent filed per listing currently on the market.
_SALE_MOTIU = ("compravenda", "compraventa")
_RENT_MOTIU = ("lloguer", "alquiler")


@functools.lru_cache(maxsize=8)
def _energy_certs():
    e = _t("bcn_real_estate_energy_certificate",
           ("motiu_de_la_certificacio", "data_entrada", "codi_postal", "metres_cadastre"))
    e = e[e.codi_postal.fillna("").astype(str).str.match(r"^08\d{3}$")].copy()
    m = e.motiu_de_la_certificacio.fillna("").str.strip().str.lower()
    e["intent"] = pd.Series("other", index=e.index)
    e.loc[m.isin(_SALE_MOTIU), "intent"] = "sale"
    e.loc[m.isin(_RENT_MOTIU), "intent"] = "rent"
    e["month"] = e.data_entrada.astype(str).str.slice(0, 7)
    e["day"] = pd.to_datetime(e.data_entrada.astype(str).str.slice(0, 10), errors="coerce")
    return e[e.intent != "other"]


def intent_monthly(months=24):
    """Monthly declared intent to sell and to let. The newest month is partial."""
    e = _energy_certs()
    g = e.groupby(["month", "intent"]).size().unstack(fill_value=0)
    g = g.sort_index().tail(months)
    return dict(months=[str(m) for m in g.index],
                sale=[int(v) for v in g.get("sale", pd.Series(0, index=g.index))],
                rent=[int(v) for v in g.get("rent", pd.Series(0, index=g.index))],
                latest=str(e.day.max())[:10] if e.day.notna().any() else None)


# The two certificates are NOT interchangeable and they lead different things:
#
#   energy certificate   required to ADVERTISE. States sale or rent. Leads LISTINGS.
#   cedula habitabilitat required to COMPLETE the transfer or the letting: the notary
#                        needs it at the deed. Says nothing about sale vs rent.
#                        Leads TRANSACTIONS.
#
# So the green line on a chart of notarial transactions is the cedula, not the energy
# certificate: completions are led by the document completions require. The energy
# certificate belongs on the supply side, where it is used.
@functools.lru_cache(maxsize=4)
def _cedules():
    c = _t("bcn_real_estate_certificate_occupancy",
           ("municipi", "estat_cedula", "data_resolucio", "data_solicitud", "data_fi_vigencia"))
    c = c[c.municipi == "Barcelona"].copy()
    for col in ("data_resolucio", "data_solicitud", "data_fi_vigencia"):
        c[col] = pd.to_datetime(c[col].astype(str).str.slice(0, 10), errors="coerce")
    return c


def cedula_yearly(since=2019):
    """Cedules granted per year: the completion-side leading indicator."""
    c = _cedules().dropna(subset=["data_resolucio"])
    g = c[c.data_resolucio.dt.year >= since].groupby(c.data_resolucio.dt.year).size().sort_index()
    return dict(years=[str(int(y)) for y in g.index], granted=[int(v) for v in g.values])


def cedula_pipeline():
    """Forward supply the cedula can see and nothing else can: applications still being
    processed, and grants about to expire. An expired cedula is a legal block on selling
    or letting, so a cluster of expiries is a cluster of owners who must act to transact."""
    c = _cedules()
    latest = c.data_solicitud.max()
    now = c.data_resolucio.max()
    in_process = int((c.estat_cedula == "En tramitació").sum())
    granted = c[c.estat_cedula == "Atorgada"]
    expiring = int(granted.data_fi_vigencia.between(now, now + pd.Timedelta(days=365)).sum())
    expired = int((c.estat_cedula == "Caducada").sum())
    applied90 = int((c.data_solicitud >= latest - pd.Timedelta(days=90)).sum())
    return dict(in_process=in_process, expiring_12m=expiring, expired_pool=expired,
                applied90=applied90, latest=str(latest)[:10])


def intent_yearly(since=2019):
    """Declared sale and rent intent per year, for overlaying on realised transactions.
    Both are counts of dwellings per year in the same city, so they share one axis."""
    e = _energy_certs()
    e = e.assign(year=e.month.str.slice(0, 4))
    g = e[e.year >= str(since)].groupby(["year", "intent"]).size().unstack(fill_value=0).sort_index()
    return dict(years=[str(y) for y in g.index],
                sale=[int(v) for v in g.get("sale", pd.Series(0, index=g.index))],
                rent=[int(v) for v in g.get("rent", pd.Series(0, index=g.index))])


def intent_by_postcode(window_days=365, min_listings=5):
    """Per postcode: intent filed in the window against what is actually on the market."""
    e = _energy_certs()
    cut = e.day.max() - pd.Timedelta(days=window_days)
    win = e[e.day >= cut]
    sale = win[win.intent == "sale"].groupby("codi_postal").size()
    rent = win[win.intent == "rent"].groupby("codi_postal").size()

    lf = _scope(_t("listings_fact", ("postcode", "transaction_type", "property_type",
                                     "price_per_m2", "built_m2", "current_price")))
    live = lf[lf.transaction_type == "sale"].groupby("postcode")
    ppm2 = live.price_per_m2.median()
    n_live = live.size()

    rows = []
    for pc in sorted(set(sale.index) | set(n_live.index)):
        listed = int(n_live.get(pc, 0))
        s, r = int(sale.get(pc, 0)), int(rent.get(pc, 0))
        if listed < min_listings or not s:
            continue
        rows.append(dict(postcode=pc, sale_intent=s, rent_intent=r, listed=listed,
                         ratio=round(s / listed, 2),
                         ppm2=int(ppm2.get(pc)) if pd.notna(ppm2.get(pc)) else None))
    return sorted(rows, key=lambda r: -r["ratio"])


def demand_pipeline():
    """Headline numbers for the three tenses, each labelled with what it actually is."""
    e = _energy_certs()
    latest = e.day.max()
    d90 = e[e.day >= latest - pd.Timedelta(days=90)]
    prev90 = e[(e.day >= latest - pd.Timedelta(days=180)) & (e.day < latest - pd.Timedelta(days=90))]

    def n(df, kind):
        return int((df.intent == kind).sum())

    lf = _scope(_t("listings_fact", ("transaction_type", "property_type", "price_per_m2",
                                     "built_m2", "days_on_market")))
    listed = int((lf.transaction_type == "sale").sum())
    bm = _t("re_barri_master", ("tx_recent_12m", "tx_prior_12m"))
    tx_recent, tx_prior = int(bm.tx_recent_12m.sum()), int(bm.tx_prior_12m.sum())

    sale90, prev_sale90 = n(d90, "sale"), n(prev90, "sale")
    rent90 = n(d90, "rent")
    delta = ((sale90 / prev_sale90 - 1) * 100) if prev_sale90 else 0.0
    return dict(
        latest=str(latest)[:10],
        sale90=sale90, rent90=rent90, prev_sale90=prev_sale90, sale_delta=round(delta, 1),
        listed=listed, tx_recent=tx_recent, tx_prior=tx_prior,
        tx_delta=round((tx_recent / tx_prior - 1) * 100, 1) if tx_prior else 0.0,
        ratio=round(sale90 / listed, 2) if listed else None,
        median_dom=int(lf.days_on_market.median()) if lf.days_on_market.notna().any() else None)


def absorption_by_barri(min_listings=10):
    """Months of inventory: stock on the market divided by the monthly transaction rate.

    The question an agent actually has is "how hard is it to sell here", and the tempting
    answer, days-on-market, cannot give it: the stock we can see is by definition the stock
    that has NOT sold, so its DOM is a survivor statistic. Absorption avoids that by putting
    live supply over REALISED demand (notarial transactions), which is observed independently
    of whether any given listing sold.

    Tested and rejected on the way here: pricing above peers does not predict time on market
    in this data. Across quintiles the cheapest stock sits LONGEST (104d median, 39% cut) and
    the dearest sits 83d, and within a single size band the whole spread collapses to 69-89
    days. The first pattern was a size-mix confound, and what remains is too weak to price
    against. So there is no "cut 5% to sell faster" model here, because the data does not
    support one.

    Balanced is roughly 5-6 months. Below that the seller sets terms; above it the buyer does.
    """
    lf = _scope(_t("listings_fact", ("codi_barri", "nom_barri", "property_type",
                                     "price_per_m2", "built_m2", "days_on_market")))
    lf = lf[lf.codi_barri.notna()]
    stock = lf.groupby(lf.codi_barri.astype(int))
    n_by = stock.size()
    ppm2_by = stock.price_per_m2.median()
    dom_by = stock.days_on_market.median()

    bm = _t("re_barri_master", ("codi_barri", "nom_barri", "tx_recent_12m", "tx_prior_12m"))
    bm = bm[bm.tx_recent_12m.notna() & (bm.tx_recent_12m > 0)]
    out = []
    for _, r in bm.iterrows():
        code = int(r.codi_barri)
        n = int(n_by.get(code, 0))
        if n < min_listings:
            continue
        per_month = float(r.tx_recent_12m) / 12
        out.append(dict(
            codi_barri=code, barri=r.nom_barri, listings=n, tx12m=int(r.tx_recent_12m),
            months=round(n / per_month, 1),
            ppm2=int(ppm2_by.get(code)) if pd.notna(ppm2_by.get(code)) else None,
            dom=int(dom_by.get(code)) if pd.notna(dom_by.get(code)) else None,
            momentum=(round((r.tx_recent_12m / r.tx_prior_12m - 1) * 100, 1)
                      if r.tx_prior_12m else None)))
    out.sort(key=lambda r: r["months"])
    return out


# "How do I list all the sources" was asked literally in the brief. re_dim_source holds the
# make-or-buy ledger, but its rows_in_lake was a snapshot that had already gone stale (zeros
# against tables holding hundreds of thousands of rows), so the count is read live and the
# ledger is joined to what each source actually POWERS in this app. A source inventory that
# cannot say what it buys you is a list, not an answer.
_SOURCE_TABLE = {
    "listings:aggregated": ("listings_fact", "Sourcing grid, ACM comps, heat map, every €/m²"),
    # Honest about what it powers, which is nothing on screen yet. The rows are real and
    # in the model; the year-by-year series they feed has not been built, and the current
    # market table deliberately excludes them because an advert from 2016 is not stock
    # anyone can bid on. Saying otherwise on the page a client reads would be the exact
    # failure this ledger exists to catch.
    "archive:idealista": ("listing_observation",
                          "Nothing on screen yet — the history it feeds is not built"),
    "opendata:price_series": ("re_fact_price_series",
                              "Asking €/m² per barri by year, on the Market page"),
    "incasol:rent": ("re_fact_price_series",
                     "The only rent in the model. Citywide, so no yield per property"),
    "agency:commentary": ("agency_commentary",
                          "Read by the analyst when asked how the market is being sold"),
    "register:energy": ("bcn_real_estate_energy_certificate",
                        "Forward supply: intent to advertise, sale vs rent, per postcode"),
    "register:cedula": ("bcn_real_estate_certificate_occupancy",
                        "Listing prospects, and the completion-side leading series"),
    "opendata:notarial": ("re_transactions", "Realised demand, absorption, demand momentum"),
    "opendata:territori": ("re_dim_geography", "The geography spine and the map boundaries"),
    "opendata:renda": ("re_fact_barri_signal", "Income and Gini per barri in the panel"),
    "opendata:cadastre": ("re_fact_barri_signal", "Cadastral €/m², the ACM benchmark"),
    "opendata:turisme": ("re_hut", "Tourist-licence density, a yield and regulation driver"),
    # re_barri_profile holds a written market profile and its embedding, NOT population or
    # household structure. It powers comparable-market search; the demography the ledger
    # describes is not in the lake, so this row is a gap wearing an ingested badge.
    "opendata:demografia": (None, None),
    # re_barri_master holds transactions, cadastral, income and HUT columns. There is no
    # second-hand asking SERIES in it, and no asking series anywhere in the model.
    "opendata:mercat": (None, None),
}
# Sources the ledger records as ingested whose claimed content is not actually in the lake.
# Found by auditing each row against its table rather than trusting the ledger, and kept
# visible instead of quietly deleted: a source inventory that hides its own errors is worse
# than one that has none.
_LEDGER_WRONG = {
    "opendata:demografia":
        "Ledger says population and household structure. What it actually maps to is a written "
        "market profile per barri, which is what powers comparable-market search. No population "
        "or household data is held.",
    "opendata:mercat":
        "Ledger says a second-hand asking series. No asking price SERIES exists anywhere in "
        "the model: every listing observation sits inside one crawl window, which is the same "
        "reason price evolution is unanswerable today.",
}
_PROFILE_REAL = ("re_barri_profile", "Comparable-market search: written barri profiles matched "
                 "on meaning, not on keywords")
_GAP_UNLOCKS = {
    "curated:Portal closing prices":
        "Closing prices, 7+ years. Unlocks true price EVOLUTION and the asking-to-achieved "
        "gap, the two things this model cannot answer today.",
    "curated:INCASÒL rental deposit r":
        "Registered contract rents. Unlocks YIELD, and with it the whole renting half of the "
        "brief, which portal asking rents cannot legally answer here.",
    "curated:SERPAVI reference rent i":
        "The legal rent cap per unit. Pairs with INCASÒL to bound what a tenanted asset can "
        "actually earn.",
    "curated:Registro de la Propiedad":
        "Buyer and seller identity. The only source with names; fee per query, no bulk export.",
    "curated:Portal listing images":
        "Photos for condition scoring by a vision model. Condition is the largest unobserved "
        "variable in price, and 30,740 thumbnails are already captured for it.",
}


# The ledger stores its grain and status as the model's own identifiers. They are read by a
# client, so they are shown as words. Anything unmapped falls through unchanged rather than
# being hidden, which is how a new source announces itself instead of rendering blank.
_GRAIN_LABEL = {"seccio_censal": "census section", "codi_barri": "barri",
                "codi_postal": "postcode", "address": "address", "barri": "barri"}
_STATUS_LABEL = {"ingested": "in the model", "available": "open, not ingested yet",
                 "gap_licensed": "needs a licence"}


# Most sources own a whole table, so counting the table is the source's row count. The
# archived idealista load is a SUBSET of the shared evidence layer, which fotocasa, pisos
# and habitaclia also write to. Counting the table would credit idealista with all 70,067
# of their rows, which is the kind of number that goes into a client deck and is wrong.
_SOURCE_FILTER = {
    "archive:idealista": ("listing_observation", "source_id = 'idealista'"),
    # two ledger entries, one table: the price series and the rent series live together
    # in re_fact_price_series, so each counts only its own metrics
    "opendata:price_series": ("re_fact_price_series", "metric != 'rent_eur_month'"),
    "incasol:rent": ("re_fact_price_series", "metric = 'rent_eur_month'"),
}


def _rows_for(key, tbl):
    if key in _SOURCE_FILTER:
        name, where = _SOURCE_FILTER[key]
        try:
            return int(lance.dataset(f"{LH}/{name}.lance").count_rows(filter=where))
        except Exception:
            return None
    return table_rows(tbl) if tbl else None


def sources():
    """The source ledger with live counts, what each one powers, and what the gaps would buy."""
    s = _t("re_dim_source")
    out = []
    for _, r in s.iterrows():
        key = r.source_key
        tbl, powers = _SOURCE_TABLE.get(key, (None, None))
        rows = _rows_for(key, tbl)
        wrong = _LEDGER_WRONG.get(key)
        gap = (r.status != "ingested") or bool(wrong)
        out.append(dict(
            key=key, name=r["name"], provider=r.provider, domain=r.domain,
            grain=_GRAIN_LABEL.get(r.grain, r.grain),
            carries=r.what_it_carries, licence=r.licence,
            status=("not held" if wrong else _STATUS_LABEL.get(r.status, r.status)),
            table=tbl, rows=rows, powers=powers, mismatch=wrong,
            unlocks=_GAP_UNLOCKS.get(key) if gap else None,
            live=bool(rows), gap=gap))
    # the profile table earns its own row: it is genuinely used, just not by the source the
    # ledger attached it to
    out.append(dict(key="derived:barri_profile", name="Barri market profiles",
                    provider="derived on site", domain="similarity", grain="barri",
                    carries="a written market profile per barri, and its meaning made searchable",
                    licence="open", status=_STATUS_LABEL["ingested"], table=_PROFILE_REAL[0],
                    rows=table_rows(_PROFILE_REAL[0]), powers=_PROFILE_REAL[1],
                    mismatch=None, unlocks=None, live=True, gap=False))
    order = {_STATUS_LABEL["ingested"]: 0, _STATUS_LABEL["available"]: 1,
             _STATUS_LABEL["gap_licensed"]: 2, "not held": 3}
    return sorted(out, key=lambda r: (order.get(r["status"], 9), -(r["rows"] or 0)))


def source_summary():
    s = sources()
    return dict(total=len(s),
                live=sum(1 for r in s if r["live"]),
                open_=sum(1 for r in s if r["licence"] == "open"),
                licensed=sum(1 for r in s if r["licence"] == "licensed"),
                gaps=sum(1 for r in s if r["gap"]),
                rows=sum(r["rows"] or 0 for r in s))


def listing_leads(min_listings=5):
    """Where to prospect for listings, which is the agent's actual constraint.

    A cedula d'habitabilitat is legally required to sell or let, and it expires. So the
    register names the GEOGRAPHY of owners who must act before they can transact, without
    naming any owner: nothing here is personal data.

      in_process  applications being processed now: preparing to transact
      expiring    grants lapsing within 12 months: must renew before they can sell
      expired     already lapsed: cannot transact at all until renewed

    Scored per barri as prospects per competing listing, because 1,100 expiring cedules
    against 850 rival listings is a worse place to farm than 300 against 30. Absorption is
    carried alongside rather than folded in: a fast barri is easier to sell in once won,
    but it is a different fact and mixing the two into one number hides which is driving it.
    """
    try:
        ced = _t("re_cedula_barri", ("codi_barri", "nom_barri", "in_process", "expiring", "expired"))
    except Exception:
        return []
    absorb = {r["codi_barri"]: r for r in absorption_by_barri(min_listings=min_listings)}
    lf = _scope(_t("listings_fact", ("codi_barri", "property_type", "price_per_m2", "built_m2")))
    lf = lf[lf.codi_barri.notna()]                  # the key must come from the FILTERED frame
    stock = lf.groupby(lf.codi_barri.astype(int)).size()

    out = []
    for _, r in ced.iterrows():
        code = int(r.codi_barri)
        listed = int(stock.get(code, 0))
        if listed < min_listings:
            continue
        prospects = int(r.in_process) + int(r.expiring)
        a = absorb.get(code)
        out.append(dict(codi_barri=code, barri=r.nom_barri,
                        in_process=int(r.in_process), expiring=int(r.expiring),
                        expired=int(r.expired), listed=listed,
                        per_listing=round(prospects / listed, 2),
                        months=a["months"] if a else None,
                        ppm2=a["ppm2"] if a else None))
    return sorted(out, key=lambda r: -r["per_listing"])


def absorption_city():
    rows = absorption_by_barri()
    if not rows:
        return None
    listings = sum(r["listings"] for r in rows)
    tx = sum(r["tx12m"] for r in rows)
    return dict(months=round(listings / (tx / 12), 1), listings=listings, tx12m=tx,
                barris=len(rows), fastest=rows[:5], slowest=rows[-5:])


def map_properties(barri=None, postcode=None, transaction="sale", limit=300):
    """The individual listings behind a shaded cell, for plotting inside it.

    geo_precision is carried through and NOT hidden: 'street_number' and 'street' put the
    pin on the right block, 'district' means the address only ever resolved to a district
    and the point is indicative. Both are returned so the map can draw them differently;
    silently mixing them would dress a district-level guess as a building.
    """
    cols = ("property_key", "codi_barri", "postcode", "lat", "lon", "geo_precision",
            "transaction_type", "property_type", "current_price", "price_per_m2", "built_m2",
            "rooms", "baths", "days_on_market", "price_cut_count", "street", "street_number",
            "nom_barri", "image_count", "source_listing_ids", "is_rented_with_tenants")
    lf = _scope(_t("listings_fact", cols))
    lf = lf[(lf.transaction_type == transaction) & lf.lat.notna() & lf.lon.notna()]
    if barri is not None:
        lf = lf[lf.codi_barri == int(barri)]
    if postcode:
        lf = lf[lf.postcode == postcode]
    # Ordered the way the grid is: verdict first, then score. A panel that opens on a barri
    # and lists its most expensive stock answers a shopper's question, not an investor's.
    scores = investment_scores()
    rank = {"good": 0, "mid": 1, "bad": 2}
    lf = lf.assign(
        _v=lf.property_key.map(lambda k: rank.get((scores.get(k) or {}).get("v_band"), 3)),
        _s=lf.property_key.map(lambda k: (scores.get(k) or {}).get("score", -1)))
    lf = lf.sort_values(["_v", "_s", "current_price"],
                        ascending=[True, False, False]).head(limit)

    def where(r):
        st = str(r.street).strip() if pd.notna(r.street) else ""
        num = str(r.street_number).strip() if pd.notna(r.street_number) else ""
        if st and num.isdigit():
            return f"{st.title()} {int(num)}"
        return st.title() or (r.nom_barri or r.postcode or "Barcelona")

    out = []
    for _, r in lf.iterrows():
        inv = scores.get(r.property_key) or {}
        out.append(dict(
            id=r.property_key, lat=round(float(r.lat), 6), lon=round(float(r.lon), 6),
            # the verdict travels with the pin: colour and words come from the same rule
            # the grid uses, so the map cannot disagree with the list about what is good
            v_band=inv.get("v_band"), v_label=inv.get("v_label"), v_why=inv.get("v_why"),
            score=inv.get("score"), disc_abs=inv.get("disc_abs"), disc_dir=inv.get("disc_dir"),
            months=inv.get("months"),
            # the reserve travels with the pin too: the map is where an investor first sees
            # a property, so making them open it to learn the number wastes the click
            reserve=inv.get("reserve"), anchor_basis=inv.get("anchor_basis"),
            move_pct=(round((inv["reserve"] / inv["ask"] - 1) * 100, 1)
                      if inv.get("reserve") and inv.get("ask") else None),
            precision=r.geo_precision or "none",
            exact=bool(r.geo_precision in ("street", "street_number")),
            price=int(r.current_price) if pd.notna(r.current_price) else 0,
            ppm2=int(r.price_per_m2) if pd.notna(r.price_per_m2) else 0,
            m2=int(r.built_m2) if pd.notna(r.built_m2) else 0,
            rooms=int(r.rooms) if pd.notna(r.rooms) else 0,
            dom=int(r.days_on_market) if pd.notna(r.days_on_market) else None,
            cut=int(r.price_cut_count) if pd.notna(r.price_cut_count) else 0,
            tenanted=bool(r.is_rented_with_tenants) if pd.notna(r.is_rented_with_tenants) else False,
            type=_type_label(r.property_type), where=where(r),
            photo=_photo_count(r.image_count, r.source_listing_ids) > 0))
    return out


def stock_by_type(transaction="sale", postcode=None):
    """Split of the market by building type: flats vs houses vs penthouses.

    This is LISTED STOCK, not completed sales. The notarial source splits transactions
    into residential and office only, so a sold-by-building-type figure is not sourced
    and the caller must say so rather than let the reader assume these are sales.
    """
    lf = _scope(_t("listings_fact", ("transaction_type", "property_type", "price_per_m2",
                                     "built_m2", "postcode", "days_on_market")))
    lf = lf[lf.transaction_type == transaction]
    if postcode:
        lf = lf[lf.postcode == postcode]
    g = lf.assign(lbl=lf.property_type.map(_type_label)).groupby("lbl")
    rows = [(k, int(len(v)), int(v.price_per_m2.median()), int(v.built_m2.median()),
             int(v.days_on_market.median()) if v.days_on_market.notna().any() else None)
            for k, v in g if len(v) >= 3]
    rows.sort(key=lambda r: -r[1])
    return dict(rows=rows, total=int(len(lf)), transaction=transaction, postcode=postcode)


def property_charts(pk):
    """The brief's clauses answered for ONE property: how its ask compares by postcode,
    by €/m², by building type, and how it has moved since it was first seen."""
    cols = ("property_key", "postcode", "transaction_type", "property_type", "price_per_m2",
            "built_m2", "current_price", "first_price", "min_price", "max_price",
            "price_cut_count", "days_on_market", "nom_barri", "district", "street",
            "is_rented_with_tenants", "first_seen_at", "last_seen_at")
    lf = _scope(_t("listings_fact", cols))
    row = lf[lf.property_key == pk]
    if not len(row):
        return None
    r = row.iloc[0]
    sale = lf[lf.transaction_type == (r.transaction_type or "sale")]
    pc, ptype = r.postcode, r.property_type
    subj = float(r.price_per_m2)

    def med(df):
        return int(df.price_per_m2.median()) if len(df) else None

    here = sale[sale.postcode == pc]
    same_type = here[here.property_type == ptype]
    barri = sale[sale.nom_barri == r.nom_barri] if pd.notna(r.nom_barri) else here.iloc[0:0]

    # 1. this ask against its own postcode, barri, district and the city
    bench = [("This property", int(subj)),
             (f"{pc} median ({len(here)})", med(here)),
             (f"{_type_label(ptype)} at {pc} ({len(same_type)})", med(same_type)),
             (f"{r.nom_barri or 'Barri'} ({len(barri)})", med(barri)),
             (f"Barcelona ({len(sale)})", med(sale))]
    bench = [(a, b) for a, b in bench if b]

    # 2. €/m2 by building type IN THIS POSTCODE, with this property's type marked
    ty = here.assign(lbl=here.property_type.map(_type_label)).groupby("lbl").price_per_m2
    by_type = sorted([(k, int(v.median()), int(v.count())) for k, v in ty if v.count() >= 2],
                     key=lambda x: -x[1])
    mine = _type_label(ptype)

    # 3. where this ask sits in the postcode's distribution
    vals = sorted(here.price_per_m2.tolist())
    pct_rank = round(sum(1 for v in vals if v <= subj) / len(vals) * 100) if vals else None

    # 4. price movement for THIS listing: only real if the crawl has seen it more than once
    fp = float(r.first_price) if pd.notna(r.first_price) else None
    cp = float(r.current_price) if pd.notna(r.current_price) else None
    moves = dict(first=int(fp) if fp else None, current=int(cp) if cp else None,
                 low=int(r.min_price) if pd.notna(r.min_price) else None,
                 high=int(r.max_price) if pd.notna(r.max_price) else None,
                 cuts=int(r.price_cut_count) if pd.notna(r.price_cut_count) else 0,
                 pct=round((cp / fp - 1) * 100, 1) if fp and cp and fp != cp else 0.0,
                 first_seen=str(r.first_seen_at)[:10], last_seen=str(r.last_seen_at)[:10])

    # 5. size band: €/m2 falls with floor area, so compare like with like
    bands = [(0, 60, "<60 m²"), (60, 90, "60–90"), (90, 130, "90–130"),
             (130, 200, "130–200"), (200, 10 ** 6, "200+ m²")]
    by_size = []
    for lo, hi, lbl in bands:
        b = here[(here.built_m2 >= lo) & (here.built_m2 < hi)]
        if len(b) >= 2:
            by_size.append((lbl, int(b.price_per_m2.median()), int(len(b)),
                            bool(lo <= float(r.built_m2) < hi)))

    return dict(bench=bench, by_type=by_type, my_type=mine, by_size=by_size,
                dist=dict(values=vals, median=med(here) or 0, subject=int(subj)),
                pct_rank=pct_rank, moves=moves, n_here=len(here),
                dom=int(r.days_on_market) if pd.notna(r.days_on_market) else None,
                city_dom=int(sale.days_on_market.median()) if sale.days_on_market.notna().any() else None,
                tenanted=bool(r.is_rented_with_tenants) if pd.notna(r.is_rented_with_tenants) else False,
                postcode=pc)


def acm_valuation(postcode="08002", subject_m2=None):
    cols = ("postcode", "transaction_type", "price_per_m2", "built_m2", "current_price",
            "days_on_market", "n_sources", "nom_barri", "street", "street_number")
    lf = _t("listings_fact", cols)
    c = lf[(lf.postcode == postcode) & (lf.transaction_type == "sale") &
           (lf.price_per_m2 > 1000) & (lf.price_per_m2 < 20000) & (lf.built_m2 > 20)].copy()
    p = c.price_per_m2
    n = len(c)
    med, p25, p75 = float(p.median()), float(p.quantile(.25)), float(p.quantile(.75))
    mean, std = float(p.mean()), float(p.std())
    cov = std / mean * 100 if mean else 0
    subj = int(subject_m2 or (round(float(c.built_m2.median())) if n else 90))

    # cadastral benchmark via the floored postcode->barri bridge, panel vintage
    s = _postcode_barris(postcode)
    cadmap = _panel_cadastral()
    tot = float(s.share_of_postcode.sum()) or 1.0
    wcad, vyear, span = 0.0, None, []
    for _, b in s.iterrows():
        cv = cadmap.get(int(b.codi_barri))
        if cv:
            w = float(b.share_of_postcode) / tot
            wcad += w * cv[0]; vyear = cv[1]
            span.append(dict(barri=b.nom_barri, share=round(w * 100), cadastral=round(cv[0])))
    ratio = med / wcad if wcad else None
    est, low, high = subj * med, subj * p25, subj * p75

    if n >= 30 and cov < 20:
        band, why = "High", f"{n} comps (≥30) and €/m² dispersion (CoV) {cov:.0f}% is under the 20% High threshold"
    elif n >= 10 and cov < 35:
        band, why = "Medium", f"{n} comps but €/m² dispersion (CoV) {cov:.0f}% exceeds the 20% High threshold"
    else:
        band, why = "Low", f"only {n} comps and/or dispersion (CoV) {cov:.0f}% ≥35%"

    def e(x): return f"€{x:,.0f}"
    span_txt = ", ".join(f"{d['barri']} {d['share']}%" for d in span) or "n/a"
    est_steps = [
        f"Pull residential SALE comparables at postcode {postcode} (de-duplicated across portals): N = {n}.",
        f"Median asking price per m² = {e(med)}/m² (middle-50% {e(p25)}–{e(p75)}/m²).",
        f"Estimated value = subject size × median €/m² = {subj} m² × {e(med)}/m² = {e(est)}.",
        f"Confidence range from the comps' inter-quartile spread: {e(low)} – {e(high)}.",
    ]
    if wcad:
        est_steps.append(f"Cadastral benchmark: postcode {postcode} bridges by point share (≥5%) to "
                         f"{span_txt} → weighted cadastral {e(wcad)}/m² ({vyear} values). "
                         f"asking/cadastral = {ratio:.1f}× (~6× is the Barcelona norm).")
    conf_steps = [
        f"Comparable count N = {n} (postcode grain).",
        f"Price-per-m² dispersion: CoV = std/mean = {std:.0f}/{mean:.0f} = {cov:.0f}%.",
        f"Postcode does not nest into the geo tree — it bridges to barris by point-share ({span_txt}).",
        f"Rule: N≥30 & CoV<20% → High; N≥10 & CoV<35% → Medium; else Low  →  {band}.",
    ]
    def _where(street, num):
        st = street if (pd.notna(street) and str(street).strip()) else None
        if st and pd.notna(num) and str(num).strip().isdigit():
            return f"{st} {int(num)}"
        return st or postcode
    c2 = c.assign(diff=(c.built_m2 - subj).abs()).sort_values("diff").head(8)
    comps = [dict(where=_where(r.street, r.street_number), m2=int(r.built_m2),
                  price=int(r.current_price) if pd.notna(r.current_price) else 0,
                  ppm2=int(r.price_per_m2), dom=int(r.days_on_market) if pd.notna(r.days_on_market) else None,
                  sources=int(r.n_sources) if pd.notna(r.n_sources) else 1) for _, r in c2.iterrows()]
    return dict(postcode=postcode, subject_m2=subj, n_comps=n, median_ppm2=round(med),
                p25_ppm2=round(p25), p75_ppm2=round(p75), cov=round(cov, 1),
                estimate=round(est, -3), low=round(low, -3), high=round(high, -3),
                cadastral_ppm2=round(wcad) if wcad else None, cadastral_year=vyear,
                ratio=round(ratio, 1) if ratio else None, span=span,
                confidence=band, confidence_why=why, est_steps=est_steps, conf_steps=conf_steps, comps=comps)
