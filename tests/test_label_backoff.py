"""A coin the labeler cannot judge is not re-read every hour.

Found 17 Dec 2026: 44 scans, 39 of them narrative-entry scans of coins still on their curve,
were re-read at every hourly pass for a week, about 5,900 of the day's 14,000 RPC calls."""
import json
import time

from scanner import dataset, watch

MINT = "9oAD1kq3mLbTn5cVtUuY2wXzPp7RrSsEeFfGgHhJpump"
ON_CURVE = {"bonding_complete": False, "price_usd": 2.0e-06}
MIGRATED = {"bonding_complete": True, "price_usd": 8e-05}
TRADING = {"bonding_complete": False, "txns_h24": 23, "curve_progress_pct": 5.9, "dex_pairs": 1, "price_usd": 1.7e-06}
DELISTED = {"bonding_complete": False, "txns_h24": None, "curve_progress_pct": 0.0, "dex_pairs": 0, "price_usd": 1.6e-06}


def _setup(tmp_path, monkeypatch, then, now_features):
    scan = {"mint": MINT, "scanned_at": time.time() - 30 * 3600, "reason": "narrative-entry", "features": dict(then)}
    (tmp_path / "scans.jsonl").write_text(json.dumps(scan) + "\n")
    state = {"reads": 0, "now": dict(now_features)}

    def collect(mint, cfg):
        state["reads"] += 1
        return {}, {}

    def no_pool_read(rpc, mint, quote_mint):
        raise AssertionError("an undecided coin costs no pool read")
    monkeypatch.setattr(watch.sources, "collect", collect)
    monkeypatch.setattr("scanner.features.build", lambda mint, raw: dict(state["now"]))
    monkeypatch.setattr(watch.chain, "get_canonical_pool", no_pool_read)
    monkeypatch.setattr(watch, "_unconfirmed", {})
    return {"data_dir": str(tmp_path), "rpc": object()}, state


def test_which_undecided_coins_can_wait():
    scan = {"mint": MINT, "features": ON_CURVE}
    assert dataset.judge_outcome(scan, TRADING) is None and dataset.undecided_for_now(scan, TRADING)
    assert dataset.judge_outcome(scan, DELISTED) is None and dataset.undecided_for_now(scan, DELISTED)
    # a read that is missing is not a reason to wait
    assert not dataset.undecided_for_now(scan, {"bonding_complete": None, "dex_pairs": 1})
    assert not dataset.undecided_for_now(scan, dict(TRADING, dex_pairs=None, txns_h24=None))       # DexScreener did not answer
    migrated = {"mint": MINT, "features": MIGRATED}
    unread = {"bonding_complete": True, "liquidity_usd": None, "price_usd": None, "dex_pairs": 0}
    assert dataset.judge_outcome(migrated, unread) is None and not dataset.undecided_for_now(migrated, unread)
    # a migrated coin whose scan has no price can never be compared
    priceless = {"mint": MINT, "features": {"bonding_complete": True, "price_usd": None}}
    live = {"bonding_complete": True, "liquidity_usd": 9000.0, "price_usd": 3e-06, "dex_pairs": 1}
    assert dataset.judge_outcome(priceless, live) is None and dataset.undecided_for_now(priceless, live)


def test_coin_still_on_its_curve_is_read_again_after_12_hours(tmp_path, monkeypatch):
    cfg, state = _setup(tmp_path, monkeypatch, ON_CURVE, TRADING)
    logs = []
    assert watch.autolabel_scans(cfg, 24, log=logs.append) == 0 and state["reads"] == 1
    assert 11.9 * 3600 < watch._unconfirmed[MINT] - time.time() <= 12 * 3600
    for _ in range(5):                                         # the hourly passes in between cost nothing
        assert watch.autolabel_scans(cfg, 24, log=logs.append) == 0
    assert state["reads"] == 1 and dataset.read_jsonl("labels.jsonl", cfg["data_dir"]) == []
    assert sum("1 scans that could not be labeled wait for a later pass" in m for m in logs) == 6
    watch._unconfirmed[MINT] = time.time() - 1                 # 12 hours on
    assert watch.autolabel_scans(cfg, 24) == 0 and state["reads"] == 2
    assert watch._unconfirmed[MINT] > time.time() + 11.9 * 3600


def test_coin_dexscreener_no_longer_lists_waits_too(tmp_path, monkeypatch):
    cfg, state = _setup(tmp_path, monkeypatch, ON_CURVE, DELISTED)
    assert watch.autolabel_scans(cfg, 24) == 0 and watch.autolabel_scans(cfg, 24) == 0
    assert state["reads"] == 1


def test_a_missing_read_is_asked_about_at_the_next_pass(tmp_path, monkeypatch):
    for then, now in ((ON_CURVE, {"bonding_complete": None}),
                      (ON_CURVE, dict(TRADING, dex_pairs=None, txns_h24=None)),
                      (MIGRATED, {"bonding_complete": True, "liquidity_usd": None, "price_usd": None, "dex_pairs": 1})):
        cfg, state = _setup(tmp_path, monkeypatch, then, now)
        logs = []
        assert watch.autolabel_scans(cfg, 24, log=logs.append) == 0 and watch.autolabel_scans(cfg, 24, log=logs.append) == 0
        assert state["reads"] == 2 and MINT not in watch._unconfirmed and not any("wait for a later pass" in m for m in logs)


def test_the_wait_ends_in_a_label(tmp_path, monkeypatch):
    cfg, state = _setup(tmp_path, monkeypatch, ON_CURVE, TRADING)
    assert watch.autolabel_scans(cfg, 24) == 0
    state["now"] = dict(TRADING, txns_h24=0)                    # trading has stopped
    assert watch.autolabel_scans(cfg, 24) == 0 and state["reads"] == 1      # not seen yet: the coin is waiting
    watch._unconfirmed[MINT] = time.time() - 1
    events = []
    assert watch.autolabel_scans(cfg, 24, on_label=events.append) == 1 and state["reads"] == 2
    assert dataset.read_jsonl("labels.jsonl", cfg["data_dir"])[0]["outcome"] == "dead" and events[0]["outcome"] == "dead"
    assert MINT not in watch._unconfirmed


def test_scan_without_a_price_waits(tmp_path, monkeypatch):
    cfg, state = _setup(tmp_path, monkeypatch, {"bonding_complete": True, "price_usd": None},
                        {"bonding_complete": True, "liquidity_usd": 9000.0, "price_usd": 3e-06, "dex_pairs": 1})
    assert watch.autolabel_scans(cfg, 24) == 0 and watch.autolabel_scans(cfg, 24) == 0
    assert state["reads"] == 1
