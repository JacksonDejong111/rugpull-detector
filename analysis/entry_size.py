"""Curve entry at the 10-minute probe by SOL-in-curve bucket: bond rate within 20 min,
later bond rate, and EV under realistic fills (stop fills at the next observed price)."""
import json, sys, collections, statistics
D = sys.argv[1]
FEE = 0.0125; SLIP = 0.01; PRIO = 0.004
def price(s): vs = 30.0 + s; return vs * vs
GRAD = price(85.0) * 0.9
def netr(g): return g * (1 - FEE - SLIP) ** 2 - 1 - PRIO
T = collections.defaultdict(dict)
for line in open(D + "/probes.jsonl"):
    p = json.loads(line)
    if not p.get("exists") or p.get("quote") != "SOL" or p.get("mayhem"): continue
    T[p["mint"]][int(p["t_minutes"])] = (p.get("sol_in_curve") or 0.0, bool(p.get("complete")))
labels = {}
for line in open(D + "/probe_labels.jsonl"):
    l = json.loads(line); labels[l["mint"]] = l
def ev(ms, stop=0.3, hold_to_day=True):
    r = []; bond20 = 0; bond_later = 0
    for m in ms:
        t = T[m]; pe = price(t[10][0]); s30, c30 = t[30]
        if c30 or price(s30) >= GRAD:
            r.append(netr(GRAD / pe)); bond20 += 1; continue
        g = price(s30) / pe
        if g <= 1 - stop:
            r.append(netr(g)); continue            # stopped, filled where the price actually was
        lab = labels.get(m)
        if not lab: r.append(netr(g)); continue    # unlabeled: value at 30 min
        if lab["outcome"] == "graduated": r.append(netr(GRAD / pe)); bond_later += 1
        elif lab["outcome"] == "gone": r.append(netr(0.0))
        else: r.append(netr(price(lab.get("final_sol") or 0.0) / pe))
    n = len(r)
    return n, statistics.mean(r), sum(1 for x in r if x > 0) / n, bond20 / n, bond_later / n, statistics.median(r)
print("%-9s %5s %7s %7s %7s %7s %8s   %s" % ("entry SOL", "n", "bond20m", "bond1d", "hit", "median", "EV/SOL", "payoff to 0.9x grad"))
for lo, hi in ((3, 5), (5, 10), (10, 15), (15, 20), (20, 30), (30, 40), (40, 55), (55, 70), (70, 86)):
    ms = [m for m, t in T.items() if 2 in t and 10 in t and 30 in t and not t[2][1] and not t[10][1]
          and lo <= t[10][0] < hi and t[10][0] >= 1.05 * t[2][0]]
    if len(ms) < 30: continue
    n, e, hit, b20, b1, med = ev(ms)
    mid = (lo + hi) / 2.0
    print("%-9s %5d %6.1f%% %6.1f%% %6.0f%% %+6.0f%% %+8.3f   +%.0f%%" % ("%d-%d" % (lo, hi), n, 100 * b20, 100 * b1, 100 * hit, 100 * med, e, 100 * (GRAD / price(mid) - 1)))
# the same without the "rising since 2 min" condition, to see whether that filter matters at low SOL
print("\nwithout the rising-since-2-min condition:")
for lo, hi in ((3, 5), (5, 10), (10, 15), (15, 20), (20, 30), (30, 40)):
    ms = [m for m, t in T.items() if 2 in t and 10 in t and 30 in t and not t[2][1] and not t[10][1] and lo <= t[10][0] < hi]
    if len(ms) < 30: continue
    n, e, hit, b20, b1, med = ev(ms)
    print("%-9s %5d %6.1f%% %6.1f%% %6.0f%% %+6.0f%% %+8.3f" % ("%d-%d" % (lo, hi), n, 100 * b20, 100 * b1, 100 * hit, 100 * med, e))
