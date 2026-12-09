# analysis/

One-off studies behind the "what didn't work" conclusions in the README and
docs/HANDOFF.md. Each takes the data directory as its only argument and reads
`probes.jsonl` and `probe_labels.jsonl` from it:

    python analysis/entry2m.py data

| script | question | answer on the recorded data |
|---|---|---|
| `stop_bounds.py` | does the stop level matter for a curve-momentum entry at the 10-minute probe? | no: with fills at the next observed price the loss is the same at every level, because the price is already past the stop when it can be sold |
| `stop_bounds2.py` | the same by SOL-at-entry, growth since 2 min, SOL at 2 min and dev buy | negative in every bucket |
| `entry_size.py` | curve entry at the 10-minute probe by SOL-in-curve bucket, 30% stop, realistic fills | negative in every bucket |
| `entry2m.py` | the control for `narrative_first`: entry at the 2-minute probe by SOL bucket, no story filter, and the Poisson check on its 7 bonds in 65 entries | expected 2.5 bonds, p = 0.015 for 7 or more |

Conventions shared with `scanner/strategies.py`: curve price proportional to
(30 + SOL)^2, graduation at 85 SOL exited at 0.9x the graduation price, 1.25% fee,
1% slippage, a priority fee per 0.1 SOL, and a stop that fills at the next observed
price rather than at the stop level. `exitstudy.py` in the repository root is the
minute-candle version of the same exit question (GeckoTerminal, run from the droplet).
