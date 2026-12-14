"""Probe timing, the RPC budget and the labeling pass.

The faults these guard against were found on the droplet on 8 Dec 2026: the
hourly labeling pass loaded probes.jsonl whole (OOM kills), spent the daily
RPC budget in a few hours, and blocked the main loop; probes that could not be
read on time were back-filled at midnight UTC under their 2/10/30-minute names
and traded as 2-minute entries."""

import json
import threading
import time

import pytest

from scanner import chain, dataset, watch
from scanner.wallets import Outcomes
from tests.test_watch import curve, make_watcher

STORY = {"narr_score": 2.0, "narr_offplatform_terms": ["nvidia"], "narr_offplatform_sources": ["google_trends"], "narr_term": None}


class _Paper:
    """Records what the watcher hands the paper trader."""
    exit_rpc = True
    open = {}

    def __init__(self):
        self.probes = []

    def note_probe(self, mint, t_minutes, curve, created_at, symbol=None, now=None, narr=None):
        self.probes.append((mint, t_minutes))

    def note_scan(self, result):
        pass


def story_watcher(tmp_path, name, t0):
    """A watcher with the live book and one launch whose name matches a story."""
    d = tmp_path / name
    d.mkdir()
    cfg = {"rpc_url": "http://unused", "helius_key": None, "solanatracker_key": None, "x_bearer": None,
           "data_dir": str(d), "social": False, "fast": True, "book": True, "narrative": False, "wallets": False}
    paper = _Paper()
    w = watch.Watcher(cfg, checks=(2, 10, 30), min_sol=3.0, on_scan=lambda m, c: None, paper=paper)
    w.ingest({"txType": "create", "mint": name, "symbol": name}, now=t0)
    w.candidates[name]["narr"] = dict(STORY)
    return w, paper, str(d)


def test_feed_arrival_time_is_the_creation_time(tmp_path):
    w, _ = make_watcher(tmp_path)
    # the feed thread stamped the message long before the main loop got to it
    w.ingest({"txType": "create", "mint": "R", "symbol": "RRR", "_recv": 5_000_000.0})
    assert w.candidates["R"]["created_at"] == 5_000_000.0
    # an explicit time (tests, replays) still wins
    w.ingest({"txType": "create", "mint": "S", "symbol": "SSS", "_recv": 5_000_000.0}, now=6_000_000.0)
    assert w.candidates["S"]["created_at"] == 6_000_000.0


def test_on_time_probe_is_a_decision_point(tmp_path):
    t0 = 9_000_000.0
    w, paper, d = story_watcher(tmp_path, "A", t0)
    w.tick(now=t0 + 121, curves={"A": curve(5.0, 6.0)})
    assert paper.probes == [("A", 2)]
    assert ("narrative_first", "A") in w.book.open_pos
    assert [q[1] for q in w.scan_queue] == ["A"]
    row = dataset.read_jsonl("probes.jsonl", d)[0]
    assert row["t_minutes"] == 2 and row["late_s"] == 1.0 and dataset.probe_late_s(row) == 1.0


def test_late_probe_is_recorded_but_not_traded(tmp_path):
    t0 = 9_100_000.0
    w, paper, d = story_watcher(tmp_path, "B", t0)
    # first read seven minutes after launch: the 2-minute slot, five minutes late
    w.tick(now=t0 + 420, curves={"B": curve(5.0, 6.0)})
    row = dataset.read_jsonl("probes.jsonl", d)[0]
    assert row["t_minutes"] == 2 and row["late_s"] == 300.0
    assert paper.probes == [] and not w.book.open_pos and w.scan_queue == []
    assert w.stats["probes_late"] == 1
    # the 10-minute slot is read on time: handed on as what it is, and still no 2-minute entry
    w.tick(now=t0 + 601, curves={"B": curve(6.0, 7.0)})
    assert paper.probes == [("B", 10)] and not w.book.open_pos
    assert dataset.read_jsonl("probes.jsonl", d)[1]["late_s"] == 1.0


def test_backlog_is_not_backfilled_as_two_ten_and_thirty_minutes(tmp_path):
    t0 = 9_200_000.0
    w, paper, d = story_watcher(tmp_path, "C", t0)
    # nothing could be read for two hours (the midnight-UTC flush case)
    w.tick(now=t0 + 7200, curves={"C": curve(5.0, 6.0)})
    w.tick(now=t0 + 7230, curves={"C": curve(5.0, 6.0)})
    rows = dataset.read_jsonl("probes.jsonl", d)
    assert len(rows) == 1 and rows[0]["t_minutes"] == 30 and rows[0]["late_s"] == 5400.0
    assert paper.probes == [] and not w.book.open_pos and w.scan_queue == []
    assert "C" not in w.candidates and w.stats["probes_skipped"] == 2


def test_late_probe_still_marks_an_open_position(tmp_path):
    t0 = 9_300_000.0
    w, paper, d = story_watcher(tmp_path, "D", t0)
    w.tick(now=t0 + 121, curves={"D": curve(20.0, 24.0)})
    assert ("narrative_first", "D") in w.book.open_pos
    # the next read comes 20 minutes after the 30-minute slot and finds the curve dumped: the stop fills there
    w.tick(now=t0 + 3000, curves={"D": curve(2.0, 2.5)})
    assert not w.book.open_pos and w.book.closed[-1]["exit"] == "stop"


def test_late_complete_probe_does_not_queue_an_at_migration_scan(tmp_path):
    t0 = 9_400_000.0
    w, paper, d = story_watcher(tmp_path, "E", t0)
    w.tick(now=t0 + 7200, curves={"E": curve(85.0, 100.0, complete=True)})
    assert w.scan_queue == []          # when it migrated is unknown; a scan now is not "at migration"
    w2, _, _ = story_watcher(tmp_path, "F", t0)
    w2.tick(now=t0 + 121, curves={"F": curve(85.0, 100.0, complete=True)})
    assert sorted(q[2] for q in w2.scan_queue) == ["at-migration", "post-migration"]


def test_scans_pause_when_only_the_probe_reserve_is_left(tmp_path):
    w, scans = make_watcher(tmp_path, scan_all=True)

    class _Rpc:
        left = False

        def budget_left(self, high=None):
            return self.left

    w.rpc = _Rpc()
    t0 = 9_500_000.0
    w.ingest({"txType": "create", "mint": "P"}, now=t0)
    w.tick(now=t0 + 121, curves={"P": curve(0.1, 0.1)})
    w.run_due_scans(now=t0 + 122)
    assert scans == [] and len(w.scan_queue) == 1       # not run blind; it waits (and is dropped if an hour passes)
    w.rpc.left = True
    w.run_due_scans(now=t0 + 123)
    assert scans == ["P"]


def test_one_scan_per_pass_keeps_the_probe_loop_turning(tmp_path):
    w, scans = make_watcher(tmp_path, scan_all=True)
    t0 = 9_600_000.0
    for m in ("S1", "S2", "S3"):
        w.ingest({"txType": "create", "mint": m}, now=t0)
    w.tick(now=t0 + 121, curves={m: curve(0.1, 0.1) for m in ("S1", "S2", "S3")})
    w.run_due_scans(now=t0 + 122, max_scans=1)
    assert len(scans) == 1 and len(w.scan_queue) == 2
    w.run_due_scans(now=t0 + 123)                        # a slot opens once a minute at 60 scans an hour: nothing yet
    assert len(scans) == 1
    w.run_due_scans(now=t0 + 182, max_scans=1)
    w.run_due_scans(now=t0 + 242)
    assert sorted(scans) == ["S1", "S2", "S3"] and w.scan_queue == []


def test_labeling_pass_labels_probes_first_and_survives_one_step_failing(tmp_path, monkeypatch):
    w, _ = make_watcher(tmp_path, retrain_hours=0)
    order = []

    def scans(cfg, min_age_hours=24, on_label=None, max_age_days=None, log=None):
        order.append("scans")
        raise RuntimeError("getTransaction: daily RPC budget used (10500 of 14000 calls; the rest is kept for probes)")

    monkeypatch.setattr(watch, "autolabel_probes", lambda rpc, data_dir, min_age_hours=24, on_label=None: order.append("probes") or 7)
    monkeypatch.setattr(watch, "autolabel_scans", scans)
    w._label_pass(lambda ev: None, now=1000.0)
    assert order == ["probes", "scans"] and w.stats["labels"] == 7


class _Resp:
    status_code = 200

    def json(self):
        return {"result": {"ok": True}}


class _Session:
    def __init__(self):
        self.n = 0

    def post(self, url, json=None, timeout=None):
        self.n += 1
        return _Resp()


def test_rpc_budget_keeps_a_reserve_for_probes_and_survives_a_restart(tmp_path):
    path = str(tmp_path / "rpc_state.json")
    midnight = lambda: 20_000 * 86400.0                  # 00:00 UTC: the whole reserve is still held back
    rpc = chain.Rpc("http://unused", daily_budget=10, reserve=4, state_path=path, clock=midnight)
    rpc.SAVE_EVERY = 1
    rpc.session = _Session()
    for _ in range(6):
        rpc.call("getHealth", [])
    with pytest.raises(RuntimeError) as e:               # scans and labeling stop at budget minus reserve
        rpc.call("getHealth", [])
    assert "kept for probes" in str(e.value) and not rpc.budget_left()
    with rpc.priority():                                 # the probes may spend the rest
        assert rpc.budget_left()
        for _ in range(4):
            rpc.call("getMultipleAccounts", [])
        with pytest.raises(RuntimeError):
            rpc.call("getMultipleAccounts", [])
    assert rpc.calls_today == 10 and rpc.session.n == 10 and not rpc.budget_left()
    # priority belongs to the thread that asked for it
    seen = []
    with rpc.priority():
        t = threading.Thread(target=lambda: seen.append(getattr(rpc._tl, "high", False)))
        t.start()
        t.join()
    assert seen == [False]
    # a restart on the same UTC day carries the count on; a file from another day is ignored
    again = chain.Rpc("http://unused", daily_budget=10, reserve=4, state_path=path, clock=midnight)
    assert again.calls_today == 10 and not again.budget_left(high=True)
    with open(path, "w") as fh:
        json.dump({"day": "2000-01-01", "calls": 10}, fh)
    assert chain.Rpc("http://unused", daily_budget=10, reserve=4, state_path=path, clock=midnight).calls_today == 0
    # the reserve is at most half the budget; no budget means no limit
    assert chain.Rpc("http://unused", daily_budget=10, reserve=99).reserve == 5
    assert chain.Rpc("http://unused").budget_left()


def test_unlabeled_probe_mints_streams_and_survives_a_cut_line(tmp_path):
    d = str(tmp_path)
    old = time.time() - 2 * 86400
    with open(tmp_path / "probes.jsonl", "w") as fh:
        fh.write(json.dumps({"mint": "DONE", "created_at": old, "t_minutes": 2}) + "\n")
        fh.write(json.dumps({"mint": "PEND", "created_at": old, "t_minutes": 2}) + "\n")
        fh.write(json.dumps({"mint": "PEND", "created_at": old, "t_minutes": 10}) + "\n")
        fh.write(json.dumps({"mint": "YOUNG", "created_at": time.time() - 60, "t_minutes": 2}) + "\n")
        fh.write('{"mint": "CUT", "created_at": 1')      # the process was killed mid-write
    with open(tmp_path / "probe_labels.jsonl", "w") as fh:
        fh.write(json.dumps({"mint": "DONE", "outcome": "not_graduated"}) + "\n")
    assert dataset.unlabeled_probe_mints(24, d) == ["PEND"]
    assert len(dataset.read_jsonl("probes.jsonl", d)) == 4 and len(list(dataset.iter_jsonl("probes.jsonl", d))) == 4
    assert dataset.probe_outcomes(d) == {"DONE": "not_graduated"}
    assert list(dataset.iter_jsonl("missing.jsonl", d)) == []


def test_scans_undecided_for_a_week_are_not_rechecked(tmp_path, monkeypatch):
    d = str(tmp_path)
    now = time.time()
    with open(tmp_path / "scans.jsonl", "w") as fh:
        for mint, days in (("NEW", 2), ("OLD", 40), ("FRESH", 0.01), ("SURV", 4), ("ANCIENT", 40)):
            fh.write(json.dumps({"mint": mint, "scanned_at": now - days * 86400, "features": {}}) + "\n")
    with open(tmp_path / "labels.jsonl", "w") as fh:
        for mint in ("SURV", "ANCIENT"):
            fh.write(json.dumps({"mint": mint, "outcome": "alive", "horizon_days": 1, "labeled_at": now}) + "\n")
    stats = {}
    assert [s["mint"] for s in dataset.unlabeled_scans(24, d, max_age_hours=7 * 24, stats=stats)] == ["NEW"]
    assert stats["too_old"] == 1
    assert {s["mint"] for s in dataset.unlabeled_scans(24, d)} == {"NEW", "OLD"}
    assert [s["mint"] for s in dataset.scans_due_for_horizon(3, d, max_late_days=7)] == ["SURV"]
    assert {s["mint"] for s in dataset.scans_due_for_horizon(3, d)} == {"SURV", "ANCIENT"}
    # the pass re-reads only those; nothing it cannot judge is labeled
    calls, logs = [], []
    monkeypatch.setattr(watch.sources, "collect", lambda mint, cfg: (calls.append(mint) or {}, {}))
    monkeypatch.setattr("scanner.features.build", lambda mint, raw: {})
    monkeypatch.setattr(watch, "_too_old_logged", [None])
    assert watch.autolabel_scans({"data_dir": d}, 24, max_age_days=7, log=logs.append) == 0
    assert calls == ["NEW", "SURV"] and any("1 scans still undecided after 7 days" in m for m in logs)
    assert len(dataset.read_jsonl("labels.jsonl", d)) == 2

    class _Spent:
        def budget_left(self, high=None):
            return False

    calls.clear()
    watch.autolabel_scans({"data_dir": d, "rpc": _Spent()}, 24, max_age_days=7, log=logs.append)
    assert calls == [] and any("RPC budget for labeling is used" in m for m in logs)


def test_labeling_pass_runs_off_the_main_loop(tmp_path, monkeypatch):
    w, _ = make_watcher(tmp_path, retrain_hours=0)
    gate = threading.Event()
    seen = []

    def slow_scans(cfg, min_age_hours=24, on_label=None, max_age_days=None, log=None):
        on_label({"kind": "label", "t": 1.0, "mint": "X", "horizon_days": 1, "outcome": "rugged"})
        gate.wait(10)
        return 1

    monkeypatch.setattr(watch, "autolabel_scans", slow_scans)
    monkeypatch.setattr(watch, "autolabel_probes", lambda rpc, data_dir, min_age_hours=24, on_label=None: 0)
    monkeypatch.setattr(w, "feed_book", lambda ev, strategies=True: seen.append((ev["mint"], threading.current_thread() is threading.main_thread())))
    t = time.time()
    w.maybe_autolabel(now=t, background=True)             # the first call only starts the clock
    assert w._label_thread is None
    w.maybe_autolabel(now=t + 3601, background=True)      # due: the worker starts and the call returns at once
    assert w._label_thread is not None and w._label_thread.is_alive()
    deadline = time.time() + 10
    while not seen and time.time() < deadline:            # the loop keeps turning while the pass is still reading
        w.maybe_autolabel(now=t + 3602, background=True)
        time.sleep(0.01)
    assert seen == [("X", True)]                          # the label reached the book from the main thread
    assert w.last_autolabel == t and w._label_thread.is_alive()
    gate.set()
    w._label_thread.join(10)
    before = time.time()
    w.maybe_autolabel(now=t + 3700, background=True)
    assert w._label_thread is None and w.stats["labels"] == 1
    assert w.last_autolabel >= before                     # the hour to the next pass runs from the end of this one
    w.maybe_autolabel(background=True)                    # so the next tick does not start another
    assert w._label_thread is None


def test_labeling_pass_inline(tmp_path, monkeypatch):
    w, _ = make_watcher(tmp_path, retrain_hours=0)
    seen = []
    monkeypatch.setattr(watch, "autolabel_scans", lambda cfg, min_age_hours=24, on_label=None, max_age_days=None, log=None: (on_label({"mint": "Y"}), 1)[1])
    monkeypatch.setattr(watch, "autolabel_probes", lambda rpc, data_dir, min_age_hours=24, on_label=None: 2)
    monkeypatch.setattr(w, "feed_book", lambda ev, strategies=True: seen.append(ev["mint"]))
    w.maybe_autolabel(now=1000.0)
    w.maybe_autolabel(now=1000.0 + 3601)
    assert seen == ["Y"] and w.stats["labels"] == 3 and w.last_autolabel == 1000.0 + 3601


def test_a_bond_found_by_a_late_probe_is_not_a_self_bond(tmp_path):
    with open(tmp_path / "probes.jsonl", "w") as fh:
        # read six hours late under the 2-minute name (rows from before the timing fix): a crowd graduation
        fh.write(json.dumps({"mint": "LATEBOND", "t_minutes": 2.0, "complete": True, "created_at": 1000.0, "probed_at": 1000 + 6 * 3600}) + "\n")
        fh.write(json.dumps({"mint": "LATENEW", "t_minutes": 2.0, "complete": True, "late_s": 420.0}) + "\n")
        fh.write(json.dumps({"mint": "SELF", "t_minutes": 2.0, "complete": True, "created_at": 1000.0, "probed_at": 1130, "late_s": 10.0}) + "\n")
    with open(tmp_path / "probe_labels.jsonl", "w") as fh:
        for m in ("LATEBOND", "LATENEW", "SELF"):
            fh.write(json.dumps({"mint": m, "outcome": "graduated"}) + "\n")
    o = Outcomes(str(tmp_path))
    o.refresh()
    assert o.get("LATEBOND") == "hit" and o.get("LATENEW") == "hit" and o.get("SELF") == "flat"


def test_the_probe_reserve_shrinks_as_the_utc_day_runs_out():
    """Held flat, the reserve stopped scans and labeling at 10,500 of 14,000 calls every evening
    while the probes had far more left than the rest of the day could use."""
    day = 20_000 * 86400.0
    t = [day]
    rpc = chain.Rpc("http://unused", daily_budget=14000, reserve=3500, clock=lambda: t[0])
    rpc.session = _Session()
    assert (rpc.reserve_now(), rpc.room(), rpc.room(high=True)) == (3500, 10500, 14000)
    t[0] = day + 12 * 3600
    assert (rpc.reserve_now(), rpc.room()) == (1750, 12250)
    # the evening of 14 Dec 2026: 10,500 calls made by 19:03 UTC, and no scan until midnight
    t[0] = day + 19 * 3600 + 180
    rpc.calls_today = 10500
    assert rpc.reserve_now() == 722 and rpc.room() == 2778 and rpc.budget_left()
    rpc.call("getAccountInfo", [])                       # a scan's read goes through
    t[0] = day + 86399
    assert rpc.reserve_now() == 1
    # whoever else spends all it may, a probe a tick (120 calls an hour) is never refused
    t[0], rpc.calls_today = day, 0
    refused = 0
    for tick in range(2880):
        t[0] = day + tick * 30
        rpc.calls_today += rpc.room()                    # scans and labeling take everything allowed
        assert rpc.room() == 0 and not rpc.budget_left()
        with rpc.priority():
            try:
                rpc.call("getMultipleAccounts", [])
            except RuntimeError:
                refused += 1
    assert refused == 0 and rpc.calls_today <= 14000 and rpc.session.n == 2881
    # the next UTC day starts from nothing, with the whole reserve held back again
    t[0] = day + 86400 + 5
    assert (rpc.room(), rpc.room(high=True), rpc.calls_today) == (10500, 14000, 0)
    # no reserve, or no budget: nothing to shrink
    assert chain.Rpc("http://unused", daily_budget=100, clock=lambda: day).room() == 100
    assert chain.Rpc("http://unused").room() is None and chain.Rpc("http://unused").reserve_now() == 0


def test_a_scan_starts_only_with_room_for_all_of_its_rpc_reads(tmp_path):
    w, scans = make_watcher(tmp_path)
    day = 20_000 * 86400.0
    t0 = day + 20 * 3600                                 # 20:00 UTC
    w.rpc = chain.Rpc("http://unused", daily_budget=14000, reserve=3500, clock=lambda: t0)
    assert w.rpc.reserve_now() == 584                    # four hours of probes still to come
    w.rpc.calls_today = 10600                            # past 10,500: a flat reserve had stopped the scans here
    w.ingest({"txType": "migrate", "mint": "A", "pool": "pump-amm"}, now=t0)
    w.run_due_scans(now=t0 + 5)
    assert scans == ["A"]
    # fewer calls left than a scan makes: it is not started, to be cut off halfway
    w.rpc.calls_today = 14000 - 584 - (watch.SCAN_RPC_ROOM - 1)
    w.ingest({"txType": "migrate", "mint": "B", "pool": "pump-amm"}, now=t0 + 100)
    w.run_due_scans(now=t0 + 105)
    assert scans == ["A"] and w.rpc.budget_left() and not w._rpc_room_for_scan()
    assert w._queue_entry_scan("E", now=t0 + 106) is False and w.stats["entry_scans_missed"] == 1
    w.rpc.calls_today -= 1                               # one call more room: enough
    w.run_due_scans(now=t0 + 110)
    assert scans == ["A", "B"]
