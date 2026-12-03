# Manufactured market caps: what the "$500k+" coins of one month actually were

Data: the recorded month, 22 Oct to 16 Nov 2026. 325,000 launches probed at 2, 10 and 30 minutes; 11,459 of this month's pump.fun launches fully scanned; 605 crowd graduations (84% of them scanned); 1-, 3- and 7-day outcomes. Outside sources cover 17 to 24 Nov. Sections on trading tactics from the original working note are omitted here; this repository makes no trading claims. Every figure is from this data unless a source is named.

## 1. The "$500k to $1M" club is 97% fake

905 scanned launches showed an observed market cap of $500k or more at some point. Sorting them by how they bonded:

| how the curve filled | n | what it is |
|---|---|---|
| bonded within 3 minutes of creation | 876 | creator bought the whole curve, no crowd ever existed |
| bonded later, no 2-minute probe (feed missed the create) | 16 | mostly bundled launches with a paid DexScreener profile (56%) |
| real crowd on the curve | 13 | the ones this report is about |

The 876 self-bonded "runners" are one product. The naming is industrial: USOE (United States Oil Exchange), UDTF (United Dividend Trust Fund), AODF, XTO, AOP, USDP, NODF, FOTF, USDF, USRP — 438 of the 905 are four-letter acronyms with a "Fund / Exchange / Protocol" name, launched from a fresh wallet each time (849 distinct creators for 905 coins), 17 to 62 a day in the last week of October and 1 to 12 a day in November. One of them read $2.8 billion market cap 53 minutes after launch, with 2,957 holders, 3,317 transactions an hour and $4.5M of liquidity; the top 10 wallets held 0.5% of supply. A day later it was down 99.9%.

The mechanism, by the numbers: self-bond (about 85 SOL), migrate, then buy the PumpSwap pool nearly empty with your own SOL so the price prints whatever you want; spread the supply across thousands of bot wallets so the holder count looks like a crowd; wash the pool so the transaction count looks like trading; sell back into whoever arrives. Median figures for the 876: "peak" $6.9M, 2,300 holders, 3,300 transactions an hour, top 10 holding 1.0%, zero socials, liquidity 3.4% of market cap. One day later 651 of 874 were labeled rugged (price or liquidity gone) and 214 were still being pumped; of the 184 with a 7-day label, 6 were alive.

Tells that beat the DexScreener screenshot:

- bonded under 3 minutes after creation (every one of the 876)
- thousands of holders but the top 10 hold under 2% (impossible for a pump.fun coin, whose pool alone holds 20% at migration)
- liquidity under 0.5% of market cap at $1M+, and "1h +5,000%" at the first post-migration scan
- no socials, acronym ticker, buys roughly equal to sells
- the scanner currently rates these SPECULATIVE, risk 35. They should be AVOID (section 6).

## 2. The 13 real ones

| coin | created (UTC) | SOL at 2 min | bonded | peak seen | holders at peak scan | what carried it | 1d / 3d / 7d |
|---|---|---|---|---|---|---|---|
| Halloween Inu (Inuween) | Mon 26 Oct 13:14 | 3.3 | < 30 min | $5.8M ($7.6M ATH per Phantom) | 2,209 | Halloween; X community + site; 0% bundle | $4.0M / dead / dead |
| Console | Tue 27 Oct 01:43 | 2.4 | 3 days later, bought out at once | $6.5M | 492 | unknown; no socials | $5.1M / $3.8M / $3.8M |
| Pythagorean Curve | Mon 26 Oct 02:57 | 0 | < 10 min | $5.9M at 10 min after migration | 248 | X + site; 248 holders at $5.9M | $682k / $37k / $37k |
| Banana Cat | Tue 27 Oct 01:20 | 3.6 | < 30 min | $5.2M | 509 | classic meme name; no socials | $2.6M / dead / dead |
| Fomies | Tue 27 Oct 00:50 | 6.8 (dev 6.3) | < 10 min | $4.8M | 92 → 220; top 10 held 98% | nothing: AVOID at every scan | $647k / dead / dead |
| Frongus | Tue 27 Oct 21:49 | 9.9 (dev 5.7) | ~10 h later | $8.0M | 125 → 171; top 10 held 98% | one KOL tweet; AVOID | $8.0M / dead / dead |
| Sharkcash | Sat 24 Oct 03:10 | 0 (dev 3.0) | between 10 and 30 min, from 0 SOL | $3.8M | 2,428; top 10 held 4% | X + site; 3,158 buys vs 334 sells in h1 | dead |
| ACTX: The SI Threat | Fri 23 Oct 03:06 | 6.5 → 16.2 at 10 min | ~4 h | $2.7M | 611 | one KOL tweet (QuantaviousXBT) | $1.2M / dead / dead |
| Backed By Belief | Tue 27 Oct 03:28 | 0 | ~4.5 h | $2.3M | 389 | one KOL tweet + a YouTube link | $137k |
| LAUNCH | Wed 28 Oct 08:40 | 3.9 | ~18 h | $1.8M | 1,058; 10,231 txns/h | no socials | $140k |
| Dacity Coin | Fri 23 Oct 06:50 | 11.5 (dev 9.0) | ~2.5 h | $1.1M | 1,050; 10,476 txns/h | one KOL tweet; AVOID at 30 min (dev held 25%) | $1.1M / dead / dead |
| kimchisol | Fri 23 Oct 01:47 | 63.7 (bundled 74%) | < 10 min | $615k | 3,501; $1.4M volume in h1; dex paid | bundle + paid promotion | dead |
| Chameleon Trading | Fri 30 Oct 11:20 | 9.9 (dev 6.3) | ~16 h | $538k | 12 | nothing; AVOID | $538k / dead / dead |

What the table says:

- **Four of the 13 are the section-1 product with a short crowd phase bolted on.** Fomies, Frongus, Chameleon and Pythagorean Curve printed $0.5M to $8M with 12 to 248 holders, three of them with the top 10 wallets holding 98%. A $5M market cap with 125 holders is a pool being pumped, not a coin being bought. Banana Cat and Console, at $5M to $6.5M with about 500 holders, are borderline.
- **The ones with a real crowd (1,000+ holders within an hour of migration) are five: Inuween, Sharkcash, LAUNCH, Dacity, kimchisol.** Two of those are bundles (kimchisol 74% bundled, dev-tweet launches), and Sharkcash's 3,158 buys against 334 sells from 2,428 wallets in one hour is a sybil crowd. That leaves Inuween and, arguably, LAUNCH and Dacity as crowd pumps.
- **12 of 13 were dead within 3 days.** The exception, Console, was a coin nobody touched for three days that was then bought through the whole curve in one go and held at $3.8M for a week by whoever did that. Nothing in the data says who.
- **The pump happens in the first hour after migration, every time.** Peak observations are 10 to 70 minutes after migration. In 9 of the 13 the price a day later was 20% to 99% lower; the other four had their highest reading at the 1-day check and were dead by day 3.
- **The driver, where visible, is one account.** Four of the 13 carry a single tweet by a caller as their social proof (QuantaviousXBT, essencepnl, robtmb1, PetaIS0L), two of them with a YouTube link or a generic site beside it. The one organic story coin (Inuween) is the only one with a community link rather than a tweet.

Base rates: 13 of 605 crowd graduations (2%) touched $500k; 13 of 325,000 launches, one in 25,000. One of the 13 was still alive a week later.

## 3. The Halloween experiment: the narrative was obvious, the pick was not

The month contained a narrative anyone could have called a month in advance. What the launch feed did with it:

- **1,319 Halloween-themed launches** between 22 and 31 Oct (61 a day on the 22nd, 295 on the 31st), then 116 more on 14 Nov for no reason the names explain.
- **32 graduated, 24 of them self-bonds.** Eight crowd graduations: PUMPKINN, pumpkinu, Inuween, Pumpkin, $fomoween, PEPEween, Pumpkinu, Chilloween.
- **One ran.** Inuween to $7.6M. The other seven never got past graduation level (the six we scanned peaked between $2k and $34k) and were dead within a day or three. They look alike: bundled 19% to 40% at launch (one 100%), five of them opened with 32 to 47 SOL already in the curve at two minutes, and four carried one tweet by a caller (Kairos_Solana twice, riskbetsdev, pulse_fadez). Inuween opened with 3.3 SOL, 0% bundle, an X community and a website, bonded within 30 minutes and had 2,209 holders an hour after migration. Dev buys do not separate them (0 to 3 SOL on both sides).
- **Inuween was the 325th Halloween coin of the week**, with 79 launched in the 24 hours before it. Being first to the theme was worth nothing; 324 firsts came before it.

So knowing a narrative early moves the crowd-graduation rate from 0.35% to 0.6% (8 of 1,295 non-self-bonded Halloween launches). Picking the one in 1,300 is the whole game, and the pick is decided by who shows up in its first ten minutes, which is what the 2- and 10-minute probes measure. Thanksgiving is in two days and Christmas in a month; expect 100 to 300 themed launches a day and exactly this distribution.

## 4. What makes a coin pump in November 2026, from outside the data

- **Callouts are the engine, and the caller is the exit.** pump.fun's Callout Rewards program (since August) had paid $33M to about 55,000 callers by 17 Nov per co-founder Alon Cohen. Sparsity Research: $29.6M to 51,115 wallets, 10 wallets took 16%, median payout $13. For the callers it tracked, the median called token rose 6% in its first minute, was down 48% an hour later and 74% a day later; followers of 14 tracked callers were down about $926,000 one day after the calls. Bubblemaps alleged one caller made about $125,000 from 49 calls with linked wallets buying before the call and selling about three minutes after it (ownership not independently proven). On 19 Nov an influencer alleged pump.fun offered $100k a month to leave a rival app, conditional on far more callouts and "aping in and out of coins daily". pump.fun answered the criticism by reweighting rewards toward larger, longer-held tokens ("Diamond", 6 Nov).
- **The market shrank around the factories.** pump.fun had 92% of launchpad launches and 84% of launchpad volume in the 30 days to 10 Nov; 24.4M launches all-time; the top 25 deployer wallets launched 761,000 tokens with a sub-1% graduation rate. Coins reaching $10M: 207 in Q4 2024, 24 in Q3 2026. 312 tokens above $100k market cap, about one per 78,000 launches. A third of September's graduations needed three trades or fewer (self-bonds). In our month, crowd graduations fell from ~100 a day to ~5 a day. Fees were still $1.26M a day on $128M of spot volume on 20 Nov, 95% of it from coins on the curve or under $250k.

Put together: the situation that makes a coin pump hard now is a person with distribution (a caller with followers, a community that already exists, or an operator with capital) choosing it, and the pump lasts about as long as that person's exit takes. Organic story coins like Inuween still happen, at roughly one a week, and die on the same schedule.

Sources: [crypto.news, 19 Nov 2026, on the influencer offer and the Sparsity and Bubblemaps findings](https://crypto.news/pump-fun-alleged-100k-monthly-influencer-deal/) · [ChainCatcher, 11 Nov 2026, Sparsity study: launch share, deployers, callout payouts](https://www.chaincatcher.com/en/article/2303575) · [ChainCatcher, 7 Nov 2026, Diamond reward algorithm](https://www.chaincatcher.com/en/article/2302601) · [Bitquery-based market update, Nov 2026: 11.5M tokens, death and graduation rates](https://github.com/Ricosworks1/blockchain-payment-flow-analysis/releases/tag/market-update-memecoin-factory-79pct-day-one-death-rate-nov-2026) · [MemeFees snapshot, 20 Nov 2026: pump.fun fees and volume](https://www.asturati.com/2026/11/solana-memecoin-boom-network-upgrade.html) · [Phantom token page: Halloween Inu ATH and current state](https://phantom.com/tokens/solana/FK9eFwfetotEYmWHb3zr1hZkKZQLdtHG2hmJYhWppump) · [pnlpro: screeners, terminals, callouts and wallet trackers](https://pnlpro.fit/encyclopedia/meme-coins/finding-meme-coins/)
