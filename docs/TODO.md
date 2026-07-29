# What is left before 10 August

Written 2026-07-29. Counts below were read off the live tenant that morning, not recalled.

## The framing problem, first

What was actually asked for is small. Eshilla, in the "Meeting confirmed with Alejandro"
thread: *"two or three slides on tools that can perform real-time real estate market change
analysis (information analysis and pricing and real estate reco per zip code per street per
area)"*. Yves added: *"Basic mock up to be credible"*, and said his own team would prepare
2 to 3 slides in parallel.

We have built a working product against a request for a basic mockup. That is not wasted,
it is the strongest possible proof, but it changes the risk. The risk is no longer "will it
look thin", it is:

* **the slides do not exist**, and they are the literal deliverable
* **a live app can fail live**, in a restaurant, on a phone, on someone else's network
* **more surface means more places to find a wrong number** in front of an investor

So the work below is mostly subtraction and hardening, not building.

## P0, credibility blockers

- [ ] **The two or three slides.** The actual ask. Landscape of what exists (Casafari,
      Idealista Data, Brainsre, uDA, Tinsa), what it costs, what it does not do, and where
      the build sits. `reference_casafari_competitor` has the grounded competitor read.
- [ ] **Nuda propiedad false positive.** A bare-ownership listing scored "65% below peers,
      Investigate" on the saved page. It is cheap because the buyer gets title without
      usufruct, not because it is underpriced. Same class of trap: obra nueva off-plan,
      garages, trasteros, share-of-freehold. Detect from the title and either exclude from
      scoring or carry a warning on the tile. **An investor will spot this in ten seconds
      and it discredits every other number on the screen.**
- [ ] **Decide what "To rent" does.** `listings_fact` is 16,354 rows and **100 percent
      sale**. The sourcing page still offers a "To rent" chip, so it returns an empty grid.
      Either populate rent or remove the chip. An empty state in a demo reads as broken.
- [ ] **Crawler dropout.** `listing_observation` holds 63,220 rows over two days:
      34,178 from 3 sources on 28 Jul, 29,042 from **2** sources on 29 Jul. One source
      stopped. Find out which and why before the daily job is the thing carrying the
      "real time" claim.
- [ ] **Demo path, rehearsed.** Pick the five screens that tell the story and walk them in
      order. Everything else stays reachable but is not part of the script.
- [ ] **Offline fallback.** Screenshots or a short recording of the exact demo path, on the
      phone, so a dead connection at the table costs nothing.

## P1, makes the story land

- [ ] **Surface the intent layer.** `re_fact_intent_event` is 1,028,305 rows of cèdules and
      energy certificates, 99.7 percent barri-assigned, fresh to 2026. It is the ONLY thing
      the competitor cannot do, and right now it is in the corpus rather than on the screen.
      One panel: who is about to sell, by barri, trending.
- [ ] **Let the time series mature.** Two days of captures today. Daily runs to 10 August
      give about thirteen, which is the first honest "price change" panel. Verify the 04:00
      job keeps landing and add an alert if a day is missed.
- [ ] **Tenanted stock coverage.** "Bought with tenants in place" is central to the brief.
      `is_rented_with_tenants` exists on the spine and `fact_tenancy` is a named gap. Report
      what share of stock actually carries the flag, honestly, rather than implying full
      coverage.
- [ ] **Per street.** Eshilla's ask included per street, finer than the audio. Confirm what
      street-grain medians are supportable and where the sample gets too thin to show.

## P2, after the meeting

- [ ] `fact_rent` from INCASÒL registered deposits plus the SERPAVI cap. Portal asking rents
      are not achievable rents in Barcelona under Ley 12/2023, so this is the only honest
      route to a rent number.
- [ ] `signal_yield`, which is blocked on the above and cannot be faked.
- [ ] `portfolio_holdings`, his own first-party data. This is the September conversation:
      not "what should I buy" but "which of mine should I sell".
- [ ] `dim_driver`, the "other elements that can impact" layer he asked for.
- [ ] Accounts, so the saved list follows the person rather than the device. The id list
      moves server side and no rendering code changes.
- [ ] Remaining named gaps in `re_catalog`: `dim_property_type`, `dim_time`,
      `signal_intent_rate`, `signal_price_to_value`.

## Done

- [x] Leaflet trapped in its own stacking context, so the mobile nav is reachable over the
      heat map (`b1ffaf4`)
- [x] Favorites made real: ids on the device, rows read live, the last fabricated data in
      the product removed (`3003320`)
- [x] Source audit closed, 12 of 13 grounded, zero fabrications (`bc8cd94`)
- [x] `bri.realtimedata.ai` live on the existing named tunnel
