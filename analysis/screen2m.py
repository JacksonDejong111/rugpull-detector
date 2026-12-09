"""Does anything known for free at the 2-minute probe separate the launches that dump?

Run on 9 Dec 2026 after one creator launched "NVIDIA" three times in 12 minutes and the
narrative paper trader bought all three. Candidate screens: the creator's other launches
in the 6 hours before, launches of the same ticker in the hour before, and the creator's
own buy as a share of the SOL in the curve; plus the story match itself as a control.

Only probes read on time (late_s present and <= 60 s, i.e. written after the 8 Dec fix)
are decision points or outcomes. Outcomes come from the on-time 10- and 30-minute probes:
curve price relative to the 2-minute price, price ~ (30 + SOL)^2, a completed curve taken
at 85 SOL. Before fees, and coarser than the paper trader's 5-second marks.

    python analysis/screen2m.py data [days back, default 4]
"""
import bisect, collections, json, sys, time

D = sys.argv[1]
SINCE = time.time() - float(sys.argv[2] if len(sys.argv) > 2 else 4) * 86400
V, GRAD_SOL = 30.0, 85.0


def price(sol, complete):
    return (V + (GRAD_SOL if complete else sol)) ** 2


rows2, rows10, rows30 = {}, {}, {}
by_creator = collections.defaultdict(list)
by_sym = collections.defaultdict(list)
with open(D + "/probes.jsonl", errors="replace") as fh:
    for line in fh:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        m, t = r.get("mint"), r.get("t_minutes")
        if not m or t is None or (r.get("created_at") or 0) < SINCE:
            continue
        t = int(t)
        on_time = r.get("late_s") is not None and r["late_s"] <= 60
        if t == 2:
            ca = r.get("created_at") or 0
            sym = (r.get("symbol") or "").strip().upper()
            if r.get("creator"):
                by_creator[r["creator"]].append(ca)
            if sym:
                by_sym[sym].append(ca)
            if on_time:
                rows2[m] = {"ca": ca, "sol": r.get("sol_in_curve") or 0.0, "complete": bool(r.get("complete")),
                            "creator": r.get("creator"), "sym": sym, "dev": r.get("dev_buy_sol"),
                            "narr": (r.get("narr_score") or 0) >= 2 and bool(r.get("narr_offplatform_terms"))}
        elif on_time and t == 10:
            rows10[m] = (r.get("sol_in_curve") or 0.0, bool(r.get("complete")))
        elif on_time and t == 30:
            rows30[m] = (r.get("sol_in_curve") or 0.0, bool(r.get("complete")))
for d in (by_creator, by_sym):
    for k in d:
        d[k].sort()


def prior(lst, ca, window):
    return bisect.bisect_left(lst, ca) - bisect.bisect_left(lst, ca - window)


items = []
for m, r in rows2.items():
    if r["sol"] < 3 or r["complete"] or m not in rows10:
        continue
    p2 = price(r["sol"], False)
    it = dict(r)
    it["r10"] = price(*rows10[m]) / p2 - 1
    it["sol10"] = rows10[m][0]
    it["bond"] = rows10[m][1] or (m in rows30 and rows30[m][1])
    it["r30"] = (price(*rows30[m]) / p2 - 1) if m in rows30 else None
    it["cre6h"] = prior(by_creator.get(r["creator"], []), r["ca"], 6 * 3600) if r["creator"] else None
    it["sym1h"] = prior(by_sym.get(r["sym"], []), r["ca"], 3600) if r["sym"] else None
    it["devshare"] = (r["dev"] / r["sol"]) if r["dev"] is not None and r["sol"] else None
    items.append(it)


def line(label, xs):
    if not xs:
        print("  %-40s n=   0" % label)
        return
    n = len(xs)
    r30 = [x["r30"] for x in xs if x["r30"] is not None]
    print("  %-40s n=%4d  down 30%%+ at 10m %3.0f%%  under 1 SOL at 10m %3.0f%%  bonded %4.1f%% (%d)  price move 10m %+.2f  30m %s" % (
        label, n, 100.0 * sum(1 for x in xs if x["r10"] <= -0.30) / n, 100.0 * sum(1 for x in xs if x["sol10"] < 1) / n,
        100.0 * sum(1 for x in xs if x["bond"]) / n, sum(1 for x in xs if x["bond"]),
        sum(x["r10"] for x in xs) / n, ("%+.2f" % (sum(r30) / len(r30))) if r30 else "n/a"))


print("launches with 3+ SOL at an on-time 2-minute probe and an on-time 10-minute probe: %d" % len(items))
line("all", items)
line("name matched a story (the entry rule)", [x for x in items if x["narr"]])
line("no story match", [x for x in items if not x["narr"]])
print("by SOL at 2 minutes:")
for lo, hi in ((3, 10), (10, 20), (20, 200)):
    line("%d-%d SOL" % (lo, hi), [x for x in items if lo <= x["sol"] < hi])
print("by the creator's other launches in the 6 hours before:")
line("none", [x for x in items if x["cre6h"] == 0])
line("1 or more", [x for x in items if (x["cre6h"] or 0) >= 1])
print("by launches of the same ticker in the hour before:")
line("none", [x for x in items if x["sym1h"] == 0])
line("1 or more", [x for x in items if (x["sym1h"] or 0) >= 1])
print("by the creator's own buy as a share of the SOL at 2 minutes:")
line("no creator buy", [x for x in items if x["devshare"] == 0])
line("under half", [x for x in items if x["devshare"] is not None and 0 < x["devshare"] < 0.5])
line("half or more", [x for x in items if x["devshare"] is not None and x["devshare"] >= 0.5])
