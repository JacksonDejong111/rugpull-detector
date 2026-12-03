"""End-to-end test on fixtures shaped like the live API responses seen on
2026-10-21 (DexScreener, RugCheck, GoPlus, Jupiter, raw bonding curve bytes)."""

import base64
import struct
import time

from scanner import chain, features, report, scoring

MINT = "CQa9wYG4zgC5Yr1HHfDQxiFWR3D3Ui9L7BK6wsbcpump"
CREATOR = "6xDdoKPUErCB6NZRJTxCTgJLQtMsTKbVF8Kr95p6ePGW"
CURVE = chain.bonding_curve_pda(MINT)


def fake_pubkey(seed):
    import hashlib
    return chain.b58encode(hashlib.sha256(seed.encode()).digest())


BUNDLE_A, BUNDLE_B, SNIPER_A, LATE = (fake_pubkey(x) for x in ("bundleA", "bundleB", "sniperA", "late"))


def curve_bytes(real_token_reserves, real_sol, complete=False, mayhem=False, quote_usdc=False):
    disc = bytes([23, 183, 248, 55, 96, 216, 172, 96])
    vt = chain.INITIAL_VIRTUAL_TOKEN_RESERVES - (chain.INITIAL_REAL_TOKEN_RESERVES - real_token_reserves)
    vs = chain.INITIAL_VIRTUAL_SOL_RESERVES + real_sol
    body = struct.pack("<QQQQQ", vt, vs, real_token_reserves, real_sol, chain.TOTAL_SUPPLY)
    body += bytes([1 if complete else 0]) + chain.b58decode(CREATOR) + bytes([1 if mayhem else 0, 0])
    body += chain.b58decode("EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v") if quote_usdc else bytes(32)
    body += struct.pack("<Q", 0) + bytes([0, 0]) + struct.pack("<QQ", 0, 0) + bytes([0]) + struct.pack("<QQQ", 0, 0, 0)
    return disc + body


class FakeRpc:
    def __init__(self, curve_raw):
        self.curve_raw = curve_raw
        self.calls = 0

    def call(self, method, params):
        self.calls += 1
        if method == "getAccountInfo" and params[0] == CURVE:
            return {"value": {"data": [base64.b64encode(self.curve_raw).decode(), "base64"], "owner": chain.PUMP_PROGRAM}}
        if method == "getAccountInfo" and params[0] == MINT:
            return {"value": {"owner": chain.TOKEN_2022_PROGRAM, "data": {"parsed": {"info": {
                "decimals": 6, "supply": str(chain.TOTAL_SUPPLY), "mintAuthority": None, "freezeAuthority": None,
                "extensions": [{"extension": "metadataPointer", "state": {}}]}}}}}
        if method == "getTokenLargestAccounts":
            return {"value": [
                {"address": "curveATA", "amount": str(int(chain.TOTAL_SUPPLY * 0.60)), "decimals": 6},
                {"address": "w1", "amount": str(int(chain.TOTAL_SUPPLY * 0.12)), "decimals": 6},
                {"address": "w2", "amount": str(int(chain.TOTAL_SUPPLY * 0.08)), "decimals": 6},
                {"address": "w3", "amount": str(int(chain.TOTAL_SUPPLY * 0.03)), "decimals": 6},
            ]}
        if method == "getMultipleAccounts":
            addrs = params[0]
            enc = params[1].get("encoding")
            if enc == "jsonParsed":
                out = []
                for a in addrs:
                    if a == "curveATA":
                        out.append({"data": {"parsed": {"info": {"owner": CURVE, "tokenAmount": {"amount": "0"}}}}})
                    elif a.startswith("w"):
                        out.append({"data": {"parsed": {"info": {"owner": "owner_" + a, "tokenAmount": {"amount": "0"}}}}})
                    else:  # ATA lookups for creator / early wallets
                        out.append(None)
                return {"value": out}
            out = []
            for a in addrs:
                out.append({"owner": chain.PUMP_PROGRAM} if a == CURVE else {"owner": chain.SYSTEM_PROGRAM})
            return {"value": out}
        if method == "getSignaturesForAddress":
            if params[1].get("before"):
                return []
            now = int(time.time())
            return [
                {"signature": "s4", "slot": 1009, "blockTime": now - 500, "err": None},
                {"signature": "s3", "slot": 1002, "blockTime": now - 590, "err": None},
                {"signature": "s2", "slot": 1000, "blockTime": now - 600, "err": None},
                {"signature": "s1", "slot": 1000, "blockTime": now - 600, "err": None},
            ]
        if method == "getTransaction":
            sig = params[0]
            def tx(deltas):
                post = [{"mint": MINT, "owner": o, "uiTokenAmount": {"amount": str(d)}} for o, d in deltas.items()]
                return {"meta": {"preTokenBalances": [], "postTokenBalances": post}}
            if sig == "s1":
                return tx({CREATOR: int(chain.TOTAL_SUPPLY * 0.03), BUNDLE_A: int(chain.TOTAL_SUPPLY * 0.15)})
            if sig == "s2":
                return tx({BUNDLE_B: int(chain.TOTAL_SUPPLY * 0.10)})
            if sig == "s3":
                return tx({SNIPER_A: int(chain.TOTAL_SUPPLY * 0.04)})
            return tx({LATE: int(chain.TOTAL_SUPPLY * 0.01)})
        raise AssertionError("unexpected rpc call %s" % method)


def dex_pairs_curve():
    return [{
        "chainId": "solana", "dexId": "pumpfun", "pairAddress": CURVE,
        "baseToken": {"address": MINT, "name": "Auralized", "symbol": "AURA"},
        "quoteToken": {"address": chain.SOL_MINT, "symbol": "SOL"},
        "priceNative": "0.00000004", "priceUsd": "0.000004951", "fdv": 4951.93, "marketCap": 4951.93,
        "txns": {"m5": {"buys": 3, "sells": 1}, "h1": {"buys": 40, "sells": 25}, "h6": {"buys": 40, "sells": 25}, "h24": {"buys": 40, "sells": 25}},
        "volume": {"h24": 3200.5, "h6": 3200.5, "h1": 3200.5, "m5": 120.0},
        "priceChange": {"m5": 2.1, "h1": 35.0, "h6": 35.0, "h24": 35.0},
        "pairCreatedAt": int((time.time() - 40 * 60) * 1000),
    }]


def rugcheck_curve():
    return {
        "mint": MINT, "tokenProgram": chain.TOKEN_2022_PROGRAM, "creator": CREATOR, "creatorBalance": 0,
        "token": {"mintAuthority": None, "supply": chain.TOTAL_SUPPLY, "decimals": 6, "freezeAuthority": None},
        "token_extensions": {"nonTransferable": False, "transferFeeConfig": None, "permanentDelegate": None, "transferHook": None},
        "tokenMeta": {"name": "Auralized", "symbol": "AURA", "uri": "https://m.rapidlaunch.io/m/5tMmVgQ3R", "mutable": False},
        "topHolders": [{"address": "curveATA", "amount": 1, "pct": 60.0, "owner": CURVE, "insider": False},
                       {"address": "w1", "amount": 1, "pct": 12.0, "owner": "owner_w1", "insider": True}],
        "risks": [{"name": "Low Liquidity", "value": "$246.03", "description": "x", "score": 2753, "level": "danger"}],
        "score": 2754, "score_normalised": 33, "totalMarketLiquidity": 3665.94, "totalLPProviders": 0, "totalHolders": 181,
        "price": 0.000004975, "rugged": False, "transferFee": {"pct": 0, "maxAmount": 0},
        "knownAccounts": {CURVE: {"name": "Pump Fun", "type": "AMM"}}, "graphInsidersDetected": 1, "insiderNetworks": None,
        "detectedAt": "2026-10-21T02:55:55Z", "creatorTokens": None,
        "launchpad": {"name": "Pump.Fun", "platform": "pump_fun"}, "markets": [{"marketType": "pump_fun", "lp": {"lpLockedPct": 100}}],
    }


def goplus_fixture():
    return {"mintable": {"status": "0"}, "freezable": {"status": "0"}, "metadata_mutable": {"status": "0"},
            "non_transferable": "0", "transfer_fee": {}, "holder_count": "181",
            "metadata": {"uri": "https://m.rapidlaunch.io/m/5tMmVgQ3R"}, "holders": [], "dex": []}


def test_bonding_curve_decode():
    raw = curve_bytes(real_token_reserves=int(chain.INITIAL_REAL_TOKEN_RESERVES * 0.55), real_sol=int(21.3e9))
    c = chain.get_bonding_curve(FakeRpc(raw), MINT)
    assert c["exists"] and not c["complete"]
    assert abs(c["progress_pct"] - 45.0) < 0.01
    assert c["creator"] == CREATOR
    assert c["quote"] == "SOL" and c["mayhem"] is False
    assert abs(c["sol_in_curve"] - 21.3) < 1e-6
    usdc = chain.get_bonding_curve(FakeRpc(curve_bytes(1, 0, quote_usdc=True, mayhem=True)), MINT)
    assert usdc["quote"] == "USDC" and usdc["mayhem"] is True and usdc["price_sol"] is None


def test_largest_holders_excludes_program_owned():
    rpc = FakeRpc(curve_bytes(1, 0))
    holders = chain.get_largest_holders(rpc, MINT)
    assert holders[0]["is_program_owned"] is True
    assert all(not h["is_program_owned"] for h in holders[1:])


def test_early_trades_bundles_and_snipers():
    rpc = FakeRpc(curve_bytes(1, 0))
    e = chain.early_trades(rpc, MINT, CURVE, CREATOR, chain.TOKEN_2022_PROGRAM, chain.TOTAL_SUPPLY)
    assert abs(e["creator_initial_buy_pct"] - 3.0) < 0.01
    assert abs(e["bundled_pct"] - 25.0) < 0.01 and e["bundle_wallets"] == 2
    assert abs(e["sniper_pct"] - 4.0) < 0.01 and e["sniper_wallets"] == 1
    assert e["early_still_held_pct"] == 0.0  # fake ATAs return None -> sold


def test_full_pipeline_on_curve_token():
    rpc = FakeRpc(curve_bytes(int(chain.INITIAL_REAL_TOKEN_RESERVES * 0.55), int(21.3e9)))
    raw = {
        "mint": MINT, "dexscreener": dex_pairs_curve(), "dexscreener_orders": {"orders": [], "boosts": []},
        "jupiter": {MINT: {"usdPrice": 0.0000049, "createdAt": "2026-10-21T02:55:48Z", "liquidity": 3349.6},
                    chain.SOL_MINT: {"usdPrice": 107.24}},
        "rugcheck": rugcheck_curve(), "goplus": goplus_fixture(), "pumpfun": None,
        "mint_info": chain.get_mint_info(rpc, MINT), "curve": chain.get_bonding_curve(rpc, MINT),
        "holders": chain.get_largest_holders(rpc, MINT), "creator": CREATOR, "creator_balance": 0,
        "early": chain.early_trades(rpc, MINT, CURVE, CREATOR, chain.TOKEN_2022_PROGRAM, chain.TOTAL_SUPPLY),
        "creator_age_days": 0.4, "metadata": {"name": "Auralized", "symbol": "AURA", "twitter": "https://x.com/auralized", "telegram": None, "website": None},
        "links": {"twitter": "https://x.com/auralized", "telegram": None, "website": None},
        "twitter_handle": "auralized", "twitter_status_only": False, "symbol_search": [],
    }
    f = features.build(MINT, raw)
    assert f["token_program"] == "token-2022"
    assert f["mint_authority_revoked"] and f["freeze_authority_revoked"]
    assert f["bonding_complete"] is False and abs(f["curve_progress_pct"] - 45.0) < 0.01
    assert abs(f["virtual_sol_reserves_sol"] - 51.3) < 1e-6
    assert abs(f["top1_pct"] - 12.0) < 0.01 and abs(f["top10_pct"] - 23.0) < 0.01
    assert f["holder_count"] == 181 and f["insider_pct"] == 12.0
    assert f["dev_holding_pct"] == 0.0 and f["dev_sold_all"] is True
    assert abs(f["bundled_pct"] - 25.0) < 0.01
    assert f["social_count"] == 1 and f["liquidity_usd"] == 3665.94
    assert 30 < f["age_minutes"] < 60
    s = scoring.score(f)
    ids = [r["id"] for r in s["fired"]]
    assert "bundled" in ids and "dev_sold_all" in ids and "early_buyers_exiting" in ids
    assert s["verdict"] in ("HIGH RISK", "AVOID")
    assert s["outcome_prior"] > 0.1  # 51 vSOL reached -> ~11% graduation prior before adjustments
    text = report.render({"features": f, "score": s, "sources": {"dexscreener": "ok", "pumpfun_api": "HTTPError: 403"}, "model_probability": None})
    assert "VERDICT" in text and "bundled" in text
