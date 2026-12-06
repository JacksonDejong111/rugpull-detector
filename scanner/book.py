"""The paper book: positions for many strategies at once, priced from the
same event stream the strategies read. Used identically by replay (events
from disk) and live (events from the watcher).

A position is opened with a venue:
  curve  priced from later probes (constant-product price from SOL raised);
         closes on graduation (grad_exit x graduation price), stop, timeout,
         or when the curve disappears
  amm    priced from the label at the requested horizon (price_now); closes
         on that label, or at zero if the label says rugged with no price
Shorts are supported for measurement only.
"""

import json
import os
import statistics
import time

from . import strategies as S


class Book:
    def __init__(self, data_dir=None, stake=0.1, persist=True, max_open_per_strategy=20, telegram=None):
        self.data_dir = data_dir
        self.stake = stake
        self.persist = persist and data_dir is not None
        self.max_open = max_open_per_strategy
        self.telegram = telegram
        self.open_pos = {}     # (strategy, mint) -> position
        self.closed = []       # list of trade dicts
        self.by_mint = {}      # mint -> set of strategies with an open position
        if self.persist:
            self._load()

    # --- persistence -------------------------------------------------------------

    def _path(self, name):
        os.makedirs(self.data_dir, exist_ok=True)
        return os.path.join(self.data_dir, name)

    def _load(self):
        p = self._path("book_open.json")
        if os.path.exists(p):
            try:
                with open(p) as fh:
                    for pos in json.load(fh):
                        self.open_pos[(pos["strategy"], pos["mint"])] = pos
                        self.by_mint.setdefault(pos["mint"], set()).add(pos["strategy"])
            except ValueError:
                pass
        p = self._path("book_trades.jsonl")
        if os.path.exists(p):
            with open(p) as fh:
                for line in fh:
                    if line.strip():
                        try:
                            self.closed.append(json.loads(line))
                        except ValueError:
                            pass

    def _save_open(self):
        if not self.persist:
            return
        with open(self._path("book_open.json"), "w") as fh:
            json.dump(list(self.open_pos.values()), fh)

    def _record(self, trade):
        self.closed.append(trade)
        if self.persist:
            with open(self._path("book_trades.jsonl"), "a") as fh:
                fh.write(json.dumps(trade) + "\n")

    # --- positions -----------------------------------------------------------------

    def has(self, strategy, mint):
        return (strategy, mint) in self.open_pos or any(t["strategy"] == strategy and t["mint"] == mint for t in self.closed[-5000:])

    def open_count(self, strategy):
        return sum(1 for (s, _) in self.open_pos if s == strategy)

    def open(self, strategy, mint, t, price, venue, side="long", stop=None, grad_exit=0.9, max_hold=None, horizon_days=1, meta=None):
        if self.open_count(strategy) >= self.max_open or price is None or price <= 0:
            return None
        pos = {"strategy": strategy, "mint": mint, "opened_at": int(t), "entry": price, "venue": venue, "side": side,
               "stop": stop, "grad_exit": grad_exit, "max_hold": max_hold, "horizon_days": horizon_days,
               "high": price, "low": price, "meta": meta or {}}
        self.open_pos[(strategy, mint)] = pos
        self.by_mint.setdefault(mint, set()).add(strategy)
        self._save_open()
        if self.telegram:
            self.telegram.send("book %s BUY %s at %.3g (%s)" % (strategy, mint[:8], price, venue))
        return pos

    def close(self, strategy, mint, t, price, how):
        pos = self.open_pos.pop((strategy, mint), None)
        if pos is None:
            return None
        self.by_mint.get(mint, set()).discard(strategy)
        gross = (price / pos["entry"]) if pos["entry"] else 0.0
        ret = S.net_return(gross, pos["venue"], pos["side"])
        trade = dict(pos)
        trade.update({"closed_at": int(t), "exit_price": price, "gross": gross, "ret": ret, "pnl_sol": ret * self.stake,
                      "exit": how, "hold_minutes": (t - pos["opened_at"]) / 60.0,
                      "max_gain": pos["high"] / pos["entry"] - 1 if pos["entry"] else 0.0,
                      "max_drawdown": pos["low"] / pos["entry"] - 1 if pos["entry"] else 0.0})
        self._record(trade)
        self._save_open()
        if self.telegram:
            self.telegram.send("book %s SELL %s %+.0f%% (%s)" % (strategy, mint[:8], 100 * ret, how))
        return trade

    # --- pricing from events ---------------------------------------------------------

    def on_event(self, ev):
        """Update and possibly close positions from a probe, migrate or label event."""
        mint = ev["mint"]
        strats = list(self.by_mint.get(mint, ()))
        if not strats:
            return
        t = ev["t"]
        if ev["kind"] == "scan" and "pool_pump" in (ev.get("fired") or []):
            # the pool is being pumped by its owner: whatever price it prints is not one you could sell into
            for s in strats:
                pos = self.open_pos.get((s, mint))
                if pos:
                    pos["manufactured"] = True
        if ev["kind"] == "probe":
            c = ev["curve"]
            for s in strats:
                pos = self.open_pos.get((s, mint))
                if not pos or pos["venue"] != "curve":
                    continue
                if not c or not c.get("exists"):
                    self.close(s, mint, t, 0.0, "gone")
                    continue
                if c.get("complete"):
                    self.close(s, mint, t, S.GRAD_PRICE_SOL * pos["grad_exit"], "graduated")
                    continue
                price = S.curve_price_sol(c.get("sol_in_curve") or 0.0)
                pos["high"] = max(pos["high"], price)
                pos["low"] = min(pos["low"], price)
                if pos["stop"] is not None and price <= pos["entry"] * (1 - pos["stop"]):
                    self.close(s, mint, t, price, "stop")
                elif pos["max_hold"] and t - pos["opened_at"] >= pos["max_hold"]:
                    self.close(s, mint, t, price, "timeout")
        elif ev["kind"] == "migrate":
            for s in strats:
                pos = self.open_pos.get((s, mint))
                if pos and pos["venue"] == "curve":
                    self.close(s, mint, t, S.GRAD_PRICE_SOL * pos["grad_exit"], "graduated")
        elif ev["kind"] == "label":
            h = ev.get("horizon_days", 1)
            for s in strats:
                pos = self.open_pos.get((s, mint))
                if not pos or pos["venue"] != "amm" or pos["horizon_days"] != h:
                    continue
                px = ev.get("price_now")
                if px is None:
                    px = 0.0 if ev.get("outcome") in ("rugged", "dead") else pos["entry"]
                self.close(s, mint, t, px, "label_%dd_%s" % (h, ev.get("outcome")))

    def expire(self, t, max_age_days=10):
        """Close positions whose exit event never came (coin vanished from
        the feed) at a total loss, so the book cannot hide dead positions."""
        for (s, m), pos in list(self.open_pos.items()):
            if t - pos["opened_at"] > max_age_days * 86400:
                self.close(s, m, t, 0.0, "expired")

    # --- reporting -----------------------------------------------------------------------

    def summary(self, strategy=None, include_manufactured=False):
        rows = [t for t in self.closed if strategy is None or t["strategy"] == strategy]
        manufactured = sum(1 for t in rows if t.get("manufactured"))
        if not include_manufactured:
            rows = [t for t in rows if not t.get("manufactured")]
        if not rows:
            return None
        rets = [t["ret"] for t in rows]
        wins = sum(1 for r in rets if r > 0)
        streak = worst = 0
        for r in rets:
            streak = streak + 1 if r <= 0 else 0
            worst = max(worst, streak)
        exits = {}
        for t in rows:
            k = t["exit"].split("_")[0] if t["exit"].startswith("label") else t["exit"]
            exits[k] = exits.get(k, 0) + 1
        return {"n": len(rows), "hit": wins / len(rows), "ev": statistics.mean(rets), "median": statistics.median(rets),
                "p90": sorted(rets)[int(len(rets) * 0.9)], "worst_streak": worst, "exits": exits,
                "open": self.open_count(strategy) if strategy else len(self.open_pos),
                "mean_max_gain": statistics.mean(t.get("max_gain", 0) for t in rows),
                "ev_without_best": statistics.mean(sorted(rets)[:-1]) if len(rets) > 1 else None,
                "manufactured": manufactured}

    def report(self):
        names = sorted(set(t["strategy"] for t in self.closed) | set(s for s, _ in self.open_pos))
        lines = ["%-26s %5s %5s %8s %9s %8s %6s  %s" % ("strategy", "n", "hit", "EV/SOL", "EV-best", "median", "open", "exits")]
        for n in names:
            s = self.summary(n)
            if not s:
                lines.append("%-26s %5d %5s %8s %9s %8s %6d" % (n, 0, "-", "-", "-", "-", self.open_count(n)))
                continue
            lines.append("%-26s %5d %4.0f%% %+7.3f %+8.3f %+7.0f%% %6d  %s%s" % (
                n, s["n"], 100 * s["hit"], s["ev"], s["ev_without_best"] if s["ev_without_best"] is not None else 0.0,
                100 * s["median"], s["open"], ",".join("%s=%d" % kv for kv in sorted(s["exits"].items())),
                (" (+%d on manufactured prices, excluded)" % s["manufactured"]) if s["manufactured"] else ""))
        lines.append("EV-best = EV with the single best trade removed; positions on coins the pool_pump rule fired on are excluded.")
        return "\n".join(lines)


def now():
    return time.time()
