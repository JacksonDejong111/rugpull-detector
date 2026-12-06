"""Strategies for the paper book. Each one is a hypothesis about what a real
coin looks like at some stage of its life. The same code runs in replay (over
recorded history) and live (fed by the watcher), so a strategy is tested on two
weeks of tape in seconds before it ever takes a live paper position.

Event stream (dicts with "kind", "t", "mint", plus fields):
  probe        t_minutes, curve (parsed bonding curve), created_at, symbol, dev_buy_sol
  scan         reason, verdict, risk, features (full scan feature dict)
  migrate      (from the feed, or inferred from a complete probe)
  label        horizon_days, outcome, price_now, liquidity_now

Strategy API:
  name
  on_event(ev, book)   decide; call book.open(...) / book.close(...)
  mark(book, t)        optional periodic hook with the current time

Pricing in the book:
  curve positions use the constant-product curve price from probes
  AMM positions use the scan's price_usd and later the label's price_now
"""

import math


CURVE_FEE = 0.0125
AMM_FEE = 0.0030
SLIPPAGE = 0.01
PRIORITY_FEE_SOL = 0.002


def curve_price_sol(sol_raised):
    """SOL per token on a standard SOL curve with sol_raised SOL in it."""
    vs = 30.0 + sol_raised
    vt = 1073.0 * 30.0 / vs  # millions of tokens
    return vs / vt / 1e6


GRAD_PRICE_SOL = curve_price_sol(85.0)


# ---------------------------------------------------------------------------
# Curve-stage strategies
# ---------------------------------------------------------------------------

class CurveMomentum:
    """The rule measured in week one: enter at the 10-minute probe when 30+
    SOL is in and rising, exit on graduation, stop, or timeout. Kept as the
    control so every other strategy is compared against the baseline."""
    name = "curve_momentum"

    def __init__(self, min_sol=30.0, stop=0.3, grad_exit=0.9, max_hold_min=120):
        self.min_sol, self.stop, self.grad_exit, self.max_hold = min_sol, stop, grad_exit, max_hold_min * 60
        self.sol_at_2m = {}

    def on_event(self, ev, book):
        if ev["kind"] != "probe":
            return
        c = ev["curve"]
        if not c or not c.get("exists") or c.get("quote") != "SOL" or c.get("mayhem"):
            return
        m = ev["mint"]
        if ev["t_minutes"] == 2 and not c.get("complete"):
            self.sol_at_2m[m] = c.get("sol_in_curve") or 0.0
            return
        if ev["t_minutes"] == 10 and not c.get("complete") and m in self.sol_at_2m and not book.has(self.name, m):
            sol = c.get("sol_in_curve") or 0.0
            if sol >= self.min_sol and sol >= self.sol_at_2m[m] * 1.05:
                book.open(self.name, m, ev["t"], curve_price_sol(sol), venue="curve",
                          stop=self.stop, grad_exit=self.grad_exit, max_hold=self.max_hold,
                          meta={"sol_in": sol, "sol_2m": self.sol_at_2m[m]})


class CurveClean(CurveMomentum):
    """Momentum plus the scanner's verdict when a scan exists: skip coins the
    scanner called HIGH RISK / AVOID or flagged as bundled >= 30%."""
    name = "curve_clean"

    def __init__(self, **kw):
        super().__init__(**kw)
        self.bad = set()

    def on_event(self, ev, book):
        if ev["kind"] == "scan":
            f = ev.get("features") or {}
            if ev.get("verdict") in ("HIGH RISK", "AVOID") or (f.get("bundled_pct") or 0) >= 30 or (f.get("dev_holding_pct") or 0) >= 10:
                self.bad.add(ev["mint"])
            return
        if ev["kind"] == "probe" and ev["mint"] in self.bad:
            return
        super().on_event(ev, book)


# ---------------------------------------------------------------------------
# Post-migration strategies (AMM positions priced in USD)
# ---------------------------------------------------------------------------

class PostDumpSurvivor:
    """Buy at the post-migration scan (20 min after migration) only if the
    coin is still above its graduation price, has a real holder base, LP is
    burned and buyers outnumber sellers. Sell at the 1-day label (or later
    horizons via LaterHorizon). This is the stage nobody has measured."""
    name = "post_dump_survivor"

    def __init__(self, min_holders=300, min_px_vs_grad=1.0, min_bs=1.2, min_liq=10000):
        self.min_holders, self.min_px, self.min_bs, self.min_liq = min_holders, min_px_vs_grad, min_bs, min_liq

    def on_event(self, ev, book):
        if ev["kind"] != "scan" or ev.get("reason") != "post-migration":
            return
        f = ev.get("features") or {}
        if (f.get("holder_count") or 0) < self.min_holders:
            return
        if (f.get("price_vs_graduation") or 0) < self.min_px:
            return
        if (f.get("buy_sell_ratio_h1") or 0) < self.min_bs:
            return
        if (f.get("liquidity_usd") or 0) < self.min_liq:
            return
        if f.get("lp_locked_pct") is not None and f["lp_locked_pct"] < 90:
            return
        if not f.get("price_usd") or book.has(self.name, ev["mint"]):
            return
        book.open(self.name, ev["mint"], ev["t"], f["price_usd"], venue="amm", horizon_days=1,
                  meta={"holders": f.get("holder_count"), "px_vs_grad": f.get("price_vs_graduation"), "verdict": ev.get("verdict")})


class VerdictLadder:
    """One strategy per verdict: buy every coin at its at-migration scan,
    sell at the 1-day label. Gives the scoring a P&L per tier, which is a
    harsher test than hit rate."""

    def __init__(self, verdict):
        self.verdict = verdict
        self.name = "ladder_" + verdict.lower().replace(" ", "_")

    def on_event(self, ev, book):
        if ev["kind"] != "scan" or ev.get("reason") != "at-migration" or ev.get("verdict") != self.verdict:
            return
        f = ev.get("features") or {}
        if not f.get("price_usd") or (f.get("liquidity_usd") or 0) < 5000 or book.has(self.name, ev["mint"]):
            return
        book.open(self.name, ev["mint"], ev["t"], f["price_usd"], venue="amm", horizon_days=1,
                  meta={"verdict": self.verdict, "holders": f.get("holder_count")})


class ShortAvoid:
    """Paper-short every AVOID at migration: profit = how far it fell by the
    1-day label. Not executable on pump.fun (no borrow), but it measures the
    scanner's false positives in P&L terms: a short that loses is a coin the
    scanner wrongly condemned."""
    name = "short_avoid"

    def on_event(self, ev, book):
        if ev["kind"] != "scan" or ev.get("reason") != "at-migration" or ev.get("verdict") != "AVOID":
            return
        f = ev.get("features") or {}
        if not f.get("price_usd") or (f.get("liquidity_usd") or 0) < 5000 or book.has(self.name, ev["mint"]):
            return
        book.open(self.name, ev["mint"], ev["t"], f["price_usd"], venue="amm", horizon_days=1, side="short",
                  meta={"holders": f.get("holder_count")})


class DayTwoSurvivor:
    """Buy anything that is still alive at its 1-day label (liquid, holding
    half its price) and sell at the 3-day label. Tests whether survivors run
    or flatline; the 3- and 7-day labels exist for this."""
    name = "day_two_survivor"

    def __init__(self, sell_horizon=3):
        self.sell_horizon = sell_horizon

    def on_event(self, ev, book):
        if ev["kind"] != "label" or ev.get("horizon_days", 1) != 1 or ev.get("outcome") != "alive":
            return
        if not ev.get("price_now") or (ev.get("liquidity_now") or 0) < 10000 or book.has(self.name, ev["mint"]):
            return
        book.open(self.name, ev["mint"], ev["t"], ev["price_now"], venue="amm", horizon_days=self.sell_horizon,
                  meta={"liq": ev.get("liquidity_now")})


class CreatorReputation(CurveMomentum):
    """Momentum rule restricted to deployers with at least one prior
    graduation (the literature's 12% vs 1.7%). Needs the creator-history
    feature; without it the strategy simply never fires, which is itself a
    measurement of coverage."""
    name = "creator_reputation"

    def __init__(self, **kw):
        super().__init__(**kw)
        self.good_creators = set()
        self.creator_of = {}

    def on_event(self, ev, book):
        if ev["kind"] == "scan":
            f = ev.get("features") or {}
            if f.get("creator") and (f.get("creator_graduated_count") or 0) >= 1:
                self.good_creators.add(f["creator"])
            return
        if ev["kind"] == "probe":
            c = ev["curve"] or {}
            if c.get("creator"):
                self.creator_of[ev["mint"]] = c["creator"]
            if self.creator_of.get(ev["mint"]) not in self.good_creators:
                return
        super().on_event(ev, book)


class NarrativeFirst:
    """Enter at the 2-minute probe when the narrative detector says this
    coin's name matches a story trending OFF the platform (Google Trends,
    CoinGecko, Reddit, HN) whose words are rare in coin names, i.e. the
    story exists and the coins have not arrived, and the curve already has
    a few SOL in it. The on-platform version of this idea (first to a burst
    of copies) was replayed on four weeks of history and lost -0.30 per SOL,
    so it is not traded; with require_offplatform=False this class becomes
    that control. Small stop, short hold: the dump, when it comes, comes by
    the 10-minute probe."""
    name = "narrative_first"

    def __init__(self, min_score=2.0, min_sol=3.0, stop=0.3, grad_exit=0.9, max_hold_min=60, require_offplatform=True):
        self.min_score, self.min_sol, self.stop, self.grad_exit, self.max_hold = min_score, min_sol, stop, grad_exit, max_hold_min * 60
        self.require_offplatform = require_offplatform

    def on_event(self, ev, book):
        if ev["kind"] != "probe" or ev.get("t_minutes") != 2:
            return
        c = ev.get("curve")
        if not c or not c.get("exists") or c.get("complete") or c.get("quote") != "SOL" or c.get("mayhem"):
            return
        narr = ev.get("narr") or {}
        if self.require_offplatform and not narr.get("narr_offplatform_terms"):
            return
        if (narr.get("narr_score") or 0) < self.min_score or book.has(self.name, ev["mint"]):
            return
        sol = c.get("sol_in_curve") or 0.0
        if sol < self.min_sol:
            return
        book.open(self.name, ev["mint"], ev["t"], curve_price_sol(sol), venue="curve",
                  stop=self.stop, grad_exit=self.grad_exit, max_hold=self.max_hold,
                  meta={"sol_in": sol, "term": narr.get("narr_term"), "score": narr.get("narr_score"),
                        "off": narr.get("narr_offplatform_terms")})


class WalletFollow:
    """Buy when a graded wallet (or a seed) buys a coin that is minutes old,
    at the curve price of that trade. Marks come from the 2/10/30-minute
    probes, so a buy at 45 s is first marked at 2:00: this measures "follow
    the wallet, sell at the next probe or the bond" against fees."""
    name = "wallet_follow"

    def __init__(self, max_age=600, stop=0.3, grad_exit=0.9, max_hold_min=30):
        self.max_age, self.stop, self.grad_exit, self.max_hold = max_age, stop, grad_exit, max_hold_min * 60

    def on_event(self, ev, book):
        if ev["kind"] != "wallet_buy" or not ev.get("price"):
            return
        if ev.get("age") is not None and ev["age"] > self.max_age:
            return
        if book.has(self.name, ev["mint"]):
            return
        book.open(self.name, ev["mint"], ev["t"], ev["price"], venue="curve", stop=self.stop, grad_exit=self.grad_exit,
                  max_hold=self.max_hold, meta={"wallet": ev.get("wallet"), "grade": ev.get("grade"), "n": ev.get("n"), "age": ev.get("age")})


def default_strategies():
    """What the live book measures now. Retired on 5 Dec 2026 after 60-176 closed
    trades each at -0.09 to -0.69 per SOL: CurveMomentum (both stops), CurveClean,
    PostDumpSurvivor, DayTwoSurvivor, every VerdictLadder, and ShortAvoid (whose
    +0.58 was a loss cap). The classes stay importable for replays."""
    return [
        NarrativeFirst(),
        WalletFollow(),
    ]


def _unique_names(strats):
    seen = {}
    for s in strats:
        base = s.name
        if base in seen:
            seen[base] += 1
            s.name = "%s_%d" % (base, seen[base])
        else:
            seen[base] = 0
    return strats


def build_default():
    strats = _unique_names(default_strategies())
    # label the stop-20 variant clearly
    for s in strats:
        if isinstance(s, CurveMomentum) and not isinstance(s, (CurveClean, CreatorReputation)) and s.stop == 0.2:
            s.name = "curve_momentum_stop20"
    return strats


def net_return(gross, venue, side="long"):
    fee = CURVE_FEE if venue == "curve" else AMM_FEE
    cost = (1 - fee - SLIPPAGE) ** 2
    if side == "short":
        # a short's loss is not capped: a coin that goes 66x against you costs 65x the stake.
        # (The cap that used to sit here turned a -0.51 line into +0.58; see docs.)
        return (1.0 - gross) * cost - (1 - cost) - (2 * PRIORITY_FEE_SOL / 0.1 if venue == "curve" else 0.0)
    return gross * cost - 1 - (2 * PRIORITY_FEE_SOL / 0.1 if venue == "curve" else 0.0)


def log1p_safe(x):
    return math.log1p(x) if x is not None and x > -1 else None
