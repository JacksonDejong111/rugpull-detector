# Handoff: the state of the project as of 8 December 2026

This is what the sessions that built the project knew and the code does not say. The
numbers come from `docs/research/`, `evaluation/metrics.json` and the paper book; when
this file and a fresher `paper-report`, `book` or retrain line disagree, the
fresher output wins and this file should be updated.

## In one paragraph

A watcher on a small Hetzner droplet has recorded pump.fun launches since 22 October
2026 (bonding curve at 2, 10 and 30 minutes, full scans of the ones that draw money,
outcomes a day and a week later), and now also records who bought early, grades those
wallets by what their coins did, scores names against live stories, and runs a paper
trader. The record has large gaps and most of its probe rows are mistimed (see "The 8 Dec
audit"). Detecting what will die works (held-out ROC-AUC 0.81; at the training threshold
precision 86%, recall 80%, false-alarm rate 31%, on 30 Oct to 16 Nov). Finding what will
live does not: no curve-entry rule has shown a profit net of fees, and the one lead
(`narrative_first`) is in a pre-registered 100-entry paper test. With the watcher healthy it
takes about 10 entries a day (6 in the first 14 hours after the 9 Dec deploy), so the
verdict is due in the second half of December. The repository is the portfolio
write-up of the detection half.

## Timeline

- 21-22 Oct: research on every published rug-pull and success signal; scanner, rule layer and Telegram alerts; watcher deployed on the droplet.
- Week one: most "graduations" are the creator buying their own curve; the 2/10/30-minute probes and day-later labels became the core dataset (`docs/research/week-one-findings.md`).
- Early Nov: entity resolution of first buyers (shared fee payers, funders) added 9 Nov; narrative detector added about 17 Nov; curve-stage rescoring of "first to a name burst" removed after the lift turned out to be the SOL already in the curve (`docs/research/what-separates-winners-from-losers.md`).
- 20 Nov: stop-level study on the probe grid (`analysis/stop_bounds*.py`) and the minute-candle exit study (`exitstudy.py`, GeckoTerminal).
- 24 Nov: the "$500k+" study (`docs/research/manufactured-market-caps.md`): 97% of such coins are self-bonded pool pumps. Added the `pool_pump` rule, the wallet grader and watch, calendar terms, the 30-minute float read, seeds from the chain, the bot guard.
- 2 Dec: this repository: secrets scan of every file and the git history, `.gitignore`, held-out evaluation with charts, the README.
- 5 Dec: book audit. Two "positive" strategies were artifacts; shorts uncapped, manufactured prices flagged, retired strategies removed, the narrative paper test pre-registered and deployed.

- 8 Dec: audit of the live service after repeated crashes. Memory, probe-timing and RPC-budget faults fixed in the repository (tests 39 to 54). Deployed 9 Dec 02:43 UTC.
- 8 Dec: the narrative test's counting rule amended by the owner (entries taken within 5 minutes of creation only; 3 of the first 8 count). Tests 56. Deployed 9 Dec 07:38 UTC.
- 9 Dec: a record-only scan at each narrative entry, after the trader bought three NVIDIA launches by one creator inside 12 minutes. The entry rule is untouched. Tests 59. Deployed 9 Dec 21:03 UTC.

## The 8 Dec audit

What was wrong on the droplet, all measured there:

- Out of memory. The hourly labeling pass and the retrain loaded `probes.jsonl` whole (1.35M rows, about 2.8 GB as Python objects on a 3.8 GB box with no swap). 21 OOM kills since 27 Nov: one a day at the retrain until 7 Dec, then every 3-4 hours. The retrain never finished, so the last model refit is 26 Nov and the `held-out rug detection, last 7 days` line had never been sent.
- RPC budget. Every labeling pass re-read 588 scans that `judge_outcome` cannot decide (564 of them over a week old), about 3,900 calls a pass, and passes ran back to back because the hour was counted from the start of a pass. The 14,000 calls were gone 2-4 hours into the UTC day. Probes then failed until midnight UTC, when the whole day's backlog was read and logged as 2-, 10- and 30-minute probes within minutes. Scans made with the budget gone lost their chain reads: `bundled_pct` is missing on 66% of evaluation-eligible scans after 16 Nov (9% on 30-31 Oct) and was median-imputed. An OOM restart reset the in-memory call counter, so on 8 Dec the cap was not enforced at all.
- Creation times. `created_at` was the time the main loop got to a launch, and the loop was held 35-60 minutes by each labeling pass, so up to 1,035 launches share one creation second.
- What that did to the data: of 470,225 two-minute probe rows, 6% are clean (read on time, creation second shared by fewer than 5 launches) and 58% were read more than 3 minutes late. Clean share by period: 22-28 Oct 5%, 29 Oct-16 Nov 1%, 17 Nov-7 Dec 10%, 8-9 Dec 61%. Over 7-9 Dec the probe loop was ticking 28% of the time.
- What that does to the claims: every study keyed on `t_minutes` used those rows (the entry and stop studies, the `narrative_first` bond count, self-bond detection in the wallet grader). See the notes under "What failed" and "Running and being tested".

What the fix does (`scanner/dataset.py`, `chain.py`, `watch.py`, `train.py`, `tests/test_timing_budget.py`):

- The big files are streamed (`dataset.iter_jsonl`). Measured on the droplet's data from a scratch copy: the labeling read peaks at 72 MB, the probe training table at 206 MB against 2,840 MB with identical contents, and the evaluation output is byte-identical.
- `created_at` is the feed arrival time. Every probe row has `late_s`; a probe over 60 s late is recorded and marks open positions but is not a decision point (no paper entry, no strategy entry, no alert, no scan), and a missed slot is skipped, never back-filled. `dataset.probe_late_s(row)` derives lateness for older rows, where it is only as good as their `created_at`.
- 3,500 of the daily RPC calls are kept for probes (`--rpc-probe-reserve`); scans pause instead of running without chain reads; the counter is kept in `data/rpc_state.json` across restarts.
- Labeling and the retrain run in a worker thread (label events are applied by the main loop); the next pass starts an hour after the last one ended; scans still undecided a week after they were due are not re-checked (24 a pass instead of 588); one scan per loop pass.
- Paper positions record `created_at` and `entry_age_s`. No `PaperTrader` or `NarrativeFirst` parameter, entry rule or exit mark was changed: a probe taken hours late was never the 2-minute probe the registered rule names. The one change to the test itself is the owner's amendment on which entries count (see "Running and being tested").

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

The curve-entry and stop studies below were run on probe rows that the 8 Dec audit shows were mostly mistimed. None of them found a profit and nothing here is a reason to retry them, but quote them as "not shown to work" until `analysis/entry2m.py`, `analysis/entry_size.py` and `analysis/stop_bounds*.py` have been re-run on rows with `dataset.probe_late_s(row) <= 60`.

- Curve-entry rules, every variant: live paper trading was -0.090 SOL per SOL staked over 93 trades; four replayed weeks were -0.07 to -0.31 in every SOL-at-entry bucket at both the 2- and 10-minute entries (`analysis/entry_size.py`, `analysis/entry2m.py`).
- Stop placement: the stop level does not matter because fills happen after the dump; at the next observed price the loss is the same at every level (`analysis/stop_bounds.py`, `analysis/stop_bounds2.py`). Take-profit ladders were negative on the recorded 5-second marks.
- `short_avoid` (+0.58) was an artifact of capping a short's loss at the stake; uncapped, the same trades are -0.51. `ladder_avoid` (+0.44) was one manufactured pool pump marked at +6,377%. Both strategies are gone.
- Wallet following: after 11 days of grading, no wallet was worth following (base hit rate 5.7%; the best record was 4 of 27) and 19 bot crews were found. `wallet_follow` stays in the book as the only judge of the grader; `known_crews` is a provisional scoring rule until the weekly evaluation measures it.
- "First to a trending name" as a buy signal: the lift disappeared once SOL at 2 minutes was controlled for.
- Predicting rugs before migration: too few positives (104 post-graduation rugs among 1,845 labeled curve scans).
- Reddit's new.json returns nothing from the droplet; pump.fun's own frontend API is Cloudflare-gated for servers (reply count, King of the Hill and livestream are reported as unchecked).

## Running and being tested

- `narrative_first` in the book (8 Dec): 73 entries, 7 bonds, EV +0.15 per SOL, +0.04 without the best trade. Only 22 of the 73 were taken at a real 2-minute probe: 3 bonds, EV +0.09, -0.18 without the best trade, and all 3 bonds had 10+ SOL in the curve at entry (the 12 entries with 3-10 SOL had none). The earlier "7 bonds where 2.5 were expected, p = 0.015" counted 4 bonds entered hours late or at an unknown creation time; do not quote it.
- The paper test on 8 Dec: 8 entries, 0 bonds, EV -0.28. Five of the 8 were entered 61 to 725 minutes after creation in midnight flushes (all timed out flat); the 3 real ones (2.2-2.5 minutes after creation) are 0 bonds, EV -0.52. Six of the 8 matched on one Hacker News word. The owner's decision on 8 Dec: an entry counts only if it was taken within 5 minutes of creation (`PaperTrader.TEST_MAX_ENTRY_AGE_S = 300`). The 5 late ones are printed by `paper-report` as "not counted" and the line now reads `narrative test: 3 of 100 entries, 0 bonds (need 8), EV -0.518, EV without best -0.628 -> undecided; 5 not counted (entered more than 5 min after creation)`. The condition was written with the 8 outcomes known; it looks only at entry timing, and it made the running EV worse (the 5 dropped average -0.13, the 3 kept -0.52). Since the 9 Dec deploy an entry can only be taken on an on-time probe, so every new entry meets it. The first one on the new code (RALLY, 9 Dec 07:12 UTC, 135 s after creation, stopped at -0.54) made it `4 of 100 entries, 0 bonds, EV -0.523`. By 17:00 UTC the same day it read 9 of 100, 0 bonds, EV -0.414: the six entries on the new code were all taken 127 to 147 s after creation (5 stops, 1 timeout at +0.02; three of the stops hit within 36 seconds of entry).
- The pre-registered test, deployed 5 Dec: the paper trader in `narrative` mode enters at the 2-minute probe when the name matches a live off-platform story (score >= 2, 3+ SOL in the curve), 30% stop filled at the next 5-second mark, exit at 90% of the graduation price or after 60 minutes. Verdict after 100 entries: PASSED needs at least 8 bonds and EV > 0 with the best trade removed; otherwise FAILED and the strategy is retired. `paper-report` and the daily Telegram summary print `narrative test: N of 100 entries, X bonds (need 8), EV ..., EV without best ... -> undecided/PASSED/FAILED`. A pass is followed by a second 100 in a different month, still on paper. Do not tune anything while it runs.
- The retrain line: `held-out rug detection, last 7 days: precision .. recall .. false alarms ..`. It is sent at every retrain, which is every `--retrain-hours` (24 by default; the service does not set it), not weekly. Run by hand on 8 Dec from the droplet's data: 86 test tokens from 2 Dec, rug rate 67%, AUC 0.88, precision 94%, recall 59%, false alarms 7%, on scans that mostly lack their chain features.
- Entry scans, record only (9 Dec, live since 21:03 UTC). The owner asked for a rug check before each narrative entry after the trader bought three NVIDIA launches by one creator inside 12 minutes. The entry rule was left alone (hard rule 4). Instead each narrative entry is scanned in a worker thread straight after it is made, and the result is written to `scans.jsonl` with reason `narrative-entry` and `entry_scan_s` (seconds from the entry to the end of the scan). Nothing reads it back: no alert, no follow-up scan, no input to the paper trader, the book or the wallet grader, and it is outside the hourly and daily scan budgets (its own cap is 40 a day; skipped when only the probe reserve of the RPC budget is left). Keep it that way until the verdict: acting on these scans would be a new entry condition. `analysis/entry_scans.py` is the readout and was written before the first such scan existed: the screen is "keep RELATIVELY CLEAN or SPECULATIVE" (the paper trader's curve-mode `allowed_verdicts`), and a scan counts as evidence only if it finished while the position was still open. Before this none of the first 17 narrative entries had ever been scanned, and only 13 launches with 3+ SOL had been scanned within 6 minutes of creation in the first 15 hours of on-time data.
- What the first 12 counted entries matched (9 Dec 17:46 UTC, 0 bonds, EV -0.423): 7 on one word from Hacker News, whose feed is the 50 newest submissions and not the front page (`desktop`, `robot`, `llm`, `rally`, `delusional`, `kimchi`, `lean`); 2 on a generic word in a CoinGecko trending name (`artificial`, `protocol`); 3 on Google Trends (`nvidia`: three launches by one creator, each about 9 SOL at 2 minutes and 0.2-0.3 SOL at 10). The matcher is the weak part of the strategy, and the one real trend lost the same way. Nine of the 12 had lost three quarters of their SOL by the 10-minute probe.
- The 9 Dec screen study (`analysis/screen2m.py`; 517 launches with 3+ SOL at an on-time 2-minute probe, 02:43 to 17:50 UTC; outcomes from the on-time 10- and 30-minute probes, before fees): 44% were under 1 SOL at 10 minutes, 6.6% bonded, and the mean price move was -11% at 10 minutes and -19% at 30. A story match selected nothing (9 matched: none bonded, -34% at 30 minutes; 508 unmatched: 6.7% bonded, -19%). A creator with another launch in the 6 hours before (104 launches) died more often (65% under 1 SOL at 10 minutes against 38%) and bonded more often (12.5% against 5.1%); a ticker already launched in the hour before did the same (57% against 38%, 9.6% against 4.8%). Neither is a screen: they mark the self-bonders as well as the dumpers. Fifteen hours of data; re-run it before quoting it.
- The wallet grader keeps regrading daily (grade = (hits + base_rate x 10) / (n + 10) over a trailing 30 days; watchlist = top 30 with 5+ graded buys and a grade of at least twice the base rate, plus seeds; bots at more than 5 buys an hour or 30 a day are never alerted on).
- Entity-resolution and 30-minute float features are accumulating labels; they postdate most of the training data and were dropped from the README evaluation rather than evaluated on a handful of rows.

## Data

- Lives on the droplet in `/opt/pumpscan/data/` (hundreds of MB; `ssh pumpscan du -sh /opt/pumpscan/data` before copying). The schema file `data/README.md` was never committed (open item 10). The repository has no data.
- Probe rows written after the 8 Dec fix carry `late_s`; `rpc_state.json` is the RPC call counter for the current UTC day (a rebuildable cache); paper positions carry `created_at` and `entry_age_s`. Scan rows with reason `narrative-entry` (from 9 Dec) are the record-only scans of narrative entries and carry `entry_scan_s`.
- To work on it locally: `scp -r pumpscan:/opt/pumpscan/data ./data` into the repo root (gitignored), then the `evaluation/` and `analysis/` scripts take `data` as their data directory.
- `watch.log` is the only log. Read it over ssh; do not copy it into the repository folder.
- The sandbox that built the project lost its files twice; the repository and the droplet are the only sources of truth. Nothing of value exists outside them.

## Operations notes

- The service writes to `/opt/pumpscan/watch.log`; the journal only has start/stop lines.
- `.env` is loaded by systemd; after editing it, `systemctl restart pumpscan`.
- After copying files to `/opt/pumpscan`, `chown -R pumpscan:pumpscan /opt/pumpscan` or the service cannot write its data.
- Budgets in the service line: 10 scans an hour, 150 a day, 14,000 RPC calls a day (Alchemy free tier), scans for launches with 10+ SOL. Of the 14,000, the last 3,500 are for probes only (`--rpc-probe-reserve`, a default, not in the service line); probes use about 2,900 a day. The trade taps are capped at 1,500 live subscriptions.
- First five hours on the new code (9 Dec 02:43 to 07:35 UTC): three labeling passes ran in the worker (the first took 3.5 minutes and wrote 1,072 labels), 3,413 probe rows with none over 60 s late (max 36.5 s), 0 slots skipped, 2,580 RPC calls by 07:35 where the 14,000 used to be gone by 04:00, service memory 165 MB, no OOM.
- The next nine hours (9 Dec 07:38 to 17:03 UTC, after the second deploy): 8,700 probe rows, none over 60 s late (max 31 s), 0 slots skipped in every report, 8 labeling passes, service memory 232 MB (peak 257 MB), no restart. RPC use ran at about 590 calls an hour, most of it in a burst each hour when the scan budget and the labeling pass come round; at that rate scans and labeling reach their 10,500-call limit some three hours before midnight UTC and pause while the probes carry on. The split between scans and labeling has not been measured.
- Ubuntu's unattended upgrades restart the service now and then (9 Dec 06:43 UTC, twice within six seconds, with ssh and the journal). It is not a crash: `NRestarts` stays 0 and the journal shows `Stopping`, not a kill. Any restart moves the next retrain to about 25 hours later, because the retrain clock starts at the first labeling pass after a start.
- The 5-minute report line ends with `N late probes, M slots skipped`. Both should stay near zero. If they grow, the loop is being held up or the RPC is failing, and the rows written meanwhile are flagged by `late_s`.
- The PumpPortal account-trade feed carries no reserves, so `wallet_follow` prices from a curve read.
- GeckoTerminal (minute candles for `exitstudy.py`) was reachable from the droplet, not from the build sandbox.
- From Windows, `scp` does not expand `~` on the remote side in the way one expects; give explicit paths, and use `$env:USERPROFILE\Downloads\` locally.
- The Windows checkout has CRLF line endings (`core.autocrlf=true`); the droplet's files are LF and match the committed blobs. Do not `scp` the working tree as it is: `deploy/setup.sh` would not run and the unit file is untested with CRLF. The 9 Dec deploy went from an LF copy (carriage returns stripped, zero CR bytes checked before copying). A `.gitattributes` with `* text=auto eol=lf` would remove the problem.

## Open items

1. Rotate the Telegram bot token, the Alchemy key and the Helius key: all three were pasted into chats and the old `watch.log` carried RPC URLs with keys before redaction was added. Update `/opt/pumpscan/.env`, restart the service, confirm a Telegram line arrives.
2. Flip the repository to public when the README is final. It is private today.
3. The narrative verdict, then the second 100 if it passes. It stands at 9 of 100 on 9 Dec 17:00 UTC, after the 8 Dec amendment (see "Running and being tested"). At about 10 entries a day the first 100 complete around 18-20 Dec; the one-a-day pace seen before was the broken watcher, not the strategy.
4. Re-fit the detection threshold on recent data only if the retrain line shows false alarms well above budget.
5. README "What I'd do next": per-week evaluation table, evaluate the entity-resolution signals once they have a few thousand labels, time-series features from the probes and trade taps, cost-sensitive thresholds, cross-check the rug label against an independently curated list.
6. Backlog from `docs/USAGE.md` (not started): funding-source tracing, front-end vs bot trade share, Jito tip detection, image hash dedupe for copycats, pump.fun official API (creator profile, callout history).
7. The 8 Dec fixes went live 9 Dec 02:43 UTC and the first five hours were clean (see the operations notes). Still to confirm after a full day: no OOM line in `journalctl -k`, `late probes` and `slots skipped` near zero in the 5-minute report, `rpc calls today` under 14,000 at 23:00 UTC, a retrain line in Telegram.
8. Re-run the entry and stop studies on on-time probe rows (see "What failed").
9. The README numbers are for 30 Oct to 16 Nov. On the data to 8 Dec, `--split 2026-10-30` gives 510 test tokens, AUC 0.76, precision 80%, recall 85%, false alarms 50%; part of that is scans without chain features. Decide whether the README keeps the frozen window (and says so) or is refreshed from a new `metrics.json`.
10. `data/README.md` does not exist: the `!data/README.md` line in `.gitignore` has no effect under the ignored `data/` directory, so the file the README points to was never committed. Write it and fix the ignore pattern (`data/*` then `!data/README.md`), checking that nothing else in `data/` becomes trackable.
11. `book` still prints retired strategies from their stored returns (`short_avoid +0.58` is the capped figure the 5 Dec audit rejected). Filter the report to live strategies or recompute.
12. The Telegram narrative line says `no copies on pump.fun yet` whenever the matched term has fewer than 4 launches in the clock hour. That was false for the second and third NVIDIA on 9 Dec. Wording only (the first three coins of a term score the same either way); fix it in `NarrativeDetector.alert`.
13. At the narrative verdict, run `python analysis/entry_scans.py data` and record what the screen fixed in advance would have done, before proposing any screened variant. A screened variant is a new strategy with its own pre-registered 100 entries, not a change to this one.

## Decisions and why

- Logistic regression as the headline model so every signal's direction is readable; gradient boosting only as a check that the linear model leaves no signal behind.
- The operating point is chosen on training data for a stated false-alarm budget and applied unchanged to the test set; the README reports what happened to it, because that is the operational lesson.
- `pool_pump` uses two conditions (bonding time, cap) instead of the three in the original note because the two alone separate 864 of 876 with zero false positives on the 13 real curves.
- Narrative scoring matches on words coin names rarely carry (`common_words.txt`, Zipf >= 4.5), gates stories to under 0.5 launches an hour, and warms up for 24 hours, because the raw feeds were all noise.
- Wallet grades are shrunk toward a measured base rate so a 3-for-3 wallet sits below a 30-for-100 one and grades stay relative to the current market. Seeds alert on faith only until they have 5 graded buys.
- The narrative test counts only entries taken within 5 minutes of creation (8 Dec amendment). The alternative was restarting the count; keeping the 3 real entries and dropping the 5 stale ones by a timing-only rule loses no valid data and cannot be steered by results. Ages for the 8 entries that predate the recorded `entry_age_s` come from `probes.jsonl` and are cached in `paper_entry_age_state.json`.
- Shorts are uncapped and manufactured prices are flagged because both artifacts had made losing lines look profitable. The book report prints EV with the best trade removed for the same reason.
- The paper trader marks at 5-second intervals while the book marks at the probes, so the paper trader is the finer judge of the same strategy.
- Everything is paper. The detection result is real and publishable; the trading result so far is that there is nothing to trade.
