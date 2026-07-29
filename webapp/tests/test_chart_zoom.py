"""Real-browser check of chart enlarging.

Not a unit test. The claim is that a click produces a bigger, still-readable chart,
and only a browser can answer that: it needs real layout, a real pointer and a real
touch screen. Runs the same script at desktop and phone width.

Needs playwright, which the app venv does not carry. Start the app, then:

    /mnt/projects/dev/crm/.venv/bin/python tests/test_chart_zoom.py
"""
import sys
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8500"
fails = []

def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}: got {got} want {want}")
    if not ok: fails.append(name)

with sync_playwright() as pw:
    b = pw.chromium.launch()

    for label, vp, mobile in [("desktop", {"width":1400,"height":900}, False),
                              ("phone",   {"width":390,"height":844},  True)]:
        ctx = b.new_context(viewport=vp, is_mobile=mobile, has_touch=mobile)
        pg = ctx.new_page()
        errs = []
        pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
        pg.on("pageerror", lambda e: errs.append(str(e)))

        print(f"\nMarket · enlarge a chart · {label}")
        pg.goto(f"{BASE}/market", wait_until="networkidle")
        cards = pg.locator(".main .chartcard")
        n = cards.count()
        check("chartcards on the page", n > 4, True)

        # every SVG card gets a control, and only SVG cards
        svg_cards = pg.locator(".main .chartcard:has(svg)").count()
        check("every svg card has an enlarge control",
              pg.locator(".main .chartcard .cx-btn").count(), svg_cards)

        first = pg.locator(".main .chartcard:has(svg)").first
        small = first.locator("svg").first.bounding_box()["width"]
        first.locator("svg").first.click(position={"x":20,"y":20})
        pg.wait_for_selector(".cx:not([hidden])", timeout=3000)
        big = pg.locator(".cx-shell .chartcard svg").first.bounding_box()["width"]
        check("overlay opened", pg.locator(".cx-shell svg").count() >= 1, True)
        check(f"enlarged is wider than inline ({small:.0f} -> {big:.0f})", big > small * 1.15, True)
        check("the page keeps its cards while the overlay is open", cards.count(), n)
        check("only one card in the overlay", pg.locator(".cx-shell .chartcard").count(), 1)
        check("the clone carries its reading",
              pg.locator(".cx-shell .note, .cx-shell .implic").count() >= 1, True)

        # Esc closes and leaves nothing behind
        pg.keyboard.press("Escape")
        pg.wait_for_selector(".cx", state="hidden", timeout=3000)
        check("overlay emptied on close", pg.locator(".cx-shell *").count(), 0)
        check("page still intact after close", cards.count(), n)

        # the crosshair binder must work on the clone, not just the page copy
        line = pg.locator(".main .chartcard.line-card").first
        line.locator("svg.line").click(position={"x":20,"y":20})
        pg.wait_for_selector(".cx:not([hidden])", timeout=3000)
        svg = pg.locator(".cx-shell svg.line").first
        bb = svg.bounding_box()
        px, py = bb["x"] + bb["width"]*0.6, bb["y"] + bb["height"]*0.5
        if mobile:
            check("clone opens with no inherited crosshair",
                  pg.locator(".cx-shell svg.line .cross").evaluate("e => e.style.display"), "none")
            # the enlarged card is wider than the phone on purpose, so an absolute
            # coordinate can land off-screen; tap the element and let it scroll itself in
            svg.tap()
        else:
            pg.mouse.move(px, py)
        pg.wait_for_timeout(150)
        tip = pg.locator(".cx-shell .tip")
        check("crosshair tooltip works on the clone", tip.is_visible(), True)
        txt = tip.inner_text()
        check("tooltip carries a value", len(txt) > 5, True)
        print(f"  note  tooltip reads: {txt.replace(chr(10),' | ')[:80]}")
        check("crosshair line drawn by this read", pg.locator(".cx-shell svg.line .cross").evaluate(
              "e => e.style.display"), "block")

        # backdrop click closes
        pg.mouse.click(5, 5)
        pg.wait_for_selector(".cx", state="hidden", timeout=3000)
        check("backdrop click closes", pg.locator(".cx").is_hidden(), True)

        # the currency must survive into the tooltip: the old market copy stripped it
        if label == "desktop":
            pg.goto(f"{BASE}/market", wait_until="networkidle")
            ask = pg.locator(".chartcard.line-card").nth(1)
            if ask.count():
                s = ask.locator("svg.line").first
                s.scroll_into_view_if_needed()
                bb = s.bounding_box()
                pg.mouse.move(bb["x"] + bb["width"]*0.5, bb["y"] + bb["height"]*0.5)
                pg.wait_for_timeout(150)
                t = ask.locator(".tip").inner_text()
                print(f"  note  asking-€/m² tooltip: {t.replace(chr(10),' | ')[:70]}")
                check("currency survives into the tooltip", "€" in t, True)

        check("no javascript errors", errs, [])
        ctx.close()

    # a table-only chartcard must not offer to enlarge
    print("\nSources · a table is not a chart")
    pg = b.new_page()
    pg.goto(f"{BASE}/sources", wait_until="networkidle")
    tables = pg.locator(".chartcard:not(:has(svg))").count()
    check("table cards exist", tables > 0, True)
    check("no enlarge control on a table card",
          pg.locator(".chartcard:not(:has(svg)) .cx-btn").count(), 0)

    print("\nProperty · the price line gained the crosshair it never had")
    pg.goto(f"{BASE}/property/3cd3d8f8ea76faa2a5928d25", wait_until="networkidle")
    lc = pg.locator(".chartcard.line-card")
    if lc.count():
        lc.first.locator("svg.line").scroll_into_view_if_needed()
        bb = lc.first.locator("svg.line").bounding_box()
        pg.mouse.move(bb["x"] + bb["width"]*0.5, bb["y"] + bb["height"]*0.5)
        pg.wait_for_timeout(150)
        check("tooltip appears on the property line chart",
              lc.first.locator(".tip").is_visible(), True)
    b.close()

print("\n" + "="*60)
print("all checks passed" if not fails else f"{len(fails)} FAILING: {fails}")
sys.exit(1 if fails else 0)
