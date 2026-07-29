#!/usr/bin/env python3
"""
Barcelona Real Estate Intelligence (BRI) — local web app (Flask).
A faithful, locally-run reconstruction built from the decompiled mobile app: real
API paths (/api/v1/mobile/...), real data-model field names, the "one property,
many sources" de-duplication, and the app's ACM analytics (comparative market
analysis: asking vs closing, price history, supply counts, price movement).

Data is synthetic but shaped to the reversed models. Not the original Dart UI.
Run:  ~/reversing/bri/.venv/bin/python app.py   ->  http://127.0.0.1:8500
"""
from flask import Flask, render_template, jsonify, abort, request, redirect, url_for
import data   # read-only access to the Deathstar-Lakehouse Bartholdi RE model

app = Flask(__name__)

# Cache busting. Three separate changes this session rendered correctly on the server and
# looked broken in the browser because it was still holding an older app.css: the tile
# colours, the ask box, and the mobile verdict chips. The stylesheet is now requested with
# its own modification time, so a changed file is a changed URL and the browser cannot
# serve a stale one. Static files also stop being cached for an hour by default, which is
# the wrong trade while the app is being edited live.
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0


@app.context_processor
def _asset_version():
    import os
    def v(path):
        try:
            return int(os.path.getmtime(os.path.join(app.static_folder, path)))
        except OSError:
            return 0
    return dict(asset_v=v)

# ---- chart colors (from the validated dataviz palette) ----
S1, S2 = "#2a78d6", "#eb6834"      # categorical: asking / closing
S3 = "#008300"                      # categorical slot 6, green: the forward-looking series.
                                    # NOT the status green: status colours stay reserved for
                                    # good/bad so they never read as "series 3".
SEQ = "#2a78d6"                     # sequential single hue (magnitude)
GOOD, BAD = "#0ca30c", "#d03b3b"    # status delta

# ---- properties, shaped to sourcing / source / pricing models ----
def L(source_name, source_company, feed_id, price, ref, days, url):
    return dict(source_name=source_name, source_company=source_company, feed_id=feed_id,
                price=price, reference=ref, days_on_market=days, url=url)

PROPERTIES = [
    dict(id="cf-1001", title="Renovated 3-bed apartment, Eixample", operation="sale",
         property_type="Apartment", price=685000, currency="EUR",
         address="Carrer de Mallorca, Eixample", city="Barcelona", country="Spain",
         bedrooms=3, bathrooms=2, surface=112, plot_area=None, construction_year=1932,
         price_per_sq_m=6116, reference="BCN-EIX-1932", is_bank=False, price_trend="down",
         price_change_pct=-3.4, photo="linear-gradient(135deg,#2b5bd7,#7aa2f7)",
         listings=[L("Idealista","Finques Feliu","fd_ideal_88",685000,"IDL-4471023",21,"https://example.local/idealista/4471023"),
                   L("Fotocasa","Finques Feliu","fd_foto_12",689000,"FTC-99120",19,"https://example.local/fotocasa/99120"),
                   L("Habitaclia","Grup Cases","fd_habi_03",699000,"HAB-33019",40,"https://example.local/habitaclia/33019")]),
    dict(id="cf-1002", title="Bank-owned 2-bed near Sagrada Familia", operation="sale",
         property_type="Apartment", price=329000, currency="EUR",
         address="Carrer de Provenca, Sagrada Familia", city="Barcelona", country="Spain",
         bedrooms=2, bathrooms=1, surface=74, plot_area=None, construction_year=1968,
         price_per_sq_m=4446, reference="BCN-SF-BANK", is_bank=True, price_trend="none",
         price_change_pct=0.0, photo="linear-gradient(135deg,#0e7c66,#4fd1c5)",
         listings=[L("Servihabitat","Servihabitat (bank REO)","fd_servi_01",329000,"SVH-8830",8,"https://example.local/servihabitat/8830")]),
    dict(id="cf-1003", title="Sea-view penthouse, Diagonal Mar", operation="sale",
         property_type="Penthouse", price=1450000, currency="EUR",
         address="Avinguda Diagonal, Diagonal Mar", city="Barcelona", country="Spain",
         bedrooms=4, bathrooms=3, surface=186, plot_area=None, construction_year=2015,
         price_per_sq_m=7796, reference="BCN-DM-PH", is_bank=False, price_trend="up",
         price_change_pct=2.1, photo="linear-gradient(135deg,#8b3fbf,#e18bd6)",
         listings=[L("Idealista","Barcelona Sotheby's","fd_ideal_21",1450000,"IDL-5590011",12,"https://example.local/idealista/5590011"),
                   L("James Edition","Barcelona Sotheby's","fd_jed_09",1495000,"JED-2201",34,"https://example.local/jamesedition/2201")]),
    dict(id="cf-1004", title="Bright 1-bed to rent, Gracia", operation="rent",
         property_type="Apartment", price=1350, currency="EUR",
         address="Carrer Gran de Gracia, Gracia", city="Barcelona", country="Spain",
         bedrooms=1, bathrooms=1, surface=52, plot_area=None, construction_year=1955,
         price_per_sq_m=26, reference="BCN-GR-RENT", is_bank=False, price_trend="up",
         price_change_pct=4.0, photo="linear-gradient(135deg,#d9822b,#f6c177)",
         listings=[L("Idealista","Lodging BCN","fd_ideal_44",1350,"IDL-7781200",5,"https://example.local/idealista/7781200"),
                   L("Fotocasa","Lodging BCN","fd_foto_77",1350,"FTC-45010",5,"https://example.local/fotocasa/45010")]),
    dict(id="cf-1005", title="Townhouse with garden, Sarria", operation="sale",
         property_type="Townhouse", price=1180000, currency="EUR",
         address="Carrer de Cornet i Mas, Sarria", city="Barcelona", country="Spain",
         bedrooms=4, bathrooms=3, surface=240, plot_area=180, construction_year=2008,
         price_per_sq_m=4917, reference="BCN-SAR-TH", is_bank=False, price_trend="down",
         price_change_pct=-1.7, photo="linear-gradient(135deg,#2f7d4f,#8fd694)",
         listings=[L("Idealista","Predimed","fd_ideal_02",1180000,"IDL-3320",27,"https://example.local/idealista/3320"),
                   L("Fotocasa","Predimed","fd_foto_15",1195000,"FTC-9981",30,"https://example.local/fotocasa/9981"),
                   L("Habitaclia","JLL Residential","fd_habi_06",1210000,"HAB-1201",45,"https://example.local/habitaclia/1201")]),
    dict(id="cf-1006", title="Investor studio, Ciutat Vella", operation="sale",
         property_type="Studio", price=245000, currency="EUR",
         address="Carrer dels Escudellers, Ciutat Vella", city="Barcelona", country="Spain",
         bedrooms=0, bathrooms=1, surface=38, plot_area=None, construction_year=1925,
         price_per_sq_m=6447, reference="BCN-CV-ST", is_bank=False, price_trend="up",
         price_change_pct=1.2, photo="linear-gradient(135deg,#c2410c,#fb923c)",
         listings=[L("Idealista","Redpiso","fd_ideal_66",245000,"IDL-2210987",14,"https://example.local/idealista/2210987")]),
]
BY_ID = {p["id"]: p for p in PROPERTIES}

ALERTS = [
    dict(id="al-1", name="Barcelona 2-3 bed under 700k", operation="sale", city="Barcelona",
         bedrooms_from=2, bedrooms_to=3, min_price=None, max_price=700000, new_count=4, frequency="daily"),
    dict(id="al-2", name="Gracia rentals with terrace", operation="rent", city="Gracia",
         bedrooms_from=2, bedrooms_to=None, min_price=None, max_price=2500, new_count=1, frequency="instant"),
    dict(id="al-3", name="Bank-owned Barcelona", operation="sale", city="Barcelona",
         bedrooms_from=None, bedrooms_to=None, min_price=None, max_price=None, new_count=9, frequency="weekly"),
]
NAV = [("sourcing","Sourcing","▤"),("market","Market","▦"),("map","Heat map","◈"),
       ("sources","Sources","▣"),("alerts","Alerts","◎"),("favorites","Favorites","♡"),
       ("valuation","ACM","◳"),("customer","Clients","○"),("chat","Chat","✦")]

# ================= ACM analytics data (grounded in reversed fields) =================
MONTHS  = ["Aug","Sep","Oct","Nov","Dec","Jan","Feb","Mar","Apr","May","Jun","Jul"]
ASKING  = [6280,6300,6330,6360,6410,6390,6440,6470,6500,6480,6520,6540]   # cf_average_asking_price /m²
CLOSING = [5760,5780,5800,5830,5880,5860,5900,5930,5960,5950,5990,6010]   # cf_average_closing_price /m²
SUPPLY  = [("Eixample",1240),("Ciutat Vella",860),("Sant Marti",720),
           ("Gracia",640),("Sants-Montjuic",610),("Sarria-St Gervasi",520)]  # aggregatedCountsList
MOVEMENT = dict(increased=22, stable=47, decreased=31)                    # price_increased / _decreased (% 30d)
TIME_ON_MARKET = [("Apartment",58),("House",84),("Penthouse",96),("Studio",41)]  # avg days by asset class
# the six metrics CASAFARI Property Market Trends tracks (casafari.com/property-market-trends)
KPIS = [dict(label="Avg price / m²", value="€6,540", delta="+2.4% YoY", tone="neutral"),
        dict(label="Avg selling price", value="€612,000", delta="+1.8% YoY", tone="neutral"),
        dict(label="Avg time on market", value="63 days", delta="-7% MoM", tone="good"),
        dict(label="Market stock size", value="4,590", delta="+3% MoM", tone="neutral"),
        dict(label="Price increases (30d)", value="22%", delta="of active stock", tone="good"),
        dict(label="Price decreases (30d)", value="31%", delta="of active stock", tone="bad")]
COMPARABLES = [  # asking_price_comparables / closing_price_comparables for cf-1001 (Eixample, 112 m²)
    dict(addr="Carrer d'Arago 210", surface=105, price=655000, ppsqm=6238, dist=180),
    dict(addr="Carrer del Consell de Cent", surface=118, price=720000, ppsqm=6102, dist=240),
    dict(addr="Carrer de Valencia 305", surface=99,  price=612000, ppsqm=6182, dist=310),
    dict(addr="Carrer de Girona 88", surface=124, price=770000, ppsqm=6210, dist=420),
    dict(addr="Carrer del Bruc 41", surface=108, price=668000, ppsqm=6185, dist=150),
]

# ---- tiny server-side SVG geometry helpers (so templates stay clean) ----
def fit_trend(values, skip_last=0):
    """Least-squares trend across time-binned data.

    The newest bin is usually PARTIAL (a year-to-date count, a half-finished month).
    Fitting through it tilts the line into a decline that only means the bin is not
    over yet, so it is excluded from the fit and the line is drawn to the last
    COMPLETE bin. Returns the fitted values plus the slope in the data's own units,
    the equivalent %/period, and R² so the caller can say how well it actually fits.
    """
    ys = values[:len(values) - skip_last] if skip_last else list(values)
    n = len(ys)
    if n < 3:
        return None
    xs = list(range(n))
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if not sxx:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    intercept = my - slope * mx
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    ss_tot = sum((y - my) ** 2 for y in ys)
    return dict(fit=[intercept + slope * x for x in range(n)],
                slope=slope, pct=(slope / my * 100 if my else 0.0),
                r2=(1 - ss_res / ss_tot if ss_tot else 1.0), n=n, skipped=skip_last)


def linechart(series, labels, W=760, H=250, pl=58, pr=70, pt=16, pb=32, unit="€",
              trend_of=None, trend_skip_last=0):
    n = len(labels)
    xs = [pl + (W-pl-pr)*i/(n-1) for i in range(n)]
    allv = [v for (_c, vals) in series.values() for v in vals]
    lo, hi = min(allv), max(allv); span = (hi-lo) or 1
    lo -= span*0.18; hi += span*0.12
    if min(allv) >= 0:
        lo = max(lo, 0)                 # counts have no negative axis
    span = hi-lo
    Y = lambda v: pt + (H-pt-pb)*(1-(v-lo)/span)
    fmt = lambda v: f"{unit}{v:,.0f}"
    polylines = [dict(name=nm, color=col, pts=" ".join(f"{xs[i]:.1f},{Y(v):.1f}" for i,v in enumerate(vals)),
                      end_x=xs[-1], end_y=Y(vals[-1]), end_val=fmt(vals[-1]))
                 for nm,(col,vals) in series.items()]
    yticks = [dict(y=Y(lo+span*k/3), label=fmt(lo+span*k/3)) for k in range(4)]
    xticks = [dict(x=xs[i], label=labels[i]) for i in range(n)]
    hits = [dict(x=xs[i], month=labels[i],
                 rows=[dict(name=nm, color=col, val=fmt(vals[i])) for nm,(col,vals) in series.items()])
            for i in range(n)]
    # trendline over the binned series: same axis, dashed, de-emphasised, and stopping at
    # the last complete bin so it never extrapolates through a partial one
    trend = None
    name = trend_of or (list(series)[0] if len(series) == 1 else None)
    if name in series:
        t = fit_trend(series[name][1], trend_skip_last)
        if t:
            trend = dict(pts=" ".join(f"{xs[i]:.1f},{Y(v):.1f}" for i, v in enumerate(t["fit"])),
                         slope=t["slope"], pct=t["pct"], r2=t["r2"], n=t["n"],
                         label=f"trend {t['pct']:+.1f}%/period · R² {t['r2']:.2f}",
                         direction=("rising" if t["slope"] > 0 else "falling"))
    return dict(W=W,H=H,pt=pt,pb=pb,plines=polylines,yticks=yticks,xticks=xticks,hits=hits,
                plot_top=pt,plot_bot=H-pb,trend=trend)

def cutchart(bands, subject=None, W=760, rowh=44, pl=190, pr=250):
    """Share of sellers who cut, by how long the unit was under observation.

    Bar length is the share who conceded; the depth of the concession rides in the label,
    because the two are different quantities and a single bar cannot carry both without
    inviting the reader to add them up. The subject's own band carries the hue.

    The first band is drawn even though it is near zero and unusable. It is the reason the
    whole chart is binned: a naive read of this table says 9.6% of sellers ever cut, and
    that band is where the 9.6% comes from. Dropping it would hide the trap.
    """
    mx = max((b["p_cut"] for b in bands), default=1) or 1
    rows = []
    for i, b in enumerate(bands):
        w = (W - pl - pr) * b["p_cut"] / mx
        rows.append(dict(
            label=b["label"], y=i * rowh + 8, w=w, x=pl, tx=pl + w + 8, cy=i * rowh + 8 + 13,
            val=(f'{b["p_cut"]:.0f}% cut · median −{b["med_cut"]}%' if b["usable"]
                 else f'{b["n_cuts"]} of {b["n"]} · too few watched this long'),
            emph=(subject is not None and b["label"] == subject), thin=not b["usable"]))
    return dict(W=W, H=len(bands) * rowh + 8, rows=rows, x0=pl)

def barchart(rows, W=760, rowh=40, pl=150, pr=64, signed=False, emph=None):
    # emph = labels to highlight. The dataviz "emphasis" form: one bar carries the hue,
    # the rest recede, so the reader sees the subject against its context rather than
    # a rainbow of equals.
    emph = set(emph or ())
    out=[]
    if signed:
        span=max(abs(v) for _,v in rows) or 1
        avail=W-pl-pr; zero=pl+avail/2
        for i,(label,v) in enumerate(rows):
            w=abs(v)/span*(avail/2); x=zero if v>=0 else zero-w; cy=i*rowh+8+13
            out.append(dict(label=label, val=f"{v:+.1f}%", y=i*rowh+8, w=w, x=x, cy=cy,
                            pos=(v>=0), tx=(zero+w+8) if v>=0 else (zero-w-8),
                            anchor=("start" if v>=0 else "end")))
        return dict(W=W, H=len(rows)*rowh+8, rows=out, x0=pl, zero=zero, signed=True)
    mx=max(v for _,v in rows) or 1
    for i,(label,v) in enumerate(rows):
        w=(W-pl-pr)*v/mx; cy=i*rowh+8+13
        out.append(dict(label=label, val=f"€{v:,}" if v>1000 else f"{v:,}",
                        y=i*rowh+8, w=w, x=pl, tx=pl+w+8, cy=cy,
                        emph=(label in emph), dim=(bool(emph) and label not in emph)))
    return dict(W=W, H=len(rows)*rowh+8, rows=out, x0=pl, signed=False, has_emph=bool(emph))

def dotchart(rows, W=760, rowh=38, pl=176, pr=92, pt=10, pb=26):
    """Median with a 95% interval per group: a dot plot, not a bar chart.

    A bar starts at zero and reads as a quantity you could add up. These are
    medians of a ratio, so zero is meaningless and the length of the bar carries
    no information the position of the dot does not. What the reader actually
    needs is the uncertainty, so the interval IS the mark and the dot is just its
    estimate. One measure, one hue, no legend.

    Scaled to the interval extremes rather than to zero, because a €/m² axis
    starting at zero would compress every difference on this page to nothing.
    The axis label says so.
    """
    if not rows:
        return None
    lo = min(r["lo"] for r in rows)
    hi = max(r["hi"] for r in rows)
    pad = (hi - lo) * 0.08 or hi * 0.05
    x0, x1 = lo - pad, hi + pad
    span = (x1 - x0) or 1
    avail = W - pl - pr
    H = len(rows) * rowh + pt + pb

    def sx(v):
        return pl + (v - x0) / span * avail

    # four solid hairline ticks; dashed grids read as thresholds, which these are not
    ticks = []
    for i in range(4):
        v = x0 + span * i / 3
        ticks.append(dict(x=round(sx(v), 1), label=f"€{int(round(v, -2)):,}"))

    out = []
    for i, r in enumerate(rows):
        cy = pt + i * rowh + rowh / 2
        out.append(dict(
            label=r["label"], n=r["n"], blocks=r["blocks"],
            cy=round(cy, 1), x_lo=round(sx(r["lo"]), 1), x_hi=round(sx(r["hi"]), 1),
            cx=round(sx(r["median"]), 1),
            val=f"€{r['median']:,}",
            tip=(f"{r['label']}: median €{r['median']:,}/m², "
                 f"95% interval €{r['lo']:,} to €{r['hi']:,} "
                 f"({r['width_pct']}% of the median). "
                 f"{r['n']} listings across {r['blocks']} locations."),
            wide=r["width_pct"] >= 20))
    return dict(W=W, H=H, rows=out, ticks=ticks, x0=pl, x1=pl + avail,
                top=pt, bottom=H - pb)


def histchart(values, lo_band, hi_band, mid, bins=18, W=760, H=230, pl=52, pr=18, pt=14, pb=30):
    """Distribution of asking €/m² with the IQR band the valuation actually used shaded.
    One hue: this is magnitude, not identity. The band is the emphasis, not a second series."""
    if not values:
        return dict(W=W, H=H, bars=[], xticks=[], yticks=[], band=None, mid=None, n=0)
    lo, hi = min(values), max(values)
    step = (hi - lo) / bins or 1
    counts = [0] * bins
    for v in values:
        counts[min(int((v - lo) / step), bins - 1)] += 1
    top = max(counts) or 1
    bw = (W - pl - pr) / bins
    X = lambda v: pl + (W - pl - pr) * (v - lo) / ((hi - lo) or 1)
    bars = [dict(x=pl + i * bw + 1, y=pt + (H - pt - pb) * (1 - c / top), w=max(bw - 2, 1),
                 h=(H - pt - pb) * c / top, n=c,
                 range=f"€{lo + i * step:,.0f}–{lo + (i + 1) * step:,.0f}/m²",
                 inband=(lo + i * step) >= lo_band and (lo + (i + 1) * step) <= hi_band)
            for i, c in enumerate(counts)]
    yticks = [dict(y=pt + (H - pt - pb) * (1 - k / 2), label=f"{int(top * k / 2)}") for k in range(3)]
    xticks = [dict(x=X(lo + (hi - lo) * k / 4), label=f"€{lo + (hi - lo) * k / 4:,.0f}",
                   anchor="start" if k == 0 else ("end" if k == 4 else "middle")) for k in range(5)]
    return dict(W=W, H=H, pt=pt, pb=pb, plot_bot=H - pb, bars=bars, yticks=yticks, xticks=xticks,
                band=dict(x=X(lo_band), w=X(hi_band) - X(lo_band)), mid=X(mid), n=len(values))


def comparebars(rows, W=360, H=150, pl=8, pt=26, unit="€", suffix="/m²"):
    """Two-bar comparison (tenanted vs vacant). Emphasis form: the subject bar carries the
    hue, the reference bar is de-emphasised, so the reader sees a gap, not two categories."""
    mx = max((v for _l, v, _n in rows), default=1) or 1
    bw = (W - pl * 2 - 20) / max(len(rows), 1)
    out = []
    for i, (label, v, n) in enumerate(rows):
        h = (H - pt - 34) * v / mx
        out.append(dict(label=label, n=n, x=pl + i * (bw + 20), w=bw, y=H - 34 - h, h=h,
                        val=f"{unit}{v:,.0f}{suffix}", cx=pl + i * (bw + 20) + bw / 2,
                        emph=(i == 0)))
    return dict(W=W, H=H, bars=out, base=H - 34)


def money(v, cur="EUR"):
    return (f"€{v:,.0f}" if cur=="EUR" else f"{cur}{v:,.0f}")
app.jinja_env.globals.update(money=money, NAV=NAV)

# ---------------- web routes ----------------
@app.route("/")
def root(): return redirect(url_for("login"))

@app.route("/login")
def login(): return render_template("login.html")

@app.route("/sourcing")
def sourcing():
    q = request.args.get("q",""); op = request.args.get("op","")
    sort = request.args.get("sort", data.DEFAULT_SORT)
    if sort not in data.SORTS:
        sort = data.DEFAULT_SORT
    try:
        page = max(1, int(request.args.get("page", 1)))
    except ValueError:
        page = 1
    items, pg = data.listings(op=op, q=q, limit=24, sort=sort, page=page)
    return render_template("sourcing.html", props=items, q=q, op=op, active="sourcing",
                           pg=pg, total=data.listing_count(), sort=sort, sorts=data.SORTS,
                           crawled=data.last_crawl())

@app.route("/market")
def market():
    kpis = data.market_kpis()                                      # REAL, sourced per metric
    ask_rows = data.asking_by_district()                          # REAL: deduped listings €/m²
    ty, tc = data.tx_by_year()                                    # REAL: notarial register
    mom = data.momentum_by_district()                            # REAL: 12m vs prior 12m
    # The green line is the CEDULA D'HABITABILITAT, not the energy certificate. A notary
    # cannot execute the deed without one, so grants lead completions; the energy
    # certificate leads ADVERTS, which is a different event, and it is used on the supply
    # surfaces instead. Both series count dwellings per year in the same city, 20-35k, so
    # they share one axis and no second scale is invented.
    cy = data.cedula_yearly()
    align = dict(zip(cy["years"], cy["granted"]))
    line = linechart({"Residential transactions":(S1,[float(c) for c in tc]),
                      "Cèdules d'habitabilitat granted":(S3,[float(align.get(str(y), 0)) for y in ty])},
                     ty, unit="", trend_of="Residential transactions", trend_skip_last=1)
    stock = barchart(ask_rows, pl=168)
    # how hard is it to sell here, and where are the listings to win
    ac = data.absorption_city()
    fastest = ac["fastest"] + ac["slowest"] if ac else []
    absorb = barchart([(f"{r['barri'][:24]}", r["months"]) for r in fastest], W=760, pl=210,
                      pr=64, emph={r["barri"][:24] for r in ac["slowest"]}) if ac else None
    lead_rows = data.listing_leads()[:8]
    leads = barchart([(f"{r['barri'][:24]} ({r['listed']} listed)", r["per_listing"])
                      for r in lead_rows], W=760, pl=230, pr=64) if lead_rows else None
    mombar = barchart([(d, v) for d, v in mom], pl=168, signed=True)
    # The evolution panels. Asking and rent are drawn SEPARATELY and never joined to the
    # live crawl: the published asking series stops in 2015 and the crawl starts in
    # 2026-07, so one line across that gap would invent an eleven-year trend.
    pe = data.price_evolution()
    evo_ask = linechart({"Asking €/m²": (S1, pe["values"])}, pe["years"],
                        unit="€") if pe else None
    evo_rent = linechart({"Registered rent": (S3, pe["rent_values"])}, pe["rent_years"],
                         unit="€") if pe and pe["rent_values"] else None
    return render_template("market.html", active="market", kpis=kpis, line=line,
                           pe=pe, evo_ask=evo_ask, evo_rent=evo_rent,
                           stock=stock, mombar=mombar, s3=S3,
                           ced=data.cedula_pipeline(), absorb=absorb, leads=leads,
                           mn=data.market_notes(),
                           absorb_city=ac, lead_rows=lead_rows,
                           seq=SEQ, good=GOOD, bad=BAD, s1=S1)

@app.route("/img/<pid>/<int:idx>.jpg")
def listing_photo(pid, idx):
    """Crawler-captured thumbnail straight out of the lakehouse (no portal hotlink)."""
    blob = data.listing_photo(pid, idx) or abort(404)
    resp = app.response_class(blob, mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "public, max-age=86400"   # content-addressed by property_key
    return resp

@app.route("/img/<pid>/<int:idx>/full.jpg")
def listing_photo_full(pid, idx):
    """Full-resolution original for the lightbox, off the crawler's own disk cache."""
    blob, mime = data.listing_photo_full(pid, idx)
    if not blob:
        abort(404)
    resp = app.response_class(blob, mimetype=mime)
    resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp

@app.route("/map")
def heatmap():
    metric = request.args.get("metric", "ppm2")
    if metric not in data.MAP_METRICS:
        metric = "ppm2"
    layer = request.args.get("layer", "barri")
    op = request.args.get("op", "sale")
    return render_template("map.html", active="map", metric=metric, layer=layer, op=op,
                           metrics=data.MAP_METRICS, min_cell=data.MIN_CELL)

@app.route("/sources")
def sources():
    """'How do I list all the sources' — asked literally in the brief."""
    return render_template("sources.html", active="sources", rows=data.sources(),
                           sm=data.source_summary())

@app.route("/api/map")
def api_map():
    """Values for the choropleth. Barri and postcode are separate grains, never mixed."""
    metric = request.args.get("metric", "ppm2")
    op = request.args.get("op", "sale")
    if request.args.get("layer") == "postcode":
        rows = data.map_postcode(metric, op)
        return jsonify(layer="postcode", metric=metric, points=rows)
    cells = data.map_barri(metric, op)
    return jsonify(layer="barri", metric=metric,
                   values={str(k): v for k, v in cells.items()})

@app.route("/api/map/properties")
def api_map_properties():
    """The listings inside one shaded cell, for the map's detail panel."""
    barri = request.args.get("barri")
    pc = request.args.get("pc")
    rows = data.map_properties(barri=barri or None, postcode=pc or None,
                               transaction=request.args.get("op", "sale"))
    return jsonify(count=len(rows), exact=sum(1 for r in rows if r["exact"]), properties=rows)

@app.route("/property/<pid>")
def property_detail(pid):
    p = data.property_detail(pid) or abort(404)
    c = data.property_charts(pid)
    bench = barchart(c["bench"], W=760, pl=210, pr=64, emph={"This property"}) \
        if c and c["bench"] else None
    types = barchart([(f"{k} ({n})", v) for k, v, n in c["by_type"]], W=430, pl=140, pr=58,
                     emph={f"{k} ({n})" for k, _v, n in c["by_type"] if k == c["my_type"]}) \
        if c and c["by_type"] else None
    sizes = barchart([(f"{k} ({n})", v) for k, v, n, _m in c["by_size"]], W=430, pl=140, pr=58,
                     emph={f"{k} ({n})" for k, _v, n, m in c["by_size"] if m}) \
        if c and c["by_size"] else None
    dist = histchart(c["dist"]["values"], 0, 0, c["dist"]["subject"], W=760, H=200) if c else None
    ph = data.barri_price_history(postcode=p.get("postcode")) if p else None
    ph_line = linechart({"Asking €/m²": (S2, ph["values"])}, ph["years"], W=760, H=200,
                        unit="€") if ph and len(ph["values"]) > 1 else None
    dec = data.investment_decision(pid)
    curve = data.cut_curve()
    cuts = cutchart(curve, subject=(dec["concession"]["band"]["label"]
                                    if dec and dec.get("concession") else None)) if curve else None
    return render_template("property.html", p=p, c=c, active="sourcing", bench=bench,
                           ph=ph, ph_line=ph_line, cuts=cuts,
                           types=types, sizes=sizes, dist=dist, seq=SEQ, s1=S1, s2=S2,
                           good=GOOD, bad=BAD, comp=data.competition_set(pid),
                           dec=dec, notes=data.chart_notes(pid),
                           expl=data.price_explanation(pid))

@app.route("/alerts")
def alerts(): return render_template("alerts.html", alerts=ALERTS, active="alerts")

@app.route("/favorites")
def favorites():
    # The page ships empty and hydrates from the device. The saved SET is the only
    # user owned state in the product, so it lives in localStorage; the rows are
    # resolved server side against listings_fact so a saved card shows today's
    # price and today's verdict, not a snapshot taken when it was saved.
    return render_template("favorites.html", active="favorites")


@app.route("/api/favorites")
def api_favorites():
    keys = [k for k in request.args.get("keys", "").split(",") if k.strip()][:200]
    props = data.listings_by_keys(keys)
    if request.args.get("format") == "json":
        return jsonify(count=len(props), properties=props)
    # rendered here rather than in the browser so the saved list and the grid are
    # the same Jinja partial, not two implementations of one card
    return render_template("_cards.html", props=props)

@app.route("/valuation")
def valuation():
    pc = request.args.get("pc", "08002")
    subj = request.args.get("m2")
    v = data.acm_valuation(pc, int(subj) if subj else None)
    ch = data.acm_charts(pc)
    # a bare postcode is unreadable to anyone who does not already know Barcelona
    # by postcode, which is exactly the reader this page is for
    here = data.postcode_barris([pc]).get(str(pc), {})
    # one chart per clause of the brief: per m², per building type, per street,
    # with-tenants, and the evolution of demand over time
    dist = histchart(ch["dist"]["values"], ch["dist"]["p25"], ch["dist"]["p75"], ch["dist"]["median"])
    # dot-and-whisker replaces the bare bars: the interval is the point, and a
    # five-listing group no longer draws at the same weight as a 275-listing one
    types = dotchart(ch["type_ci"], W=430, rowh=36, pl=118, pr=74) if ch["type_ci"] else None
    streets = dotchart(ch["street_ci"], W=430, rowh=36, pl=150, pr=74) if ch["street_ci"] else None
    evo = linechart({"Residential transactions": (S1, [float(x) for x in ch["evo_tx"]])},
                    ch["evo_years"], W=760, H=230, unit="") if len(ch["evo_tx"]) > 1 else None
    ten, vac = ch["tenancy"]["city_tenanted"], ch["tenancy"]["city_vacant"]
    ten_ppm2 = comparebars([("With tenants", ten["ppm2"], ten["n"]),
                            ("Vacant", vac["ppm2"], vac["n"])]) if ten and vac else None
    ten_dom = comparebars([("With tenants", ten["dom"], ten["n"]),
                           ("Vacant", vac["dom"], vac["n"])], unit="", suffix=" days") \
        if ten and vac and ten["dom"] and vac["dom"] else None
    # Asking history for the barris this postcode actually spans, weighted by point
    # share. Read live, so a re-run of the price-series ETL widens this panel on its own.
    ph = data.barri_price_history(postcode=v["postcode"])
    ph_line = linechart({"Asking €/m²": (S2, ph["values"])}, ph["years"], W=760, H=230,
                        unit="€") if ph and len(ph["values"]) > 1 else None
    return render_template("valuation.html", here=here, active="valuation", v=v, ch=ch,
                           ph=ph, ph_line=ph_line,
                           postcodes=data.acm_postcodes(), dist=dist, types=types,
                           an=data.acm_notes(pc),
                           streets=streets, evo=evo, ten_ppm2=ten_ppm2, ten_dom=ten_dom,
                           seq=SEQ, s1=S1, s2=S2, good=GOOD, bad=BAD)

@app.route("/customer")
def customer(): return render_template("stub.html", title="Clients (CRM)", active="customer",
    note="customer_repository -> /api/v1/customer  (lead qualification, contacts)")

# ---------------- API routes (real reversed paths) ----------------
@app.route("/api/suggest")
def api_suggest():
    """Typeahead for the header search: live against the lakehouse, no static list."""
    return jsonify(q=request.args.get("q", ""), results=data.suggest(request.args.get("q", "")))

@app.route("/api/v1/mobile/properties/")
def api_props(): return jsonify(properties=PROPERTIES, count=len(PROPERTIES))
@app.route("/api/v1/mobile/properties/<pid>")
def api_prop(pid): return jsonify(BY_ID.get(pid) or abort(404))
@app.route("/api/v1/mobile/alerts-list")
def api_alerts(): return jsonify(alerts=ALERTS)
@app.route("/api/v1/mobile/favourites/items")
def api_favs():
    # Casafari's shape, our data. Folders were a CRM concept and this is not a CRM,
    # so the folder list is empty rather than populated with invented client names.
    keys = [k for k in request.args.get("keys", "").split(",") if k.strip()][:200]
    return jsonify(folders=[], items=data.listings_by_keys(keys))
@app.route("/api/v1/mobile/valuation", methods=["POST","GET"])
def api_val(): return jsonify(cf_average_asking_price=6183, cf_average_closing_price=5812,
                              asking_price_comparables=COMPARABLES)

# ---------------- Chat (GPT over the live data via local qwen3-30b) ----------------
import json as _json, re as _re, time, urllib.request as _url
LLM_URL = "http://localhost:8000/v1/chat/completions"
CHATS = {}                       # in-memory {cid: {"title", "messages":[{role,content}]}}
_seq = {"n": 0}

def _llm(messages, max_tokens=800):
    body = _json.dumps({"model": "qwen3-30b", "messages": messages,
                        "temperature": 0.3, "max_tokens": max_tokens}).encode()
    req = _url.Request(LLM_URL, body, {"content-type": "application/json"})
    with _url.urlopen(req, timeout=180) as r:
        d = _json.loads(r.read())
    txt = d["choices"][0]["message"]["content"]
    return _re.sub(r"<think>.*?</think>", "", txt, flags=_re.S).strip()

def _new_chat():
    _seq["n"] += 1
    cid = f"c{_seq['n']}"
    CHATS[cid] = {"title": "New chat", "messages": []}
    return cid

# ---- the agent: THINK (decompose) -> ACT (tool + chart) -> ground the answer ----
AGENT_SYSTEM = (
 "You are a real-estate agent specialising in data science for Barcelona, Spain.\n"
 "THINK: reason in a logical, data-driven process. Decompose the question into its parts and, for each, "
 "identify the metric, the geography grain (city / district / barri / postcode), the time window, and which "
 "figures answer it. State an assumption only when it materially changes the answer.\n"
 "ACT: answer strictly from the DATA provided below (it was queried live). Never invent a "
 "number. Lead with the figure, then one line of why. A chart has already been drawn for the user when the "
 "data is a comparison or a trend, so do NOT describe axes or say 'see chart' — just interpret it in words. "
 "If a single figure or a definition answers the question, keep it to one or two sentences.\n"
 "NAMES: never write a table, column or model name in your answer. Say 'de-duplicated portal listings', "
 "'the notarial register', 'the cadastral record' instead.\n"
 "GROUNDING: if a figure would need an unsourced feed (rent, yield, tenancy, holdings), say it is not yet "
 "sourced rather than guessing — but if the DATA holds a CLOSE substitute, give that figure first, labelled "
 "for what it is, and then name the gap. A refusal with a usable number beside it beats a bare refusal. "
 "HARD RULE: every number you write must appear verbatim in the DATA above. You may quote it, round it, or "
 "say it is not available. You may NOT construct one. If you catch yourself about to write a number you "
 "cannot point at, write 'not sourced' instead.\n"
 "HISTORY: this model now HAS some, and it is ragged, so check the window before answering about a past "
 "period. Asking EUR/m2 per barri runs 2009-2015. Registered rent runs 2007-2025 but is CITYWIDE, one "
 "figure for all of Barcelona, so never quote it for a barri or a property. Notarial transactions run "
 "2021-2026. The live asking crawl starts 2026-07. Between 2016 and 2025 there is no barri-level asking "
 "figure at all, so a sentence like 'up from EUR X in 2021' is still fabricated. Say which window a "
 "figure comes from whenever you quote one, and never join two series across a gap as if they were one "
 "line: they are different measurements. "
 "When the DATA carries a fitted TREND, state its direction and rate in the "
 "answer (it is drawn on the chart as a dashed line) and never treat a bin marked PARTIAL as a full period. "
 "No markdown headings; answer in under 80 words. /no_think")

TOOLS = {
 "prices_by_district": "median asking EUR/m2 for each of the 10 districts (bar)",
 "momentum": "demand momentum %% (last 12m vs prior 12m) per district (diverging bar)",
 "transactions_trend": "residential notarial transactions per year, TOTAL only, no split by "
                       "building type (line)",
 "stock_by_type": "how the market splits by BUILDING TYPE — flats vs houses vs penthouses vs "
                  "studios: counts, median EUR/m2, median size, median days on market. Use this "
                  "for any 'apartments vs houses' question (bar)",
 "prospecting": "WHERE TO WIN LISTINGS and HOW HARD stock is to sell: months of inventory per "
                "barri (live stock over realised transactions) and listing prospects per rival "
                "listing (cedules expiring or in process). Use for 'where should I prospect', "
                "'where should I farm', 'how hard is it to sell in X', 'which areas move "
                "fastest', 'where is there too much competition' (bar)",
 "demand_intent": "LEADING indicator of supply and demand: energy certificates filed per "
                  "postcode, which by law precede any sale or rental listing and state which "
                  "of the two they are for. Use for anything about where the market is HEADING, "
                  "future supply, sell intent, rent intent, which zips are heating up or cooling, "
                  "or demand by area (bar)",
 "seller_behaviour": "WHAT SELLERS ACTUALLY CONCEDED: how often an asking price is cut and by "
                     "how much, by how long the listing has been on the market. Use for "
                     "'how much will they come down', 'what discount can I negotiate', 'do "
                     "sellers cut', 'how much off asking', 'is there room to negotiate', "
                     "'what happens if it has sat for months' (bar)",
 "valuation": "ACM valuation for a postcode; needs postcode like 08002",
 "overview": "headline market KPIs (no chart)",
 "price_history": "how asking prices and rents have MOVED over the years: citywide asking "
                  "EUR/m2 per year 2009-2015 and registered contract rent 2007-2025. Use "
                  "for 'evolution', 'since 2009', 'over the last decade', 'how have prices "
                  "changed', 'is rent rising' (line)",
 "none": "no data tool needed; answer from the market context",
}

# TOOLS keys are the router's vocabulary and the model reads them. The reasoning trail is
# read by a client, so the step shows what was looked up, not which function ran.
TOOL_LABEL = {
 "prices_by_district": "asking prices by district",
 "momentum": "demand momentum by district",
 "transactions_trend": "transactions per year",
 "stock_by_type": "the market by building type",
 "prospecting": "where to win listings, and how hard stock is to sell",
 "demand_intent": "forming supply and sale intent by postcode",
 "seller_behaviour": "what sellers actually conceded off their asking price",
 "valuation": "a postcode valuation",
 "overview": "the headline market figures",
 "price_history": "how prices and rents have moved over the years",
 "none": "nothing — answering from the standing market picture",
}

def _bar_svg(ch, title, seq=SEQ, signed=False):
    g = f'<line class="grid" x1="{ch["zero"]}" x2="{ch["zero"]}" y1="4" y2="{ch["H"]-4}"/>' if signed else ""
    for r in ch["rows"]:
        col = (GOOD if r.get("pos") else BAD) if signed else seq
        g += (f'<rect x="{r["x"]:.1f}" y="{r["y"]}" width="{r["w"]:.1f}" height="26" rx="5" fill="{col}">'
              f'<title>{r["label"]}: {r["val"]}</title></rect>'
              f'<text class="barcat" x="{ch["x0"]-12}" y="{r["cy"]}" text-anchor="end" dominant-baseline="middle">{r["label"]}</text>'
              f'<text class="barlabel" x="{r["tx"]:.1f}" y="{r["cy"]}" text-anchor="{r.get("anchor","start")}" dominant-baseline="middle">{r["val"]}</text>')
    return (f'<div class="chartcard"><div class="charthead"><div class="ct">{title}</div></div>'
            f'<svg viewBox="0 0 {ch["W"]} {ch["H"]}" preserveAspectRatio="xMidYMid meet">{g}</svg></div>')

def _line_svg(line, title):
    g = ""
    for t in line["yticks"]:
        g += f'<line class="grid" x1="58" x2="{line["W"]-70}" y1="{t["y"]:.1f}" y2="{t["y"]:.1f}"/><text class="axis" x="52" y="{t["y"]+4:.1f}" text-anchor="end">{t["label"]}</text>'
    for t in line["xticks"]:
        g += f'<text class="axis" x="{t["x"]:.1f}" y="{line["H"]-8}" text-anchor="middle">{t["label"]}</text>'
    tr = line.get("trend")
    if tr:                                   # drawn under the data so the series stays dominant
        g += (f'<polyline points="{tr["pts"]}" fill="none" stroke="{SEQ}" stroke-width="2" '
              f'stroke-dasharray="6 5" opacity=".5"/>')
    for p in line["plines"]:
        g += f'<polyline points="{p["pts"]}" fill="none" stroke="{p["color"]}" stroke-width="2.5" stroke-linejoin="round"/><circle cx="{p["end_x"]:.1f}" cy="{p["end_y"]:.1f}" r="4" fill="{p["color"]}"/><text class="endlab" x="{p["end_x"]+9:.1f}" y="{p["end_y"]+4:.1f}">{p["end_val"]}</text>'
    legend = (f'<div class="legend"><span class="lg"><i style="background:{S1}"></i>actual</span>'
              f'<span class="lg"><i class="lgline"></i>{tr["label"]}</span></div>') if tr else ""
    return (f'<div class="chartcard"><div class="charthead"><div class="ct">{title}</div>{legend}</div>'
            f'<svg viewBox="0 0 {line["W"]} {line["H"]}" preserveAspectRatio="xMidYMid meet">{g}</svg></div>')

def _route(question):
    spec = "\n".join(f"- {k}: {v}" for k, v in TOOLS.items())
    sys = ('Choose ONE tool to answer the question. Reply with ONLY compact JSON, e.g. '
           '{"tool":"prices_by_district"} or {"tool":"valuation","postcode":"08002"} or {"tool":"none"}. '
           "Tools:\n" + spec + "\n/no_think")
    try:
        out = _llm([{"role": "system", "content": sys}, {"role": "user", "content": question}], max_tokens=60)
        j = _json.loads(_re.search(r"\{.*\}", out, _re.S).group(0))
        return j.get("tool", "none"), j.get("postcode")
    except Exception:
        return "none", None

def _run_tool(tool, postcode, question):
    if tool == "prices_by_district":
        rows = data.asking_by_district()
        return ("Median asking EUR/m2 by district: " + ", ".join(f"{d} {v}" for d, v in rows),
                _bar_svg(barchart(rows, pl=176), "Median asking €/m² by district"))
    if tool == "momentum":
        rows = data.momentum_by_district()
        return ("Demand momentum (12m vs prior 12m) by district: " + ", ".join(f"{d} {v}%" for d, v in rows),
                _bar_svg(barchart([(d, v) for d, v in rows], pl=176, signed=True), "Demand momentum by district", signed=True))
    if tool == "transactions_trend":
        ty, tc = data.tx_by_year()
        cy = data.cedula_yearly()
        align = dict(zip(cy["years"], cy["granted"]))
        intent = [float(align.get(str(y), 0)) for y in ty]
        line = linechart({"Transactions": (S1, [float(c) for c in tc]),
                          "Cèdules granted": (S3, intent)}, ty, unit="",
                         trend_of="Transactions", trend_skip_last=1)   # newest year is YTD
        t = line.get("trend")
        # the newest year is year-to-date; without saying so the model reports it as a full year
        txt = (f"Residential transactions per year (note: {ty[-1]} is PARTIAL, year-to-date; the last "
               f"COMPLETE year is {ty[-2] if len(ty) > 1 else ty[-1]}): "
               + ", ".join(f"{y}:{c}" for y, c in zip(ty, tc)))
        if t:
            txt += (f". Fitted TREND over the {t['n']} complete years: {t['slope']:+,.0f} per year "
                    f"({t['pct']:+.1f}%/yr), R2 {t['r2']:.2f} ({t['direction']}); the partial year is "
                    f"excluded from the fit.")
        txt += (". The chart also carries CEDULES D'HABITABILITAT GRANTED per year (green): "
                + ", ".join(f"{y}:{int(v):,}" for y, v in zip(ty, intent) if v)
                + ". A notary cannot execute the deed without one, so grants LEAD completions. "
                  "This is NOT the energy certificate, which is required to advertise rather than "
                  "to complete and leads listings instead of deeds.")
        return (txt, _line_svg(line, "Residential transactions per year"))
    if tool == "seller_behaviour":
        curve = data.cut_curve()
        if not curve:
            return ("No archive of resolved listings is loaded, so what sellers conceded is "
                    "unavailable. Say so rather than estimating.", "")
        usable = [b for b in curve if b["usable"]]
        pooled = (sum(b["n_cuts"] for b in curve) / sum(b["n"] for b in curve) * 100)
        long = [b for b in curve if b["lo"] >= 30]
        txt = ("WHAT SELLERS ACTUALLY CONCEDED — the only figures in this model taken from what a "
               "seller DID rather than what they asked, from listings watched repeatedly between "
               "2015 and 2024. Read by HOW LONG the listing was under observation: "
               + "; ".join(f"{b['label']}: {b['n_cuts']} of {b['n']} cut ({b['p_cut']}%), median "
                           f"cut {b['med_cut']}%" for b in usable)
               + f". Stock watched under a week shows almost nothing ({curve[0]['n_cuts']} of "
                 f"{curve[0]['n']}) because nobody cuts in three days, NOT because those sellers "
                 f"hold firm — never quote that band as a rate. This is why a single pooled figure "
                 f"is wrong: pooled across every window only {pooled:.1f}% of sellers ever cut, "
                 f"while among stock watched a month or more it is "
                 f"{sum(b['n_cuts'] for b in long) / sum(b['n'] for b in long) * 100:.1f}%. "
                 f"The cut also DEEPENS the longer stock sits: "
               + ", ".join(f"{b['med_cut']}% at {b['label']}" for b in long if b["usable"])
               + ". EVERY RATE HERE IS A FLOOR: each listing was watched for part of its life and "
                 "not all of it, so say 'at least' and never state it as the true rate. The dense "
                 "years are 2019 to 2021, so it is a prior about how sellers behave and not a "
                 "forecast of what any one seller will do. It carries no closing prices: a cut is "
                 "a move in the ASK, never an achieved sale. Describe the source as listings "
                 "TRACKED REPEATEDLY over past years, never as the live listing corpus: these are "
                 "resolved listings from 2015-2024, not the stock currently on the market.")
        ch = cutchart(curve, W=700, pl=170, pr=230)
        g = ""
        for r in ch["rows"]:
            g += (f'<rect x="{r["x"]:.1f}" y="{r["y"]}" width="{r["w"]:.1f}" height="26" rx="5" '
                  f'fill="{SEQ}" fill-opacity="{0.18 if r["thin"] else 0.85}">'
                  f'<title>{r["label"]}: {r["val"]}</title></rect>'
                  f'<text class="barcat" x="{ch["x0"]-12}" y="{r["cy"]}" text-anchor="end" '
                  f'dominant-baseline="middle">{r["label"]}</text>'
                  f'<text class="barlabel" x="{r["tx"]:.1f}" y="{r["cy"]}" '
                  f'dominant-baseline="middle">{r["val"]}</text>')
        return (txt, f'<div class="chartcard"><div class="charthead"><div class="ct">'
                     f'What sellers conceded, by time under observation</div></div>'
                     f'<svg viewBox="0 0 {ch["W"]} {ch["H"]}" preserveAspectRatio="xMidYMid meet">'
                     f'{g}</svg></div>')
    if tool == "price_history":
        e = data.price_evolution()
        if not e:
            return ("No historical series is loaded, so any figure for a past year is "
                    "unavailable. Say so rather than estimating.", "")
        line = linechart({"Asking €/m²": (S1, e["values"])}, e["years"], unit="€")
        return (data._history_line(), _line_svg(line, "Asking €/m² per year"))
    if tool == "prospecting":
        a = data.absorption_city()
        leads = data.listing_leads()
        top = leads[:8]
        txt = (f"WHERE TO WIN LISTINGS AND HOW FAST STOCK MOVES. Citywide absorption is "
               f"{a['months']} months of inventory ({a['listings']:,} listings against "
               f"{a['tx12m']:,} transactions in 12 months); balanced is 5-6 months, below that "
               f"the seller sets terms and above it the buyer does. Fastest-clearing barris: "
               + ", ".join(f"{r['barri']} {r['months']}mo" for r in a["fastest"])
               + ". Slowest: " + ", ".join(f"{r['barri']} {r['months']}mo" for r in a["slowest"])
               + ". PROSPECTING, from cedules d'habitabilitat that expire within 12 months or are "
                 "in process (a cedula is legally required to sell, so an expiring one is an owner "
                 "who must act), divided by the listings already competing there: "
               + "; ".join(f"{r['barri']} {r['per_listing']} per rival listing ({r['expiring']} "
                           f"expiring, {r['in_process']} in process, {r['listed']} listed, "
                           f"{r['months']}mo inventory)" for r in top)
               + ". Read the two together and say so: a barri can be rich in prospects and still "
                 "slow to clear, and that is a different pitch. No owner is named anywhere in this "
                 "data. Also note that pricing above peers does NOT predict time on market here, so "
                 "never advise a price cut as a route to a faster sale.")
        return (txt, _bar_svg(barchart([(f"{r['barri'][:26]} ({r['months']}mo)", r["per_listing"])
                                        for r in top], pl=230),
                              "Listing prospects per rival listing"))
    if tool == "demand_intent":
        p = data.demand_pipeline()
        rows = data.intent_by_postcode()
        top = rows[:8]
        txt = ("LEADING SUPPLY/DEMAND SIGNAL from energy certificates (Catalonia requires one "
               f"BEFORE a dwelling can be advertised, and it states sale or rent). Data to {p['latest']}. "
               f"Last 90 days: {p['sale90']:,} filed with SALE intent ({p['sale_delta']:+.1f}% vs the "
               f"prior 90 days) and {p['rent90']:,} with RENT intent. Against {p['listed']:,} listings "
               f"on the market now, that is {p['ratio']} sale-intent filings per live listing citywide. "
               f"Realised demand for context: {p['tx_recent']:,} notarial transactions in the last 12 "
               f"months ({p['tx_delta']:+.1f}% vs prior 12). "
               "Postcodes where intent is forming FASTEST relative to what has actually surfaced: "
               + "; ".join(f"{r['postcode']} ratio {r['ratio']} ({r['sale_intent']} filings vs "
                           f"{r['listed']} listed, median EUR{r['ppm2']:,}/m2)" for r in top if r['ppm2'])
               + ". A HIGH ratio means supply is forming faster than it has reached the portals, which "
                 "is a buyer's early warning and a seller's reason to move first. A LOW ratio in an "
                 "expensive postcode means little new supply is coming. Do NOT state a lead time in "
                 "days or weeks: the filing-to-listing lag is not measured in this data.")
        return (txt, _bar_svg(barchart([(f"{r['postcode']} ({r['listed']} listed)", r["ratio"])
                                        for r in top], pl=176), "Sale-intent filings per live listing"))
    if tool == "stock_by_type":
        pc = postcode or (_re.search(r"\b(08\d{3})\b", question) or [None, None])[1]
        s = data.stock_by_type("sale", pc)
        if not s["rows"]:
            return ("No building-type split available for that filter.", "")
        where = f" at postcode {pc}" if pc else " in Barcelona"
        txt = ("ANSWER WITH THESE NUMBERS. Split of the market by BUILDING TYPE"
               f"{where}, {s['total']:,} listings on the market today: "
               + "; ".join(f"{k} {n:,} listings, median EUR{p:,}/m2, {m2} m2"
                           + (f", {d}d on market" if d else "") for k, n, p, m2, d in s["rows"])
               + ". Label them as listings currently on the market, which is what they are. "
                 "Then add ONE short clause at the end: completed SALES split by flat/house is "
                 "not sourced, because the notarial series splits only residential vs office. "
                 "Do NOT refuse the question — the figures above are the answer, with that caveat.")
        return (txt, _bar_svg(barchart([(f"{k} ({n:,})", p) for k, n, p, _m, _d in s["rows"]],
                                       pl=176), f"Median €/m² by building type{where}"))
    if tool == "valuation":
        pc = (postcode or (_re.search(r"\b(08\d{3})\b", question) or [None, "08002"])[1])
        try:
            v = data.acm_valuation(pc)
        except Exception:
            return (f"No valuation data for postcode {pc}.", "")
        txt = (f"Postcode {v['postcode']} (subject {v['subject_m2']} m2): estimate EUR {v['estimate']:,}, "
               f"range {v['low']:,}-{v['high']:,}, median EUR{v['median_ppm2']}/m2, N={v['n_comps']} comps, "
               f"confidence {v['confidence']} (CoV {v['cov']}%), asking/cadastral {v['ratio']}x.")
        rows = [(d["barri"], d["cadastral"]) for d in v["span"]] or [("comps", v["median_ppm2"])]
        return txt, _bar_svg(barchart([(v["postcode"], v["median_ppm2"])] + rows, pl=176), f"€/m²: asking vs cadastral · {v['postcode']}")
    if tool == "overview":
        return ("; ".join(f"{k['label']}={k['value']}" for k in data.market_kpis()), "")
    return "", ""

@app.route("/chat")
def chat():
    cid = request.args.get("c")
    if cid not in CHATS:
        cid = next(iter(reversed(list(CHATS))), None) or _new_chat()
    convs = [dict(id=k, title=v["title"]) for k, v in reversed(list(CHATS.items()))]
    return render_template("chat.html", active="chat", cid=cid, convs=convs,
                           messages=CHATS[cid]["messages"])

@app.route("/chat/new")
def chat_new():
    return redirect(url_for("chat", c=_new_chat()))

_UNSOURCED = ("not sourced", "not yet sourced", "not available", "isn't available",
              "is not available", "no data for", "cannot be answered", "not in the current data")


def _unsourced(reply):
    """True only for a BARE refusal. An answer that carries real figures and adds a caveat
    keeps its chart — withholding it there would hide the numbers the user asked for."""
    r = reply.lower()
    if not any(p in r for p in _UNSOURCED):
        return False
    return len(_re.findall(r"\d[\d,.]*", r)) < 2


def _llm_stream(messages, max_tokens=800):
    """Token-by-token from the local qwen3-30b, so the answer appears as it is written."""
    body = _json.dumps({"model": "qwen3-30b", "messages": messages, "temperature": 0.3,
                        "max_tokens": max_tokens, "stream": True}).encode()
    req = _url.Request(LLM_URL, body, {"content-type": "application/json"})
    with _url.urlopen(req, timeout=300) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                return
            try:
                delta = _json.loads(payload)["choices"][0].get("delta", {}).get("content")
            except Exception:
                continue
            if delta:
                yield delta


@app.route("/chat/stream")
def chat_stream():
    """The agent thinking out loud: each step is emitted as it completes, then the answer
    streams in token by token. EventSource, so no polling and no waiting in silence."""
    cid = request.args.get("c")
    msg = (request.args.get("message") or "").strip()

    def sse(event, payload):
        return f"event: {event}\ndata: {_json.dumps(payload)}\n\n"

    def run():
        nonlocal cid
        if cid not in CHATS:
            cid = _new_chat()
        conv = CHATS[cid]
        conv["messages"].append({"role": "user", "content": msg})
        if conv["title"] == "New chat":
            conv["title"] = (msg[:40] or "New chat")
        yield sse("step", dict(k="read", t="Reading the question",
                              d="decomposing into metric, geography grain and time window"))

        t0 = time.monotonic()
        tool, pc = _route(msg)
        yield sse("step", dict(k="route", t=f"Looking up: {TOOL_LABEL.get(tool, tool)}",
                              d=TOOLS.get(tool, ""), ms=int((time.monotonic() - t0) * 1000)))

        t1 = time.monotonic()
        data_text, chart = _run_tool(tool, pc, msg)
        if data_text:
            yield sse("step", dict(k="query", t="Queried the live Barcelona data",
                                  d=data_text[:260] + ("…" if len(data_text) > 260 else ""),
                                  ms=int((time.monotonic() - t1) * 1000)))
        else:
            yield sse("step", dict(k="query", t="No tool needed",
                                  d="answering from the standing market context"))
        if chart:
            yield sse("step", dict(k="chart", t="Chart drawn", d="rendered server-side as SVG"))

        ctx = ("\n\nDATA (live):\n" + data_text) if data_text else ("\n\n" + data.chat_context(msg))
        # The forward-looking signal rides along with EVERY answer, not only when the router
        # happens to pick the demand tool. "Is this a good time to sell" routes to valuation,
        # and without this the model had the price but no idea what supply was forming.
        if data_text:
            ctx += "\n\n" + data._intent_line()
            # Rides along with EVERY answer, for the same reason the forward signal does.
            # chat_context is only consulted when NO tool fires, so putting the history
            # there alone meant it reached none of the tool-routed questions, which is
            # most of them. "How have prices evolved" routes to the transaction tool and
            # would have been answered with volumes while the price series sat unread.
            ctx += "\n\n" + data._history_line()
        wire = [{"role": "system", "content": AGENT_SYSTEM + ctx}] + \
               [{"role": m["role"], "content": m["content"]} for m in conv["messages"][-6:]]
        yield sse("step", dict(k="llm", t="Grounding the answer",
                              d="runs on site, nothing leaves the building · forward supply signal attached"))

        t2, acc = time.monotonic(), []
        try:
            for piece in _llm_stream(wire):
                acc.append(piece)
                yield sse("token", dict(v=piece))
        except Exception as e:
            acc.append(f"(local LLM unavailable: {e})")
            yield sse("token", dict(v=acc[-1]))
        reply = _re.sub(r"<think>.*?</think>", "", "".join(acc), flags=_re.S).strip()
        # A chart is shown when the TOOL returned data for the question, which is a fact
        # about the query, not about how the model worded its sentence. An earlier version
        # sniffed the prose for "not sourced" and dropped the chart whenever the answer
        # carried a caveat — so the same question kept or lost its chart depending on
        # phrasing. Questions with nothing behind them route to "none" and get no chart
        # anyway; a chart that does not fit the question is a ROUTING bug, fixed there.
        conv["messages"].append({"role": "assistant", "content": reply, "chart": chart})
        yield sse("done", dict(chart=chart, title=conv["title"], cid=cid, tool=tool,
                              ms=int((time.monotonic() - t2) * 1000)))

    return app.response_class(run(), mimetype="text/event-stream",
                              headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


LISTING_SYSTEM = (
 "You are a real-estate analyst answering about ONE specific property for a buyer who buys and "
 "sells individual residential assets, often tenanted.\n"
 "THINK: the property's own figures are in the FACTS below, and so is the market it sits in. "
 "Compare like with like: the size band and building type at its postcode, not the city average.\n"
 "ACT: answer strictly from those FACTS, lead with the number, then one line of why.\n"
 "ARITHMETIC: every gap, ratio and required discount is PRE-COMPUTED in the FACTS. Quote those "
 "figures verbatim. Do NOT derive your own percentages — computing them yourself is where the "
 "wrong numbers come from. If the exact percentage you want is not listed, describe the "
 "comparison in words instead of inventing a figure.\n"
 "GROUNDING: rent, yield and closing prices are not sourced — say so if asked rather than estimating. "
 "Asking prices are asks, never treat them as achieved. No markdown headings; under 90 words. /no_think")


@app.route("/chat/listing")
def chat_listing():
    """Per-listing analyst: same streaming reasoning, context narrowed to one asset."""
    pk = request.args.get("pk", "")
    msg = (request.args.get("message") or "").strip()

    def sse(event, payload):
        return f"event: {event}\ndata: {_json.dumps(payload)}\n\n"

    def run():
        yield sse("step", dict(k="read", t="Reading the question",
                              d="scoped to this property, not the city"))
        t0 = time.monotonic()
        ctx = data.listing_context(pk)
        if not ctx:
            yield sse("token", dict(v="That listing is not in the data."))
            yield sse("done", dict(chart="", ms=0))
            return
        yield sse("step", dict(k="query", t="Loaded this property and its comparables",
                              d=f"{len(ctx.splitlines())} grounded facts: own figures, postcode "
                                f"comps, size band, building type, ACM valuation, tenanted benchmark",
                              ms=int((time.monotonic() - t0) * 1000)))
        yield sse("step", dict(k="llm", t="Grounding the answer",
                              d="runs on site, nothing leaves the building"))
        wire = [{"role": "system", "content": LISTING_SYSTEM + "\n\nFACTS:\n" + ctx},
                {"role": "user", "content": msg}]
        t1, acc = time.monotonic(), []
        try:
            for piece in _llm_stream(wire):
                acc.append(piece)
                yield sse("token", dict(v=piece))
        except Exception as e:
            yield sse("token", dict(v=f"(local LLM unavailable: {e})"))
        yield sse("done", dict(chart="", ms=int((time.monotonic() - t1) * 1000)))

    return app.response_class(run(), mimetype="text/event-stream",
                              headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/chat/send", methods=["POST"])
def chat_send():
    cid = request.json.get("c")
    msg = (request.json.get("message") or "").strip()
    if cid not in CHATS:
        cid = _new_chat()
    conv = CHATS[cid]
    conv["messages"].append({"role": "user", "content": msg})
    if conv["title"] == "New chat":
        conv["title"] = (msg[:40] or "New chat")
    tool, pc = _route(msg)                                  # THINK: pick a data tool
    data_text, chart = _run_tool(tool, pc, msg)             # ACT: query lakehouse + draw chart
    ctx = ("\n\nDATA (live):\n" + data_text) if data_text else ("\n\n" + data.chat_context(msg))
    wire = [{"role": "system", "content": AGENT_SYSTEM + ctx}] + \
           [{"role": m["role"], "content": m["content"]} for m in conv["messages"][-6:]]
    try:
        reply = _llm(wire)
    except Exception as e:
        reply = f"(local LLM unavailable: {e})"
    conv["messages"].append({"role": "assistant", "content": reply, "chart": chart})
    return jsonify(reply=reply, chart=chart, tool=tool, title=conv["title"], cid=cid)

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8500, debug=False, threaded=True)
