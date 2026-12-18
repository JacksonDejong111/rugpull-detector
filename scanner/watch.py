"""Continuous mode: discover every new pump.fun launch, probe its bonding
curve at fixed minutes after creation, full-scan the ones that meet your
criteria, and label outcomes a day later. Everything is logged under data/ so
train.py can fit models on it.

Discovery:
  PumpPortal websocket (free): subscribeNewToken + subscribeMigration.
  Fallback / --poll: RugCheck /v1/stats/new_tokens every 20 s (10 newest).

Probing:
  All due curves are read in one getMultipleAccounts call per 100 mints,
  so watching 30 launches a minute costs well under one RPC call per second.
"""

import contextlib
import json
import os
import sys
import queue
import threading
import time

from . import chain, crowd, dataset, notify, sources


def _log(msg):
    print(time.strftime("%H:%M:%S"), chain.redact(msg), flush=True)


# The reason on the scans.jsonl row of a scan taken because the paper trader entered a coin
# on a story match. Such a scan is a record and nothing else: see Watcher._queue_entry_scan.
ENTRY_SCAN_REASON = "narrative-entry"
AT_MIGRATION_MAX_LATE_S = 900   # an "at-migration" scan that could not start within 15 minutes is not one: dropped, not run late
SCAN_RPC_ROOM = 150             # a scan starts only with this many RPC calls left to it today: one cut off halfway is blanks
# The crowd snapshot (scanner/crowd.py): trade counts, volume and holders at the 2-minute probe.
CROWD_BATCH = 30                # DexScreener takes 30 mints a call
CROWD_MAX_LATE_S = 45           # a read that would start this long after the probe is not the 2-minute picture: skipped
CROWD_RC_GAP_S = 1.0            # at least this long between two RugCheck reads: a light user of a free API
CROWD_RC_PAUSE_S = 600          # after RugCheck answers 429, leave it alone this long; the scans need it more


class PumpPortalFeed(threading.Thread):
    URL = "wss://pumpportal.fun/api/data"

    def __init__(self, out):
        super().__init__(daemon=True)
        self.out = out
        self.stop_event = threading.Event()
        self.connected = False
        self.errors = 0
        self.last_error_at = None
        self.last_message_at = None
        self.cmds = queue.Queue()      # subscription changes, applied by the feed thread
        self.accounts = set()          # wallets whose trades we follow
        self.tokens = set()            # coins whose first minutes of trades we tap
        # PumpPortal answers subscribeTokenTrade and subscribeAccountTrade with a refusal unless
        # the socket was opened with an API key funded with SOL, which this project does not
        # have (a funded trading key has no place on a paper-only box). Once it has said so,
        # stop asking: ten thousand refused subscriptions a day buy nothing.
        self.trades_refused = False

    # subscription changes are queued and sent from the feed thread, which owns the socket
    def set_accounts(self, keys):
        self.cmds.put(("accounts", set(keys)))

    def subscribe_tokens(self, mints):
        if mints:
            self.cmds.put(("token+", list(mints)))

    def unsubscribe_tokens(self, mints):
        if mints:
            self.cmds.put(("token-", list(mints)))

    def _on_reply(self, data):
        """A message that is not an event: the server's answer to a subscription."""
        note = data.get("message")
        if isinstance(note, str) and "only available when connecting with an API key" in note and not self.trades_refused:
            self.trades_refused = True
            self.accounts, self.tokens = set(), set()
            _log("pumpportal: trade subscriptions refused (they need an API key funded with SOL); "
                 "the trade taps and the live wallet watch receive nothing")

    def _apply_cmds(self, ws):
        while True:
            try:
                kind, arg = self.cmds.get_nowait()
            except queue.Empty:
                return
            if self.trades_refused:
                continue                # every command here is a trade subscription
            if kind == "accounts":
                gone, new = self.accounts - arg, arg - self.accounts
                if gone:
                    ws.send(json.dumps({"method": "unsubscribeAccountTrade", "keys": sorted(gone)}))
                if new:
                    ws.send(json.dumps({"method": "subscribeAccountTrade", "keys": sorted(new)}))
                self.accounts = set(arg)
            elif kind == "token+":
                new = [m for m in arg if m not in self.tokens]
                if new:
                    self.tokens.update(new)
                    ws.send(json.dumps({"method": "subscribeTokenTrade", "keys": new}))
            elif kind == "token-":
                gone = [m for m in arg if m in self.tokens]
                if gone:
                    self.tokens.difference_update(gone)
                    ws.send(json.dumps({"method": "unsubscribeTokenTrade", "keys": gone}))

    def run(self):
        import websocket  # pip install websocket-client
        backoff = 2
        while not self.stop_event.is_set():
            ws = None
            try:
                ws = websocket.create_connection(self.URL, timeout=20)
                ws.send(json.dumps({"method": "subscribeNewToken"}))
                ws.send(json.dumps({"method": "subscribeMigration"}))
                if self.accounts:
                    ws.send(json.dumps({"method": "subscribeAccountTrade", "keys": sorted(self.accounts)}))
                if self.tokens:
                    ws.send(json.dumps({"method": "subscribeTokenTrade", "keys": sorted(self.tokens)}))
                ws.settimeout(5)
                self.connected = True
                backoff = 2
                idle = 0
                while not self.stop_event.is_set():
                    self._apply_cmds(ws)
                    try:
                        msg = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        idle += 5
                        if idle >= 60:
                            ws.ping()
                            idle = 0
                        continue
                    idle = 0
                    if not msg:
                        continue
                    try:
                        data = json.loads(msg)
                    except ValueError:
                        continue
                    if isinstance(data, dict):
                        if "txType" not in data:
                            self._on_reply(data)
                        self.last_message_at = time.time()
                        # Stamped here, on arrival: the main loop may get to the message much later,
                        # and a launch's age must be measured from when it happened, not from then.
                        data["_recv"] = self.last_message_at
                        self.out.put(data)
            except Exception as e:
                self.connected = False
                self.errors += 1
                self.last_error_at = time.time()
                _log("pumpportal feed error: %s (reconnect in %ds)" % (str(e)[:100], backoff))
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
            finally:
                try:
                    if ws:
                        ws.close()
                except Exception:
                    pass


class RugCheckPoller(threading.Thread):
    """Polls RugCheck's newest-tokens endpoint. Coarser than the websocket
    (10 tokens per call) but needs no extra dependency."""

    def __init__(self, out, interval=20):
        super().__init__(daemon=True)
        self.out = out
        self.interval = interval
        self.stop_event = threading.Event()
        self.seen = set()

    def run(self):
        while not self.stop_event.is_set():
            try:
                rows = sources._get("https://api.rugcheck.xyz/v1/stats/new_tokens", timeout=15) or []
                for r in rows:
                    m = r.get("mint")
                    if not m or m in self.seen:
                        continue
                    self.seen.add(m)
                    self.out.put({"txType": "create", "mint": m, "symbol": r.get("symbol"), "_recv": time.time(),
                                  "traderPublicKey": r.get("creator"), "createAt": r.get("createAt"), "source": "rugcheck"})
                if len(self.seen) > 50000:
                    self.seen = set(list(self.seen)[-20000:])
            except Exception as e:
                _log("rugcheck poll error: %s" % str(e)[:100])
            self.stop_event.wait(self.interval)


class Watcher:
    def __init__(self, cfg, checks=(2, 10, 30), min_sol=3.0, min_progress=None, max_dev_buy_sol=None,
                 scan_all=False, max_scans_per_hour=60, tick=30, autolabel_every=3600,
                 post_migration_minutes=20, poll=False, on_scan=None,
                 notify_max_risk=45, notify_min_prob=0.05, notify_graduations=True, retrain_hours=24, telegram=None,
                 paper=None, probe_late_s=60.0, label_max_age_days=7, entry_scans_per_day=40):
        self.cfg = cfg
        self.paper = paper  # PaperTrader or None
        # Record-only scans of the coins the paper trader enters on a story match (see
        # _queue_entry_scan). Each runs in its own thread; the main loop writes the row.
        self.entry_scans_per_day = entry_scans_per_day
        self._entry_scan_day = None
        self._entry_scans_today = 0
        self._entry_scan_threads = []
        self._entry_scan_results = queue.Queue()
        # A probe read more than this many seconds after its slot is recorded with its
        # lateness and marks open positions, but is not a decision point: no paper entry,
        # no strategy entry, no narrative alert, no scan. The tick is 30 s, so 60 s is one
        # missed tick. Slots that were missed entirely are skipped, never back-filled.
        self.probe_late_s = probe_late_s
        # The crowd snapshot (see _queue_crowd): coins with crowd_min_sol at an on-time 2-minute
        # probe are read by one worker thread; the main loop writes the rows. Record only.
        self.crowd_min_sol = cfg.get("crowd_min_sol", 3.0) if cfg.get("crowd", True) else None
        self._crowd_queue = queue.Queue(maxsize=300)
        self._crowd_results = queue.Queue()
        self._crowd_thread = None
        self._crowd_dex = cfg.get("crowd_dex") or sources.dexscreener_tokens
        self._crowd_rc = cfg.get("crowd_rugcheck") or (lambda mint: sources.rugcheck_report(mint, timeout=8))
        self._crowd_clock = time.time
        self._crowd_sleep = time.sleep
        self._crowd_last_rc = 0.0
        self._crowd_rc_pause_until = 0.0
        self.label_max_age_days = label_max_age_days   # stop re-checking scans still undecided after this long
        self._label_thread = None
        self._label_results = queue.Queue()            # label events from the worker, applied by the main loop
        self.last_curves = {}
        self.book = None
        self.strategies = []
        if cfg.get("book"):
            from . import strategies as S
            from .book import Book
            self.book = Book(data_dir=cfg["data_dir"], stake=0.1, persist=True, telegram=None)
            self.strategies = S.build_default()
        self.notify_max_risk = notify_max_risk
        self.notify_min_prob = notify_min_prob
        self.notify_graduations = notify_graduations
        self.retrain_hours = retrain_hours
        self.telegram = telegram or notify.Telegram()
        self.narrative = None
        if cfg.get("narrative", True):
            from .narrative import NarrativeDetector, TrendFeeds
            feeds = TrendFeeds(interval=300, log=_log) if cfg.get("trend_feeds", True) else None
            self.narrative = NarrativeDetector(feeds=feeds, telegram=self.telegram, log=_log)
            self.cfg["narr_lookup"] = lambda mint: (self.candidates.get(mint) or {}).get("narr")
            self.narrative_path = os.path.join(cfg["data_dir"], "narrative_counts.json")
            try:
                n = self.narrative.bursts.load(self.narrative_path)
                if n:
                    _log("narrative: loaded %d terms of launch-name history" % n)
                else:
                    n = self.narrative.bursts.seed_from_probes(os.path.join(cfg["data_dir"], "probes.jsonl"), time.time() - 8 * 86400)
                    if n:
                        _log("narrative: seeded name history from %d recorded launches" % n)
            except Exception as e:
                _log("narrative history load failed: %s" % str(e)[:80])
        self.wallets = None
        # trade taps: every launch is subscribed from creation and its first buyers buffered;
        # the buffer is kept (graded later) only if the coin has tap_min_sol at the 2-minute probe
        self.taps = {}                 # mint -> {"started": t, "rank": n, "buf": [...], "flushed": bool}
        self.tap_min_sol = cfg.get("tap_min_sol", 2.0)
        self._tap_sub, self._tap_unsub = [], []
        if cfg.get("wallets", True):
            from .wallets import WalletBook
            self.wallets = WalletBook(cfg["data_dir"], top_k=int(cfg.get("wallet_top_k") or 30), log=_log)
            self.cfg["wallet_features"] = self.wallets.features_for
            try:
                t0 = time.time()
                self.wallets.regrade()
                _log("wallets: %d events loaded, graded in %.0f s; %s" % (len(self.wallets.events), time.time() - t0, self.wallets.summary()))
            except Exception as e:
                _log("wallet grading failed: %s" % str(e)[:100])
        self.last_retrain = None
        self.last_daily = None
        self.day_stats = {"discovered": 0, "scans": 0, "migrations": 0, "alerts": 0}
        self.checks = sorted(checks)
        self.min_sol = min_sol
        self.min_progress = min_progress
        self.max_dev_buy_sol = max_dev_buy_sol
        self.scan_all = scan_all
        self.max_scans_per_hour = max_scans_per_hour
        self.tick_seconds = tick
        self.autolabel_every = autolabel_every
        self.post_migration_minutes = post_migration_minutes
        self.poll = poll
        self.on_scan = on_scan  # callable(mint, cfg) -> result; injected for tests
        self.data_dir = cfg["data_dir"]

        self.queue = queue.Queue()
        self.candidates = {}      # mint -> state
        self.scan_queue = []      # (due_time, mint, reason)
        self.scanned = set()
        self.alerted = set()      # coins that got a Telegram alert; re-scanned at later checks
        self.hour_start = None
        self._last_scan_start = None   # scans start one per _scan_gap()
        self.scans_this_hour = 0
        self.max_scans_per_day = cfg.get("max_scans_per_day") or 0
        self.scans_today = 0
        self.scan_day = None
        self.last_autolabel = None
        self.stats = {"discovered": 0, "probes": 0, "scans": 0, "migrations": 0, "labels": 0}

        rpc_url = cfg.get("rpc_url") or "https://api.mainnet-beta.solana.com"
        if cfg.get("helius_key") and "mainnet-beta.solana.com" in rpc_url:
            rpc_url = "https://mainnet.helius-rpc.com/?api-key=" + cfg["helius_key"]
        self.rpc = cfg.get("rpc") or chain.Rpc(rpc_url, min_interval=0.26 if "mainnet-beta.solana.com" in rpc_url else 0.15)

    # --- discovery -------------------------------------------------------------

    def start_feed(self):
        if not self.poll:
            try:
                import importlib
                importlib.import_module("websocket")  # websocket-client
                self.feed = PumpPortalFeed(self.queue)
                if self.wallets:
                    wl = self.wallets.watchlist()
                    self.feed.set_accounts(wl)
                    _log("wallet watch: following %d wallets" % len(wl))
                self.feed.start()
                _log("discovery: PumpPortal websocket")
                return
            except ImportError:
                _log("websocket-client not installed (pip install websocket-client); falling back to RugCheck polling")
        self.feed = RugCheckPoller(self.queue)
        self.feed.start()
        _log("discovery: RugCheck new_tokens polling")

    def ingest(self, msg, now=None):
        # the feed thread's arrival stamp, not the time this loop got round to the message
        now = now or msg.get("_recv") or time.time()
        kind = msg.get("txType")
        mint = msg.get("mint")
        if not mint:
            return
        if kind == "create":
            if mint in self.candidates:
                return
            created = now
            if msg.get("createAt"):
                from .features import _parse_iso
                created = _parse_iso(msg["createAt"]) or now
            self.candidates[mint] = {
                "mint": mint, "created_at": created, "name": msg.get("name"), "symbol": msg.get("symbol"),
                "creator": msg.get("traderPublicKey"), "dev_buy_sol": _num(msg.get("solAmount")),
                "dev_buy_tokens": _num(msg.get("initialBuy")), "pool": msg.get("pool"),
                "next_check": 0, "complete": False, "migrated_at": None, "post_scan_queued": False, "narr": None,
            }
            if self.narrative:
                try:
                    self.candidates[mint]["narr"] = self.narrative.on_launch(mint, created, msg.get("symbol") or "", msg.get("name"), now)
                except Exception as e:
                    _log("narrative error: %s" % str(e)[:80])
            self.stats["discovered"] += 1
            self.day_stats["discovered"] += 1
            self._tap_start(mint, now)
        elif kind in ("buy", "sell"):
            self.on_trade(msg, now)
        elif kind == "migrate":
            self.stats["migrations"] += 1
            self.day_stats["migrations"] += 1
            self.feed_book({"kind": "migrate", "t": now, "mint": mint})
            st = self.candidates.get(mint)
            if st is None:
                st = self.candidates[mint] = {"mint": mint, "created_at": None, "name": None, "symbol": None, "creator": None,
                                              "dev_buy_sol": None, "dev_buy_tokens": None, "pool": msg.get("pool"),
                                              "next_check": len(self.checks), "complete": True, "migrated_at": now, "post_scan_queued": False}
            already = st.get("complete")
            st["complete"] = True
            st["migrated_at"] = st.get("migrated_at") or now
            self._queue_post_migration(st, now)
            if self.notify_graduations and not already and mint in self.scanned:
                self.telegram.send("graduated: %s %s\nhttps://pump.fun/coin/%s" % (st.get("symbol") or "", mint, mint))

    def _queue_post_migration(self, st, now):
        """Two scans: one right at migration (features observed before the
        20-minute window the literature says decides survival, so a model
        trained on it is honest) and one after the window (descriptive).
        run_due_scans gives the first one the slots; with more migrations
        than slots the second runs only when no migration is fresh."""
        if st["post_scan_queued"]:
            return
        st["post_scan_queued"] = True
        self.scan_queue.append((st["migrated_at"], st["mint"], "at-migration"))
        self.scan_queue.append((st["migrated_at"] + self.post_migration_minutes * 60, st["mint"], "post-migration"))

    # --- wallet watch and trade taps ----------------------------------------------------

    def on_trade(self, msg, now=None):
        """A trade from the account feed (a watched wallet) or a token tap (a
        coin whose first minutes we record). Records early buyers for the
        grader; alerts and marks the coin when a graded wallet buys it young."""
        if not self.wallets:
            return
        now = now or time.time()
        mint = msg.get("mint")
        st = self.candidates.get(mint)
        created_at = st.get("created_at") if st else None
        tap = self.taps.get(mint)
        is_buy = (msg.get("txType") or "").lower() == "buy"
        wallet = msg.get("traderPublicKey")
        if tap is not None and is_buy and wallet:
            tap["rank"] += 1
            sol = _num(msg.get("solAmount")) or 0.0
            if tap["rank"] <= 20 or sol >= 1.0:
                ev = (wallet, now, sol, tap["rank"], (now - created_at) if created_at else None)
                if tap["flushed"]:
                    self.wallets.record(wallet, mint, now, kind="tap", sol=sol, pos=tap["rank"], age=ev[4])
                elif len(tap["buf"]) < 40:
                    tap["buf"].append(ev)
        if wallet not in self.wallets.watchset:
            return
        try:
            a = self.wallets.on_trade(msg, created_at, now)
        except Exception as e:
            _log("wallet watch error: %s" % str(e)[:80])
            return
        if not a:
            return
        if st is None:
            # a watched wallet bought a coin the create feed has not delivered: probe it anyway
            st = self.candidates[mint] = {"mint": mint, "created_at": now, "name": None, "symbol": None, "creator": None,
                                          "dev_buy_sol": None, "dev_buy_tokens": None, "pool": msg.get("pool"),
                                          "next_check": 0, "complete": False, "migrated_at": None, "post_scan_queued": False, "narr": None}
        if not a.get("price"):
            # the account feed does not carry the curve reserves; one read gives the price the follower would pay
            try:
                c = chain.get_bonding_curve(self.rpc, mint)
                if c and c.get("exists") and not c.get("complete") and c.get("quote") == "SOL":
                    from . import strategies as _S
                    a["price"] = _S.curve_price_sol(c.get("sol_in_curve") or 0.0)
            except Exception as e:
                _log("wallet follow price read failed %s: %s" % (mint[:8], str(e)[:60]))
        st.setdefault("watched_buys", []).append({"wallet": a["wallet"], "grade": a["grade"], "n": a["n"], "age": a["age"], "sol": a["sol"], "t": now})
        self.stats["wallet_alerts"] = self.stats.get("wallet_alerts", 0) + 1
        try:
            self.telegram.send(self.wallets.alert_text(a, st.get("symbol")))
        except Exception as e:
            _log("wallet alert error: %s" % str(e)[:80])
        self.feed_book({"kind": "wallet_buy", "t": now, "mint": mint, "price": a["price"], "wallet": a["wallet"],
                        "grade": a["grade"], "n": a["n"], "age": a["age"], "sol": a["sol"], "created_at": created_at})
        if mint not in self.scanned and a["price"]:
            self.scan_queue.append((now, mint, "wallet-buy"))
            self.scanned.add(mint)

    MAX_LIVE_TAPS = 1500   # safety cap on token subscriptions; normal load is a few dozen

    def _tap_start(self, mint, now):
        if mint in self.taps or not self.wallets:
            return
        if getattr(getattr(self, "feed", None), "trades_refused", False):
            return                  # PumpPortal sends this socket no trades: a tap would record nothing
        if len(self.taps) >= self.MAX_LIVE_TAPS:
            self.stats["taps_skipped"] = self.stats.get("taps_skipped", 0) + 1
            return
        self.taps[mint] = {"started": now, "rank": 0, "buf": [], "flushed": False}
        self._tap_sub.append(mint)

    def _tap_keep(self, mint):
        """The coin drew money by its 2-minute probe: hand its first buyers to the grader."""
        tap = self.taps.get(mint)
        if not tap or tap["flushed"]:
            return
        tap["flushed"] = True
        for wallet, t, sol, rank, age in tap["buf"]:
            self.wallets.record(wallet, mint, t, kind="tap", sol=sol, pos=rank, age=age)
        tap["buf"] = []

    def _tap_stop(self, mint):
        if self.taps.pop(mint, None) is None:
            return
        self._tap_unsub.append(mint)

    def _flush_tap_subscriptions(self):
        """Batch the subscription changes of the last tick onto the socket."""
        feed = getattr(self, "feed", None)
        if feed is not None and hasattr(feed, "subscribe_tokens"):
            feed.subscribe_tokens(self._tap_sub)
            feed.unsubscribe_tokens(self._tap_unsub)
        self._tap_sub, self._tap_unsub = [], []

    def _expire_taps(self, now, max_age=2100):
        for m in [m for m, t in self.taps.items() if now - t["started"] > max_age]:
            self._tap_stop(m)
        self._flush_tap_subscriptions()

    def _float_concentration(self, mint, curve):
        """Share of the tokens sold so far held by the top 10 wallets (the one
        curve-stage signal that separated graduates from dumps: 39% vs 80%).
        One holder read on the shared RPC budget; None if it fails."""
        try:
            holders = chain.get_largest_holders(self.rpc, mint)
        except Exception as e:
            _log("float read failed %s: %s" % (mint[:8], str(e)[:60]))
            return None
        circulating = max(1, chain.INITIAL_REAL_TOKEN_RESERVES - (curve.get("real_token_reserves") or 0))
        amounts = sorted((h["amount"] for h in holders if not h.get("is_program_owned")), reverse=True)
        return min(100.0, sum(amounts[:10]) / float(circulating) * 100.0) if amounts else None

    def refresh_watchlist(self):
        """Daily: regrade every wallet from the outcomes that arrived, then
        follow whoever earned it now."""
        if not self.wallets:
            return
        try:
            self.wallets.regrade()
            wl = self.wallets.watchlist()
            feed = getattr(self, "feed", None)
            if feed is not None and hasattr(feed, "set_accounts"):
                feed.set_accounts(wl)
            _log("wallet watch: following %d wallets; %s" % (len(wl), self.wallets.summary()))
        except Exception as e:
            _log("wallet regrade error: %s" % str(e)[:100])

    # --- strategy book --------------------------------------------------------------

    def feed_book(self, ev, strategies=True):
        """Mark open positions from the event and, unless strategies is False, let the
        strategies decide on it. A late probe is a true price for marking but not the
        2-minute (or 10-minute) decision point a strategy's entry rule is defined on."""
        if not self.book:
            return
        try:
            self.book.on_event(ev)
        except Exception as e:
            _log("book mark error: %s" % str(e)[:100])
        if not strategies:
            return
        for st in self.strategies:
            try:
                st.on_event(ev, self.book)
            except Exception as e:
                _log("strategy %s error: %s" % (st.name, str(e)[:100]))

    # --- probing and criteria ----------------------------------------------------

    def due_candidates(self, now):
        due = []
        for st in self.candidates.values():
            i = st["next_check"]
            if i >= len(self.checks) or st["created_at"] is None:
                continue
            if now >= st["created_at"] + self.checks[i] * 60:
                due.append(st)
        return due

    def passes(self, st, curve, t_minutes):
        if self.scan_all:
            return True
        narr = st.get("narr") or {}
        if narr.get("narr_score", 0) >= 2.0 and (curve.get("sol_in_curve") or 0) >= 1.0:
            return True  # first to a live story with any demand at all: worth a look
        if self.max_dev_buy_sol is not None and st.get("dev_buy_sol") is not None and st["dev_buy_sol"] > self.max_dev_buy_sol:
            return False
        sol = curve.get("sol_in_curve")
        progress = curve.get("progress_pct") or 0.0
        if self.min_progress is not None and progress < self.min_progress:
            return False
        if sol is not None:
            return sol >= self.min_sol
        return progress >= self.min_sol / 85.0 * 100.0  # non-SOL quote: same point on the curve

    def _probe_priority(self):
        p = getattr(self.rpc, "priority", None)
        return p() if p else contextlib.nullcontext()

    def tick(self, now=None, curves=None):
        live = now is None
        now = now or time.time()
        due = self.due_candidates(now)
        want = [st["mint"] for st in due]
        if self.paper and not self.paper.exit_rpc:
            want += [m for m in self.paper.open if m not in want]
        if not want:
            self._flush_tap_subscriptions()
            return
        if curves is None:
            try:
                with self._probe_priority():      # probes may spend the reserved part of the daily budget
                    curves = chain.get_bonding_curves(self.rpc, want)
            except Exception as e:
                _log("probe error: %s" % str(e)[:120])
                if "429" in str(e):
                    self.stats["rpc_429"] = self.stats.get("rpc_429", 0) + 5
                return
            if live:
                now = time.time()                 # a backlog takes seconds to read: lateness counts from the read
        self.last_curves = curves
        if self.paper and not self.paper.exit_rpc:
            try:
                self.paper.mark(curves, now)  # no exit thread configured: mark on the probe tick
            except Exception as e:
                _log("paper mark error: %s" % str(e)[:120])
        if not due:
            return
        for st in due:
            i = st["next_check"]
            # A slot that was missed entirely (RPC down, loop blocked) is skipped, not back-filled
            # minutes or hours later under its own name: take the latest slot that has arrived.
            while i + 1 < len(self.checks) and now >= st["created_at"] + self.checks[i + 1] * 60:
                i += 1
            if i > st["next_check"]:
                self.stats["probes_skipped"] = self.stats.get("probes_skipped", 0) + i - st["next_check"]
            t_minutes = self.checks[i]
            late_s = round(max(0.0, now - (st["created_at"] + t_minutes * 60)), 1)
            on_time = late_s <= self.probe_late_s
            if not on_time:
                self.stats["probes_late"] = self.stats.get("probes_late", 0) + 1
            st["next_check"] = i + 1
            curve = curves.get(st["mint"])
            if not curve or not curve.get("exists"):
                dataset.log_probe({"mint": st["mint"], "created_at": st["created_at"], "t_minutes": t_minutes,
                                   "probed_at": int(now), "late_s": late_s, "exists": False,
                                   "dev_buy_sol": st.get("dev_buy_sol")}, self.data_dir)
                st["next_check"] = len(self.checks)  # account gone: stop probing
                self._tap_stop(st["mint"])
                self.feed_book({"kind": "probe", "t": now, "mint": st["mint"], "t_minutes": t_minutes, "curve": {"exists": False},
                                "created_at": st["created_at"], "symbol": st.get("symbol"), "late_s": late_s}, strategies=on_time)
                continue
            self.stats["probes"] += 1
            if self.narrative and t_minutes == self.checks[0]:
                # rescore before the book sees the probe: by now the copies that reveal a first exist
                try:
                    st["narr"] = self.narrative.on_probe(st["mint"], st["created_at"], st.get("symbol") or "", st.get("name"))
                    if on_time and (curve.get("sol_in_curve") or 0) >= 1.0 and not curve.get("complete"):
                        self.narrative.alert(st["mint"], st["narr"], st.get("symbol") or "", st.get("name"), curve.get("sol_in_curve"), st["created_at"])
                except Exception as e:
                    _log("narrative rescore error: %s" % str(e)[:80])
            if self.paper and on_time:
                try:
                    pos = self.paper.note_probe(st["mint"], t_minutes, curve, st["created_at"], st.get("symbol"), now, narr=st.get("narr"))
                    if isinstance(pos, dict) and pos.get("entry_reason") == "narrative":
                        self._queue_entry_scan(st["mint"], now)   # after the entry, and never an input to it
                except Exception as e:
                    _log("paper candidate error: %s" % str(e)[:80])
            sol_now = curve.get("sol_in_curve") or 0.0
            if not st.get("tap_decided"):
                # the first probe actually made decides whether this coin's first buyers are graded
                st["tap_decided"] = True
                if t_minutes < 30 and sol_now >= self.tap_min_sol and not curve.get("complete") and curve.get("quote") == "SOL":
                    self._tap_keep(st["mint"])      # its first buyers are worth grading; keep recording
                else:
                    self._tap_stop(st["mint"])
            elif t_minutes >= 30 or curve.get("complete"):
                self._tap_stop(st["mint"])
            float30 = None
            if on_time and t_minutes == 30 and sol_now >= 5.0 and not curve.get("complete") and curve.get("real_token_reserves") is not None:
                float30 = self._float_concentration(st["mint"], curve)
            self.feed_book({"kind": "probe", "t": now, "mint": st["mint"], "t_minutes": t_minutes, "curve": curve,
                            "created_at": st["created_at"], "symbol": st.get("symbol"), "dev_buy_sol": st.get("dev_buy_sol"),
                            "narr": st.get("narr"), "watched_buys": st.get("watched_buys"), "top10_circ_pct_30m": float30,
                            "late_s": late_s}, strategies=on_time)
            wb = st.get("watched_buys") or []
            row = {
                "mint": st["mint"], "created_at": st["created_at"], "t_minutes": t_minutes, "probed_at": int(now), "late_s": late_s,
                "exists": True, "sol_in_curve": curve.get("sol_in_curve"), "progress_pct": curve.get("progress_pct"),
                "complete": curve.get("complete"), "quote": curve.get("quote"), "mayhem": curve.get("mayhem"),
                "dev_buy_sol": st.get("dev_buy_sol"), "dev_buy_tokens": st.get("dev_buy_tokens"),
                "creator": curve.get("creator") or st.get("creator"), "symbol": st.get("symbol"), "name": st.get("name"),
                "watched_buys": len(wb), "watched_grade_max": max((b["grade"] or 0) for b in wb) if wb else None,
                "watched_first_age": min((b["age"] for b in wb if b["age"] is not None), default=None) if wb else None,
                "top10_circ_pct_30m": float30,
            }
            if st.get("narr"):
                row.update({k: v for k, v in st["narr"].items() if k in ("narr_term", "narr_burst_ratio", "narr_position", "narr_first", "narr_score", "narr_offplatform_terms")})
            dataset.log_probe(row, self.data_dir)
            if on_time and t_minutes == self.checks[0]:
                self._queue_crowd(st, curve, now, late_s)   # after every decision of this probe, and an input to none
            if curve.get("complete"):
                st["complete"] = True
                st["migrated_at"] = st["migrated_at"] or now
                st["next_check"] = len(self.checks)
                if on_time:
                    self._queue_post_migration(st, now)
                # else: the migration happened at some unknown earlier time; an "at-migration" scan now would be mislabeled
                if self.notify_graduations and st["mint"] in self.scanned:
                    self.telegram.send("graduated: %s %s\nhttps://pump.fun/coin/%s" % (st.get("symbol") or "", st["mint"], st["mint"]))
                continue
            if not on_time:
                continue   # recorded and marked above; a late read is not a scan decision point
            sol_txt = ("%.1f SOL in curve" % curve["sol_in_curve"]) if curve.get("sol_in_curve") is not None else ("%s-quoted curve" % curve.get("quote", "?"))
            desc = "check %gm: %s, %.0f%%" % (t_minutes, sol_txt, curve.get("progress_pct") or 0)
            if st["mint"] not in self.scanned and self.passes(st, curve, t_minutes):
                self.scan_queue.append((now, st["mint"], desc))
                self.scanned.add(st["mint"])
            elif st["mint"] in self.alerted:
                self.scan_queue.append((now, st["mint"], "follow-up " + desc))
        # forget candidates that are fully probed and have no scan pending
        queued = set(q[1] for q in self.scan_queue)
        for m in [m for m, st in self.candidates.items() if st["next_check"] >= len(self.checks) and m not in queued]:
            del self.candidates[m]
        self._flush_tap_subscriptions()

    # --- scanning ---------------------------------------------------------------------

    def _rpc_room_for_scan(self):
        """Whether the RPC calls left today for anything but probes cover a whole scan. The
        part kept for the probes shrinks through the UTC day (chain.Rpc.reserve_now), so on
        a busy evening the room reopens a few calls at a time; a scan started on a few calls
        would lose its chain reads halfway, hence SCAN_RPC_ROOM and not merely "any left"."""
        room = getattr(self.rpc, "room", None)
        if room is not None:
            left = room()
            return left is None or left >= SCAN_RPC_ROOM
        budget_left = getattr(self.rpc, "budget_left", None)
        return budget_left is None or bool(budget_left())

    def _scan_gap(self):
        """Seconds between scan starts: the hourly and the daily budget spread evenly over the
        clock, so that each slot can go to a coin that has just become due. Opening an hour's
        slots together served a backlog, and the daily cap ended the day's scans hours early."""
        gap = 3600.0 / self.max_scans_per_hour if self.max_scans_per_hour else 0.0
        if self.max_scans_per_day:
            gap = max(gap, 86400.0 / self.max_scans_per_day)
        return gap

    def run_due_scans(self, now=None, max_late_seconds=3600, max_scans=None):
        """Start the scan that is due, if a slot is open. One scan starts per _scan_gap() and it
        goes to the newest coin: a migration that has just happened first, then whatever else
        became due most recently. Served oldest first, the at-migration scan ran a median of 55
        minutes after the migration and two coins in three were already drained when read.
        max_scans bounds how many one call may run (a scan takes 30-60 s and runs in the probe
        loop, so run() does one per pass and probes in between)."""
        now = now or time.time()
        done = 0
        if self.hour_start is None or now - self.hour_start >= 3600:
            self.hour_start, self.scans_this_hour = now, 0
        # A scan is a snapshot at a decision time; one that cannot start near that time is a
        # different (and misleading) sample, so it is dropped instead of run late. The count is
        # in the 5-minute report.
        stale = [q for q in self.scan_queue
                 if now - q[0] > (min(max_late_seconds, AT_MIGRATION_MAX_LATE_S) if q[2] == "at-migration" else max_late_seconds)]
        if stale:
            for q in stale:
                self.scan_queue.remove(q)
            self.stats["dropped"] = self.stats.get("dropped", 0) + len(stale)
        ready = [q for q in self.scan_queue if q[0] <= now]
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        if day != self.scan_day:
            self.scan_day, self.scans_today = day, 0
        if ready and not self._rpc_room_for_scan():
            # A scan without its RPC reads has no holder, bundle or early-buyer features. Those
            # blanks looked like data (they were median-imputed downstream), so do not scan at all.
            if now - getattr(self, "_last_scan_budget_log", 0) >= 3600:
                self._last_scan_budget_log = now
                _log("scans paused: the RPC budget left today is kept for probes; %d queued" % len(self.scan_queue))
            return
        gap = self._scan_gap()
        # newest first: the at-migration scan is the one the rug model is tested on and is only
        # that while the migration is minutes old; after it, whatever became due last
        for q in sorted(ready, key=lambda q: (0 if q[2] == "at-migration" else 1, -q[0])):
            if self._last_scan_start is not None and 0 <= now - self._last_scan_start < gap:
                return
            if self.scans_this_hour >= self.max_scans_per_hour:
                _log("scan budget for this hour used (%d); %d queued" % (self.max_scans_per_hour, len(self.scan_queue)))
                return
            if self.max_scans_per_day and self.scans_today >= self.max_scans_per_day:
                return
            if max_scans is not None and done >= max_scans:
                return
            done += 1
            self.scan_queue.remove(q)
            due, mint, reason = q
            self._last_scan_start = now     # a failed scan uses its slot too: a failing source must not burn through the queue
            try:
                result = self.on_scan(mint, self.cfg)
                dataset.log_scan(result, self.data_dir, reason, extra={"scan_late_s": round(now - due, 1)})
                self.scans_this_hour += 1
                self.scans_today += 1
                self.stats["scans"] += 1
                self.day_stats["scans"] += 1
                sc = result["score"]
                f = result["features"]
                _log("scan %s %s | %s | risk %s | p(%s)=%.1f%% | %s, %.0f s after it was due" % (
                    mint, f.get("symbol") or "", sc["verdict"], sc["risk_score"], sc["outcome_label"].split(" ")[0],
                    sc["outcome_probability"] * 100, reason, now - due))
                failed = ["%s (%s)" % (k, v) for k, v in (result.get("sources") or {}).items() if v not in ("ok", "empty")]
                if failed:
                    _log("  sources failed: " + "; ".join(failed))
                    self.stats["rpc_429"] = self.stats.get("rpc_429", 0) + sum(1 for v in failed if "429" in v)
            except Exception as e:
                _log("scan error %s: %s" % (mint, str(e)[:120]))
                continue
            try:
                if reason.startswith("follow-up") or reason in ("at-migration", "post-migration"):
                    if mint in self.alerted:
                        self.telegram.send(notify.scan_message(result, reason))
                elif self.should_alert(result):
                    self.day_stats["alerts"] += 1
                    self.alerted.add(mint)
                    self.telegram.send(notify.scan_message(result, reason))
            except Exception as e:
                _log("alert error %s: %s" % (mint, str(e)[:120]))
            if self.paper:
                try:
                    self.paper.note_scan(result)
                except Exception as e:
                    _log("paper note error %s: %s" % (mint, str(e)[:120]))
            if self.wallets and f.get("early_wallets"):
                try:
                    self.wallets.record_early_buyers(mint, f["early_wallets"], now)
                except Exception as e:
                    _log("wallet record error %s: %s" % (mint, str(e)[:80]))
            self.feed_book({"kind": "scan", "t": time.time(), "mint": mint, "reason": reason, "verdict": sc["verdict"],
                            "fired": [r["id"] for r in (sc.get("fired") or [])],
                            "risk": sc["risk_score"], "features": f})

    # --- the crowd snapshot: trades, volume and holders at the 2-minute probe ----------------

    def _queue_crowd(self, st, curve, now, late_s=None):
        """Ask for the crowd snapshot of a coin that has just had an on-time 2-minute probe
        with crowd_min_sol in its curve: how many buys and sells, how much volume, how many
        holders (scanner/crowd.py).

        Record only. It is queued after the probe's decisions have been made, the reads
        happen in a worker thread, and the row goes to crowd.jsonl. Nothing reads it back:
        it is not on the probe row, not in the book's event, not seen by the paper trader,
        the strategies, the rules or the alerts. The probe loop makes no HTTP call for it
        and it uses none of the RPC budget. A full queue drops the coin and counts it."""
        if self.crowd_min_sol is None or curve.get("complete") or curve.get("quote") != "SOL":
            return False
        sol = curve.get("sol_in_curve")
        if sol is None or sol < self.crowd_min_sol:
            return False
        item = {"mint": st["mint"], "created_at": st["created_at"], "t_minutes": self.checks[0], "probed_at": round(now, 1),
                "late_s": late_s, "sol_in_curve": sol, "curve_addr": curve.get("bonding_curve")}
        try:
            self._crowd_queue.put_nowait(item)
        except queue.Full:
            self.stats["crowd_missed"] = self.stats.get("crowd_missed", 0) + 1
            return False
        return True

    def _start_crowd_worker(self):
        if self.crowd_min_sol is None or self._crowd_thread is not None:
            return
        self._crowd_thread = threading.Thread(target=self._crowd_worker, daemon=True)
        self._crowd_thread.start()

    def _crowd_worker(self):
        while True:
            try:
                self._crowd_run_once(block=True)
            except Exception as e:
                _log("crowd read error: %s" % str(e)[:100])
                time.sleep(5)

    def _crowd_run_once(self, block=False):
        """Read everything queued, 30 coins to a DexScreener call. Returns the number read."""
        done = 0
        while True:
            batch = []
            try:
                batch.append(self._crowd_queue.get(timeout=30) if block and not done else self._crowd_queue.get_nowait())
                while len(batch) < CROWD_BATCH:
                    batch.append(self._crowd_queue.get_nowait())
            except queue.Empty:
                pass
            if not batch:
                return done
            self._crowd_read(batch)
            done += len(batch)

    def _crowd_read(self, batch):
        """Worker: one DexScreener call for the batch, then one RugCheck call a coin. A read
        that fails or comes too late leaves its fields None and says why in `dex` or `rc`."""
        clock = self._crowd_clock
        fresh = [b for b in batch if clock() - b["probed_at"] <= CROWD_MAX_LATE_S]
        pairs, dex_err = None, "skipped: late"
        if fresh:
            try:
                pairs, dex_err = self._crowd_dex([b["mint"] for b in fresh]), None
            except Exception as e:
                dex_err = "%s: %s" % (type(e).__name__, chain.redact(e)[:80])
        dex_at = clock()
        for b in batch:
            row = {"mint": b["mint"], "created_at": b["created_at"], "t_minutes": b["t_minutes"], "probed_at": b["probed_at"],
                   "late_s": b["late_s"], "sol_in_curve": b["sol_in_curve"]}
            is_fresh = b in fresh
            tr = crowd.trades(pairs, b["mint"]) if (is_fresh and pairs is not None) else dict(crowd.NO_TRADES)
            row.update(tr)
            row["dex"] = ("skipped: late" if not is_fresh else dex_err) or ("ok" if tr["buys"] is not None else "not listed")
            # seconds from the coin's creation, and from its probe, to the DexScreener answer
            row["age_s"], row["read_late_s"] = round(dex_at - b["created_at"], 1), round(dex_at - b["probed_at"], 1)
            hold, rc = dict(crowd.NO_HOLDERS), None
            if clock() - b["probed_at"] > CROWD_MAX_LATE_S:
                rc = "skipped: late"
            elif clock() < self._crowd_rc_pause_until:
                rc = "skipped: rugcheck paused"
            else:
                wait = self._crowd_last_rc + CROWD_RC_GAP_S - clock()
                if wait > 0:
                    self._crowd_sleep(wait)
                self._crowd_last_rc = clock()
                try:
                    hold = crowd.holders(self._crowd_rc(b["mint"]), b.get("curve_addr"), b["sol_in_curve"])
                    rc = "ok" if hold["holders"] is not None else "empty"
                except Exception as e:
                    rc = "%s: %s" % (type(e).__name__, chain.redact(e)[:80])
                    if "429" in str(e):
                        self._crowd_rc_pause_until = clock() + CROWD_RC_PAUSE_S
                        _log("crowd: RugCheck is rate-limiting; holder reads paused for %d minutes" % (CROWD_RC_PAUSE_S // 60))
            row.update(hold)
            row["rc"] = rc
            row["holders_late_s"] = round(clock() - b["probed_at"], 1) if rc in ("ok", "empty") else None
            self._crowd_results.put(row)

    def _drain_crowd(self):
        """Main loop: write the rows the worker has finished."""
        while True:
            try:
                row = self._crowd_results.get_nowait()
            except queue.Empty:
                return
            try:
                dataset.log_crowd(row, self.data_dir)
                self.stats["crowd_rows"] = self.stats.get("crowd_rows", 0) + 1
                if row.get("buys") is None:
                    self.stats["crowd_no_trades"] = self.stats.get("crowd_no_trades", 0) + 1
                if row.get("holders") is None:
                    self.stats["crowd_no_holders"] = self.stats.get("crowd_no_holders", 0) + 1
            except Exception as e:
                self.stats["crowd_missed"] = self.stats.get("crowd_missed", 0) + 1
                _log("crowd row not recorded: %s" % str(e)[:100])

    # --- record-only scans of narrative entries --------------------------------------------

    def _queue_entry_scan(self, mint, now=None):
        """Scan a coin the paper trader has just entered on a story match, to find out
        afterwards whether the scanner's verdict at entry separates the entries that dump.

        Record only. The entry has already been made and nothing reads the result back:
        it is written to scans.jsonl with reason ENTRY_SCAN_REASON and that is all. No
        alert, no follow-up scan, no paper-trader, book or wallet-grader input, and it
        does not count against the hourly or daily scan budget, so the regular scans are
        the ones they would have been. It runs in its own thread because a scan takes
        30-60 s and the probe loop must not wait for it: a held loop makes probes late,
        and a late 2-minute probe is not an entry. Skipped (and counted) when the RPC
        budget left today is kept for probes, since a scan without its chain reads is
        blanks, and past entry_scans_per_day."""
        now = now or time.time()
        if self.on_scan is None or not self.entry_scans_per_day:
            return False
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        if day != self._entry_scan_day:
            self._entry_scan_day, self._entry_scans_today = day, 0
        why = None
        if self._entry_scans_today >= self.entry_scans_per_day:
            why = "%d already taken today" % self._entry_scans_today
        elif not self._rpc_room_for_scan():
            why = "the RPC budget left today is kept for probes"
        if why:
            self.stats["entry_scans_missed"] = self.stats.get("entry_scans_missed", 0) + 1
            _log("entry scan %s skipped: %s" % (mint, why))
            return False
        self._entry_scans_today += 1
        th = threading.Thread(target=self._entry_scan, args=(mint, time.time()), daemon=True)
        self._entry_scan_threads.append(th)
        th.start()
        return True

    def _entry_scan(self, mint, queued_at):
        """Worker: run one scan and hand the result to the main loop."""
        result, err = None, None
        try:
            result = self.on_scan(mint, self.cfg)
            if not result:
                err = "no result"
        except Exception as e:
            err = str(e)[:120] or type(e).__name__
        self._entry_scan_results.put((mint, time.time() - queued_at, result, err))

    def _drain_entry_scans(self):
        """Main loop: write the rows of the entry scans that have finished."""
        self._entry_scan_threads = [t for t in self._entry_scan_threads if t.is_alive()]
        while True:
            try:
                mint, took, result, err = self._entry_scan_results.get_nowait()
            except queue.Empty:
                return
            try:
                if err:
                    raise RuntimeError(err)
                # entry_scan_s: seconds from the entry to the end of the scan. A position that
                # was closed sooner was scanned after its outcome and is not evidence.
                dataset.log_scan(result, self.data_dir, ENTRY_SCAN_REASON, extra={"entry_scan_s": round(took, 1)})
                self.stats["entry_scans"] = self.stats.get("entry_scans", 0) + 1
                sc, f = result["score"], result["features"]
                _log("scan %s %s | %s | risk %s | %s, recorded only, done %.0f s after entry" % (
                    mint, f.get("symbol") or "", sc["verdict"], sc["risk_score"], ENTRY_SCAN_REASON, took))
                failed = ["%s (%s)" % (k, v) for k, v in (result.get("sources") or {}).items() if v not in ("ok", "empty")]
                if failed:
                    _log("  sources failed: " + "; ".join(failed))
            except Exception as e:
                self.stats["entry_scans_missed"] = self.stats.get("entry_scans_missed", 0) + 1
                _log("entry scan %s not recorded: %s" % (mint, str(e)[:120]))

    def should_alert(self, result):
        sc = result["score"]
        if sc["risk_score"] > self.notify_max_risk:
            return False
        p = result.get("model_probability")
        if p is None:
            p = sc["outcome_probability"]
        return p >= self.notify_min_prob

    # --- labeling ----------------------------------------------------------------------

    def maybe_autolabel(self, now=None, background=False):
        """Hourly labeling pass, then the retrain and the daily summary when due.

        A pass is hundreds of network reads and took 40-50 minutes. Run inline it
        stopped the main loop for that long: no probes, and every launch that
        arrived meanwhile was stamped with the time the loop came back. With
        background=True (what run() uses) the reads happen in a worker thread; the
        label events it produces are queued and applied here, so the book and the
        strategies are still only ever touched by the main loop."""
        now = now or time.time()
        self._drain_labels()
        if self._label_thread is not None:
            if self._label_thread.is_alive():
                return
            self._label_thread = None
            self._drain_labels()
            self._after_labels(time.time())
            return
        if self.last_autolabel is None:
            self.last_autolabel = now
            return
        if now - self.last_autolabel < self.autolabel_every:
            return
        if background:
            self._label_thread = threading.Thread(target=self._label_pass, args=(self._label_results.put, None), daemon=True)
            self._label_thread.start()
            return
        self._label_pass(self.feed_book, now)
        self._after_labels(now)

    def _label_pass(self, on_label, now=None):
        # Probe labels first: one call per 100 launches, and they close the book's positions and
        # feed the wallet grader. The scan re-checks are the expensive part and take what is left.
        n = 0
        for step in (lambda: autolabel_probes(self.rpc, self.data_dir, 24, on_label=on_label),
                     lambda: autolabel_scans(self.cfg, 24, on_label=on_label, max_age_days=self.label_max_age_days, log=_log)):
            try:
                n += step()
            except Exception as e:
                _log("autolabel error: %s" % str(e)[:120])
        self.stats["labels"] += n
        _log("autolabel: %d new labels" % n)
        try:
            self.maybe_retrain(now or time.time())     # slow as well; reads files and writes model files only
        except Exception as e:
            _log("retrain error: %s" % str(e)[:120])

    def _drain_labels(self):
        while True:
            try:
                ev = self._label_results.get_nowait()
            except queue.Empty:
                return
            self.feed_book(ev)

    def _after_labels(self, now):
        # The hour between passes runs from the end of one. It used to run from the start,
        # so passes longer than the gap ran back to back, each spending the same RPC calls.
        self.last_autolabel = now
        if self.book:
            try:
                self.book.expire(now)
            except Exception as e:
                _log("book expire error: %s" % str(e)[:100])
        self.maybe_daily_summary(now)

    def health_check(self, now=None):
        """Warn (at most hourly) when discovery or the RPC has gone quiet, so a
        dead feed or an exhausted RPC plan is noticed the same day."""
        now = now or time.time()
        last = getattr(self, "_last_health_warn", 0)
        if now - last < 3600:
            return
        problems = []
        feed = getattr(self, "feed", None)
        lm = getattr(feed, "last_message_at", None)
        if feed is not None and lm is not None and now - lm > 600:
            problems.append("no launches from the feed for %d min" % ((now - lm) / 60))
        if feed is not None and lm is None and now - getattr(self, "_started", now) > 600:
            problems.append("feed never delivered a launch")
        if self.stats.get("rpc_429", 0) >= 20:
            problems.append("%d RPC rate-limit failures since last warning (plan exhausted?)" % self.stats["rpc_429"])
            self.stats["rpc_429"] = 0
        if problems:
            self._last_health_warn = now
            msg = "pumpscan health: " + "; ".join(problems)
            _log(msg)
            self.telegram.send(msg)

    def maybe_retrain(self, now):
        if not self.retrain_hours:
            return
        if self.last_retrain is None:
            self.last_retrain = now
            return
        if now - self.last_retrain < self.retrain_hours * 3600:
            return
        self.last_retrain = now
        try:
            import train
        except ImportError:
            return
        lines = []
        for stage in ("probe", "pregrad", "postgrad"):
            try:
                model = train.fit(stage, self.data_dir, min_rows=100)
                if model:
                    lines.append("%s model refit: %d rows, %d positives" % (stage, model["rows"], model["positives"]))
            except Exception as e:
                lines.append("%s model: %s" % (stage, str(e)[:80]))
        if lines:
            _log("retrain: " + "; ".join(lines))
            self.telegram.send("retrain\n" + "\n".join(lines))
        try:
            import evaluate
            rep = evaluate.evaluate(self.data_dir, days=7)
            _log(rep["text"])
            self.telegram.send(evaluate.short_summary(rep))
            with open(os.path.join(self.data_dir, "eval_latest.json"), "w") as fh:
                json.dump({k: v for k, v in rep.items() if k != "text"}, fh, indent=1)
        except Exception as e:
            _log("evaluate error: %s" % str(e)[:120])
        try:
            sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "evaluation"))
            import evaluate_rugpull
            res = evaluate_rugpull.run(evaluate_rugpull.Args(data_dir=self.data_dir, split="auto", charts=None,
                                                                out=os.path.join(self.data_dir, "rugpull_eval_latest.json"), quiet=True))
            if res:
                line = evaluate_rugpull.one_line(res, "held-out rug detection, last 7 days")
                _log(line)
                self.telegram.send(line)
            else:
                _log("held-out rug detection: not enough labeled tokens in the last 7 days yet")
        except Exception as e:
            _log("rug-pull evaluation error: %s" % str(e)[:120])

    def maybe_daily_summary(self, now):
        if self.last_daily is None:
            self.last_daily = now
            return
        if now - self.last_daily < 86400:
            return
        self.last_daily = now
        d = self.day_stats
        msg = "pumpscan daily: %d launches seen, %d full scans, %d migrations, %d alerts, %d labels total" % (
            d["discovered"], d["scans"], d["migrations"], d["alerts"], self.stats["labels"])
        if self.paper:
            msg += "\n" + self.paper.summary()
        if self.book:
            msg += "\nbook:\n" + self.book.report()
        if self.narrative:
            msg += "\n" + self.narrative.summary()
        if self.wallets:
            self.refresh_watchlist()
            msg += "\n" + self.wallets.summary()
        _log(msg)
        self.telegram.send(msg)
        for k in d:
            d[k] = 0

    # --- main loop -----------------------------------------------------------------------

    def run(self):
        self._started = time.time()
        self.start_feed()
        if self.narrative and self.narrative.feeds:
            self.narrative.feeds.start()
        if self.paper:
            self.paper.start_exit_thread()
        self._start_crowd_worker()
        _log("watching: checks at %s min, min %.1f SOL in curve%s, max %d full scans/hour, telegram %s" % (
            ",".join(str(c) for c in self.checks), self.min_sol, " (scan all)" if self.scan_all else "",
            self.max_scans_per_hour, "on" if self.telegram.enabled else "off"))
        self.telegram.send("pumpscan watcher started")
        last_report = time.time()
        next_tick = 0.0
        while True:
            # feed messages are handled as they arrive (a watched wallet's buy is
            # worth seconds); probes, scans and labeling keep their own cadence
            try:
                self.ingest(self.queue.get(timeout=1.0))
                while True:
                    self.ingest(self.queue.get_nowait())
            except queue.Empty:
                pass
            except Exception as e:
                _log("ingest error: %s" % str(e)[:120])
            self._drain_entry_scans()
            self._drain_crowd()
            if time.time() < next_tick:
                continue
            next_tick = time.time() + self.tick_seconds
            self.tick()
            if self.paper:
                try:
                    self.paper.entry_pass()
                except Exception as e:
                    _log("paper entry error: %s" % str(e)[:120])
            self.run_due_scans(max_scans=1)
            self.maybe_autolabel(background=True)
            self.health_check()
            if time.time() - last_report >= 300:
                last_report = time.time()
                _log("5-min report: %d launches seen, %d probes, %d scans, %d migrations, %d candidates live, %d scans queued, %d dropped, rpc calls today %d%s, %d late probes, %d slots skipped%s" % (
                    self.stats["discovered"], self.stats["probes"], self.stats["scans"], self.stats["migrations"],
                    len(self.candidates), len(self.scan_queue), self.stats.get("dropped", 0), self.rpc.calls_today,
                    ("/%d" % self.rpc.daily_budget) if self.rpc.daily_budget else "",
                    self.stats.get("probes_late", 0), self.stats.get("probes_skipped", 0),
                    ", labeling pass running" if self._label_thread is not None else ""))
                if self.paper:
                    _log(self.paper.summary())
                if self.book:
                    _log(self.book.report())
                if self.wallets:
                    refused = getattr(getattr(self, "feed", None), "trades_refused", False)
                    _log(self.wallets.summary() + "; taps live %d%s" % (len(self.taps), ", trade feed refused by PumpPortal" if refused else ""))
                    self._expire_taps(time.time())
                if self.crowd_min_sol is not None:
                    _log("crowd snapshots: %d recorded, %d without trade counts, %d without holders, %d missed, %d waiting" % (
                        self.stats.get("crowd_rows", 0), self.stats.get("crowd_no_trades", 0), self.stats.get("crowd_no_holders", 0),
                        self.stats.get("crowd_missed", 0), self._crowd_queue.qsize()))
                if self.narrative:
                    _log(self.narrative.summary())
                    self.narrative.bursts.prune(time.time())
                    try:
                        self.narrative.bursts.save(self.narrative_path)
                    except Exception as e:
                        _log("narrative history save failed: %s" % str(e)[:80])


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


_too_old_logged = [None]
_unconfirmed = {}            # mint -> when to ask again about a coin that could not be labeled (in memory: a restart asks about all of them once)
UNCONFIRMED_RETRY_S = 12 * 3600
NO_POOL_RETRY_S = 7 * 86400  # no canonical pool (not a pump.fun launch): it will not have one tomorrow either
UNDECIDED_RETRY_S = 12 * 3600


def label_scan(scan, cfg, horizon_days=1, log=None):
    """Re-read one scanned coin and write its label. Returns the label event, or None when
    nothing was written. A surviving outcome needs the canonical pool to bear it out
    (dataset.confirm_outcome). When the pool contradicts a quote of another pool the coin is
    not asked about again for 12 hours, and for a week when it has no such pool: each
    re-check costs six or seven RPC calls, and coins re-read every hour are what emptied
    the daily budget in November.

    A coin that cannot be judged although nothing was missing from the read (still on its
    curve, see dataset.undecided_for_now) also waits 12 hours. Most of the narrative-entry
    scans are such coins, and by 17 Dec 2026 re-reading 44 of them every hour took about
    5,900 of the day's 14,000 calls. A coin whose read lacked something is asked about at
    the next pass, as before."""
    from . import features
    mint = scan["mint"]
    if time.time() < _unconfirmed.get(mint, 0):
        return None
    _unconfirmed.pop(mint, None)
    raw, _ = sources.collect(mint, cfg)
    quote = features.build(mint, raw)
    rpc = cfg.get("rpc") or chain.Rpc(cfg.get("rpc_url") or "https://api.mainnet-beta.solana.com", min_interval=0.26)
    pools = []

    def read_pool(m, quote_mint):
        pools.append(chain.get_canonical_pool(rpc, m, quote_mint))
        return pools[0]
    try:
        outcome, seen = dataset.confirm_outcome(scan, quote, read_pool)
    except Exception as e:          # the pool read failed: no label now, the next pass asks again
        if log:
            log("label: pool of %s not read (%s); left for the next pass" % (mint, chain.redact(e)[:80]))
        return None
    if not outcome:
        if pools:
            missing = pools[0] is not None and not pools[0].get("exists")
            _unconfirmed[mint] = time.time() + (NO_POOL_RETRY_S if missing else UNCONFIRMED_RETRY_S)
            if log:
                log("label: %s not written, %s ($%.0f liquidity quoted)" % (
                    mint, "it has no pump.fun pool to check" if missing else "its pool does not bear out the quote", quote.get("liquidity_usd") or 0))
        elif dataset.undecided_for_now(scan, quote):
            _unconfirmed[mint] = time.time() + UNDECIDED_RETRY_S
        return None
    extra = dataset.label_extra(quote, seen)
    if log and extra and "quoted_price" in extra:
        log("label: %s is %s by its pool, the quote was wrong ($%.0f liquidity quoted, $%.0f there)" % (
            mint, outcome, extra.get("quoted_liquidity") or 0, seen["liquidity_usd"]))
    dataset.add_label(mint, outcome, "autolabel", cfg["data_dir"], price_now=seen.get("price_usd"),
                      liquidity_now=seen.get("liquidity_usd"), horizon_days=horizon_days, extra=extra)
    return {"kind": "label", "t": time.time(), "mint": mint, "horizon_days": horizon_days, "outcome": outcome,
            "price_now": seen.get("price_usd"), "liquidity_now": seen.get("liquidity_usd")}


def autolabel_scans(cfg, min_age_hours=24, on_label=None, max_age_days=None, log=None):
    """Re-check every full scan older than min_age_hours and write a 1-day
    outcome label; then, for coins that survived day one, write 3- and 7-day
    labels when those horizons arrive. Survivors are rare, so the extra reads
    are a few dozen a day.

    max_age_days: a scan judge_outcome still cannot decide that long after it
    was due is no longer re-fetched. Without the cutoff about 590 such scans
    (most over a month old) were re-read on every pass, some 3,900 RPC calls an
    hour, which is what emptied the daily budget. No label is written for
    them; they stay unlabeled, as they were. The pass also stops as soon as the
    part of the budget open to it is used."""
    stats = {}
    pending = dataset.unlabeled_scans(min_age_hours, cfg["data_dir"],
                                      max_age_hours=max_age_days * 24 if max_age_days else None, stats=stats)
    if log and stats.get("too_old") and stats["too_old"] != _too_old_logged[0]:
        _too_old_logged[0] = stats["too_old"]
        log("autolabel: %d scans still undecided after %d days are no longer re-checked" % (stats["too_old"], max_age_days))
    rpc = cfg.get("rpc")
    budget_left = getattr(rpc, "budget_left", None)
    quick = dict(cfg, social=False, fast=True)
    written = []
    for k, scan in enumerate(pending):
        if budget_left is not None and not budget_left():
            if log:
                log("autolabel: RPC budget for labeling is used today; %d scans wait for the next pass" % (len(pending) - k))
            break
        ev = label_scan(scan, quick, log=log)
        if ev:
            written.append(ev)
    waiting = sum(1 for scan in pending if time.time() < _unconfirmed.get(scan["mint"], 0))
    if log and waiting:
        log("autolabel: %d scans that could not be labeled wait for a later pass" % waiting)
    for horizon in (3, 7):
        for scan in dataset.scans_due_for_horizon(horizon, cfg["data_dir"], max_late_days=max_age_days)[:60]:
            if budget_left is not None and not budget_left():
                break
            ev = label_scan(scan, quick, horizon_days=horizon, log=log)
            if ev:
                written.append(ev)
    if on_label:
        for ev in written:
            on_label(ev)
    return len(written)


def autolabel_probes(rpc, data_dir, min_age_hours=24, on_label=None):
    """Label every probed launch older than min_age_hours by one batched curve
    read: complete -> graduated, otherwise not_graduated. Emits a final probe
    event per launch so curve positions in the book close at day end."""
    mints = dataset.unlabeled_probe_mints(min_age_hours, data_dir)
    n = 0
    for i in range(0, len(mints), 100):
        chunk = mints[i:i + 100]
        curves = chain.get_bonding_curves(rpc, chunk)
        for m in chunk:
            c = curves.get(m)
            if c is None:
                dataset.add_probe_label(m, "gone", data_dir)
            elif c.get("complete"):
                dataset.add_probe_label(m, "graduated", data_dir, final_sol=c.get("sol_in_curve"), final_progress=100.0)
            else:
                dataset.add_probe_label(m, "not_graduated", data_dir, final_sol=c.get("sol_in_curve"), final_progress=c.get("progress_pct"))
            n += 1
            if on_label:
                on_label({"kind": "probe", "t": time.time(), "mint": m, "t_minutes": 1440, "curve": c or {"exists": False}, "created_at": None})
        time.sleep(0.5)  # stay under per-second RPC limits on long label passes
    return n
