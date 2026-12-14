"""Fetch raw data about a mint from every source the scanner knows.

Free, keyless sources (verified Oct 2026):
  DexScreener  https://api.dexscreener.com/token-pairs/v1/solana/{mint}
  RugCheck     https://api.rugcheck.xyz/v1/tokens/{mint}/report
  GoPlus       https://api.gopluslabs.io/api/v1/solana/token_security
  Jupiter      https://lite-api.jup.ag/price/v3?ids=...
  Solana RPC   api.mainnet-beta.solana.com (100 req / 10 s per IP)
  Telegram     https://t.me/s/{channel}  (subscriber count)
  RDAP         domain registration date

Optional keys unlock more:
  HELIUS_API_KEY         faster RPC + exact holder count
  SOLANATRACKER_API_KEY  bundlers / snipers / insiders / deployer history
  X_BEARER_TOKEN         X account age, followers, whether it mentions the token

Pump.fun's own frontend API is Cloudflare-gated for servers; it is attempted
once with a short timeout and ignored on failure.

collect() never raises for a single failed source; status[name] records
"ok" or the error so the report can show how blind the scan was.
"""

import re
import time
from urllib.parse import urlparse

import requests

from . import chain

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0 Safari/537.36",
      "Accept": "application/json, text/plain, */*"}
SOL_MINT = "So11111111111111111111111111111111111111112"


def _get(url, params=None, headers=None, timeout=15, json=True):
    h = dict(UA)
    if headers:
        h.update(headers)
    r = requests.get(url, params=params, headers=h, timeout=timeout)
    if r.status_code == 429:
        time.sleep(2)
        r = requests.get(url, params=params, headers=h, timeout=timeout)
    r.raise_for_status()
    return r.json() if json else r.text


def _try(status, name, fn, *args, **kwargs):
    try:
        out = fn(*args, **kwargs)
        status[name] = "ok" if out is not None else "empty"
        return out
    except Exception as e:
        status[name] = "%s: %s" % (type(e).__name__, chain.redact(e)[:120])
        return None


# --- market data -----------------------------------------------------------------

def dexscreener_pairs(mint):
    data = _get("https://api.dexscreener.com/token-pairs/v1/solana/%s" % mint)
    if isinstance(data, dict):  # legacy wrapper shape
        data = data.get("pairs", [])
    return [p for p in data if p.get("chainId") == "solana"]


def dexscreener_tokens(mints, timeout=10):
    """Every pair of up to 30 mints in one call, each with its trade counts and volume.
    A coin on its bonding curve is listed as dexId "pumpfun" within its first minutes."""
    mints = [m for m in mints if m][:30]
    if not mints:
        return []
    data = _get("https://api.dexscreener.com/tokens/v1/solana/%s" % ",".join(mints), timeout=timeout)
    if isinstance(data, dict):
        data = data.get("pairs") or []
    return [p for p in (data or []) if isinstance(p, dict) and p.get("chainId") == "solana"]


def dexscreener_orders(mint):
    return _get("https://api.dexscreener.com/orders/v1/solana/%s" % mint)


def dexscreener_search(symbol):
    data = _get("https://api.dexscreener.com/latest/dex/search", params={"q": symbol})
    return data.get("pairs", []) if isinstance(data, dict) else []


def jupiter_price(mint):
    data = _get("https://lite-api.jup.ag/price/v3", params={"ids": "%s,%s" % (mint, SOL_MINT)})
    return data


# --- security scanners ------------------------------------------------------------

def rugcheck_report(mint, timeout=30):
    return _get("https://api.rugcheck.xyz/v1/tokens/%s/report" % mint, timeout=timeout)


def rugcheck_summary(mint):
    return _get("https://api.rugcheck.xyz/v1/tokens/%s/report/summary" % mint)


def rugcheck_insider_networks(mint):
    return _get("https://api.rugcheck.xyz/v1/tokens/%s/insiders/networks" % mint)


def goplus(mint):
    data = _get("https://api.gopluslabs.io/api/v1/solana/token_security", params={"contract_addresses": mint})
    result = (data or {}).get("result") or {}
    return result.get(mint) or next(iter(result.values()), None)


# --- pump.fun (best effort) -----------------------------------------------------------

def pumpfun_coin(mint):
    h = {"Referer": "https://pump.fun/", "Origin": "https://pump.fun"}
    return _get("https://frontend-api-v3.pump.fun/coins/%s" % mint, params={"sync": "true"}, headers=h, timeout=6)


# --- paid optional vendors -------------------------------------------------------------

def solanatracker_token(mint, key):
    return _get("https://data.solanatracker.io/tokens/%s" % mint, headers={"x-api-key": key})


def solanatracker_deployer(wallet, key):
    return _get("https://data.solanatracker.io/deployer/%s" % wallet, params={"limit": 100}, headers={"x-api-key": key})


# --- metadata and socials ----------------------------------------------------------------

IPFS_GATEWAYS = ("https://pump.mypinata.cloud/ipfs/%s", "https://ipfs.io/ipfs/%s",
                 "https://gateway.pinata.cloud/ipfs/%s", "https://w3s.link/ipfs/%s")


def metadata_json(uri):
    if not uri or not uri.startswith("http"):
        return None
    m = re.search(r"/ipfs/([A-Za-z0-9]+)", uri)
    candidates = [uri] + ([g % m.group(1) for g in IPFS_GATEWAYS if g % m.group(1) != uri] if m else [])
    last = None
    for url in candidates:
        try:
            data = _get(url, timeout=8)
            return data if isinstance(data, dict) else None
        except Exception as e:
            last = e
    raise last


def website_check(url):
    """Reachability plus RDAP registration date of the domain."""
    out = {"url": url, "reachable": None, "domain": None, "registered": None}
    try:
        host = urlparse(url if "://" in url else "https://" + url).hostname or ""
    except Exception:
        return out
    host = host.lower()
    if host.startswith("www."):
        host = host[4:]
    out["domain"] = host
    try:
        r = requests.get(url if "://" in url else "https://" + url, headers=UA, timeout=8, allow_redirects=True)
        out["reachable"] = r.status_code < 400
    except Exception:
        out["reachable"] = False
    tld = host.rsplit(".", 1)[-1] if "." in host else ""
    bases = []
    if tld in ("com", "net"):
        bases.append("https://rdap.verisign.com/%s/v1/domain/%s" % (tld, host))
    bases.append("https://rdap.org/domain/%s" % host)
    for base in bases:
        try:
            data = _get(base, timeout=10)
            for ev in data.get("events", []):
                if ev.get("eventAction") == "registration":
                    out["registered"] = ev.get("eventDate")
            if out["registered"]:
                break
        except Exception:
            continue
    return out


def telegram_check(url):
    """Subscriber/member count from the public preview page t.me/s/<name>."""
    m = re.search(r"t\.me/(?:s/)?([A-Za-z0-9_]+)", url or "")
    if not m or url.strip().rstrip("/").split("/")[-1].startswith("+"):
        return {"url": url, "members": None, "public": False}
    name = m.group(1)
    html = _get("https://t.me/s/%s" % name, timeout=10, json=False)
    out = {"url": url, "name": name, "members": None, "public": True}
    # /s/ pages render <span class="counter_value">11.5K</span> <span class="counter_type">subscribers</span>;
    # join cards render <div class="tgme_page_extra">11 509 subscribers</div>
    mm = re.search(r'counter_value">\s*([\d\s.,]+[KM]?)\s*</span>\s*<span class="counter_type">\s*(subscribers|members)', html)
    if not mm:
        mm = re.search(r'tgme_page_extra">\s*([\d\s.,]+[KM]?)\s*(subscribers|members)', html)
    if mm:
        raw = re.sub(r"[\s,]", "", mm.group(1)).strip()
        mult = 1
        if raw.endswith("K"):
            mult, raw = 1000, raw[:-1]
        elif raw.endswith("M"):
            mult, raw = 1_000_000, raw[:-1]
        try:
            out["members"] = int(float(raw) * mult)
        except ValueError:
            pass
    out["posts"] = len(re.findall(r'class="tgme_widget_message_wrap', html))
    return out


def twitter_handle(url):
    m = re.search(r"(?:twitter\.com|x\.com)/(?:#!/)?@?([A-Za-z0-9_]{1,15})", url or "")
    if not m:
        return None
    h = m.group(1)
    if h.lower() in ("i", "intent", "share", "home", "search", "hashtag"):
        return None
    return h


def twitter_status_only(url):
    return bool(re.search(r"/status/\d+", url or ""))


def x_account(handle, bearer, mint, symbol):
    """Needs an X API tier that allows user lookups (Basic or above)."""
    h = {"Authorization": "Bearer " + bearer}
    u = _get("https://api.x.com/2/users/by/username/%s" % handle, params={"user.fields": "created_at,public_metrics,verified,description"}, headers=h)
    data = u.get("data") or {}
    out = {"handle": handle, "created_at": data.get("created_at"), "followers": (data.get("public_metrics") or {}).get("followers_count"),
           "tweets": (data.get("public_metrics") or {}).get("tweet_count"), "mentions_token": None}
    if data.get("id"):
        try:
            t = _get("https://api.x.com/2/users/%s/tweets" % data["id"], params={"max_results": 20, "tweet.fields": "created_at"}, headers=h)
            texts = " ".join((x.get("text") or "") for x in t.get("data", []))
            texts += " " + (data.get("description") or "")
            out["mentions_token"] = (mint[:8] in texts) or (symbol and ("$" + symbol).lower() in texts.lower())
        except Exception:
            pass
    return out


# --- orchestration -----------------------------------------------------------------------------

def collect(mint, cfg):
    status = {}
    raw = {"mint": mint}
    fast = cfg.get("fast", False)

    rpc_url = cfg.get("rpc_url") or "https://api.mainnet-beta.solana.com"
    if cfg.get("helius_key") and "mainnet-beta.solana.com" in rpc_url:
        rpc_url = "https://mainnet.helius-rpc.com/?api-key=" + cfg["helius_key"]
    public_rpc = "mainnet-beta.solana.com" in rpc_url
    rpc = cfg.get("rpc") or chain.Rpc(rpc_url, min_interval=0.26 if public_rpc else 0.15)

    if callable(cfg.get("narr_lookup")):
        try:
            raw["narrative"] = cfg["narr_lookup"](mint)
        except Exception:
            raw["narrative"] = None
    raw["dexscreener"] = _try(status, "dexscreener", dexscreener_pairs, mint)
    raw["dexscreener_orders"] = _try(status, "dexscreener_orders", dexscreener_orders, mint)
    raw["jupiter"] = _try(status, "jupiter", jupiter_price, mint)
    raw["rugcheck"] = _try(status, "rugcheck", rugcheck_report, mint)
    if raw["rugcheck"] is None:
        raw["rugcheck_summary"] = _try(status, "rugcheck_summary", rugcheck_summary, mint)
    raw["goplus"] = _try(status, "goplus", goplus, mint)
    raw["pumpfun"] = _try(status, "pumpfun_api", pumpfun_coin, mint)

    raw["mint_info"] = _try(status, "rpc_mint", chain.get_mint_info, rpc, mint)
    raw["curve"] = _try(status, "rpc_curve", chain.get_bonding_curve, rpc, mint)
    raw["holders"] = _try(status, "rpc_holders", chain.get_largest_holders, rpc, mint)

    creator = None
    if raw["curve"] and raw["curve"].get("creator"):
        creator = raw["curve"]["creator"]
    elif raw["rugcheck"] and raw["rugcheck"].get("creator") and raw["rugcheck"]["creator"] != "TSLvdd1pWpHVjahSpsvCXUbgwsL3JAcvokwaKt1eokM":
        creator = raw["rugcheck"]["creator"]
    raw["creator"] = creator

    # New pump.fun coins are Token-2022; ATAs derived for the wrong program
    # read as empty, so leave the program unknown rather than guessing.
    token_program = None
    if raw["mint_info"]:
        token_program = chain.TOKEN_2022_PROGRAM if raw["mint_info"].get("token_program") == "token-2022" else chain.TOKEN_PROGRAM
    elif raw["rugcheck"] and raw["rugcheck"].get("tokenProgram"):
        token_program = raw["rugcheck"]["tokenProgram"]
    total_supply = (raw["curve"] or {}).get("token_total_supply") or (raw["mint_info"] or {}).get("supply") or chain.TOTAL_SUPPLY

    if creator and token_program:
        def creator_balance():
            ata = chain.associated_token_address(creator, mint, token_program)
            res = rpc.call("getMultipleAccounts", [[ata], {"encoding": "jsonParsed"}]) or {}
            vals = res.get("value") or [None]
            v = vals[0]
            if not v:
                return 0
            return int(v["data"]["parsed"]["info"]["tokenAmount"]["amount"])
        raw["creator_balance"] = _try(status, "rpc_creator_balance", creator_balance)

    if not fast and raw["curve"] and raw["curve"].get("exists"):
        max_txs = int(cfg.get("early_max_txs") or 40)
        raw["early"] = _try(status, "rpc_early_trades", chain.early_trades, rpc, mint, raw["curve"]["bonding_curve"],
                            creator, token_program, total_supply, 8, 5, max_txs)
        if creator and not cfg.get("skip_creator_age"):
            raw["creator_age_days"] = _try(status, "rpc_creator_age", chain.wallet_age_days, rpc, creator)
        # entity resolution: funding sources of the largest early buyers (capped reads)
        early = raw["early"] or {}
        amounts = early.get("early_amounts") or {}
        if amounts and cfg.get("funding_max_wallets", 6):
            top = sorted(amounts, key=lambda w: -amounts[w])[:int(cfg.get("funding_max_wallets", 6))]
            funders = _try(status, "rpc_funding", chain.funding_sources, rpc, top, len(top))
            if funders:
                raw["funder_clusters"] = chain.cluster_by_funder(amounts, funders, total_supply)
        if creator and cfg.get("creator_history", True):
            raw["creator_history"] = _try(status, "rpc_creator_history", chain.creator_history, rpc, creator, 2,
                                          int(cfg.get("creator_history_reads", 15)))
        if callable(cfg.get("wallet_features")) and early.get("early_wallets"):
            try:
                raw["wallets"] = cfg["wallet_features"](early["early_wallets"])
            except Exception:
                raw["wallets"] = None

    if cfg.get("helius_key") and not fast:
        raw["helius_holder_count"] = _try(status, "helius_holders", chain.helius_holder_count, cfg["helius_key"], mint)

    if cfg.get("solanatracker_key"):
        raw["solanatracker"] = _try(status, "solanatracker", solanatracker_token, mint, cfg["solanatracker_key"])
        if creator:
            raw["solanatracker_deployer"] = _try(status, "solanatracker_deployer", solanatracker_deployer, creator, cfg["solanatracker_key"])

    # metadata json (pump.fun writes twitter/telegram/website here)
    uri = None
    if raw["rugcheck"]:
        uri = ((raw["rugcheck"].get("tokenMeta") or {}).get("uri")) or None
    if not uri and raw["goplus"]:
        uri = (raw["goplus"].get("metadata") or {}).get("uri")
    if not uri and raw["pumpfun"]:
        uri = raw["pumpfun"].get("metadata_uri")
    raw["metadata_uri"] = uri
    raw["metadata"] = _try(status, "metadata_json", metadata_json, uri) if uri else None

    # socials
    links = _social_links(raw)
    raw["links"] = links
    if cfg.get("social", True):
        if links.get("website"):
            raw["website"] = _try(status, "website", website_check, links["website"])
        if links.get("telegram"):
            raw["telegram"] = _try(status, "telegram", telegram_check, links["telegram"])
        handle = twitter_handle(links.get("twitter"))
        raw["twitter_handle"] = handle
        raw["twitter_status_only"] = twitter_status_only(links.get("twitter"))
        if handle and cfg.get("x_bearer"):
            symbol = _symbol(raw)
            raw["x_account"] = _try(status, "x_api", x_account, handle, cfg["x_bearer"], mint, symbol)

    symbol = _symbol(raw)
    if symbol and len(symbol.strip()) >= 2 and not fast:
        raw["symbol_search"] = _try(status, "dexscreener_search", dexscreener_search, symbol.strip())

    raw["rpc_calls"] = rpc.calls
    return raw, status


def _symbol(raw):
    for p in raw.get("dexscreener") or []:
        s = (p.get("baseToken") or {}).get("symbol")
        if s:
            return s.strip()
    rc = raw.get("rugcheck") or {}
    s = (rc.get("tokenMeta") or {}).get("symbol")
    if s:
        return s.strip()
    md = raw.get("metadata") or {}
    return (md.get("symbol") or "").strip() or None


def _social_links(raw):
    links = {"twitter": None, "telegram": None, "website": None}
    md = raw.get("metadata") or {}
    for k in links:
        v = md.get(k)
        if isinstance(v, str) and v.strip():
            links[k] = v.strip()
    pf = raw.get("pumpfun") or {}
    for k in links:
        if not links[k] and isinstance(pf.get(k), str) and pf[k].strip():
            links[k] = pf[k].strip()
    for p in raw.get("dexscreener") or []:
        info = p.get("info") or {}
        for s in info.get("socials", []) or []:
            t, u = (s.get("type") or "").lower(), s.get("url")
            if t in links and not links[t] and u:
                links[t] = u
        for w in info.get("websites", []) or []:
            if not links["website"] and w.get("url"):
                links["website"] = w["url"]
    return links
