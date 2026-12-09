"""Stop-level sensitivity of the curve-momentum entry on the 2/10/30-min + day-later probe grid.
Entry: 10-min probe, sol >= 30, sol >= 1.05 x sol at 2 min, not complete, SOL-quoted.
Exit: graduation at 0.9 x graduation price, or stop, or still holding.
Fills: optimistic = at the stop level; pessimistic = at the next observed price (30 min / day later).
"""
import json, sys, collections, statistics
D = sys.argv[1]
FEE = 0.0125; SLIP = 0.01; PRIO = 0.004  # per 0.1 SOL round trip
def price(s): vs = 30.0 + s; return vs * vs            # curve price is proportional to (30 + sol)^2
GRAD = price(85.0) * 0.9
def net(gross): return gross * (1 - FEE - SLIP) ** 2 - 1 - PRIO / 0.1 * 1.0 * 0  # priority fee handled below

T = collections.defaultdict(dict)
meta = {}
for line in open(D + "/probes.jsonl"):
    p = json.loads(line)
    if not p.get("exists") or p.get("quote") != "SOL" or p.get("mayhem"):
        continue
    T[p["mint"]][int(p["t_minutes"])] = (p.get("sol_in_curve") or 0.0, bool(p.get("complete")))
    meta[p["mint"]] = p.get("created_at")
labels = {}
for line in open(D + "/probe_labels.jsonl"):
    l = json.loads(line); labels[l["mint"]] = l

entries = []
for m, t in T.items():
    if 2 not in t or 10 not in t: continue
    s2, c2 = t[2]; s10, c10 = t[10]
    if c2 or c10 or s10 < 30 or s10 < 1.05 * s2: continue
    entries.append(m)
print("entries:", len(entries), "of", len(T), "SOL-quoted launches")

def simulate(stop, fill):
    rets = []; exits = collections.Counter()
    for m in entries:
        t = T[m]; s10 = t[10][0]; pe = price(s10)
        lab = labels.get(m)
        # 30-minute point
        if 30 in t:
            s30, c30 = t[30]
            if c30 or price(s30) >= GRAD:
                rets.append(GRAD / pe); exits["graduated"] += 1; continue
            p30 = price(s30)
            if stop is not None and p30 <= pe * (1 - stop):
                rets.append((pe * (1 - stop) if fill == "opt" else p30) / pe); exits["stop_by_30m"] += 1; continue
        else:
            if not lab or lab["outcome"] == "gone":
                rets.append(0.0 if fill == "pess" else (1 - stop if stop else 0.0)); exits["gone"] += 1; continue
        # day-later point
        if not lab:
            exits["unlabeled"] += 1; continue
        if lab["outcome"] == "graduated":
            rets.append(GRAD / pe); exits["graduated_later"] += 1; continue
        if lab["outcome"] == "gone":
            rets.append((1 - stop) if (stop is not None and fill == "opt") else 0.0); exits["gone"] += 1; continue
        pf = price(lab.get("final_sol") or 0.0)
        if stop is not None and pf <= pe * (1 - stop):
            rets.append((pe * (1 - stop) if fill == "opt" else pf) / pe); exits["stop_later"] += 1
        else:
            rets.append(pf / pe); exits["held_to_day"] += 1
    nets = [g * (1 - FEE - SLIP) ** 2 - 1 - PRIO for g in rets]
    return len(nets), statistics.mean(nets), sum(1 for x in nets if x > 0) / len(nets), exits

print("\n%-6s %-5s %6s %8s %6s  %s" % ("stop", "fill", "n", "EV/SOL", "hit", "exits"))
for stop in (0.10, 0.15, 0.20, 0.30, 0.40, 0.50, 0.70, None):
    for fill in ("opt", "pess"):
        n, ev, hit, ex = simulate(stop, fill)
        print("%-6s %-5s %6d %+8.3f %5.0f%%  %s" % (("%.0f%%" % (100 * stop)) if stop else "none", fill, n, ev, 100 * hit, dict(ex)))

# how far below the stop do the stopped coins sit at the next observation? (the gap the fill assumption hides)
gaps = []
for m in entries:
    t = T[m]; pe = price(t[10][0])
    if 30 in t and not t[30][1]:
        r = price(t[30][0]) / pe
        if r <= 0.8: gaps.append(r)
print("\nstopped-by-30-min coins (20%% stop): %d; price at 30 min vs entry: median %.2f, quartiles %.2f / %.2f, share below 0.5: %.0f%%" % (
    len(gaps), statistics.median(gaps), sorted(gaps)[len(gaps)//4], sorted(gaps)[3*len(gaps)//4], 100 * sum(1 for g in gaps if g < 0.5) / len(gaps)))
# where does the 30-min price sit for all entries (the path distribution the stop is cutting)
rs = sorted(price(T[m][30][0]) / price(T[m][10][0]) for m in entries if 30 in T[m] and not T[m][30][1])
print("30-min price / entry for non-graduated entries (n=%d): p10 %.2f p25 %.2f p50 %.2f p75 %.2f p90 %.2f" % (len(rs), rs[len(rs)//10], rs[len(rs)//4], rs[len(rs)//2], rs[3*len(rs)//4], rs[9*len(rs)//10]))
grad30 = sum(1 for m in entries if 30 in T[m] and (T[m][30][1] or price(T[m][30][0]) >= GRAD))
print("graduated within 20 min of entry: %d (%.0f%%)" % (grad30, 100.0 * grad30 / len(entries)))
