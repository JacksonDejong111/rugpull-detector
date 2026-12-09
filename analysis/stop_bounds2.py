import json, sys, collections, statistics
D = sys.argv[1]
FEE = 0.0125; SLIP = 0.01; PRIO = 0.004
def price(s): vs = 30.0 + s; return vs * vs
GRAD = price(85.0) * 0.9
T = collections.defaultdict(dict); dev = {}
for line in open(D + "/probes.jsonl"):
    p = json.loads(line)
    if not p.get("exists") or p.get("quote") != "SOL" or p.get("mayhem"): continue
    T[p["mint"]][int(p["t_minutes"])] = (p.get("sol_in_curve") or 0.0, bool(p.get("complete")))
    if p.get("dev_buy_sol") is not None: dev[p["mint"]] = p["dev_buy_sol"]
labels = {}
for line in open(D + "/probe_labels.jsonl"):
    l = json.loads(line); labels[l["mint"]] = l
entries = [m for m, t in T.items() if 2 in t and 10 in t and 30 in t and not t[2][1] and not t[10][1] and t[10][0] >= 30 and t[10][0] >= 1.05 * t[2][0]]
def netr(g): return g * (1 - FEE - SLIP) ** 2 - 1 - PRIO
def outcome_30(m):
    t = T[m]; pe = price(t[10][0]); s30, c30 = t[30]
    if c30 or price(s30) >= GRAD: return "grad", GRAD / pe
    return "sell30", price(s30) / pe
def ev_exit30(ms):
    r = [netr(outcome_30(m)[1]) for m in ms]
    return statistics.mean(r), sum(1 for x in r if x > 0) / len(r)
def ev_stop_pess(ms, stop=0.2):
    r = []
    for m in ms:
        t = T[m]; pe = price(t[10][0]); k, g = outcome_30(m)
        if k == "grad": r.append(netr(g)); continue
        if g <= 1 - stop: r.append(netr(g)); continue
        lab = labels.get(m)
        if not lab: continue
        if lab["outcome"] == "graduated": r.append(netr(GRAD / pe))
        elif lab["outcome"] == "gone": r.append(netr(0.0))
        else:
            pf = price(lab.get("final_sol") or 0.0) / pe
            r.append(netr(pf))
    return statistics.mean(r), sum(1 for x in r if x > 0) / len(r)
print("entries with a 30-min probe:", len(entries))
ev, hit = ev_exit30(entries); print("rule 'bond or sell at 30 min': EV %+.3f hit %.0f%%" % (ev, 100 * hit))
ev, hit = ev_stop_pess(entries); print("rule '20%% stop, pessimistic fills, hold to day': EV %+.3f hit %.0f%%" % (ev, 100 * hit))

def table(name, keyf, buckets):
    print("\nby %s:  n | grad<=30m | EV 'bond or sell at 30' | EV 20%% stop pess" % name)
    for lo, hi, lab in buckets:
        ms = [m for m in entries if lo <= keyf(m) < hi]
        if len(ms) < 15: continue
        g = sum(1 for m in ms if outcome_30(m)[0] == "grad")
        e1, _ = ev_exit30(ms); e2, _ = ev_stop_pess(ms)
        print("  %-12s %4d | %4.0f%% | %+.3f | %+.3f" % (lab, len(ms), 100.0 * g / len(ms), e1, e2))
table("SOL at 10 min", lambda m: T[m][10][0], [(30, 40, "30-40"), (40, 50, "40-50"), (50, 60, "50-60"), (60, 70, "60-70"), (70, 86, "70-85")])
table("growth 2m->10m", lambda m: T[m][10][0] / max(T[m][2][0], 0.01), [(1.05, 1.3, "x1.05-1.3"), (1.3, 1.7, "x1.3-1.7"), (1.7, 2.5, "x1.7-2.5"), (2.5, 5, "x2.5-5"), (5, 1e9, "x5+")])
table("SOL at 2 min", lambda m: T[m][2][0], [(0, 10, "0-10"), (10, 20, "10-20"), (20, 30, "20-30"), (30, 45, "30-45"), (45, 90, "45+")])
table("dev buy SOL", lambda m: dev.get(m, -1), [(-1, 0, "unknown"), (0, 0.5, "0-0.5"), (0.5, 2, "0.5-2"), (2, 5, "2-5"), (5, 100, "5+")])
# distance to graduation: entering at 60 SOL leaves +50% to the top; is the hit rate higher close to the top?
print("\nsell-at-30 return distribution for the non-graduated:", end=" ")
rs = sorted(outcome_30(m)[1] for m in entries if outcome_30(m)[0] != "grad")
print("p25 %.2f p50 %.2f p75 %.2f; share above 1.0: %.0f%%" % (rs[len(rs)//4], rs[len(rs)//2], rs[3*len(rs)//4], 100 * sum(1 for r in rs if r > 1) / len(rs)))
