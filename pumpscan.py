"""pumpscan: scan a pump.fun token by mint address and score it.

Usage:
  python pumpscan.py scan <mint> [--json] [--no-log] [--no-social] [--fast]
  python pumpscan.py watch [--at 2,10,30] [--min-sol 3] [--all] [--max-scans-per-hour 60] [--poll] [--paper ...]
  python pumpscan.py paper-report
  python pumpscan.py book                 # live multi-strategy results
  python replay.py                        # same strategies over recorded history
  python evaluate.py                      # calibration, precision at top-10, drift
  python pumpscan.py label <mint> <graduated|alive|faded|rugged|dead> [note]
  python pumpscan.py autolabel [--min-age-hours 24]
  python pumpscan.py rules

Environment (all optional, free sources work without any key):
  SOLANA_RPC_URL          default https://api.mainnet-beta.solana.com
  HELIUS_API_KEY          enables holder count, first-buyer and creator history scans
  SOLANATRACKER_API_KEY   enables bundle/sniper/insider data from Solana Tracker
  X_BEARER_TOKEN          enables X account checks on the linked handle
  TELEGRAM_BOT_TOKEN      with TELEGRAM_CHAT_ID: watch mode sends alerts and a daily summary
  TELEGRAM_CHAT_ID
  PAPER_EXIT_RPC_URL      RPC for the paper trader's 5-second position checks (default: public mainnet)
  PAPER_ENTRY_RPC_URL     RPC for the paper trader's entry reads (default: same as scans)
  PUMPSCAN_DATA_DIR       where scans.jsonl / labels.jsonl / models live (default ./data)
"""

import argparse
import json
import os
import time

from scanner import dataset, features, report, scoring, sources, watch


def load_model(stage, data_dir):
    p = os.path.join(data_dir, "model_%s.json" % stage)
    if not os.path.exists(p):
        return None
    with open(p) as fh:
        return json.load(fh)


def run_scan(mint, cfg):
    raw, status = sources.collect(mint, cfg)
    feats = features.build(mint, raw)
    sc = scoring.score(feats)
    result = {"features": feats, "score": sc, "sources": status, "model_probability": None}

    result["probe_model_probability"] = None
    try:
        from train import predict, probe_features_from_scan
        stage = "postgrad" if feats.get("bonding_complete") else "pregrad"
        model = load_model(stage, cfg["data_dir"])
        if model:
            result["model_probability"] = round(predict(model, feats), 4)
        if not feats.get("bonding_complete") and feats.get("sol_in_curve") is not None:
            pm = load_model("probe", cfg["data_dir"])
            if pm:
                result["probe_model_probability"] = round(predict(pm, probe_features_from_scan(feats)), 4)
    except Exception:
        pass
    return result


def make_cfg(args):
    return {
        "max_scans_per_day": getattr(args, "max_scans_per_day", 0),
        "rpc_url": os.environ.get("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com"),
        "helius_key": os.environ.get("HELIUS_API_KEY"),
        "solanatracker_key": os.environ.get("SOLANATRACKER_API_KEY"),
        "x_bearer": os.environ.get("X_BEARER_TOKEN"),
        "data_dir": os.environ.get("PUMPSCAN_DATA_DIR", "data"),
        "social": not getattr(args, "no_social", False),
        "fast": getattr(args, "fast", False),
    }


def cmd_scan(args):
    cfg = make_cfg(args)
    result = run_scan(args.mint, cfg)
    if not args.no_log:
        dataset.log_scan(result, cfg["data_dir"])
    if args.json:
        print(json.dumps(result, indent=1, default=str))
    else:
        print(report.render(result))


def cmd_label(args):
    dataset.add_label(args.mint, args.outcome, args.note or "")
    print("labeled %s as %s" % (args.mint, args.outcome))


def cmd_autolabel(args):
    cfg = make_cfg(args)
    cfg.update(social=False, fast=True)
    pending = dataset.unlabeled_scans(args.min_age_hours, cfg["data_dir"])
    print("%d full scans to judge" % len(pending))
    for scan in pending:
        raw, _ = sources.collect(scan["mint"], cfg)
        now = features.build(scan["mint"], raw)
        outcome = dataset.judge_outcome(scan, now)
        if outcome:
            dataset.add_label(scan["mint"], outcome, "autolabel", cfg["data_dir"],
                              price_now=now.get("price_usd"), liquidity_now=now.get("liquidity_usd"))
            print("%s -> %s" % (scan["mint"], outcome))
        else:
            print("%s -> undecided, will retry later" % scan["mint"])
    probes = dataset.unlabeled_probe_mints(args.min_age_hours, cfg["data_dir"])
    if probes:
        w = watch.Watcher(cfg)
        n = watch.autolabel_probes(w.rpc, cfg["data_dir"], args.min_age_hours)
        print("%d probed launches labeled" % n)


def cmd_watch(args):
    cfg = make_cfg(args)
    checks = [float(x) for x in args.at.split(",") if x.strip()]
    from scanner import chain
    # One shared RPC client for scanner work (probes, scans, autolabel) with a
    # hard daily call budget so a research burst can never exhaust the plan.
    main_url = cfg["rpc_url"]
    if cfg.get("helius_key") and "mainnet-beta.solana.com" in main_url:
        main_url = "https://mainnet.helius-rpc.com/?api-key=" + cfg["helius_key"]
    public = "mainnet-beta.solana.com" in main_url
    # Part of the budget is kept for the curve probes (about 2,900 calls a day at a 30 s tick):
    # the reserve is a full day's worth, and the share of it for the hours already past is
    # released to scans and labeling. The counter is kept in the data directory so a restart
    # does not hand out a new budget.
    cfg["rpc"] = chain.Rpc(main_url, min_interval=0.3 if public else 0.12, daily_budget=args.rpc_daily_calls,
                           reserve=args.rpc_probe_reserve, state_path=os.path.join(cfg["data_dir"], "rpc_state.json"))
    cfg["early_max_txs"] = args.early_max_txs
    cfg["book"] = not args.no_book
    cfg["narrative"] = not getattr(args, "no_narrative", False)
    cfg["trend_feeds"] = not getattr(args, "no_trend_feeds", False)
    cfg["wallets"] = not getattr(args, "no_wallets", False)
    cfg["wallet_top_k"] = getattr(args, "wallet_top_k", 30)
    cfg["tap_min_sol"] = getattr(args, "tap_min_sol", 2.0)
    cfg["skip_creator_age"] = args.early_max_txs <= 10
    paper = None
    if args.paper:
        from scanner.notify import Telegram
        from scanner.paper import PaperTrader
        exit_url = os.environ.get("PAPER_EXIT_RPC_URL", "https://api.mainnet-beta.solana.com")
        exit_rpc = chain.Rpc(exit_url, min_interval=0.3 if "mainnet-beta.solana.com" in exit_url else 0.15)
        entry_url = os.environ.get("PAPER_ENTRY_RPC_URL") or main_url
        # the paper trader's own small budget on the main key (about 4 calls per entry)
        entry_rpc = chain.Rpc(entry_url, min_interval=0.3 if "mainnet-beta.solana.com" in entry_url else 0.12, daily_budget=2000)
        paper = PaperTrader(
            cfg["data_dir"], stake_sol=args.paper_stake, min_sol=args.paper_min_sol,
            max_top10_circ=args.paper_max_top10, min_buy_sell=args.paper_min_buy_sell,
            entry_minutes=float(args.paper_at.split(",")[0]), stop_loss=args.paper_stop,
            grad_exit_discount=args.paper_grad_exit, max_hold_minutes=args.paper_max_hold,
            max_open=args.paper_max_open, max_daily_sol=args.paper_daily_sol, telegram=Telegram(),
            watch_min_sol=args.paper_watch_min_sol, exit_tick=args.paper_exit_tick,
            exit_rpc=exit_rpc, entry_rpc=entry_rpc, mode=args.paper_mode,
        )
    w = watch.Watcher(
        cfg, checks=checks, min_sol=args.min_sol, min_progress=args.min_progress,
        max_dev_buy_sol=args.max_dev_buy_sol, scan_all=args.all, max_scans_per_hour=args.max_scans_per_hour,
        tick=args.tick, poll=args.poll, on_scan=run_scan,
        notify_max_risk=args.notify_max_risk, notify_min_prob=args.notify_min_prob,
        notify_graduations=not args.no_graduation_alerts, retrain_hours=args.retrain_hours, paper=paper,
    )
    w.run()


def cmd_book(args):
    from scanner.book import Book
    b = Book(data_dir=os.environ.get("PUMPSCAN_DATA_DIR", "data"), persist=True)
    print(b.report())
    if not b.closed:
        print("no closed trades yet; %d open" % len(b.open_pos))


def cmd_wallets(args):
    """Grades of the wallets the watcher has seen early on coins."""
    from scanner.wallets import WalletBook
    b = WalletBook(os.environ.get("PUMPSCAN_DATA_DIR", "data"), log=print)
    if args.regrade:
        b.regrade()
    print(b.summary())
    losers = b.serial_losers()
    rows = sorted(((w, g) for w, g in b.grades.items() if g["n"] >= args.min_n), key=lambda wg: (-wg[1]["grade"], -wg[1]["n"]))
    print("\n%-46s %6s %5s %5s %5s  %s" % ("wallet", "grade", "n", "hits", "rugs", "note"))
    for w, g in rows[: args.top]:
        note = ("seed %s" % g["handle"]).strip() if g["seed"] else ""
        if w in losers:
            note = (note + " serial loser").strip()
        print("%-46s %6.3f %5d %5d %5d  %s" % (w, g["grade"], g["n"], g["hits"], g["rugs"], note))
    print("\nwatching now: %d wallets; serial losers (crews): %d" % (len(b.watchlist()), len(losers)))


def cmd_seeds(args):
    """First buyers of the given coins, straight from the chain: wallets that
    appear early on more than one of them are seed candidates for callers.txt."""
    from scanner import chain
    cfg = make_cfg(args)
    rpc_url = cfg["rpc_url"]
    if cfg.get("helius_key") and "mainnet-beta.solana.com" in rpc_url:
        rpc_url = "https://mainnet.helius-rpc.com/?api-key=" + cfg["helius_key"]
    rpc = chain.Rpc(rpc_url, min_interval=0.3 if "mainnet-beta.solana.com" in rpc_url else 0.12)
    seen = {}
    for mint in args.mints:
        curve = chain.get_bonding_curve(rpc, mint)
        if not curve or not curve.get("bonding_curve"):
            print("%s: no bonding curve" % mint)
            continue
        early = chain.early_trades(rpc, mint, curve["bonding_curve"], curve.get("creator"), None, chain.TOTAL_SUPPLY,
                                   max_pages=args.pages, sniper_slots=args.slots, max_txs=args.txs)
        if not early:
            print("%s: history too long for %d pages; raise --pages" % (mint, args.pages))
            continue
        ws = early.get("early_wallets") or []
        print("%s: %d early wallets in the first %d slots (%d txs read), bundled %.1f%%" % (mint, len(ws), args.slots, args.txs, early.get("bundled_pct") or 0))
        for w in ws:
            seen.setdefault(w, set()).add(mint)
    multi = sorted(((w, ms) for w, ms in seen.items() if len(ms) >= 2), key=lambda x: -len(x[1]))
    print("\nwallets early on 2+ of these coins (seed candidates):")
    for w, ms in multi:
        print("  %s  %d coins" % (w, len(ms)))
    if not multi:
        print("  none; every early wallet was unique to its coin")


def cmd_paper_report(args):
    from scanner.paper import PaperTrader
    p = PaperTrader(os.environ.get("PUMPSCAN_DATA_DIR", "data"))
    print(p.summary())
    if not p.closed:
        return
    import statistics
    narr, late = p.test_rows()
    for t in late:
        print("  not counted: %-10s entered %4.0f min after creation, exit %s, ret %+.3f" % (
            t.get("symbol") or t["mint"][:8], p.entry_age(t) / 60.0, t["exit"], t["ret"]))
    if narr:
        print("narrative test entries (%d): bonds %d, EV %+.3f; by story source:" % (
            len(narr), sum(1 for t in narr if t["exit"] == "graduated"), statistics.mean(t["ret"] for t in narr)))
        by_src = {}
        for t in narr:
            for src in (t.get("narr_sources") or ["?"]):
                by_src.setdefault(src, []).append(t)
        for src, ts in sorted(by_src.items(), key=lambda kv: -len(kv[1])):
            print("  %-14s n=%3d bonds %2d EV %+.3f" % (src, len(ts), sum(1 for t in ts if t["exit"] == "graduated"), statistics.mean(t["ret"] for t in ts)))
    rets = [t["ret"] for t in p.closed]
    print("trades %d | mean %+.1f%% | median %+.1f%% | best %+.0f%% | worst %+.0f%%" % (
        len(rets), 100 * statistics.mean(rets), 100 * statistics.median(rets), 100 * max(rets), 100 * min(rets)))
    print("by exit:")
    for how in ("graduated", "stop", "timeout", "gone"):
        xs = [t["ret"] for t in p.closed if t["exit"] == how]
        if xs:
            print("  %-10s n=%3d mean %+.1f%% median %+.1f%%" % (how, len(xs), 100 * statistics.mean(xs), 100 * statistics.median(xs)))
    print("by SOL raised at entry:")
    for lo, hi in ((0, 30), (30, 40), (40, 55), (55, 70), (70, 999)):
        xs = [t["ret"] for t in p.closed if lo <= (t.get("entry_sol_in_curve") or 0) < hi]
        if xs:
            print("  %3d-%-3d n=%3d hit %3.0f%% mean %+.1f%%" % (lo, hi, len(xs), 100 * sum(1 for x in xs if x > 0) / len(xs), 100 * statistics.mean(xs)))
    mg = [t for t in p.closed if t.get("max_gain") is not None]
    if mg:
        print("exit analysis (peak price seen while open, from 5-second reads):")
        for lo, hi in ((0, 0.1), (0.1, 0.3), (0.3, 0.6), (0.6, 1.0), (1.0, 99)):
            xs = [t for t in mg if lo <= t["max_gain"] < hi]
            if xs:
                print("  peaked %+4.0f%% to %+4.0f%%: n=%3d, realised mean %+.1f%%" % (100 * lo, 100 * hi, len(xs), 100 * statistics.mean(t["ret"] for t in xs)))
        # what a take-profit at X would have returned, assuming it fills at X when the peak crossed it
        print("  take-profit sweep (sell when up X, else as happened):")
        for tp in (0.3, 0.5, 0.8, 1.0, 1.5):
            rets = [(tp * (1 - 0.0125 - 0.01) - 0.02) if t["max_gain"] >= tp else t["ret"] for t in mg]
            print("    +%3.0f%%: EV/SOL %+.3f hit %3.0f%%" % (100 * tp, statistics.mean(rets), 100 * sum(1 for r in rets if r > 0) / len(rets)))
    print("last 10:")
    for t in p.closed[-10:]:
        print("  %s %-10s %-9s %+6.1f%% %4.0f min  %.1f SOL raised" % (time.strftime("%m-%d %H:%M", time.gmtime(t["closed_at"])), (t.get("symbol") or "")[:10], t["exit"], 100 * t["ret"], t["hold_minutes"], t.get("entry_sol_in_curve") or 0))


def cmd_rules(args):
    for r in scoring.RULES:
        print("%-26s %-10s %+4d  lr=%-4s %s" % (r["id"], r["group"], r["points"], r["lr"], r["why"]))


def main(argv=None):
    ap = argparse.ArgumentParser(description="pump.fun token risk scanner")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="scan one mint")
    s.add_argument("mint")
    s.add_argument("--json", action="store_true", help="print full JSON instead of the text report")
    s.add_argument("--no-log", action="store_true", help="do not append this scan to data/scans.jsonl")
    s.add_argument("--no-social", action="store_true", help="skip website/X/Telegram lookups")
    s.add_argument("--fast", action="store_true", help="skip slow chain scans (first buyers, creator history)")
    s.set_defaults(fn=cmd_scan)

    l = sub.add_parser("label", help="record an outcome for a scanned mint")
    l.add_argument("mint")
    l.add_argument("outcome", choices=["graduated", "alive", "faded", "rugged", "dead"])
    l.add_argument("note", nargs="?")
    l.set_defaults(fn=cmd_label)

    w = sub.add_parser("watch", help="discover new launches continuously, probe, scan the ones that qualify, label later")
    w.add_argument("--at", default="2,10,30", help="minutes after creation to probe each launch (default 2,10,30)")
    w.add_argument("--min-sol", type=float, default=3.0, help="full-scan a launch once it has at least this much SOL in its curve at a check")
    w.add_argument("--min-progress", type=float, default=None, help="or at least this curve progress percent")
    w.add_argument("--max-dev-buy-sol", type=float, default=None, help="skip launches whose dev buy was larger than this (SOL)")
    w.add_argument("--all", action="store_true", help="full-scan every launch at its first check (heavy)")
    w.add_argument("--max-scans-per-hour", type=int, default=60)
    w.add_argument("--tick", type=int, default=30, help="seconds between probe rounds")
    w.add_argument("--poll", action="store_true", help="use RugCheck polling instead of the PumpPortal websocket")
    w.add_argument("--no-social", action="store_true")
    w.add_argument("--fast", action="store_true", help="full scans skip the chain walk")
    w.add_argument("--notify-max-risk", type=float, default=45, help="Telegram alert only when risk score is at or below this (default 45)")
    w.add_argument("--notify-min-prob", type=float, default=0.05, help="and outcome probability is at least this (0-1, default 0.05)")
    w.add_argument("--no-graduation-alerts", action="store_true")
    w.add_argument("--retrain-hours", type=float, default=24, help="refit models this often if scikit-learn is installed (0 = never)")
    w.add_argument("--paper", action="store_true", help="paper-trade the entry rule on live scans (no wallet)")
    w.add_argument("--paper-stake", type=float, default=0.1, help="SOL per paper trade")
    w.add_argument("--paper-at", default="10", help="which check(s) may enter, minutes (default 10)")
    w.add_argument("--paper-min-sol", type=float, default=30.0)
    w.add_argument("--paper-max-top10", type=float, default=60.0, help="skip if top 10 wallets hold >= this %% of the float")
    w.add_argument("--paper-min-buy-sell", type=float, default=1.2)
    w.add_argument("--paper-mode", choices=("narrative", "curve"), default="narrative", help="narrative: enter at 2 min on a live off-platform story (the pre-registered test); curve: the retired 10-minute momentum rule")
    w.add_argument("--paper-stop", type=float, default=0.30)
    w.add_argument("--paper-grad-exit", type=float, default=0.9, help="fraction of graduation price realised on a graduation exit")
    w.add_argument("--paper-max-hold", type=float, default=120, help="minutes before a timeout exit")
    w.add_argument("--paper-max-open", type=int, default=5)
    w.add_argument("--paper-daily-sol", type=float, default=3.0)
    w.add_argument("--paper-watch-min-sol", type=float, default=10.0, help="2-minute probes with at least this much SOL become paper candidates")
    w.add_argument("--paper-exit-tick", type=float, default=5.0, help="seconds between stop/graduation checks on open positions")
    w.add_argument("--no-book", action="store_true", help="disable the multi-strategy paper book")
    w.add_argument("--no-narrative", action="store_true", help="disable the narrative detector (name bursts, firsts, off-platform trends)")
    w.add_argument("--no-trend-feeds", action="store_true", help="keep on-platform bursts but do not poll Google Trends / CoinGecko / Reddit / HN")
    w.add_argument("--no-wallets", action="store_true", help="disable the wallet watch and grader")
    w.add_argument("--wallet-top-k", type=int, default=30, help="how many top-graded wallets to follow on the live feed (plus seeds)")
    w.add_argument("--tap-min-sol", type=float, default=2.0, help="record the first buyers of coins with at least this much SOL at the 2-minute probe")
    w.add_argument("--max-scans-per-day", type=int, default=0, help="hard daily cap on full scans (0 = none); protects a free RPC tier")
    w.add_argument("--rpc-daily-calls", type=int, default=0, help="hard daily cap on RPC calls from probes+scans+labeling (0 = none)")
    w.add_argument("--rpc-probe-reserve", type=int, default=3500, help="calls of the daily cap kept for a full UTC day of curve probes, so scans and labeling cannot starve them; the share for the hours already past is released as the day runs out (at most half the cap)")
    w.add_argument("--early-max-txs", type=int, default=40, help="transactions read per scan for bundle/sniper detection; 10 = cheap, 0 = skip")
    w.set_defaults(fn=cmd_watch)

    pr = sub.add_parser("paper-report", help="summarise paper trades so far")
    pr.set_defaults(fn=cmd_paper_report)

    br = sub.add_parser("book", help="per-strategy results of the live paper book")
    br.set_defaults(fn=cmd_book)

    wl = sub.add_parser("wallets", help="grades of wallets seen early on coins; who is being followed")
    wl.add_argument("--top", type=int, default=25)
    wl.add_argument("--min-n", type=int, default=3, help="show wallets with at least this many graded buys")
    wl.add_argument("--regrade", action="store_true", help="recompute grades from the outcome files first")
    wl.set_defaults(fn=cmd_wallets)

    sd = sub.add_parser("seeds", help="first buyers of given coins (needs RPC); wallets early on several are seed candidates")
    sd.add_argument("mints", nargs="+")
    sd.add_argument("--slots", type=int, default=150, help="how many slots after creation count as early (150 = about a minute)")
    sd.add_argument("--txs", type=int, default=60, help="transactions to read per coin")
    sd.add_argument("--pages", type=int, default=30, help="signature pages to walk back to creation (1000 each)")
    sd.set_defaults(fn=cmd_seeds)

    a = sub.add_parser("autolabel", help="re-check old scans and probed launches and label outcomes automatically")
    a.add_argument("--min-age-hours", type=float, default=24)
    a.set_defaults(fn=cmd_autolabel)

    r = sub.add_parser("rules", help="list scoring rules and weights")
    r.set_defaults(fn=cmd_rules)

    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
