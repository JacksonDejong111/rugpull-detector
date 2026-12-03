"""How well does the bot understand the market right now?

  python evaluate.py              # full report
  python evaluate.py --days 7     # drift window

Three questions, answered from data already on disk, no RPC:

1. Calibration. When the probe model said "20% chance of bonding", did 20%
   bond? Bucketed reliability for the probe model (every launch) and the
   verdict tiers (every scanned coin).
2. Precision at the top. Of the 10 highest-probability launches each day,
   how many bonded? That is the number a trader lives on; AUC is not.
3. Drift. AUC of the saved models on each of the last N days, so the day the
   market changes shows up as a falling line, not a surprise. The literature's
   pre-registered model went 0.86 -> 0.46 across two consecutive weeks.

The watcher runs this daily after the retrain and sends the summary to
Telegram.
"""

import argparse
import collections
import datetime
import json
import math
import os

from scanner import dataset


def _day(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%m-%d")


def _auc(scores, labels):
    """Rank-based AUC without numpy; ties get half credit."""
    pairs = sorted(zip(scores, labels))
    n = len(pairs)
    if n == 0:
        return None
    pos = sum(labels)
    neg = n - pos
    if pos == 0 or neg == 0:
        return None
    rank_sum = 0.0
    i = 0
    while i < n:
        j = i
        while j + 1 < n and pairs[j + 1][0] == pairs[i][0]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1
        rank_sum += avg_rank * sum(l for _, l in pairs[i:j + 1])
        i = j + 1
    return (rank_sum - pos * (pos + 1) / 2.0) / (pos * neg)


def load_model(data_dir, stage):
    p = os.path.join(data_dir, "model_%s.json" % stage)
    if not os.path.exists(p):
        return None
    with open(p) as fh:
        return json.load(fh)


def probe_rows(data_dir, days):
    """(day, mint, features, graduated) for the 10-minute probe of every
    SOL-quoted launch that was not yet complete and has a label."""
    labels = dataset.probe_labels(data_dir)
    cutoff = datetime.datetime.now(datetime.timezone.utc).timestamp() - days * 86400
    rows = {}
    for p in dataset.read_jsonl("probes.jsonl", data_dir):
        if p.get("t_minutes") != 10 or not p.get("exists") or p.get("complete") or p.get("quote") != "SOL":
            continue
        if p.get("sol_in_curve") is None or p["mint"] not in labels or (p.get("created_at") or 0) < cutoff:
            continue
        lab = labels[p["mint"]]
        if lab["outcome"] not in ("graduated", "not_graduated", "gone"):
            continue
        sol = p["sol_in_curve"]
        feats = {"t_minutes": 10, "sol_in_curve": sol, "progress_pct": p.get("progress_pct"),
                 "dev_buy_sol": p.get("dev_buy_sol"), "log_sol": math.log1p(sol)}
        rows[p["mint"]] = (_day(p["created_at"]), p["mint"], feats, 1 if lab["outcome"] == "graduated" else 0)
    return list(rows.values())


def calibration(pairs, edges=(0, 0.01, 0.03, 0.1, 0.2, 0.4, 0.6, 1.01)):
    out = []
    for lo, hi in zip(edges, edges[1:]):
        xs = [(p, y) for p, y in pairs if lo <= p < hi]
        if not xs:
            continue
        out.append({"bucket": "%.0f-%.0f%%" % (100 * lo, 100 * min(hi, 1)), "n": len(xs),
                    "predicted": sum(p for p, _ in xs) / len(xs), "observed": sum(y for _, y in xs) / len(xs)})
    return out


def evaluate(data_dir, days=7, top_k=10):
    import train
    report = {"days": days}
    lines = []

    # --- probe model: calibration, precision@k per day, AUC per day ---
    model = load_model(data_dir, "probe")
    rows = probe_rows(data_dir, days)
    if model and rows:
        scored = [(day, m, train.predict(model, f), y) for day, m, f, y in rows]
        cal = calibration([(p, y) for _, _, p, y in scored])
        report["probe_calibration"] = cal
        lines.append("probe model calibration (predicted vs observed bond rate, last %d days, n=%d):" % (days, len(scored)))
        for c in cal:
            flag = "" if abs(c["predicted"] - c["observed"]) < max(0.02, 0.3 * c["predicted"]) else "  <- off"
            lines.append("  %-8s n=%6d predicted %5.1f%% observed %5.1f%%%s" % (c["bucket"], c["n"], 100 * c["predicted"], 100 * c["observed"], flag))
        by_day = collections.defaultdict(list)
        for day, m, p, y in scored:
            by_day[day].append((p, y))
        lines.append("per day: top-%d precision | AUC | launches | bond rate" % top_k)
        drift = []
        for day in sorted(by_day):
            xs = by_day[day]
            top = sorted(xs, key=lambda t: -t[0])[:top_k]
            prec = sum(y for _, y in top) / len(top)
            auc = _auc([p for p, _ in xs], [y for _, y in xs])
            rate = sum(y for _, y in xs) / len(xs)
            drift.append({"day": day, "precision_at_k": prec, "auc": auc, "n": len(xs), "bond_rate": rate})
            lines.append("  %s  %4.0f%%  %s  %6d  %.2f%%" % (day, 100 * prec, ("%.3f" % auc) if auc is not None else "  -  ", len(xs), 100 * rate))
        report["probe_drift"] = drift
        aucs = [d["auc"] for d in drift if d["auc"] is not None]
        if len(aucs) >= 4:
            first, last = sum(aucs[:len(aucs) // 2]) / (len(aucs) // 2), sum(aucs[len(aucs) // 2:]) / (len(aucs) - len(aucs) // 2)
            report["probe_auc_first_half"], report["probe_auc_second_half"] = first, last
            if last < first - 0.05:
                lines.append("  DRIFT: probe AUC fell from %.3f to %.3f across the window; retrain and re-check" % (first, last))
    else:
        lines.append("probe model: no model or no labeled probes in the window")

    # --- verdict tiers at migration: observed alive rate, and the model's AUC ---
    labels = dataset.latest_labels(data_dir)
    cutoff = datetime.datetime.now(datetime.timezone.utc).timestamp() - days * 86400
    tiers = collections.defaultdict(lambda: [0, 0])
    pg = load_model(data_dir, "postgrad")
    pg_scores, pg_labels = [], []
    seen = set()
    for s in dataset.read_jsonl("scans.jsonl", data_dir):
        if s.get("reason") != "at-migration" or s["scanned_at"] < cutoff or s["mint"] in seen or s["mint"] not in labels:
            continue
        seen.add(s["mint"])
        y = 1 if labels[s["mint"]]["outcome"] == "alive" else 0
        tiers[s["verdict"]][0] += 1
        tiers[s["verdict"]][1] += y
        if pg:
            pg_scores.append(train.predict(pg, s["features"]))
            pg_labels.append(y)
    if tiers:
        lines.append("verdict at migration -> alive a day later (last %d days):" % days)
        report["verdict_tiers"] = {}
        for v in ("RELATIVELY CLEAN", "SPECULATIVE", "HIGH RISK", "AVOID"):
            n, a = tiers.get(v, (0, 0))
            if n:
                report["verdict_tiers"][v] = {"n": n, "alive": a / n}
                lines.append("  %-16s n=%4d alive %4.0f%%" % (v, n, 100 * a / n))
        auc = _auc(pg_scores, pg_labels) if pg_scores else None
        if auc is not None:
            report["postgrad_auc"] = auc
            lines.append("  post-graduation model AUC on these: %.3f (n=%d)" % (auc, len(pg_scores)))

    # --- what the bot does not know: coverage of the key signals in recent scans ---
    keys = ("bundled_pct", "entity_linked_pct", "direct_buy_share", "creator_token_count", "top10_circ_pct", "early_still_held_pct")
    cov = collections.Counter()
    n_scans = 0
    for s in dataset.read_jsonl("scans.jsonl", data_dir):
        if s["scanned_at"] < cutoff:
            continue
        n_scans += 1
        for k in keys:
            if (s.get("features") or {}).get(k) is not None:
                cov[k] += 1
    if n_scans:
        report["signal_coverage"] = {k: cov[k] / n_scans for k in keys}
        lines.append("signal coverage in the last %d days (%d scans): " % (days, n_scans) + ", ".join("%s %.0f%%" % (k, 100 * cov[k] / n_scans) for k in keys))

    report["text"] = "\n".join(lines)
    return report


def short_summary(report):
    parts = []
    d = report.get("probe_drift") or []
    if d:
        recent = [x for x in d[-3:] if x["auc"] is not None]
        if recent:
            parts.append("probe AUC last days: " + "/".join("%.2f" % x["auc"] for x in recent))
        parts.append("top-10 precision last day: %.0f%%" % (100 * d[-1]["precision_at_k"]))
    if "probe_auc_second_half" in report and report["probe_auc_second_half"] < report["probe_auc_first_half"] - 0.05:
        parts.append("DRIFT WARNING")
    t = report.get("verdict_tiers") or {}
    if "RELATIVELY CLEAN" in t and "AVOID" in t:
        parts.append("clean alive %.0f%% vs avoid %.0f%%" % (100 * t["RELATIVELY CLEAN"]["alive"], 100 * t["AVOID"]["alive"]))
    cal = report.get("probe_calibration") or []
    off = [c for c in cal if abs(c["predicted"] - c["observed"]) >= max(0.02, 0.3 * c["predicted"])]
    if off:
        parts.append("calibration off in %d buckets" % len(off))
    return "eval: " + "; ".join(parts) if parts else "eval: not enough data"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=dataset.DEFAULT_DIR)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--json", default=None)
    a = ap.parse_args()
    r = evaluate(a.data_dir, a.days)
    print(r["text"])
    print()
    print(short_summary(r))
    if a.json:
        with open(a.json, "w") as fh:
            json.dump({k: v for k, v in r.items() if k != "text"}, fh, indent=1)
