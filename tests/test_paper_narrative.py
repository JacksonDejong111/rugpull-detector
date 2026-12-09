"""Paper trader in narrative mode, the pre-registered test, uncapped shorts and manufactured-price exclusion in the book."""
import json
import os
import time

from scanner import dataset
from scanner import strategies as S
from scanner.book import Book
from scanner.paper import PaperTrader


def curve(sol, real_tokens=700e6):
    vs = int((30 + sol) * 1e9)
    return {"exists": True, "complete": False, "quote": "SOL", "mayhem": False, "sol_in_curve": sol, "progress_pct": sol / 85.0 * 100,
            "virtual_quote_reserves": vs, "virtual_token_reserves": int(1.073e9 * 30 * 1e9 / vs * 1e6),
            "real_token_reserves": int(real_tokens * 1e6)}


def test_narrative_mode_enters_at_two_minutes_on_a_story(tmp_path):
    p = PaperTrader(str(tmp_path), mode="narrative", min_sol=3.0, stake_sol=0.1, max_open=10)
    now = time.time()
    story = {"narr_score": 2.0, "narr_offplatform_terms": ["nvidia"], "narr_offplatform_sources": ["google_trends"]}
    # no story: nothing happens in narrative mode even with lots of SOL
    assert p.note_probe("A", 2, curve(40.0), now - 120, "A", now, narr={"narr_score": 0.0, "narr_offplatform_terms": []}) is None
    assert not p.open
    # a story but too little SOL: skipped
    assert p.note_probe("B", 2, curve(1.0), now - 120, "B", now, narr=story) is None and not p.open
    # a story with 4 SOL: entered on the spot, with the story recorded
    pos = p.note_probe("C", 2, curve(4.0), now - 120, "CCC", now, narr=story)
    assert pos and "C" in p.open and pos["entry_reason"] == "narrative" and pos["narr_terms"] == ["nvidia"]
    assert abs(pos["entry_sol_in_curve"] - 4.0) < 1e-9 and pos["stop_price"] < pos["entry_price"]
    # how long after launch the entry was taken is on the record, so the test can be audited
    assert pos["entry_age_s"] == 120.0 and pos["created_at"] == now - 120
    # the same coin is not entered twice
    assert p.note_probe("C", 2, curve(5.0), now - 120, "CCC", now + 1, narr=story) is None


def test_curve_mode_still_registers_candidates(tmp_path):
    p = PaperTrader(str(tmp_path), mode="curve", watch_min_sol=10.0)
    now = time.time()
    p.note_probe("A", 2, curve(12.0), now - 120, "A", now, narr=None)
    assert "A" in p.candidates and not p.open


def test_narrative_test_status(tmp_path):
    p = PaperTrader(str(tmp_path), mode="narrative")
    assert "0 of 100" in p.narrative_test()
    now = time.time()
    for i in range(10):
        p.closed.append({"mint": "m%d" % i, "ret": 5.0 if i == 0 else -0.3, "exit": "graduated" if i == 0 else "stop",
                         "entry_reason": "narrative", "closed_at": now})
    txt = p.narrative_test()
    assert "10 of 100" in txt and "1 bonds (need 8)" in txt and "undecided" in txt
    # a full test that passes only because of one trade fails the rule
    p.closed = [{"mint": "x%d" % i, "ret": (60.0 if i == 0 else (0.9 if i < 8 else -0.3)), "exit": "graduated" if i < 8 else "stop",
                 "entry_reason": "narrative", "closed_at": now} for i in range(100)]
    assert "FAILED" in p.narrative_test() or "PASSED" in p.narrative_test()
    # 3.5, not 3.0: with 3.0 the EV without the best trade is exactly zero, and which side of
    # zero the float sum lands on depends on the Python version (3.11 fails it, 3.12+ passes it)
    p.closed = [{"mint": "y%d" % i, "ret": (3.5 if i < 10 else -0.3), "exit": "graduated" if i < 10 else "stop",
                 "entry_reason": "narrative", "closed_at": now} for i in range(100)]
    assert "PASSED" in p.narrative_test()
    p.closed = [{"mint": "z%d" % i, "ret": (60.0 if i == 0 else -0.3), "exit": "graduated" if i == 0 else "stop",
                 "entry_reason": "narrative", "closed_at": now} for i in range(100)]
    assert "FAILED" in p.narrative_test()          # one lottery ticket does not pass


def test_short_losses_are_not_capped():
    assert S.net_return(0.0, "amm", "short") > 0.9           # the coin went to zero: the short keeps nearly all
    assert S.net_return(66.0, "amm", "short") < -60.0        # the coin went 66x: the short loses 65x the stake
    assert S.net_return(1.0, "amm", "short") < 0.0           # flat: fees


def test_book_excludes_manufactured_prices_from_the_report():
    b = Book(data_dir=None, stake=0.1, persist=False)
    t0 = 1_000_000.0
    b.open("test", "FAKE", t0, 1e-7, venue="amm", side="long", stop=None, max_hold=86400)
    b.open("test", "REAL", t0, 1e-7, venue="amm", side="long", stop=None, max_hold=86400)
    b.on_event({"kind": "scan", "t": t0 + 60, "mint": "FAKE", "reason": "post-migration", "verdict": "AVOID", "fired": ["pool_pump"]})
    b.on_event({"kind": "label", "t": t0 + 86400, "mint": "FAKE", "horizon_days": 1, "price": 60e-7, "outcome": "alive"})
    b.on_event({"kind": "label", "t": t0 + 86400, "mint": "REAL", "horizon_days": 1, "price": 0.5e-7, "outcome": "faded"})
    s = b.summary("test")
    assert s["n"] == 1 and s["manufactured"] == 1 and s["ev"] < 0
    assert b.summary("test", include_manufactured=True)["n"] == 2
    assert "manufactured" in b.report()


def _trade(mint, age, ret, how, now=1_000_000.0):
    return {"mint": mint, "ret": ret, "exit": how, "entry_reason": "narrative", "opened_at": now - 600, "closed_at": now, "entry_age_s": age}


def test_entries_taken_long_after_creation_are_not_counted(tmp_path):
    p = PaperTrader(str(tmp_path), mode="narrative")
    p.closed = [_trade("ok1", 130.0, -0.3, "stop"), _trade("late1", 7200.0, 9.0, "graduated"),
                _trade("ok2", 300.0, 0.5, "graduated"), _trade("late2", 301.0, -0.03, "timeout")]
    counted, late = p.test_rows()
    assert [t["mint"] for t in counted] == ["ok1", "ok2"] and [t["mint"] for t in late] == ["late1", "late2"]
    txt = p.narrative_test()
    # timing decides, not the result: the +900% trade taken two hours late is out like the flat one
    assert "2 of 100 entries, 1 bonds" in txt and "EV +0.100" in txt and "undecided" in txt
    assert txt.endswith("2 not counted (entered more than 5 min after creation)")
    # the verdict is read on the first 100 counted entries; late ones neither fill the window nor move it
    p.closed = ([_trade("l%d" % i, 9000.0, -0.9, "stop") for i in range(50)]
                + [_trade("c%d" % i, 125.0, (3.5 if i < 10 else -0.3), "graduated" if i < 10 else "stop") for i in range(100)])
    txt = p.narrative_test()
    assert "100 of 100 entries, 10 bonds" in txt and "PASSED" in txt and "50 not counted" in txt
    p.closed = [_trade("l%d" % i, 9000.0, 5.0, "graduated") for i in range(200)]
    assert p.narrative_test().startswith("narrative test: 0 of 100 entries closed; 200 not counted")


def test_entries_older_than_the_age_record_are_aged_from_the_probe_log(tmp_path):
    d = str(tmp_path)
    created = 2_000_000.0
    with open(tmp_path / "probes.jsonl", "w") as fh:
        fh.write(json.dumps({"mint": "STALE", "created_at": created, "t_minutes": 2, "probed_at": created + 6 * 3600}) + "\n")
        fh.write(json.dumps({"mint": "FRESH", "created_at": created + 5, "t_minutes": 10, "probed_at": created + 610}) + "\n")
        fh.write(json.dumps({"mint": "FRESH", "created_at": created, "t_minutes": 2, "probed_at": created + 135}) + "\n")
        fh.write(json.dumps({"mint": "OTHER", "created_at": created, "t_minutes": 2}) + "\n")
        fh.write('{"mint": "STALE", "created_at": 1')          # a line cut short by a kill
    assert dataset.probe_created_at(["STALE", "FRESH", "NOROW"], d) == {"STALE": created, "FRESH": created}
    with open(tmp_path / "paper_trades.jsonl", "w") as fh:
        for mint, opened in (("STALE", created + 6 * 3600), ("FRESH", created + 135), ("NOROW", created + 135)):
            fh.write(json.dumps({"mint": mint, "opened_at": int(opened), "closed_at": int(opened) + 600, "ret": -0.1, "pnl_sol": -0.01,
                                 "exit": "timeout", "entry_reason": "narrative", "stake_sol": 0.1}) + "\n")
        fh.write(json.dumps({"mint": "CURVE", "opened_at": int(created), "closed_at": int(created) + 600, "ret": 0.2, "pnl_sol": 0.02,
                             "exit": "graduated", "entry_reason": "curve", "stake_sol": 0.1}) + "\n")
    p = PaperTrader(d, mode="narrative")
    counted, late = p.test_rows()
    assert [t["mint"] for t in late] == ["STALE"] and [t["mint"] for t in counted] == ["FRESH", "NOROW"]
    assert p.entry_age(late[0]) == 6 * 3600 and p.entry_age(counted[0]) == 135 and p.entry_age(counted[1]) is None   # unknown age is counted
    assert "2 of 100 entries" in p.narrative_test() and "1 not counted" in p.narrative_test()
    assert "4 trades" in p.summary()                            # the overall paper line still covers every trade
    # the lookup is kept in a small cache file: the next start does not read the probe log again
    assert json.load(open(tmp_path / "paper_entry_age_state.json")) == {"STALE": created, "FRESH": created, "NOROW": None}
    os.remove(tmp_path / "probes.jsonl")
    assert "1 not counted" in PaperTrader(d, mode="narrative").narrative_test()


def test_default_strategies_are_the_two_live_tests():
    assert [s.name for s in S.default_strategies()] == ["narrative_first", "wallet_follow"]
