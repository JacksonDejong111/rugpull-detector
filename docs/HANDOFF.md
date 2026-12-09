# Handoff: the state of the project as of 8 December 2026

This is what the sessions that built the project knew and the code does not say. The
numbers come from `docs/research/`, `evaluation/metrics.json` and the paper book; when
this file and a fresher `paper-report`, `book` or weekly retrain line disagree, the
fresher output wins and this file should be updated.

## In one paragraph

A watcher on a small Hetzner droplet has recorded every pump.fun launch since 22 October
2026 (bonding curve at 2, 10 and 30 minutes, full scans of the ones that draw money,
outcomes a day and a week later), and now also records who bought early, grades those
wallets by what their coins did, scores names against live stories, and runs a paper
trader. Detecting what will die works (held-out ROC-AUC 0.81; at the training threshold
precision 86%, recall 80%, false-alarm rate 31%). Finding what will live does not: every
curve-entry rule is negative net of fees, and the one lead that survived scrutiny
(`narrative_first`) is in a pre-registered 100-entry paper test that will decide itself
around New Year. The repository is the portfolio write-up of the detection half.

## Timeline

- 21-22 Oct: research on every published rug-pull and success signal; scanner, rule layer and Telegram alerts; watcher deployed on the droplet.
- Week one: most "graduations" are the creator buying their own curve; the 2/10/30-minute probes and day-later labels became the core dataset (`docs/research/week-one-findings.md`).
- Early Nov: entity resolution of first buyers (shared fee payers, funders) added 9 Nov; narrative detector added about 17 Nov; curve-stage rescoring of "first to a name burst" removed after the lift turned out to be the SOL already in the curve (`docs/research/what-separates-winners-from-losers.md`).
- 20 Nov: stop-level study on the probe grid (`analysis/stop_bounds*.py`) and the minute-candle exit study (`exitstudy.py`, GeckoTerminal).
- 24 Nov: the "$500k+" study (`docs/research/manufactured-market-caps.md`): 97% of such coins are self-bonded pool pumps. Added the `pool_pump` rule, the wallet grader and watch, calendar terms, the 30-minute float read, seeds from the chain, the bot guard.
- 2 Dec: this repository: secrets scan of every file and the git history, `.gitignore`, held-out evaluation with charts, the README.
- 5 Dec: book audit. Two "positive" strategies were artifacts; shorts uncapped, manufactured prices flagged, retired strategies removed, the narrative paper test pre-registered and deployed.

## Settled (do not re-derive)

- 318,430 launches probed 22 Oct to 16 Nov; 12,003 tokens fully scanned; 1,864 tokens live right after migration form the evaluation set (1,524 train to 29 Oct, 340 test from 30 Oct). Rug rate 68% train, 70% test.
- Held-out detection, logistic regression on 48 signals, threshold 0.77 chosen for 10% false alarms on train: precision 86%, recall 80%, false-alarm rate 31%, ROC-AUC 0.81, PR-AUC 0.90. Gradient boosting at p >= 0.5: AUC 0.86, precision 83%, recall 89%. Hand-written rules (AVOID): precision 83%, recall 13%.
- The threshold did not survive the November regime change (10% planned false alarms became 31%). The weekly retrain now re-runs the evaluation on the last 7 days and sends one Telegram line; the operating threshold is re-fitted on recent data when the false-alarm rate drifts well above the budget, not before.
- The signals that carry the decision: top-20 and top-1 holder share, bundle wallets in the creation block, whether early buyers still hold at migration, liquidity relative to market cap. Dev holding, dev-sold flags and social links are near the bottom.
- On the curve the famous signals (bundle share, sniper share, dev holding, RugCheck score, socials) do not separate future graduates from dumps; float concentration is the one curve-stage discriminator, so `top10_circ_pct_30m` is now recorded at the 30-minute probe for coins with 5+ SOL.
- 97% of coins that print $500k+ are manufactured: bonded within 3 minutes of creation, thousands of sybil holders, washed volume, liquidity a fraction of a percent of cap. `pool_pump` (bonded < 3 min and market cap >= $250k, floor 70) fires on 864 of the 876 self-bonds and on none of the 13 real curves.
- Of 13 real "$500k+" coins in a month, 12 were dead within 3 days; the pump happens in the first hour after migration; where a driver is visible it is one caller's post. Callouts are the engine (pump.fun had paid about $33M in callout rewards by 17 Nov; for tracked callers the median called token was down 74% a day later).
- Narratives: knowing the theme early is worth almost nothing (Halloween: 1,319 themed launches, 8 crowd graduations, one ran, and it was the 325th Halloween coin of the week). The 11th+ copy of a name burst is a mild negative (`late_copy`).

## What failed (do not retry without new evidence)

- Curve-entry rules, every variant: live paper trading was -0.090 SOL per SOL staked over 93 trades; four replayed weeks were -0.07 to -0.31 in every SOL-at-entry bucket at both the 2- and 10-minute entries (`analysis/entry_size.py`, `analysis/entry2m.py`).
- Stop placement: the stop level does not matter because fills happen after the dump; at the next observed price the loss is the same at every level (`analysis/stop_bounds.py`, `analysis/stop_bounds2.py`). Take-profit ladders were negative on the recorded 5-second marks.
- `short_avoid` (+0.58) was an artifact of capping a short's loss at the stake; uncapped, the same trades are -0.51. `ladder_avoid` (+0.44) was one manufactured pool pump marked at +6,377%. Both strategies are gone.
- Wallet following: after 11 days of grading, no wallet was worth following (base hit rate 5.7%; the best record was 4 of 27) and 19 bot crews were found. `wallet_follow` stays in the book as the only judge of the grader; `known_crews` is a provisional scoring rule until the weekly evaluation measures it.
- "First to a trending name" as a buy signal: the lift disappeared once SOL at 2 minutes was controlled for.
- Predicting rugs before migration: too few positives (104 post-graduation rugs among 1,845 labeled curve scans).
- Reddit's new.json returns nothing from the droplet; pump.fun's own frontend API is Cloudflare-gated for servers (reply count, King of the Hill and livestream are reported as unchecked).

## Running and being tested

- `narrative_first` in the book: 65 entries, 7 bonds where the same entries without the story filter would be expected to bond 2.5 times (p = 0.015), EV +0.22 per SOL but +0.001 without the best two trades.
- The pre-registered test, deployed 5 Dec: the paper trader in `narrative` mode enters at the 2-minute probe when the name matches a live off-platform story (score >= 2, 3+ SOL in the curve), 30% stop filled at the next 5-second mark, exit at 90% of the graduation price or after 60 minutes. Verdict after 100 entries: PASSED needs at least 8 bonds and EV > 0 with the best trade removed; otherwise FAILED and the strategy is retired. `paper-report` and the daily Telegram summary print `narrative test: N of 100 entries, X bonds (need 8), EV ..., EV without best ... -> undecided/PASSED/FAILED`. A pass is followed by a second 100 in a different month, still on paper. Do not tune anything while it runs.
- The weekly retrain line: `held-out rug detection, last 7 days: precision .. recall .. false alarms ..`.
- The wallet grader keeps regrading daily (grade = (hits + base_rate x 10) / (n + 10) over a trailing 30 days; watchlist = top 30 with 5+ graded buys and a grade of at least twice the base rate, plus seeds; bots at more than 5 buys an hour or 30 a day are never alerted on).
- Entity-resolution and 30-minute float features are accumulating labels; they postdate most of the training data and were dropped from the README evaluation rather than evaluated on a handful of rows.

## Data

- Lives on the droplet in `/opt/pumpscan/data/` (hundreds of MB; `ssh pumpscan du -sh /opt/pumpscan/data` before copying). Schemas in `data/README.md`. The repository has no data.
- To work on it locally: `scp -r pumpscan:/opt/pumpscan/data ./data` into the repo root (gitignored), then the `evaluation/` and `analysis/` scripts take `data` as their data directory.
- `watch.log` is the only log. Read it over ssh; do not copy it into the repository folder.
- The sandbox that built the project lost its files twice; the repository and the droplet are the only sources of truth. Nothing of value exists outside them.

## Operations notes

- The service writes to `/opt/pumpscan/watch.log`; the journal only has start/stop lines.
- `.env` is loaded by systemd; after editing it, `systemctl restart pumpscan`.
- After copying files to `/opt/pumpscan`, `chown -R pumpscan:pumpscan /opt/pumpscan` or the service cannot write its data.
- Budgets in the service line: 10 scans an hour, 150 a day, 14,000 RPC calls a day (Alchemy free tier), scans for launches with 10+ SOL. The trade taps are capped at 1,500 live subscriptions.
- The PumpPortal account-trade feed carries no reserves, so `wallet_follow` prices from a curve read.
- GeckoTerminal (minute candles for `exitstudy.py`) was reachable from the droplet, not from the build sandbox.
- From Windows, `scp` does not expand `~` on the remote side in the way one expects; give explicit paths, and use `$env:USERPROFILE\Downloads\` locally.

## Open items

1. Rotate the Telegram bot token, the Alchemy key and the Helius key: all three were pasted into chats and the old `watch.log` carried RPC URLs with keys before redaction was added. Update `/opt/pumpscan/.env`, restart the service, confirm a Telegram line arrives.
2. Flip the repository to public when the README is final. It is private today.
3. The narrative verdict around New Year, then the second 100 if it passes.
4. Re-fit the detection threshold on recent data only if the weekly line shows false alarms well above budget.
5. README "What I'd do next": per-week evaluation table, evaluate the entity-resolution signals once they have a few thousand labels, time-series features from the probes and trade taps, cost-sensitive thresholds, cross-check the rug label against an independently curated list.
6. Backlog from `docs/USAGE.md` (not started): funding-source tracing, front-end vs bot trade share, Jito tip detection, image hash dedupe for copycats, pump.fun official API (creator profile, callout history).

## Decisions and why

- Logistic regression as the headline model so every signal's direction is readable; gradient boosting only as a check that the linear model leaves no signal behind.
- The operating point is chosen on training data for a stated false-alarm budget and applied unchanged to the test set; the README reports what happened to it, because that is the operational lesson.
- `pool_pump` uses two conditions (bonding time, cap) instead of the three in the original note because the two alone separate 864 of 876 with zero false positives on the 13 real curves.
- Narrative scoring matches on words coin names rarely carry (`common_words.txt`, Zipf >= 4.5), gates stories to under 0.5 launches an hour, and warms up for 24 hours, because the raw feeds were all noise.
- Wallet grades are shrunk toward a measured base rate so a 3-for-3 wallet sits below a 30-for-100 one and grades stay relative to the current market. Seeds alert on faith only until they have 5 graded buys.
- Shorts are uncapped and manufactured prices are flagged because both artifacts had made losing lines look profitable. The book report prints EV with the best trade removed for the same reason.
- The paper trader marks at 5-second intervals while the book marks at the probes, so the paper trader is the finer judge of the same strategy.
- Everything is paper. The detection result is real and publishable; the trading result so far is that there is nothing to trade.
