# analysis/

One-off studies behind the "what didn't work" conclusions in the README and
docs/HANDOFF.md. Each takes the data directory as its argument and reads
`probes.jsonl` and `probe_labels.jsonl` from it (`entry_scans.py` reads
`paper_trades.jsonl` and `scans.jsonl`; `crowd2m.py` reads `probes.jsonl` and `crowd.jsonl`;
`screen2m.py` and `crowd2m.py` take an optional number of days to look back; `label_truth.py`
reads `labels.jsonl` and `scans.jsonl` and the public Solana RPC):

    python analysis/entry2m.py data

| script | question | answer on the recorded data |
|---|---|---|
| `stop_bounds.py` | does the stop level matter for a curve-momentum entry at the 10-minute probe? | no: with fills at the next observed price the loss is the same at every level, because the price is already past the stop when it can be sold |
| `stop_bounds2.py` | the same by SOL-at-entry, growth since 2 min, SOL at 2 min and dev buy | negative in every bucket |
| `entry_size.py` | curve entry at the 10-minute probe by SOL-in-curve bucket, 30% stop, realistic fills | negative in every bucket |
| `entry2m.py` | the control for `narrative_first`: entry at the 2-minute probe by SOL bucket, no story filter, and the Poisson check on its 7 bonds in 65 entries | expected 2.5 bonds, p = 0.015 for 7 or more |
| `screen2m.py` | does anything known for free at the 2-minute probe (the creator's other launches, repeats of the ticker, the creator's own buy, the story match) separate the launches that dump? On-time probes only | no, on the first 15 hours of on-time rows (9 Dec, 517 launches): repeat creators and repeat tickers die more often and also bond more often; a story match selected nothing |
| `entry_scans.py` | would acting on the scanner's verdict at entry have changed the narrative paper test? Reads the record-only `narrative-entry` scans against the paper outcomes; the screen and the reading were fixed on 9 Dec before the first such scan | not known until the test's 100 entries are in |
| `crowd2m.py` | is a launch with more SOL in its curve at the 2-minute probe a better buy, and within the same SOL level does the crowd (trades, volume, holders, float concentration) pick the ones worth buying? On-time probes only; the bar for a lead was fixed on 14 Dec 2026, before the first crowd row existed | part 1, 5,151 launches of 9 to 14 Dec: the bond rate rises from 1% at 3-10 SOL to 65% at 70-85, and every bucket loses (EV -0.18 to -0.35 a SOL), because the price has risen with the SOL already in. Part 2: no data yet |
| `label_truth.py` | did the day-later labels call dead coins alive? Each label of the evaluation population against what its own pool held at that second, read back from the chain | 18 of 484 surviving labels of 22 to 29 Oct are wrong (a wave of dust trades on 26 and 29 Oct), none of 101 in the test window; 120 test labels were written about three days late. See `docs/research/day-later-labels.md` |

Conventions shared with `scanner/strategies.py`: curve price proportional to
(30 + SOL)^2, graduation at 85 SOL exited at 0.9x the graduation price, 1.25% fee,
1% slippage, a priority fee per 0.1 SOL, and a stop that fills at the next observed
price rather than at the stop level. `exitstudy.py` in the repository root is the
minute-candle version of the same exit question (GeckoTerminal, run from the droplet).
