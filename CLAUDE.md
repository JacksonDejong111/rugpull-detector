# pumpscan / rugpull-detector

Rug-pull detection for new pump.fun (Solana) tokens: a live watcher that collects the
data, a rule layer and a fitted model that score each token, a held-out evaluation, and a
paper-trading harness that measures whether any signal is tradable. The public face
(`README.md`) is a fraud-detection portfolio piece. Nothing here trades real money and
nothing may be added that does.

The state of the project, what is settled and what is still being tested is in
docs/HANDOFF.md, loaded below. Read it before proposing any change to scoring, strategies
or the paper trader.

@docs/HANDOFF.md

## Layout

- `scanner/watch.py`: the live loop. PumpPortal websocket feed, 2/10/30-minute bonding-curve probes, scan scheduling, record-only scans of narrative entries, day-later labels, trade taps, wallet watch, paper trader, daily summary, weekly retrain.
- `scanner/sources.py`, `scanner/chain.py`: fetchers (DexScreener, RugCheck, GoPlus, Jupiter, Solana RPC) stored under `raw[...]`; RPC client, curve reads, early trades, `redact()` for keys.
- `scanner/features.py`: ~150 features per token, `None` when unknown.
- `scanner/scoring.py`: `@rule(id, group, points, lr, why, floor=None)`; 74+ rules into a 0-100 risk score, a verdict and likelihood ratios. `floor` pins the score (hard AVOID).
- `scanner/narrative.py`: on-platform name bursts and off-platform story matching (Google Trends, CoinGecko trending, HN, `calendar_terms.txt`), with `common_words.txt`, a rarity gate and a 24h warm-up.
- `scanner/wallets.py`: the self-updating wallet grader (`WalletBook`, `Outcomes`), bot guard, seeds (`data/callers.txt`).
- `scanner/crowd.py`: the crowd snapshot at the 2-minute probe (buys, sells and volume from DexScreener, holders from RugCheck), written to `data/crowd.jsonl` by the watcher. Record only: nothing reads it back.
- `scanner/paper.py`: `PaperTrader`, mode `narrative` (live) or `curve` (retired), with the pre-registered 100-entry test.
- `scanner/book.py`, `scanner/strategies.py`: multi-strategy paper book; `default_strategies()` is `NarrativeFirst` and `WalletFollow` only.
- `scanner/dataset.py`: `judge_outcome` and dataset assembly. `scanner/notify.py`: Telegram.
- `evaluation/evaluate_rugpull.py`: the held-out evaluation (time split, precision / recall / false-alarm rate, charts, `metrics.json`); `run()` is also called by the weekly retrain.
- `train.py`, `evaluate.py`, `backtest.py`, `replay.py`, `exitstudy.py`: models, drift checks, replays, the minute-candle exit study.
- `analysis/`: the one-off studies behind the "what didn't work" conclusions; re-runnable on `data/`.
- `deploy/`: `setup.sh`, `pumpscan.service`, `env.example`. `tests/`: 91 tests (4 need scikit-learn and are skipped without it).
- `docs/USAGE.md`: operator manual. `docs/research/`: findings with the numbers. `data/README.md`: file schemas.

## Commands

```
python -m venv .venv && .venv\Scripts\Activate.ps1      # Windows; Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m pytest tests -q                                # must be green before every commit
python pumpscan.py scan <mint> [--fast] [--json]
python pumpscan.py rules | wallets | book | paper-report | seeds <mint> ... | autolabel
python evaluation/evaluate_rugpull.py --data-dir data --split auto --no-charts   # last 7 days held out
python evaluation/evaluate_rugpull.py --data-dir data --split 2026-10-30        # the README numbers
python analysis/entry2m.py data                          # and the other analysis/ scripts
python analysis/crowd2m.py data                          # buying at 2 minutes by SOL bucket, then by the crowd snapshot
```

## Where it runs

- A Hetzner droplet (Ubuntu), systemd service `pumpscan`, code in `/opt/pumpscan`, venv `/opt/pumpscan/.venv`, runs as user `pumpscan`. Reach it as `ssh pumpscan`: the alias lives in the operator's `~/.ssh/config`; the IP is deliberately not in this repo.
- Logs go to `/opt/pumpscan/watch.log`, not the journal (`journalctl -u pumpscan` shows only systemd lines).
- Data is `/opt/pumpscan/data/*.jsonl`, append-only. Copy it home with `scp -r pumpscan:/opt/pumpscan/data ./data`; `data/` is gitignored. Do not copy `watch.log` into the repo folder: old copies carried keys.
- Secrets are in `/opt/pumpscan/.env`, loaded by systemd: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `SOLANA_RPC_URL` (Alchemy), `HELIUS_API_KEY` (unset), `PUMPSCAN_DATA_DIR`.
- The service arguments are in `deploy/pumpscan.service` (`watch --paper --paper-mode narrative --paper-min-sol 3 --paper-stop 0.3 --paper-max-hold 60 ...`). To change them, edit that file and deploy.

Deploy, from the repo root after the tests pass (from the Windows checkout, copy from an LF staging copy instead: the working tree is CRLF, see the operations notes in docs/HANDOFF.md):

```
scp -r scanner evaluation tests deploy pumpscan.py train.py evaluate.py backtest.py replay.py exitstudy.py pumpscan:/opt/pumpscan/
ssh pumpscan "cp /opt/pumpscan/deploy/pumpscan.service /etc/systemd/system/pumpscan.service && chown -R pumpscan:pumpscan /opt/pumpscan && systemctl daemon-reload && systemctl restart pumpscan && sleep 20 && grep -i 'wallet\|watching\|traceback\|paper' /opt/pumpscan/watch.log | tail -5"
```

Check on it: `ssh pumpscan "tail -n 50 /opt/pumpscan/watch.log"` and
`ssh pumpscan "cd /opt/pumpscan && .venv/bin/python pumpscan.py paper-report"` (also `book`, `wallets`).

## Hard rules

1. Never commit `.env`, `data/`, logs, API keys, the droplet IP, or the owner's personal email. Commits use the GitHub noreply identity already in the history. `.gitignore` is the guard; do not weaken it. If a key or IP shows up in a file, a log paste or a test fixture, stop and say so before doing anything else.
2. Never print RPC URLs or keys. Errors pass through `chain.redact()`; the watch log once leaked keys, which is why this exists.
3. Paper only. No wallet private keys, no transaction signing, no swap code, no "execute" flag, ever. If asked, say the project is paper-only by design and stop there.
4. The narrative paper test is pre-registered: over the first 100 entries, at least 8 bonds and a positive EV with the best trade removed, or the strategy is retired. One amendment, the owner's on 8 Dec 2026: an entry counts only if it was taken within 5 minutes of the launch's creation (`PaperTrader.TEST_MAX_ENTRY_AGE_S`), which drops 5 entries made hours late by the probe-timing fault; do not add another condition. Until `paper-report` prints PASSED or FAILED, do not change `NarrativeFirst` or `PaperTrader` parameters (min SOL, stop, hold, score threshold), the entry rule or the exit marks. A pass is followed by a second 100 entries in a different month, still on paper.
5. Do not re-add retired ideas without new evidence: curve-momentum entries at any size or time, take-profit ladders, stop-level tuning, shorting AVOIDs, following top-graded wallets, "first to a trending name". The numbers are in docs/HANDOFF.md and `docs/research/`.
6. A new signal is measured before it is believed: `features.py` (None when unknown) -> a `scoring.py` rule (unknown features never fire) -> the weekly held-out line and the book judge it. Never use a feature that depends on the outcome window.
7. Split by time, never randomly. Training data is earlier than test data.
8. `README.md` is the public face: no hype, no trading claims, keep "Not financial advice", change its numbers only from a fresh `evaluation/metrics.json`.
9. Keep the tests green and add a test for every rule, strategy or watcher change.

## Conventions

- Python 3.12, standard library first; scikit-learn and matplotlib only in training and evaluation.
- Plain text everywhere: no emoji, no decorative formatting in code, comments, logs or Telegram lines. One Telegram line per event.
- JSONL data files are append-only; never rewrite one in place. `*_state.json` files are rebuildable caches.
- Fees and fills: `net_return` in `strategies.py` (1.25% fee, 1% slippage, priority fee per 0.1 SOL); shorts are uncapped; a stop fills at the next observed price, never at the stop level.
- Positions on coins where `pool_pump` fired are `manufactured` and excluded from the book report.

## Working with the owner

- Direct, honest feedback. Say when something is wrong, not worth doing, or not supported by the data. No reassurance padding.
- Concise, paste-ready output. He runs Windows PowerShell locally; the droplet is Linux.
- Lead with the answer or the deliverable. Do not recap steps.
- When he pastes new `paper-report`, `book`, `wallets` or retrain output, read it against the pre-registered rule and the held-out metrics first, then suggest, if anything.
