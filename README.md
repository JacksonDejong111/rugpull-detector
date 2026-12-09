# Classifying rug-pull scams in new pump.fun tokens from on-chain signals

A data pipeline and classifier for a specific fraud question: when a new Solana meme
token leaves its launch platform (pump.fun) and starts trading on a public pool, can the
signals readable at that moment say whether it will be rug-pulled within 24 hours?

Everything here was built and run between 21 October and 24 November 2026. The numbers
below come from a held-out evaluation on tokens the model never saw, later in time than
its training data. Not financial advice; this repository makes no claims about trading.

## The question

pump.fun launches roughly 20,000 tokens a day. A token starts on a bonding curve; if
buyers put in about 85 SOL it "graduates" to a liquidity pool where it trades freely.
Most graduated tokens lose nearly all their value within a day. Some of that is ordinary
failure. A lot of it is engineered: the creator or a coordinated group holds most of the
supply, pumps the pool, and sells into whoever follows.

The detection question is narrower than "will this coin go up": given a token that is
**live** right after migration (real liquidity, a real market cap) and only the
information available at that moment, flag the ones that will be **rug-pulled**, defined
as liquidity under $2,000 or price under 10% of the scan-time price within 24 hours.

## The data

I wrote a watcher (`scanner/watch.py`) that subscribes to the launch feed, snapshots
every launch's bonding curve at 2, 10 and 30 minutes, runs a full scan on the ones that
draw money, and comes back a day (and 3 and 7 days) later to record what happened. It ran
on a small VPS from 22 October to 16 November 2026 for the data used here and continued
after that.

| | count |
|---|---|
| launches observed at 2/10/30 minutes | 318,430 (306,897 with a day-later outcome) |
| tokens fully scanned (~150 signals each) | 12,003 (19,435 scans) |
| scanned tokens with a 24-hour outcome | 11,251 |
| tokens scanned within 60 min of migration, with an outcome | 6,502 |
| of those, still live at scan time (the evaluation set) | **1,864** |

The 4,638 tokens already drained at scan time are excluded on purpose: for them the
"prediction" would partly describe the present. The 1,864 live tokens are split by time:
**1,524 scanned 22–29 October train the model; 340 scanned 30 October to 16 November are
the test set.** The rug rate is 68% in training and 70% in test. The test period includes
a market shift (volume and crowd graduations fell sharply in November), which is the kind
of drift a deployed detector meets.

Signals come from the chain itself (holder distribution, the creator's history and first
buy, the first buyers after launch and whether they were bundled or snipers, whether early
buyers still hold), from the pool (liquidity, volume, buy/sell counts, price moves), and
from public risk APIs (RugCheck, GoPlus, DexScreener). The full list is in
`scanner/features.py`; the rule layer that turns them into a risk score is in
`scanner/scoring.py`.

![tokens per day and rug rate](charts/rug_rate_over_time.png)

## The method

1. **Labels** are judged automatically a day after each scan from the pool's state
   (`scanner/dataset.py`): *rugged* (liquidity gone or price down 90%+), *alive*, *faded*,
   or *graduated*. The evaluation treats rugged as the positive class and the other three
   as negative.
2. **Model**: the project's own classifier (`train.py`): median imputation,
   standardization, L2 logistic regression with balanced class weights, then a Platt
   recalibration so that a predicted 0.8 means roughly an 80% rug rate. Logistic was
   chosen so every signal's direction can be read off. A gradient-boosted model is run on
   the same split as a check that the linear model is not leaving signal behind.
3. **Baselines**: the hand-written rule layer (its AVOID verdict as the flag), and "flag
   everything", which on this population is right 70% of the time.
4. **Operating point**: the threshold is chosen on the *training* data to allow a 10%
   false-alarm rate, then applied unchanged to the test set. Results are also reported at
   p = 0.5.
5. **Signal importance**: permutation importance on the test set (shuffle one signal,
   measure the drop in ROC-AUC, 10 repeats), plus the standardized coefficients for
   direction.

Reproduce: `python3 evaluation/evaluate_rugpull.py --data-dir data --split 2026-10-30`
writes `evaluation/metrics.json` and the charts.

## Results (test set: 340 tokens the model never saw, 239 of them rugged)

| detector | ROC-AUC | PR-AUC | precision | recall | false-alarm rate |
|---|---|---|---|---|---|
| logistic regression, 48 signals, threshold 0.77 (10% FPR on train) | 0.81 | 0.90 | **86%** | **80%** | **31%** |
| same model, flag when p ≥ 0.5 | 0.81 | 0.90 | 79% | 93% | 58% |
| logistic, structural signals only (no price/volume/liquidity at scan) | 0.75 | 0.85 | 82% | 85% | 45% |
| gradient boosting, 48 signals, p ≥ 0.5 | 0.86 | 0.94 | 83% | 89% | 44% |
| hand-written rules (AVOID verdict) | 0.70 (risk score) | 0.81 | 83% | 13% | 6% |
| flag everything | – | – | 70% | 100% | 100% |

False-alarm rate = share of tokens that did *not* rug but were flagged.

![confusion matrix](charts/confusion_matrix.png)

Reading the main row: of 239 rugs, 192 are flagged; of 101 tokens that did not rug, 31
are flagged. Precision is 86% against a 70% base rate, so a flag is informative but not
proof. The false-alarm budget set on training data (10%) came out at 31% on the test
period: the model's ranking held up (AUC 0.81) but the market moved, and a fixed threshold
did not. That is the main operational lesson in the repository.

![ROC and precision-recall](charts/roc_pr_curves.png)

Calibration on the test set is reasonable in the high-probability bins where most tokens
sit (174 tokens predicted ~0.97 rugged at an observed 88%) and noisier below 0.6, where
there are 13–19 tokens per bin.

![calibration](charts/calibration.png)

### Which signals carry the decision

![signal importance](charts/signal_importance.png)

![signal direction](charts/signal_direction.png)

Three families do most of the work, all readable from the chain before anything happens:

- **Who holds the supply.** The share held by the top 20 wallets is the single most
  important signal, and the share held by the single largest wallet is next. The directions
  differ: a large top-1 holder pushes toward rug; with the top-1 and top-10 shares held
  fixed, more supply in the next tier of holders pushes away from it, which is what a
  real crowd of mid-size buyers looks like. The univariate relation is not monotonic (rug
  rate by top-20 quartile on the test set: 76%, 93%, 55%, 56%), so this is a model-level
  signal, not a rule you can state in one line.
- **How the launch was bought.** The number of wallets that bought in the creation
  block ("bundle wallets") is the second most important signal: the quartile with the most
  bundle wallets rugged 95% of the time against 58–60% for the rest. Whether those early
  buyers *still hold* at migration matters too, and in the direction a fraud analyst would
  expect: when the early buyers have not sold yet, the dump is still ahead (49% rug rate in
  the lowest quartile of early holding, 90–92% in the top two).
- **How deep the pool is relative to the price.** Liquidity as a fraction of market cap:
  the deepest quartile rugged 42% of the time against 72–88% for the rest. A token whose
  price has run far ahead of the money actually in its pool is cheap to pull.

RugCheck's own score, the holder-reward flag, volume relative to cap and the number of
sells in the first hour contribute smaller amounts. Dev holding, dev-sold flags and social
links are near the bottom.

## What didn't work

- **The hand-written rules as a detector.** The 74-rule risk score that I built first
  (and that the live system reports on Telegram) is precise when it fires (83%) but catches
  13% of rugs; its ranking is worth AUC 0.70 against 0.81 for the fitted model on the same
  signals. Expert thresholds were too conservative and the signals interact.
- **Carrying a threshold across a regime change.** See above: 10% planned false alarms
  became 31%. Thresholds need to be re-chosen on recent data, which the live system now
  does on a weekly retrain.
- **The famous signals, at the launch stage.** Before migration, bundle share, sniper
  share, dev holding, RugCheck score and social links were statistically identical between
  tokens that later graduated and tokens that were dumped (`docs/research/`). The only
  curve-stage discriminator was how concentrated the float was. Fraud signals that are
  obvious after the fact are not necessarily visible at minute ten.
- **Names and narratives.** I measured whether a token being first to a trending name
  ("first Halloween coin") predicted anything. It did not once the money already in the
  curve was accounted for: the copies follow the money, not the other way round.
- **Predicting rugs before migration.** Of 1,845 labeled curve-stage scans, 1,583 simply
  died and only 104 went on to rug after graduating, too few positives for a reliable
  pre-migration rug model. That question needs more weeks of data.
- **The newest signals could not be evaluated.** Entity resolution of the first buyers
  (shared fee payers and funding sources) was added on 9 November and has promising early
  numbers (in the first 720 labeled scans, tokens with 30%+ entity-linked supply survived
  1% of the time against 16%), but it postdates most of the training data and is dropped
  from this evaluation rather than evaluated on a handful of rows.
- **Was any of this tradable?** A paper-trading harness (`scanner/book.py`) tested the
  signals as entry rules under realistic fees. After 1,085 closed positions and 93 live
  paper trades, no rule was profitable net of fees at any entry size, which is consistent
  with the detector's own result: it is good at saying what will die, not at finding what
  will live. The harness also caught two of its own mistakes worth recording: one
  "winning" line was a single manufactured pool pump marked at +6,377%, and another had
  capped a short's loss at the stake, turning a −0.51 line into +0.58 (both fixed; the
  book now flags manufactured prices and prints EV with the best trade removed). The
  repository makes no trading claims.

## What I'd do next

1. **Re-run on the data collected since** (the watcher has kept running) and report the
   same table per week, so the regime drift is measured rather than discovered.
2. **Evaluate the entity-resolution signals** once they have a few thousand labels: the
   question "how many distinct people bought this" is the one the bundle/sniper counts
   only approximate.
3. **Use the time series, not one snapshot.** Each token has 2/10/30-minute curve
   snapshots and the first-buyer trade tap; features like "share of supply sold by the
   first ten buyers within 30 minutes" are cheap and were not in this model.
4. **Cost-sensitive thresholds and drift monitoring.** Pick the operating point from a
   stated cost of a missed rug vs a false alarm, and re-fit it on a rolling window with the
   calibration/drift checks in `evaluate.py` wired to alerts.
5. **Cross-check the label.** The rug definition is mine; validating it against a
   public, independently curated list of confirmed rug pulls would turn "price collapsed"
   into "fraud confirmed" for at least a subset.

## Repository map

| path | what it is |
|---|---|
| `scanner/watch.py` | the live collector: launch feed, curve probes, scan scheduling, labeling, wallet watch |
| `scanner/sources.py`, `scanner/chain.py` | on-chain reads (Solana RPC) and the public APIs |
| `scanner/features.py` | ~150 features per token |
| `scanner/scoring.py` | the hand-written rule layer and risk score |
| `train.py`, `evaluate.py` | the logistic models with calibration; drift and calibration checks |
| `evaluation/evaluate_rugpull.py` | the held-out evaluation in this README |
| `charts/` | the figures above |
| `docs/research/` | working notes written during the project, with the numbers behind the "what didn't work" section |
| `docs/USAGE.md` | how to run the scanner and the watcher |
| `docs/HANDOFF.md`, `CLAUDE.md` | state of the project and working rules, written for a coding agent picking it up |
| `analysis/` | the one-off studies behind "what didn't work", re-runnable on a data directory |
| `tests/` | 39 unit tests (`python3 -m pytest tests/`) |

Python 3.12+, `pip install -r requirements.txt` (scikit-learn and matplotlib for the
evaluation). API keys, if used, go in `.env` (see `deploy/env.example`); none are required
to read the code or the results. Raw data is not included; `data/README.md` describes the
files the watcher writes.

Not financial advice. Nothing here is a recommendation to buy or sell anything.
