"""Exit study for the curve-momentum paper trade, on real minute-by-minute prices.

The probe grid (2/10/30 min, day later) cannot say where a stop or a take-profit
should sit: a coin that is -75% at 30 minutes was somewhere above the stop and
then was not, and nothing recorded says when or from how high. This script pulls
1-minute candles for every coin the entry rule fired on over the recorded weeks
(GeckoTerminal, free, no key) and replays stop / take-profit / trailing / time
exits on the actual path after entry, with conservative fills.

Run on the droplet (it needs to reach api.geckoterminal.com):

    cd /opt/pumpscan && python3 exitstudy.py --data-dir /opt/pumpscan/data
    python3 exitstudy.py --data-dir /opt/pumpscan/data --limit 20     # quick coverage check first

Candles are cached in <data-dir>/exitstudy_cache so a rerun is instant. About 30
requests a minute are allowed, two per coin: 400 coins take ~30 minutes.
"""

import argparse
import collections
import json
import os
import statistics
import sys
import time

import requests

API = "https://api.geckoterminal.com/api/v2"
HEADERS = {"Accept": "application/json;version=20230302", "User-Agent": "pumpscan-exitstudy/1.0"}
FEE, SLIP, PRIO = 0.0125, 0.01, 0.004          # pump.fun fee, slippage each way, priority fees per 0.1 SOL round trip
MIN_SOL, RISE = 30.0, 1.05                      # the paper trader's entry: 10-min probe, 30+ SOL, up 5% since 2 min
GRAD_EXIT = 0.9                                 # sell at 90% of graduation price (ahead of the migration freeze)


def curve_price(sol):
    vs = 30.0 + sol
    return vs * vs / (1.073e9 * 30.0)           # SOL per token on a standard curve


def net(gross):
    return gross * (1 - FEE - SLIP) ** 2 - 1 - PRIO


# ---------------------------------------------------------------- data

def load_entries(data_dir, since_days=None):
    T = collections.defaultdict(dict)
    created, symbol = {}, {}
    cutoff = time.time() - since_days * 86400 if since_days else None
    with open(os.path.join(data_dir, "probes.jsonl")) as fh:
        for line in fh:
            try:
                p = json.loads(line)
            except ValueError:
                continue
            if not p.get("exists") or p.get("quote") != "SOL" or p.get("mayhem"):
                continue
            if cutoff and (p.get("created_at") or 0) < cutoff:
                continue
            T[p["mint"]][int(p["t_minutes"])] = (p.get("sol_in_curve") or 0.0, bool(p.get("complete")))
            created[p["mint"]] = p.get("created_at")
            if p.get("symbol"):
                symbol[p["mint"]] = p["symbol"]
    out = []
    for m, t in T.items():
        if 2 not in t or 10 not in t or t[2][1] or t[10][1]:
            continue
        s2, s10 = t[2][0], t[10][0]
        if s10 >= MIN_SOL and s10 >= RISE * s2 and created.get(m):
            out.append({"mint": m, "created_at": created[m], "symbol": symbol.get(m), "sol2": s2, "sol10": s10})
    out.sort(key=lambda e: e["created_at"])
    return out


class Gecko:
    def __init__(self, cache_dir, min_interval=2.1):
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)
        self.min_interval = min_interval
        self.last = 0.0
        self.calls = 0

    def get(self, path, params=None):
        for attempt in range(4):
            wait = self.min_interval - (time.time() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            self.calls += 1
            r = requests.get(API + path, params=params, headers=HEADERS, timeout=30)
            if r.status_code == 429:
                time.sleep(65)
                continue
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.json()
        return None

    def candles(self, mint, created_at):
        """1-minute candles (SOL per token) from creation to +3 h, oldest first, or None."""
        cp = os.path.join(self.cache_dir, mint + ".json")
        if os.path.exists(cp):
            with open(cp) as fh:
                return json.load(fh)
        result = {"pool": None, "dex": None, "candles": [], "dexes": []}
        pools = self.get("/networks/solana/tokens/%s/pools" % mint) or {}
        curve_pool = None
        for p in pools.get("data") or []:
            dex = (((p.get("relationships") or {}).get("dex") or {}).get("data") or {}).get("id") or ""
            addr = (p.get("attributes") or {}).get("address")
            result["dexes"].append(dex)
            if "pump" in dex and "swap" not in dex and addr:
                curve_pool = (addr, dex)
                break
        if curve_pool:
            result["pool"], result["dex"] = curve_pool
            data = self.get("/networks/solana/pools/%s/ohlcv/minute" % curve_pool[0],
                            {"aggregate": 1, "limit": 200, "before_timestamp": int(created_at + 3 * 3600),
                             "currency": "token", "token": "base"}) or {}
            rows = ((data.get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
            rows = [r for r in rows if r and r[0] >= created_at - 60]
            rows.sort(key=lambda r: r[0])
            result["candles"] = rows
        with open(cp, "w") as fh:
            json.dump(result, fh)
        return result


# ---------------------------------------------------------------- simulation

def simulate(candles, created_at, sol10, stop=None, tp=None, trail=None, hold_min=120, tp_fill="conservative"):
    """Replay one exit rule on the minute path after the 10-minute entry.
    Returns (net return, exit kind, minutes held, peak gain) or None if there is no
    usable candle at entry. Fills are conservative: a stop that is breached fills at
    the candle's close when the close is below the level (the dump went through);
    a take-profit fills at the level, or at the close when the close is below it."""
    t_entry = created_at + 600
    after = [c for c in candles if c[0] >= t_entry - 60]
    if not after:
        return None
    entry = float(after[0][1])                    # open of the entry minute
    if entry <= 0:
        return None
    grad = entry * curve_price(85.0) / curve_price(sol10) * GRAD_EXIT
    stop_lvl = entry * (1 - stop) if stop else None
    tp_lvl = entry * (1 + tp) if tp else None
    peak = entry
    for i, c in enumerate(after[1:], start=1):
        h, l, cl = float(c[2]), float(c[3]), float(c[4])
        if i > hold_min:
            return net(cl / entry), "timeout", i, peak / entry - 1
        peak = max(peak, h)
        # worst-first inside a minute: a stop or trailing stop breached in the same candle as a take-profit is taken as the stop
        if stop_lvl and l <= stop_lvl:
            fill = cl if cl < stop_lvl else stop_lvl
            return net(fill / entry), "stop", i, peak / entry - 1
        if trail:
            tl = peak * (1 - trail)
            if tl > entry * 0.999 and l <= tl:    # only once the trail has locked in at least break-even
                fill = cl if cl < tl else tl
                return net(fill / entry), "trail", i, peak / entry - 1
        if h >= grad:
            return net(grad / entry), "graduated", i, peak / entry - 1
        if tp_lvl and h >= tp_lvl:
            fill = tp_lvl if (tp_fill == "level" or cl >= tp_lvl) else max(cl, entry)
            return net(fill / entry), "take_profit", i, peak / entry - 1
    last = float(after[-1][4])
    return net(last / entry), "pool_ended", len(after) - 1, peak / entry - 1


def variants():
    out = [("paper trader today: stop 20%, hold 120", dict(stop=0.2, hold_min=120))]
    for stop in (0.2, 0.3, 0.5, None):
        for tp in (None, 0.3, 0.5, 0.8):
            for trail in (None, 0.25, 0.4):
                for hold in (30, 60, 120):
                    if tp is None and trail is None and hold == 120 and stop == 0.2:
                        continue
                    name = "stop %s | tp %s | trail %s | hold %d" % (
                        ("%.0f%%" % (100 * stop)) if stop else "none", ("+%.0f%%" % (100 * tp)) if tp else "none",
                        ("%.0f%%" % (100 * trail)) if trail else "none", hold)
                    out.append((name, dict(stop=stop, tp=tp, trail=trail, hold_min=hold)))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=os.environ.get("PUMPSCAN_DATA_DIR", "data"))
    ap.add_argument("--limit", type=int, default=None, help="only the first N entries (coverage check)")
    ap.add_argument("--since-days", type=float, default=None)
    ap.add_argument("--out", default=None, help="write per-variant results as JSON")
    a = ap.parse_args()

    entries = load_entries(a.data_dir, a.since_days)
    print("entry rule fired on %d launches" % len(entries))
    if a.limit:
        entries = entries[-a.limit:]
    g = Gecko(os.path.join(a.data_dir, "exitstudy_cache"))
    paths = {}
    t0 = time.time()
    for i, e in enumerate(entries, 1):
        try:
            res = g.candles(e["mint"], e["created_at"])
        except Exception as ex:
            print("  %s: %s" % (e["mint"][:8], str(ex)[:80]), file=sys.stderr)
            continue
        if res and res["candles"]:
            paths[e["mint"]] = res
        if i % 25 == 0:
            print("  %d/%d fetched, %d with candles, %.0f s" % (i, len(entries), len(paths), time.time() - t0))
    covered = [e for e in entries if e["mint"] in paths]
    print("candles found for %d of %d entries (%d API calls)" % (len(covered), len(entries), g.calls))
    if not covered:
        seen = collections.Counter()
        for e in entries:
            cp = os.path.join(g.cache_dir, e["mint"] + ".json")
            if os.path.exists(cp):
                with open(cp) as fh:
                    seen.update(json.load(fh).get("dexes") or ["(no pools listed)"])
        print("GeckoTerminal has no pump.fun curve candles for these coins; nothing to replay. Pool venues it listed: %s" % dict(seen))
        return

    # the path itself: where the peak sits and when
    peaks = []
    for e in covered:
        r = simulate(paths[e["mint"]]["candles"], e["created_at"], e["sol10"], stop=None, hold_min=120)
        if r:
            peaks.append(r[3])
    peaks.sort()
    if peaks:
        print("\npeak gain after entry, no exit (n=%d): p25 %+.0f%%  p50 %+.0f%%  p75 %+.0f%%  share that ever showed +30%%: %.0f%%  +50%%: %.0f%%" % (
            len(peaks), 100 * peaks[len(peaks) // 4], 100 * peaks[len(peaks) // 2], 100 * peaks[3 * len(peaks) // 4],
            100 * sum(1 for p in peaks if p >= 0.3) / len(peaks), 100 * sum(1 for p in peaks if p >= 0.5) / len(peaks)))

    rows = []
    for name, kw in variants():
        rets, exits = [], collections.Counter()
        for e in covered:
            r = simulate(paths[e["mint"]]["candles"], e["created_at"], e["sol10"], **kw)
            if r:
                rets.append(r[0])
                exits[r[1]] += 1
        if rets:
            rows.append({"variant": name, "n": len(rets), "ev": statistics.mean(rets),
                         "hit": sum(1 for x in rets if x > 0) / len(rets), "median": statistics.median(rets),
                         "exits": dict(exits), **{k: v for k, v in kw.items()}})
    rows.sort(key=lambda r: -r["ev"])
    print("\n%-46s %4s %8s %5s %7s  %s" % ("exit rule", "n", "EV/SOL", "hit", "median", "exits"))
    base = [r for r in rows if r["variant"].startswith("paper trader")]
    for r in base + rows[:15] + [{"variant": "...", "n": 0, "ev": 0, "hit": 0, "median": 0, "exits": {}}] + rows[-5:]:
        if r["variant"] == "...":
            print("...")
            continue
        print("%-46s %4d %+8.3f %4.0f%% %+6.0f%%  %s" % (r["variant"], r["n"], r["ev"], 100 * r["hit"], 100 * r["median"],
                                                      ",".join("%s=%d" % kv for kv in sorted(r["exits"].items()))))
    print("\npositive variants: %d of %d" % (sum(1 for r in rows if r["ev"] > 0), len(rows)))

    # validation against the paper trader's own fills, where both exist
    pt = os.path.join(a.data_dir, "paper_trades.jsonl")
    if os.path.exists(pt):
        print("\nrecorded paper trades vs candle replay of the same rule (stop 20%, hold 120):")
        with open(pt) as fh:
            for line in fh:
                t = json.loads(line)
                e = next((x for x in entries if x["mint"] == t["mint"]), None)
                if not e or t["mint"] not in paths:
                    continue
                r = simulate(paths[t["mint"]]["candles"], e["created_at"], e["sol10"], stop=0.2, hold_min=120)
                if r:
                    print("  %-10s recorded %+5.0f%% (%s)   replay %+5.0f%% (%s, %d min)" % (
                        (t.get("symbol") or "")[:10], 100 * t["ret"], t["exit"], 100 * r[0], r[1], r[2]))
    if a.out:
        with open(a.out, "w") as fh:
            json.dump(rows, fh, indent=1)
        print("wrote", a.out)


if __name__ == "__main__":
    main()
