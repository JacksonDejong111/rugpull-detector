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
import time

DEFAULT_DIR = os.environ.get("PUMPSCAN_DATA_DIR", "data")


def _path(name, data_dir=None):
    d = data_dir or DEFAULT_DIR
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, name)


def log_scan(result, data_dir=None, reason=None):
    row = {
        "scanned_at": int(time.time()),
        "mint": result["features"].get("mint"),
        "reason": reason,
        "features": result["features"],
        "risk_score": result["score"]["risk_score"],
        "verdict": result["score"]["verdict"],
        "outcome_probability": result["score"]["outcome_probability"],
    }
    with open(_path("scans.jsonl", data_dir), "a") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


def add_label(mint, outcome, note="", data_dir=None, price_now=None, liquidity_now=None, horizon_days=1):
    row = {"labeled_at": int(time.time()), "mint": mint, "outcome": outcome, "note": note,
           "price_now": price_now, "liquidity_now": liquidity_now, "horizon_days": horizon_days}
    with open(_path("labels.jsonl", data_dir), "a") as fh:
        fh.write(json.dumps(row) + "\n")


def labels_by_horizon(data_dir=None):
    """{mint: {horizon_days: label_row}} so the 1-, 3- and 7-day outcomes of a
    coin can be read side by side."""
    out = {}
    for row in read_jsonl("labels.jsonl", data_dir):
        out.setdefault(row["mint"], {})[row.get("horizon_days", 1)] = row
    return out


def scans_due_for_horizon(horizon_days, data_dir=None):
    """Earliest scan per mint that has a 1-day label of graduated/alive/faded
    (so the coin survived the first day), is older than horizon_days, and has
    no label at that horizon yet."""
    byh = labels_by_horizon(data_dir)
    first = {}
    for row in read_jsonl("scans.jsonl", data_dir):
        m = row["mint"]
        if m not in first or row["scanned_at"] < first[m]["scanned_at"]:
            first[m] = row
    cutoff = time.time() - horizon_days * 86400
    out = []
    for m, scan in first.items():
        h = byh.get(m) or {}
        day1 = h.get(1)
        if not day1 or day1["outcome"] not in ("graduated", "alive", "faded"):
            continue
        if horizon_days in h or scan["scanned_at"] > cutoff:
            continue
        out.append(scan)
    return out


def read_jsonl(name, data_dir=None):
    p = _path(name, data_dir)
    if not os.path.exists(p):
        return []
    with open(p) as fh:
        return [json.loads(line) for line in fh if line.strip()]


def latest_labels(data_dir=None):
    """The 1-day label per mint (the training target). Longer horizons live
    alongside it; see labels_by_horizon()."""
    out = {}
    for row in read_jsonl("labels.jsonl", data_dir):
        if row.get("horizon_days", 1) == 1:
            out[row["mint"]] = row
    return out


def unlabeled_scans(min_age_hours=24, data_dir=None):
    """Earliest scan per mint that has no label yet and is old enough to judge."""
    labels = latest_labels(data_dir)
    first = {}
    for row in read_jsonl("scans.jsonl", data_dir):
        m = row["mint"]
        if m in labels:
            continue
        if m not in first or row["scanned_at"] < first[m]["scanned_at"]:
            first[m] = row
    cutoff = time.time() - min_age_hours * 3600
    return [r for r in first.values() if r["scanned_at"] <= cutoff]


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


# --- probes: cheap curve snapshots of every launch the watcher sees ----------------

def log_probe(row, data_dir=None):
    """row: {mint, created_at, t_minutes, sol_in_curve, progress_pct, complete,
    dev_buy_sol, quote, ...}. One line per probe; several per mint."""
    with open(_path("probes.jsonl", data_dir), "a") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


def probe_labels(data_dir=None):
    out = {}
    for row in read_jsonl("probe_labels.jsonl", data_dir):
        out[row["mint"]] = row
    return out


def add_probe_label(mint, outcome, data_dir=None, final_sol=None, final_progress=None):
    row = {"labeled_at": int(time.time()), "mint": mint, "outcome": outcome,
           "final_sol": final_sol, "final_progress": final_progress}
    with open(_path("probe_labels.jsonl", data_dir), "a") as fh:
        fh.write(json.dumps(row) + "\n")


def unlabeled_probe_mints(min_age_hours=24, data_dir=None):
    """Mints with probes older than min_age_hours and no probe label yet."""
    labels = probe_labels(data_dir)
    cutoff = time.time() - min_age_hours * 3600
    created = {}
    for row in read_jsonl("probes.jsonl", data_dir):
        m = row["mint"]
        if m in labels:
            continue
        c = row.get("created_at") or 0
        created[m] = min(c, created.get(m, c))
    return [m for m, c in created.items() if c and c <= cutoff]
