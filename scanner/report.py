"""Plain-text report for a scan result."""


def _fmt_money(v):
    if v is None:
        return "n/a"
    if v >= 1e9:
        return "$%.2fB" % (v / 1e9)
    if v >= 1e6:
        return "$%.2fM" % (v / 1e6)
    if v >= 1e3:
        return "$%.1fk" % (v / 1e3)
    return "$%.2f" % v


def _fmt_pct(v):
    return "n/a" if v is None else "%.1f%%" % v


def _fmt_age(minutes):
    if minutes is None:
        return "n/a"
    if minutes < 60:
        return "%.0f min" % minutes
    if minutes < 1440:
        return "%.1f h" % (minutes / 60)
    return "%.1f d" % (minutes / 1440)


def render(result):
    f = result["features"]
    s = result["score"]
    lines = []
    add = lines.append

    add("%s (%s)" % (f.get("name") or "?", f.get("symbol") or "?"))
    add("mint: %s" % f.get("mint"))
    stage = "graduated to %s" % (f.get("pool_type") or "AMM") if f.get("bonding_complete") else "on bonding curve (%s filled)" % _fmt_pct(f.get("curve_progress_pct"))
    add("age: %s | stage: %s | holders: %s" % (_fmt_age(f.get("age_minutes")), stage, f.get("holder_count") if f.get("holder_count") is not None else "n/a"))
    add("mcap: %s | liquidity: %s | vol 24h: %s | price 1h: %s" % (
        _fmt_money(f.get("market_cap_usd")), _fmt_money(f.get("liquidity_usd")),
        _fmt_money(f.get("vol_h24")), _fmt_pct(f.get("price_change_h1"))))
    add("")
    add("VERDICT: %s  (risk score %s/100, %d%% of signals checked)" % (s["verdict"], s["risk_score"], int(s["coverage"] * 100)))
    add(s["verdict_text"])
    add("Heuristic chance it %s: %.1f%% (base rate %.1f%%)" % (
        s["outcome_label"], s["outcome_probability"] * 100, s["outcome_prior"] * 100))
    if result.get("model_probability") is not None:
        add("Trained-model chance of the same outcome: %.1f%%" % (result["model_probability"] * 100))
    if result.get("probe_model_probability") is not None:
        add("Probe-model chance of graduating (from curve state alone): %.1f%%" % (result["probe_model_probability"] * 100))
    add("")

    add("RED FLAGS")
    if not s["fired"] or all(r["points"] <= 0 for r in s["fired"]):
        add("  none fired")
    for r in s["fired"]:
        if r["points"] > 0:
            add("  +%d %s: %s" % (r["points"], r["id"], r["why"]))
            if r["evidence"]:
                add("      %s" % r["evidence"])
    add("")

    add("GREEN FLAGS")
    greens = [r for r in s["fired"] if r["points"] < 0]
    if not greens:
        add("  none")
    for r in greens:
        add("  %d %s: %s" % (r["points"], r["id"], r["why"]))
        if r["evidence"]:
            add("      %s" % r["evidence"])
    add("")
    neutral = [r for r in s["fired"] if r["points"] == 0]
    if neutral:
        add("NOTES")
        for r in neutral:
            add("  %s: %s" % (r["id"], r["why"]))
            if r["evidence"]:
                add("      %s" % r["evidence"])
        add("")

    add("KEY NUMBERS")
    rows = [
        ("dev holding", _fmt_pct(f.get("dev_holding_pct"))),
        ("dev initial buy", _fmt_pct(f.get("dev_initial_buy_pct"))),
        ("dev sold all", f.get("dev_sold_all")),
        ("creator prior tokens", f.get("creator_token_count")),
        ("bundled supply", _fmt_pct(f.get("bundled_pct"))),
        ("sniped supply", _fmt_pct(f.get("sniper_pct"))),
        ("top 1 / top 10 (non-pool)", "%s / %s" % (_fmt_pct(f.get("top1_pct")), _fmt_pct(f.get("top10_pct")))),
        ("insider networks", _fmt_pct(f.get("insider_pct"))),
        ("lp locked", _fmt_pct(f.get("lp_locked_pct"))),
        ("buys/sells 1h", "%s/%s" % (f.get("buys_h1"), f.get("sells_h1"))),
        ("vol/mcap 24h", None if f.get("vol_to_mcap_h24") is None else "%.2fx" % f["vol_to_mcap_h24"]),
        ("socials", "x=%s tg=%s web=%s" % (bool(f.get("twitter")), bool(f.get("telegram")), bool(f.get("website")))),
        ("replies", f.get("reply_count")),
        ("rugcheck score (norm)", f.get("rugcheck_score_normalised")),
        ("rugcheck risks", ", ".join(f.get("rugcheck_risks") or []) or "none"),
    ]
    for k, v in rows:
        add("  %-26s %s" % (k, "n/a" if v is None else v))
    add("")

    if s["skipped"]:
        add("NOT CHECKED (no data): " + ", ".join(sorted(set(r["id"] for r in s["skipped"]))))
    srcs = result.get("sources", {})
    ok = [k for k, v in srcs.items() if v == "ok"]
    bad = ["%s (%s)" % (k, v) for k, v in srcs.items() if v != "ok"]
    add("sources ok: " + (", ".join(ok) or "none"))
    if bad:
        add("sources failed: " + ", ".join(bad))
    add("")
    add("This is a risk screen, not financial advice. Most pump.fun tokens go to zero regardless of score.")
    return "\n".join(lines)
