"""The crowd snapshot: trades, volume and holders at the 2-minute probe, recorded and never acted on.
Also the feed's handling of PumpPortal refusing trade subscriptions."""

import json
import queue

from scanner import crowd, dataset, watch
from tests.test_watch import curve, make_watcher


def _pair(mint, buys, sells, volume, dex="pumpfun"):
    return {"chainId": "solana", "dexId": dex, "baseToken": {"address": mint}, "txns": {"m5": {"buys": 1, "sells": 1}, "h1": {"buys": buys, "sells": sells}},
            "volume": {"h1": volume}, "priceNative": "0.0000001", "pairCreatedAt": 1_000_000_000}


def _report(n_holders, pcts, curve_addr="CURVE"):
    top = [{"owner": curve_addr, "address": "curve-token-account", "pct": 60.0}]
    top += [{"owner": "w%d" % i, "address": "a%d" % i, "pct": p} for i, p in enumerate(pcts)]
    return {"totalHolders": n_holders, "topHolders": top, "knownAccounts": {}}


def _wire(w, t, pairs=None, reports=None):
    """Fake sources and a clock for the crowd worker; returns the list of calls made."""
    calls = []

    def dex(mints):
        calls.append(("dex", list(mints)))
        if isinstance(pairs, Exception):
            raise pairs
        return pairs or []

    def rc(mint):
        calls.append(("rc", mint))
        r = (reports or {}).get(mint)
        if isinstance(r, Exception):
            raise r
        return r

    w._crowd_dex, w._crowd_rc = dex, rc
    w._crowd_clock = lambda: t[0]
    w._crowd_sleep = lambda s: None
    return calls


def _launch(w, t0, **sol_by_mint):
    for m in sol_by_mint:
        w.ingest({"txType": "create", "mint": m, "symbol": m}, now=t0)
    cv = {m: (curve(s, s / 85.0 * 100.0) if s is not None else curve(0.0, 100.0, complete=True)) for m, s in sol_by_mint.items()}
    for c in cv.values():
        c["bonding_curve"] = "CURVE"
    return cv


def test_a_coin_with_3_sol_at_its_2_minute_probe_gets_one_crowd_row(tmp_path):
    w, _ = make_watcher(tmp_path)
    t0 = 6_000_000.0
    t = [t0 + 122.0]
    calls = _wire(w, t, pairs=[_pair("BIG", 300, 200, 15000.0, dex="pumpswap"), _pair("BIG", 120, 80, 9000.0), _pair("SMALL", 4, 1, 60.0)],
                  reports={"BIG": _report(88, [5.0, 3.0, 2.0])})
    curves = _launch(w, t0, BIG=28.8, SMALL=1.0)
    w.tick(now=t0 + 121, curves=curves)
    assert calls == []                              # the probe loop itself reads nothing: the worker does
    assert w._crowd_run_once() == 1 and calls == [("dex", ["BIG"]), ("rc", "BIG")]
    w._drain_crowd()
    rows = dataset.read_jsonl("crowd.jsonl", str(tmp_path))
    assert len(rows) == 1
    r = rows[0]
    assert (r["mint"], r["t_minutes"], r["sol_in_curve"], r["late_s"]) == ("BIG", 2, 28.8, 1.0)
    assert (r["buys"], r["sells"], r["volume_usd"], r["dex"]) == (120, 80, 9000.0, "ok")      # the curve pair, not the pool
    assert (r["holders"], r["top1_pct"], r["top10_pct"], r["rc"]) == (88, 5.0, 10.0, "ok")     # the curve's own account left out
    assert r["top10_circ_pct"] == 19.03             # 10% of the supply in ten wallets when 52.6% of it has been sold
    assert (r["age_s"], r["read_late_s"], r["holders_late_s"]) == (122.0, 1.0, 1.0)
    # one row a coin: the 10- and 30-minute probes ask for nothing
    w.tick(now=t0 + 601, curves=curves)
    w.tick(now=t0 + 1801, curves=curves)
    assert w._crowd_run_once() == 0
    assert (w.stats["crowd_rows"], w.stats.get("crowd_no_trades", 0), w.stats.get("crowd_no_holders", 0)) == (1, 0, 0)


def test_a_late_probe_or_a_finished_curve_asks_for_no_snapshot(tmp_path):
    w, _ = make_watcher(tmp_path)
    t0 = 6_100_000.0
    calls = _wire(w, [t0])
    w.tick(now=t0 + 121, curves=_launch(w, t0, DONE=None))                # bonded inside two minutes: nothing to decide
    w.tick(now=t0 + 5000 + 121 + 90, curves=_launch(w, t0 + 5000, LATE=30.0))   # read 91 s after its slot: not a decision point
    assert w._crowd_run_once() == 0 and calls == []
    (tmp_path / "off").mkdir()
    off, _ = make_watcher(tmp_path / "off")
    off.crowd_min_sol = None                                              # cfg["crowd"] = False
    off.tick(now=t0 + 121, curves=_launch(off, t0, X=30.0))
    assert off._crowd_run_once() == 0


def test_a_failed_or_late_read_is_recorded_as_blanks_with_the_reason(tmp_path):
    w, _ = make_watcher(tmp_path)
    t0 = 6_200_000.0
    t = [t0 + 122.0]
    calls = _wire(w, t, pairs=[_pair("A", 10, 5, 500.0)],
                  reports={"A": RuntimeError("429 Client Error: Too Many Requests"), "B": _report(40, [9.0]), "C": _report(7, [1.0])})
    w.tick(now=t0 + 121, curves=_launch(w, t0, A=12.0, B=20.0))
    w._crowd_run_once()
    w._drain_crowd()
    a, b = dataset.read_jsonl("crowd.jsonl", str(tmp_path))
    assert (a["buys"], a["holders"]) == (10, None) and a["rc"].startswith("RuntimeError: 429") and a["holders_late_s"] is None
    assert (b["buys"], b["dex"]) == (None, "not listed")                  # DexScreener answered without this coin
    assert (b["holders"], b["rc"]) == (None, "skipped: rugcheck paused")  # after a 429 RugCheck is left alone
    assert [c for c in calls if c[0] == "rc"] == [("rc", "A")]
    # ten minutes on, RugCheck is read again; a coin whose turn comes over 45 s after its probe is not read at all
    t[0] = t0 + 2000 + 122.0
    w.tick(now=t0 + 2000 + 121, curves=_launch(w, t0 + 2000, C=5.0))
    t[0] = t0 + 2000 + 121 + 50
    w._crowd_run_once()
    w._drain_crowd()
    c = dataset.read_jsonl("crowd.jsonl", str(tmp_path))[-1]
    assert (c["dex"], c["rc"], c["buys"], c["holders"]) == ("skipped: late", "skipped: late", None, None)
    assert [x for x in calls if x[1] in ("C", ["C"])] == []
    assert (w.stats["crowd_rows"], w.stats["crowd_no_trades"], w.stats["crowd_no_holders"]) == (3, 2, 3)


def test_the_snapshot_is_a_record_that_nothing_reads(tmp_path):
    """Two watchers see the same launches. One has snapshots that say "crowded", the other
    has the snapshot switched off. Every decision they make is the same."""
    def run(sub, with_crowd):
        (tmp_path / sub).mkdir()
        w, scans = make_watcher(tmp_path / sub, scan_all=True)
        if not with_crowd:
            w.crowd_min_sol = None
        t0 = 6_300_000.0
        t = [t0 + 122.0]
        _wire(w, t, pairs=[_pair("A", 900, 800, 90000.0)], reports={"A": _report(2000, [0.5] * 19)})
        events = []
        # a scan event is stamped with the real clock; everything else in it is compared
        w.feed_book = lambda ev, strategies=True: events.append(json.dumps(
            {k: v for k, v in ev.items() if not (ev["kind"] == "scan" and k == "t")}, sort_keys=True, default=str))
        curves = _launch(w, t0, A=30.0, B=4.0)
        w.tick(now=t0 + 121, curves=curves)
        w._crowd_run_once()
        w._drain_crowd()
        state = json.dumps(w.candidates, sort_keys=True, default=str)
        w.run_due_scans(now=t0 + 125)
        w.tick(now=t0 + 601, curves=curves)
        probes = dataset.read_jsonl("probes.jsonl", str(tmp_path / sub))
        return events, state, scans, sorted(w.scan_queue), probes

    on, off = run("on", True), run("off", False)
    assert on == off
    assert len(dataset.read_jsonl("crowd.jsonl", str(tmp_path / "on"))) == 2
    assert not any(k in p for p in on[4] for k in ("buys", "sells", "volume_usd", "holders"))   # not on the probe rows either


def test_a_full_queue_drops_the_coin_and_counts_it(tmp_path):
    w, _ = make_watcher(tmp_path)
    w._crowd_queue = queue.Queue(maxsize=1)
    t0 = 6_400_000.0
    w.tick(now=t0 + 121, curves=_launch(w, t0, A=10.0, B=10.0))
    assert w._crowd_queue.qsize() == 1 and w.stats["crowd_missed"] == 1


def test_trades_and_holders_from_real_shaped_answers():
    assert crowd.trades([], "M") == crowd.NO_TRADES and crowd.trades(None, "M") == crowd.NO_TRADES
    assert crowd.trades([_pair("OTHER", 5, 5, 10.0), _pair("M", 9, 9, 10.0, dex="pumpswap")], "M") == crowd.NO_TRADES
    got = crowd.trades([_pair("M", 7, 3, 123.4)], "M")
    assert (got["buys"], got["sells"], got["volume_usd"], got["pair_created_at"]) == (7, 3, 123.4, 1_000_000.0)
    assert crowd.holders(None) == crowd.NO_HOLDERS
    rep = {"totalHolders": 12, "knownAccounts": {"POOLOWNER": {"type": "AMM"}},
           "topHolders": [{"owner": "POOLOWNER", "address": "x", "pct": 70.0}, {"owner": "w1", "address": "y", "pct": 6.0}, {"owner": "w2", "address": "z", "pct": 4.0}]}
    h = crowd.holders(rep, curve_addr=None, sol_in_curve=None)            # the curve is known by its type even without its address
    assert (h["holders"], h["top1_pct"], h["top10_pct"], h["top10_circ_pct"]) == (12, 6.0, 10.0, None)
    assert abs(crowd.sold_pct(85.0) - 79.31) < 0.01 and crowd.sold_pct(0) is None
    assert crowd.holders({"totalHolders": 3}, "C", 10.0)["top10_pct"] is None   # no holder list: the shares stay unknown


class _Ws:
    def __init__(self):
        self.sent = []

    def send(self, msg):
        self.sent.append(json.loads(msg)["method"])


def test_the_feed_stops_asking_for_trades_once_pumpportal_refuses(tmp_path):
    feed = watch.PumpPortalFeed(queue.Queue())
    ws = _Ws()
    feed.set_accounts({"WALLET"})
    feed.subscribe_tokens(["M1"])
    feed._apply_cmds(ws)
    assert ws.sent == ["subscribeAccountTrade", "subscribeTokenTrade"] and feed.tokens == {"M1"}
    feed._on_reply({"message": "Successfully subscribed to token creation events."})
    assert not feed.trades_refused
    feed._on_reply({"message": "'subscribeTokenTrade' and 'subscribeAccountTrade' methods are only available when connecting with an API key funded with at least 0.02 SOL."})
    assert feed.trades_refused and feed.tokens == set() and feed.accounts == set()   # nothing to re-send on a reconnect
    feed.subscribe_tokens(["M2"])
    feed.unsubscribe_tokens(["M1"])
    feed.set_accounts({"WALLET", "OTHER"})
    feed._apply_cmds(ws)
    assert len(ws.sent) == 2 and feed.cmds.empty()
    # and the watcher opens no tap on a socket that sends no trades
    w, _ = make_watcher(tmp_path)
    w.feed = feed
    w.ingest({"txType": "create", "mint": "NEW", "symbol": "NEW"}, now=6_500_000.0)
    assert w.taps == {} and w._tap_sub == []
