# The archival panel: what it can and cannot decide

Assessment of the 17,892 archival rows in `Bartholdi.listing_observation`
(`crawl_run_id LIKE 'archive:%'`), measured 2026-07-29. Nothing here is wired into
the app yet.

## What it is

605 captures of idealista search pages over 115 distinct days, 2015 to 2024,
densest in 2019 to 2021 (33, 36 and 29 capture days) and thin thereafter
(2022: 9, 2023: 2, 2024: 4). 30 listings per capture, which is one page of
search results.

| | rows | units |
|---|---|---|
| sale | 14,215 | 2,355 |
| rent | 3,677 | 1,886 |

`transaction_type` separates the two cleanly (median €/m²: sale 5,229, rent 18),
so the earlier note that rent and sale were conflated was wrong. The conflation is
only in `price_per_m2` read without the type column.

**The structurally new thing is that this is a panel.** Every other table in this
model is a cross-section: one row, one moment. Here the same listing is observed
again, 4.2 times on average, up to 121. 29.6% of units are seen on two or more
distinct days.

## The constraint that shapes every use

The archive stops in December 2024. The live crawl starts 2026-07-28. **No listing
on the market today has a price history in this archive**, and none ever will.

So this cannot be a per-listing lookup. It is a **prior-setting dataset**: it says
how stock of a given kind, at a given age, behaves. The live crawl says where a
particular listing sits inside that class. The archive trains, the crawl scores.

## 1. Price-cut behaviour · STRONG · calibrates the reserve

The headline number is a trap. 9.6% of repeat-observed units ever changed price,
which reads as "sellers do not cut." Conditioned on how long the unit was actually
watched:

| observed over | n | ever cut | median cut |
|---|---|---|---|
| 0 to 7 days | 939 | 0.2% | |
| 7 to 30 days | 80 | 12.5% | -5.8% |
| 30 to 90 days | 99 | 47.5% | -5.7% |
| 90 to 365 days | 151 | 45.7% | -7.1% |
| over 365 days | 73 | 56.2% | -10.1% |

The 9.6% was measuring "cut within a median of 3 days," which is nothing. The real
finding: **about half of everything that sits a month or more cuts its ask, and the
cut deepens with time on market, from 5.7% in the first quarter to 10.1% past a
year.**

This is the first observed *seller behaviour* anywhere in the model. Everything
else is what sellers are asking. It also independently corroborates the reserve
rule already in `investment_scores()`: the anchor for slow stock is the cheapest
quartile of peers, and the observed concession for stale stock is 7 to 10%. The
rule was asserted; now it has an n behind it.

Changes the decision: **what to offer.** Today the page says "reserve €X." With
this it can say "reserve €X, and stock that has sat this long conceded 7 to 10%
in 46 of 99 observed cases."

## 2. Time on market as a real duration · MEDIUM · fixes the exit test

Days-on-market computed from live listings is a survivor statistic: the listings
you can see are the ones that did *not* sell. This archive contains the ones that
left, which is the missing half.

Absence is informative here. Consecutive captures 45 days or less apart carry a
median 80% of their listings into the next capture (IQR 60 to 87%), so the
captures cover a common universe and a disappearance is mostly a real departure
rather than a sampling artefact. 748 units have a disappearance observable within
45 days; 30 are right-censored by coverage ending.

Observed days on market: median 0, p75 21, p90 131. The median 0 is not a result,
it is the censoring: most units are seen on one day only, so the exit is known
only to lie between two captures that can be months apart.

This is a survival problem with both right and interval censoring. Kaplan-Meier
alone is not sufficient; a Turnbull estimator handles the interval case. n=748
events supports a citywide curve and is too thin for per-barri.

Caveat that must ship with any number: the dense era is 2019 to 2021. A duration
estimated on that market is a prior, not a forecast for this one.

## 3. Repeat-unit price pairs · WEAK as measured · do not display

355 usable pairs match on street + rounded m² + rooms, giving a same-unit asking
CAGR of 3.2%/yr, IQR -3.4 to +12.0.

That IQR is the tell. **42.5% of the archive's `street` values are not streets,
they are barri names** ("El Raval", "Pedralbes", "Les Roquetes"), because an
idealista card shows one or the other. So a match key of `el raval|140|-1` pairs
any 140m² three-room listing in El Raval with any other, which is a neighbourhood
match wearing a unit match's clothes. An unknown and large share of those 355
pairs are false.

Rescuing it means restricting to the 57.5% with a real street prefix and tightening
the m² tolerance, which would leave perhaps 100 to 150 pairs. Worth a research pass;
not worth a tile.

Second problem regardless of matching: two asks four years apart are not a repeat
*sale*. Case-Shiller runs on transactions. This measures an owner's aspiration
twice.

## 4. Bridging the 2021 to 2026 gap in the barri series · REFUSE

24 barris have 20 or more archived sale units; 4 have 50 or more; 34.9% of units
carry no barri at all. A median built on whichever 30 listings a capture happened
to grab is composition, not level. The market page already refuses to draw a line
across that gap and explains why. This data does not earn the right to draw it.

## The one genuinely new capability

The property page splits "why is this cheap" into H1 (mispriced, an opportunity)
and H2 (unobserved quality problem) and cannot currently choose between them,
because a cross-section has no history to read.

A price-cut *trajectory* is the discriminator. A unit that sat eight months and cut
twice is a seller discovering the market. A unit that appears, holds one price and
vanishes was priced right. The archive cannot supply that trajectory for any live
listing, but it can supply the base rates that make a live trajectory readable
once the current crawl has watched long enough to have one.

Which is the last point: the live crawl is itself now accumulating a panel, 9.2
hours old at the time of writing. In a month it has its own repeat observations.
The archive is the bootstrap that says what to expect before there is enough live
history to see it, and later the held-out set that says whether the expectation
held.

## Order of work

1. Cut-curve priors from §1 into the reserve and the decision panel. Strongest
   evidence, lands directly on the offer.
2. Interval-censored survival from §2 as the exit test's evidence base, citywide
   only, era caveat attached.
3. §3 behind a street-quality filter, as research output, not UI.
4. §4 not at all.
