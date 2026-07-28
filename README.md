# BRI, Barcelona Real Estate Intelligence

A locally run real estate intelligence app for Barcelona. It reads the canonical RE model in
the Deathstar-Lakehouse (Bartholdi tenant) and answers, per postal code, per square metre and
per building type, what a buyer of individual residential assets needs to decide.

Shaped from the decompiled Casafari AI mobile app: real API paths (`/api/v1/mobile/...`), real
data model field names, and the "one property, many sources" de-duplication. The UI is a
reconstruction, not the original Dart. Every figure it shows is live from the lakehouse.

## What it answers

The requirements come from the client brief captured in `Bartholdi.conversations` (voice memo,
2026-07-28) and the `Bartholdi Real Estate Case` thread in `Bartholdi.whatsapp_live`:

* evolution of pricing
* per postal code
* per square metre
* per type of building
* per street
* for stock bought with tenants in place
* residential plus small office, Barcelona first

Each of those is a panel on the ACM page and a chart on every property page. Nothing on screen
is decorative.

## Pages

* **Sourcing**, the deduped listing grid with crawler captured photos and live filters
* **Market**, headline KPIs, asking prices by district, demand momentum
* **ACM**, comparative market analysis at postcode grain: distribution of asking prices with
  the middle 50% band used for the estimate, medians by building type and by street, the
  tenanted versus vacant gap, and the evolution of realised demand
* **Property**, one asset against its own market: benchmark bars, type and size band medians,
  where its ask sits in the postcode distribution, a full resolution photo lightbox, and a
  per listing analyst
* **Chat**, an agent over the live data that shows its reasoning as it works and streams the
  answer token by token from a local qwen3-30b

## Architecture

* `webapp/app.py`, Flask routes, server side SVG chart geometry, the agent and its tools
* `webapp/data.py`, read only access to the lakehouse. Never writes.
* `webapp/templates/`, Jinja pages
* `webapp/static/css/app.css`, the whole design system

Charts are rendered server side as SVG, so a page is one request with no client charting
library. The agent streams over SSE: each reasoning step is emitted as it completes, then
tokens as they are generated.

### Grounding rules that are load bearing

These are encoded in the code, not just documented, because getting them wrong puts a wrong
number in front of a client:

* the newest time bin is partial, so it is excluded from every fitted trendline
* the notarial transaction panel writes suppressed small cells as zero rather than null, so a
  zero there means unreported. Series are shown per reporting barri to stop a reporting gap
  reading as a market crash
* cadastral value is frozen by law, roughly one percent in eight years, so it is a rank and
  never plotted as a trajectory
* asking prices are asks. Rent, yield, tenancy terms and closing prices are not sourced, and
  the agent says so instead of estimating
* every ratio the per listing analyst quotes is precomputed in Python. The model quotes, it
  does not divide.

## Running it

    ~/reversing/bri/.venv/bin/python webapp/app.py     # http://127.0.0.1:8500

Needs the Deathstar-Lakehouse Bartholdi tenant on disk and a local vLLM serving `qwen3-30b`
on `:8000` for the chat. Söhne is a licensed font and is not in the repo; drop the files into
`webapp/static/fonts/` locally or let the CSS fall back to the system stack.

## Data

Upstream of this app, `barcelona-re` crawls the portals into `listing_observation` and builds
the deduped `listings_fact`. This repo only reads.

Tables used: `listings_fact`, `listing_observation`, `listing_image`, `re_catalog`,
`re_dim_geography`, `re_postcode_barri`, `re_fact_barri_signal`, `re_barri_master`,
`re_transactions`.

## The decompilation

`INVENTORY.md` records what the teardown of `com.casafari.app` v1.4.0 established: it is a
Flutter build, business logic is AOT compiled Dart, the release is not symbol obfuscated, so
the file tree, REST surface and config were recoverable. The binaries themselves are not
tracked here.
