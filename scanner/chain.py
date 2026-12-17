"""Direct Solana RPC reads: mint account, largest holders, pump.fun bonding
curve state, and early-trade (bundle/sniper) analysis.

Pure python: base58 and program-derived-address math are implemented here so
the only dependency is requests. Verified field layouts are noted inline.
"""

import contextlib
import hashlib
import json
import math
import os
import re
import struct
import threading
import time

import requests

_KEY_RE = re.compile(r"(api-key=|/v2/|x-api-key[=:] ?)[A-Za-z0-9_\-]{8,}")


def redact(text):
    """Strip API keys from URLs in error text before it reaches a log."""
    return _KEY_RE.sub(r"\1<redacted>", str(text))

PUMP_PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
PUMPSWAP_PROGRAM = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
ASSOCIATED_TOKEN_PROGRAM = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
SYSTEM_PROGRAM = "11111111111111111111111111111111"
SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
BONDING_CURVE_DISCRIMINATOR = bytes([23, 183, 248, 55, 96, 216, 172, 96])
PUMPSWAP_POOL_DISCRIMINATOR = hashlib.sha256(b"account:Pool").digest()[:8]

# pump.fun curve constants (Global account defaults, stable since launch).
# Mayhem-mode coins have 2B supply; always prefer token_total_supply read from
# the bonding curve account over TOTAL_SUPPLY.
TOTAL_SUPPLY = 1_000_000_000 * 10**6          # 1B tokens, 6 decimals
INITIAL_REAL_TOKEN_RESERVES = 793_100_000 * 10**6
INITIAL_VIRTUAL_TOKEN_RESERVES = 1_073_000_000 * 10**6
INITIAL_VIRTUAL_SOL_RESERVES = 30 * 10**9
COMPLETION_REAL_SOL = 85 * 10**9                # curve completes near 85 real SOL (115 virtual)
# price in SOL per token at completion: 115 SOL / (1,073M - 793.1M tokens left virtual)
GRADUATION_PRICE_SOL = (INITIAL_VIRTUAL_SOL_RESERVES + COMPLETION_REAL_SOL) / 1e9 / ((INITIAL_VIRTUAL_TOKEN_RESERVES - INITIAL_REAL_TOKEN_RESERVES) / 1e6)

_ALPHABET = b"123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


# --- base58 -------------------------------------------------------------------

def b58decode(s):
    n = 0
    for ch in s.encode():
        n = n * 58 + _ALPHABET.index(ch)
    out = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(s) - len(s.lstrip("1"))
    return b"\x00" * pad + out


def b58encode(b):
    n = int.from_bytes(b, "big")
    out = bytearray()
    while n:
        n, r = divmod(n, 58)
        out.append(_ALPHABET[r])
    pad = len(b) - len(b.lstrip(b"\x00"))
    return (_ALPHABET[0:1] * pad + bytes(reversed(out))).decode()


# --- ed25519 on-curve check (needed for PDA derivation) ------------------------

_P = 2**255 - 19
_D = (-121665 * pow(121666, _P - 2, _P)) % _P


def _is_on_curve(b):
    y = int.from_bytes(b, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    if y >= _P:
        return False
    y2 = y * y % _P
    u = (y2 - 1) % _P
    v = (_D * y2 + 1) % _P
    x2 = u * pow(v, _P - 2, _P) % _P
    if x2 == 0:
        return sign == 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * pow(2, (_P - 1) // 4, _P) % _P
    return (x * x - x2) % _P == 0


def find_program_address(seeds, program_id):
    prog = b58decode(program_id)
    for bump in range(255, -1, -1):
        h = hashlib.sha256(b"".join(seeds) + bytes([bump]) + prog + b"ProgramDerivedAddress").digest()
        if not _is_on_curve(h):
            return b58encode(h), bump
    raise ValueError("no PDA found")


def bonding_curve_pda(mint):
    return find_program_address([b"bonding-curve", b58decode(mint)], PUMP_PROGRAM)[0]


def associated_token_address(owner, mint, token_program=TOKEN_PROGRAM):
    return find_program_address([b58decode(owner), b58decode(token_program), b58decode(mint)], ASSOCIATED_TOKEN_PROGRAM)[0]


# --- RPC ------------------------------------------------------------------------

class Rpc:
    """Minimal JSON-RPC client with one keep-alive session and a pacing
    interval. Public mainnet-beta allows 100 req / 10 s per IP, 40 per method
    and 40 new connections, so use min_interval >= 0.26 s there; Helius free
    is 10 rps (0.1 s)."""

    SAVE_EVERY = 20   # calls between writes of the counter to state_path

    def __init__(self, url, timeout=20, min_interval=0.0, daily_budget=0, reserve=0, state_path=None, clock=None):
        self._clock = clock or time.time
        self.url = url
        self.timeout = timeout
        self.min_interval = min_interval
        self._last = 0.0
        self.calls = 0
        self.session = requests.Session()
        self.daily_budget = daily_budget   # max calls per UTC day, 0 = unlimited
        # Part of the budget only priority() callers may spend. The watcher keeps it for the
        # curve probes: when labeling and scans used the whole budget, the probes went dark
        # for the rest of the UTC day and the backlog was read at midnight as if on time.
        # It is what the probes need for a whole UTC day; how much of it is still held back
        # at a given moment is reserve_now().
        self.reserve = max(0, min(int(reserve or 0), daily_budget // 2)) if daily_budget else 0
        # The counter survives a restart (a *_state.json cache): a process that is restarted
        # eight times a day must not get eight budgets.
        self.state_path = state_path
        self._day = None
        self.calls_today = 0
        self._lock = threading.Lock()
        self._tl = threading.local()
        self._load_state()

    def _today(self):
        return time.strftime("%Y-%m-%d", time.gmtime(self._clock()))

    def _load_state(self):
        if not self.state_path or not os.path.exists(self.state_path):
            return
        try:
            with open(self.state_path) as fh:
                data = json.load(fh)
            if data.get("day") == self._today():
                self._day, self.calls_today = data["day"], int(data.get("calls") or 0)
        except (OSError, ValueError, TypeError):
            pass

    def _save_state(self):
        if not self.state_path:
            return
        try:
            tmp = self.state_path + ".tmp"
            with open(tmp, "w") as fh:
                json.dump({"day": self._day, "calls": self.calls_today}, fh)
            os.replace(tmp, self.state_path)
        except OSError:
            pass

    @contextlib.contextmanager
    def priority(self):
        """Calls made by this thread inside the block may use the reserved part of the budget."""
        prev = getattr(self._tl, "high", False)
        self._tl.high = True
        try:
            yield self
        finally:
            self._tl.high = prev

    def reserve_now(self):
        """The part of the budget kept for priority() callers at this moment: the whole
        reserve at 00:00 UTC, half at noon, nothing at midnight, because what the probes
        still need shrinks as the day runs out. Held flat, a 3,500-call reserve stopped
        scans and labeling at 10,500 calls every evening (19:00 to 21:20 UTC on 10 to 14
        Dec 2026) while the probes, at about 120 calls an hour, had 3,000 more than the
        rest of the day could use."""
        if not self.reserve:
            return 0
        left = 86400.0 - (self._clock() % 86400.0)
        return int(math.ceil(self.reserve * left / 86400.0))

    def room(self, high=None):
        """Calls this caller may still make today: up to the whole budget for a priority()
        caller, up to the budget less reserve_now() for anyone else. None without a budget."""
        if not self.daily_budget:
            return None
        day = self._today()
        if day != self._day:
            self._day, self.calls_today = day, 0
        if high is None:
            high = getattr(self._tl, "high", False)
        limit = self.daily_budget if high else self.daily_budget - self.reserve_now()
        return max(0, limit - self.calls_today)

    def budget_left(self, high=None):
        left = self.room(high)
        return left is None or left > 0

    def call(self, method, params):
        if not self.budget_left():
            if self.reserve and self.budget_left(high=True):
                raise RuntimeError("%s: daily RPC budget used (%d of %d calls; the rest is kept for probes)" % (
                    method, self.calls_today, self.daily_budget))
            raise RuntimeError("%s: daily RPC budget (%d calls) used" % (method, self.daily_budget))
        with self._lock:   # the probe loop and the labeling worker share this client
            wait = self.min_interval - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            self.calls_today += 1
            if self.state_path and self.calls_today % self.SAVE_EVERY == 0:
                self._save_state()
        last_err = None
        for attempt in range(6):
            try:
                r = self.session.post(self.url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=self.timeout)
            except requests.RequestException as e:
                last_err = e
                time.sleep(1.0 * (attempt + 1))
                continue
            self.calls += 1
            if r.status_code == 429 or r.status_code >= 500:
                last_err = RuntimeError("http %d" % r.status_code)
                time.sleep(min(10.0, 0.8 * 2 ** attempt))
                continue
            if r.status_code >= 400:
                raise RuntimeError("%s: HTTP %d from RPC" % (method, r.status_code))   # never the URL: it carries the key
            body = r.json()
            if "error" in body:
                raise RuntimeError("%s: %s" % (method, body["error"]))
            return body.get("result")
        raise RuntimeError("%s: gave up after retries (%s)" % (method, redact(last_err)))


def get_mint_info(rpc, mint):
    """Mint authority, freeze authority, decimals, supply, token program and
    Token-2022 extensions."""
    res = rpc.call("getAccountInfo", [mint, {"encoding": "jsonParsed"}])
    val = (res or {}).get("value")
    if not val:
        return None
    parsed = val.get("data", {}).get("parsed", {})
    info = parsed.get("info", {})
    program = val.get("owner")
    exts = {e.get("extension"): e.get("state") for e in info.get("extensions", []) if isinstance(e, dict)}
    fee_pct = None
    tf = exts.get("transferFeeConfig")
    if tf:
        newer = tf.get("newerTransferFee") or {}
        bps = newer.get("transferFeeBasisPoints")
        if bps is not None:
            fee_pct = bps / 100.0
    return {
        "token_program": "token-2022" if program == TOKEN_2022_PROGRAM else "spl-token",
        "decimals": info.get("decimals"),
        "supply": int(info.get("supply", 0)),
        "mint_authority": info.get("mintAuthority"),
        "freeze_authority": info.get("freezeAuthority"),
        "extensions": list(exts.keys()),
        "transfer_fee_pct": fee_pct,
        "has_permanent_delegate": "permanentDelegate" in exts,
        "non_transferable": "nonTransferable" in exts,
        "has_transfer_hook": "transferHook" in exts,
    }


def get_largest_holders(rpc, mint):
    """Top 20 token accounts with owner wallets, flagging program-owned
    accounts (bonding curve, AMM pools, vaults) so they can be excluded from
    concentration math."""
    res = rpc.call("getTokenLargestAccounts", [mint])
    accounts = (res or {}).get("value", [])
    if not accounts:
        return []
    addrs = [a["address"] for a in accounts]
    infos = rpc.call("getMultipleAccounts", [addrs, {"encoding": "jsonParsed"}]) or {}
    owners = []
    for a, v in zip(accounts, infos.get("value", [])):
        owner = None
        if v:
            owner = v.get("data", {}).get("parsed", {}).get("info", {}).get("owner")
        owners.append(owner)
    uniq = [o for o in dict.fromkeys(owners) if o]
    owner_programs = {}
    for i in range(0, len(uniq), 100):
        chunk = uniq[i:i + 100]
        # dataSlice keeps the response tiny: only the owner field is needed
        vals = (rpc.call("getMultipleAccounts", [chunk, {"encoding": "base64", "dataSlice": {"offset": 0, "length": 0}}]) or {}).get("value", [])
        for o, v in zip(chunk, vals):
            owner_programs[o] = v.get("owner") if v else SYSTEM_PROGRAM
    out = []
    for a, owner in zip(accounts, owners):
        prog = owner_programs.get(owner, SYSTEM_PROGRAM)
        out.append({
            "token_account": a["address"],
            "owner": owner,
            "amount": int(a["amount"]),
            "is_program_owned": prog != SYSTEM_PROGRAM,
            "owner_program": prog,
        })
    return out


def get_bonding_curve(rpc, mint):
    """Read and parse the pump.fun BondingCurve account for one mint."""
    pda = bonding_curve_pda(mint)
    res = rpc.call("getAccountInfo", [pda, {"encoding": "base64"}])
    val = (res or {}).get("value")
    if not val:
        return {"bonding_curve": pda, "exists": False}
    import base64
    return parse_bonding_curve(base64.b64decode(val["data"][0]), pda)


def get_bonding_curves(rpc, mints):
    """Batch read: up to 100 curves per getMultipleAccounts call. Returns
    {mint: parsed curve or None}."""
    import base64
    out = {}
    pdas = {m: bonding_curve_pda(m) for m in mints}
    items = list(pdas.items())
    for i in range(0, len(items), 100):
        chunk = items[i:i + 100]
        res = rpc.call("getMultipleAccounts", [[pda for _, pda in chunk], {"encoding": "base64"}]) or {}
        for (m, pda), val in zip(chunk, res.get("value") or []):
            out[m] = parse_bonding_curve(base64.b64decode(val["data"][0]), pda) if val else None
    return out


def parse_bonding_curve(raw, pda=None):
    """Layout (anchor IDL, Oct 2026): 8-byte discriminator, virtual_token_reserves
    u64 @8, virtual_quote_reserves u64 @16, real_token_reserves u64 @24,
    real_quote_reserves u64 @32, token_total_supply u64 @40, complete bool @48,
    creator pubkey @49, is_mayhem_mode @81, is_cashback_coin @82, quote_mint @83,
    creator_fee_bps u64 @115, can_edit_creator_fee @123, is_holder_reward @124.
    Older accounts are shorter; missing trailing fields read as default."""
    if len(raw) < 8 + 5 * 8 + 1 or raw[:8] != BONDING_CURVE_DISCRIMINATOR:
        return {"bonding_curve": pda, "exists": False}
    vt, vq, rt, rq, total = struct.unpack_from("<QQQQQ", raw, 8)
    complete = raw[48] == 1
    creator = b58encode(raw[49:81]) if len(raw) >= 81 else None
    mayhem = (raw[81] == 1) if len(raw) >= 82 else None
    # quote_mint sits at bytes 83-115 (all zeros = SOL). Curves can be quoted
    # in USDC (May 2026), a custom asset (Sept 2026) or another pump coin.
    qm = raw[83:115] if len(raw) >= 115 else bytes(32)
    if qm == bytes(32):
        quote = "SOL"
    elif qm == b58decode(USDC_MINT):
        quote = "USDC"
    else:
        quote = b58encode(qm)
    holder_reward = (raw[124] == 1) if len(raw) >= 125 else None
    progress = max(0.0, min(100.0, (1 - rt / INITIAL_REAL_TOKEN_RESERVES) * 100)) if not complete else 100.0
    price_sol = (vq / 1e9) / (vt / 1e6) if (vt and quote == "SOL") else None
    return {
        "bonding_curve": pda,
        "exists": True,
        "mayhem": mayhem if mayhem is not None else (total > TOTAL_SUPPLY),
        "quote": quote,
        "is_holder_reward": holder_reward,
        "virtual_token_reserves": vt,
        "virtual_quote_reserves": vq,
        "real_token_reserves": rt,
        "real_quote_reserves": rq,
        "token_total_supply": total,
        "complete": complete,
        "creator": creator,
        "progress_pct": progress,
        "price_sol": price_sol,
        "sol_in_curve": (rq / 1e9) if quote == "SOL" else None,
    }


def canonical_pool_pda(mint, quote_mint=SOL_MINT):
    """The pool pump.fun itself opens when a curve completes (PumpSwap pool index 0, created
    by the mint's pool authority, in the token the curve was quoted in). Anyone can open
    other pools of the same coin."""
    authority = find_program_address([b"pool-authority", b58decode(mint)], PUMP_PROGRAM)[0]
    return find_program_address([b"pool", struct.pack("<H", 0), b58decode(authority), b58decode(mint), b58decode(quote_mint)],
                                PUMPSWAP_PROGRAM)[0]


def get_canonical_pool(rpc, mint, quote_mint=SOL_MINT):
    """Price and reserves of the canonical PumpSwap pool, from the chain, in one call: the
    vault addresses are derived (under both token programs) instead of read first.
    exists is False when there is no such pool; None when the read cannot be trusted, for
    example vaults that are not where the pool account says they are."""
    import base64
    pool = canonical_pool_pda(mint, quote_mint)
    vaults = [associated_token_address(pool, m, prog) for m in (mint, quote_mint) for prog in (TOKEN_2022_PROGRAM, TOKEN_PROGRAM)]
    res = rpc.call("getMultipleAccounts", [[pool, quote_mint] + vaults, {"encoding": "base64"}]) or {}
    vals = res.get("value") or []
    if len(vals) != 6:
        return None
    if not vals[0]:
        return {"pool": pool, "exists": False}
    raw = [base64.b64decode(v["data"][0]) if v else b"" for v in vals]
    return parse_pool(raw[0], mint, quote_mint, raw[1], dict(zip(vaults, raw[2:])), pool)


def parse_pool(raw, mint, quote_mint, quote_mint_account, vaults, pda=None):
    """PumpSwap Pool layout (checked against live pools, Dec 2026): 8-byte discriminator,
    pool_bump u8 @8, index u16 @9, creator @11, base_mint @43, quote_mint @75, lp_mint @107,
    base vault @139, quote vault @171, lp_supply u64 @203, coin_creator @211, two flags,
    virtual_quote_reserves i64 @245. The price is (quote tokens in the vault + virtual) /
    coins in the vault. The virtual part is 17.58 SOL on ordinary coins, so a drained pool
    still shows a price of some 18 SOL of market cap; on mayhem-mode coins it is zero or a
    hair below it, which is why the field is read as signed.

    quote_mint_account: the raw mint account, for its decimals (@44). vaults: {address: raw
    token account}. Returns None when anything does not line up."""
    if len(raw) < 211 or raw[:8] != PUMPSWAP_POOL_DISCRIMINATOR or len(quote_mint_account) < 45:
        return None
    if b58encode(raw[43:75]) != mint or b58encode(raw[75:107]) != quote_mint:
        return None
    base_acc, quote_acc = vaults.get(b58encode(raw[139:171])), vaults.get(b58encode(raw[171:203]))
    if not base_acc or not quote_acc or len(base_acc) < 72 or len(quote_acc) < 72:
        return None
    unit = 10.0 ** quote_mint_account[44]
    tokens = struct.unpack_from("<Q", base_acc, 64)[0] / 1e6
    quote = struct.unpack_from("<Q", quote_acc, 64)[0] / unit
    virtual = struct.unpack_from("<q", raw, 245)[0] / unit if len(raw) >= 253 else 0.0
    if tokens <= 0 or quote + virtual <= 0:
        return None
    return {"pool": pda, "exists": True, "quote_mint": quote_mint, "tokens": tokens, "quote": quote, "virtual_quote": virtual,
            "price_quote": (quote + virtual) / tokens}


def _token_deltas(tx, mint):
    """Per-owner change in token balance for one mint, in raw units."""
    meta = tx.get("meta") or {}
    pre = {}
    post = {}
    for b in meta.get("preTokenBalances", []):
        if b.get("mint") == mint:
            pre[b.get("owner")] = int(b["uiTokenAmount"]["amount"])
    for b in meta.get("postTokenBalances", []):
        if b.get("mint") == mint:
            post[b.get("owner")] = int(b["uiTokenAmount"]["amount"])
    out = {}
    for owner in set(pre) | set(post):
        d = post.get(owner, 0) - pre.get(owner, 0)
        if d:
            out[owner] = d
    return out


# Programs a human using pump.fun's own site or a wallet's built-in swap hits
# directly. Anything else at the top level (bot routers, Jito bundlers,
# aggregators) is a program-driven buy.
FRONTEND_PROGRAMS = {PUMP_PROGRAM, "ComputeBudget111111111111111111111111111111", SYSTEM_PROGRAM, TOKEN_PROGRAM,
                     TOKEN_2022_PROGRAM, ASSOCIATED_TOKEN_PROGRAM, "pfeeUxB6jkeY1Hxd7CsFCAjcbHA9rWtchMGdZ6VojVZ"}


def _tx_payer_and_programs(tx):
    """Fee payer and the set of top-level program ids of a json-encoded tx."""
    msg = (tx.get("transaction") or {}).get("message") or {}
    keys = msg.get("accountKeys") or []
    def key(i):
        k = keys[i] if i < len(keys) else None
        return k.get("pubkey") if isinstance(k, dict) else k
    payer = key(0)
    programs = set()
    for ins in msg.get("instructions") or []:
        idx = ins.get("programIdIndex")
        pid = key(idx) if idx is not None else ins.get("programId")
        if pid:
            programs.add(pid)
    return payer, programs


def funding_sources(rpc, wallets, max_wallets=8):
    """For each wallet, the account that sent it its first SOL (its funder),
    from its oldest reachable transaction. Returns {wallet: funder or None}.
    Costs about two calls per wallet, so callers cap the list."""
    out = {}
    for w in wallets[:max_wallets]:
        funder = None
        try:
            page = rpc.call("getSignaturesForAddress", [w, {"limit": 1000}]) or []
            if page and len(page) < 1000:
                oldest = page[-1]["signature"]
                tx = get_transaction(rpc, oldest)
                if tx:
                    payer, _ = _tx_payer_and_programs(tx)
                    meta = tx.get("meta") or {}
                    keys = ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []
                    pre, post = meta.get("preBalances") or [], meta.get("postBalances") or []
                    # the funder is the account whose SOL balance fell the most in the wallet's first tx
                    best = None
                    for i, k in enumerate(keys):
                        kk = k.get("pubkey") if isinstance(k, dict) else k
                        if kk == w or i >= len(pre) or i >= len(post):
                            continue
                        drop = pre[i] - post[i]
                        if drop > 0 and (best is None or drop > best[0]):
                            best = (drop, kk)
                    funder = best[1] if best else payer
        except Exception:
            funder = None
        out[w] = funder
    return out


def cluster_by_funder(amounts, funders, total_supply=TOTAL_SUPPLY):
    """Share of supply held by wallets that share a funding source (two or
    more wallets funded by the same account), and the largest such cluster."""
    groups = {}
    for w, f in funders.items():
        if f:
            groups.setdefault(f, []).append(w)
    clustered = [ws for ws in groups.values() if len(ws) >= 2]
    amt = sum(amounts.get(w, 0) for ws in clustered for w in ws)
    biggest = max((sum(amounts.get(w, 0) for w in ws) for ws in clustered), default=0)
    return {"funder_clusters": len(clustered), "funder_linked_wallets": sum(len(ws) for ws in clustered),
            "funder_linked_pct": amt / total_supply * 100, "largest_cluster_pct": biggest / total_supply * 100}


CREATE_DISCRIMINATORS = {bytes([24, 30, 200, 40, 5, 28, 7, 119]), bytes([214, 144, 76, 236, 95, 139, 49, 180])}  # sha256("global:create")[:8], sha256("global:create_v2")[:8]


def creator_history(rpc, creator, max_pages=2, max_tx_reads=25):
    """Count the creator's prior pump.fun launches from its signature
    history: transactions that touch the pump program and whose memo-free
    instruction data starts with a create discriminator. Reads at most
    max_tx_reads transactions, newest first, so a serial deployer is
    recognised cheaply while a one-off creator costs a handful of calls."""
    sigs = []
    before = None
    for _ in range(max_pages):
        page = rpc.call("getSignaturesForAddress", [creator, {"limit": 1000, "before": before}]) or []
        sigs.extend(page)
        if len(page) < 1000:
            break
        before = page[-1]["signature"]
    complete = len(sigs) < 1000 * max_pages
    creates = 0
    reads = 0
    for sg in sigs:
        if sg.get("err"):
            continue
        if reads >= max_tx_reads:
            break
        try:
            tx = get_transaction(rpc, sg["signature"])
        except Exception:
            continue
        reads += 1
        if not tx:
            continue
        msg = (tx.get("transaction") or {}).get("message") or {}
        keys = msg.get("accountKeys") or []
        keyset = {k.get("pubkey") if isinstance(k, dict) else k for k in keys}
        if PUMP_PROGRAM not in keyset:
            continue
        for ins in msg.get("instructions") or []:
            data = ins.get("data")
            if not data:
                continue
            try:
                raw = b58decode(data)
            except Exception:
                continue
            if raw[:8] in CREATE_DISCRIMINATORS:
                creates += 1
                break
    return {"creator_signatures": len(sigs), "creator_history_complete": complete,
            "creator_creates_seen": creates, "creator_tx_reads": reads}


_TX_VERSION = [1]  # highest transaction version to ask for; lowered automatically if the RPC rejects it


def get_transaction(rpc, signature):
    """getTransaction that keeps up with new transaction versions. Solana added
    version 1 transactions in 2026; asking for too low a version errors with
    -32015, asking for an unknown one errors with invalid params."""
    while True:
        try:
            return rpc.call("getTransaction", [signature, {"encoding": "json", "maxSupportedTransactionVersion": _TX_VERSION[0]}])
        except RuntimeError as e:
            msg = str(e)
            if "-32015" in msg or "not supported by the requesting client" in msg:
                # the chain has a newer version than we asked for: raise the ceiling
                if _TX_VERSION[0] < 8:
                    _TX_VERSION[0] += 1
                    continue
            if "Invalid param" in msg and _TX_VERSION[0] > 0:
                _TX_VERSION[0] -= 1  # this RPC does not know the version we asked for
                continue
            raise


def early_trades(rpc, mint, bonding_curve, creator=None, token_program=TOKEN_PROGRAM, total_supply=TOTAL_SUPPLY, max_pages=8, sniper_slots=5, max_txs=40):
    """Walk the bonding curve's signature history back to the creation
    transaction and measure who bought in the creation slot (bundle) and in
    the next few slots (snipers). Returns None if the history is too long to
    reach the start within max_pages."""
    sigs = []
    before = None
    for _ in range(max_pages):
        page = rpc.call("getSignaturesForAddress", [bonding_curve, {"limit": 1000, "before": before}]) or []
        sigs.extend(page)
        if len(page) < 1000:
            break
        before = page[-1]["signature"]
    else:
        return None  # did not reach the creation tx
    if not sigs:
        return None
    sigs = [s for s in sigs if not s.get("err")]
    sigs.reverse()  # oldest first
    creation_slot = sigs[0]["slot"]
    window = [s for s in sigs if s["slot"] <= creation_slot + sniper_slots][:max_txs]

    bundle_buys, sniper_buys = {}, {}
    creator_buy = 0
    unreadable = 0
    payer_of = {}          # buyer wallet -> fee payer of its first buy
    direct_buys = 0        # buys whose outer instruction targets the pump program (front-end style)
    routed_buys = 0        # buys routed through another program (bots, aggregators, bundlers)
    for s in window:
        try:
            tx = get_transaction(rpc, s["signature"])
        except Exception:
            unreadable += 1
            continue
        if not tx:
            continue
        deltas = _token_deltas(tx, mint)
        payer, programs = _tx_payer_and_programs(tx)
        bought = False
        for owner, d in deltas.items():
            if d <= 0 or owner == bonding_curve:
                continue
            bought = True
            if creator and owner == creator:
                creator_buy += d
                continue
            target = bundle_buys if s["slot"] == creation_slot else sniper_buys
            target[owner] = target.get(owner, 0) + d
            payer_of.setdefault(owner, payer)
        if bought:
            if programs and all(pg in FRONTEND_PROGRAMS for pg in programs):
                direct_buys += 1
            else:
                routed_buys += 1

    # how much of the early supply is still held (overhang) - one batched read
    wallets = list(dict.fromkeys(list(bundle_buys) + list(sniper_buys)))
    still_held = 0
    if wallets and token_program:  # token_program None = unknown, skip the balance read
        atas = [associated_token_address(w, mint, token_program) for w in wallets]
        vals = (rpc.call("getMultipleAccounts", [atas, {"encoding": "jsonParsed"}]) or {}).get("value", [])
        for v in vals:
            if v:
                try:
                    still_held += int(v["data"]["parsed"]["info"]["tokenAmount"]["amount"])
                except (KeyError, TypeError, ValueError):
                    pass
    early_total = sum(bundle_buys.values()) + sum(sniper_buys.values())
    held_pct = None
    if early_total and token_program:
        held_pct = still_held / early_total * 100
    # shared fee payer: wallets that did not pay for their own buy belong to whoever did
    payer_groups = {}
    for w, pay in payer_of.items():
        if pay and pay != w:
            payer_groups.setdefault(pay, set()).add(w)
    linked = set()
    for pay, ws in payer_groups.items():
        if len(ws) >= 2 or pay in bundle_buys or pay in sniper_buys:
            linked |= ws
            linked.add(pay)
    linked_amount = sum(bundle_buys.get(w, 0) + sniper_buys.get(w, 0) for w in linked)
    total_buys = direct_buys + routed_buys
    return {
        "early_wallets": list(dict.fromkeys(list(bundle_buys) + list(sniper_buys))),
        "early_amounts": {w: bundle_buys.get(w, 0) + sniper_buys.get(w, 0) for w in wallets},
        "payer_linked_wallets": len(linked),
        "payer_linked_pct": linked_amount / total_supply * 100,
        "direct_buy_share": (direct_buys / total_buys) if total_buys else None,
        "creation_slot": creation_slot,
        "creation_signature": sigs[0]["signature"],
        "creation_time": sigs[0].get("blockTime"),
        "creator_initial_buy_pct": creator_buy / total_supply * 100,
        "bundled_pct": sum(bundle_buys.values()) / total_supply * 100,
        "bundle_wallets": len(bundle_buys),
        "sniper_pct": sum(sniper_buys.values()) / total_supply * 100,
        "sniper_wallets": len(sniper_buys),
        "early_still_held_pct": held_pct,
        "txs_in_window": len(window),
        "txs_unreadable": unreadable,
        "total_signatures_seen": len(sigs),
    }


def wallet_age_days(rpc, wallet, max_pages=3):
    """Age from the wallet's oldest signature. Returns None when the history
    is longer than max_pages * 1000 signatures (a busy wallet, not a fresh one)."""
    before = None
    oldest = None
    for _ in range(max_pages):
        page = rpc.call("getSignaturesForAddress", [wallet, {"limit": 1000, "before": before}]) or []
        if not page:
            break
        oldest = page[-1].get("blockTime") or oldest
        if len(page) < 1000:
            break
        before = page[-1]["signature"]
    else:
        return None
    if not oldest:
        return None
    return (time.time() - oldest) / 86400.0


def helius_holder_count(api_key, mint, max_pages=10):
    """Number of token accounts with a non-zero balance via Helius DAS
    getTokenAccounts (10 credits per page). Uses the response's `total` when
    present, otherwise pages. Counts token accounts, not unique owners."""
    url = "https://mainnet.helius-rpc.com/?api-key=" + api_key
    count = 0
    cursor = None
    for _ in range(max_pages):
        params = {"mint": mint, "limit": 1000, "options": {"showZeroBalance": False}}
        if cursor:
            params["cursor"] = cursor
        r = requests.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "getTokenAccounts", "params": params}, timeout=30)
        if r.status_code >= 400:
            raise RuntimeError("getTokenAccounts: HTTP %d from Helius" % r.status_code)
        res = r.json().get("result") or {}
        if res.get("total") is not None and not cursor:
            return int(res["total"])
        accts = res.get("token_accounts") or []
        count += len(accts)
        cursor = res.get("cursor")
        if not cursor or len(accts) < 1000:
            return count
    return count  # lower bound after max_pages
