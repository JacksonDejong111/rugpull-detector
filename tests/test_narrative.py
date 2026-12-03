"""Narrative detector pieces touched by the calendar change (the fuller suite lived in the Nov 17 package)."""
import os
import time

from scanner.narrative import TrendFeeds, story_terms, terms


def test_terms_and_story_terms():
    assert terms("The PEPE Coin", "pump fun ai") == {"pepe"}
    assert "war" not in story_terms("a shadow war") and "jensen" in story_terms("Jensen Huang's spy scandal")


def test_calendar_source_reads_live_themes(tmp_path, monkeypatch):
    f = TrendFeeds(interval=9999, log=lambda *a: None)
    path = os.path.join(os.path.dirname(f.__class__.__module__.replace(".", "/")), "")  # unused; keep pyflakes quiet
    assert isinstance(path, str)
    today = time.strftime("%Y-%m-%d", time.localtime(time.time() + 3 * 86400))    # an event three days out
    far = time.strftime("%Y-%m-%d", time.localtime(time.time() + 40 * 86400))      # one far away
    cal = tmp_path / "calendar_terms.txt"
    cal.write_text("# test\n%s 10 thanksgiving,turkey\n%s 5 christmas\n" % (today, far))
    import scanner.narrative as N
    monkeypatch.setattr(N.os.path, "join", lambda *a: str(cal) if a[-1] == "calendar_terms.txt" else os.path.join(*a))
    found = f._calendar()
    assert "thanksgiving" in found and "turkey" in found and "christmas" not in found
