"""Scan logging and outcome labeling, so the heuristic can be replaced by a
model trained on your own data.

Files (in the data directory, default ./data):
  scans.jsonl   one line per scan: features + score at scan time
  labels.jsonl  one line per labeled mint: outcome observed later

Outcome labels:
  graduated   completed the bonding curve after the scan
  alive       graduated, still liquid (>= $10k) and holding >= 50% of scan-time price
  faded       graduated but drifted below those marks without a clear rug
  rugged      liquidity gone (< $2k) or price down 90%+ from scan time
  dead        never graduated and stopped trading
"""

import json
import os
import re
import sys
import time

from . import chain

DEFAULT_DIR = os.environ.get("PUMPSCAN_DATA_DIR", "data")


def _path(name, data_dir=None):
    d = data_dir or DEFAULT_DIR
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, name)


def log_scan(result, data_dir=None, reason=None, extra=None):
    row = {
        "scanned_at": int(time.time()),
        "mint": result["features"].get("mint"),
        "reason": reason,
        "features": result["features"],
        "risk_score": result["score"]["risk_score"],
        "verdict": result["score"]["verdict"],
        "outcome_probability": result["score"]["outcome_probability"],
    }
    if extra:
        row.update(extra)
    with open(_path("scans.jsonl", data_dir), "a") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


def add_label(mint, outcome, note="", data_dir=None, price_now=None, liquidity_now=None, horizon_days=1, extra=None):
    row = {"labeled_at": int(time.time()), "mint": mint, "outcome": outcome, "note": note,
           "price_now": price_now, "liquidity_now": liquidity_now, "horizon_days": horizon_days}
    if extra:
        row.update(extra)
    with open(_path("labels.jsonl", data_dir), "a") as fh:
        fh.write(json.dumps(row) + "\n")


def labels_by_horizon(data_dir=None):
    """{mint: {horizon_days: label_row}} so the 1-, 3- and 7-day outcomes of a
    coin can be read side by side."""
    out = {}
    for row in iter_jsonl("labels.jsonl", data_dir):
        out.setdefault(row["mint"], {})[row.get("horizon_days", 1)] = row
    return out


def scans_due_for_horizon(horizon_days, data_dir=None, max_late_days=None):
    """Earliest scan per mint that has a 1-day label of graduated/alive/faded
    (so the coin survived the first day), is older than horizon_days, and has
    no label at that horizon yet. With max_late_days, a scan that is still
    unjudged that long after its horizon is given up on: re-fetching it every
    pass costs RPC calls and never produced a label."""
    byh = labels_by_horizon(data_dir)
    want = set()
    for m, h in byh.items():
        day1 = h.get(1)
        if day1 and day1["outcome"] in ("graduated", "alive", "faded") and horizon_days not in h:
            want.add(m)
    first = {}
    for row in iter_jsonl("scans.jsonl", data_dir):
        m = row["mint"]
        if m not in want:
            continue
        if m not in first or row["scanned_at"] < first[m]["scanned_at"]:
            first[m] = row
    now = time.time()
    cutoff = now - horizon_days * 86400
    oldest = now - (horizon_days + max_late_days) * 86400 if max_late_days else None
    return [s for s in first.values() if s["scanned_at"] <= cutoff and (oldest is None or s["scanned_at"] >= oldest)]


def iter_jsonl(name, data_dir=None):
    """Rows of a data file, one at a time. probes.jsonl is over a million rows:
    held as a list of dicts it is several GB, which is what the OOM killer was
    ending the watcher for. A line cut short by a kill mid-write is skipped."""
    p = _path(name, data_dir)
    if not os.path.exists(p):
        return
    with open(p, errors="replace") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                yield json.loads(line)
            except ValueError:
                continue


def read_jsonl(name, data_dir=None):
    """The whole file as a list. Fine for the small files and for tests; use
    iter_jsonl for probes.jsonl, probe_labels.jsonl and scans.jsonl."""
    return list(iter_jsonl(name, data_dir))


def latest_labels(data_dir=None):
    """The 1-day label per mint (the training target). Longer horizons live
    alongside it; see labels_by_horizon()."""
    out = {}
    for row in iter_jsonl("labels.jsonl", data_dir):
        if row.get("horizon_days", 1) == 1:
            out[row["mint"]] = row
    return out


def unlabeled_scans(min_age_hours=24, data_dir=None, max_age_hours=None, stats=None):
    """Earliest scan per mint that has no label yet and is old enough to judge.
    With max_age_hours, scans older than that are left out (and counted in
    stats["too_old"]): a scan judge_outcome could not decide in a week will not
    be decided by asking again every hour."""
    labels = latest_labels(data_dir)
    first = {}
    for row in iter_jsonl("scans.jsonl", data_dir):
        m = row["mint"]
        if m in labels:
            continue
        if m not in first or row["scanned_at"] < first[m]["scanned_at"]:
            first[m] = row
    now = time.time()
    cutoff = now - min_age_hours * 3600
    oldest = now - max_age_hours * 3600 if max_age_hours else None
    out = [r for r in first.values() if r["scanned_at"] <= cutoff and (oldest is None or r["scanned_at"] >= oldest)]
    if stats is not None:
        stats["too_old"] = sum(1 for r in first.values() if oldest is not None and r["scanned_at"] < oldest)
    return out


def judge_outcome(scan_row, now_features):
    """Decide an outcome label by comparing the scan-time features to the
    current state. Returns None when the re-check lacks the data to judge, so
    an RPC hiccup never writes a wrong label. Rules are deliberately simple;
    adjust to your definition of success."""
    then = scan_row["features"]
    complete = now_features.get("bonding_complete")
    if complete is None:
        return None
    liq = now_features.get("liquidity_usd")
    price_then = then.get("price_usd")
    price_now = now_features.get("price_usd")
    txns = now_features.get("txns_h24")
    progress = now_features.get("curve_progress_pct")

    if complete:
        if liq is not None and liq < 2000:
            return "rugged"
        if price_then and price_now is not None and price_now < price_then * 0.1:
            return "rugged"
        if not then.get("bonding_complete"):
            return "graduated"
        if liq is None or price_now is None or not price_then:
            return None
        if liq >= 10000 and price_now >= price_then * 0.5:
            return "alive"
        return "faded"
    if txns is not None and txns == 0:
        return "dead"
    if progress is not None and progress < 5 and txns is not None and txns < 5:
        return "dead"
    return None  # still in play, judge later


def undecided_for_now(scan_row, now_features):
    """True when judge_outcome said None although this read lacked nothing, so the next
    pass would only get the same answer: the coin is still on its curve and either still
    trading or no longer listed by DexScreener (its trade count stays unknown), or it has
    migrated and the scan has no price to compare with. False when a read is missing (the
    curve, DexScreener, or the liquidity or price of a migrated coin): the next pass can
    put that right."""
    complete = now_features.get("bonding_complete")
    if complete is None:
        return False
    if not complete:
        return now_features.get("dex_pairs") is not None
    return (now_features.get("liquidity_usd") is not None and now_features.get("price_usd") is not None
            and not scan_row["features"].get("price_usd"))


SURVIVED = ("alive", "faded", "graduated")


def _pool_quote(f):
    """(quote mint of the coin's canonical pool, its price in USD or None). The curve names
    the quote; a coin whose curve was not read is taken to have the quote of its pair. SOL
    comes from Jupiter. Anything else is priced from the pair itself: a pair whose coin
    price is wrong still has the price of its quote token about right."""
    q = f.get("quote")
    mint = {"SOL": chain.SOL_MINT, "USDC": chain.USDC_MINT}.get(q, q) or f.get("pair_quote") or chain.SOL_MINT
    usd = f.get("sol_usd") if mint == chain.SOL_MINT else 1.0 if mint == chain.USDC_MINT else None
    if not usd and f.get("pair_quote") == mint:
        usd = f.get("pair_quote_usd")
    return mint, usd


def confirm_outcome(scan_row, now_features, read_pool):
    """(outcome, features it rests on). A label that says a coin survived has to be borne
    out by the reserves of its canonical pool; judge_outcome alone believes the quote.

    Why: DexScreener's price is that of the last trade, whatever its size. On 26 and 29 Oct
    2026 a wave of dust trades went through drained pools, each a few thousandths of a
    coin for 2 lamports, the least a trade can cost. Rounded up like that the price is
    anything, and it is multiplied by the coins in the pool, which after a drain is nearly
    the whole supply: coins worth $1,800 were labeled alive with $80,000 of liquidity
    (docs/research/day-later-labels.md). The reserves cannot be moved that way.

    read_pool(mint, quote_mint) is chain.get_canonical_pool bound to a client: one RPC
    call, made only when the quote says the coin survived (about a quarter of the labels):
      the pool agrees                    the outcome judged on the pool's own price and liquidity
      the pool disagrees, and the quote  the pool's outcome: these are its reserves, the quote
        is of this pool or of none         is wrong (a coin DexScreener has dropped is priced from
                                           RugCheck's stored report)
      the quote is of another pool, or   None. Nothing is written; the caller asks again later
        pool or quote price are unread
    A read that fails raises, so the caller can tell a passing fault from a real doubt."""
    outcome = judge_outcome(scan_row, now_features)
    if outcome not in SURVIVED:
        return outcome, now_features
    quote_mint, usd = _pool_quote(now_features)
    pool = read_pool(scan_row["mint"], quote_mint)
    if not pool or not pool.get("exists") or not usd:
        return None, now_features
    price = pool["price_quote"] * usd
    # liquidity as DexScreener counts it: both sides of the pool, the coins at the pool's price
    seen = dict(now_features, price_usd=price, liquidity_usd=pool["tokens"] * price + pool["quote"] * usd,
                pool_quote_usd=pool["quote"] * usd)
    own = judge_outcome(scan_row, seen)
    only_pool = now_features.get("pair_address") == pool["pool"] or now_features.get("dex_pairs") == 0
    if own in SURVIVED or (own and only_pool):
        return own, seen
    return None, now_features


def label_extra(quote, seen):
    """What a label row keeps besides the outcome: the dollars of SOL (or other quote token)
    really in the pool, and the quoted price when it was off by more than a factor of two,
    so a bad day can be found again."""
    if "pool_quote_usd" not in seen:
        return None
    out = {"pool_quote_usd": round(seen["pool_quote_usd"], 2)}
    q, p = quote.get("price_usd"), seen["price_usd"]
    if q and not 0.5 <= q / p <= 2.0:
        out.update(quoted_price=q, quoted_liquidity=quote.get("liquidity_usd"))
    return out


# --- probes: cheap curve snapshots of every launch the watcher sees ----------------

def log_probe(row, data_dir=None):
    """row: {mint, created_at, t_minutes, sol_in_curve, progress_pct, complete,
    dev_buy_sol, quote, ...}. One line per probe; several per mint."""
    with open(_path("probes.jsonl", data_dir), "a") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


def log_crowd(row, data_dir=None):
    """One line per coin: trade counts, volume and holders read at its 2-minute probe
    (scanner/crowd.py). A record: nothing in the watcher reads this file back."""
    with open(_path("crowd.jsonl", data_dir), "a") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


def probe_late_s(row):
    """Seconds between a probe's slot (created_at + t_minutes) and the moment
    the curve was actually read. Rows written since the timing fix carry it as
    late_s and have a created_at taken when the launch arrived on the feed. For
    older rows it is derived, and is only as good as their created_at, which
    was the time the main loop got to the message (see docs/HANDOFF.md)."""
    v = row.get("late_s")
    if v is not None:
        return v
    c, p, t = row.get("created_at"), row.get("probed_at"), row.get("t_minutes")
    if not c or not p or t is None:
        return None
    return p - c - t * 60.0


def probe_labels(data_dir=None):
    out = {}
    for row in iter_jsonl("probe_labels.jsonl", data_dir):
        out[row["mint"]] = row
    return out


def probe_outcomes(data_dir=None):
    """{mint: outcome} only. A tenth of the memory of probe_labels() for the
    callers that never look at final_sol."""
    out = {}
    for row in iter_jsonl("probe_labels.jsonl", data_dir):
        out[row["mint"]] = sys.intern(str(row.get("outcome")))
    return out


def add_probe_label(mint, outcome, data_dir=None, final_sol=None, final_progress=None):
    row = {"labeled_at": int(time.time()), "mint": mint, "outcome": outcome,
           "final_sol": final_sol, "final_progress": final_progress}
    with open(_path("probe_labels.jsonl", data_dir), "a") as fh:
        fh.write(json.dumps(row) + "\n")


_MINT_RE = re.compile(r'"mint":\s*"([^"\\]+)"')


def probe_created_at(mints, data_dir=None):
    """{mint: earliest created_at} for the given mints, from one streamed pass
    over probes.jsonl. Rows of other mints are skipped from the raw line."""
    want, out = set(mints), {}
    p = _path("probes.jsonl", data_dir)
    if not want or not os.path.exists(p):
        return out
    with open(p, errors="replace") as fh:
        for line in fh:
            m = _MINT_RE.search(line)
            if not m or m.group(1) not in want:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            c = row.get("created_at")
            if c and (row["mint"] not in out or c < out[row["mint"]]):
                out[row["mint"]] = c
    return out


def unlabeled_probe_mints(min_age_hours=24, data_dir=None):
    """Mints with probes older than min_age_hours and no probe label yet.
    Streams both files: only the labeled mints (a set) and the unlabeled ones
    (a day or two of launches) are ever in memory, and a row whose mint is
    already labeled is recognised from the raw line without parsing it."""
    labeled = set()
    p = _path("probe_labels.jsonl", data_dir)
    if os.path.exists(p):
        with open(p, errors="replace") as fh:
            for line in fh:
                m = _MINT_RE.search(line)
                if m:
                    labeled.add(m.group(1))
                    continue
                try:
                    labeled.add(json.loads(line)["mint"])
                except (ValueError, KeyError, TypeError):
                    continue
    cutoff = time.time() - min_age_hours * 3600
    created = {}
    p = _path("probes.jsonl", data_dir)
    if os.path.exists(p):
        with open(p, errors="replace") as fh:
            for line in fh:
                m = _MINT_RE.search(line)
                if m and m.group(1) in labeled:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                mint = row.get("mint")
                if not mint or mint in labeled:
                    continue
                c = row.get("created_at") or 0
                created[mint] = min(c, created.get(mint, c))
    return [m for m, c in created.items() if c and c <= cutoff]
