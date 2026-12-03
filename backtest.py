"""Measure an entry rule on your own probe data, net of fees.

Usage:
  python backtest.py                       # buy at the 10-minute check if >= 3 SOL raised
  python backtest.py --at 10 --min-sol 8
  python backtest.py --at 10 --min-prob 0.10   # use data/model_probe.json instead of a SOL cutoff
  python backtest.py --at 2 --min-sol 2 --exit-discount 0.6 --fee 0.0125 --slippage 0.01

Simulation per launch:
  entry  : price implied by the curve at the chosen check (constant product)
  exit   : graduated -> graduation price x exit-discount (you sell into the
           migration dump; 0.9 = quick exit, 0.4 = typical 20-minute crash)
           not graduated -> price implied by the curve one day later
           gone -> 0
  fees   : --fee each way (1.25% curve fee) plus --slippage each way
Prints hit rate, mean/median return, EV per 1 SOL staked, worst losing streak,
and the same numbers for "buy everything" so you can see what the rule adds.
"""

import argparse
import math
import os
import statistics

from scanner import dataset
from scanner.chain import GRADUATION_PRICE_SOL

INITIAL_VSOL = 30.0
INITIAL_VTOK = 1_073_000_000.0
CURVE_TOKENS = 793_100_000.0


def price_from_curve(sol, progress_pct):
    """SOL per token for a standard SOL-quoted curve given SOL raised and % sold."""
    if sol is None or progress_pct is None:
        return None
    vtok = INITIAL_VTOK - CURVE_TOKENS * progress_pct / 100.0
    if vtok <= 0:
        return GRADUATION_PRICE_SOL
    return (INITIAL_VSOL + sol) / vtok


def load_trades(data_dir, at, min_sol, min_prob, exit_discount, fee, slippage, stop_loss=None):
    labels = dataset.probe_labels(data_dir)
    model = None
    if min_prob is not None:
        import json
        p = os.path.join(data_dir, "model_probe.json")
        if not os.path.exists(p):
            raise SystemExit("no data/model_probe.json yet; run train.py first or use --min-sol")
        model = json.load(open(p))
        from train import predict
    seen = set()
    trades = []
    for pr in dataset.read_jsonl("probes.jsonl", data_dir):
        m = pr["mint"]
        if pr.get("t_minutes") != at or m in seen or not pr.get("exists") or pr.get("complete"):
            continue
        lab = labels.get(m)
        if not lab or lab.get("outcome") not in ("graduated", "not_graduated", "gone"):
            continue
        sol, prog = pr.get("sol_in_curve"), pr.get("progress_pct")
        if sol is None:
            continue
        seen.add(m)
        entry = price_from_curve(sol, prog)
        if lab["outcome"] == "graduated":
            exit_px = GRADUATION_PRICE_SOL * exit_discount
        elif lab["outcome"] == "gone" or lab.get("final_sol") is None:
            exit_px = 0.0 if lab["outcome"] == "gone" else None
        else:
            exit_px = price_from_curve(lab["final_sol"], lab.get("final_progress"))
        if entry is None or exit_px is None:
            continue
        gross = exit_px / entry
        if stop_loss is not None and lab["outcome"] != "graduated" and gross < 1 - stop_loss:
            # assume the stop filled at the stop level (optimistic: the curve can gap past it)
            gross = 1 - stop_loss
        net = gross * (1 - fee - slippage) * (1 - fee - slippage) - 1  # pay fees+slippage in and out
        selected = True
        if model is not None:
            feats = {"t_minutes": at, "sol_in_curve": sol, "progress_pct": prog, "dev_buy_sol": pr.get("dev_buy_sol"), "log_sol": math.log1p(sol)}
            selected = predict(model, feats) >= min_prob
        else:
            selected = sol >= min_sol
        trades.append({"mint": m, "sol": sol, "ret": net, "graduated": lab["outcome"] == "graduated", "selected": selected})
    return trades


def load_post_migration_trades(data_dir, fee, slippage, hold_outcomes=("alive",)):
    """Buy at the post-migration scan (20 min after migration, after the usual
    dump), sell at the day-later price recorded by the autolabel pass.
    Needs scans with reason 'post-migration' and labels that carry
    price_now; both exist from this version on."""
    labels = dataset.latest_labels(data_dir)
    trades = []
    seen = set()
    for scan in dataset.read_jsonl("scans.jsonl", data_dir):
        if scan.get("reason") != "post-migration":
            continue
        m = scan["mint"]
        lab = labels.get(m)
        if not lab or m in seen:
            continue
        f = scan["features"]
        entry = f.get("price_usd")
        exit_px = lab.get("price_now")
        if not entry or exit_px is None:
            continue
        seen.add(m)
        gross = exit_px / entry
        net = gross * (1 - fee - slippage) * (1 - fee - slippage) - 1
        trades.append({"mint": m, "ret": net, "graduated": True, "selected": scan.get("verdict") in ("RELATIVELY CLEAN", "SPECULATIVE"),
                       "verdict": scan.get("verdict"), "sol": f.get("sol_in_curve") or 0})
    return trades


def summarize(label, rows):
    if not rows:
        print("%-16s no trades" % label)
        return
    rets = [r["ret"] for r in rows]
    wins = sum(1 for r in rets if r > 0)
    streak = worst = 0
    for r in rets:
        streak = streak + 1 if r <= 0 else 0
        worst = max(worst, streak)
    print("%-16s n=%-6d hit=%5.1f%%  grad=%5.1f%%  mean=%+7.1f%%  median=%+7.1f%%  EV/SOL=%+.3f  worst streak=%d" % (
        label, len(rows), 100.0 * wins / len(rows), 100.0 * sum(r["graduated"] for r in rows) / len(rows),
        100 * statistics.mean(rets), 100 * statistics.median(rets), statistics.mean(rets), worst))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=dataset.DEFAULT_DIR)
    ap.add_argument("--at", type=float, default=10, help="which check to enter at (minutes)")
    ap.add_argument("--min-sol", type=float, default=3.0)
    ap.add_argument("--min-prob", type=float, default=None, help="use the probe model's probability instead of a SOL cutoff")
    ap.add_argument("--exit-discount", type=float, default=0.9, help="fraction of the graduation price you actually get out at")
    ap.add_argument("--fee", type=float, default=0.0125)
    ap.add_argument("--slippage", type=float, default=0.01)
    ap.add_argument("--stop-loss", type=float, default=None, help="e.g. 0.3: sell non-graduates once down 30%% (optimistic fill)")
    ap.add_argument("--post-migration", action="store_true", help="instead test buying 20 min after migration and selling a day later")
    a = ap.parse_args()
    if a.post_migration:
        amm_fee = 0.0030  # PumpSwap fee above graduation tiers; curve fee does not apply
        trades = load_post_migration_trades(a.data_dir, amm_fee, a.slippage)
        print("entry 20 min after migration, exit at the day-later price, fee %.2f%% + slippage %.2f%% each way" % (amm_fee * 100, a.slippage * 100))
        summarize("all graduates", trades)
        summarize("clean/spec only", [t for t in trades if t["selected"]])
        print()
        for v in ("RELATIVELY CLEAN", "SPECULATIVE", "HIGH RISK", "AVOID"):
            summarize("  " + v, [t for t in trades if t["verdict"] == v])
        raise SystemExit(0)
    trades = load_trades(a.data_dir, a.at, a.min_sol, a.min_prob, a.exit_discount, a.fee, a.slippage, a.stop_loss)
    print("entry at %g min, exit discount %.2f, fee %.2f%% + slippage %.2f%% each way%s" % (
        a.at, a.exit_discount, a.fee * 100, a.slippage * 100, (", stop loss %d%%" % (a.stop_loss * 100)) if a.stop_loss else ""))
    summarize("buy everything", trades)
    summarize("your rule", [t for t in trades if t["selected"]])
    print()
    print("by SOL raised at entry:")
    buckets = [(0, 1), (1, 3), (3, 8), (8, 20), (20, 50), (50, 1000)]
    for lo, hi in buckets:
        summarize("  %g-%g SOL" % (lo, hi), [t for t in trades if lo <= t["sol"] < hi])
    print()
    print("A positive EV/SOL here is necessary, not sufficient: it assumes you fill at the probe price and exit at the")
    print("discount you chose. Paper trade the rule before sizing anything.")
