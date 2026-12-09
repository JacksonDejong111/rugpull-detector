"""Control for narrative_first: enter at the 2-minute probe by SOL bucket (no narrative filter),
exit at 0.9x graduation, 30% stop filled at the next observed price (10 min, 30 min, day), else day value."""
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
def one(m, stop=0.3):
    t = T[m]; pe = price(t[2][0])
    for k in (10, 30):
        if k not in t: continue
        s, c = t[k]
        if c or price(s) >= GRAD: return netr(GRAD / pe), "bond"
        g = price(s) / pe
        if g <= 1 - stop: return netr(g), "stop"
    lab = labels.get(m)
    if not lab: return netr(price(t[30][0]) / pe) if 30 in t else None, "hold"
    if lab["outcome"] == "graduated": return netr(GRAD / pe), "bond"
    if lab["outcome"] == "gone": return netr(0.0), "gone"
    return netr(price(lab.get("final_sol") or 0.0) / pe), "day"
print("entry at the 2-minute probe, by SOL in curve at 2 min (SOL-quoted, not complete):")
print("%-7s %6s %7s %6s %7s %8s   %s" % ("SOL@2m", "n", "bonded", "hit", "median", "EV/SOL", "payoff to 0.9x grad"))
tot = []
for lo, hi in ((3, 5), (5, 10), (10, 15), (15, 20), (20, 30), (30, 45), (45, 85)):
    ms = [m for m, t in T.items() if 2 in t and 10 in t and not t[2][1] and lo <= t[2][0] < hi]
    rs = []; bonds = 0
    for m in ms:
        r = one(m)
        if r[0] is None: continue
        rs.append(r[0]); bonds += r[1] == "bond"
    if len(rs) < 30: continue
    print("%-7s %6d %6.1f%% %5.0f%% %+6.0f%% %+8.3f   +%.0f%%" % ("%d-%d" % (lo, hi), len(rs), 100.0 * bonds / len(rs), 100 * sum(1 for x in rs if x > 0) / len(rs), 100 * statistics.median(rs), statistics.mean(rs), 100 * (GRAD / price((lo + hi) / 2.0) - 1)))
# expected bonds for narrative_first's actual entry mix
mix = {(3, 5): 22, (5, 10): 19, (10, 20): 17, (20, 40): 5, (40, 85): 2}
exp = 0.0; ev_exp = 0.0
for (lo, hi), n in mix.items():
    ms = [m for m, t in T.items() if 2 in t and 10 in t and not t[2][1] and lo <= t[2][0] < hi]
    rs = [one(m) for m in ms]; rs = [r for r in rs if r[0] is not None]
    br = sum(1 for r in rs if r[1] == "bond") / len(rs); ev = statistics.mean(r[0] for r in rs)
    exp += n * br; ev_exp += n * ev
print("\nnarrative_first's 65 entries at base rates: expected bonds %.1f (observed 7), expected EV %+.3f (observed +0.216)" % (exp, ev_exp / 65))
import math
lam = exp; p = 1 - sum(math.exp(-lam) * lam ** k / math.factorial(k) for k in range(7))
print("P(7 or more bonds by chance | %.1f expected) = %.3f" % (lam, p))
