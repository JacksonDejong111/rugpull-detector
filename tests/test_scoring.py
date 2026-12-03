"""Sanity tests for the scoring rules. Run: python -m pytest tests/ -q"""

from scanner import scoring


def base_features(**over):
    f = {
        "mint": "x", "name": "Test", "symbol": "TEST",
        "mint_authority_revoked": True, "freeze_authority_revoked": True,
        "token_program": "spl-token", "transfer_fee_pct": 0, "has_permanent_delegate": False,
        "non_transferable": False, "has_transfer_hook": False, "metadata_mutable": True,
        "rugcheck_rugged": False, "rugcheck_score_normalised": 10, "rugcheck_danger_count": 0,
        "age_minutes": 45, "bonding_complete": False, "curve_progress_pct": 35.0,
        "koth_reached": False, "dev_holding_pct": 2.0, "dev_initial_buy_pct": 2.0,
        "dev_sold_all": False, "creator_token_count": 0, "creator_rugged_count": 0,
        "creator_wallet_age_days": 30, "bundled_pct": 1.0, "sniper_pct": 2.0,
        "holder_count": 180, "top1_pct": 3.0, "top10_pct": 14.0, "insider_pct": 2.0,
        "lp_locked_pct": None, "liquidity_usd": 12000, "market_cap_usd": 25000, "liq_to_mcap": 0.48,
        "vol_h24": 60000, "vol_to_mcap_h24": 2.4, "txns_h1": 120, "buys_h1": 70, "sells_h1": 50,
        "buy_sell_ratio_h1": 1.4, "price_change_h1": 12.0, "social_count": 3, "twitter": "x",
        "telegram": "t", "website": "w", "twitter_mentions_token": True, "twitter_recently_renamed": False,
        "website_domain_age_days": 40, "website_reachable": True, "copycat_flag": False,
        "same_symbol_pairs": 1, "reply_count": 60, "dex_paid": True,
    }
    f.update(over)
    return f


def test_clean_token_scores_low():
    s = scoring.score(base_features())
    assert s["risk_score"] < 25
    assert s["verdict"] == "RELATIVELY CLEAN"
    assert s["outcome_probability"] > scoring.PRIOR_GRADUATE


def test_bundled_dev_heavy_token_scores_high():
    s = scoring.score(base_features(bundled_pct=45, dev_holding_pct=25, top10_pct=62, creator_token_count=30))
    assert s["risk_score"] >= 70
    assert s["verdict"] == "AVOID"
    assert s["outcome_probability"] < scoring.PRIOR_GRADUATE


def test_unknown_features_are_skipped_not_fired():
    s = scoring.score({"mint": "x"})
    assert s["fired"] == []
    assert s["coverage"] == 0.0
    assert s["outcome_probability"] == round(scoring.PRIOR_GRADUATE, 4)


def test_graduated_uses_survival_prior():
    s = scoring.score(base_features(bonding_complete=True, curve_progress_pct=100, lp_locked_pct=100, liquidity_usd=90000, market_cap_usd=900000, liq_to_mcap=0.1))
    assert s["outcome_prior"] == scoring.PRIOR_SURVIVE_AFTER_GRADUATION
    assert "lp_locked" in [r["id"] for r in s["fired"]]


def test_rugged_flag_dominates():
    s = scoring.score(base_features(rugcheck_rugged=True, price_change_h1=-95, liquidity_usd=50, bonding_complete=True, liq_to_mcap=0.001))
    assert s["verdict"] == "AVOID"


def test_graduation_prior_uses_constant_product_fallback():
    # 45% of the curve sold with no reserve read: vSOL = 30*1073/(1073-356.9) ~ 44.9 -> prior ~0.076
    p = scoring.graduation_prior({"curve_progress_pct": 45.0})
    assert 0.06 < p < 0.09
    assert scoring.graduation_prior({}) == scoring.PRIOR_GRADUATE
    assert scoring.graduation_prior({"virtual_sol_reserves_sol": 100.0}) > 0.6


def test_rugcheck_danger_only_counts_uncovered_risks():
    s = scoring.score(base_features(rugcheck_danger_names=["Low Liquidity"]))
    assert "rugcheck_danger_risks" not in [r["id"] for r in s["fired"]]
    s = scoring.score(base_features(rugcheck_danger_names=["Creator history of rugged tokens"]))
    assert "rugcheck_danger_risks" in [r["id"] for r in s["fired"]]


def test_pool_pump_rule():
    from scanner import scoring
    base = {"mint": "m", "age_minutes": 53.0, "migrated_minutes_ago": 52.9, "market_cap_usd": 2.8e9, "liquidity_usd": 4.5e6,
            "holder_count": 2957, "top10_pct": 0.5}
    sc = scoring.score(base)
    fired = {r["id"]: r for r in sc["fired"]}
    assert "pool_pump" in fired and sc["verdict"] == "AVOID" and sc["risk_score"] >= 70
    # bonded by a crowd later: not the rule
    assert "pool_pump" not in {r["id"] for r in scoring.score(dict(base, migrated_minutes_ago=40.0))["fired"]}
    # self-bond that stayed at migration size: not the rule either
    assert "pool_pump" not in {r["id"] for r in scoring.score(dict(base, market_cap_usd=60e3))["fired"]}
    # still on the curve: rule does not apply
    assert "pool_pump" in {r["id"] for r in scoring.score(dict(base, migrated_minutes_ago=None))["skipped"]}
