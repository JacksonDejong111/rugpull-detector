"""Record-only scans of the coins the paper trader enters on a story match.

Added on 9 Dec 2026 while the pre-registered narrative test was running. The scan is
taken after the entry and must change nothing: not the entry, not the regular scans
or their budget, not an alert, not the book, and it must not hold the probe loop."""

import threading

from scanner import dataset, watch
from scanner.paper import PaperTrader
from tests.test_paper_narrative import curve

STORY = {"narr_score": 2.0, "narr_offplatform_terms": ["nvidia"], "narr_offplatform_sources": ["google_trends"], "narr_term": None}


class _Tg:
    enabled = True

    def __init__(self):
        self.sent = []

    def send(self, text):
        self.sent.append(text)


def result_for(mint):
    """A scan the regular path would alert on and that flags a pool pump."""
    return {"features": {"mint": mint, "symbol": mint, "early_wallets": ["w1", "w2"]},
            "score": {"risk_score": 5, "verdict": "RELATIVELY CLEAN", "outcome_probability": 0.9,
                      "outcome_label": "completes the bonding curve", "fired": [{"id": "pool_pump"}]},
            "sources": {}, "model_probability": 0.9}


def entry_watcher(tmp_path, on_scan, **kw):
    cfg = {"rpc_url": "http://unused", "helius_key": None, "solanatracker_key": None, "x_bearer": None,
           "data_dir": str(tmp_path), "social": False, "fast": True, "book": True, "narrative": False, "wallets": False}
    paper = PaperTrader(str(tmp_path), mode="narrative", min_sol=3.0, stake_sol=0.1, max_open=10)
    tg = _Tg()
    w = watch.Watcher(cfg, checks=(2, 10, 30), min_sol=3.0, on_scan=on_scan, telegram=tg, paper=paper, **kw)
    return w, paper, tg


def launch(w, mint, t0, story=True):
    w.ingest({"txType": "create", "mint": mint, "symbol": mint}, now=t0)
    if story:
        w.candidates[mint]["narr"] = dict(STORY)


def finish(w):
    for t in list(w._entry_scan_threads):
        t.join(10)
    w._drain_entry_scans()


def test_narrative_entry_gets_a_scan_that_is_recorded_and_nothing_else(tmp_path):
    scanned = []
    w, paper, tg = entry_watcher(tmp_path, lambda m, c: scanned.append(m) or result_for(m))
    t0 = 9_600_000.0
    launch(w, "A", t0)
    w.tick(now=t0 + 121, curves={"A": curve(5.0)})
    assert "A" in paper.open and ("narrative_first", "A") in w.book.open_pos
    finish(w)
    rows = dataset.read_jsonl("scans.jsonl", str(tmp_path))
    assert scanned == ["A"] and len(rows) == 1
    assert rows[0]["reason"] == watch.ENTRY_SCAN_REASON == "narrative-entry" and rows[0]["mint"] == "A"
    assert rows[0]["verdict"] == "RELATIVELY CLEAN" and rows[0]["entry_scan_s"] >= 0
    assert w.stats["entry_scans"] == 1
    # nothing else happened: no alert and no follow-ups, the paper trader was not told,
    # the book did not see it, and the regular scan of the coin is still queued on its own budget
    assert tg.sent == [] and w.alerted == set()
    assert "A" not in paper.scan_info and paper.open["A"]["verdict"] is None
    assert not w.book.open_pos[("narrative_first", "A")].get("manufactured")
    assert w.scans_this_hour == 0 and w.scans_today == 0 and w.stats["scans"] == 0
    assert [(q[1], q[2][:8]) for q in w.scan_queue] == [("A", "check 2m")]
    # the same result through the regular path does all of those things
    w.run_due_scans(now=t0 + 122)
    assert scanned == ["A", "A"] and w.alerted == {"A"} and w.scans_today == 1
    assert w.book.open_pos[("narrative_first", "A")]["manufactured"] is True
    assert [r["reason"][:8] for r in dataset.read_jsonl("scans.jsonl", str(tmp_path))] == ["narrativ", "check 2m"]


def test_entry_scan_runs_off_the_probe_loop_and_a_failed_one_writes_nothing(tmp_path):
    gate = threading.Event()

    def slow(mint, cfg):
        gate.wait(10)
        if mint == "BAD":
            raise RuntimeError("rugcheck timed out")
        return result_for(mint)

    w, paper, tg = entry_watcher(tmp_path, slow)
    t0 = 9_700_000.0
    launch(w, "OK", t0)
    launch(w, "BAD", t0)
    # the tick comes back while both scans are still waiting on the network
    w.tick(now=t0 + 121, curves={"OK": curve(5.0), "BAD": curve(6.0)})
    assert set(paper.open) == {"OK", "BAD"}
    assert len(w._entry_scan_threads) == 2 and all(t.is_alive() for t in w._entry_scan_threads)
    w._drain_entry_scans()
    assert dataset.read_jsonl("scans.jsonl", str(tmp_path)) == []
    gate.set()
    finish(w)
    assert [r["mint"] for r in dataset.read_jsonl("scans.jsonl", str(tmp_path))] == ["OK"]
    assert w.stats["entry_scans"] == 1 and w.stats["entry_scans_missed"] == 1
    assert w._entry_scan_threads == [] and tg.sent == []


def test_entry_scan_needs_an_entry_a_budget_and_room_in_the_day(tmp_path):
    scanned = []
    w, paper, tg = entry_watcher(tmp_path, lambda m, c: scanned.append(m) or result_for(m), entry_scans_per_day=1)

    class _Rpc:
        left = False

        def budget_left(self, high=None):
            return self.left

    w.rpc = _Rpc()
    t0 = 9_800_000.0
    # entered, but the RPC budget left today is kept for probes: no scan without its chain reads
    launch(w, "A", t0)
    w.tick(now=t0 + 121, curves={"A": curve(5.0)})
    finish(w)
    assert "A" in paper.open and scanned == [] and w.stats["entry_scans_missed"] == 1
    # no story, so no entry and no scan; a story read five minutes late is not an entry either
    w.rpc.left = True
    launch(w, "B", t0 + 200, story=False)
    launch(w, "C", t0 + 200)
    w.tick(now=t0 + 321, curves={"A": curve(5.0), "B": curve(9.0)})
    w.tick(now=t0 + 620, curves={"A": curve(5.0), "C": curve(9.0)})
    finish(w)
    assert set(paper.open) == {"A"} and scanned == []
    # the next entry is scanned; the one after it is over the day's allowance
    launch(w, "D", t0 + 700)
    launch(w, "E", t0 + 700)
    w.tick(now=t0 + 821, curves={"A": curve(5.0), "D": curve(5.0), "E": curve(5.0)})
    finish(w)
    assert {"D", "E"} <= set(paper.open) and scanned == ["D"]
    assert w.stats["entry_scans"] == 1 and w.stats["entry_scans_missed"] == 2
    assert [r["mint"] for r in dataset.read_jsonl("scans.jsonl", str(tmp_path))] == ["D"]
