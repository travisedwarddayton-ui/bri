"""Real-browser check of the observed-concession panel.

Every branch of the read has a listing behind it: a stage with enough evidence, a stage
with too little, a listing that needs no concession at all, and one in between. Checked at
desktop and phone width, and inside the enlarge overlay.

Needs playwright, which the app venv does not carry. Start the app, then:

    /mnt/projects/dev/crm/.venv/bin/python tests/test_concession_ui.py
"""
import sys
from playwright.sync_api import sync_playwright
B="http://127.0.0.1:8500"; fails=[]
def check(n,g,w):
    ok=g==w; print(f"  {'PASS' if ok else 'FAIL'}  {n}: got {g} want {w}")
    if not ok: fails.append(n)
CASES=[("three to twelve months","3cd3d8f8ea76faa2a5928d25"),
       ("under a week (thin)","8b9f18edcc3952861f421ba6"),
       ("over a year (no cut needed)","b5dd4af7d1d0d43af5c194c6"),
       ("one to four weeks","697c363cafe9ab84e4e62797")]
with sync_playwright() as pw:
    b=pw.chromium.launch()
    for label,pid in CASES:
        for vp,mob in [({"width":1400,"height":900},"desktop"),({"width":390,"height":844},"phone")]:
            ctx=b.new_context(viewport=vp); pg=ctx.new_page(); errs=[]
            pg.on("pageerror",lambda e:errs.append(str(e)))
            print(f"\n{label} · {mob}")
            pg.goto(f"{B}/property/{pid}",wait_until="networkidle")
            card=pg.locator(".chartcard:has-text('What sellers at this stage actually conceded')")
            check("panel rendered",card.count(),1)
            if not card.count(): ctx.close(); continue
            check("five exposure bands drawn",card.locator("svg rect").count(),5)
            check("one band highlighted",
                  card.locator("svg rect[fill-opacity='1']").count(),1)
            hi=card.locator("svg rect[fill-opacity='1']").first
            check("the highlighted band is this listing's stage",
                  label.split(" (")[0] in hi.locator("title").evaluate("e => e.textContent"),True)
            txt=card.inner_text()
            check("the floor caveat is present","floor" in txt.lower(),True)
            if "thin" in label:
                check("thin band states the gap, not a rate","gap in the evidence" in txt,True)
                check("no rate is quoted","% cut" not in txt.split("Every other number")[0].replace("cut ·",""),True)
            else:
                check("implied price shown","If this seller moves like the median" in txt,True)
                check("reachability shown","of observed cuts went that deep" in txt,True)
                check("a read sentence is present",
                      any(p in txt for p in ("ordinary negotiation","not the way to bet",
                                             "Expect the ask to hold","needs no concession")),True)
            check("panel enlarges like every other chart",card.locator(".cx-btn").count(),1)
            check("no page errors",errs,[])
            ctx.close()
    # the enlarged copy carries the whole argument
    pg=b.new_page(); pg.goto(f"{B}/property/{CASES[0][1]}",wait_until="networkidle")
    card=pg.locator(".chartcard:has-text('What sellers at this stage actually conceded')")
    card.locator("svg").first.click(position={"x":20,"y":20})
    pg.wait_for_selector(".cx:not([hidden])",timeout=3000)
    print("\nenlarged")
    sh=pg.locator(".cx-shell").inner_text()
    check("enlarged panel keeps its numbers","of observed cuts went that deep" in sh,True)
    check("enlarged panel keeps the caveat","floor" in sh.lower(),True)
    b.close()
print("\n"+"="*60); print("all checks passed" if not fails else f"{len(fails)} FAILING: {fails}")
sys.exit(1 if fails else 0)
