# pumpscan: week one findings

Data: 21–27 Oct 2026. 119,832 launches probed (349k curve snapshots), 96,025 with a day-later outcome, 9,793 full scans, 4,492 with outcomes. One VPS, free data sources plus a free Helius key.

## 1. The headline: most "graduations" are the creator buying their own curve

2,391 launches graduated. 1,799 of them (75%) were already complete at the 2-minute probe, and the median creator buy on those was 85.01 SOL — exactly the amount that fills the curve. These are self-bonded launches: one wallet, no crowd, straight to PumpSwap. The "real" graduation rate, where a coin is bought up by other people, is about 0.6% of launches (575 of 96k), not 2.4%.

Consequences:
- Any "graduation rate" quoted without this filter is meaningless. The headline 2.4% is mostly creators paying themselves a creator-fee position.
- Those pools look like graduates to every tool (LP burned, authorities null, 100% curve) and are 82% rugged within a day. They are the AVOID coins with ~$2k market cap that inflate naive return averages.
- The scanner already catches them: holders < 20 at migration, dev initial buy ~85 SOL.

## 2. Graduation odds among SOL-quoted launches, by SOL raised at the 10-minute mark

| SOL at 10 min | n | graduated |
|---|---|---|
| 0–3 | 60,470 | 0.1–0.2% |
| 3–12 | 1,112 | 1.1–1.5% |
| 12–20 | 310 | 7.1% |
| 20–30 | 247 | 8.9% |
| 30–50 | 223 | 27.4% |
| 50–70 | 95 | 50.5% |
| 70+ | 19 | 57.9% |

The curve in the literature (Marino et al.) is reproduced almost exactly. Under 12 SOL by ten minutes there is effectively nothing; the inflection is at 30 SOL. Momentum between the 2- and 10-minute probes matters too: among coins with 5+ SOL at 10 minutes, those whose SOL raised was falling bonded 4.3%, flat 12.1%, rising more than 2x 15.6%.

Dev buy size (among coins with 3+ SOL at 10 min) showed no useful pattern: 7–11% graduation across every bucket. The dev-buy signal is dead, as the research said.

21% of launches are quoted in PUMP rather than SOL; their graduation rate is 0.1%. Mayhem coins bond at 0.8% vs 0.36% for standard (self-bonds included).

## 3. What the full-scan signals are worth on the curve

685 curve-stage scans with outcomes, base rate of graduating-or-surviving 6.0%:

| signal | when true | when false |
|---|---|---|
| curve progress >= 50% | 30.8% | 1.4% |
| top 10 wallets hold < 60% of float | 25.0% | 1.9% |
| top 10 wallets hold >= 90% of float | 1.7% | 15.6% |
| DexScreener profile paid | 22.2% | 4.8% |
| all three socials linked | 20.0% | 5.7% |
| trades per SOL < 15 | 18.9% | 4.4% |
| holders >= 200 | 12.1% | 4.2% |
| buy/sell ratio 1h > 1.2 | 11.6% | 0.8% |
| website reachable | 7.8% | 3.3% |
| creator wallet < 7 days old | 5.1% | 9.0% |
| dev sold all | 3.7% | 6.5% |
| bundled >= 20% | 4.7% | 6.7% |
| sniped >= 15% | 10.4% | 5.5% |
| early buyers still hold < 40% | 6.1% | 5.7% |
| RugCheck danger risk present | 5.8% | 6.0% |

Strongest: float concentration (one entity holding what has been sold), curve progress, buy/sell balance, and paid presentation (DexScreener, socials) which acts as a costly-signal proxy for a team that exists. Weak or nothing: bundle share on its own, sniper share (slightly positive, likely because snipers target coins with demand), early-buyer exits, RugCheck's risk list. The research's "bundles matter" result holds only after entity resolution; the raw same-block share does not separate outcomes here.

## 4. Verdicts

Curve stage (685 labeled): CLEAN graduated 31%, SPECULATIVE 16%, HIGH RISK 6%, AVOID 1%. The verdict is a 30x separation on the curve.

At migration (2,278 labeled): CLEAN alive 24% / rugged 37%, SPECULATIVE 10% / 68%, HIGH RISK 8% / 50%, AVOID 6% / 82%. Holder count at migration is the single best post-migration feature: 10–50 holders rug 95%, 150–400 holders rug 27%.

## 5. Models

- Probe model (187k rows): AUC 0.91. Predicts bonding from curve state; stable across the week.
- Pre-graduation model (686 rows, 42 positives): AUC 0.82 ± 0.07, top features curve progress, bundled share, 1h volume, trades per SOL, website reachable. Usable as a ranker, not calibrated yet.
- Post-graduation model, honest version (features at migration only, crash descriptors removed; 3,847 rows, 287 positives): AUC 0.87 ± 0.08. Top features: Mayhem mode (strongly negative), holder count (positive), top-20 share, largest wallet share, dev initial buy. The earlier 0.94 was leakage; this one is real but driven mostly by holder count.

## 6. Trading backtests, net of fees

Curve rule, buy at the 10-minute probe, sell at graduation at 0.9 of graduation price, 30% stop:

| rule | n | hit | EV per SOL |
|---|---|---|---|
| buy everything | 62,476 | 0.8% | -0.035 |
| >= 20 SOL raised | 584 | 25% | +0.052 |
| >= 30 SOL raised | 337 | 35% | +0.109 |
| >= 20 SOL, exit at 0.5 of graduation price | 584 | 15% | -0.183 |

The curve rule is marginally positive only with an optimistic stop fill and a quick exit at graduation; it flips negative the moment the exit slips. Median trade is -33% (the stop). With n=337 the +11% has a standard error around ±7 points.

Post-migration, buy 20 minutes after migration and sell a day later, restricted to the 470 graduates with a tradeable pool (liquidity >= $10k, market cap >= $20k):

| subset | n | hit | median | EV per SOL |
|---|---|---|---|---|
| all tradeable graduates | 470 | 16% | -97% | -0.535 |
| CLEAN verdict | 203 | 20% | -86% | -0.486 |
| CLEAN + 400 holders + above graduation price + buyers > sellers | 158 | 30% | -99% | -0.574 |
| bundled < 5% | 39 | 26% | -41% | -0.332 |

Every subset is deeply negative. The median tradeable graduate loses 97% in the following day. The coins that look best at 20 minutes are the ones with the most buyers to sell into. Naive averages over all graduates show +92% to +197% because self-bonded pools at $2k market cap register 50–350x on a few SOL of later buys; those pools cannot be traded in size and are excluded above.

Dropped from consideration: buying the curve at any point without an exit faster than the bots, and holding anything through the first day after migration.

## 7. What is still open

- The curve rule at >= 30 SOL with a sell on the graduation transaction itself. Positive on paper, within noise, and entirely dependent on execution speed. A paper-trading mode with real fills is the only honest next test.
- Later horizons. All labels are 24 hours. The few coins that survive the first day (12–24% of CLEAN graduates) are where any sustained upside lives, and they are not measured yet. A 3-day and 7-day label would show whether survivors run or just flatline.
- Entity resolution. Raw bundle share did nothing; the research says merged-wallet concentration does. The float-concentration signal, which did work, is the crude version of that.
- The scan budget. 1,200+ full scans a day are dropped at 90/hour; the later checks and post-migration scans are the ones lost. Helius free tier is the constraint.

## 8. Bottom line

Week one established, on 96,000 of your own labeled launches: the graduation curve is real and steep; three quarters of graduations are creators bonding themselves; float concentration, curve progress and buy pressure are the signals that separate outcomes on the curve while bundles, snipers and RugCheck flags do not; the verdict separates outcomes 30x on the curve and 4x at migration; and no buy-and-hold rule tested, on the curve or after migration, is positive net of fees once the exit is realistic. The one marginally positive rule needs sub-second execution to exist. The dataset and the scanner are the asset; the trade is not.
