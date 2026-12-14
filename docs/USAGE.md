# pumpscan

Scores a pump.fun token on every scam/success signal the scanner can measure and
prints a verdict, a risk score, and a heuristic outcome probability. Logs each
scan so you can label outcomes later and train a real model on your own data.

Works with zero API keys. Keys unlock deeper checks.

## Install

```
pip install -r requirements.txt
```

## Let it find coins itself (watch mode)

```
pip install websocket-client
python pumpscan.py watch
```

This runs forever and needs no input:

1. Discovers every new launch and every migration from PumpPortal's free websocket
   (`--poll` uses RugCheck's newest-tokens endpoint instead, no extra dependency).
2. Probes each launch's bonding curve 2, 10 and 30 minutes after creation (`--at`) in
   batches of 100 per RPC call, logging SOL raised, progress and the dev buy to
   `data/probes.jsonl`. That alone is a labeled dataset of every launch within a day.
3. Full-scans a launch once it meets your criteria at a probe: `--min-sol 3` (SOL in
   the curve, default), `--min-progress`, `--max-dev-buy-sol`, or `--all`. Budget with
   `--max-scans-per-hour` (default 60) and `--max-scans-per-day`. Every migration queues
   two scans, one at migration and one 20 minutes later, no criteria. Which queued scan
   gets a slot is described under "Which coin gets the scan" below.
4. Every hour, labels anything older than 24 hours: full scans by re-checking price and
   liquidity, probed launches by one batched curve read (graduated / not).

Then `python train.py` fits three models (probe-level graduation, pre-graduation,
post-graduation) and `scan` reports their probabilities. Re-run `train.py` weekly;
the research shows these models decay within weeks as the platform and the scammers
change.

With `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` set it also sends an alert for every
full scan at or under `--notify-max-risk` (default 45), a note when a scanned coin
graduates, a daily summary, and the result of the daily model refit (`--retrain-hours`,
needs scikit-learn). Bot setup: message @BotFather, /newbot, copy the token; send the bot
a message, open https://api.telegram.org/bot<TOKEN>/getUpdates and copy the chat id.

## Running it on a VPS

On a fresh Ubuntu droplet, as root, from the unzipped folder:

```
bash deploy/setup.sh
nano /opt/pumpscan/.env        # paste your Helius and Telegram values
systemctl start pumpscan
tail -f /opt/pumpscan/watch.log
```

`deploy/pumpscan.service` runs `watch` with the budgets in its `ExecStart` line, restarts
on crashes and starts on boot. Data lives in `/opt/pumpscan/data/` as append-only JSONL, so
restarts lose nothing and you can `scp` the folder home to train or inspect it. Useful:
`systemctl status pumpscan`, `systemctl restart pumpscan`, `journalctl -u pumpscan`.

### Probe timing and the RPC budget

The 2/10/30-minute probes are the dataset and the paper trader's decision points, so the
watcher protects them:

- A launch's `created_at` is the moment its message arrived on the feed, not the moment
  the main loop got to it.
- Every probe row carries `late_s`, the seconds between its slot (`created_at` +
  `t_minutes`) and the read. A probe more than 60 s late is still recorded and still marks
  open positions, but it is not a decision point: no paper entry, no strategy entry, no
  narrative alert, no scan. A slot that was missed entirely is skipped, never back-filled.
  When a study keys on `t_minutes`, filter on `late_s` (`dataset.probe_late_s(row)` derives
  it for rows written before 9 Dec 2026, where it is only as good as their `created_at`).
- `--rpc-daily-calls N` caps RPC calls per UTC day; `--rpc-probe-reserve R` (default 3500,
  at most half the cap) is what a full UTC day of probes needs, with some margin (they use
  about 120 calls an hour). The share of R for the hours still to come is held back from
  scans and labeling: all of it at 00:00 UTC, half at noon, none at midnight. So scans and
  labeling may spend N - R at the start of the day and nearly N by its end. Held flat, as
  it was until 14 Dec 2026, the reserve stopped them at N - R every evening with thousands
  of calls unused. A scan starts only with 150 calls of room left, so none is cut off
  halfway; scans are paused rather than run without their chain reads. The count is kept
  in `data/rpc_state.json` so a restart does not start a new budget.
- The hourly labeling pass and the model refit run in a worker thread; the next pass starts
  an hour after the last one ended. Scans still undecided a week after they were due are no
  longer re-checked. One scan runs per loop pass, with a probe tick in between.
- The 5-minute report line ends with `N late probes, M slots skipped`. Both should stay
  near zero; if they grow, the loop is being held up or the RPC is failing.

### Which coin gets the scan

The scan budgets (10 an hour and 150 a day on the service) are far below the flow: about
670 migrations a day, each queueing two scans, plus the curve checks. Until 9 Dec 2026
the queue was served oldest first and an hour's slots opened together. The `at-migration`
scan then ran a median of 55 minutes after the pool was created, two scans in three found
the coin already drained, and the daily cap ended the day's scans hours before midnight
UTC. Now:

- Slots are spread evenly over the clock. One scan starts per gap, and the gap is the
  longer of `3600 / max-scans-per-hour` and `86400 / max-scans-per-day`: 576 seconds on the
  service, so 150 scans a day around the clock instead of 10 an hour until the cap.
- A slot goes to the newest scan that is due: an at-migration scan first, then whatever
  else became due most recently.
- A scan that cannot start near its time is dropped, never run late: an at-migration scan
  after 15 minutes (`watch.AT_MIGRATION_MAX_LATE_S`), any other after an hour. The 5-minute
  report counts them as `dropped`; over a thousand a day is the flow exceeding the budget,
  not a fault.
- Every scan row carries `scan_late_s`, the seconds from the moment the scan was due to
  its start, and the log line of a scan ends with the same figure.
- A scan that fails uses its slot, so a failing source costs one attempt per slot and not
  the whole queue.

With more migrations than slots, nearly every scan is an at-migration scan. Curve checks
and post-migration scans run only when no migration is under 15 minutes old. They were
already starved: on 9 Dec the only curve checks ran in the 21 minutes after a restart.
More of them needs a larger budget (a paid RPC tier, or a Helius key), not a different
order.

## Scan a token

```
python pumpscan.py scan <mint>
python pumpscan.py scan <mint> --json          # full feature dump
python pumpscan.py scan <mint> --fast          # skip the slow chain walk (bundles, creator age)
python pumpscan.py scan <mint> --no-social     # skip website / telegram / X lookups
python pumpscan.py rules                       # list every rule and its weight
```

A full scan on the public RPC takes 15-30 seconds because the chain walk (bundle and
sniper detection, early-buyer balances, creator age) is paced to the public limit of
100 requests per 10 seconds. `--fast` skips that walk and finishes in a few seconds;
a Helius key makes the full scan fast.

Optional environment variables:

```
SOLANA_RPC_URL          default public mainnet RPC (100 req / 10 s, fine for a few scans)
HELIUS_API_KEY          uses Helius RPC (10 rps free) and counts holders exactly
SOLANATRACKER_API_KEY   bundlers / snipers / insiders / deployer history (Starter plan, ~15 EUR/mo)
X_BEARER_TOKEN          X account age, followers, and whether it mentions the token (Basic tier)
PUMPSCAN_DATA_DIR       where scans and labels are stored (default ./data)
```

## What it reads

Free, no key:

- DexScreener: price, market cap, liquidity, buys/sells, volume, price change, pair ages, paid-profile and boost orders
- RugCheck: risk labels, normalised score, top holders with insider flags, insider networks, LP lock %, holder count, creator, token extensions
- GoPlus: mint/freeze/metadata authorities, Token-2022 flags, top-10 holders, pool burn %
- Jupiter price v3: USD price, creation time, SOL price
- Solana RPC: mint account, bonding curve account (progress, reserves, creator, quote mint, Mayhem flag), top 20 token accounts with pool accounts excluded, creator balance, creation-slot buys (bundles), next-slot buys (snipers), how much the early buyers still hold, creator wallet age
- On-chain metadata JSON: twitter / telegram / website as pump.fun wrote them
- t.me/s/ preview page: Telegram subscriber count
- RDAP: website domain registration date

pump.fun's own frontend API is attempted but is Cloudflare-gated for servers; when it
fails the reply-count / King-of-the-Hill / livestream signals are simply reported as
unchecked.

## How the score works

`scanner/scoring.py` holds ~60 rules. Each rule has:

- `points`: added to the 0-100 risk score when it fires (negative = green flag)
- `floor`: hard red flags (active mint/freeze authority, dangerous Token-2022
  extensions, RugCheck rugged, unlocked LP after graduation) pin the score to a minimum
- `lr`: a likelihood ratio applied to the outcome model

The outcome model starts from a prior and multiplies in the likelihood ratios of every
rule that fired:

- on the curve: prior = P(graduate | virtual SOL reached), from Marino et al. 2026
  (30 SOL 0.6%, 50 SOL 10%, 80 SOL 35%, 100 SOL 64%)
- after graduation: prior = 15% chance of still being alive after the post-migration
  window (MELT 2026: ~84% of migrated tokens crash soon after)

Thresholds follow the vendor tables in the research report (Solana Tracker, Bubblemaps,
Mobula, RugCheck, GMGN). The likelihood ratios are hand-set and should be treated as a
starting point; the point of logging scans is to replace them.

Verdicts: AVOID (>=70), HIGH RISK (>=45), SPECULATIVE (>=25), RELATIVELY CLEAN.

## Building your own model

Every `scan` appends to `data/scans.jsonl`. Later, label outcomes:

```
python pumpscan.py autolabel               # re-checks scans older than 24h and labels them
python pumpscan.py label <mint> rugged     # or graduated / alive / faded / dead, by hand
python train.py                            # fits logistic models once you have ~100 labels per stage
```

Labels: `graduated` (bonded after the scan), `alive` (graduated, liquidity >= $10k and
price >= 50% of scan-time price), `faded` (graduated but below those marks), `rugged`
(liquidity < $2k or price < 10% of scan-time), `dead` (never bonded, no trades). The
autolabeler returns "undecided" rather than guessing when a re-check lacks data.

`train.py` saves `data/model_probe.json`, `data/model_pregrad.json` and
`data/model_postgrad.json`; `scan` automatically shows the trained probabilities next
to the heuristic once they exist. The probe model is the first one you will have
enough data for (a few days of `watch` gives thousands of labeled launches).

Practical advice from the literature (see the report): split by time, not randomly;
never use features that depend on the outcome window; judge by precision at the top
of the ranking and by simulated P&L, not accuracy; retrain when pump.fun changes its
rules (fees, Mayhem, holder rewards, USDC pairs all shifted the base rates in 2025-26).

## Measuring instead of guessing: the paper book, the narrative detector, the wallet watch

The watcher runs a multi-strategy paper book (`scanner/book.py`, `scanner/strategies.py`;
`python3 pumpscan.py book`): every idea is a strategy that opens positions on probe,
scan, migration or label events and is closed by the same events, net of pump.fun fees
and slippage. Four weeks in, every long strategy on the curve is negative and the only
positive lines are shorting the AVOIDs and (19 trades) `narrative_first`; the table is
the place to look before believing any new rule.

The narrative detector (`scanner/narrative.py`) scores every launch's name against
on-platform name bursts (logged as features, measured as no edge once SOL at 2 minutes is
known; the 11th+ copy of a burst is a mild negative) and against off-platform stories:
Google Trends, CoinGecko trending, Reddit, Hacker News and the calendar below, matched on
words that coin names rarely carry. `narrative:` Telegram lines, a full scan for any
such coin with 1+ SOL, and the `narrative_first` paper strategy measure it live.

### Wallet watch and grader

Who is worth following is decided by what their coins did, not by a label
(`scanner/wallets.py`):

- **Recording.** Every full scan already walks a coin's first buyers (the bundle and
  sniper window); those wallets are recorded against the coin. That is the only
  recording that works. The trade tap (`subscribeTokenTrade` on the PumpPortal socket
  for every coin with 2+ SOL at the 2-minute probe) and the live feed of watched
  wallets' buys (`subscribeAccountTrade`) were built when PumpPortal served them free.
  It now refuses both unless the socket is opened with an API key funded with SOL, and
  neither has ever recorded a trade on the droplet (found 14 Dec 2026). The watcher logs
  the refusal once, stops subscribing, and the 5-minute line says `trade feed refused by
  PumpPortal`. A funded key is a trading credential; this project is paper-only and does
  not hold one.
- **Grading.** When a coin's outcome arrives (probe label a day later, 1-day label),
  every wallet early on it is scored: hit = crowd graduation or alive a day later, rug =
  rugged/dead/gone. A wallet's grade is a shrunken hit rate over a trailing 30 days,
  `(hits + base_rate x 10) / (n + 10)`, where base_rate is the measured hit rate of all
  early buyers, so a 3-for-3 wallet sits below a 30-for-100 one and grades stay relative
  to the market as it is now. Regraded daily; cold wallets slide off by themselves.
- **Following.** The top 30 wallets with 5+ graded buys and a grade of at least twice the
  base rate, plus your seeds, are subscribed on the live feed (`subscribeAccountTrade`).
  A buy by one of them on a coin under 10 minutes old sends `wallet watch: <who> (12 of
  40 early buys worked, grade 0.31) bought X 45 s after launch for 1.2 SOL`, queues a
  full scan, marks the coin's probes (`watched_buys`, `watched_grade_max`,
  `watched_first_age`) and opens a `wallet_follow` paper position at that trade's curve
  price (30% stop, exit at 90% of graduation or 30 minutes; marked at the 2/10/30-minute
  probes). At most 3 alerts per wallet per hour, one per coin. None of this has happened
  live: with the trade feed refused, no watched wallet's buy has ever arrived, and
  `wallet_follow` has no positions.
- **Seeds.** `data/callers.txt`, one wallet per line with an optional handle
  (`<wallet> ansem`). Seeds alert on faith until they have 5 graded buys, then on record
  only; a seed that proves bad stops alerting and leaves the list. To find seeds from the
  chain: `python3 pumpscan.py seeds <mint> <mint> ...` prints the first-minute buyers of
  those coins and the wallets common to two or more of them.
- **Crews.** Wallets early on 10+ coins with a grade under half the base rate are
  sniper/bundler bots: never followed, and `early_serial_losers` (how many of a coin's
  first buyers are known crews) is a scan feature and an alert line.
- `python3 pumpscan.py wallets` prints the grades and who is being followed;
  `--no-wallets` disables all of it; `--wallet-top-k` and `--tap-min-sol` tune it.

The grader finds wallets that are early on coins that work. It cannot tell a skilled
wallet from one that knows it is watched and sells into its followers; the
`wallet_follow` line in `book` is the only judge of that.

### The crowd snapshot (record only)

For every coin with 3+ SOL in its curve at an on-time 2-minute probe the watcher writes
one row to `data/crowd.jsonl` (`scanner/crowd.py`):

- from DexScreener, one call for up to 30 coins: `buys`, `sells` and `volume_usd` of the
  bonding-curve pair since the coin was created, with `price_native` and
  `pair_created_at`;
- from RugCheck, one call a coin: `holders` (its total, which counts the curve's own
  account as one), `top1_pct` and `top10_pct` of the total supply with the curve left
  out, and `top1_circ_pct` and `top10_circ_pct` of the tokens sold so far;
- the timing: `age_s` (creation to the DexScreener answer), `read_late_s` (probe to that
  answer), `holders_late_s`, and `dex` and `rc`, which say `ok` or why a read is blank
  (`not listed`, `skipped: late`, `skipped: rugcheck paused`, or the error).

The reads run in a worker thread, so the probe loop makes no HTTP call for them, and
they use none of the RPC budget. A coin whose turn comes more than 45 s after its probe
is recorded as blanks, and RugCheck is left alone for ten minutes after a 429 so the
scans keep their source. There is no command-line flag for it; `cfg["crowd"] = False`
turns it off.

Nothing reads the file back: no rule, no strategy, no paper-trader input, no alert. The
question it exists to answer, and the bar for an answer, are in
`analysis/crowd2m.py`: within the same SOL level, does the half with more trades,
volume or holders bond often enough to pay? Run it after a week of rows.

Not in the snapshot: distinct traders who have already sold (that needs the per-trade
stream PumpPortal charges for) and pump.fun's viewer count (behind Cloudflare).

### Manufactured market caps, the float at 30 minutes, calendar themes

A `pool_pump` rule (AVOID, hard floor) catches the manufactured market caps: bonded
within 3 minutes of creation and 5x+ the migration cap. On the recorded month it fires
on 864 of the 876 self-bonded "$500k+" coins and on none of the 13 with a real curve.
The 30-minute probe records `top10_circ_pct_30m` (share of the tokens sold held by the
top 10 wallets) for coins with 5+ SOL, one holder read each, so the one curve-stage
signal that separated graduates from dumps is measured on every coin that matters.
`scanner/calendar_terms.txt` feeds dated themes (Thanksgiving, Christmas, New Year...)
to the narrative detector in the days before each date. Being first to a theme is worth
nothing (Halloween 2026: 1,319 launches, one ran, it was the 325th); the pick is what
the 2- and 10-minute probes measure.

### What the book settled, and what is still being tested (5 Dec 2026)

After 1,085 closed book positions and 93 paper trades: every curve-entry rule is
negative at every entry size (live −0.09 per SOL; on four replayed weeks −0.07 to −0.31
in every SOL bucket at both the 2- and 10-minute entries), no take-profit level rescues
it on the recorded 5-second marks, and the two "positive" lines were artifacts:
`ladder_avoid` was one manufactured pool pump marked at +6,377%, and `short_avoid`'s
+0.58 came from capping a short's loss at the stake (uncapped, the same 60 trades are
−0.51). Both are fixed: shorts are uncapped in `net_return`, and positions on coins the
`pool_pump` rule fires on are flagged `manufactured` and excluded from the book report,
which now also prints EV with the best trade removed.

The retired strategies are gone from `default_strategies()`; the book measures two things:

- `narrative_first`: enter at the 2-minute probe when the name matches a live off-platform
  story. The 5 Dec reading (65 entries, 7 bonds where 2.5 were expected, p = 0.015) did not
  survive the 8 Dec audit: only 22 of 73 entries were taken at a real 2-minute probe, with
  3 bonds and a negative EV without the best trade. It runs in the paper trader with
  5-second exits (`--paper-mode narrative`, 3+ SOL, 30% stop, 60-min hold) under a decision
  rule fixed in advance: over the first 100 entries, at least 8 bonds and a positive EV
  after dropping the best trade, or it is retired. An entry counts only if it was taken
  within 5 minutes of the launch's creation (amendment of 8 Dec 2026; `paper-report` lists
  the ones not counted). `paper-report` and the daily summary print the status
  (`narrative test: 3 of 100 entries, ... -> undecided; 5 not counted (...)`).
  Since 9 Dec 2026 each of its entries is also scanned straight after it is made, in a
  worker thread, and the result is written to `scans.jsonl` with reason `narrative-entry`
  and `entry_scan_s` (seconds from the entry to the end of the scan). Nothing acts on it:
  no alert, no follow-up, no input to the paper trader, the book or the wallet grader, and
  it is outside the hourly and daily scan budgets (at most 40 a day, none when only the
  probe reserve of the RPC budget is left). `python analysis/entry_scans.py data` reads
  those rows against the outcomes; a scan that finished after the position closed is not
  counted as evidence.
- `wallet_follow`: a graded wallet's buy, priced from a curve read when the account feed
  has no reserves. The grader's first 11 days found no wallet worth following and 19 crews;
  `known_crews` is a provisional scoring rule until the weekly evaluation measures it.

`evaluation/evaluate_rugpull.py` is the held-out rug-detection evaluation (time split,
precision / recall / false-alarm rate, charts). The retrain (every `--retrain-hours`, 24 by
default, which is what the service uses) runs it on the last 7 days and sends one line to
Telegram, so the operating threshold is checked against the
current market rather than the one it was fitted on.

## Extending

- `scanner/sources.py`: add a fetcher, store under `raw[...]`
- `scanner/features.py`: map it to a feature (None when missing)
- `scanner/scoring.py`: add a `@rule(...)`; unknown features never fire a rule
- `train.py`: add the feature name to `NUMERIC` or `BOOLEAN`

Ideas not yet implemented: funding-source tracing for early buyers (shared funder =
bundle), front-end vs bot trade share from instruction routing, Jito tip detection,
X username-history checks, image/IPFS hash dedupe for copycats, creator profile
checks through pump.fun's official API (api.pump.fun/v1, free key from
developers.pump.fun: linked socials, isVerified, callout history), and a websocket
listener (PumpPortal or logsSubscribe on the pump program) to scan every new mint
automatically.

## Limits

This is a risk screen, not a buy signal. Most pump.fun tokens go to zero regardless of
score, and scammers adapt to any public heuristic. Nothing here is financial advice.
