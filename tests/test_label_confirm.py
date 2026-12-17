"""A label that says a coin survived must be borne out by its canonical pool."""
import base64
import json
import struct
import time

from scanner import chain, dataset, watch

MINT = "12V8r6YKnCqcCduCGa79oYZvUoMEBHc4mEALEGv6pump"
POOL = "D1FvxQLVZuZBEmH7jZ1wP4z5GADwJzekGRAqKdv2SQBV"
BASE_VAULT = "GRiwEu8LPmPFsqHvBxJKyfuVNbH9bbLxBwPhfKv3A5a6"
QUOTE_VAULT = "AEvycQuAR3wfjWMDo1uK7QNrYJojhaUpAidDUK5qD8sz"


def pool_account(mint=MINT, virtual_sol=17.584435175, size=301, quote_mint=chain.SOL_MINT):
    raw = bytearray(size)
    raw[:8] = chain.PUMPSWAP_POOL_DISCRIMINATOR
    raw[43:75] = chain.b58decode(mint)
    raw[75:107] = chain.b58decode(quote_mint)
    raw[139:171] = chain.b58decode(BASE_VAULT)
    raw[171:203] = chain.b58decode(QUOTE_VAULT)
    if size >= 253:
        struct.pack_into("<q", raw, 245, round(virtual_sol * 1e9))
    return bytes(raw)


def token_account(amount):
    return bytes(64) + struct.pack("<Q", int(amount)) + bytes(93)


def mint_account(decimals):
    return bytes(44) + bytes([decimals]) + bytes(37)


def pool_state(tokens, quote, virtual=17.584435175):
    return {"pool": POOL, "exists": True, "quote_mint": chain.SOL_MINT, "tokens": tokens, "quote": quote, "virtual_quote": virtual,
            "price_quote": (quote + virtual) / tokens}


class FakeRpc:
    """Answers getMultipleAccounts from {address: raw bytes}."""

    def __init__(self, accounts):
        self.accounts, self.seen = accounts, []

    def call(self, method, params):
        self.seen.append((method, params[0]))
        return {"value": [{"data": [base64.b64encode(self.accounts[a]).decode(), "base64"]} if a in self.accounts else None for a in params[0]]}


DRAINED = pool_state(973517388.9, 0.596)          # what 12V8r6YK held on 26 Oct 2026, a day after it was drained
LIVE = pool_state(158224063.8, 227.98)
SCAN = {"mint": MINT, "scanned_at": 1792911480, "features": {"bonding_complete": True, "price_usd": 1.872e-06}}


def quote(price, liq, pair=POOL, **kw):
    return dict({"bonding_complete": True, "price_usd": price, "liquidity_usd": liq, "sol_usd": 107.0, "pair_address": pair, "dex_pairs": 1}, **kw)


DUST = quote(8.285e-05, 80722.08)                # what DexScreener said then: 2 lamports for a few thousandths of a coin


def test_canonical_pool_is_read_in_one_call():
    assert chain.canonical_pool_pda(MINT) == POOL
    rpc = FakeRpc({POOL: pool_account(), chain.SOL_MINT: mint_account(9), BASE_VAULT: token_account(973517388.911343e6), QUOTE_VAULT: token_account(0.596104674e9)})
    p = chain.get_canonical_pool(rpc, MINT)
    assert len(rpc.seen) == 1 and rpc.seen[0][0] == "getMultipleAccounts"
    assert p["exists"] and abs(p["tokens"] - 973517388.911343) < 1 and abs(p["quote"] - 0.596104674) < 1e-9
    assert abs(p["price_quote"] * 1e9 - 18.675) < 0.01        # a drained pool still shows its virtual reserve as a price
    assert chain.get_canonical_pool(FakeRpc({}), MINT) == {"pool": POOL, "exists": False}


def test_pool_reader_refuses_what_does_not_line_up():
    v = {BASE_VAULT: token_account(5e14), QUOTE_VAULT: token_account(50e9)}

    def parse(raw, vaults=v, mint=MINT, quote=chain.SOL_MINT, decimals=9):
        return chain.parse_pool(raw, mint, quote, mint_account(decimals), vaults)
    assert parse(pool_account())["quote"] == 50.0
    assert parse(pool_account(), mint=chain.USDC_MINT) is None
    assert parse(pool_account(quote_mint=chain.USDC_MINT)) is None
    assert parse(b"x" * 301) is None
    assert parse(pool_account(), {BASE_VAULT: v[BASE_VAULT]}) is None
    assert parse(pool_account(), dict(v, **{BASE_VAULT: token_account(0)})) is None
    assert chain.parse_pool(pool_account(), MINT, chain.SOL_MINT, b"", v) is None
    assert parse(pool_account(size=243))["virtual_quote"] == 0.0      # older, shorter account
    # a USDC pool: the reserve and the virtual part are both in the quote's own 6 decimals
    p = parse(pool_account(quote_mint=chain.USDC_MINT, virtual_sol=2.516200564), quote=chain.USDC_MINT, decimals=6)
    assert p["quote"] == 50000.0 and abs(p["virtual_quote"] - 2516.200564) < 1e-6
    # mayhem-mode pools carry a virtual reserve a hair below zero; read unsigned it is 18 billion SOL
    p = parse(pool_account(virtual_sol=-0.000158232))
    assert abs(p["price_quote"] - (50.0 - 0.000158232) / 5e8) < 1e-15


def test_dust_trade_does_not_bring_a_drained_pool_back():
    assert dataset.judge_outcome(SCAN, DUST) == "alive"                       # what was written on 26 Oct
    # this coin was already drained when it was scanned, so its price cannot fall 90% further, and the
    # virtual reserve alone values an empty pool at about $2,000: "faded", with the $64 of SOL left in it recorded
    outcome, seen = dataset.confirm_outcome(SCAN, DUST, lambda m, q: DRAINED)
    assert outcome == "faded" and 2000 < seen["liquidity_usd"] < 2050 and round(seen["pool_quote_usd"]) == 64
    scan = {"mint": MINT, "features": {"bonding_complete": True, "price_usd": 8e-05}}
    outcome, seen = dataset.confirm_outcome(scan, DUST, lambda m, q: DRAINED)
    assert outcome == "rugged" and seen["price_usd"] < 3e-06 and round(seen["pool_quote_usd"]) == 64


def test_pool_that_agrees_keeps_the_label_and_supplies_the_numbers():
    scan = {"mint": MINT, "features": {"bonding_complete": True, "price_usd": 1.2e-04}}
    outcome, seen = dataset.confirm_outcome(scan, quote(1.569e-04, 48160.68), lambda m, q: LIVE)
    assert outcome == "alive" and abs(seen["price_usd"] / 1.66e-04 - 1) < 0.01 and round(seen["pool_quote_usd"]) == 24394
    outcome, _ = dataset.confirm_outcome(dict(scan, features={"bonding_complete": True, "price_usd": 1e-03}), quote(1.569e-04, 48160.68), lambda m, q: LIVE)
    assert outcome == "faded"
    outcome, _ = dataset.confirm_outcome(dict(scan, features={"bonding_complete": False, "price_usd": 5e-05}), quote(1.569e-04, 48160.68), lambda m, q: LIVE)
    assert outcome == "graduated"


def test_unsure_is_no_label():
    scan = {"mint": MINT, "features": {"bonding_complete": True, "price_usd": 8e-05}}
    elsewhere = quote(8.285e-05, 80722.08, pair="SomeRaydiumPool")
    assert dataset.confirm_outcome(scan, elsewhere, lambda m, q: DRAINED)[0] is None         # drained here, quoted as live elsewhere
    assert dataset.confirm_outcome(scan, elsewhere, lambda m, q: LIVE)[0] == "alive"
    assert dataset.confirm_outcome(scan, DUST, lambda m, q: None)[0] is None
    assert dataset.confirm_outcome(scan, DUST, lambda m, q: {"pool": POOL, "exists": False})[0] is None
    assert dataset.confirm_outcome(scan, dict(DUST, sol_usd=None), lambda m, q: LIVE)[0] is None
    assert dataset.confirm_outcome(scan, dict(DUST, sol_usd=None, pair_quote=chain.SOL_MINT, pair_quote_usd=107.0), lambda m, q: LIVE)[0] == "alive"
    # DexScreener lists no pair: the numbers are RugCheck's stored report, and the pool is the only one known
    stored = quote(8.285e-05, 80722.0823, pair=None, dex_pairs=0)
    assert dataset.confirm_outcome(scan, stored, lambda m, q: DRAINED)[0] == "rugged"
    assert dataset.confirm_outcome(scan, dict(stored, dex_pairs=None), lambda m, q: DRAINED)[0] is None   # DexScreener did not answer


def test_coins_quoted_in_another_token_are_judged_in_it():
    wbtc = "3NZ9JMVBmGAqocybic2c7LQCJScmgsAZ6vQqTDzcqmJh"
    scan = {"mint": MINT, "features": {"bonding_complete": True, "price_usd": 1e-04}}
    now = quote(9e-05, 30000.0, quote=wbtc, pair_quote=wbtc, pair_quote_usd=60000.0)
    asked = []

    def pool(tokens, btc):
        return lambda m, q: asked.append(q) or {"pool": POOL, "exists": True, "tokens": tokens, "quote": btc, "price_quote": (btc + 0.038) / tokens}
    assert dataset.confirm_outcome(scan, now, pool(2.1e8, 0.28))[0] == "alive" and asked == [wbtc]
    outcome, seen = dataset.confirm_outcome(scan, now, pool(9.9e8, 0.001))
    assert seen["price_usd"] < 3e-06 and outcome == "rugged"
    assert dataset.confirm_outcome(scan, dict(now, pair_quote_usd=None), pool(2.1e8, 0.28))[0] is None     # no price for the quote token
    assert dataset._pool_quote({"quote": "USDC"}) == (chain.USDC_MINT, 1.0)
    assert dataset._pool_quote({"quote": "SOL", "sol_usd": 60.0, "pair_quote": wbtc}) == (chain.SOL_MINT, 60.0)
    assert dataset._pool_quote({"quote": None, "pair_quote": wbtc, "pair_quote_usd": 5.0}) == (wbtc, 5.0)


def test_rugged_and_undecided_cost_no_extra_call():
    def never(m, q):
        raise AssertionError("pool read")
    scan = {"mint": MINT, "features": {"bonding_complete": True, "price_usd": 8e-05}}
    assert dataset.confirm_outcome(scan, quote(2e-06, 1900.0), never)[0] == "rugged"
    assert dataset.confirm_outcome(scan, {"bonding_complete": None}, never)[0] is None
    assert dataset.confirm_outcome({"mint": MINT, "features": {}}, {"bonding_complete": False, "txns_h24": 0}, never)[0] == "dead"


def _setup(tmp_path, monkeypatch, now_features, pool):
    scan = {"mint": MINT, "scanned_at": time.time() - 30 * 3600, "features": {"bonding_complete": True, "price_usd": 8e-05}}
    (tmp_path / "scans.jsonl").write_text(json.dumps(scan) + "\n")
    asked = {"collect": 0, "pool": 0}

    def collect(mint, cfg):
        asked["collect"] += 1
        return {}, {}

    def read(rpc, mint, quote_mint):
        asked["pool"] += 1
        if isinstance(pool[0], Exception):
            raise pool[0]
        return pool[0]
    monkeypatch.setattr(watch.sources, "collect", collect)
    monkeypatch.setattr("scanner.features.build", lambda mint, raw: dict(now_features))
    monkeypatch.setattr(watch.chain, "get_canonical_pool", read)
    monkeypatch.setattr(watch, "_unconfirmed", {})
    return str(tmp_path), asked


def test_pass_writes_the_pools_numbers_and_keeps_the_bad_quote(tmp_path, monkeypatch):
    d, asked = _setup(tmp_path, monkeypatch, DUST, [DRAINED])
    events, logs = [], []
    assert watch.autolabel_scans({"data_dir": d, "rpc": object()}, 24, on_label=events.append, log=logs.append) == 1
    row = dataset.read_jsonl("labels.jsonl", d)[0]
    assert row["outcome"] == "rugged" and row["horizon_days"] == 1 and row["pool_quote_usd"] == 63.77
    assert row["price_now"] < 3e-06 and row["quoted_price"] == 8.285e-05 and row["quoted_liquidity"] == 80722.08
    assert events[0]["price_now"] == row["price_now"] and events[0]["outcome"] == "rugged"    # the book closes at a price that exists
    assert any("quote was wrong" in m for m in logs) and asked["pool"] == 1


def test_failed_pool_read_is_retried_and_a_contradiction_waits(tmp_path, monkeypatch):
    pool = [RuntimeError("getMultipleAccounts: gave up")]
    d, asked = _setup(tmp_path, monkeypatch, dict(DUST, pair_address="SomeRaydiumPool"), pool)
    cfg = {"data_dir": d, "rpc": object()}
    assert watch.autolabel_scans(cfg, 24) == 0 and dataset.read_jsonl("labels.jsonl", d) == []
    pool[0] = DRAINED
    assert watch.autolabel_scans(cfg, 24) == 0 and asked == {"collect": 2, "pool": 2}        # asked again straight away
    assert watch.autolabel_scans(cfg, 24) == 0 and asked == {"collect": 2, "pool": 2}        # now in doubt: no calls for 12 hours
    assert 0 < watch._unconfirmed[MINT] - time.time() <= 12 * 3600
    watch._unconfirmed[MINT] = time.time() - 1
    pool[0] = LIVE
    assert watch.autolabel_scans(cfg, 24) == 1 and dataset.read_jsonl("labels.jsonl", d)[0]["outcome"] == "alive"


def test_coin_without_a_pump_fun_pool_is_left_alone_for_a_week(tmp_path, monkeypatch):
    d, asked = _setup(tmp_path, monkeypatch, DUST, [{"pool": POOL, "exists": False}])
    logs = []
    assert watch.autolabel_scans({"data_dir": d, "rpc": object()}, 24, log=logs.append) == 0
    assert watch._unconfirmed[MINT] - time.time() > 6 * 86400 and any("no pump.fun pool" in m for m in logs)
    assert dataset.read_jsonl("labels.jsonl", d) == []


def test_later_horizons_are_confirmed_too(tmp_path, monkeypatch):
    d, asked = _setup(tmp_path, monkeypatch, DUST, [DRAINED])
    scan = json.loads((tmp_path / "scans.jsonl").read_text())
    scan["scanned_at"] = time.time() - 4 * 86400
    (tmp_path / "scans.jsonl").write_text(json.dumps(scan) + "\n")
    dataset.add_label(MINT, "alive", "", d)
    assert watch.autolabel_scans({"data_dir": d, "rpc": object()}, 24) == 1
    row = dataset.labels_by_horizon(d)[MINT][3]
    assert row["outcome"] == "rugged" and row["pool_quote_usd"] == 63.77


def test_features_name_the_pool_they_were_read_from():
    from scanner import features
    pair = {"chainId": "solana", "dexId": "pumpswap", "pairAddress": POOL, "baseToken": {"address": MINT}, "priceUsd": "0.00001", "priceNative": "0.0000001",
            "quoteToken": {"address": chain.SOL_MINT, "symbol": "SOL"}, "liquidity": {"usd": 9000}}
    f = features.build(MINT, {"dexscreener": [pair]})
    assert f["pair_address"] == POOL and f["dex_pairs"] == 1 and f["pair_quote"] == chain.SOL_MINT and abs(f["pair_quote_usd"] - 100) < 1e-6
    assert features.build(MINT, {"dexscreener": []})["dex_pairs"] == 0 and features.build(MINT, {})["dex_pairs"] is None
