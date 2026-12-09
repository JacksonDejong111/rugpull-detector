"""Readout for the record-only scans of narrative entries (scans.jsonl, reason "narrative-entry").

Question: would acting on the scanner's verdict at entry have changed the narrative paper test?

Written on 9 Dec 2026, before the first such scan existed, so the reading cannot be fitted
to the outcomes. The screen it reports was fixed in advance from thresholds already in the
code: keep an entry only if the verdict is RELATIVELY CLEAN or SPECULATIVE (the paper
trader's own allowed_verdicts in curve mode, which is a risk score under 45).

A scan is taken after the entry and takes time. It counts as evidence only if it finished
while the position was still open (entry_scan_s below the seconds held); one that finished
after the exit saw the outcome. An entry that dumped faster than a scan can run could not
have been screened by one, and it is reported as such, not as a win for the screen.

    python analysis/entry_scans.py data
"""
import json, sys

D = sys.argv[1]
KEEP = ("RELATIVELY CLEAN", "SPECULATIVE")
MAX_ENTRY_AGE_S = 300      # the test's counting rule (PaperTrader.TEST_MAX_ENTRY_AGE_S)


def rows(name):
    try:
        fh = open(D + "/" + name, errors="replace")
    except OSError:
        return
    with fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                yield json.loads(line)
            except ValueError:
                continue


scans = {}
for s in rows("scans.jsonl"):
    if s.get("reason") == "narrative-entry" and s.get("mint") not in scans:
        scans[s["mint"]] = s
if not scans:
    print("no narrative-entry scans recorded yet")
    sys.exit(0)
first = min(s["scanned_at"] for s in scans.values())

entries = [t for t in rows("paper_trades.jsonl")
           if t.get("entry_reason") == "narrative" and t.get("entry_age_s") is not None
           and t["entry_age_s"] <= MAX_ENTRY_AGE_S and t.get("opened_at", 0) >= first - 600]


def line(label, ts):
    if not ts:
        print("  %-46s n=  0" % label)
        return
    rets = sorted(t["ret"] for t in ts)
    wo = rets[:-1]
    print("  %-46s n=%3d  bonds %2d  EV %+.3f  EV without best %s" % (
        label, len(ts), sum(1 for t in ts if t.get("exit") == "graduated"), sum(rets) / len(rets),
        ("%+.3f" % (sum(wo) / len(wo))) if wo else "n/a"))


scanned, late, missing = [], [], []
for t in entries:
    s = scans.get(t["mint"])
    if not s:
        missing.append(t)
        continue
    held = (t.get("closed_at") or 0) - (t.get("opened_at") or 0)
    t = dict(t, scan_verdict=s.get("verdict"), scan_risk=s.get("risk_score"), scan_s=s.get("entry_scan_s"))
    (scanned if s.get("entry_scan_s") is not None and s["entry_scan_s"] < held else late).append(t)

print("counted narrative entries since the first entry scan: %d" % len(entries))
line("all of them", entries)
line("no scan recorded (budget, error)", missing)
line("scan finished after the exit (not evidence)", late)
line("scan finished while the position was open", scanned)
if scanned:
    took = sorted(t["scan_s"] for t in scanned + late)
    print("seconds from entry to the end of the scan: median %.0f, longest %.0f" % (took[len(took) // 2], took[-1]))
print("by verdict, usable scans only:")
for v in ("RELATIVELY CLEAN", "SPECULATIVE", "HIGH RISK", "AVOID"):
    line(v, [t for t in scanned if t["scan_verdict"] == v])
print("the screen fixed in advance (keep %s), usable scans only:" % " or ".join(KEEP))
line("kept", [t for t in scanned if t["scan_verdict"] in KEEP])
line("screened out", [t for t in scanned if t["scan_verdict"] not in KEEP])
print("a screen can only have acted where a scan could finish first, so the test as screened would have been:")
line("kept + could not be screened in time + no scan", [t for t in scanned if t["scan_verdict"] in KEEP] + late + missing)
