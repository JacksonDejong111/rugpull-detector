"""Wallet grader: shrinkage, decay, watchlist, seeds, serial losers, live alerts, persistence."""
import json
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from scanner.wallets import WalletBook, Outcomes

W = lambda i: "W%03d" % i + "x" * 40   # wallet-length strings


def test_shrinkage_beats_small_samples():
    b = WalletBook(data_dir=None, min_n=5, log=lambda *a: None)
    t0 = 1_000_000.0
    # lucky: 3 for 3; steady: 30 for 100; crew: 0 for 40
    for i in range(3):
        b.record(W(1), "L%d" % i, t0 + i)
    for i in range(100):
        b.record(W(2), "S%d" % i, t0 + i)
    for i in range(40):
        b.record(W(3), "C%d" % i, t0 + i)
    out = {}
    out.update({"L%d" % i: "hit" for i in range(3)})
    out.update({"S%d" % i: ("hit" if i < 30 else "rug") for i in range(100)})
    out.update({"C%d" % i: "rug" for i in range(40)})
    g = b.regrade(now=t0 + 1000, outcome_fn=out.get)
    assert g[W(2)]["grade"] > g[W(1)]["grade"] > g[W(3)]["grade"]
    assert b.prior_mean == 0.05                             # the market rate replaces the default only after 200 graded buys
    assert W(3) in b.serial_losers() and W(2) not in b.serial_losers()
    assert b.watchlist() == [W(2)]                         # lucky has n < min_n, crew is a loser


def test_prior_updates_from_market_and_decay_drops_stale_wallets():
    b = WalletBook(data_dir=None, min_n=5, window_days=30, log=lambda *a: None)
    t0 = 2_000_000.0
    for i in range(250):
        b.record(W(10 + i % 25), "M%d" % i, t0 + i)
    out = {"M%d" % i: ("hit" if i % 10 == 0 else "rug") for i in range(250)}
    b.regrade(now=t0 + 10, outcome_fn=out.get)
    assert abs(b.prior_mean - 0.1) < 1e-9                   # 25 of 250
    # 31 days later nothing in the window: grades empty, prior kept
    g = b.regrade(now=t0 + 31 * 86400, outcome_fn=out.get)
    assert g == {} and abs(b.prior_mean - 0.1) < 1e-9


def test_seeds_are_watched_but_alerts_need_a_grade(tmp_path):
    with open(tmp_path / "callers.txt", "w") as fh:
        fh.write("# seeds\n%s ansem\n%s\n" % (W(50), W(51)))
    b = WalletBook(data_dir=str(tmp_path), min_n=5, log=lambda *a: None)
    assert b.seeds == {W(50): "ansem", W(51): ""}
    b.regrade(now=1.0, outcome_fn=lambda m: None)
    assert set(b.watchlist()) == {W(50), W(51)}            # subscribed on faith
    assert b.alertable(W(50))                               # no record yet: a seed alerts
    # a seed that proves bad stops alerting and leaves the list
    for i in range(12):
        b.record(W(50), "R%d" % i, 10.0 + i)
    b.regrade(now=100.0, outcome_fn=lambda m: "rug")
    assert not b.alertable(W(50)) and W(50) not in b.watchlist() and W(51) in b.watchlist()


def test_live_trade_alert_and_rate_limits():
    b = WalletBook(data_dir=None, min_n=5, log=lambda *a: None)
    b.seeds = {W(60): "caller"}
    b.regrade(now=1.0, outcome_fn=lambda m: None)
    msg = {"txType": "buy", "traderPublicKey": W(60), "mint": "NEWMINT", "solAmount": "1.5",
           "vSolInBondingCurve": 31.5, "vTokensInBondingCurve": 1.0e9}
    a = b.on_trade(msg, created_at=1000.0, now=1045.0)
    assert a and a["age"] == 45.0 and a["sol"] == 1.5 and abs(a["price"] - 31.5e-9) < 1e-15
    assert "caller" in b.alert_text(a, "NEW") and "45 s" in b.alert_text(a, "NEW")
    assert b.on_trade(msg, created_at=1000.0, now=1046.0) is None          # once per coin
    assert b.on_trade(dict(msg, txType="sell", mint="X2"), created_at=1000.0, now=1047.0) is None
    assert b.on_trade(dict(msg, mint="OLD"), created_at=1.0, now=2000.0) is None   # too old (max_age)
    for i in range(5):
        r = b.on_trade(dict(msg, mint="M%d" % i), created_at=3000.0, now=3010.0 + i)
        assert (r is not None) == (i < 2)                                     # 3 per wallet per hour incl. the first
    assert len([e for e in b.events if e["kind"] == "watched"]) == 7          # every distinct buy is recorded regardless of alerting


def test_features_for_early_buyers():
    b = WalletBook(data_dir=None, min_n=5, log=lambda *a: None)
    for i in range(20):
        b.record(W(70), "G%d" % i, 1.0 + i)
        b.record(W(71), "B%d" % i, 1.0 + i)
    out = {}
    out.update({"G%d" % i: ("hit" if i < 8 else "flat") for i in range(20)})
    out.update({"B%d" % i: "rug" for i in range(20)})
    b.regrade(now=100.0, outcome_fn=out.get)
    f = b.features_for([W(70), W(71), W(99)])
    assert f["early_wallet_graded_n"] == 2 and f["early_serial_losers"] == 1 and f["early_watched_wallets"] == 1
    assert f["early_wallet_grade_max"] == b.grades[W(70)]["grade"]
    assert b.features_for([]) == {"early_wallet_grade_max": None, "early_wallet_graded_n": 0, "early_serial_losers": 0, "early_watched_wallets": 0}


def test_outcomes_reader_is_incremental_and_skips_self_bonds(tmp_path):
    d = str(tmp_path)
    with open(tmp_path / "probes.jsonl", "w") as fh:
        fh.write(json.dumps({"mint": "SELF", "t_minutes": 2.0, "complete": True}) + "\n")
        fh.write(json.dumps({"mint": "CROWD", "t_minutes": 2.0, "complete": False}) + "\n")
    with open(tmp_path / "probe_labels.jsonl", "w") as fh:
        fh.write(json.dumps({"mint": "SELF", "outcome": "graduated"}) + "\n")
        fh.write(json.dumps({"mint": "CROWD", "outcome": "graduated"}) + "\n")
        fh.write(json.dumps({"mint": "DUD", "outcome": "not_graduated", "final_sol": 0.01}) + "\n")
        fh.write(json.dumps({"mint": "HALF", "outcome": "not_graduated", "final_sol": 12.0}) + "\n")
    o = Outcomes(d)
    o.refresh()
    assert o.get("SELF") == "flat" and o.get("CROWD") == "hit" and o.get("DUD") == "rug" and o.get("HALF") == "flat"
    off = dict(o.offsets)
    with open(tmp_path / "labels.jsonl", "w") as fh:
        fh.write(json.dumps({"mint": "HALF", "outcome": "alive", "horizon_days": 1}) + "\n")
        fh.write(json.dumps({"mint": "CROWD", "outcome": "rugged", "horizon_days": 7}) + "\n")   # 7-day labels are ignored here
        fh.write('{"partial": ')                                                                  # unfinished write
    o.refresh()
    assert o.get("HALF") == "hit" and o.get("CROWD") == "hit"
    assert o.offsets["probes.jsonl"] == off["probes.jsonl"] and o.offsets["labels.jsonl"] > 0
    # persistence round trip
    o2 = Outcomes(d)
    o2.load(o.state())
    assert o2.get("HALF") == "hit" and o2.offsets == o.offsets


def test_persistence_round_trip(tmp_path):
    d = str(tmp_path)
    b = WalletBook(data_dir=d, min_n=2, log=lambda *a: None)
    for i in range(4):
        b.record(W(80), "P%d" % i, 10.0 + i)
    b.regrade(now=100.0, outcome_fn=lambda m: "hit")
    assert b.grades[W(80)]["n"] == 4
    b2 = WalletBook(data_dir=d, min_n=2, log=lambda *a: None)
    assert len(b2.events) == 4 and b2.grades[W(80)]["hits"] == 4 and b2.outcome["P0"] == "hit"
    assert b2.watchlist() == [W(80)]


def test_bots_are_recorded_but_never_alerted():
    b = WalletBook(data_dir=None, min_n=5, log=lambda *a: None)
    bot, human = W(90), W(91)
    b.seeds = {bot: "sniperbot", human: "caller"}
    b.regrade(now=1.0, outcome_fn=lambda m: None)
    t0 = 7_000_000.0
    msg = {"txType": "buy", "traderPublicKey": bot, "solAmount": "0.5", "vSolInBondingCurve": 30.5, "vTokensInBondingCurve": 1.0e9}
    alerts = [b.on_trade(dict(msg, mint="B%d" % i), created_at=t0, now=t0 + 10 + i) for i in range(8)]
    # the first few buys alert (cap of 3 per hour), then the sixth buy in the hour marks it a bot
    assert sum(1 for a in alerts if a) == 3 and b.is_bot(bot, t0 + 20)
    assert b.on_trade(dict(msg, mint="B9"), created_at=t0 + 3700, now=t0 + 3710) is None   # still a bot: 24h total
    assert len([e for e in b.events if e["wallet"] == bot]) == 9                             # every buy recorded for grading
    assert not b.is_bot(human, t0) and b.alertable(human, t0)
    assert "1 silenced as bots" in b.summary(now=t0 + 3710)
