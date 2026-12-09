"""Paper trading: run the entry rule on live scans, fill at the live curve
price with modeled slippage, track every open position against the real
on-chain curve, and book the exit the moment the stop or the graduation
event fires. No wallet, no keys, no extra RPC beyond one batched curve read
per tick for open positions.

Entry flow (independent of the scanner's scan budget):
  1. every 2-minute probe with >= watch_min_sol (10) SOL raised makes the coin
     a paper candidate (the scanner may or may not full-scan it)
  2. at the 10-minute mark the trader does its own reads: the curve (one
     call) and the 20 largest token accounts (two calls), then applies
       SOL raised >= min_sol (30)
       SOL raised rising since the 2-minute probe (no stalled curves)
       top-10 wallets hold < max_top10_circ (60) % of what has been sold
       verdict, if a full scan exists for the coin, in allowed_verdicts;
       hard flags from that scan (bundled >= 30%, dev >= 10%) block entry
       not Mayhem, SOL-quoted, not already graduated
  3. open positions are re-read every exit_tick (5) seconds by a separate
     thread on its own RPC endpoint (default: the public one, 100 req/10 s,
     plenty for a handful of positions), so stops fire within seconds, not
     once per scanner tick.

Exit rules:
  stop:        curve price <= entry * (1 - stop_loss)        -> sell at the live price minus slippage
  graduation:  curve complete                                -> sell at graduation price * grad_exit_discount
  timeout:     open longer than max_hold_minutes             -> sell at the live price
  gone:        curve account disappeared                     -> total loss

Fill model: buys and sells move the constant-product curve by the stake, and
pay the 1.25% curve fee plus a priority-fee estimate each way. That is the
optimistic side of reality (no competing bots in the same slot); the point of
paper mode is to compare it with the backtest, not to flatter it.
"""

import json
import os
import threading
import time

from . import chain, dataset

CURVE_FEE = 0.0125
PRIORITY_FEE_SOL = 0.002   # per transaction, tip + base fee, typical for landing on a busy curve


def _log(msg):
    print(time.strftime("%H:%M:%S"), "paper:", msg, flush=True)


def buy_quote(curve, sol_in):
    """Tokens received for sol_in SOL on a pump.fun curve (constant product on
    virtual reserves, fee taken from the SOL side)."""
    vs = curve["virtual_quote_reserves"]
    vt = curve["virtual_token_reserves"]
    lamports = int(sol_in * (1 - CURVE_FEE) * 1e9)
    tokens = vt * lamports // (vs + lamports)
    return tokens


def sell_quote(curve, tokens):
    """SOL received for selling tokens back into the curve."""
    vs = curve["virtual_quote_reserves"]
    vt = curve["virtual_token_reserves"]
    lamports = vs * tokens // (vt + tokens)
    return lamports * (1 - CURVE_FEE) / 1e9


class PaperTrader:
    def __init__(self, data_dir, stake_sol=0.1, min_sol=30.0, max_top10_circ=60.0, min_buy_sell=1.2,
                 allowed_verdicts=("RELATIVELY CLEAN", "SPECULATIVE"), entry_check_minutes=(10,),
                 stop_loss=0.30, grad_exit_discount=0.9, max_hold_minutes=120, max_open=5, max_daily_sol=3.0,
                 halt_after_losses=20, telegram=None, watch_min_sol=10.0, entry_minutes=10.0, exit_tick=5.0,
                 exit_rpc=None, entry_rpc=None, max_bundled=30.0, max_dev=10.0, mode="narrative", narr_min_score=2.0):
        self.data_dir = data_dir
        # mode: "narrative" enters at the 2-minute probe when the name matches a live off-platform story
        # (the one entry rule still under test; the "7 bonds in 65 vs 2.5 expected" reading that put it
        # here did not survive the 8 Dec audit of probe timing, see docs/HANDOFF.md);
        # "curve" is the retired 10-minute momentum rule (93 trades, -0.09 per SOL), kept for replays.
        self.mode = mode
        self.narr_min_score = narr_min_score
        self.stake = stake_sol
        self.min_sol = min_sol
        self.max_top10_circ = max_top10_circ
        self.min_buy_sell = min_buy_sell
        self.allowed = set(allowed_verdicts)
        self.entry_checks = set(float(x) for x in entry_check_minutes)
        self.watch_min_sol = watch_min_sol
        self.entry_minutes = entry_minutes
        self.exit_tick = exit_tick
        self.exit_rpc = exit_rpc      # chain.Rpc used by the exit thread
        self.entry_rpc = entry_rpc    # chain.Rpc used for the 10-minute reads
        self.max_bundled = max_bundled
        self.max_dev = max_dev
        self.read_curves = chain.get_bonding_curves      # (rpc, mints) -> {mint: curve}; overridable for tests
        self.read_holders = chain.get_largest_holders    # (rpc, mint) -> [holder]
        self.candidates = {}          # mint -> {"created_at", "sol_at_2m", "symbol"}
        self.scan_info = {}           # mint -> {"verdict", "bundled", "dev"} from any full scan seen
        self._lock = threading.RLock()
        self._exit_thread = None
        self._stop = threading.Event()
        self.stop_loss = stop_loss
        self.grad_exit_discount = grad_exit_discount
        self.max_hold = max_hold_minutes * 60
        self.max_open = max_open
        self.max_daily_sol = max_daily_sol
        self.halt_after_losses = halt_after_losses
        self.telegram = telegram
        self.open = {}          # mint -> position
        self.closed = []
        self.day = None
        self.deployed_today = 0.0
        self.loss_streak = 0
        self.halted = False
        self.stats = {"entries": 0, "exits": 0, "pnl_sol": 0.0, "skipped": {}}
        self._legacy = None     # {mint: created_at} for entries closed before positions recorded their own
        self._load_state()

    # --- persistence --------------------------------------------------------------

    def _path(self, name):
        os.makedirs(self.data_dir, exist_ok=True)
        return os.path.join(self.data_dir, name)

    def _load_state(self):
        p = self._path("paper_open.json")
        if os.path.exists(p):
            try:
                with open(p) as fh:
                    self.open = json.load(fh)
            except ValueError:
                self.open = {}
        p = self._path("paper_trades.jsonl")
        if os.path.exists(p):
            with open(p) as fh:
                for line in fh:
                    if line.strip():
                        try:
                            t = json.loads(line)
                        except ValueError:
                            continue
                        self.closed.append(t)
                        self.stats["pnl_sol"] += t.get("pnl_sol", 0.0)
            self.stats["exits"] = len(self.closed)
            streak = 0
            for t in reversed(self.closed):
                if t.get("pnl_sol", 0) <= 0:
                    streak += 1
                else:
                    break
            self.loss_streak = streak

    def _save_open(self):
        with open(self._path("paper_open.json"), "w") as fh:
            json.dump(self.open, fh)

    def _record(self, trade):
        with open(self._path("paper_trades.jsonl"), "a") as fh:
            fh.write(json.dumps(trade) + "\n")
        self.closed.append(trade)

    # --- entry ----------------------------------------------------------------------------

    def _skip(self, why):
        self.stats["skipped"][why] = self.stats["skipped"].get(why, 0) + 1
        return None

    def note_scan(self, result):
        """Remember the verdict and hard flags from any full scan of a coin, so
        the entry decision can use them when they exist (they often will not:
        the scanner's budget is far smaller than the candidate flow)."""
        f = result["features"]
        m = f.get("mint")
        if not m:
            return
        with self._lock:
            self.scan_info[m] = {"verdict": result["score"]["verdict"], "bundled": f.get("bundled_pct"),
                                 "dev": f.get("dev_holding_pct"), "risk": result["score"]["risk_score"],
                                 "p": result["score"]["outcome_probability"], "model_p": result.get("model_probability")}

    def consider(self, result, reason, curve, now=None):
        """Backwards-compatible hook: record the scan; entries happen in
        entry_pass() from the trader's own reads."""
        self.note_scan(result)
        return None

    def note_probe(self, mint, t_minutes, curve, created_at, symbol=None, now=None, narr=None):
        """Called for every probe the watcher makes. In curve mode a 2-minute
        probe with enough SOL raised registers the coin as a candidate for the
        10-minute entry; in narrative mode a 2-minute probe of a coin whose name
        matches a live off-platform story is entered on the spot."""
        now = now or time.time()
        if t_minutes != 2 or not curve or not curve.get("exists") or curve.get("complete"):
            return
        if curve.get("quote") != "SOL" or curve.get("mayhem"):
            return
        sol = curve.get("sol_in_curve") or 0.0
        if self.mode == "narrative":
            narr = narr or {}
            if (narr.get("narr_score") or 0) < self.narr_min_score or not narr.get("narr_offplatform_terms"):
                return
            if sol < self.min_sol:
                return self._skip("sol below min")
            with self._lock:
                if mint in self.open or any(t["mint"] == mint for t in self.closed):
                    return
            cand = {"created_at": created_at, "sol_at_2m": sol, "symbol": symbol, "entry_reason": "narrative",
                    "narr_terms": narr.get("narr_offplatform_terms"), "narr_sources": narr.get("narr_offplatform_sources"),
                    "narr_term": narr.get("narr_term"), "narr_position": narr.get("narr_position")}
            self.stats["candidates"] = self.stats.get("candidates", 0) + 1
            return self._open_position(mint, cand, curve, now, info={}, t10=None, sol=sol)
        if sol < self.watch_min_sol:
            return
        with self._lock:
            if mint in self.open or mint in self.candidates or any(t["mint"] == mint for t in self.closed):
                return
            self.candidates[mint] = {"created_at": created_at, "sol_at_2m": sol, "symbol": symbol,
                                     "due": created_at + self.entry_minutes * 60}
        self.stats["candidates"] = self.stats.get("candidates", 0) + 1

    def entry_pass(self, now=None):
        """Evaluate every candidate whose 10-minute mark has arrived, with
        fresh reads. Returns the positions opened."""
        now = now or time.time()
        if not self.entry_rpc:
            return []
        with self._lock:
            due = [(m, c) for m, c in self.candidates.items() if now >= c["due"]]
            for m, _ in due:
                del self.candidates[m]
            # drop anything more than 5 minutes late: not the decision point any more
            due = [(m, c) for m, c in due if now - c["due"] <= 300]
        opened = []
        if not due:
            return opened
        try:
            curves = self.read_curves(self.entry_rpc, [m for m, _ in due])
        except Exception as e:
            _log("entry read error: %s" % str(e)[:100])
            return opened
        for m, c in due:
            curve = curves.get(m)
            pos = self._try_enter(m, c, curve, now)
            if pos:
                opened.append(pos)
        return opened

    def _try_enter(self, mint, cand, curve, now):
        if self.halted:
            return self._skip("halted")
        if not curve or not curve.get("exists"):
            return self._skip("curve gone")
        if curve.get("complete"):
            return self._skip("already graduated")
        if curve.get("quote") != "SOL" or curve.get("mayhem"):
            return self._skip("non-SOL or mayhem")
        sol = curve.get("sol_in_curve") or 0.0
        if sol < self.min_sol:
            return self._skip("sol below min")
        if sol < cand["sol_at_2m"] * 1.05:
            return self._skip("stalled since 2m")
        info = self.scan_info.get(mint) or {}
        if info.get("verdict") and info["verdict"] not in self.allowed:
            return self._skip("verdict")
        if info.get("bundled") is not None and info["bundled"] >= self.max_bundled:
            return self._skip("bundled")
        if info.get("dev") is not None and info["dev"] >= self.max_dev:
            return self._skip("dev holding")
        # own holder read: top 20 token accounts, pool accounts excluded. The
        # public RPC throttles getTokenLargestAccounts hard, so retry with a
        # long backoff; if it still fails, do not trade blind: the rule the
        # backtest measured requires a spread float.
        t10 = None
        last_err = None
        for attempt in range(3):
            try:
                holders = self.read_holders(self.entry_rpc, mint)
                wallets = sorted([h["amount"] for h in holders if not h["is_program_owned"]], reverse=True)
                sold = chain.INITIAL_REAL_TOKEN_RESERVES - curve["real_token_reserves"]
                if sold > 0:
                    t10 = min(100.0, 100.0 * sum(wallets[:10]) / sold)
                last_err = None
                break
            except Exception as e:
                last_err = e
                time.sleep(3.0 * (attempt + 1))
        if last_err is not None:
            _log("holder read failed %s: %s (entry skipped)" % (mint, str(last_err)[:80]))
            return self._skip("holder read failed")
        if t10 is not None and t10 >= self.max_top10_circ:
            return self._skip("float concentrated")
        return self._open_position(mint, cand, curve, now, info, t10, sol)

    def _open_position(self, mint, cand, curve, now, info, t10, sol):
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        if day != self.day:
            self.day, self.deployed_today = day, 0.0
        with self._lock:
            if len(self.open) >= self.max_open:
                return self._skip("max open")
            if self.deployed_today + self.stake > self.max_daily_sol:
                return self._skip("daily budget")
            tokens = buy_quote(curve, self.stake)
            if tokens <= 0:
                return self._skip("quote failed")
            entry_price = self.stake / (tokens / 1e6)
            pos = {
                "mint": mint, "symbol": cand.get("symbol"), "opened_at": int(now), "stake_sol": self.stake,
                "tokens": tokens, "entry_price": entry_price, "entry_sol_in_curve": sol, "sol_at_2m": cand["sol_at_2m"],
                "entry_progress": curve.get("progress_pct"), "verdict": info.get("verdict"), "risk": info.get("risk"),
                "p_outcome": info.get("p"), "model_p": info.get("model_p"), "top10_circ": t10,
                "bundled": info.get("bundled"), "dev": info.get("dev"),
                "stop_price": entry_price * (1 - self.stop_loss), "fees_sol": PRIORITY_FEE_SOL, "high_price": entry_price,
                "entry_reason": cand.get("entry_reason", "curve"), "narr_terms": cand.get("narr_terms"),
                "narr_sources": cand.get("narr_sources"), "narr_term": cand.get("narr_term"), "narr_position": cand.get("narr_position"),
                # recorded so every entry can be audited against the rule it claims: seconds from launch to entry
                "created_at": cand.get("created_at"),
                "entry_age_s": round(now - cand["created_at"], 1) if cand.get("created_at") else None,
            }
            self.open[mint] = pos
            self.deployed_today += self.stake
            self.stats["entries"] += 1
            self._save_open()
        why = ("story '%s' on %s" % (", ".join(cand.get("narr_terms") or []), ", ".join(cand.get("narr_sources") or []))
               if cand.get("entry_reason") == "narrative" else (info.get("verdict") or "unscanned"))
        _log("BUY %s %s %.3f SOL at %.3g SOL/token (%.1f SOL in curve, was %.1f at 2m, %s, top10 %s%%)" % (
            mint, pos["symbol"] or "", self.stake, entry_price, sol, cand["sol_at_2m"], why,
            "%.0f" % t10 if t10 is not None else "?"))
        if self.telegram:
            self.telegram.send("paper BUY %s %s\n%.2f SOL at %.1f SOL raised (%.1f at 2m), %s\nhttps://pump.fun/coin/%s" % (
                pos["symbol"] or "", mint, self.stake, sol, cand["sol_at_2m"], why, mint))
        return pos

    # --- exit --------------------------------------------------------------------------------

    def start_exit_thread(self):
        """Poll open positions every exit_tick seconds on the exit RPC."""
        if not self.exit_rpc or self._exit_thread:
            return
        def loop():
            while not self._stop.is_set():
                try:
                    with self._lock:
                        mints = list(self.open)
                    if mints:
                        curves = self.read_curves(self.exit_rpc, mints)
                        self.mark(curves)
                except Exception as e:
                    _log("exit read error: %s" % str(e)[:100])
                    time.sleep(2)
                self._stop.wait(self.exit_tick)
        self._exit_thread = threading.Thread(target=loop, daemon=True)
        self._exit_thread.start()
        _log("exit thread: every %gs on %s" % (self.exit_tick, self.exit_rpc.url.split("?")[0]))

    def mark(self, curves, now=None):
        """Check every open position against fresh curve reads ({mint: curve})."""
        now = now or time.time()
        with self._lock:
            mints = list(self.open)
        for mint in mints:
            with self._lock:
                pos = self.open.get(mint)
            if pos is None:
                continue
            curve = curves.get(mint)
            if curve is None:
                continue  # not read this tick
            if not curve.get("exists"):
                self._close(pos, 0.0, "gone", now)
                continue
            if curve.get("complete"):
                sol_out = pos["tokens"] / 1e6 * chain.GRADUATION_PRICE_SOL * self.grad_exit_discount * (1 - CURVE_FEE)
                self._close(pos, sol_out, "graduated", now)
                continue
            price = (curve["virtual_quote_reserves"] / 1e9) / (curve["virtual_token_reserves"] / 1e6)
            if price > pos.get("high_price", 0):
                pos["high_price"] = price
            if price <= pos["stop_price"]:
                self._close(pos, sell_quote(curve, pos["tokens"]), "stop", now)
                continue
            if now - pos["opened_at"] >= self.max_hold:
                self._close(pos, sell_quote(curve, pos["tokens"]), "timeout", now)

    def _close(self, pos, sol_out, how, now):
        pnl = sol_out - pos["stake_sol"] - 2 * PRIORITY_FEE_SOL
        trade = dict(pos)
        trade.update({"closed_at": int(now), "sol_out": sol_out, "pnl_sol": pnl, "ret": pnl / pos["stake_sol"],
                      "exit": how, "hold_minutes": (now - pos["opened_at"]) / 60.0,
                      "max_gain": pos.get("high_price", pos["entry_price"]) / pos["entry_price"] - 1})
        with self._lock:
            if pos["mint"] not in self.open:
                return
            del self.open[pos["mint"]]
            self._save_open()
            self._record(trade)
        self.stats["exits"] += 1
        self.stats["pnl_sol"] += pnl
        self.loss_streak = self.loss_streak + 1 if pnl <= 0 else 0
        _log("SELL %s %s %s: %+.4f SOL (%+.1f%%) after %.0f min | total %+.3f SOL over %d trades" % (
            pos["mint"], pos.get("symbol") or "", how, pnl, 100 * pnl / pos["stake_sol"], trade["hold_minutes"],
            self.stats["pnl_sol"], self.stats["exits"]))
        if self.telegram:
            self.telegram.send("paper SELL %s %s: %+.1f%% (%s, %.0f min)\nrunning: %+.3f SOL, %d trades, hit %.0f%%" % (
                pos.get("symbol") or "", pos["mint"][:8], 100 * pnl / pos["stake_sol"], how, trade["hold_minutes"],
                self.stats["pnl_sol"], self.stats["exits"], 100 * self.hit_rate()))
        if self.halt_after_losses and self.loss_streak >= self.halt_after_losses and not self.halted:
            self.halted = True
            _log("HALTED after %d straight losses" % self.loss_streak)
            if self.telegram:
                self.telegram.send("paper trading HALTED after %d straight losses; restart to resume" % self.loss_streak)

    # --- reporting -------------------------------------------------------------------------------

    def hit_rate(self):
        if not self.closed:
            return 0.0
        return sum(1 for t in self.closed if t["pnl_sol"] > 0) / len(self.closed)

    # the decision rule, fixed on 5 Dec 2026 before the test started
    TEST_ENTRIES = 100
    TEST_MIN_BONDS = 8
    # Amendment of 8 Dec 2026, the owner's decision after the probe-timing audit: an entry counts
    # only if it was taken within five minutes of the launch's creation. The registered rule
    # enters "at the 2-minute probe"; until 9 Dec the watcher could log a probe hours late under
    # that name, and 5 of the first 8 entries were taken 61 to 725 minutes after creation. The
    # condition looks only at when an entry was taken, never at how it ended. It was written with
    # those 8 outcomes known: the 5 it drops were timeouts averaging -0.13 per SOL, the 3 it keeps
    # average -0.52, so it made the running result worse, not better.
    TEST_MAX_ENTRY_AGE_S = 300

    def _legacy_created(self):
        """Creation times for narrative entries closed before positions recorded their own
        (entry_age_s, from 9 Dec 2026): read once from probes.jsonl and kept in a small cache
        file, rebuildable like the other *_state.json files."""
        if self._legacy is None:
            need = [t["mint"] for t in self.closed if t.get("entry_reason") == "narrative"
                    and t.get("entry_age_s") is None and not t.get("created_at") and t.get("mint")]
            p = self._path("paper_entry_age_state.json")
            cache = {}
            if os.path.exists(p):
                try:
                    with open(p) as fh:
                        cache = json.load(fh)
                except (OSError, ValueError):
                    cache = {}
            missing = [m for m in need if m not in cache]
            if missing:
                found = dataset.probe_created_at(missing, self.data_dir)
                for m in missing:
                    cache[m] = found.get(m)      # None: no probe row, age unknown
                try:
                    with open(p + ".tmp", "w") as fh:
                        json.dump(cache, fh)
                    os.replace(p + ".tmp", p)
                except OSError:
                    pass
            self._legacy = cache
        return self._legacy

    def entry_age(self, t):
        """Seconds from the launch's creation to the entry, or None when it cannot be known."""
        age = t.get("entry_age_s")
        if age is not None:
            return age
        created = t.get("created_at") or self._legacy_created().get(t.get("mint"))
        if not created or not t.get("opened_at"):
            return None
        return t["opened_at"] - created

    def test_rows(self):
        """(counted, not counted) narrative entries. Not counted: taken more than
        TEST_MAX_ENTRY_AGE_S after creation. An entry of unknown age is counted."""
        rows = [t for t in self.closed if t.get("entry_reason") == "narrative"]
        late = [t for t in rows if (self.entry_age(t) or 0) > self.TEST_MAX_ENTRY_AGE_S]
        skip = set(id(t) for t in late)
        return [t for t in rows if id(t) not in skip][: self.TEST_ENTRIES], late

    def narrative_test(self):
        """Status of the pre-registered narrative test: over the first 100 narrative
        entries, at least 8 bonds and a positive EV after dropping the best trade,
        or the rule is retired with the others. Entries taken more than five minutes
        after creation are not entries under the rule and are reported, not counted."""
        rows, late = self.test_rows()
        note = ("; %d not counted (entered more than %d min after creation)" % (len(late), self.TEST_MAX_ENTRY_AGE_S // 60)) if late else ""
        if not rows:
            return "narrative test: 0 of %d entries closed%s" % (self.TEST_ENTRIES, note)
        rets = sorted(t["ret"] for t in rows)
        bonds = sum(1 for t in rows if t["exit"] == "graduated")
        ev = sum(rets) / len(rets)
        ev_wo = sum(rets[:-1]) / (len(rets) - 1) if len(rets) > 1 else ev
        if len(rows) < self.TEST_ENTRIES:
            status = "undecided"
        else:
            status = "PASSED" if bonds >= self.TEST_MIN_BONDS and ev_wo > 0 else "FAILED"
        return "narrative test: %d of %d entries, %d bonds (need %d), EV %+.3f, EV without best %+.3f -> %s%s" % (
            len(rows), self.TEST_ENTRIES, bonds, self.TEST_MIN_BONDS, ev, ev_wo, status, note)

    def summary(self):
        n = len(self.closed)
        if not n:
            return "paper: no closed trades yet, %d open, %d candidates, %d considered" % (
                len(self.open), len(self.candidates), self.stats.get("candidates", 0))
        rets = sorted(t["ret"] for t in self.closed)
        exits = {}
        for t in self.closed:
            exits[t["exit"]] = exits.get(t["exit"], 0) + 1
        return "paper: %d trades, hit %.0f%%, total %+.3f SOL, EV/SOL %+.3f, median %+.0f%%, exits %s, %d open, %d candidates%s\n%s" % (
            n, 100 * self.hit_rate(), self.stats["pnl_sol"], self.stats["pnl_sol"] / (n * self.stake),
            100 * rets[n // 2], exits, len(self.open), len(self.candidates), " HALTED" if self.halted else "", self.narrative_test())
