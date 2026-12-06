"""Held-out evaluation of rug-pull detection on freshly migrated pump.fun tokens.

Question: a token has just migrated from the bonding curve to the PumpSwap pool
and is still live (real liquidity, a real market cap). From the signals the
scanner can read at that moment, will it be rug-pulled within 24 hours?

Rug pull (label from scanner/dataset.py, judged a day after the scan):
    liquidity under $2k, or price under 10% of the scan-time price.
Not a rug: still alive (liquidity >= $10k and price >= 50% of scan), faded, or
graduated. Tokens already drained at scan time are excluded, otherwise the
label is partly a description of the present rather than a prediction.

Split: by time, not at random. Everything scanned before --split trains the
model; everything after is the test set. The later period includes a market
shift (the rug rate rose), which is the kind of drift a deployed detector
meets.

Outputs: charts/*.png and evaluation/metrics.json.

    python3 evaluation/evaluate_rugpull.py --data-dir data --split 2026-10-30
"""

import argparse
import datetime
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import train  # noqa: E402  (feature lists and the project's own preprocessing)
from scanner import dataset  # noqa: E402

RUG = {"rugged"}
NOT_RUG = {"alive", "faded", "graduated"}
CONSERVATIVE_EXCLUDE = sorted(train.POSTGRAD_EXCLUDE)   # the "already crashing" descriptors

PALETTE = {"rug": "#b23a48", "ok": "#2f6f73", "grey": "#8a8f98", "ink": "#222", "light": "#e9ecef"}


def _utc(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)


def load(data_dir, min_liquidity, min_mcap, max_migrated_min):
    labels = {}
    for l in dataset.read_jsonl("labels.jsonl", data_dir):
        if (l.get("horizon_days") or 1) == 1:
            labels[l["mint"]] = l
    first = {}
    for s in dataset.read_jsonl("scans.jsonl", data_dir):
        m, f = s["mint"], s["features"]
        if m not in labels or not f.get("bonding_complete"):
            continue
        mig = f.get("migrated_minutes_ago")
        if mig is None or mig > max_migrated_min:
            continue
        if m not in first or s["scanned_at"] < first[m]["scanned_at"]:
            first[m] = s
    rows = []
    dropped = {"not_live_at_scan": 0, "unjudged": 0}
    for m, s in first.items():
        f = s["features"]
        if (f.get("liquidity_usd") or 0) < min_liquidity or (f.get("market_cap_usd") or 0) < min_mcap:
            dropped["not_live_at_scan"] += 1
            continue
        o = labels[m]["outcome"]
        if o in RUG:
            y = 1
        elif o in NOT_RUG:
            y = 0
        else:
            dropped["unjudged"] += 1
            continue
        rows.append({"mint": m, "t": s["scanned_at"], "y": y, "outcome": o, "f": f,
                     "verdict": (s.get("score") or {}).get("verdict") or s.get("verdict"),
                     "risk": (s.get("score") or {}).get("risk_score") or s.get("risk_score")})
    rows.sort(key=lambda r: r["t"])
    return rows, dropped


def matrix(rows, exclude=(), names=None):
    if names is None:
        names = [k for k in train.NUMERIC if k not in exclude] + [k for k in train.BOOLEAN if k not in exclude]
    X = []
    for r in rows:
        f = r["f"]
        x = []
        for k in names:
            v = f.get(k)
            if k in train.BOOLEAN:
                x.append(np.nan if v is None else float(bool(v)))
            else:
                x.append(float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else np.nan)
        X.append(x)
    return np.array(X, dtype=float), names


class Logit:
    """The project's model: median-impute, standardize, L2 logistic regression with
    balanced classes, then a Platt recalibration so probabilities mean what they say."""

    def __init__(self, C=0.5):
        self.C = C

    def fit(self, X, y):
        from sklearn.linear_model import LogisticRegression
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            self.median = np.nanmedian(X, axis=0)
        self.median = np.where(np.isnan(self.median), 0.0, self.median)
        Xi = np.where(np.isnan(X), self.median, X)
        self.mean, self.std = Xi.mean(axis=0), Xi.std(axis=0)
        self.std = np.where(self.std == 0, 1.0, self.std)
        Xs = (Xi - self.mean) / self.std
        self.clf = LogisticRegression(C=self.C, class_weight="balanced", max_iter=5000)
        self.clf.fit(Xs, y)
        z = self.clf.decision_function(Xs).reshape(-1, 1)
        self.cal = LogisticRegression(C=1e6, max_iter=1000).fit(z, y)
        return self

    def _prep(self, X):
        Xi = np.where(np.isnan(X), self.median, X)
        return (Xi - self.mean) / self.std

    def predict_proba(self, X):
        z = self.clf.decision_function(self._prep(X)).reshape(-1, 1)
        return self.cal.predict_proba(z)[:, 1]

    def coef(self):
        return self.clf.coef_[0]


class Boost:
    """A gradient-boosted alternative, to check the linear model is not leaving signal on the table."""

    def fit(self, X, y):
        from sklearn.ensemble import HistGradientBoostingClassifier
        self.clf = HistGradientBoostingClassifier(max_depth=4, learning_rate=0.05, max_iter=300,
                                                  l2_regularization=1.0, random_state=0)
        self.clf.fit(X, y)
        return self

    def predict_proba(self, X):
        return self.clf.predict_proba(X)[:, 1]


def metrics_at(y, p, thr):
    yhat = (p >= thr).astype(int)
    tp = int(((yhat == 1) & (y == 1)).sum()); fp = int(((yhat == 1) & (y == 0)).sum())
    fn = int(((yhat == 0) & (y == 1)).sum()); tn = int(((yhat == 0) & (y == 0)).sum())
    prec = tp / float(tp + fp) if tp + fp else 0.0
    rec = tp / float(tp + fn) if tp + fn else 0.0
    fpr = fp / float(fp + tn) if fp + tn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return {"threshold": float(thr), "precision": prec, "recall": rec, "false_alarm_rate": fpr, "f1": f1,
            "tp": tp, "fp": fp, "fn": fn, "tn": tn, "flagged_share": float(yhat.mean())}


def summary(y, p):
    from sklearn.metrics import roc_auc_score, average_precision_score, brier_score_loss
    return {"roc_auc": float(roc_auc_score(y, p)), "pr_auc": float(average_precision_score(y, p)),
            "brier": float(brier_score_loss(y, p))}


def threshold_for_fpr(y, p, target_fpr):
    """Largest recall whose false-alarm rate on these rows is at most target_fpr."""
    best = 1.0
    for thr in np.unique(p)[::-1]:
        m = metrics_at(y, p, thr)
        if m["false_alarm_rate"] <= target_fpr:
            best = thr
        else:
            break
    return float(best)


# ---------------------------------------------------------------- charts

def chart_confusion(m, path, title):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    cm = np.array([[m["tn"], m["fp"]], [m["fn"], m["tp"]]])
    import textwrap
    fig, ax = plt.subplots(figsize=(6.4, 5.0))
    ax.imshow(cm, cmap="Blues", vmin=0, vmax=cm.max() * 1.3)
    for i in range(2):
        for j in range(2):
            share = cm[i, j] / float(cm[i].sum()) if cm[i].sum() else 0
            ax.text(j, i, "%d\n(%.0f%% of row)" % (cm[i, j], 100 * share), ha="center", va="center", fontsize=12, color=PALETTE["ink"])
    ax.set_xticks([0, 1]); ax.set_xticklabels(["predicted: not rug", "predicted: rug"])
    ax.set_yticks([0, 1]); ax.set_yticklabels(["actual: not rug", "actual: rug"])
    ax.set_title("\n".join(textwrap.wrap(title, 62)), fontsize=10)
    ax.set_xlabel("precision %.0f%%   recall %.0f%%   false-alarm rate %.0f%%" % (100 * m["precision"], 100 * m["recall"], 100 * m["false_alarm_rate"]), fontsize=10)
    for s in ax.spines.values():
        s.set_visible(False)
    fig.tight_layout(); fig.savefig(path, dpi=160); plt.close(fig)


def chart_importance(names, imp, err, path, title, note):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    order = np.argsort(imp)[::-1][:18][::-1]
    fig, ax = plt.subplots(figsize=(8.5, 6.4))
    ax.barh([names[i] for i in order], [imp[i] for i in order], xerr=[err[i] for i in order],
            color=PALETTE["ok"], ecolor=PALETTE["grey"], capsize=2)
    ax.axvline(0, color=PALETTE["grey"], lw=0.8)
    ax.set_xlabel("drop in test ROC-AUC when the signal is shuffled (mean of 10 shuffles)")
    ax.set_title(title, fontsize=11)
    ax.text(0.99, 0.02, note, transform=ax.transAxes, ha="right", va="bottom", fontsize=8, color=PALETTE["grey"])
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    fig.tight_layout(); fig.savefig(path, dpi=160); plt.close(fig)


def chart_coefficients(names, coef, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    order = np.argsort(np.abs(coef))[::-1][:18][::-1]
    fig, ax = plt.subplots(figsize=(8.5, 6.4))
    ax.barh([names[i] for i in order], [coef[i] for i in order],
            color=[PALETTE["rug"] if coef[i] > 0 else PALETTE["ok"] for i in order])
    ax.axvline(0, color=PALETTE["grey"], lw=0.8)
    ax.set_xlabel("standardized logistic coefficient (red pushes toward 'rug', teal toward 'not rug')")
    ax.set_title("Direction of the signals: logistic regression coefficients (training set)", fontsize=11)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    fig.tight_layout(); fig.savefig(path, dpi=160); plt.close(fig)


def chart_curves(y, probs, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from sklearn.metrics import roc_curve, precision_recall_curve
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.2))
    colors = [PALETTE["ok"], PALETTE["rug"], PALETTE["grey"]]
    for (name, p), c in zip(probs.items(), colors):
        fpr, tpr, _ = roc_curve(y, p)
        axes[0].plot(fpr, tpr, color=c, label=name)
        prec, rec, _ = precision_recall_curve(y, p)
        axes[1].plot(rec, prec, color=c, label=name)
    axes[0].plot([0, 1], [0, 1], ls="--", color=PALETTE["light"])
    axes[0].set_xlabel("false-alarm rate (legit tokens flagged)"); axes[0].set_ylabel("recall (rugs caught)"); axes[0].set_title("ROC, test set")
    axes[1].axhline(y.mean(), ls="--", color=PALETTE["light"]); axes[1].text(0.01, y.mean() + 0.01, "base rate %.0f%%" % (100 * y.mean()), fontsize=8, color=PALETTE["grey"])
    axes[1].set_xlabel("recall"); axes[1].set_ylabel("precision"); axes[1].set_title("Precision-recall, test set")
    for ax in axes:
        ax.legend(frameon=False, fontsize=9)
        for s in ("top", "right"):
            ax.spines[s].set_visible(False)
    fig.tight_layout(); fig.savefig(path, dpi=160); plt.close(fig)


def chart_calibration(y, p, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    bins = np.linspace(0, 1, 11)
    idx = np.digitize(p, bins) - 1
    xs, ys, ns = [], [], []
    for b in range(10):
        sel = idx == b
        if sel.sum() >= 10:
            xs.append(p[sel].mean()); ys.append(y[sel].mean()); ns.append(int(sel.sum()))
    fig, ax = plt.subplots(figsize=(5.2, 4.4))
    ax.plot([0, 1], [0, 1], ls="--", color=PALETTE["light"])
    ax.scatter(xs, ys, s=[20 + n / 2.0 for n in ns], color=PALETTE["ok"])
    for x, yv, n in zip(xs, ys, ns):
        ax.annotate(str(n), (x, yv), textcoords="offset points", xytext=(6, -3), fontsize=7, color=PALETTE["grey"])
    ax.set_xlabel("predicted probability of a rug"); ax.set_ylabel("observed rug rate"); ax.set_title("Calibration on the test set (dot size = tokens in bin)", fontsize=10)
    ax.set_xlim(0, 1); ax.set_ylim(0, 1)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    fig.tight_layout(); fig.savefig(path, dpi=160); plt.close(fig)


def chart_rate_over_time(rows, split_ts, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import collections
    byday = collections.defaultdict(lambda: [0, 0])
    for r in rows:
        d = _utc(r["t"]).date()
        byday[d][0] += 1; byday[d][1] += r["y"]
    days = sorted(byday)
    fig, ax = plt.subplots(figsize=(9, 4.2))
    ax.bar(days, [byday[d][0] for d in days], color=PALETTE["light"], label="tokens scanned (live at migration)")
    ax2 = ax.twinx()
    rate = {d: 100.0 * byday[d][1] / byday[d][0] for d in days}
    solid = [d for d in days if byday[d][0] >= 15]
    thin = [d for d in days if byday[d][0] < 15]
    # the line only joins consecutive calendar days with enough tokens; gaps stay gaps
    runs, run = [], []
    for d in solid:
        if run and (d - run[-1]).days != 1:
            runs.append(run); run = []
        run.append(d)
    if run:
        runs.append(run)
    for i, r in enumerate(runs):
        ax2.plot(r, [rate[d] for d in r], color=PALETTE["rug"], marker="o", ms=3, clip_on=False,
                 label="rugged within 24h, % (days with 15+ tokens)" if i == 0 else None)
    if thin:
        ax2.scatter(thin, [rate[d] for d in thin], facecolors="none", edgecolors=PALETTE["rug"], s=16, clip_on=False, zorder=5,
                    label="days with under 15 tokens (0% or 100% = one or two tokens)")
    ax2.set_ylim(-5, 105); ax2.set_yticks([0, 25, 50, 75, 100]); ax2.set_ylabel("rug rate, %")
    ax.axvline(_utc(split_ts).date(), color=PALETTE["grey"], ls=":")
    ax.text(_utc(split_ts).date(), ax.get_ylim()[1] * 0.03, " test period starts", fontsize=8, color=PALETTE["grey"], va="bottom", rotation=90)
    ax.set_ylim(0, max(byday[d][0] for d in days) * 1.18)
    ax.set_ylabel("tokens"); ax.set_title("Tokens evaluated per day and the share rug-pulled within 24 hours", fontsize=10)
    fig.autofmt_xdate()
    for s in ("top",):
        ax.spines[s].set_visible(False); ax2.spines[s].set_visible(False)
    h1, l1 = ax.get_legend_handles_labels(); h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, frameon=False, fontsize=8, loc="upper center", bbox_to_anchor=(0.5, -0.32), ncol=3)
    fig.tight_layout(); fig.savefig(path, dpi=160, bbox_inches="tight"); plt.close(fig)


# ---------------------------------------------------------------- main

class Args:
    def __init__(self, **kw):
        self.data_dir = kw.get("data_dir", "data"); self.split = kw.get("split", "auto")
        self.min_liquidity = kw.get("min_liquidity", 5000.0); self.min_mcap = kw.get("min_mcap", 10000.0)
        self.max_migrated_min = kw.get("max_migrated_min", 60.0); self.target_fpr = kw.get("target_fpr", 0.10)
        self.charts = kw.get("charts"); self.out = kw.get("out"); self.quiet = kw.get("quiet", False)


def one_line(results, label="held-out rug detection"):
    """The weekly Telegram line: how the detector did on the most recent tokens."""
    d = results["dataset"]
    m = results["models"]["logistic_all_signals"]
    k = [k for k in m if k.startswith("at_train_fpr_")][0]
    a = m[k]
    return "%s: %d test tokens (%s on), rug rate %.0f%%, AUC %.2f; at the training threshold precision %.0f%% recall %.0f%% false alarms %.0f%% (budget %s%%)" % (
        label, d["test_tokens"], d["split"], 100 * d["test_rug_rate"], m["roc_auc"], 100 * a["precision"], 100 * a["recall"],
        100 * a["false_alarm_rate"], k.split("_")[-1])


def run(a):
    """Run the evaluation; returns the results dict (None if there is not enough data)."""
    if a.split == "auto":
        a.split = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=7)).strftime("%Y-%m-%d")
    if a.charts:
        os.makedirs(a.charts, exist_ok=True)
    split_ts = datetime.datetime.strptime(a.split, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc).timestamp()

    rows, dropped = load(a.data_dir, a.min_liquidity, a.min_mcap, a.max_migrated_min)
    train_rows = [r for r in rows if r["t"] < split_ts]
    test_rows = [r for r in rows if r["t"] >= split_ts]
    if len(test_rows) < 50 or len(train_rows) < 200:
        if not a.quiet:
            print("not enough rows: train %d test %d" % (len(train_rows), len(test_rows)))
        return None
    y_tr = np.array([r["y"] for r in train_rows]); y_te = np.array([r["y"] for r in test_rows])
    if not a.quiet:
        print("tokens: %d live at migration (%d dropped as already drained, %d unjudged); train %d (rug %.1f%%), test %d (rug %.1f%%)" % (
            len(rows), dropped["not_live_at_scan"], dropped["unjudged"], len(train_rows), 100 * y_tr.mean(), len(test_rows), 100 * y_te.mean()))

    results = {"dataset": {
        "period": [_utc(rows[0]["t"]).strftime("%Y-%m-%d"), _utc(rows[-1]["t"]).strftime("%Y-%m-%d")],
        "split": a.split, "tokens_live_at_migration": len(rows), "dropped_already_drained": dropped["not_live_at_scan"],
        "dropped_unjudged": dropped["unjudged"], "train_tokens": len(train_rows), "test_tokens": len(test_rows),
        "train_rug_rate": float(y_tr.mean()), "test_rug_rate": float(y_te.mean()),
        "label": "rugged = liquidity under $2k or price under 10% of scan price within 24h; not rug = alive, faded or graduated",
        "population": "first scan within %d min of migration with liquidity >= $%d and market cap >= $%d" % (a.max_migrated_min, a.min_liquidity, a.min_mcap),
    }, "models": {}}

    probs = {}
    # 1. the project's logistic model, all features (signals never observed in training are dropped)
    X_all, names_all = matrix(train_rows)
    usable = [n for n, col in zip(names_all, X_all.T) if np.isfinite(col).sum() >= 20 and len(np.unique(col[np.isfinite(col)])) > 1]
    results["dataset"]["signals_available"] = len(usable)
    results["dataset"]["signals_never_observed"] = sorted(set(names_all) - set(usable))
    X_tr, names = matrix(train_rows, names=usable); X_te, _ = matrix(test_rows, names=usable)
    lg = Logit().fit(X_tr, y_tr)
    p_tr, p_te = lg.predict_proba(X_tr), lg.predict_proba(X_te)
    thr_fpr = threshold_for_fpr(y_tr, p_tr, a.target_fpr)
    results["models"]["logistic_all_signals"] = {**summary(y_te, p_te), "at_0.5": metrics_at(y_te, p_te, 0.5),
                                                 "at_train_fpr_%d" % int(100 * a.target_fpr): metrics_at(y_te, p_te, thr_fpr),
                                                 "n_features": len(names)}
    probs["logistic, all signals"] = p_te

    # 2. the same model without the "already crashing" descriptors (price moves, volume, liquidity at scan)
    names_c = [n for n in usable if n not in CONSERVATIVE_EXCLUDE]
    X_tr_c, _ = matrix(train_rows, names=names_c); X_te_c, _ = matrix(test_rows, names=names_c)
    lg_c = Logit().fit(X_tr_c, y_tr)
    p_te_c = lg_c.predict_proba(X_te_c); p_tr_c = lg_c.predict_proba(X_tr_c)
    thr_c = threshold_for_fpr(y_tr, p_tr_c, a.target_fpr)
    results["models"]["logistic_structural_only"] = {**summary(y_te, p_te_c), "at_0.5": metrics_at(y_te, p_te_c, 0.5),
                                                     "at_train_fpr_%d" % int(100 * a.target_fpr): metrics_at(y_te, p_te_c, thr_c),
                                                     "n_features": len(names_c), "excluded": CONSERVATIVE_EXCLUDE}
    probs["logistic, structural signals only"] = p_te_c

    # 3. gradient boosting, all features
    gb = Boost().fit(X_tr, y_tr)
    p_te_g = gb.predict_proba(X_te); p_tr_g = gb.predict_proba(X_tr)
    thr_g = threshold_for_fpr(y_tr, p_tr_g, a.target_fpr)
    results["models"]["gradient_boosting_all_signals"] = {**summary(y_te, p_te_g), "at_0.5": metrics_at(y_te, p_te_g, 0.5),
                                                          "at_train_fpr_%d" % int(100 * a.target_fpr): metrics_at(y_te, p_te_g, thr_g)}
    probs["gradient boosting, all signals"] = p_te_g

    # 4. the hand-written rules: AVOID verdict as the flag, and risk score as a ranking
    verdict_flag = np.array([1 if (r["verdict"] == "AVOID") else 0 for r in test_rows])
    risk = np.array([float(r["risk"] or 0) / 100.0 for r in test_rows])
    rule = metrics_at(y_te, verdict_flag, 0.5)
    rule_auc = summary(y_te, risk) if len(set(risk)) > 1 else {}
    results["models"]["rule_based_AVOID"] = {"flag": "verdict == AVOID (risk score >= 70 or a hard floor)", **rule, **{"risk_score_" + k: v for k, v in rule_auc.items()}}
    results["models"]["always_flag"] = metrics_at(y_te, np.ones(len(y_te)), 0.5)

    # importance: permutation on the test set, logistic all-signals (shuffle one signal, measure the AUC drop)
    from sklearn.metrics import roc_auc_score
    rng = np.random.default_rng(0)
    base_auc = roc_auc_score(y_te, p_te)
    imp_mean, imp_sd = np.zeros(len(names)), np.zeros(len(names))
    for j in range(len(names)):
        drops = []
        for _ in range(10):
            Xp = X_te.copy()
            Xp[:, j] = rng.permutation(Xp[:, j])
            drops.append(base_auc - roc_auc_score(y_te, lg.predict_proba(Xp)))
        imp_mean[j], imp_sd[j] = np.mean(drops), np.std(drops)
    imp_order = np.argsort(imp_mean)[::-1]
    results["signal_importance_permutation_test_auc_drop"] = [
        {"signal": names[i], "auc_drop": float(imp_mean[i]), "sd": float(imp_sd[i])} for i in imp_order[:25]]
    coef = lg.coef()
    results["logistic_coefficients_standardized"] = sorted(
        [{"signal": n, "coef": float(c)} for n, c in zip(names, coef)], key=lambda d: -abs(d["coef"]))[:25]

    # univariate view of the strongest signals: rug rate by quartile on the test set
    uni = {}
    for d in results["signal_importance_permutation_test_auc_drop"][:8]:
        k = d["signal"]; col = names.index(k)
        v = X_te[:, col]; ok = ~np.isnan(v)
        if ok.sum() < 40 or len(np.unique(v[ok])) < 3:
            continue
        qs = np.nanquantile(v[ok], [0.25, 0.5, 0.75])
        buckets = np.digitize(v[ok], qs)
        uni[k] = [{"quartile": q + 1, "n": int((buckets == q).sum()), "rug_rate": float(y_te[ok][buckets == q].mean())} for q in range(4) if (buckets == q).sum()]
    results["rug_rate_by_quartile_test"] = uni

    if not a.charts:
        if a.out:
            with open(a.out, "w") as fh:
                json.dump(results, fh, indent=1)
        return results
    # charts
    m_main = results["models"]["logistic_all_signals"]["at_train_fpr_%d" % int(100 * a.target_fpr)]
    chart_confusion(m_main, os.path.join(a.charts, "confusion_matrix.png"),
                    "Logistic model, test set (%d tokens), threshold set for a %d%% false-alarm budget on training data" % (len(test_rows), int(100 * a.target_fpr)))
    chart_confusion(results["models"]["logistic_all_signals"]["at_0.5"], os.path.join(a.charts, "confusion_matrix_p50.png"),
                    "Logistic model, test set (%d tokens), flag when p(rug) >= 0.5" % len(test_rows))
    chart_confusion(rule, os.path.join(a.charts, "confusion_matrix_rules.png"),
                    "Hand-written rules (AVOID verdict), same %d test tokens" % len(test_rows))
    chart_importance(names, imp_mean, imp_sd, os.path.join(a.charts, "signal_importance.png"),
                     "Which signals the detector relies on (permutation importance, held-out test set)",
                     "a bar near zero means the model does as well without that signal")
    chart_coefficients(names, coef, os.path.join(a.charts, "signal_direction.png"))
    chart_curves(y_te, probs, os.path.join(a.charts, "roc_pr_curves.png"))
    chart_calibration(y_te, p_te, os.path.join(a.charts, "calibration.png"))
    chart_rate_over_time(rows, split_ts, os.path.join(a.charts, "rug_rate_over_time.png"))

    if a.out:
        with open(a.out, "w") as fh:
            json.dump(results, fh, indent=1)
    if not a.quiet:
        print(json.dumps({k: v for k, v in results["models"].items()}, indent=1))
        print("top signals:", [d["signal"] for d in results["signal_importance_permutation_test_auc_drop"][:10]])
        print("wrote", a.out, "and charts to", a.charts)
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=os.environ.get("PUMPSCAN_DATA_DIR", "data"))
    ap.add_argument("--split", default="auto", help="UTC date; scans from this date on are the test set ('auto' = the last 7 days)")
    ap.add_argument("--min-liquidity", type=float, default=5000.0, help="USD liquidity at scan time to count as live")
    ap.add_argument("--min-mcap", type=float, default=10000.0)
    ap.add_argument("--max-migrated-min", type=float, default=60.0, help="use the first scan within this many minutes of migration")
    ap.add_argument("--target-fpr", type=float, default=0.10, help="operating point: false-alarm rate budget, chosen on the training set")
    ap.add_argument("--charts", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "charts"))
    ap.add_argument("--no-charts", action="store_true")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "metrics.json"))
    ns = ap.parse_args()
    a = Args(data_dir=ns.data_dir, split=ns.split, min_liquidity=ns.min_liquidity, min_mcap=ns.min_mcap,
             max_migrated_min=ns.max_migrated_min, target_fpr=ns.target_fpr, charts=None if ns.no_charts else ns.charts, out=ns.out)
    res = run(a)
    if res:
        print(one_line(res))


if __name__ == "__main__":
    main()
