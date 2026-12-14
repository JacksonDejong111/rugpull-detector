"""The crowd snapshot: how much trading and how many holders a launch has at its
2-minute probe.

The owner's observation (14 Dec 2026) was that the coins that work out are the ones
with a lot of people trading them from the start. SOL in the curve, the only measure
of interest recorded until then, does not make a buy (see analysis/crowd2m.py), but
SOL in the curve is net inflow: it does not say whether 30 SOL came from three wallets
or three hundred, or how often it changed hands. This module turns two free reads into
those numbers:

  DexScreener, one call for up to 30 coins: buys, sells and USD volume of the coin's
  bonding-curve pair since it was created.
  RugCheck, one call a coin: the number of holders and the share of the tokens sold so
  far that the largest wallets hold.

Neither read uses the Solana RPC budget. PumpPortal's per-trade stream, which would also
give distinct traders, has needed a funded API key since before the trade tap was built
(see docs/HANDOFF.md), so distinct traders who have already sold are not counted here.

Record only. The watcher writes one row a coin to data/crowd.jsonl and nothing reads it
back: no rule, no strategy, no paper-trader input. A signal is measured before it is
believed (CLAUDE.md, hard rule 6).
"""

CURVE_DEX = "pumpfun"                 # DexScreener's dexId for a coin still on its bonding curve
POOL_TYPES = {"AMM", "LOCKER", "BURN", "TOKEN_ACCOUNT"}   # RugCheck account types that are not a person

NO_TRADES = {"buys": None, "sells": None, "volume_usd": None, "price_native": None, "pair_created_at": None}
NO_HOLDERS = {"holders": None, "top1_pct": None, "top10_pct": None, "top1_circ_pct": None, "top10_circ_pct": None}


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _i(v):
    f = _f(v)
    return int(f) if f is not None else None


def sold_pct(sol_in_curve):
    """Percent of the total supply sold so far on a standard SOL curve holding
    sol_in_curve SOL (30 virtual SOL against 1,073M virtual tokens, 1,000M supply)."""
    if sol_in_curve is None or sol_in_curve <= 0:
        return None
    return (1073.0 - 1073.0 * 30.0 / (30.0 + sol_in_curve)) / 1000.0 * 100.0


def trades(pairs, mint):
    """Trade counts and volume of the coin's bonding-curve pair from a DexScreener
    answer. The hour window is the coin's whole life while it is under an hour old,
    which it is at the 2-minute probe. Every value None when the pair is not listed."""
    for p in pairs or []:
        if (p.get("baseToken") or {}).get("address") != mint or p.get("dexId") != CURVE_DEX:
            continue
        tx = (p.get("txns") or {}).get("h1")
        if not isinstance(tx, dict):
            continue
        created = _f(p.get("pairCreatedAt"))
        return {"buys": _i(tx.get("buys")), "sells": _i(tx.get("sells")),
                "volume_usd": _f((p.get("volume") or {}).get("h1")),
                "price_native": _f(p.get("priceNative")),
                "pair_created_at": round(created / 1000.0, 1) if created else None}
    return dict(NO_TRADES)


def holders(report, curve_addr=None, sol_in_curve=None):
    """Holder count and concentration from a RugCheck report. `holders` is RugCheck's
    own total, which counts the curve's token account as one. The shares leave out the
    curve and any pool or locker; *_pct is of the total supply, *_circ_pct of the tokens
    sold so far (None when the SOL in the curve is unknown)."""
    if not isinstance(report, dict):
        return dict(NO_HOLDERS)
    out = dict(NO_HOLDERS)
    out["holders"] = _i(report.get("totalHolders"))
    top = report.get("topHolders")
    if not isinstance(top, list):
        return out
    known = report.get("knownAccounts") or {}
    pcts = []
    for h in top:
        owner, addr = h.get("owner"), h.get("address")
        if curve_addr and curve_addr in (owner, addr):
            continue
        if (known.get(owner) or {}).get("type") in POOL_TYPES or (known.get(addr) or {}).get("type") in POOL_TYPES:
            continue
        pcts.append(_f(h.get("pct")) or 0.0)
    pcts.sort(reverse=True)
    out["top1_pct"] = round(pcts[0], 3) if pcts else 0.0
    out["top10_pct"] = round(sum(pcts[:10]), 3)
    sold = sold_pct(sol_in_curve)
    if sold:
        out["top1_circ_pct"] = round(min(100.0, out["top1_pct"] / sold * 100.0), 2)
        out["top10_circ_pct"] = round(min(100.0, out["top10_pct"] / sold * 100.0), 2)
    return out
