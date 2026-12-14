"""Does the crowd at the 2-minute probe pick the launches worth buying?

The owner's observation on 14 Dec 2026: the coins that work out have a lot of people
trading them from the first minutes. This script is the readout for it, written on the
same day, before the first row of data/crowd.jsonl existed, so that what counts as a
result is fixed in advance.

Part 1, the baseline. Buy every launch with 3+ SOL in its curve at an on-time 2-minute
probe, at that probe's price. Out at 90% of the graduation price if the curve completes
by the 30-minute probe; a 30% stop filled at the next probe price (never at the stop
level); otherwise out at the 30-minute probe price. Net of the fees in
scanner/strategies.py (1.25% a side, 1% slippage a side, priority fee). By SOL in the
curve at entry: the share that bonded, the EV, and the bond rate the bucket would need
to break even. On 5,136 launches of 9 to 14 Dec every bucket lost: the bond rate rises
with the SOL already in (1% at 3-10 SOL, 65% at 70-85) but the price has risen with it.

Part 2, the question. Within each SOL bucket, split the launches at the bucket's median
of each crowd measure and print both halves:

  trades          buys + sells since creation (DexScreener)
  volume_usd      USD volume since creation (DexScreener)
  buy_share       buys / (buys + sells)
  holders         wallets holding the coin (RugCheck)
  top10_circ_pct  share of the tokens sold so far held by the ten largest wallets

Comparing inside a SOL bucket is the point: "first to a trending name" looked like a
signal until SOL at 2 minutes was held fixed, and then it was gone.

The bar, fixed before any data: a half is a lead only if it holds at least 100 launches
and its EV with its best trade removed is above zero. A lead is a reason to pre-register
a new 100-entry paper test and nothing more. A half that merely loses less is not a lead.

Only probes read on time (late_s <= 60) are entries or outcomes, and only crowd rows read
within 45 s of their probe are used. Marks are the 10- and 30-minute probes, coarser than
the paper trader's 5-second marks.

    python analysis/crowd2m.py data [days back, default 30]
"""
import json, statistics, sys, time

D = sys.argv[1]
SINCE = time.time() - float(sys.argv[2] if len(sys.argv) > 2 else 30) * 86400
V, GRAD_SOL = 30.0, 85.0
FEE, SLIPPAGE, PRIORITY = 0.0125, 0.01, 0.002          # scanner/strategies.py: CURVE_FEE, SLIPPAGE, PRIORITY_FEE_SOL per 0.1 SOL
STOP, GRAD_EXIT, MIN_SOL, MAX_READ_LATE_S, MIN_N = 0.30, 0.9, 3.0, 45.0, 100
BUCKETS = ((3, 10), (10, 20), (20, 30), (30, 40), (40, 55), (55, 70), (70, 85.1))
MEASURES = ("trades", "volume_usd", "buy_share", "holders", "top10_circ_pct")


def price(sol):
    return (V + sol) ** 2


def net(gross):
    return gross * (1 - FEE - SLIPPAGE) ** 2 - 1 - 2 * PRIORITY / 0.1


def rows(name):
    try:
        fh = open(D + "/" + name, errors="replace")
    except OSError:
        return
    with fh:
        for line in fh:
            try:
                yield json.loads(line)
            except ValueError:
                continue


def outcome(sol2, p10, p30):
    """(net return, bonded) for a buy at the 2-minute price, or None when the marks are missing."""
    if p10 is None:
        return None
    entry = price(sol2)
    grad = net(GRAD_EXIT * price(GRAD_SOL) / entry)
    sol10, done10 = p10
    if done10:
        return grad, True
    g10 = price(sol10) / entry
    if g10 <= 1 - STOP:
        return net(g10), False
    if p30 is None:
        return None
    sol30, done30 = p30
    return (grad, True) if done30 else (net(price(sol30) / entry), False)


def line(label, got):
    if not got:
        print("  %-34s n=    0" % label)
        return None
    rets = [r for r, _ in got]
    bonds = [r for r, b in got if b]
    misses = [r for r, b in got if not b]
    wo = statistics.mean(sorted(rets)[:-1]) if len(rets) > 1 else float("nan")
    need = float("nan")
    if bonds and misses:
        up, down = statistics.mean(bonds), statistics.mean(misses)
        need = 100.0 * -down / (up - down) if up > down else float("nan")
    print("  %-34s n=%5d  bonded %5.1f%%  needs %3.0f%%  EV %+.3f  without best %+.3f" % (
        label, len(rets), 100.0 * len(bonds) / len(rets), need, statistics.mean(rets), wo))
    return wo


p2, p10, p30 = {}, {}, {}
for r in rows("probes.jsonl"):
    m, t = r.get("mint"), r.get("t_minutes")
    if not m or t is None or r.get("late_s") is None or r["late_s"] > 60 or (r.get("created_at") or 0) < SINCE:
        continue
    if not r.get("exists", True):
        continue
    t = int(t)
    if t == 2 and not r.get("complete") and r.get("quote") in (None, "SOL") and (r.get("sol_in_curve") or 0) >= MIN_SOL:
        p2[m] = r["sol_in_curve"]
    elif t == 10:
        p10[m] = (r.get("sol_in_curve") or 0.0, bool(r.get("complete")))
    elif t == 30:
        p30[m] = (r.get("sol_in_curve") or 0.0, bool(r.get("complete")))

results = {}
for m, sol in p2.items():
    o = outcome(sol, p10.get(m), p30.get(m))
    if o:
        results[m] = (sol,) + o

crowd, late, total = {}, 0, 0
for r in rows("crowd.jsonl"):
    total += 1
    if r.get("read_late_s") is None or r["read_late_s"] > MAX_READ_LATE_S:
        late += 1
        continue
    c = {"volume_usd": r.get("volume_usd"), "holders": r.get("holders"), "top10_circ_pct": r.get("top10_circ_pct"), "trades": None, "buy_share": None}
    if r.get("buys") is not None and r.get("sells") is not None:
        c["trades"] = r["buys"] + r["sells"]
        c["buy_share"] = r["buys"] / float(c["trades"]) if c["trades"] else None
    crowd[r["mint"]] = c

print("launches with %g+ SOL at an on-time 2-minute probe and marks to judge them: %d" % (MIN_SOL, len(results)))
print("part 1: buy at the 2-minute probe, by SOL in the curve")
for lo, hi in BUCKETS:
    line("%2d-%2d SOL" % (lo, hi), [(r, b) for s, r, b in results.values() if lo <= s < hi])
line("all", [(r, b) for s, r, b in results.values()])

have = [m for m in results if m in crowd]
print("\ncrowd rows: %d, of which %d read over %g s after the probe and left out; launches with both a row and an outcome: %d" % (
    total, late, MAX_READ_LATE_S, len(have)))
for k in MEASURES:
    print("  %-15s read on %d" % (k, sum(crowd[m][k] is not None for m in have)))
if not have:
    print("no crowd rows to judge yet")
    sys.exit(0)

print("\npart 2: within each SOL bucket, the half above and the half at or below the bucket's median")
leads = []
for k in MEASURES:
    print(k)
    for lo, hi in BUCKETS:
        got = [(crowd[m][k], results[m][1], results[m][2]) for m in have if lo <= results[m][0] < hi and crowd[m][k] is not None]
        if len(got) < 20:
            print("  %2d-%2d SOL: %d launches, too few to split" % (lo, hi, len(got)))
            continue
        med = statistics.median(v for v, _, _ in got)
        for name, half in (("above", [(r, b) for v, r, b in got if v > med]), ("at or below", [(r, b) for v, r, b in got if v <= med])):
            wo = line("%2d-%2d SOL, %s %.4g" % (lo, hi, name, med), half)
            if wo is not None and wo > 0 and len(half) >= MIN_N:
                leads.append("%s %s %.4g at %d-%d SOL" % (k, name, med, lo, hi))
print("\nhalves with %d+ launches and EV without best above zero: %s" % (MIN_N, "; ".join(leads) if leads else "none"))
