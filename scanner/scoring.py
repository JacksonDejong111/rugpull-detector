"""Rule-based scoring of pump.fun token features.

Two outputs:
  1. risk_score (0-100): weighted sum of red flags minus green flags.
  2. outcome estimate: a log-odds model seeded with pump.fun base rates and
     adjusted by likelihood ratios per signal. This is a hand-set heuristic
     until train.py fits real weights from your own labeled scans.

Every rule records the evidence it saw so the report can show its work.
Features that are None (unknown) never fire a rule; the report lists what
could not be checked so you know how blind the scan was.
"""

import math

# ---------------------------------------------------------------------------
# Base rates (see signal catalog report, section "Base rates").
# Roughly 1 in 70 pump.fun launches completes the bonding curve, and most
# graduated tokens still lose most of their value within days.
# ---------------------------------------------------------------------------
PRIOR_GRADUATE = 0.018          # Aug 2026: 18,202 of 1.03M launches bonded (1.8%)
PRIOR_SURVIVE_AFTER_GRADUATION = 0.15  # MELT (2026): ~84% of migrated tokens crash within 20 min of migration

# P(graduate | virtual SOL reserves reached), from Marino et al. (arXiv
# 2602.14860, Feb 2026). The curve starts at 30 virtual SOL and completes near
# 115, so this replaces the flat prior whenever curve state is known.
VSOL_TO_PGRAD = [(30, 0.006), (50, 0.10), (80, 0.354), (100, 0.638), (115, 0.98)]


def graduation_prior(features):
    vsol = features.get("virtual_sol_reserves_sol")
    if vsol is None and features.get("curve_progress_pct") is not None:
        # constant product: vSOL = 30 * 1073 / (1073 - 793.1 * progress)
        sold = 793.1 * features["curve_progress_pct"] / 100.0
        vsol = 30 * 1073.0 / max(1073.0 - sold, 1.0)
    if vsol is None:
        return PRIOR_GRADUATE
    if vsol <= VSOL_TO_PGRAD[0][0]:
        return VSOL_TO_PGRAD[0][1]
    for (x0, y0), (x1, y1) in zip(VSOL_TO_PGRAD, VSOL_TO_PGRAD[1:]):
        if vsol <= x1:
            return y0 + (y1 - y0) * (vsol - x0) / (x1 - x0)
    return VSOL_TO_PGRAD[-1][1]


def _num(v):
    return v is not None and isinstance(v, (int, float)) and not isinstance(v, bool)


def _between(v, lo, hi):
    return _num(v) and lo <= v < hi


# Each rule: id, group, points (positive = scam risk, negative = healthy),
# lr = likelihood ratio applied to the outcome model when fired (>1 helps,
# <1 hurts), check(features) -> (fired: True/False/None, evidence: str).
# None means the feature was unavailable, and the rule is skipped.

RULES = []


def rule(id, group, points, lr, why, floor=None):
    """floor: if the rule fires, the final risk score cannot drop below this
    value no matter how many green flags exist (hard red flags)."""
    def wrap(fn):
        RULES.append({"id": id, "group": group, "points": points, "lr": lr, "why": why, "floor": floor, "check": fn})
        return fn
    return wrap


# --- Token program / contract -------------------------------------------------

@rule("mint_authority", "contract", 25, 0.5, "Mint authority still active: supply can be inflated at will.", floor=70)
def _(f):
    v = f.get("mint_authority_revoked")
    if v is None:
        return None, ""
    return (not v), "mint authority not revoked" if not v else "mint authority revoked"


@rule("freeze_authority", "contract", 25, 0.5, "Freeze authority still active: holder accounts can be frozen (honeypot-style).", floor=70)
def _(f):
    v = f.get("freeze_authority_revoked")
    if v is None:
        return None, ""
    return (not v), "freeze authority present" if not v else "freeze authority revoked"


@rule("token2022_extensions", "contract", 30, 0.4, "Token-2022 extension that can tax, block or seize transfers.", floor=70)
def _(f):
    if f.get("token_program") is None:
        return None, ""
    bad = []
    if (f.get("transfer_fee_pct") or 0) > 0:
        bad.append("transfer fee %.2f%%" % f["transfer_fee_pct"])
    if f.get("has_permanent_delegate"):
        bad.append("permanent delegate")
    if f.get("non_transferable"):
        bad.append("non-transferable")
    if f.get("has_transfer_hook"):
        bad.append("transfer hook")
    return bool(bad), ", ".join(bad) if bad else "standard SPL token, no risky extensions"


@rule("metadata_mutable", "contract", 3, 0.95, "Mutable metadata: name/image/socials can be swapped later (common, weak signal).")
def _(f):
    v = f.get("metadata_mutable")
    if v is None:
        return None, ""
    return bool(v), "metadata mutable" if v else "metadata immutable"


@rule("rugcheck_rugged", "contract", 40, 0.05, "RugCheck marks this token as already rugged.", floor=85)
def _(f):
    v = f.get("rugcheck_rugged")
    if v is None:
        return None, ""
    return bool(v), "rugcheck rugged=true" if v else "rugcheck rugged=false"


# --- Dev / creator ------------------------------------------------------------

@rule("dev_holding_high", "dev", 20, 0.5, "Dev wallet holds 10%+ of supply: one click from a dump.")
def _(f):
    v = f.get("dev_holding_pct")
    if v is None:
        return None, ""
    return v >= 10, "dev holds %.1f%% of supply" % v


@rule("dev_holding_moderate", "dev", 5, 0.85, "Dev holds 5-10%: above the level most terminals flag as caution.")
def _(f):
    v = f.get("dev_holding_pct")
    if v is None:
        return None, ""
    return _between(v, 5, 10), ""


@rule("dev_holding_extreme", "dev", 15, 0.6, "Dev holds 20%+ (stacks with the rule above).")
def _(f):
    v = f.get("dev_holding_pct")
    if v is None:
        return None, ""
    return v >= 20, ""


@rule("dev_sold_all", "dev", 10, 0.7, "Dev sold entire position. Common (devs sell within a minute on most launches) but means nobody with inside knowledge has a stake.")
def _(f):
    v = f.get("dev_sold_all")
    if v is None:
        return None, ""
    return bool(v), "dev sold all" if v else "dev still holds some"


@rule("dev_initial_buy_high", "dev", 10, 0.7, "Dev bought a big chunk on the first trade: launch was pre-loaded.")
def _(f):
    v = f.get("dev_initial_buy_pct")
    if v is None:
        return None, ""
    return v >= 8, "dev initial buy %.1f%%" % v


@rule("serial_deployer", "dev", 20, 0.5, "Creator wallet has launched many tokens before: a factory, not a project.")
def _(f):
    v = f.get("creator_token_count")
    if v is None:
        return None, ""
    return v >= 5, "creator launched %d tokens before" % v


@rule("serial_deployer_extreme", "dev", 15, 0.6, "Creator has 20+ prior launches (stacks).")
def _(f):
    v = f.get("creator_token_count")
    if v is None:
        return None, ""
    return v >= 20, ""


@rule("creator_prior_rugs", "dev", 15, 0.5, "Creator's earlier tokens were flagged as rugged.")
def _(f):
    v = f.get("creator_rugged_count")
    if v is None:
        return None, ""
    return v >= 1, "%d prior tokens rugged" % v


@rule("creator_prior_graduation", "dev", -5, 4.0, "Creator has bonded a token before. Devs with a prior graduation bond at roughly 7x the base rate.")
def _(f):
    v = f.get("creator_graduated_count")
    if v is None:
        return None, ""
    return v >= 1, "%d prior graduations" % v


@rule("mayhem_mode", "launch", 5, 0.4, "Mayhem-mode coin: 2B supply with an autonomous agent trading half of it for 24h. Graduates far less often and can trap sellers.")
def _(f):
    v = f.get("is_mayhem_mode")
    if v is None:
        return None, ""
    return bool(v), "mayhem mode"


@rule("bot_graduation", "lifecycle", 15, 0.3, "Graduated with under 20 holders: the curve was bought out by bots, not a crowd.")
def _(f):
    h = f.get("holder_count")
    if h is None or not f.get("bonding_complete"):
        return None, ""
    return h < 20, "%d holders after graduation" % h


@rule("creator_fresh_wallet", "dev", 5, 0.8, "Creator wallet is under 7 days old: disposable identity.")
def _(f):
    v = f.get("creator_wallet_age_days")
    if v is None:
        return None, ""
    return v < 7, "creator wallet age %.1f days" % v


# --- Launch manipulation ------------------------------------------------------

@rule("bundled", "launch", 20, 0.4, "10%+ of supply bought in the creation block by linked wallets (Jito bundle). Hidden overhang that dumps together.")
def _(f):
    v = f.get("bundled_pct")
    if v is None:
        return None, ""
    return v >= 10, "bundled supply %.1f%%" % v


@rule("one_entity_supply", "launch", 15, 0.4, "Wallets sharing a fee payer or a funding source hold 15%+ of supply: one actor wearing several wallets.")
def _(f):
    v = max((x for x in (f.get("payer_linked_pct"), f.get("funder_linked_pct")) if x is not None), default=None)
    if v is None:
        return None, ""
    return v >= 15, "linked wallets hold %.1f%% (payer %s, funder %s)" % (
        v, "%.0f%%" % f["payer_linked_pct"] if f.get("payer_linked_pct") is not None else "?",
        "%.0f%%" % f["funder_linked_pct"] if f.get("funder_linked_pct") is not None else "?")


@rule("bot_buys", "launch", 10, 0.6, "Fewer than 30% of early buys came straight from the pump.fun front end: the opening was program-driven.")
def _(f):
    v = f.get("direct_buy_share")
    if v is None:
        return None, ""
    return v < 0.3, "%.0f%% of early buys were direct" % (100 * v)


@rule("human_buys", "launch", -5, 1.5, "Most early buys came straight from the front end: a crowd, not a script.")
def _(f):
    v = f.get("direct_buy_share")
    if v is None:
        return None, ""
    return v >= 0.7, "%.0f%% of early buys were direct" % (100 * v)


@rule("bundled_extreme", "launch", 15, 0.5, "30%+ of supply bundled (stacks).")
def _(f):
    v = f.get("bundled_pct")
    if v is None:
        return None, ""
    return v >= 30, ""


@rule("sniped", "launch", 5, 0.85, "Large share sniped in the first blocks. Over half of launches are sniped, so only a big share counts.")
def _(f):
    v = f.get("sniper_pct")
    if v is None:
        return None, ""
    return v >= 15, "sniped supply %.1f%%" % v


@rule("clean_launch", "launch", -5, 1.5, "Little bundled or sniped supply: more organic open.")
def _(f):
    b, s = f.get("bundled_pct"), f.get("sniper_pct")
    if b is None or s is None:
        return None, ""
    return (b < 5 and s < 5), "bundled %.1f%%, sniped %.1f%%" % (b, s)


# --- Holders --------------------------------------------------------------------

@rule("top10_concentrated", "holders", 10, 0.8, "Top 10 non-pool wallets hold 30%+ of supply (also common among winners, so weighted lightly on its own).")
def _(f):
    v = f.get("top10_pct")
    if v is None:
        return None, ""
    return v >= 30, "top10 holds %.1f%%" % v


@rule("top10_extreme", "holders", 15, 0.6, "Top 10 hold 50%+ (stacks).")
def _(f):
    v = f.get("top10_pct")
    if v is None:
        return None, ""
    return v >= 50, ""


@rule("single_whale", "holders", 10, 0.6, "One non-pool wallet holds 10%+.")
def _(f):
    v = f.get("top1_pct")
    if v is None:
        return None, ""
    return v >= 10, "largest wallet holds %.1f%%" % v


@rule("insiders", "holders", 15, 0.5, "Wallet clusters linked by funding/transfers hold a big share.")
def _(f):
    v = f.get("insider_pct")
    if v is None:
        return None, ""
    return v >= 15, "insider networks hold %.1f%%" % v


@rule("few_holders", "holders", 10, 0.6, "Very few holders for the token's age/market cap.")
def _(f):
    h, age = f.get("holder_count"), f.get("age_minutes")
    if h is None or age is None:
        return None, ""
    return (age >= 15 and h < 30), "%d holders at %.0f min" % (h, age)


@rule("holder_base", "holders", -5, 1.5, "Hundreds of holders: distribution is real.")
def _(f):
    h = f.get("holder_count")
    if h is None:
        return None, ""
    return h >= 500, "%d holders" % h


@rule("holder_base_large", "holders", -5, 1.5, "Thousands of holders (stacks).")
def _(f):
    h = f.get("holder_count")
    if h is None:
        return None, ""
    return h >= 2000, ""


@rule("well_distributed", "holders", -5, 1.3, "Top 10 non-pool wallets under 15% of supply, judged once most of the curve is sold or after graduation.")
def _(f):
    v, p = f.get("top10_pct"), f.get("curve_progress_pct")
    if v is None or (not f.get("bonding_complete") and (p is None or p < 50)):
        return None, ""
    return v < 15, "top10 holds %.1f%%" % v


@rule("early_crowd_concentrated", "holders", 10, 0.7, "Early in the curve, 10 wallets hold over 60% of everything sold so far.")
def _(f):
    v, p = f.get("top10_circ_pct"), f.get("curve_progress_pct")
    if v is None or p is None or p >= 50:
        return None, ""
    return v > 60, "top10 holds %.0f%% of tokens sold so far" % v


@rule("early_crowd_one_entity", "holders", 25, 0.3, "10 wallets hold 90%+ of everything sold so far: the float is one entity, everyone else is dust.", floor=50)
def _(f):
    v, p = f.get("top10_circ_pct"), f.get("curve_progress_pct")
    if v is None or p is None or p >= 50:
        return None, ""
    return v >= 90, "top10 holds %.0f%% of tokens sold so far" % v


# --- Liquidity ----------------------------------------------------------------

@rule("lp_unlocked", "liquidity", 25, 0.3, "Graduated but LP is not burned/locked: liquidity can be pulled.", floor=60)
def _(f):
    if not f.get("bonding_complete"):
        return None, ""
    v = f.get("lp_locked_pct")
    if v is None:
        return None, ""
    return v < 90, "lp locked %.1f%%" % v


@rule("lp_locked", "liquidity", -10, 1.5, "LP burned/locked after graduation.")
def _(f):
    if not f.get("bonding_complete"):
        return None, ""
    v = f.get("lp_locked_pct")
    if v is None:
        return None, ""
    return v >= 95, "lp locked %.1f%%" % v


@rule("thin_liquidity", "liquidity", 15, 0.5, "Graduated with under $5k liquidity: already drained or dying.")
def _(f):
    if not f.get("bonding_complete"):
        return None, ""
    v = f.get("liquidity_usd")
    if v is None:
        return None, ""
    return v < 5000, "liquidity $%.0f" % v


@rule("liq_to_mcap_low", "liquidity", 10, 0.6, "Liquidity is under 5% of market cap: price is easy to crater.")
def _(f):
    if not f.get("bonding_complete"):
        return None, ""
    v = f.get("liq_to_mcap")
    if v is None:
        return None, ""
    return v < 0.05, "liq/mcap %.3f" % v


# --- Trading activity --------------------------------------------------------

@rule("sell_pressure", "trading", 10, 0.6, "Sells dominate buys in the last hour while price falls.")
def _(f):
    r, pc = f.get("buy_sell_ratio_h1"), f.get("price_change_h1")
    if r is None or pc is None:
        return None, ""
    return (r < 0.6 and pc < -20), "buy/sell h1 %.2f, price h1 %.1f%%" % (r, pc)


@rule("already_dumped", "trading", 15, 0.4, "Price down 70%+ in the last hour: the dump has happened.")
def _(f):
    pc = f.get("price_change_h1")
    if pc is None:
        return None, ""
    return pc <= -70, "price h1 %.1f%%" % pc


@rule("wash_volume", "trading", 10, 0.6, "24h volume is many multiples of market cap with few holders: bot volume.")
def _(f):
    v, h = f.get("vol_to_mcap_h24"), f.get("holder_count")
    if v is None or h is None:
        return None, ""
    return (v > 5 and h < 200), "vol/mcap 24h %.1fx, %s holders" % (v, h)


@rule("dead_volume", "trading", 10, 0.5, "No trades in the last hour on a token older than an hour.")
def _(f):
    t, age = f.get("txns_h1"), f.get("age_minutes")
    if t is None or age is None:
        return None, ""
    return (age > 60 and t == 0), "0 txns in last hour at %.0f min" % age


@rule("buy_momentum", "trading", -5, 1.5, "Buys outnumber sells in the last hour with a rising price.")
def _(f):
    r, pc = f.get("buy_sell_ratio_h1"), f.get("price_change_h1")
    if r is None or pc is None:
        return None, ""
    return (r > 1.2 and pc > 0), "buy/sell h1 %.2f, price h1 %.1f%%" % (r, pc)


# --- Age / lifecycle ------------------------------------------------------------

@rule("newborn", "lifecycle", 10, 0.8, "Under 10 minutes old: most rugs happen here and nothing is proven yet.")
def _(f):
    age = f.get("age_minutes")
    if age is None:
        return None, ""
    return age < 10, "age %.1f min" % age


@rule("stalled_curve", "lifecycle", 10, 0.2, "Over an hour old with the curve under 10% filled: no demand.")
def _(f):
    age, p, done = f.get("age_minutes"), f.get("curve_progress_pct"), f.get("bonding_complete")
    if age is None or p is None or done:
        return None, ""
    return (age > 60 and p < 10), "curve %.1f%% at %.0f min" % (p, age)


@rule("graduated", "lifecycle", -10, 1.0, "Completed the bonding curve: survived the first filter.")
def _(f):
    v = f.get("bonding_complete")
    if v is None:
        return None, ""
    return bool(v), "graduated" if v else "still on curve"


@rule("survived_day", "lifecycle", -10, 2.0, "Over 24h old and still liquid.")
def _(f):
    age, liq = f.get("age_minutes"), f.get("liquidity_usd")
    if age is None or liq is None:
        return None, ""
    return (age > 1440 and liq > 20000), "age %.1f days, liq $%.0f" % (age / 1440, liq)


@rule("survived_week", "lifecycle", -10, 2.0, "Over 7 days old and still liquid (stacks).")
def _(f):
    age, liq = f.get("age_minutes"), f.get("liquidity_usd")
    if age is None or liq is None:
        return None, ""
    return (age > 10080 and liq > 20000), ""


@rule("koth", "lifecycle", -3, 2.0, "Reached King of the Hill (front-page slot on pump.fun).")
def _(f):
    v = f.get("koth_reached")
    if v is None:
        return None, ""
    return bool(v), "king of the hill reached" if v else "never king of the hill"


# --- Socials / off-chain ---------------------------------------------------------

@rule("no_socials", "social", 10, 0.6, "No X, Telegram or website linked at all.")
def _(f):
    v = f.get("social_count")
    if v is None:
        return None, ""
    return v == 0, "%d social links" % v


@rule("full_socials", "social", -3, 1.4, "X, Telegram and website all linked.")
def _(f):
    v = f.get("social_count")
    if v is None:
        return None, ""
    return v >= 3, ""


@rule("twitter_fake_association", "social", 10, 0.6, "Linked X account does not mention this token/contract: borrowed clout.")
def _(f):
    v = f.get("twitter_mentions_token")
    if v is None:
        return None, ""
    return (not v), "linked X account never mentions the token"


@rule("website_newborn", "social", 5, 0.8, "Website domain registered in the last 7 days.")
def _(f):
    v = f.get("website_domain_age_days")
    if v is None:
        return None, ""
    return v < 7, "domain age %.0f days" % v


@rule("website_down", "social", 5, 0.8, "Linked website does not load.")
def _(f):
    v = f.get("website_reachable")
    if v is None:
        return None, ""
    return (not v), "website unreachable"


@rule("twitter_newborn", "social", 5, 0.7, "Linked X account is under 30 days old: spun up for the launch.")
def _(f):
    v = f.get("twitter_account_age_days")
    if v is None:
        return None, ""
    return v < 30, "x account age %.0f days" % v


@rule("twitter_no_audience", "social", 3, 0.8, "Linked X account has under 100 followers.")
def _(f):
    v = f.get("twitter_followers")
    if v is None:
        return None, ""
    return v < 100, "%d followers" % v


@rule("telegram_tiny", "social", 3, 0.8, "Linked Telegram has under 30 members.")
def _(f):
    v = f.get("telegram_members")
    if v is None:
        return None, ""
    return v < 30, "%d members" % v


@rule("telegram_sizeable", "social", -2, 1.3, "Linked Telegram has 2,000+ members.")
def _(f):
    v = f.get("telegram_members")
    if v is None:
        return None, ""
    return v >= 2000, "%d members" % v


@rule("pool_pump", "liquidity", 60, 0.05, "Bonded within 3 minutes of creation (nobody bought it on the curve) and now 5x+ the migration cap: the pool is being pumped by its owner, the holders and the volume are theirs too. 876 of the recorded month's 905 '$500k+' coins; 6 of 184 labeled were alive a week later.", floor=70)
def _(f):
    age, mig, mc = f.get("age_minutes"), f.get("migrated_minutes_ago"), f.get("market_cap_usd")
    if age is None or mig is None or not mc:
        return None, ""
    bonded_in = age - mig
    if bonded_in >= 3 or mc < 250e3:
        return False, ""
    liq = f.get("liquidity_usd")
    return True, "bonded %.0f min after creation, cap $%.0fk%s%s" % (
        bonded_in, mc / 1e3,
        (", liquidity %.1f%% of cap" % (100 * liq / mc)) if liq is not None else "",
        (", top 10 hold %.1f%% across %s holders" % (f["top10_pct"], f.get("holder_count"))) if f.get("top10_pct") is not None else "")


@rule("known_crews", "holders", 8, 0.8, "One or more of the first buyers is a wallet the grader has seen early on 10+ coins with almost none surviving: a sniper/bundler crew. Provisional weight until measured by the weekly evaluation.")
def _(f):
    v = f.get("early_serial_losers")
    if v is None:
        return None, ""
    return v >= 1, "%d crew wallet%s among the first buyers" % (v, "" if v == 1 else "s")


@rule("late_copy", "social", 8, 0.75, "11th or later launch of a name that is bursting on pump.fun this hour (measured: 10.9% vs 15.0% crowd graduation at 10+ SOL).")
def _(f):
    p = f.get("narr_position")
    if p is None:
        return None, ""
    return p >= 11, "#%d launch of '%s' this hour" % (p, f.get("narr_term"))


@rule("copycat", "social", 10, 0.6, "Name/ticker copies an existing or trending token (RugCheck copycat flag or many same-ticker pairs).")
def _(f):
    c, n = f.get("copycat_flag"), f.get("same_symbol_pairs")
    if c is None and n is None:
        return None, ""
    fired = bool(c) or (n is not None and n >= 10)
    return fired, "copycat flag=%s, same-ticker pairs=%s" % (c, n)


@rule("promoted_comments", "social", 0, 1.2, "Reply count far above holder count: comment/bump bots. Paid promotion, which studies link to short-term pumps, not safety.")
def _(f):
    r, h = f.get("reply_count"), f.get("holder_count")
    if r is None or h is None:
        return None, ""
    return (r > 200 and r > 5 * max(h, 1)), "%d replies, %d holders" % (r, h)


@rule("community_chatter", "social", -2, 1.5, "Healthy reply count relative to holders.")
def _(f):
    r, h = f.get("reply_count"), f.get("holder_count")
    if r is None or h is None:
        return None, ""
    return (r >= 30 and r <= 5 * max(h, 1)), "%d replies, %d holders" % (r, h)


@rule("dex_paid", "social", -3, 1.3, "DexScreener enhanced info paid: small cost signal that someone is invested in the token's presentation.")
def _(f):
    v = f.get("dex_paid")
    if v is None:
        return None, ""
    return bool(v), "dex paid" if v else "dex not paid"


# --- Early-buyer behaviour and trade quality (strongest published signals) -----

@rule("early_buyers_exiting", "launch", 10, 0.25, "Wallets that bought in the first blocks have mostly sold: the people who knew first are leaving.")
def _(f):
    v, age = f.get("early_still_held_pct"), f.get("age_minutes")
    if v is None or age is None:
        return None, ""
    return (age >= 3 and v < 40), "early buyers still hold %.0f%% of what they bought" % v


@rule("early_buyers_holding", "launch", -3, 1.4, "Early buyers still hold most of their bags after the opening minutes.")
def _(f):
    v, age = f.get("early_still_held_pct"), f.get("age_minutes")
    if v is None or age is None:
        return None, ""
    return (age >= 10 and v >= 80), "early buyers still hold %.0f%%" % v


@rule("dust_trades", "trading", 5, 0.7, "Many tiny trades per SOL of curve progress: bot churn rather than conviction buying.")
def _(f):
    v = f.get("trades_per_sol")
    if v is None:
        return None, ""
    return v > 60, "%.1f trades per SOL raised" % v


@rule("dust_trades_extreme", "trading", 10, 0.5, "Over 100 trades per SOL raised: almost pure bot churn.")
def _(f):
    v = f.get("trades_per_sol")
    if v is None:
        return None, ""
    return v > 100, ""


@rule("conviction_trades", "trading", -3, 1.4, "Few, larger trades per SOL of curve progress from a real crowd: buyers sizing in.")
def _(f):
    v, h, c = f.get("trades_per_sol"), f.get("holder_count"), f.get("top10_circ_pct")
    if v is None or h is None:
        return None, ""
    crowd = h >= 30 and (c is None or c < 60)
    return (v < 15 and crowd), "%.1f trades per SOL raised, %d holders" % (v, h)


@rule("post_migration_crash", "lifecycle", 15, 0.4, "Trading below 0.4x the graduation price: the post-migration dump already happened.")
def _(f):
    v = f.get("price_vs_graduation")
    if v is None or not f.get("bonding_complete"):
        return None, ""
    return v < 0.4, "price is %.2fx the graduation price" % v


@rule("holding_above_graduation", "lifecycle", -5, 1.6, "Trading at 2x+ the graduation price: buyers after migration are still net holders.")
def _(f):
    v = f.get("price_vs_graduation")
    if v is None or not f.get("bonding_complete"):
        return None, ""
    return v >= 2, "price is %.2fx the graduation price" % v


@rule("fresh_migration", "lifecycle", 10, 0.6, "Migrated to the AMM minutes ago: about 3 in 4 graduates fall below 0.4x their migration price within 20 minutes.")
def _(f):
    v = f.get("migrated_minutes_ago")
    if v is None or not f.get("bonding_complete"):
        return None, ""
    return v < 30, "migrated %.0f min ago" % v


# --- RugCheck aggregate ------------------------------------------------------------

@rule("rugcheck_high", "aggregate", 10, 0.6, "RugCheck normalised score in the danger zone.")
def _(f):
    v = f.get("rugcheck_score_normalised")
    if v is None:
        return None, ""
    return v >= 60, "rugcheck normalised score %s" % v


RUGCHECK_COVERED_SUBSTR = ("liquidity", "mint authority", "freeze authority", "lp ", "lp unlocked", "holder", "ownership",
                           "concentration", "copycat", "transfer fee", "bonding curve")
RUGCHECK_COVERED_EXACT = ("rugged",)


@rule("rugcheck_danger_risks", "aggregate", 10, 0.6, "RugCheck lists a 'danger' level risk that no other rule here covers.")
def _(f):
    names = f.get("rugcheck_danger_names")
    if names is None:
        return None, ""
    other = [n for n in names if n.strip().lower() not in RUGCHECK_COVERED_EXACT
             and not any(k in n.lower() for k in RUGCHECK_COVERED_SUBSTR)]
    return len(other) >= 1, ", ".join(other) if other else "only risks already scored above"


# ---------------------------------------------------------------------------

VERDICTS = [
    (70, "AVOID", "Multiple hard red flags. Treat as a scam or a dead token."),
    (45, "HIGH RISK", "Serious warning signs. Only size you can lose entirely, and expect to."),
    (25, "SPECULATIVE", "Ordinary pump.fun risk. Nothing damning found, nothing proven either."),
    (0, "RELATIVELY CLEAN", "Few flags for a meme coin. Still a meme coin: most go to zero."),
]


def score(features):
    """Run every rule. Returns a dict with risk_score, verdict, fired rules,
    skipped rules, and the outcome estimate."""
    fired, clean, skipped = [], [], []
    risk = 0.0
    floor = 0.0
    log_odds_adj = 0.0

    for r in RULES:
        try:
            hit, evidence = r["check"](features)
        except Exception as e:  # a bad feature value should not kill the scan
            hit, evidence = None, "rule error: %s" % e
        entry = {"id": r["id"], "group": r["group"], "points": r["points"], "why": r["why"], "evidence": evidence}
        if hit is None:
            skipped.append(entry)
            continue
        if hit:
            risk += r["points"]
            log_odds_adj += math.log(r["lr"])
            if r.get("floor"):
                floor = max(floor, r["floor"])
            fired.append(entry)
        else:
            clean.append(entry)

    risk = max(floor, min(100.0, risk))

    graduated = bool(features.get("bonding_complete"))
    prior = PRIOR_SURVIVE_AFTER_GRADUATION if graduated else graduation_prior(features)
    prior = min(0.99, max(0.001, prior))
    prior_logit = math.log(prior / (1 - prior))
    p = 1 / (1 + math.exp(-(prior_logit + log_odds_adj)))

    verdict, blurb = VERDICTS[-1][1], VERDICTS[-1][2]
    for threshold, label, text in VERDICTS:
        if risk >= threshold:
            verdict, blurb = label, text
            break

    coverage = (len(fired) + len(clean)) / max(1, len(RULES))

    return {
        "risk_score": round(risk, 1),
        "verdict": verdict,
        "verdict_text": blurb,
        "outcome_label": "is still alive when re-checked a day or more after graduation" if graduated else "completes the bonding curve",
        "outcome_probability": round(p, 4),
        "outcome_prior": round(prior, 4),
        "fired": sorted(fired, key=lambda x: -x["points"]),
        "clean": clean,
        "skipped": skipped,
        "coverage": round(coverage, 2),
    }
