"""Fit a logistic regression on your own labeled scans and save it as JSON so
pumpscan.py can apply it without sklearn at scan time.

Usage:
  python train.py                 # trains both stages if enough labels exist
  python train.py --min-rows 150  # require more rows before trusting a model

Three models are trained because the question differs by stage:
  probe   : cheap curve snapshot of every launch the watcher saw -> graduated within a day?
  pregrad : full scan on the curve   -> did it graduate (or more)?
  postgrad: full scan after grading  -> was it still alive at label time?

Needs: pip install scikit-learn numpy
"""

import argparse
import json
import os

from scanner import dataset

NUMERIC = [
    "age_minutes", "curve_progress_pct", "virtual_sol_reserves_sol", "sol_in_curve",
    "dev_holding_pct", "dev_initial_buy_pct", "dev_sold_pct", "creator_token_count",
    "creator_graduated_count", "creator_wallet_age_days", "bundled_pct", "bundle_wallets",
    "sniper_pct", "sniper_wallets", "early_still_held_pct", "trades_per_sol",
    "holder_count", "top1_pct", "top10_pct", "top20_pct", "insider_pct", "lp_locked_pct",
    "liquidity_usd", "market_cap_usd", "liq_to_mcap", "vol_m5", "vol_h1", "vol_h24",
    "vol_to_mcap_h24", "buys_h1", "sells_h1", "buy_sell_ratio_h1", "price_change_m5",
    "price_change_h1", "price_change_h24", "txns_h1", "txns_h24", "migrated_minutes_ago",
    "price_vs_graduation", "reply_count", "social_count", "website_domain_age_days",
    "telegram_members", "twitter_account_age_days", "twitter_followers", "boosts_total",
    "same_symbol_pairs", "rugcheck_score_normalised", "rugcheck_danger_count", "sol_usd",
    "top10_circ_pct", "top1_circ_pct", "payer_linked_pct", "funder_linked_pct", "largest_cluster_pct",
    "entity_linked_pct", "direct_buy_share", "creator_signatures",
    "narr_position",
    "early_wallet_grade_max", "early_wallet_graded_n", "early_serial_losers", "early_watched_wallets",
]
BOOLEAN = [
    "mint_authority_revoked", "freeze_authority_revoked", "dev_sold_all", "koth_reached",
    "copycat_flag", "dex_paid", "dex_cto", "twitter_mentions_token", "twitter_is_single_post",
    "metadata_mutable", "website_reachable", "rugcheck_rugged", "is_mayhem_mode", "is_live",
    "is_holder_reward",
    "narr_first", "narr_offplatform",
]
FEATURES = NUMERIC + BOOLEAN
POSITIVE = {"pregrad": {"graduated", "alive"}, "postgrad": {"alive"}}
# After migration these describe the crash rather than predict it (the scan
# that follows the 20-minute window sees the drained pool). Excluded postgrad.
POSTGRAD_EXCLUDE = {"rugcheck_danger_count", "rugcheck_score_normalised", "liquidity_usd", "liq_to_mcap",
                    "price_change_m5", "price_change_h1", "price_change_h24", "migrated_minutes_ago",
                    "price_vs_graduation", "vol_to_mcap_h24", "txns_h1", "vol_h1", "vol_m5"}


def build(stage, data_dir):
    """One row per labeled mint: the earliest scan, matching the moment the
    autolabeler judges from. Re-scans of the same mint are not duplicated."""
    import numpy as np
    labels = dataset.latest_labels(data_dir)
    first = {}
    for scan in dataset.iter_jsonl("scans.jsonl", data_dir):
        m = scan["mint"]
        if m not in labels:
            continue
        grad = bool(scan["features"].get("bonding_complete"))
        if (stage == "pregrad") == grad:
            continue  # pick the earliest scan of the right stage for this mint
        if m not in first or scan["scanned_at"] < first[m]["scanned_at"]:
            first[m] = scan
    rows, ys = [], []
    for scan in first.values():
        lab = labels[scan["mint"]]
        f = scan["features"]
        grad = bool(f.get("bonding_complete"))
        if (stage == "pregrad") == grad:
            continue
        x = []
        for k in NUMERIC:
            v = f.get(k)
            if stage == "postgrad" and k in POSTGRAD_EXCLUDE:
                v = None
            x.append(float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else np.nan)
        for k in BOOLEAN:
            v = f.get(k)
            x.append(np.nan if v is None else float(bool(v)))
        rows.append(x)
        ys.append(1.0 if lab["outcome"] in POSITIVE[stage] else 0.0)
    return np.array(rows, dtype=float), np.array(ys, dtype=float)


PROBE_FEATURES = ["t_minutes", "sol_in_curve", "progress_pct", "dev_buy_sol", "log_sol"]


def build_probes(data_dir):
    """Rows from the watcher's cheap curve snapshots: one row per probe of a
    labeled launch that had not graduated yet at probe time. Label = graduated
    within a day. This is the base-rate-faithful dataset (every launch, not
    just the ones that earned a full scan)."""
    import array
    import math
    import numpy as np
    # Streamed into flat buffers: the file is over a million rows and this runs
    # inside the watcher's process on a small box.
    labels = dataset.probe_outcomes(data_dir)
    rows, ys, groups, ids = array.array("d"), array.array("d"), array.array("q"), {}
    nan = float("nan")
    for pr in dataset.iter_jsonl("probes.jsonl", data_dir):
        lab = labels.get(pr["mint"])
        if not lab or not pr.get("exists") or pr.get("complete"):
            continue
        sol = pr.get("sol_in_curve")
        if sol is None:  # non-SOL quote, no comparable number
            continue
        dev = pr.get("dev_buy_sol")
        rows.extend((float(pr["t_minutes"]), float(sol), float(pr.get("progress_pct") or 0.0),
                     float(dev) if dev is not None else nan, math.log1p(float(sol))))
        ys.append(1.0 if lab == "graduated" else 0.0)
        groups.append(ids.setdefault(pr["mint"], len(ids)))     # one group per launch, as an integer
    X = np.frombuffer(rows, dtype=float).reshape(-1, len(PROBE_FEATURES)).copy() if len(rows) else np.zeros((0, len(PROBE_FEATURES)))
    return X, np.array(ys, dtype=float), np.array(groups, dtype=np.int64)


def fit(stage, data_dir, min_rows):
    if stage == "probe":
        X, y, groups = build_probes(data_dir)
        return _fit_logit(X, y, PROBE_FEATURES, stage, data_dir, min_rows, groups)
    X, y = build(stage, data_dir)
    return _fit_logit(X, y, FEATURES, stage, data_dir, min_rows, None)


def _fit_logit(X, y, feature_names, stage, data_dir, min_rows, groups):
    import numpy as np
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import GroupKFold, cross_val_score

    n = len(y)
    pos = int(y.sum())
    print("%s: %d labeled rows, %d positive" % (stage, n, pos))
    if n < min_rows or pos < 10 or pos > n - 10:
        print("  not enough data yet (need %d rows with at least 10 of each class)" % min_rows)
        return None

    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # all-NaN columns -> 0 below
        medians = np.nanmedian(X, axis=0)
    medians = np.where(np.isnan(medians), 0.0, medians)
    Xi = np.where(np.isnan(X), medians, X)
    mean = Xi.mean(axis=0)
    std = Xi.std(axis=0)
    std = np.where(std == 0, 1.0, std)
    Xs = (Xi - mean) / std

    clf = LogisticRegression(C=0.5, class_weight="balanced", max_iter=2000)
    folds = min(5, pos, n - pos)
    if folds >= 2:
        if groups is not None and len(groups):
            cv = GroupKFold(n_splits=min(folds, len(np.unique(groups))))
            auc = cross_val_score(clf, Xs, y, cv=cv, groups=groups, scoring="roc_auc")
        else:
            auc = cross_val_score(clf, Xs, y, cv=folds, scoring="roc_auc")
        print("  cross-validated AUC: %.3f (+/- %.3f)" % (auc.mean(), auc.std()))
    clf.fit(Xs, y)

    # Balanced class weights give a good ranking but inflate every probability
    # by roughly 1/base_rate. Re-fit the intercept (Platt-style, slope and
    # intercept on the decision function via unweighted logistic regression)
    # so the output is a real probability: "20%" means one in five bonds.
    z = clf.decision_function(Xs).reshape(-1, 1)
    cal = LogisticRegression(C=1e6, max_iter=1000)
    cal.fit(z, y)
    cal_a, cal_b = float(cal.coef_[0][0]), float(cal.intercept_[0])

    coef = clf.coef_[0]
    order = np.argsort(-np.abs(coef))
    print("  strongest features:")
    for i in order[:12]:
        print("    %-28s %+.3f" % (feature_names[i], coef[i]))

    model = {
        "stage": stage,
        "features": feature_names,
        "median": medians.tolist(),
        "mean": mean.tolist(),
        "std": std.tolist(),
        "coef": coef.tolist(),
        "intercept": float(clf.intercept_[0]),
        "calibration": [cal_a, cal_b],
        "rows": n,
        "positives": pos,
    }
    out = os.path.join(data_dir, "model_%s.json" % stage)
    with open(out + ".tmp", "w") as fh:
        json.dump(model, fh, indent=1)
    os.replace(out + ".tmp", out)   # the watcher refits in a worker while its main loop may be reading the file
    print("  saved %s" % out)
    return model


def predict(model, features):
    """Apply a saved model to a feature dict. Pure python, no sklearn."""
    import math
    z = model["intercept"]
    for i, k in enumerate(model["features"]):
        v = features.get(k)
        if k in BOOLEAN:
            x = model["median"][i] if v is None else float(bool(v))
        else:
            x = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else model["median"][i]
        z += model["coef"][i] * (x - model["mean"][i]) / model["std"][i]
    cal = model.get("calibration")
    if cal:
        z = cal[0] * z + cal[1]
    z = max(-30.0, min(30.0, z))
    return 1 / (1 + math.exp(-z))


def probe_features_from_scan(f):
    """Map a full scan's features onto the probe model's inputs."""
    import math
    sol = f.get("sol_in_curve")
    return {
        "t_minutes": f.get("age_minutes"),
        "sol_in_curve": sol,
        "progress_pct": f.get("curve_progress_pct"),
        "dev_buy_sol": None,  # SOL size of the dev buy is only known from the create event
        "log_sol": math.log1p(sol) if sol is not None else None,
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=dataset.DEFAULT_DIR)
    ap.add_argument("--min-rows", type=int, default=100)
    args = ap.parse_args()
    for stage in ("probe", "pregrad", "postgrad"):
        fit(stage, args.data_dir, args.min_rows)
