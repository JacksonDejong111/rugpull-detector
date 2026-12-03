"""Scheduling logic of the watch loop, with curves and scans injected."""

from scanner import dataset, watch


def make_watcher(tmp_path, **kw):
    cfg = {"rpc_url": "http://unused", "helius_key": None, "solanatracker_key": None,
           "x_bearer": None, "data_dir": str(tmp_path), "social": False, "fast": True}
    scans = []

    def fake_scan(mint, cfg):
        scans.append(mint)
        return {"features": {"mint": mint, "symbol": "T"}, "score": {"risk_score": 10, "verdict": "SPECULATIVE",
                "outcome_probability": 0.01, "outcome_label": "completes the bonding curve", "fired": []}, "sources": {}}

    w = watch.Watcher(cfg, checks=(2, 10, 30), min_sol=3.0, on_scan=fake_scan, **kw)
    return w, scans


def curve(sol, progress, complete=False):
    return {"exists": True, "sol_in_curve": sol, "progress_pct": progress, "complete": complete, "quote": "SOL", "mayhem": False, "creator": "c"}


def test_probe_then_scan_when_criteria_met(tmp_path):
    w, scans = make_watcher(tmp_path)
    t0 = 1_000_000.0
    w.ingest({"txType": "create", "mint": "A", "symbol": "AAA", "solAmount": 0.5, "traderPublicKey": "dev"}, now=t0)
    w.ingest({"txType": "create", "mint": "B", "symbol": "BBB", "solAmount": 0.1}, now=t0)
    assert w.due_candidates(t0 + 60) == []
    w.tick(now=t0 + 121, curves={"A": curve(1.0, 1.5), "B": curve(0.2, 0.3)})
    assert w.scan_queue == [] and w.stats["probes"] == 2
    w.tick(now=t0 + 601, curves={"A": curve(6.0, 9.0), "B": curve(0.2, 0.3)})
    assert [q[1] for q in w.scan_queue] == ["A"]
    w.run_due_scans(now=t0 + 602)
    assert scans == ["A"] and w.scan_queue == []
    # A is not rescanned at the 30-minute check even though it still qualifies
    w.tick(now=t0 + 1801, curves={"A": curve(20.0, 30.0), "B": curve(0.2, 0.3)})
    assert w.scan_queue == [] and "A" not in w.candidates and "B" not in w.candidates
    probes = dataset.read_jsonl("probes.jsonl", str(tmp_path))
    assert len(probes) == 6 and probes[0]["t_minutes"] == 2 and probes[-1]["t_minutes"] == 30
    scans_logged = dataset.read_jsonl("scans.jsonl", str(tmp_path))
    assert [s["mint"] for s in scans_logged] == ["A"]


def test_migration_schedules_post_migration_scan(tmp_path):
    w, scans = make_watcher(tmp_path, post_migration_minutes=20)
    t0 = 2_000_000.0
    w.ingest({"txType": "create", "mint": "G", "symbol": "GGG", "solAmount": 1.0}, now=t0)
    w.tick(now=t0 + 121, curves={"G": curve(40.0, 60.0)})
    assert [q[1] for q in w.scan_queue] == ["G"]
    w.run_due_scans(now=t0 + 122)
    w.ingest({"txType": "migrate", "mint": "G", "pool": "pump-amm"}, now=t0 + 300)
    assert sorted(q[2] for q in w.scan_queue) == ["at-migration", "post-migration"]
    w.run_due_scans(now=t0 + 301)
    assert scans == ["G", "G"]  # the at-migration scan runs now, the post-migration one is not due yet
    w.run_due_scans(now=t0 + 300 + 20 * 60 + 1)
    assert scans == ["G", "G", "G"]
    # a migration for a mint never seen still gets its post-migration scan
    w.ingest({"txType": "migrate", "mint": "Z"}, now=t0 + 400)
    assert w.scan_queue and w.scan_queue[0][1] == "Z"


def test_scan_budget_per_hour(tmp_path):
    w, scans = make_watcher(tmp_path, max_scans_per_hour=1, scan_all=True)
    t0 = 3_000_000.0
    for m in ("P", "Q"):
        w.ingest({"txType": "create", "mint": m}, now=t0)
    w.tick(now=t0 + 121, curves={"P": curve(0.1, 0.1), "Q": curve(0.1, 0.1)})
    w.run_due_scans(now=t0 + 122)
    assert scans == ["P"] and len(w.scan_queue) == 1
    w.run_due_scans(now=t0 + 3800)  # next hour, but Q is now over an hour late: dropped, not run
    assert scans == ["P"] and w.scan_queue == [] and w.stats["dropped"] == 1


def test_vanished_curve_stops_probing(tmp_path):
    w, scans = make_watcher(tmp_path)
    t0 = 4_000_000.0
    w.ingest({"txType": "create", "mint": "V"}, now=t0)
    w.tick(now=t0 + 121, curves={"V": None})
    assert "V" not in w.candidates
    assert dataset.read_jsonl("probes.jsonl", str(tmp_path))[0]["exists"] is False


def test_alert_threshold_and_message(tmp_path):
    from scanner import notify
    w, scans = make_watcher(tmp_path)
    res = {"features": {"mint": "M", "name": "Name", "symbol": "SYM", "market_cap_usd": 12345.0, "holder_count": 80,
                        "curve_progress_pct": 40.0, "age_minutes": 11.0},
           "score": {"risk_score": 30.0, "verdict": "SPECULATIVE", "outcome_probability": 0.2,
                     "outcome_label": "completes the bonding curve",
                     "fired": [{"id": "bundled", "points": 20, "evidence": "bundled supply 12.0%"},
                               {"id": "clean_launch", "points": -5, "evidence": ""}]},
           "model_probability": None, "probe_model_probability": 0.31}
    assert w.should_alert(res)
    res["score"]["risk_score"] = 60
    assert not w.should_alert(res)
    msg = notify.scan_message(res, "check 10m")
    assert "SYM" in msg and "bundled" in msg and "pump.fun/coin/M" in msg and "probe model: 31.0%" in msg
    assert not notify.Telegram(token=None, chat_id=None).enabled


class _Feed:
    """Stand-in for PumpPortalFeed: records subscription changes."""
    def __init__(self):
        self.accounts, self.tokens, self.last_message_at = set(), set(), None

    def set_accounts(self, keys):
        self.accounts = set(keys)

    def subscribe_tokens(self, mints):
        self.tokens.update(mints)

    def unsubscribe_tokens(self, mints):
        self.tokens.difference_update(mints)


class _Tg:
    def __init__(self):
        self.sent = []
        self.enabled = True

    def send(self, msg):
        self.sent.append(msg)


def test_wallet_watch_flow(tmp_path):
    """A seed wallet's buy on a young coin: alert, scan, book position, probe
    feature; a tapped coin records its first buyers; a scan records early
    wallets; outcomes grade them."""
    seed = "SEED" + "x" * 40
    with open(tmp_path / "callers.txt", "w") as fh:
        fh.write("%s ansem\n" % seed)
    cfg = {"rpc_url": "http://unused", "helius_key": None, "solanatracker_key": None, "x_bearer": None,
           "data_dir": str(tmp_path), "social": False, "fast": True, "book": True, "narrative": False}
    scans = []

    def fake_scan(mint, cfg):
        scans.append(mint)
        early = ["EARLY1" + "x" * 38, "EARLY2" + "x" * 38]
        wf = cfg["wallet_features"](early)
        return {"features": {"mint": mint, "symbol": "T", "early_wallets": early, **wf},
                "score": {"risk_score": 10, "verdict": "SPECULATIVE", "outcome_probability": 0.01,
                          "outcome_label": "completes the bonding curve", "fired": []}, "sources": {}}

    tg = _Tg()
    w = watch.Watcher(cfg, checks=(2, 10, 30), min_sol=50.0, on_scan=fake_scan, telegram=tg)
    w.feed = _Feed()
    w.feed.set_accounts(w.wallets.watchlist())
    assert w.feed.accounts == {seed}
    import time
    t0 = time.time() - 7200.0          # real-clock based: the grader's window is measured from now
    w.ingest({"txType": "create", "mint": "C1", "symbol": "ONE", "solAmount": 0.5}, now=t0)
    # the seed buys 40 s after launch
    w.ingest({"txType": "buy", "mint": "C1", "traderPublicKey": seed, "solAmount": "1.2",
              "vSolInBondingCurve": 31.2, "vTokensInBondingCurve": 1.032e9}, now=t0 + 40)
    assert tg.sent and tg.sent[-1].startswith("wallet watch: ansem bought ONE 40 s after launch for 1.20 SOL")
    assert w.candidates["C1"]["watched_buys"][0]["wallet"] == seed
    assert [q for q in w.scan_queue if q[1] == "C1" and q[2] == "wallet-buy"]
    assert ("wallet_follow", "C1") in w.book.open_pos and abs(w.book.open_pos[("wallet_follow", "C1")]["entry"] - 31.2 / 1.032e9) < 1e-15
    # every launch is tapped from creation; its first buyers are buffered, not yet graded
    assert "C1" in w.taps and not w.taps["C1"]["flushed"]
    w.ingest({"txType": "buy", "mint": "C1", "traderPublicKey": "FIRSTB" + "x" * 38, "solAmount": "0.3"}, now=t0 + 50)
    assert len(tg.sent) == 1 and len(w.taps["C1"]["buf"]) == 2 and not any(e["kind"] == "tap" for e in w.wallets.events)
    # a coin that stays empty is dropped at the 2-minute probe, buffer and all
    w.ingest({"txType": "create", "mint": "C2", "symbol": "TWO"}, now=t0)
    w.ingest({"txType": "buy", "mint": "C2", "traderPublicKey": "DUSTER" + "x" * 38, "solAmount": "0.01"}, now=t0 + 10)
    w.tick(now=t0 + 121, curves={"C1": curve(3.0, 4.0), "C2": curve(0.05, 0.1)})
    assert "C1" in w.feed.tokens and "C2" not in w.feed.tokens and "C2" not in w.taps
    # C1 had 3 SOL: its buffered buyers are now graded material, and later buyers are recorded directly
    assert w.taps["C1"]["flushed"]
    w.ingest({"txType": "buy", "mint": "C1", "traderPublicKey": "TAPPED" + "x" * 38, "solAmount": "0.4"}, now=t0 + 130)
    kinds = {(e["wallet"][:6], e["kind"]) for e in w.wallets.events}
    assert ("SEEDxx", "watched") in kinds and ("FIRSTB", "tap") in kinds and ("TAPPED", "tap") in kinds and ("DUSTER", "tap") not in kinds
    probes = [p for p in dataset.read_jsonl("probes.jsonl", str(tmp_path)) if p["mint"] == "C1"]
    assert probes[-1]["watched_buys"] == 1 and probes[-1]["watched_first_age"] == 40.0
    # the scan records the first buyers for grading
    w.run_due_scans(now=t0 + 125)
    assert scans == ["C1"]
    assert {e["wallet"][:6] for e in w.wallets.events if e["kind"] == "early"} == {"EARLY1", "EARLY2"}
    # the tap ends at the 30-minute probe
    w.tick(now=t0 + 601, curves={"C1": curve(4.0, 5.0)})
    w.tick(now=t0 + 1801, curves={"C1": curve(4.0, 5.0)})
    assert "C1" not in w.taps and "C1" not in w.feed.tokens
    # outcomes arrive: the coin graduated with a crowd; everyone early on it gets a hit
    with open(tmp_path / "probe_labels.jsonl", "a") as fh:
        import json
        fh.write(json.dumps({"mint": "C1", "outcome": "graduated", "final_sol": 0.0}) + "\n")
    w.refresh_watchlist()
    assert w.wallets.grades[seed]["hits"] == 1 and w.wallets.grades["TAPPED" + "x" * 38]["hits"] == 1
    assert seed in w.feed.accounts


def test_watched_buy_on_unknown_coin_creates_a_candidate(tmp_path):
    seed = "SEED" + "y" * 40
    with open(tmp_path / "callers.txt", "w") as fh:
        fh.write(seed + "\n")
    cfg = {"rpc_url": "http://unused", "helius_key": None, "solanatracker_key": None, "x_bearer": None,
           "data_dir": str(tmp_path), "social": False, "fast": True, "book": False, "narrative": False}
    w = watch.Watcher(cfg, checks=(2, 10, 30), min_sol=50.0, on_scan=lambda m, c: None, telegram=_Tg())
    w.feed = _Feed()
    w.ingest({"txType": "buy", "mint": "NEW", "traderPublicKey": seed, "solAmount": "2.0",
              "vSolInBondingCurve": 32.0, "vTokensInBondingCurve": 1.0e9}, now=6_000_000.0)
    assert "NEW" in w.candidates and w.candidates["NEW"]["next_check"] == 0
