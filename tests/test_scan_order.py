"""The scan queue: a slot goes to the newest coin that is due, and slots are spread over the clock."""

import collections

from scanner import dataset
from tests.test_watch import curve, make_watcher


def _migrate(w, mint, t):
    w.ingest({"txType": "migrate", "mint": mint, "pool": "pump-amm"}, now=t)


def test_the_newest_migration_is_scanned_first_and_its_lateness_is_recorded(tmp_path):
    w, scans = make_watcher(tmp_path)              # 60 scans an hour: a slot a minute
    t0 = 5_000_000.0
    _migrate(w, "OLD", t0)
    _migrate(w, "MID", t0 + 100)
    _migrate(w, "NEW", t0 + 200)
    w.run_due_scans(now=t0 + 210)
    assert scans == ["NEW"]                        # oldest first, this was OLD, read 210 s after it migrated
    w.run_due_scans(now=t0 + 240)                  # half a minute later no slot is open
    assert scans == ["NEW"]
    w.run_due_scans(now=t0 + 270)
    w.run_due_scans(now=t0 + 330)
    assert scans == ["NEW", "MID", "OLD"]
    rows = dataset.read_jsonl("scans.jsonl", str(tmp_path))
    assert [(r["mint"], r["reason"], r["scan_late_s"]) for r in rows] == [
        ("NEW", "at-migration", 10.0), ("MID", "at-migration", 170.0), ("OLD", "at-migration", 330.0)]


def test_a_fresh_migration_outranks_everything_else_that_is_due(tmp_path):
    w, scans = make_watcher(tmp_path, scan_all=True, post_migration_minutes=20)
    t0 = 5_100_000.0
    _migrate(w, "EARLY", t0)                       # its post-migration scan falls due at t0 + 1200
    w.ingest({"txType": "create", "mint": "CURVE"}, now=t0 + 1100)
    _migrate(w, "FRESH", t0 + 1215)
    w.tick(now=t0 + 1221, curves={"CURVE": curve(12.0, 20.0)})     # a curve check, due now
    w.run_due_scans(now=t0 + 1225)
    assert scans == ["FRESH"]                      # not the curve check, though it became due later
    assert w.stats["dropped"] == 1                 # EARLY's own at-migration scan, 20 minutes late, is gone
    w.run_due_scans(now=t0 + 1286)
    w.run_due_scans(now=t0 + 1347)
    assert scans == ["FRESH", "CURVE", "EARLY"]    # then whatever became due most recently
    rows = dataset.read_jsonl("scans.jsonl", str(tmp_path))
    assert [r["reason"].split(":")[0] for r in rows] == ["at-migration", "check 2m", "post-migration"]


def test_an_at_migration_scan_is_dropped_after_15_minutes_never_run_late(tmp_path):
    w, scans = make_watcher(tmp_path, max_scans_per_hour=1)       # one slot an hour
    t0 = 5_200_000.0
    _migrate(w, "A", t0)
    w.run_due_scans(now=t0 + 5)
    assert scans == ["A"]
    _migrate(w, "B", t0 + 60)                      # migrates while the hour's slot is used
    w.run_due_scans(now=t0 + 900)
    assert scans == ["A"] and sorted(q[2] for q in w.scan_queue) == ["at-migration", "post-migration", "post-migration"]
    w.run_due_scans(now=t0 + 961)                  # 15 minutes after B migrated: a scan now is not "at migration"
    assert [q[2] for q in w.scan_queue] == ["post-migration", "post-migration"] and w.stats["dropped"] == 1
    w.run_due_scans(now=t0 + 3606)                 # the next slot goes to the newest scan still worth making
    assert scans == ["A", "B"]
    assert dataset.read_jsonl("scans.jsonl", str(tmp_path))[-1]["reason"] == "post-migration"


def test_a_day_of_scans_is_spread_over_the_clock_and_reads_fresh_migrations(tmp_path):
    w, scans = make_watcher(tmp_path, max_scans_per_hour=10)
    assert w._scan_gap() == 360.0
    w.max_scans_per_day = 150                      # the service's budgets: 10 an hour, 150 a day
    assert w._scan_gap() == 576.0
    t0 = 1_796_256_000.0                           # a UTC midnight
    starts = []
    for i in range(2880):                          # a day of 30-second passes, a migration every 2 minutes
        now = t0 + 30 * i
        if i % 4 == 0:
            _migrate(w, "M%d" % i, now)
        n = len(scans)
        w.run_due_scans(now=now + 1, max_scans=1)
        if len(scans) > n:
            starts.append(now + 1)
    assert 140 <= len(scans) <= 150
    by_hour = collections.Counter(int((t - t0) // 3600) for t in starts)
    assert sorted(by_hour) == list(range(24)) and set(by_hour.values()) <= {5, 6, 7}    # it was 10 an hour until the cap, then none
    assert min(b - a for a, b in zip(starts, starts[1:])) >= 576
    rows = dataset.read_jsonl("scans.jsonl", str(tmp_path))
    assert all(r["reason"] == "at-migration" for r in rows) and max(r["scan_late_s"] for r in rows) <= 120
    assert w.stats["dropped"] > 1000 and len(w.scan_queue) < 60        # the rest are dropped, not kept for later


def test_a_failed_scan_uses_its_slot_and_leaves_the_rest_of_the_queue(tmp_path):
    w, scans = make_watcher(tmp_path)

    def broken(mint, cfg):
        scans.append(mint)
        raise RuntimeError("source down")

    w.on_scan = broken
    t0 = 5_300_000.0
    _migrate(w, "A", t0)
    _migrate(w, "B", t0 + 10)
    w.run_due_scans(now=t0 + 20)
    assert scans == ["B"]                          # one attempt, not one per queued coin
    assert [q[1] for q in w.scan_queue if q[2] == "at-migration"] == ["A"] and w.scans_this_hour == 0
    w.run_due_scans(now=t0 + 81)
    assert scans == ["B", "A"]
