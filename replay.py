"""Replay recorded history through the strategy book.

Usage:
  python replay.py                      # all default strategies over all data
  python replay.py --since 2026-10-25   # only launches created on/after a date
  python replay.py --only post_dump_survivor,ladder_avoid
  python replay.py --list               # strategy names

Events are rebuilt from data/probes.jsonl, data/scans.jsonl, data/labels.jsonl
and data/probe_labels.jsonl, sorted by time, and fed to every strategy and to
the book. Curve prices come from the probes (so a curve position is marked at
2, 10 and 30 minutes and at its day-later state); AMM positions close on the
label at their horizon. That is coarser than live (5-second marks), which is
why replay is for discovery and live paper is for confirmation.
"""

import argparse
import datetime
import json
import os
import sys

from scanner import dataset, strategies
from scanner.book import Book


def load_events(data_dir, since_ts=None):
    events = []
    created = {}
    launches = {}   # mint -> (created_at, symbol, name) for narrative reconstruction
    narr_logged = {}
    probe_rows = []
    for p in dataset.read_jsonl("probes.jsonl", data_dir):
        c = p.get("created_at")
        if since_ts and (not c or c < since_ts):
            continue
        created[p["mint"]] = c
        if p["mint"] not in launches:
            launches[p["mint"]] = (c, p.get("symbol"), p.get("name"))
        if p.get("narr_score") is not None:
            narr_logged[p["mint"]] = {k: p.get(k) for k in ("narr_term", "narr_burst_ratio", "narr_position", "narr_first", "narr_score", "narr_offplatform_terms")}
        probe_rows.append(p)
    # narrative features: use what the watcher logged; rebuild the rest from names, as-of 2 minutes, without look-ahead
    missing = [(m, v[0], v[1], v[2]) for m, v in launches.items() if m not in narr_logged]
    narr = dict(narr_logged)
    if missing:
        from scanner.narrative import score_history
        narr.update(score_history(missing))
    for p in probe_rows:
        curve = None
        if p.get("exists"):
            curve = {"exists": True, "complete": p.get("complete"), "quote": p.get("quote"), "mayhem": p.get("mayhem"),
                     "sol_in_curve": p.get("sol_in_curve"), "progress_pct": p.get("progress_pct"), "creator": p.get("creator")}
        else:
            curve = {"exists": False}
        c = p.get("created_at")
        events.append({"kind": "probe", "t": p.get("probed_at") or (c + 60 * p["t_minutes"]), "mint": p["mint"],
                       "t_minutes": p.get("t_minutes"), "curve": curve, "created_at": c, "symbol": p.get("symbol"),
                       "dev_buy_sol": p.get("dev_buy_sol"), "narr": narr.get(p["mint"])})
    for s in dataset.read_jsonl("scans.jsonl", data_dir):
        if since_ts and created.get(s["mint"]) is not None and created[s["mint"]] < since_ts:
            continue
        if since_ts and s["mint"] not in created and s["scanned_at"] < since_ts:
            continue
        events.append({"kind": "scan", "t": s["scanned_at"], "mint": s["mint"], "reason": s.get("reason") or "",
                       "verdict": s.get("verdict"), "risk": s.get("risk_score"), "features": s.get("features") or {}})
    for l in dataset.read_jsonl("labels.jsonl", data_dir):
        if since_ts and created.get(l["mint"]) is not None and created[l["mint"]] < since_ts:
            continue
        events.append({"kind": "label", "t": l["labeled_at"], "mint": l["mint"], "horizon_days": l.get("horizon_days", 1),
                       "outcome": l.get("outcome"), "price_now": l.get("price_now"), "liquidity_now": l.get("liquidity_now")})
    # probe labels: a day-later curve state for every launch -> a final probe event so curve positions close
    for l in dataset.read_jsonl("probe_labels.jsonl", data_dir):
        m = l["mint"]
        if m not in created or (since_ts and (created[m] or 0) < since_ts):
            continue
        if l["outcome"] == "gone":
            curve = {"exists": False}
        else:
            curve = {"exists": True, "complete": l["outcome"] == "graduated", "quote": "SOL", "mayhem": False,
                     "sol_in_curve": l.get("final_sol"), "progress_pct": l.get("final_progress")}
        events.append({"kind": "probe", "t": l["labeled_at"], "mint": m, "t_minutes": 1440, "curve": curve,
                       "created_at": created[m], "symbol": None})
    events.sort(key=lambda e: (e["t"], 0 if e["kind"] == "scan" else 1))
    return events


def run(data_dir, strats, since_ts=None, stake=0.1, verbose=True):
    events = load_events(data_dir, since_ts)
    book = Book(data_dir=None, stake=stake, persist=False)
    last_t = None
    for ev in events:
        book.on_event(ev)
        for s in strats:
            try:
                s.on_event(ev, book)
            except Exception as e:  # one bad strategy must not stop the replay
                if verbose:
                    print("strategy %s error on %s: %s" % (s.name, ev["kind"], str(e)[:80]), file=sys.stderr)
        last_t = ev["t"]
    if last_t:
        book.expire(last_t + 1)
    return book, len(events)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=dataset.DEFAULT_DIR)
    ap.add_argument("--since", default=None, help="YYYY-MM-DD (UTC) of the earliest launch to include")
    ap.add_argument("--only", default=None, help="comma-separated strategy names")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--json", default=None, help="write per-strategy summaries to this file")
    a = ap.parse_args()
    strats = strategies.build_default()
    if a.list:
        for s in strats:
            print(s.name)
        raise SystemExit(0)
    if a.only:
        keep = set(a.only.split(","))
        strats = [s for s in strats if s.name in keep]
    since_ts = None
    if a.since:
        since_ts = datetime.datetime.strptime(a.since, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc).timestamp()
    book, n = run(a.data_dir, strats, since_ts)
    print("replayed %d events" % n)
    print(book.report())
    if a.json:
        out = {s.name: book.summary(s.name) for s in strats}
        with open(a.json, "w") as fh:
            json.dump(out, fh, indent=1)
        print("wrote", os.path.abspath(a.json))
