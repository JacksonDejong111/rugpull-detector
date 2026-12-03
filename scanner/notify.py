"""Telegram notifications through the Bot API (free, no library needed).

Setup:
  1. In Telegram, message @BotFather, send /newbot, copy the token.
  2. Send your new bot any message, then open
     https://api.telegram.org/bot<TOKEN>/getUpdates and copy "chat":{"id":...}.
  3. export TELEGRAM_BOT_TOKEN=... and TELEGRAM_CHAT_ID=...
"""

import os
import time

import requests


class Telegram:
    def __init__(self, token=None, chat_id=None):
        self.token = token or os.environ.get("TELEGRAM_BOT_TOKEN")
        self.chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID")
        self.enabled = bool(self.token and self.chat_id)
        self._last_error = 0.0

    def send(self, text):
        if not self.enabled:
            return False
        try:
            r = requests.post("https://api.telegram.org/bot%s/sendMessage" % self.token,
                              json={"chat_id": self.chat_id, "text": text[:4000], "disable_web_page_preview": True},
                              timeout=10)
            return r.status_code == 200
        except Exception:
            self._last_error = time.time()
            return False


KEY_SIGNALS = ("bundled", "sniped", "early_buyers_exiting", "dev_holding_high", "dev_sold_all",
               "serial_deployer", "top10_concentrated", "insiders", "lp_unlocked")


def scan_message(result, reason=""):
    f = result["features"]
    s = result["score"]
    mint = f.get("mint")
    reds = [r for r in s["fired"] if r["points"] > 0][:4]
    greens = [r for r in s["fired"] if r["points"] < 0][:3]
    lines = [
        "%s (%s) - %s, risk %s" % (f.get("name") or "?", f.get("symbol") or "?", s["verdict"], s["risk_score"]),
        "p(%s) %.1f%%" % (s["outcome_label"], s["outcome_probability"] * 100),
    ]
    if result.get("model_probability") is not None:
        lines.append("trained model: %.1f%%" % (result["model_probability"] * 100))
    if result.get("probe_model_probability") is not None:
        lines.append("probe model: %.1f%%" % (result["probe_model_probability"] * 100))
    mc = f.get("market_cap_usd")
    lines.append("mcap $%s | holders %s | curve %s%% | age %s min" % (
        "%.0f" % mc if mc else "?", f.get("holder_count") if f.get("holder_count") is not None else "?",
        "%.0f" % f["curve_progress_pct"] if f.get("curve_progress_pct") is not None else "?",
        "%.0f" % f["age_minutes"] if f.get("age_minutes") is not None else "?"))
    if reds:
        lines.append("red: " + "; ".join("%s (%s)" % (r["id"], r["evidence"]) if r["evidence"] else r["id"] for r in reds))
    if greens:
        lines.append("green: " + "; ".join(r["id"] for r in greens))
    if f.get("narr_offplatform_terms"):
        lines.append("narrative: matches '%s' trending off-platform%s" % (
            ", ".join(f["narr_offplatform_terms"]),
            (" (#%d launch of '%s' this hour)" % (f["narr_position"], f.get("narr_term"))) if f.get("narr_position") else ""))
    elif f.get("narr_position") and f["narr_position"] >= 11:
        lines.append("narrative: #%d launch of '%s' this hour (late copy)" % (f["narr_position"], f.get("narr_term")))
    if f.get("early_watched_wallets"):
        lines.append("wallets: %d watched wallet%s among the first buyers (best grade %.2f)" % (
            f["early_watched_wallets"], "" if f["early_watched_wallets"] == 1 else "s", f.get("early_wallet_grade_max") or 0))
    if f.get("early_serial_losers"):
        lines.append("wallets: %d known sniper/bundler crew%s among the first buyers" % (f["early_serial_losers"], "" if f["early_serial_losers"] == 1 else "s"))
    key_unknown = [r["id"] for r in s.get("skipped", []) if r["id"] in KEY_SIGNALS]
    lines.append("checked %d%% of signals%s" % (int(s.get("coverage", 0) * 100),
                 ("; unknown: " + ", ".join(key_unknown)) if key_unknown else ""))
    if reason:
        lines.append(reason)
    lines.append("https://pump.fun/coin/%s" % mint)
    lines.append("https://dexscreener.com/solana/%s" % mint)
    return "\n".join(lines)
