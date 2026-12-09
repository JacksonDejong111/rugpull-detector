"""Wallet watch and grader: who is worth following, decided by what their
coins did afterwards.

Records (data/wallet_events.jsonl)
- early buyers of every scanned coin: the early-trade walk already fetches
  the first buyers, so each scan contributes up to ~10 (wallet, coin) pairs
- buys by watched wallets on the live feed (PumpPortal subscribeAccountTrade)

Grades (data/wallet_state.json)
- when a coin's outcome arrives (probe label a day later, 1/3/7-day labels),
  every wallet that bought it early is scored: hit = the coin graduated with a
  crowd or was alive a day later; rug = rugged, dead or gone; flat otherwise
- grade = shrunken hit rate over a trailing window:
      (hits + prior_mean * prior_n) / (n + prior_n)
  so a 3-for-3 wallet sits below a 30-for-100 one until it earns it, and a
  wallet that stops hitting or stops appearing slides off the list by itself
- prior_mean is the measured hit rate of all early buyers, so the grade is
  always relative to the market as it is now

Watchlist
- the top K wallets by grade with at least min_n graded buys, plus operator
  seeds from data/callers.txt ("<wallet> <handle>"), graded like everyone
  else; a seed whose grade falls below the floor keeps its subscription but
  stops producing alerts
- serial losers: wallets early on 10+ coins with a grade under half the base
  rate are bundler/sniper crews; counted as a scan feature, not followed

Nothing here decides anything on its own: the grader produces a list and a
feature, the book measures whether following the list pays, and the daily
regrade keeps the list honest.
"""

import collections
import json
import os
import threading
import time

from . import dataset

SELF_BOND_MAX_LATE_S = 180   # a "2-minute" probe read later than this says nothing about who bonded the coin
WINDOW_DAYS = 30
PRIOR_N = 10.0
DEFAULT_PRIOR_MEAN = 0.05
BOT_BUYS_PER_HOUR = 5        # a wallet buying more coins than this in an hour is a bot: recorded, graded, never alerted on
BOT_BUYS_PER_DAY = 30
HIT = {"graduated", "alive"}
RUG = {"rugged", "dead", "gone"}


def _read_jsonl_from(path, offset):
    """Yield (record, new_offset) for complete lines after offset; tolerant of a partial last line."""
    if not os.path.exists(path):
        return
    with open(path, "rb") as fh:
        fh.seek(offset)
        while True:
            pos = fh.tell()
            line = fh.readline()
            if not line:
                return
            if not line.endswith(b"\n"):
                return  # partial write in progress; re-read next time
            try:
                yield json.loads(line), pos + len(line)
            except ValueError:
                yield None, pos + len(line)


class Outcomes:
    """Incremental reader of the watcher's own outcome files. Keeps byte offsets
    so a regrade costs only the new lines; the first pass of a run reads the
    whole files (a few seconds per month of data)."""

    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.offsets = {"probes.jsonl": 0, "probe_labels.jsonl": 0, "labels.jsonl": 0}
        self.self_bond = set()        # mints complete at the 2-minute probe: a graduation there is not a crowd
        self.by_mint = {}             # mint -> "hit" | "rug" | "flat"
        self.labeled_at = {}          # mint -> time of the label, for pruning

    def prune(self, now, keep_days=WINDOW_DAYS + 7):
        cutoff = now - keep_days * 86400
        for m in [m for m, t in self.labeled_at.items() if t < cutoff]:
            self.by_mint.pop(m, None)
            self.labeled_at.pop(m, None)
            self.self_bond.discard(m)

    def refresh(self):
        p = os.path.join(self.data_dir, "probes.jsonl")
        off = self.offsets["probes.jsonl"]
        for rec, off in _read_jsonl_from(p, off):
            # complete at a 2-minute probe that really was at two minutes: a probe taken hours late
            # under that name finds crowd graduations complete too, and they are not self-bonds
            if rec and rec.get("t_minutes") == 2.0 and rec.get("complete") and (dataset.probe_late_s(rec) or 0) <= SELF_BOND_MAX_LATE_S:
                self.self_bond.add(rec["mint"])
        self.offsets["probes.jsonl"] = off if off else self.offsets["probes.jsonl"]
        p = os.path.join(self.data_dir, "probe_labels.jsonl")
        off = self.offsets["probe_labels.jsonl"]
        for rec, off in _read_jsonl_from(p, off):
            if not rec:
                continue
            m = rec["mint"]
            o = rec.get("outcome")
            self.labeled_at[m] = rec.get("labeled_at") or self.labeled_at.get(m) or time.time()
            if o == "graduated" and m not in self.self_bond:
                self.by_mint[m] = "hit"
            elif o == "gone":
                self.by_mint[m] = "rug"
            elif o == "graduated":
                self.by_mint.setdefault(m, "flat")      # self-bond: nobody's call
            else:
                self.by_mint.setdefault(m, "rug" if (rec.get("final_sol") or 0) < 0.5 else "flat")
        self.offsets["probe_labels.jsonl"] = off if off else self.offsets["probe_labels.jsonl"]
        p = os.path.join(self.data_dir, "labels.jsonl")
        off = self.offsets["labels.jsonl"]
        for rec, off in _read_jsonl_from(p, off):
            if not rec or (rec.get("horizon_days") or 1) != 1:
                continue
            o = rec.get("outcome")
            m = rec["mint"]
            self.labeled_at[m] = rec.get("labeled_at") or self.labeled_at.get(m) or time.time()
            if o in HIT:
                self.by_mint[m] = "hit"            # a day-later full label outranks the probe label
            elif o in RUG and self.by_mint.get(m) != "hit":
                self.by_mint[m] = "rug"
            elif self.by_mint.get(m) is None:
                self.by_mint[m] = "flat"
        self.offsets["labels.jsonl"] = off if off else self.offsets["labels.jsonl"]

    def get(self, mint):
        return self.by_mint.get(mint)

    def state(self):
        return {"offsets": self.offsets, "self_bond": sorted(self.self_bond), "by_mint": self.by_mint, "labeled_at": self.labeled_at}

    def load(self, st):
        self.offsets.update(st.get("offsets") or {})
        self.self_bond = set(st.get("self_bond") or [])
        self.by_mint = dict(st.get("by_mint") or {})
        self.labeled_at = dict(st.get("labeled_at") or {})


class WalletBook:
    def __init__(self, data_dir=None, top_k=30, min_n=5, alert_floor=None, window_days=WINDOW_DAYS,
                 prior_n=PRIOR_N, log=print):
        self.data_dir = data_dir
        self.top_k, self.min_n, self.window = top_k, min_n, window_days * 86400
        self.alert_floor = alert_floor        # None: 2x the base rate
        self.prior_n = prior_n
        self.log = log
        self.events = []                      # {"t", "wallet", "mint", "kind", "sol", "pos", "age"}
        self.outcome = {}                     # mint -> hit|rug|flat (resolved)
        self.seeds = {}                       # wallet -> handle
        self.grades = {}                      # wallet -> {"n", "hits", "rugs", "grade", "last", "seed"}
        self.prior_mean = DEFAULT_PRIOR_MEAN
        self.alerted = {}                     # mint -> t
        self.alerts_per_wallet = collections.Counter()
        self.buys_per_hour = collections.Counter()   # (wallet, hour) -> buys seen on the live feed
        self.seen = set()                     # (wallet, mint) pairs already recorded
        self.watchset = set()                 # current watchlist, cached for the feed
        self._lock = threading.Lock()
        self.outcomes = Outcomes(data_dir) if data_dir else None
        if data_dir:
            self.load()

    # ---------------------------------------------------------------- persistence

    def _path(self, name):
        return os.path.join(self.data_dir, name)

    def load(self):
        st = {}
        if os.path.exists(self._path("wallet_state.json")):
            with open(self._path("wallet_state.json")) as fh:
                st = json.load(fh)
        self.grades = st.get("grades") or {}
        self.prior_mean = st.get("prior_mean") or DEFAULT_PRIOR_MEAN
        self.outcome = st.get("outcome") or {}
        n = 0
        for rec, _ in _read_jsonl_from(self._path("wallet_events.jsonl"), 0):
            if rec:
                self.events.append(rec)
                self.seen.add((rec["wallet"], rec["mint"]))
                n += 1
        self.load_seeds()
        self.watchset = set(self.watchlist())
        return n

    def save(self):
        if not self.data_dir:
            return
        # outcomes are not persisted: rebuilding them from the data files takes seconds at startup
        st = {"grades": self.grades, "prior_mean": self.prior_mean, "outcome": self.outcome, "saved_at": time.time()}
        tmp = self._path("wallet_state.json.tmp")
        with open(tmp, "w") as fh:
            json.dump(st, fh)
        os.replace(tmp, self._path("wallet_state.json"))

    def load_seeds(self):
        """data/callers.txt: one wallet per line, optional handle after it; # comments."""
        self.seeds = {}
        p = self._path("callers.txt") if self.data_dir else None
        if not p or not os.path.exists(p):
            return 0
        with open(p) as fh:
            for line in fh:
                line = line.split("#", 1)[0].strip()
                if not line:
                    continue
                parts = line.split()
                if len(parts[0]) >= 32:
                    self.seeds[parts[0]] = parts[1] if len(parts) > 1 else ""
        return len(self.seeds)

    # ---------------------------------------------------------------- recording

    def record(self, wallet, mint, t, kind="early", sol=None, pos=None, age=None):
        """A wallet bought a coin early. kind: 'early' (from the scan's early-trade
        walk) or 'watched' (seen live on the account feed)."""
        if not wallet or not mint:
            return
        ev = {"t": t, "wallet": wallet, "mint": mint, "kind": kind, "sol": sol, "pos": pos, "age": age}
        with self._lock:
            if (wallet, mint) in self.seen:
                return
            self.seen.add((wallet, mint))
            self.events.append(ev)
            if self.data_dir:
                with open(self._path("wallet_events.jsonl"), "a") as fh:
                    fh.write(json.dumps(ev) + "\n")

    def record_early_buyers(self, mint, wallets, t, amounts=None):
        for i, w in enumerate(wallets or []):
            self.record(w, mint, t, kind="early", sol=(amounts or {}).get(w) if isinstance(amounts, dict) else None, pos=i + 1)

    # ---------------------------------------------------------------- grading

    def regrade(self, now=None, outcome_fn=None):
        """Join events with outcomes and recompute every grade. outcome_fn(mint)
        -> hit|rug|flat|None overrides the file reader (tests, replays)."""
        now = now or time.time()
        if self.outcomes and outcome_fn is None:
            try:
                self.outcomes.refresh()
                self.outcomes.prune(now)
            except Exception as e:
                self.log("wallet outcomes refresh failed: %s" % str(e)[:80])
            outcome_fn = self.outcomes.get
        with self._lock:
            cutoff = now - self.window
            self.events = [e for e in self.events if e["t"] >= cutoff - 7 * 86400]
            self.seen = set((e["wallet"], e["mint"]) for e in self.events)
            live = set(e["mint"] for e in self.events)
            self.outcome = {m: o for m, o in self.outcome.items() if m in live}
            for e in self.events:
                if e["mint"] not in self.outcome and outcome_fn:
                    o = outcome_fn(e["mint"])
                    if o:
                        self.outcome[e["mint"]] = o
            stats = collections.defaultdict(lambda: {"n": 0, "hits": 0, "rugs": 0, "last": 0.0})
            tot_n = tot_hits = 0
            for e in self.events:
                if e["t"] < cutoff:
                    continue
                o = self.outcome.get(e["mint"])
                s = stats[e["wallet"]]
                s["last"] = max(s["last"], e["t"])
                if o is None:
                    continue
                s["n"] += 1
                s["hits"] += o == "hit"
                s["rugs"] += o == "rug"
                tot_n += 1
                tot_hits += o == "hit"
            if tot_n >= 200:
                self.prior_mean = max(0.005, tot_hits / float(tot_n))
            grades = {}
            for w, s in stats.items():
                g = (s["hits"] + self.prior_mean * self.prior_n) / (s["n"] + self.prior_n)
                grades[w] = {"n": s["n"], "hits": s["hits"], "rugs": s["rugs"], "grade": round(g, 4), "last": s["last"],
                             "seed": w in self.seeds, "handle": self.seeds.get(w, "")}
            for w, h in self.seeds.items():
                grades.setdefault(w, {"n": 0, "hits": 0, "rugs": 0, "grade": round(self.prior_mean, 4), "last": 0.0, "seed": True, "handle": h})
            self.grades = grades
        self.watchset = set(self.watchlist())
        self.save()
        return grades

    def grade(self, wallet):
        g = self.grades.get(wallet)
        return g["grade"] if g else None

    def floor(self):
        return self.alert_floor if self.alert_floor is not None else 2.0 * self.prior_mean

    def watchlist(self):
        """Wallets to subscribe to: seeds plus the top K graded wallets that have
        earned it. Serial losers are excluded even if seeded."""
        losers = self.serial_losers()
        ranked = sorted(((w, g) for w, g in self.grades.items() if g["n"] >= self.min_n and w not in losers and g["grade"] >= self.floor()),
                        key=lambda wg: (-wg[1]["grade"], -wg[1]["n"]))
        top = [w for w, g in ranked[: self.top_k]]
        wl = sorted(set(top) | (set(self.seeds) - losers))
        self.watchset = set(wl)
        return wl

    def serial_losers(self):
        """Early on 10+ coins in the window with a grade under half the base rate: a crew, not a caller."""
        return {w for w, g in self.grades.items() if g["n"] >= 10 and g["grade"] < 0.5 * self.prior_mean}

    def is_bot(self, wallet, now=None):
        """Buying more coins than a person could look at: a sniper or volume bot.
        Such a wallet is early on every winner by construction, so it is graded
        like everyone else but never worth an alert."""
        now = now or time.time()
        h = int(now // 3600)
        last24 = [self.buys_per_hour[(wallet, h - k)] for k in range(24)]
        # a bot hour in the last day keeps the label for the day
        return max(last24) > BOT_BUYS_PER_HOUR or sum(last24) > BOT_BUYS_PER_DAY

    def alertable(self, wallet, now=None):
        """Graded wallets alert once they have earned the floor; a seed alerts on
        faith until it has enough record to be judged, then on record only.
        Bots never alert."""
        g = self.grades.get(wallet)
        if wallet in self.serial_losers() or self.is_bot(wallet, now):
            return False
        if g is None:
            return wallet in self.seeds
        if g["seed"] and g["n"] < self.min_n:
            return True
        return g["grade"] >= self.floor() and g["n"] >= self.min_n

    # ---------------------------------------------------------------- scan-time features

    def features_for(self, wallets):
        """Features for a coin from its early buyers: best grade among graded
        wallets, how many are graded, how many are serial losers, how many are watched."""
        graded = [self.grades[w] for w in (wallets or []) if w in self.grades and self.grades[w]["n"] >= self.min_n]
        losers = self.serial_losers()
        watch = set(self.watchlist())
        return {"early_wallet_grade_max": max((g["grade"] for g in graded), default=None) if graded else None,
                "early_wallet_graded_n": len(graded),
                "early_serial_losers": sum(1 for w in (wallets or []) if w in losers),
                "early_watched_wallets": sum(1 for w in (wallets or []) if w in watch)}

    # ---------------------------------------------------------------- live feed

    @staticmethod
    def price_from_trade(msg):
        """Curve price in SOL per token from a PumpPortal trade message, or None."""
        try:
            vs, vt = float(msg.get("vSolInBondingCurve") or 0), float(msg.get("vTokensInBondingCurve") or 0)
            return vs / vt if vs > 0 and vt > 0 else None
        except (TypeError, ValueError):
            return None

    def on_trade(self, msg, created_at=None, now=None, max_age=600, per_wallet_hour=3):
        """A trade by a watched wallet. Records a buy and returns an alert dict
        when it is worth telling someone, else None."""
        now = now or time.time()
        if (msg.get("txType") or "").lower() != "buy":
            return None
        w, mint = msg.get("traderPublicKey"), msg.get("mint")
        if not w or not mint:
            return None
        age = (now - created_at) if created_at else None
        sol = msg.get("solAmount")
        try:
            sol = float(sol) if sol is not None else None
        except (TypeError, ValueError):
            sol = None
        self.record(w, mint, now, kind="watched", sol=sol, age=age)
        hour = int(now // 3600)
        self.buys_per_hour[(w, hour)] += 1
        if len(self.buys_per_hour) > 50000:
            cutoff = hour - 48
            for k in [k for k in self.buys_per_hour if k[1] < cutoff]:
                del self.buys_per_hour[k]
        if not self.alertable(w, now) or (age is not None and age > max_age):
            if self.is_bot(w, now):
                self.stats_bot_silenced = getattr(self, "stats_bot_silenced", 0) + 1
            return None
        if mint in self.alerted or self.alerts_per_wallet[(w, hour)] >= per_wallet_hour:
            return None
        self.alerted[mint] = now
        self.alerts_per_wallet[(w, hour)] += 1
        g = self.grades.get(w) or {}
        return {"wallet": w, "handle": self.seeds.get(w, ""), "mint": mint, "sol": sol, "age": age,
                "grade": g.get("grade"), "n": g.get("n", 0), "hits": g.get("hits", 0),
                "price": self.price_from_trade(msg), "t": now}

    def alert_text(self, a, symbol=None):
        who = a["handle"] or a["wallet"][:6]
        rec = "" if not a["n"] else " (%d of %d early buys worked, grade %.2f)" % (a["hits"], a["n"], a["grade"] or 0)
        age = "%.0f s" % a["age"] if a["age"] is not None else "unknown age"
        return "wallet watch: %s%s bought %s %s after launch for %s SOL\nhttps://pump.fun/coin/%s" % (
            who, rec, symbol or a["mint"][:8], age, ("%.2f" % a["sol"]) if a["sol"] is not None else "?", a["mint"])

    def summary(self, now=None):
        graded = [(w, g) for w, g in self.grades.items() if g["n"] >= self.min_n]
        wl = self.watchlist()
        top = sorted(graded, key=lambda wg: -wg[1]["grade"])[:5]
        bots = sorted(w for w in set(k[0] for k in self.buys_per_hour) if self.is_bot(w, now))
        return "wallets: %d events, %d graded (%d+ buys), base hit rate %.1f%%, watching %d (%d seeds, %d silenced as bots), serial losers %d; top: %s" % (
            len(self.events), len(graded), self.min_n, 100 * self.prior_mean, len(wl), len(self.seeds), len(bots), len(self.serial_losers()),
            ", ".join("%s %d/%d" % (g["handle"] or w[:6], g["hits"], g["n"]) for w, g in top) or "none yet")
