# pumpscan: what separates the winners from the losers

Four weeks of data, 22 Oct to 17 Nov 2026: 323,803 launches probed at 2, 10 and 30 minutes and a day later (306,897 labeled), 12,003 full scans, 11,251 with a 1-day outcome, 2,273 with 3- and 7-day outcomes, 191 closed paper positions across 11 strategies. All figures below are from this data unless marked as literature.

## 1. The eight ways a pump.fun coin lives and dies

Every SOL-quoted launch (174,206) falls into one of these, by what its curve did:

| class | share | what it is |
|---|---|---|
| stillborn | 84.6% | under 0.5 SOL ever. Created and ignored. |
| small, dumped | 8.7% | 0.5–10 SOL in, then 70%+ of it gone by day end |
| self-bond | 3.1% | the creator buys the whole curve (median 85 SOL) in the creation block; no crowd ever existed |
| pumped and dumped | 1.7% | 10+ SOL in, then 70%+ gone. The peak is at the 2-minute probe 74% of the time |
| small, faded | 1.3% | 0.5–10 SOL in, drifted, never dumped |
| crowd graduation | 0.35% | real buyers filled the curve |
| pumped, stalled | 0.2% | 10+ SOL in, held, never bonded |

The headline "graduation rate" of 2–3% is nine parts self-bonding to one part crowd. Crowd graduations fell from ~100 a day (22 Oct) to 2–7 a day (November), a 95% collapse in three weeks, while self-bonds held at 200–300 a day. The market the scanner was designed in stopped existing in the second week; everything below is measured across both regimes.

## 2. Shape of the curve tells you almost nothing

Among the 4,001 coins that reached 10+ SOL, the growth shape between the 2-, 10- and 30-minute probes does not separate survivors from the dumped:

| shape | n | dumped |
|---|---|---|
| big open, flat by 10 min | 1,284 | 91% |
| big open, kept rising | 177 | 89% |
| climb to 10 min, flat after | 255 | 87% |
| steady climb 2 -> 10 -> 30 | 56 | 82% |
| late surge after 10 min | 93 | 78% |

A curve that is rising at every probe dies at the same rate as one that stalled. The only shape that predicts graduation is "already graduated": 42% of crowd graduates were complete by the 10-minute probe. Of the pumped-and-dumped, 73% were already down 70% from their peak by the 30-minute probe. The pump is over before a human could react to it.

## 3. On the curve: one signal matters, the famous ones do not

Comparing the 112 crowd graduates with the 827 pumped-and-dumped among scanned coins that reached 10+ SOL, feature by feature at the first curve scan:

Identical between winners and losers: bundle share (17% vs 19%), sniper share (1.6% vs 1.4%), insider share (0 vs 0), early buyers still holding (0 vs 0), dev holding (0 vs 0), creator wallet age, RugCheck score (1 vs 1), social links (2 vs 2), copycat flag, website reachable, replies. Every signal the trading terminals and the guides tell you to check is the same on both sides.

What differs:

- **Float concentration** (share of the tokens sold so far held by the top 10 wallets): graduates 39%, dumped 80%. Holding curve progress fixed at 60%+, a spread float graduates 41% vs 14–30% concentrated. Among coins with a paid DexScreener profile, spread float graduates 38% vs 5% concentrated.
- **Holders per SOL raised**, in the opposite direction from intuition: 0–3 holders per SOL graduates 22%; 12+ holders per SOL graduates 4% and is dumped 92%. Many tiny wallets per SOL is dust, not demand.
- Dev first buy is weakly *positive*: devs who bought 8%+ graduate 21% vs 8% for devs who bought nothing. A creator with no skin in the game is a factory.
- Buy/sell ratio over the last hour: 1.54 vs 1.24. Real but small.

The scanner's verdict at the curve stage: RELATIVELY CLEAN graduates 20%, SPECULATIVE 15%, HIGH RISK 13%, AVOID 5%. A 4x spread, carried almost entirely by the float rule.

## 4. After migration: the pool is already decided

Among pools that were tradeable at the migration scan (liquidity >= $10k, market cap >= $25k), 1,847 coins:

| price a day later vs at migration | share |
|---|---|
| under 0.1x (dead) | 72% |
| 0.1–0.5x | 8% |
| 0.5–1x | 6% |
| 1–2x | 12% |
| 2–5x | 1% |
| 5x+ | 1% |

Crowd-graduated pools: 63% dead, 18% up, 2% doubled. Self-bonded pools that looked tradeable: 85% dead, 7% up.

Of the 1-day winners with a 7-day price, 90% were dead by day 3. Across all 481 tradeable coins with a 7-day price: 8% above their migration price, 3% at 2x or better, 66% dead. The 38 seven-day survivors include a mis-matched Hyperliquid pool and a 7-holder dust pool; of the real ones, the largest had 54,000 holders and a $6.5M market cap at the migration scan (GTA6), and the typical survivor had 500–3,000 holders and $30k–$500k.

What separates the dead from the survivors at the migration snapshot (crowd pools):

- **Transactions in the last hour**: survivors 543, dead 1,820. Under 500 txns/hour: 30% survive; over 4,000: 10%. Churn is bots, and bots leave.
- **5-minute price change at the scan**: survivors +0.1%, dead +0.4% (self-bonded dead: +11%). A pool still spiking at the scan is being pumped into the exit.
- **Market cap**: winners had a median $3.0M at migration vs $268k for the dead; 30% of pools over $1M were up a day later vs 10% under $50k. But over $1M only 4% were still up at 7 days. Size buys a day, not a week.
- **Liquidity to market cap** 0.06 vs 0.18: the survivors had *thinner* liquidity relative to size, meaning the price had already run on a small pool.
- Bundle share: 21% vs 21%. Identical again.

The verdict at migration among tradeable crowd pools: CLEAN 55% dead vs HIGH RISK 87% dead; roughly 15–19% of every tier is up a day later. The scanner separates the dead well and the winners not at all.

## 5. Who is buying: the entity signals, three weeks in

The funding-source and fee-payer clustering was added on 9 Nov and has 720 scans with an outcome:

- **Combined entity-linked share >= 30%**: 1% alive or graduated. Under 30%: 16%. This is the strongest single signal in the dataset, 16x, on a small sample.
- Direct (front-end) buy share under 50%: 0 of 77 survived. Program-driven openings never made it.
- Fee-payer linkage and funding linkage separately are weak (4–7% either way); it is the combination with raw bundle share, taking the worst of the three, that works.

Raw bundle share on its own is useless (section 3); the same information resolved to entities is the best thing the scanner has. This is exactly what the literature said and the first two weeks could not test.

## 6. Names, narratives, copies

Across 173,697 launches with a symbol:

| category | n | crowd graduation |
|---|---|---|
| crypto reference (BTC, SOL, Binance...) | 1,492 | 0.94% |
| AI | 1,992 | 0.65% |
| hype word (moon, 100x, gem) | 1,744 | 0.63% |
| politics / celebrity | 2,115 | 0.61% |
| animal / classic meme | 8,757 | 0.57% |
| other | 143,907 | 0.33% |
| numeric | 2,378 | 0.21% |
| junk / test | 11,312 | 0.16% |

Narrative moves the odds within a factor of 3 around a base of 0.3%, which is to say almost not at all. AI-named coins are the self-bonders' favourite (17% self-bond rate vs 3% overall); politics/celebrity second (10%). Those are launched to farm creator fees, not to find buyers.

Ticker reuse: a ticker launched 20+ times in one day graduates 0.16%; a ticker launched 2–19 times graduates 0.52%, better than a unique one (0.28%). A few copies means a narrative is live; a flood means bots are farming it.

## 7. The paper book, one week in

| strategy | n | hit | EV per SOL |
|---|---|---|---|
| short the AVOIDs (measurement only) | 10 | 70% | +0.57 |
| curve momentum, 30% stop | 23 | 43% | -0.16 |
| curve momentum, 20% stop | 23 | 43% | -0.16 |
| curve + clean verdict | 20 | 45% | -0.14 |
| ladder: buy every HIGH RISK at migration | 10 | 10% | -0.55 |
| ladder: buy every SPECULATIVE | 19 | 11% | -0.53 |
| ladder: buy every AVOID | 10 | 20% | -0.62 |
| ladder: buy every CLEAN | 44 | 7% | -0.69 |
| post-dump survivor | 32 | 19% | -0.70 |

Every long strategy loses; the only positive line is the one that profits from coins dying. The curve rule, now measured three ways (backtest, old paper trader, book) is -8% to -25% depending on fill assumptions. The post-dump survivor rule, the one hypothesis the first report left open, is the worst performer: the coins that look best 20 minutes after migration (1000+ holders, holding above graduation price, buyers over sellers) are the ones with a crowd to sell into.

## 8. What a winner looks like, and why you cannot buy it

Putting the stages together, the coin that survives a week on pump.fun:

1. Opens with a crowd whose float is spread (top 10 wallets under 40% of what has been sold), not a bundle wearing many wallets (entity-linked under 30%), with buys coming from the front end rather than a program.
2. Has a creator who bought a real position and does not run a factory.
3. Bonds inside ten minutes, because the crowd is real and the price moves before anyone can analyse it.
4. Arrives at migration with hundreds of transactions an hour, not thousands, and no last-minute spike.
5. Is already large at migration (hundreds of thousands to millions in market cap), because the run happened on the curve.
6. Even then, has about a 1-in-5 chance of being up a day later and a 1-in-12 chance of being up a week later.

Steps 1–3 happen in the first ten minutes, mostly in the first two, and the information needed to see them (entity resolution, holder reads) takes longer than that to collect. Steps 4–5 are observable but describe a coin whose price has already moved. The signals separate losers from the rest very well, and the winners are the coins that have already won. That is the structure of the platform, not a gap in the scanner: pump.fun is a 1.25%-fee lottery where the drawing is over by minute ten and the creator fee pays the house to keep launching.

## 9. What the scanner is good for

- Telling you what will die, with high confidence, at every stage: concentrated float, entity-linked supply, program-driven buys, thousands of transactions an hour at migration, a 5-minute spike at the scan, 20+ copies of the ticker, an AI or celebrity name with no crowd.
- Ranking: the probe model is calibrated (predicted 0.1%, observed 0.1% on 51,000 launches) and 0.90 AUC on bonding.
- Measuring the market: the collapse in crowd graduations was visible in the daily numbers a week before it would have been in any trading P&L.

It is not good for finding the next GTA6 before it is GTA6, and the data says nothing public is, because the thing that makes a winner is a crowd that is already there.
