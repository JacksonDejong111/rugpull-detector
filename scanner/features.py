"""Turn raw source data into one flat feature dict.

Every feature is None when no source could provide it. Percentages are 0-100.
Where several sources overlap, chain data wins, then RugCheck, then GoPlus,
then DexScreener.
"""

import re
import time
from datetime import datetime, timezone

from . import chain

PUMP_MINT_AUTHORITY = "TSLvdd1pWpHVjahSpsvCXUbgwsL3JAcvokwaKt1eokM"


def _f(v):
    try:
        if v is None or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _i(v):
    try:
        if v is None or v == "":
            return None
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _parse_iso(s):
    if not s:
        return None
    s = s.replace("Z", "+00:00")
    m = re.match(r"^(.*\.\d{6})\d+(.*)$", s)  # python < 3.11 rejects 9-digit fractions
    if m:
        s = m.group(1) + m.group(2)
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def _pick_pairs(raw, mint):
    pairs = [p for p in (raw.get("dexscreener") or []) if (p.get("baseToken") or {}).get("address") == mint]
    with_liq = [p for p in pairs if (p.get("liquidity") or {}).get("usd") is not None]
    main = None
    if with_liq:
        main = max(with_liq, key=lambda p: p["liquidity"]["usd"] or 0)
    else:
        priced = [p for p in pairs if p.get("priceUsd")]
        if priced:
            main = max(priced, key=lambda p: _f(p.get("marketCap")) or 0)
        elif pairs:
            main = pairs[0]
    curve_pair = next((p for p in pairs if p.get("dexId") == "pumpfun" and p.get("priceUsd")), None)
    amm_pair = next((p for p in sorted(pairs, key=lambda p: -((p.get("liquidity") or {}).get("usd") or 0)) if p.get("dexId") == "pumpswap"), None)
    return pairs, main, curve_pair, amm_pair


def build(mint, raw):
    f = {"mint": mint, "scanned_at": int(time.time())}
    now = time.time()

    rc = raw.get("rugcheck") or {}
    rcs = raw.get("rugcheck_summary") or {}
    gp = raw.get("goplus") or {}
    mi = raw.get("mint_info") or {}
    curve = raw.get("curve") or {}
    pf = raw.get("pumpfun") or {}
    st = raw.get("solanatracker") or {}
    jup_all = raw.get("jupiter") or {}
    jup = jup_all.get(mint) or {}
    sol_usd = _f((jup_all.get(chain.SOL_MINT) or {}).get("usdPrice"))

    pairs, main, curve_pair, amm_pair = _pick_pairs(raw, mint)
    base = (main or {}).get("baseToken") or {}

    # --- identity ---
    meta = rc.get("tokenMeta") or {}
    f["name"] = (base.get("name") or meta.get("name") or (raw.get("metadata") or {}).get("name") or pf.get("name") or "").strip() or None
    f["symbol"] = (base.get("symbol") or meta.get("symbol") or (raw.get("metadata") or {}).get("symbol") or pf.get("symbol") or "").strip() or None
    f["is_pump_token"] = bool(mint.endswith("pump") or curve.get("exists") or (rc.get("launchpad") or {}).get("platform") == "pump_fun")
    f["token_program"] = mi.get("token_program") or ("token-2022" if rc.get("tokenProgram") == chain.TOKEN_2022_PROGRAM else ("spl-token" if rc.get("tokenProgram") else None))
    f["decimals"] = mi.get("decimals") or (rc.get("token") or {}).get("decimals") or 6
    supply_raw = mi.get("supply") or _i((rc.get("token") or {}).get("supply")) or curve.get("token_total_supply")
    f["supply"] = supply_raw / (10 ** f["decimals"]) if supply_raw else None

    # --- contract ---
    if mi:
        f["mint_authority_revoked"] = mi.get("mint_authority") in (None, "")
        f["freeze_authority_revoked"] = mi.get("freeze_authority") in (None, "")
    elif rc.get("token"):
        f["mint_authority_revoked"] = not rc["token"].get("mintAuthority")
        f["freeze_authority_revoked"] = not rc["token"].get("freezeAuthority")
    elif gp:
        f["mint_authority_revoked"] = (gp.get("mintable") or {}).get("status") == "0"
        f["freeze_authority_revoked"] = (gp.get("freezable") or {}).get("status") == "0"
    else:
        f["mint_authority_revoked"] = None
        f["freeze_authority_revoked"] = None

    ext = rc.get("token_extensions") or {}
    f["transfer_fee_pct"] = mi.get("transfer_fee_pct")
    if f["transfer_fee_pct"] is None:
        tf = rc.get("transferFee") or {}
        f["transfer_fee_pct"] = _f(tf.get("pct")) if tf else None
    if f["transfer_fee_pct"] is None and gp:
        cur = ((gp.get("transfer_fee") or {}).get("current_fee_rate") or {})
        f["transfer_fee_pct"] = (_f(cur.get("fee_rate")) or 0) / 100.0 if cur else (0.0 if gp.get("transfer_fee") == {} else None)
    f["has_permanent_delegate"] = mi.get("has_permanent_delegate") if mi else (bool(ext.get("permanentDelegate")) if ext else None)
    f["non_transferable"] = mi.get("non_transferable") if mi else (ext.get("nonTransferable") if ext else (gp.get("non_transferable") == "1" if gp else None))
    f["has_transfer_hook"] = mi.get("has_transfer_hook") if mi else (bool(ext.get("transferHook")) if ext else None)
    if meta:
        f["metadata_mutable"] = meta.get("mutable")
    elif gp:
        f["metadata_mutable"] = (gp.get("metadata_mutable") or {}).get("status") == "1"
    else:
        f["metadata_mutable"] = None

    # --- rugcheck aggregate ---
    risks = rc.get("risks") if rc else rcs.get("risks")
    f["rugcheck_score_normalised"] = rc.get("score_normalised") if rc else rcs.get("score_normalised")
    f["rugcheck_risks"] = [r.get("name") for r in (risks or [])] if risks is not None else None
    f["rugcheck_danger_count"] = sum(1 for r in (risks or []) if (r.get("level") or "").lower() == "danger") if risks is not None else None
    f["rugcheck_danger_names"] = [r.get("name") or "" for r in (risks or []) if (r.get("level") or "").lower() == "danger"] if risks is not None else None
    f["rugcheck_rugged"] = rc.get("rugged") if rc else None
    f["copycat_flag"] = any("copycat" in (r.get("name") or "").lower() for r in (risks or [])) if risks is not None else None

    # narrative detector (watcher only: needs the live launch feed to count name bursts)
    narr = raw.get("narrative") or {}
    f["narr_term"] = narr.get("narr_term")
    f["narr_position"] = narr.get("narr_position")
    f["narr_first"] = narr.get("narr_first") if narr else None
    f["narr_score"] = narr.get("narr_score")
    f["narr_offplatform_terms"] = narr.get("narr_offplatform_terms") or []
    f["narr_offplatform"] = bool(narr.get("narr_offplatform_terms")) if narr else None

    # --- lifecycle ---
    created = None
    if curve_pair and curve_pair.get("pairCreatedAt"):
        created = curve_pair["pairCreatedAt"] / 1000.0
    if pf.get("created_timestamp"):
        created = created or pf["created_timestamp"] / 1000.0
    if (raw.get("early") or {}).get("creation_time"):
        created = created or raw["early"]["creation_time"]
    if jup.get("createdAt"):
        created = created or _parse_iso(jup["createdAt"])
    if created is None and pairs:
        cands = [p["pairCreatedAt"] / 1000.0 for p in pairs if p.get("pairCreatedAt")]
        created = min(cands) if cands else None
    if created is None and rc.get("detectedAt"):
        created = _parse_iso(rc["detectedAt"])
    f["created_at"] = int(created) if created else None
    f["age_minutes"] = (now - created) / 60.0 if created else None

    if curve.get("exists"):
        f["bonding_complete"] = bool(curve.get("complete"))
        f["curve_progress_pct"] = 100.0 if curve.get("complete") else curve.get("progress_pct")
    elif amm_pair:
        f["bonding_complete"] = True
        f["curve_progress_pct"] = 100.0
    elif pf.get("complete") is not None:
        f["bonding_complete"] = bool(pf["complete"])
        f["curve_progress_pct"] = 100.0 if pf["complete"] else None
    elif main and main.get("dexId") == "pumpfun":
        f["bonding_complete"] = False
        f["curve_progress_pct"] = None
    elif main and (main.get("liquidity") or {}).get("usd"):
        f["bonding_complete"] = True
        f["curve_progress_pct"] = 100.0
    else:
        f["bonding_complete"] = None
        f["curve_progress_pct"] = None

    f["quote"] = curve.get("quote")
    f["virtual_sol_reserves_sol"] = (curve.get("virtual_quote_reserves") / 1e9) if (curve.get("exists") and curve.get("quote") == "SOL" and not f["bonding_complete"]) else None
    f["sol_in_curve"] = curve.get("sol_in_curve") if curve.get("exists") and curve.get("quote") == "SOL" else None
    f["is_mayhem_mode"] = curve.get("mayhem") if curve.get("exists") else None
    f["is_holder_reward"] = curve.get("is_holder_reward") if curve.get("exists") else None
    f["pool_type"] = (main or {}).get("dexId") if f["bonding_complete"] else "pumpfun"
    f["pair_address"] = (main or {}).get("pairAddress")      # the pool the price and liquidity below are read from
    f["pair_quote"] = ((main or {}).get("quoteToken") or {}).get("address")
    native = _f((main or {}).get("priceNative"))
    f["pair_quote_usd"] = _f(main.get("priceUsd")) / native if (native and _f(main.get("priceUsd"))) else None
    f["dex_pairs"] = len(pairs) if raw.get("dexscreener") is not None else None   # 0 = DexScreener answered and lists none
    f["migrated_minutes_ago"] = (now - amm_pair["pairCreatedAt"] / 1000.0) / 60.0 if (amm_pair and amm_pair.get("pairCreatedAt")) else None

    f["koth_reached"] = bool(pf.get("king_of_the_hill_timestamp")) if "king_of_the_hill_timestamp" in pf else None
    f["is_live"] = pf.get("is_currently_live") if "is_currently_live" in pf else None
    f["reply_count"] = pf.get("reply_count") if "reply_count" in pf else None
    f["nsfw"] = pf.get("nsfw") if "nsfw" in pf else None

    # --- market ---
    f["price_usd"] = _f((main or {}).get("priceUsd")) or _f(jup.get("usdPrice")) or _f(rc.get("price"))
    if main and (main.get("quoteToken") or {}).get("symbol") == "SOL":
        f["price_sol"] = _f(main.get("priceNative"))
    elif f["price_usd"] and sol_usd:
        f["price_sol"] = f["price_usd"] / sol_usd
    elif not f["bonding_complete"]:
        f["price_sol"] = curve.get("price_sol")
    else:
        f["price_sol"] = None
    f["market_cap_usd"] = _f((main or {}).get("marketCap")) or _f((main or {}).get("fdv"))
    if f["market_cap_usd"] is None and f["price_usd"] and f["supply"]:
        f["market_cap_usd"] = f["price_usd"] * f["supply"]
    liq = (main or {}).get("liquidity") or {}
    f["liquidity_usd"] = _f(liq.get("usd"))
    if f["liquidity_usd"] is None:
        f["liquidity_usd"] = _f(rc.get("totalMarketLiquidity")) if rc else None
    if f["liquidity_usd"] is None and f["sol_in_curve"] is not None and sol_usd:
        f["liquidity_usd"] = f["sol_in_curve"] * sol_usd
    if f["liquidity_usd"] is None and jup.get("liquidity") is not None:
        f["liquidity_usd"] = _f(jup.get("liquidity"))
    f["liq_to_mcap"] = (f["liquidity_usd"] / f["market_cap_usd"]) if (f["liquidity_usd"] is not None and f["market_cap_usd"]) else None

    vol = (main or {}).get("volume") or {}
    tx = (main or {}).get("txns") or {}
    pc = (main or {}).get("priceChange") or {}
    for w in ("m5", "h1", "h6", "h24"):
        f["vol_" + w] = _f(vol.get(w)) if main else None
        b, s = (tx.get(w) or {}).get("buys"), (tx.get(w) or {}).get("sells")
        f["buys_" + w] = _i(b) if main else None
        f["sells_" + w] = _i(s) if main else None
        f["txns_" + w] = (f["buys_" + w] or 0) + (f["sells_" + w] or 0) if main and (b is not None or s is not None) else None
        f["price_change_" + w] = _f(pc.get(w)) if main else None
    if f["price_change_h24"] is None and jup.get("priceChange24h") is not None:
        f["price_change_h24"] = _f(jup["priceChange24h"])
    f["buy_sell_ratio_h1"] = (f["buys_h1"] / max(f["sells_h1"] or 0, 1)) if f["buys_h1"] is not None else None
    f["vol_to_mcap_h24"] = (f["vol_h24"] / f["market_cap_usd"]) if (f["vol_h24"] is not None and f["market_cap_usd"]) else None
    f["price_vs_graduation"] = None
    if f["bonding_complete"] and f["price_sol"] and not f["is_mayhem_mode"] and (curve.get("quote") in (None, "SOL")) and (f["supply"] is None or abs(f["supply"] - 1e9) < 1e7):
        f["price_vs_graduation"] = f["price_sol"] / chain.GRADUATION_PRICE_SOL

    # dexscreener paid marketing
    orders = raw.get("dexscreener_orders") or {}
    if raw.get("dexscreener_orders") is not None:
        f["dex_paid"] = any(o.get("type") == "tokenProfile" and o.get("status") == "approved" for o in orders.get("orders", []))
        f["dex_cto"] = any(o.get("type") == "communityTakeover" and o.get("status") == "approved" for o in orders.get("orders", []))
        f["boosts_total"] = sum(_i(b.get("amount")) or 0 for b in orders.get("boosts", []))
    else:
        f["dex_paid"] = f["dex_cto"] = f["boosts_total"] = None

    # --- holders ---
    f["holder_count"] = rc.get("totalHolders") if rc else None
    if f["holder_count"] is None and gp.get("holder_count"):
        f["holder_count"] = _i(gp["holder_count"])
    if f["holder_count"] is None and raw.get("helius_holder_count") is not None:
        f["holder_count"] = raw["helius_holder_count"]
    if f["holder_count"] is None and st.get("holders") is not None:
        f["holder_count"] = _i(st["holders"])

    top1 = top10 = top20 = None
    # Percentages are of total supply (how vendors quote them). While the coin
    # is on the curve most of the supply sits in the curve, so a second view
    # over circulating supply (tokens sold so far) is kept as *_circ_pct.
    circulating = None
    if curve.get("exists") and not f["bonding_complete"] and not curve.get("mayhem") and curve.get("real_token_reserves") is not None:
        circulating = max(1, chain.INITIAL_REAL_TOKEN_RESERVES - curve["real_token_reserves"])  # tokens sold so far
    holders = raw.get("holders") or []
    if holders and supply_raw:
        wallets = [h for h in holders if not h["is_program_owned"]]
        pcts = sorted([h["amount"] / supply_raw * 100 for h in wallets], reverse=True)
        top1 = pcts[0] if pcts else 0.0
        top10 = sum(pcts[:10])
        top20 = sum(pcts[:20])
    elif rc.get("topHolders"):
        known = rc.get("knownAccounts") or {}
        curve_addr = curve.get("bonding_curve")
        amm_types = {"AMM", "LOCKER", "BURN", "TOKEN_ACCOUNT"}
        pcts = []
        for h in rc["topHolders"]:
            owner = h.get("owner") or h.get("address")
            if owner == curve_addr or (known.get(owner) or {}).get("type") in amm_types or (known.get(h.get("address")) or {}).get("type") in amm_types:
                continue
            pcts.append(_f(h.get("pct")) or 0.0)
        pcts.sort(reverse=True)
        top1 = pcts[0] if pcts else 0.0
        top10 = sum(pcts[:10])
        top20 = sum(pcts[:20])
    elif gp.get("holders"):
        pcts = sorted([(_f(h.get("percent")) or 0) * 100 for h in gp["holders"] if not (h.get("tag") or "").lower().startswith(("pump", "raydium", "orca", "meteora"))], reverse=True)
        top1 = pcts[0] if pcts else 0.0
        top10 = sum(pcts[:10])
    if (st.get("risk") or {}).get("top10") is not None:
        top10 = top10 if top10 is not None else _f(st["risk"]["top10"])
    f["top1_pct"], f["top10_pct"], f["top20_pct"] = top1, top10, top20
    if circulating and top10 is not None and supply_raw:
        f["top10_circ_pct"] = min(100.0, top10 * supply_raw / circulating)
        f["top1_circ_pct"] = min(100.0, (top1 or 0) * supply_raw / circulating)
    else:
        f["top10_circ_pct"] = f["top1_circ_pct"] = None

    insider = None
    if rc.get("topHolders"):
        insider = sum((_f(h.get("pct")) or 0) for h in rc["topHolders"] if h.get("insider"))
    # rc["insiderNetworks"][*].currentHolding exists but its units were never
    # confirmed live, so only the per-holder insider flags are used above.
    if insider is None and (st.get("risk") or {}).get("insiders"):
        insider = _f(st["risk"]["insiders"].get("totalPercentage"))
    f["insider_pct"] = insider
    f["insider_networks"] = rc.get("graphInsidersDetected") if rc else None

    lp = None
    if rc:
        for m in rc.get("markets") or []:
            if m.get("marketType") and m["marketType"] != "pump_fun" and (m.get("lp") or {}).get("lpLockedPct") is not None:
                lp = _f(m["lp"]["lpLockedPct"]) if lp is None else max(lp, _f(m["lp"]["lpLockedPct"]) or 0)
    if lp is None and rcs.get("lpLockedPct") is not None and f["bonding_complete"]:
        lp = _f(rcs["lpLockedPct"])
    if lp is None and f["bonding_complete"] and gp.get("dex"):
        burns = [_f(d.get("burn_percent")) for d in gp["dex"] if d.get("burn_percent") is not None]
        lp = max(burns) if burns else None
    f["lp_locked_pct"] = lp
    f["lp_providers"] = rc.get("totalLPProviders") if rc else None

    # --- dev / creator ---
    creator = raw.get("creator")
    f["creator"] = creator
    dev_pct = None
    if raw.get("creator_balance") is not None and supply_raw:
        dev_pct = raw["creator_balance"] / supply_raw * 100
    elif rc.get("creatorBalance") is not None and supply_raw and rc.get("creator") not in (None, PUMP_MINT_AUTHORITY):
        dev_pct = (_i(rc["creatorBalance"]) or 0) / supply_raw * 100
    elif (st.get("risk") or {}).get("dev"):
        dev_pct = _f(st["risk"]["dev"].get("percentage"))
    f["dev_holding_pct"] = dev_pct

    early = raw.get("early") or {}
    f["dev_initial_buy_pct"] = early.get("creator_initial_buy_pct")
    if dev_pct is not None and f["dev_initial_buy_pct"] is not None:
        f["dev_sold_all"] = (f["dev_initial_buy_pct"] > 0.1 and dev_pct < 0.05)
        f["dev_sold_pct"] = max(0.0, 100 - dev_pct / f["dev_initial_buy_pct"] * 100) if f["dev_initial_buy_pct"] > 0 else None
    else:
        f["dev_sold_all"] = None
        f["dev_sold_pct"] = None

    f["bundled_pct"] = early.get("bundled_pct")
    f["bundle_wallets"] = early.get("bundle_wallets")
    f["early_wallets"] = early.get("early_wallets") or None      # first buyers, for the wallet grader
    wf = raw.get("wallets") or {}
    f["early_wallet_grade_max"] = wf.get("early_wallet_grade_max")
    f["early_wallet_graded_n"] = wf.get("early_wallet_graded_n") if wf else None
    f["early_serial_losers"] = wf.get("early_serial_losers") if wf else None
    f["early_watched_wallets"] = wf.get("early_watched_wallets") if wf else None
    f["sniper_pct"] = early.get("sniper_pct")
    f["sniper_wallets"] = early.get("sniper_wallets")
    f["early_still_held_pct"] = early.get("early_still_held_pct")
    # entity resolution and trade routing (new in v2)
    f["payer_linked_pct"] = early.get("payer_linked_pct")
    f["payer_linked_wallets"] = early.get("payer_linked_wallets")
    f["direct_buy_share"] = early.get("direct_buy_share")
    fc = raw.get("funder_clusters") or {}
    f["funder_linked_pct"] = fc.get("funder_linked_pct")
    f["funder_clusters"] = fc.get("funder_clusters")
    f["largest_cluster_pct"] = fc.get("largest_cluster_pct")
    linked = [v for v in (f["bundled_pct"], f["payer_linked_pct"], f["funder_linked_pct"]) if v is not None]
    f["entity_linked_pct"] = max(linked) if linked else None   # best available estimate of one-entity supply
    strisk = st.get("risk") or {}
    if f["bundled_pct"] is None and strisk.get("bundlers"):
        f["bundled_pct"] = _f(strisk["bundlers"].get("totalPercentage"))
    if f["sniper_pct"] is None and strisk.get("snipers"):
        f["sniper_pct"] = _f(strisk["snipers"].get("totalPercentage"))

    sigs = early.get("total_signatures_seen")
    if sigs and f["sol_in_curve"] and f["sol_in_curve"] >= 3:
        f["trades_per_sol"] = sigs / f["sol_in_curve"]
    elif f["txns_h24"] and f["sol_in_curve"] and f["sol_in_curve"] >= 3 and f["age_minutes"] is not None and f["age_minutes"] < 1440:
        f["trades_per_sol"] = f["txns_h24"] / f["sol_in_curve"]
    else:
        f["trades_per_sol"] = None

    ct = rc.get("creatorTokens") if rc else None
    if isinstance(ct, list):
        f["creator_token_count"] = len(ct)
        f["creator_graduated_count"] = None
        f["creator_rugged_count"] = None
    else:
        f["creator_token_count"] = None
        f["creator_graduated_count"] = None
        f["creator_rugged_count"] = None
    ch = raw.get("creator_history") or {}
    if ch:
        # creates seen in the newest reads, excluding this launch; a lower bound for busy wallets
        f["creator_token_count"] = max(0, (ch.get("creator_creates_seen") or 0) - 1)
        f["creator_signatures"] = ch.get("creator_signatures")
        f["creator_history_complete"] = ch.get("creator_history_complete")
    dep = raw.get("solanatracker_deployer") or {}
    if dep.get("data") is not None:
        rows = [r for r in dep["data"] if r.get("mint") != mint]
        f["creator_token_count"] = dep.get("total", len(rows)) - (1 if dep.get("total") else 0)
        f["creator_graduated_count"] = sum(1 for r in rows if (_f((r.get("launchpad") or {}).get("curvePercentage")) or 0) >= 100 or (r.get("market") and "pumpfun" not in r.get("market", "")))
        f["creator_rugged_count"] = sum(1 for r in rows if (_f(r.get("liquidityUsd")) or 0) < 1000 and (_f(r.get("marketCapUsd")) or 0) < 5000)
    f["creator_wallet_age_days"] = raw.get("creator_age_days")

    # --- socials ---
    links = raw.get("links") or {}
    f["twitter"], f["telegram"], f["website"] = links.get("twitter"), links.get("telegram"), links.get("website")
    socials_known = raw.get("metadata") is not None or bool(pf) or any(p.get("info") for p in (raw.get("dexscreener") or []))
    f["social_count"] = sum(1 for k in ("twitter", "telegram", "website") if links.get(k)) if socials_known else None
    f["twitter_is_single_post"] = raw.get("twitter_status_only") if links.get("twitter") else None
    web = raw.get("website") or {}
    f["website_reachable"] = web.get("reachable") if web else None
    reg = _parse_iso(web.get("registered")) if web.get("registered") else None
    f["website_domain_age_days"] = (now - reg) / 86400.0 if reg else None
    tg = raw.get("telegram") or {}
    f["telegram_members"] = tg.get("members") if tg else None
    xa = raw.get("x_account") or {}
    xc = _parse_iso(xa.get("created_at")) if xa.get("created_at") else None
    f["twitter_account_age_days"] = (now - xc) / 86400.0 if xc else None
    f["twitter_followers"] = xa.get("followers") if xa else None
    f["twitter_mentions_token"] = xa.get("mentions_token") if xa else None

    sym = (f["symbol"] or "").lower()
    search = raw.get("symbol_search")
    if search is not None and sym:
        addrs = set()
        for p in search:
            bt = p.get("baseToken") or {}
            if p.get("chainId") == "solana" and (bt.get("symbol") or "").strip().lower() == sym and bt.get("address") != mint:
                addrs.add(bt.get("address"))
        f["same_symbol_pairs"] = len(addrs)
    else:
        f["same_symbol_pairs"] = None

    # --- context for training ---
    dt = datetime.fromtimestamp(now, tz=timezone.utc)
    f["hour_utc"] = dt.hour
    f["weekday"] = dt.weekday()
    f["sol_usd"] = sol_usd
    return f
