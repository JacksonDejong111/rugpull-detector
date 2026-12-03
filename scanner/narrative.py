"""Narrative detector: which stories are live right now, and which launches
are first to them.

Two layers, both free:

1. On-platform bursts. The launches themselves are a news feed: when a term
   goes from near-zero to many new coin names in an hour, a story is live.
   Measured without look-ahead on four weeks of history (every launch scored
   as of two minutes after its creation), the first coin to a burst
   graduates by crowd 1.25% vs 0.36% for coins with no burst term, BUT the
   lift is entirely explained by how much SOL the coin had at two minutes:
   within a SOL bucket, firsts graduate at the same rate as everyone else
   (10+ SOL: 14.7% vs 15.0%; 3-10 SOL: 0.5% vs 0.9%) and are dumped slightly
   more often. The copies follow the money; being first is not a cause.
   So bursts and positions are LOGGED as features (the 11th+ copy of a
   bursting name is a mild negative: 10.9% vs 15.0% at 10+ SOL) but do not
   on their own trigger scans, alerts or paper trades. A buy-at-2-minutes
   rule on on-platform firsts lost -0.30 SOL per SOL staked over 367
   replayed trades, worse than buying any coin with the same SOL.

2. Off-platform trends. Google Trends' RSS, CoinGecko's trending search,
   Reddit's new posts (r/CryptoCurrency, r/solana, r/memecoins, r/pumpfun)
   and Hacker News, polled every few minutes, give a set of trending terms.
   A launch whose name matches an off-platform term that is RARE in coin
   names (under 0.5 launches an hour over the trailing week) is the one
   case where the story can be known before the coins arrive. This is the
   untested hypothesis: it cannot be replayed from history because no feed
   was recorded, so it is measured live, as a paper strategy, an alert and
   a feature. Every source is optional; a source that fails is logged and
   skipped.

Output per launch: a narrative score and the evidence behind it, logged
with the probe so it becomes a feature, plus a Telegram line for firsts to
a live off-platform story.
"""

import collections
import html
import os
import re
import threading
import time
import unicodedata

import requests

STOP = set("""the a an of and to in for on with by at from is it its this that coin coins token tokens pump fun meme
memecoin sol solana crypto cryptocurrency official new real just now your you our we they are was were be will can get
make more most best top big own day today year million billion com www http https xyz app bot fund launch launched
launchpad presale airdrop dex chart buy sell hold moon rocket gem safe rich lambo 100x 1000x""".split())

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) pumpscan/1.0"}


def _load_common_words():
    """Ordinary English (Zipf >= 4.5): a headline word like 'not', 'world' or
    'first' turning up in a coin name is not a story match."""
    path = os.path.join(os.path.dirname(__file__), "common_words.txt")
    try:
        with open(path) as fh:
            return {w.strip() for w in fh if w.strip() and not w.startswith("#")}
    except OSError:
        return set()


COMMON = _load_common_words()


def _unescape(raw):
    """Decode a JSON string body matched by regex (handles \\uXXXX escapes)."""
    if "\\" not in raw:
        return raw
    try:
        import json
        return json.loads('"' + raw + '"')
    except Exception:
        return re.sub(r"\\u[0-9a-fA-F]{4}|\\.", " ", raw)


def terms(*texts):
    out = set()
    for t in texts:
        if not t:
            continue
        t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode("ascii")
        for w in re.findall(r"[a-z][a-z0-9]{2,}", t.lower()):
            if w not in STOP and not w.isdigit():
                out.add(w)
    return out


def story_terms(label):
    """Terms of an off-platform headline worth matching: not ordinary English."""
    return {w for w in terms(label) if w not in COMMON}


class BurstTracker:
    """Hourly counts per term with a trailing baseline, fed by every launch."""

    def __init__(self, baseline_hours=168, min_burst=3, max_burst=100):
        self.counts = collections.defaultdict(collections.Counter)   # term -> hour -> n
        self.first_seen = {}                                          # (term, hour) -> mint
        self.positions = {}                                           # (term, hour, mint) -> position at creation
        self._base = {}                                               # (term, hour) -> trailing baseline per hour
        self.started_hour = None                                      # earliest hour with data: rarity needs history
        self.baseline_hours = baseline_hours
        self.min_burst = min_burst
        self.max_burst = max_burst
        self._lock = threading.Lock()

    @staticmethod
    def hour(ts):
        return int(ts // 3600)

    def warm(self, h, hours=24):
        """True once at least `hours` of launches have been seen before hour
        h, so that 'rare in coin names' means something."""
        return self.started_hour is not None and h - self.started_hour >= hours

    def save(self, path):
        """Persist the hourly term counts so a restart keeps its week of baseline."""
        import json
        with self._lock:
            data = {"started_hour": self.started_hour,
                    "counts": {w: {str(hh): n for hh, n in c.items()} for w, c in self.counts.items() if c}}
        tmp = path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)

    def load(self, path):
        import json
        if not os.path.exists(path):
            return 0
        with open(path) as fh:
            data = json.load(fh)
        with self._lock:
            self.started_hour = data.get("started_hour")
            for w, c in (data.get("counts") or {}).items():
                self.counts[w].update({int(hh): n for hh, n in c.items()})
        return len(self.counts)

    def seed_from_probes(self, path, since_ts):
        """Build the baseline from the watcher's own probes.jsonl (one row per
        launch at the 2-minute probe) so a fresh install does not spend a day
        warming up. Counts only; no per-launch bookkeeping."""
        if not os.path.exists(path):
            return 0
        pat_c = re.compile(r'"created_at": ([0-9.]+)')
        pat_s = re.compile(r'"symbol": "((?:[^"\\]|\\.)*)"')
        pat_n = re.compile(r'"name": "((?:[^"\\]|\\.)*)"')
        n = 0
        with open(path, "r", errors="replace") as fh:
            for line in fh:
                if '"t_minutes": 2' not in line:
                    continue
                m = pat_c.search(line)
                if not m or float(m.group(1)) < since_ts:
                    continue
                sym = pat_s.search(line)
                nm = pat_n.search(line)
                h = self.hour(float(m.group(1)))
                with self._lock:
                    if self.started_hour is None or h < self.started_hour:
                        self.started_hour = h
                    for w in terms(_unescape(sym.group(1) if sym else ""), _unescape(nm.group(1) if nm else "")):
                        self.counts[w][h] += 1
                n += 1
        return n

    def rarity(self, w, h):
        """Launches per hour of term w over the week before hour h; 0 for a
        term never seen in a coin name."""
        c = self.counts.get(w)
        if not c:
            return 0.0
        with self._lock:
            return self._baseline(w, h, c)

    def _baseline(self, w, h, c):
        """Mean launches per hour of term w over the hours before h. Cached per
        (term, hour): earlier hours are closed once hour h has begun."""
        k = (w, h)
        b = self._base.get(k)
        if b is None:
            b = sum(c[h - j] for j in range(1, self.baseline_hours + 1)) / float(self.baseline_hours)
            self._base[k] = b
        return b

    def add(self, mint, created_at, *texts):
        """Record a launch; return (best_term, ratio, count_this_hour, position)
        where position is 1 for the first coin to that term this hour."""
        h = self.hour(created_at)
        best = (None, 0.0, 0, 0)
        with self._lock:
            if self.started_hour is None or h < self.started_hour:
                self.started_hour = h
            for w in terms(*texts):
                c = self.counts[w]
                c[h] += 1
                n = c[h]
                self.first_seen.setdefault((w, h), mint)
                ratio = (n - 1) / (self._baseline(w, h, c) + 0.5)
                pos = n  # this coin's position among the term's launches this hour
                if n <= self.max_burst:
                    self.positions[(w, h, mint)] = n
                if n - 1 >= self.min_burst and n <= self.max_burst:
                    key = (ratio, n, w)
                    if best[0] is None or key > (best[1], best[2], best[0]):
                        best = (w, ratio, n, pos)
        return best

    def rescore(self, mint, created_at, *texts):
        """Re-evaluate a launch after some minutes: a term that was fresh at
        creation may have become a burst since, which makes this coin the
        first to it. Does not add counts."""
        h = self.hour(created_at)
        best = (None, 0.0, 0, 0)
        with self._lock:
            for w in terms(*texts):
                c = self.counts.get(w)
                if not c or c[h] - 1 < self.min_burst or c[h] > self.max_burst:
                    continue
                ratio = (c[h] - 1) / (self._baseline(w, h, c) + 0.5)
                pos = self.positions.get((w, h, mint)) or (1 if self.first_seen.get((w, h)) == mint else c[h])
                key = (ratio, c[h], w)
                if best[0] is None or key > (best[1], best[2], best[0]):
                    best = (w, ratio, c[h], pos)
        return best

    def live_terms(self, now, min_count=4):
        """Terms bursting this hour (for matching against off-platform trends)."""
        h = self.hour(now)
        with self._lock:
            return {w: c[h] for w, c in self.counts.items() if self.min_burst <= c[h] - 1 and c[h] <= self.max_burst and c[h] >= min_count}

    def prune(self, now):
        cutoff = self.hour(now) - self.baseline_hours - 2
        with self._lock:
            for w in list(self.counts):
                c = self.counts[w]
                for hh in [x for x in c if x < cutoff]:
                    del c[hh]
                if not c:
                    del self.counts[w]
            for k in [k for k in self.first_seen if k[1] < cutoff]:
                del self.first_seen[k]
            for k in [k for k in self._base if k[1] < cutoff]:
                del self._base[k]
            for k in [k for k in self.positions if k[1] < cutoff]:
                del self.positions[k]


class TrendFeeds:
    """Off-platform trending terms, polled in a background thread. Each
    source is optional and independent; the merged set is what matters."""

    def __init__(self, interval=300, log=print):
        self.interval = interval
        self.log = log
        self.terms = {}           # term -> {"sources": set, "seen": ts, "label": original text}
        self.labels = {}          # label -> {"terms": set, "sources": set, "seen": ts}
        self.status = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread:
            return
        def loop():
            while not self._stop.is_set():
                self.poll()
                self._stop.wait(self.interval)
        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def poll(self):
        now = time.time()
        for name, fn in (("google_trends", self._google), ("coingecko", self._coingecko), ("reddit", self._reddit), ("hackernews", self._hn), ("calendar", self._calendar)):
            try:
                found = fn()
                self.status[name] = "ok (%d)" % len(found)
                with self._lock:
                    for label in found:
                        ws = story_terms(label)
                        if not ws:
                            continue
                        le = self.labels.setdefault(label, {"terms": ws, "sources": set(), "seen": now})
                        le["sources"].add(name)
                        le["seen"] = now
                        for w in ws:
                            e = self.terms.setdefault(w, {"sources": set(), "seen": now, "label": label})
                            e["sources"].add(name)
                            e["seen"] = now
            except Exception as e:
                self.status[name] = "%s: %s" % (type(e).__name__, str(e)[:60])
        with self._lock:
            for w in [w for w, e in self.terms.items() if now - e["seen"] > 6 * 3600]:
                del self.terms[w]
            for l in [l for l, e in self.labels.items() if now - e["seen"] > 6 * 3600]:
                del self.labels[l]

    def match(self, *texts):
        """Trending terms that the given texts share with a live headline. A
        short headline (a trending search, a coin name: up to 3 story terms)
        matches on one term; a long one (a post title) needs two of its
        terms, so one unusual word is not mistaken for the story."""
        ws = terms(*texts)
        if not ws:
            return {}
        out = {}
        with self._lock:
            for label, le in self.labels.items():
                shared = ws & le["terms"]
                need = 1 if len(le["terms"]) <= 3 else 2
                if len(shared) >= need:
                    for w in shared:
                        e = out.setdefault(w, {"sources": set(), "seen": le["seen"], "label": label})
                        e["sources"] |= le["sources"]
        return out

    # --- sources ---

    def _google(self):
        r = requests.get("https://trends.google.com/trending/rss?geo=US", headers=UA, timeout=15)
        r.raise_for_status()
        return [html.unescape(t) for t in re.findall(r"<title>(.*?)</title>", r.text)[1:]]

    def _coingecko(self):
        r = requests.get("https://api.coingecko.com/api/v3/search/trending", headers=UA, timeout=15)
        r.raise_for_status()
        data = r.json()
        out = []
        for c in data.get("coins", []):
            item = c.get("item") or {}
            out += [item.get("name") or "", item.get("symbol") or ""]
        return [x for x in out if x]

    def _reddit(self):
        out = []
        for sub in ("CryptoCurrency", "solana", "memecoins", "pumpfun"):
            r = requests.get("https://www.reddit.com/r/%s/new.json?limit=25" % sub, headers=UA, timeout=15)
            if r.status_code != 200:
                continue
            for ch in (r.json().get("data") or {}).get("children", []):
                out.append((ch.get("data") or {}).get("title") or "")
        return [x for x in out if x]

    def _calendar(self):
        """Themes that are live today from scanner/calendar_terms.txt: 'YYYY-MM-DD days_before term,term,...'."""
        path = os.path.join(os.path.dirname(__file__), "calendar_terms.txt")
        if not os.path.exists(path):
            return []
        today = time.time()
        out = []
        with open(path) as fh:
            for line in fh:
                line = line.split("#", 1)[0].strip()
                if not line:
                    continue
                parts = line.split(None, 2)
                if len(parts) < 3:
                    continue
                try:
                    date = time.mktime(time.strptime(parts[0], "%Y-%m-%d"))
                    before = float(parts[1]) * 86400
                except ValueError:
                    continue
                if date - before <= today <= date + 2 * 86400:
                    out.extend(t.strip() for t in parts[2].split(",") if t.strip())
        return out

    def _hn(self):
        r = requests.get("https://hn.algolia.com/api/v1/search_by_date?tags=story&hitsPerPage=50", headers=UA, timeout=15)
        r.raise_for_status()
        return [h.get("title") or "" for h in r.json().get("hits", [])]


RARE_PER_HOUR = 0.5      # an off-platform term counts only if coin names rarely carry it
LATE_COPY = 11           # 11th+ launch of a bursting term this hour: the measured negative
ALERTS_PER_TERM_HOUR = 3


class NarrativeDetector:
    def __init__(self, feeds=None, telegram=None, log=print):
        self.bursts = BurstTracker()
        self.feeds = feeds
        self.telegram = telegram
        self.log = log
        self.alerted = set()
        self.alerts_per_term = collections.Counter()
        self.stats = collections.Counter()

    def on_launch(self, mint, created_at, symbol, name=None, now=None):
        """Score a launch at creation. Returns a dict of narrative features."""
        term, ratio, count, pos = self.bursts.add(mint, created_at, symbol, name)
        return self._features(mint, created_at, symbol, name, term, ratio, count, pos)

    def on_probe(self, mint, created_at, symbol, name=None):
        """Re-score at a probe: by the 2-minute mark a story has had time to
        produce copies, which is what reveals the first and the late copies."""
        term, ratio, count, pos = self.bursts.rescore(mint, created_at, symbol, name)
        return self._features(mint, created_at, symbol, name, term, ratio, count, pos)

    def _features(self, mint, created_at, symbol, name, term, ratio, count, pos):
        h = self.bursts.hour(created_at)
        off_all = self.feeds.match(symbol, name) if self.feeds else {}
        # a trending word that coin names carry all the time (trump, elon, swift) is not a story arriving;
        # until a day of launches has been seen, rarity is unknown and no match counts
        if off_all and not self.bursts.warm(h):
            self.stats["warming"] += 1
            off_all = {}
        off = {w: e for w, e in off_all.items() if self.bursts.rarity(w, h) < RARE_PER_HOUR}
        feat = {
            "narr_term": term, "narr_burst_ratio": round(ratio, 2) if term else None,
            "narr_burst_count": count if term else None, "narr_position": pos if term else None,
            "narr_first": bool(term and pos == 1),
            "narr_offplatform_terms": sorted(off.keys()) if off else [],
            "narr_offplatform_sources": sorted(set(s for e in off.values() for s in e["sources"])) if off else [],
        }
        score = 0.0
        if off:
            score += 2.0 if (term is None or pos <= 3) else 1.0   # story live off-platform, coins not here yet
        if term and pos >= LATE_COPY:
            score -= 1.0                                           # late copy of a burst
        feat["narr_score"] = score
        self.stats["launches"] += 1
        if off and score >= 2.0:
            self.stats["flagged"] += 1
        return feat

    def alert(self, mint, feat, symbol, name, sol_in_curve, created_at):
        """Telegram line for a story coin that is alive at its 2-minute probe
        (score >= 2 and some SOL in the curve). A few per term and hour at
        most; most matches are stillborn and never reach this."""
        if not self.telegram or feat.get("narr_score", 0) < 2.0 or not feat.get("narr_offplatform_terms"):
            return False
        key = (feat["narr_offplatform_terms"][0], self.bursts.hour(created_at))
        if mint in self.alerted or self.alerts_per_term[key] >= ALERTS_PER_TERM_HOUR:
            return False
        self.alerted.add(mint)
        self.alerts_per_term[key] += 1
        self.stats["alerted"] += 1
        term, count, pos = feat.get("narr_term"), feat.get("narr_burst_count"), feat.get("narr_position")
        self.telegram.send("narrative: %s (%s) matches '%s' trending on %s | %.1f SOL in curve at 2 min%s\nhttps://pump.fun/coin/%s" % (
            name or symbol, symbol, ", ".join(feat["narr_offplatform_terms"]), ", ".join(feat.get("narr_offplatform_sources") or []),
            sol_in_curve or 0.0,
            (" | %d launches of '%s' this hour, this is #%d" % (count, term, pos)) if term else " | no copies on pump.fun yet", mint))
        return True

    def summary(self):
        live = self.bursts.live_terms(time.time())
        top = sorted(live.items(), key=lambda kv: -kv[1])[:8]
        s = "narrative: %d launches scored, %d matched an off-platform story, %d alerted%s; live terms: %s" % (
            self.stats["launches"], self.stats["flagged"], self.stats["alerted"],
            "" if self.bursts.warm(self.bursts.hour(time.time())) else " (warming up: under a day of launches seen)",
            ", ".join("%s(%d)" % kv for kv in top) or "none")
        if self.feeds:
            s += "; feeds: " + ", ".join("%s %s" % kv for kv in sorted(self.feeds.status.items()))
        return s


def score_history(launches, rescore_after=120):
    """Reconstruct the as-of-2-minutes narrative features for recorded
    launches, exactly as the live detector would have produced them: every
    launch is added at its creation time and rescored rescore_after seconds
    later, in time order, so no launch sees the future. launches is an
    iterable of (mint, created_at, symbol, name). Returns {mint: features}.
    Off-platform feeds are not recorded, so that part of the score is zero."""
    d = NarrativeDetector(feeds=None, telegram=None, log=lambda *a: None)
    ticks = []
    for mint, created_at, symbol, name in launches:
        if created_at is None:
            continue
        ticks.append((created_at, 0, mint, symbol or "", name))
        ticks.append((created_at + rescore_after, 1, mint, symbol or "", name))
    ticks.sort(key=lambda t: (t[0], t[1]))
    out = {}
    for t, kind, mint, symbol, name in ticks:
        if kind == 0:
            out[mint] = d.on_launch(mint, t, symbol, name, now=t)
        else:
            out[mint] = d.on_probe(mint, t - rescore_after, symbol, name)
    return out
