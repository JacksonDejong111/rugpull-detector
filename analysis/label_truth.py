"""Were the day-later labels true? Each label against its coin's own pool, read back from the chain.

A label rests on what DexScreener said about a day after the scan. This reads the last
transaction of the coin's canonical PumpSwap pool before the label was written, takes the
reserves it left behind, and applies the same rules (dataset.judge_outcome) to the pool's
own price and liquidity. A label is wrong when the pool gives the other answer (rugged
against not rugged) and the recorded price is off by more than a factor of two; smaller
disagreements sit on the $2,000 or the 90% line and are counted apart. Labels written more
than 30 hours after the scan are also judged at 25 hours, which is when a label on time is.

The population is the one evaluation/evaluate_rugpull.py tests. Needs the network and no
key: about three calls a coin on the public RPC, which allows about 40 coins a minute, so
the whole population takes an hour. What was read is kept in data/label_truth_state.json
and a second run carries on from it. Nothing else is written: no label is changed.
Pools quoted in another token than SOL are skipped and counted.

    python analysis/label_truth.py data [--only test|train|all] [--split 2026-10-30] [--until 2026-11-17]
"""
import argparse
import base64
import calendar
import collections
import json
import os
import struct
import sys
import time

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from scanner import chain, dataset  # noqa: E402

URL = "https://api.mainnet-beta.solana.com"
LATE_H, ON_TIME_H = 30, 25
_last, _slots, _anchors = {}, [], {}


def rpc(method, params):
    """Paced per method: the public RPC allows about 10 of each in 10 seconds."""
    for attempt in range(8):
        time.sleep(max(0.0, _last.get(method, 0) + 1.05 - time.time()))
        _last[method] = time.time()
        try:
            r = requests.post(URL, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=30)
        except requests.RequestException:
            time.sleep(3)
            continue
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(5 + 5 * attempt)
            continue
        body = r.json()
        if "error" in body:
            raise RuntimeError("%s: %s" % (method, body["error"]))
        return body["result"]
    raise RuntimeError("%s: gave up" % method)


def block_time(slot):
    """(time, slot) of the first slot at or after this one that holds a block."""
    for s in range(slot, slot + 40):
        try:
            t = rpc("getBlockTime", [s])
        except RuntimeError:
            continue
        if t:
            _slots.append((t, s))
            _slots.sort()
            return t, s
    raise RuntimeError("no block near slot %d" % slot)


def slot_at(t):
    if not _slots:
        head = rpc("getSlot", []) - 200
        block_time(head)
        block_time(head - 12_000_000)
    s = None
    for _ in range(14):
        i = min(max(1, sum(1 for x in _slots if x[0] < t)), len(_slots) - 1)
        (t0, s0), (t1, s1) = _slots[i - 1], _slots[i]
        s = int(s0 + (t - t0) * (s1 - s0) / max(1, t1 - t0))
        if abs(block_time(s)[0] - t) <= 3:
            break
    return s


def signature_at(t, step):
    """A signature from a block at t rounded up to step seconds: the cursor from which an
    account's history is read backwards, whatever it did since."""
    k = -(-int(t) // step) * step
    if k not in _anchors:
        s = slot_at(k)
        for d in range(30):
            try:
                b = rpc("getBlock", [s + d, {"encoding": "json", "transactionDetails": "signatures", "maxSupportedTransactionVersion": 1, "rewards": False}])
            except RuntimeError:
                continue
            if b and b.get("signatures"):
                _anchors[k] = b["signatures"][0]
                break
    return _anchors[k]


def reserves_at(mint, t):
    """[coins, SOL] in the canonical pool after its last transaction before t, or None."""
    pool = chain.canonical_pool_pda(mint)
    sigs = []
    for step in (600, 60):
        sigs = rpc("getSignaturesForAddress", [pool, {"limit": 1000, "before": signature_at(t, step)}])
        if len(sigs) < 1000 or (sigs[-1].get("blockTime") or 9e12) <= t:
            break
    done = [x for x in sigs if not x.get("err") and x.get("blockTime")]
    for x in ([x for x in done if x["blockTime"] <= t] or done[-1:])[:5]:
        tx = rpc("getTransaction", [x["signature"], {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1}])
        held = {b["mint"]: float(b["uiTokenAmount"]["uiAmountString"] or 0)
                for b in ((tx or {}).get("meta") or {}).get("postTokenBalances") or [] if b.get("owner") == pool}
        if held.get(mint) and chain.SOL_MINT in held:
            return [held[mint], held[chain.SOL_MINT]]
    return None


def virtual_sol(mints):
    """Each pool's virtual SOL reserve (constant over its life); None without a SOL pool."""
    out = {}
    for i in range(0, len(mints), 100):
        chunk = mints[i:i + 100]
        vals = rpc("getMultipleAccounts", [[chain.canonical_pool_pda(m) for m in chunk], {"encoding": "base64"}])["value"]
        for m, v in zip(chunk, vals):
            raw = base64.b64decode(v["data"][0]) if v else b""
            out[m] = struct.unpack_from("<q", raw, 245)[0] / 1e9 if len(raw) >= 253 else (0.0 if v else None)
    return out


def utc(day):
    return calendar.timegm(time.strptime(day, "%Y-%m-%d"))


def population(data_dir):
    """The evaluation's tokens (first scan within 60 minutes of migration, live) with the label
    and the scan the label was judged against, which is the coin's first scan of any kind."""
    labels, judged, first = dataset.latest_labels(data_dir), {}, {}
    for s in dataset.iter_jsonl("scans.jsonl", data_dir):
        m, f = s["mint"], s["features"]
        if m not in labels:
            continue
        if m not in judged or s["scanned_at"] < judged[m]["scanned_at"]:
            judged[m] = {"scanned_at": s["scanned_at"], "features": {k: f.get(k) for k in ("price_usd", "bonding_complete")}}
        mig = f.get("migrated_minutes_ago")
        if f.get("bonding_complete") and mig is not None and mig <= 60 and (m not in first or s["scanned_at"] < first[m][0]):
            first[m] = (s["scanned_at"], f.get("liquidity_usd") or 0, f.get("market_cap_usd") or 0, f.get("sol_usd"))
    return [(m, t, sol, labels[m], judged[m]) for m, (t, liq, cap, sol) in sorted(first.items(), key=lambda x: x[1][0])
            if liq >= 5000 and cap >= 10000 and labels[m]["outcome"] in dataset.SURVIVED + ("rugged",)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("data_dir")
    ap.add_argument("--split", default="2026-10-30")
    ap.add_argument("--until", default="2026-11-17")
    ap.add_argument("--only", default="all", choices=("train", "test", "all"))
    ap.add_argument("--max-coins", type=int, default=0, help="stop after this many (0 = all); coins labeled as survivors go first")
    a = ap.parse_args()
    rows = [r for r in population(a.data_dir) if r[1] < utc(a.until) and (a.only == "all" or (r[1] >= utc(a.split)) == (a.only == "test"))]
    rows.sort(key=lambda r: r[3]["outcome"] == "rugged")
    rows = rows[:a.max_coins] if a.max_coins else rows

    path = os.path.join(a.data_dir, "label_truth_state.json")
    seen = {}
    if os.path.exists(path):
        with open(path) as fh:
            seen = json.load(fh)
    unknown = [r[0] for r in rows if r[0] not in seen.setdefault("virtual", {})]
    seen["virtual"].update(virtual_sol(unknown))

    def judged_at(mint, t, sol_usd, base):
        """What the label rules say of the pool's own state at t: (outcome, price, liquidity)."""
        key, v = "%s %d" % (mint, t), seen["virtual"][mint]
        if v is None or not sol_usd:
            return None, None, None
        if key not in seen:
            seen[key] = reserves_at(mint, t)
            with open(path, "w") as fh:
                json.dump(seen, fh)
        if not seen[key]:
            return None, None, None
        coins, sol = seen[key]
        price = (sol + v) / coins * sol_usd
        liq = coins * price + sol * sol_usd
        return dataset.judge_outcome(base, {"bonding_complete": True, "price_usd": price, "liquidity_usd": liq}), price, liq

    count = collections.Counter()
    for n, (mint, t, sol_usd, label, base) in enumerate(rows, 1):
        part = "test" if t >= utc(a.split) else "train"
        rugged, at = label["outcome"] == "rugged", label["labeled_at"]
        own, price, liq = judged_at(mint, at, sol_usd, base)
        if own is None:
            count[part, label["outcome"], "not checked"] += 1
        elif (own == "rugged") == rugged:
            count[part, label["outcome"], "agrees"] += 1
        elif label.get("price_now") and not 0.5 <= label["price_now"] / price <= 2:
            count[part, label["outcome"], "WRONG"] += 1
            print("%s %s on %s at $%.0f, pool said $%.0f with $%.0f of liquidity: %s" % (
                mint, label["outcome"], time.strftime("%d %b %H:%M", time.gmtime(at)), label["price_now"] * 1e9, price * 1e9, liq, own), flush=True)
        else:
            count[part, label["outcome"], "on the line"] += 1
        if at - t > LATE_H * 3600:
            own, _, _ = judged_at(mint, int(t + ON_TIME_H * 3600), sol_usd, base)
            if own:
                count[part, label["outcome"], "late label, %s at %d h" % ("same" if (own == "rugged") == rugged else "the other answer", ON_TIME_H)] += 1
        if n % 50 == 0:
            print("%d of %d" % (n, len(rows)), file=sys.stderr, flush=True)
    for k, v in sorted(count.items()):
        print("%-6s %-10s %-36s %5d" % (k + (v,)))


if __name__ == "__main__":
    main()
