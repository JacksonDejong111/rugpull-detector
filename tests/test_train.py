"""Synthetic end-to-end test of the logging -> labeling -> training -> predict loop."""

import json
import random

import pytest

from scanner import dataset
from tests.test_scoring import base_features

sklearn = pytest.importorskip("sklearn")


def test_train_and_predict_roundtrip(tmp_path):
    import train
    d = str(tmp_path)
    rng = random.Random(1)
    for i in range(160):
        good = rng.random() < 0.35
        f = base_features(
            mint="m%d" % i,
            bundled_pct=rng.uniform(0, 5) if good else rng.uniform(10, 60),
            dev_holding_pct=rng.uniform(0, 3) if good else rng.uniform(5, 30),
            holder_count=int(rng.uniform(150, 900)) if good else int(rng.uniform(5, 120)),
            early_still_held_pct=rng.uniform(60, 100) if good else rng.uniform(0, 50),
        )
        result = {"features": f, "score": {"risk_score": 10, "verdict": "x", "outcome_probability": 0.1}}
        dataset.log_scan(result, d)
        dataset.add_label("m%d" % i, "graduated" if good else "dead", "", d)
    model = train.fit("pregrad", d, min_rows=100)
    assert model is not None and model["rows"] == 160
    saved = json.load(open(tmp_path / "model_pregrad.json"))
    p_good = train.predict(saved, base_features(bundled_pct=1, dev_holding_pct=1, holder_count=600, early_still_held_pct=90))
    p_bad = train.predict(saved, base_features(bundled_pct=45, dev_holding_pct=20, holder_count=20, early_still_held_pct=5))
    assert p_good > p_bad
    assert 0 <= p_bad < 0.5 < p_good <= 1


def test_autolabel_judge_rules():
    scan = {"features": {"bonding_complete": False, "price_usd": 0.001}}
    assert dataset.judge_outcome(scan, {"bonding_complete": True, "liquidity_usd": 50000, "price_usd": 0.002}) == "graduated"
    assert dataset.judge_outcome(scan, {"bonding_complete": True, "liquidity_usd": 100, "price_usd": 0.002}) == "rugged"
    assert dataset.judge_outcome(scan, {"bonding_complete": False, "txns_h24": 0, "curve_progress_pct": 40}) == "dead"
    assert dataset.judge_outcome(scan, {"bonding_complete": False, "txns_h24": 30, "curve_progress_pct": 40}) is None
    done = {"features": {"bonding_complete": True, "price_usd": 0.001}}
    assert dataset.judge_outcome(done, {"bonding_complete": True, "liquidity_usd": 50000, "price_usd": 0.0009}) == "alive"


def test_autolabel_returns_none_without_data():
    scan = {"features": {"bonding_complete": False, "price_usd": 0.001}}
    assert dataset.judge_outcome(scan, {"bonding_complete": None}) is None
    assert dataset.judge_outcome(scan, {"bonding_complete": False, "txns_h24": 8, "curve_progress_pct": None}) is None
    done = {"features": {"bonding_complete": True, "price_usd": 0.001}}
    assert dataset.judge_outcome(done, {"bonding_complete": True, "liquidity_usd": 50000, "price_usd": 0.0003}) == "faded"


def test_probe_model_roundtrip(tmp_path):
    import train
    d = str(tmp_path)
    rng = random.Random(7)
    for i in range(300):
        m = "p%d" % i
        good = rng.random() < 0.2
        for t in (2, 10, 30):
            sol = (rng.uniform(5, 40) if good else rng.uniform(0.1, 4)) * (t / 10.0)
            dataset.log_probe({"mint": m, "created_at": 1_000_000, "t_minutes": t, "exists": True,
                               "sol_in_curve": sol, "progress_pct": min(99, sol), "complete": False,
                               "dev_buy_sol": rng.uniform(0, 2)}, d)
        dataset.add_probe_label(m, "graduated" if good else "not_graduated", d)
    model = train.fit("probe", d, min_rows=100)
    assert model is not None and model["stage"] == "probe"
    p_hi = train.predict(model, {"t_minutes": 10, "sol_in_curve": 30.0, "progress_pct": 30, "dev_buy_sol": 0.5, "log_sol": 3.43})
    p_lo = train.predict(model, {"t_minutes": 10, "sol_in_curve": 0.5, "progress_pct": 0.5, "dev_buy_sol": 0.5, "log_sol": 0.41})
    assert p_hi > 0.5 > p_lo
