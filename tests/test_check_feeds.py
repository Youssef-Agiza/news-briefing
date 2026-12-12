import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import check_feeds as cf  # noqa: E402

NOW = datetime(2026, 1, 31, 12, 0, tzinfo=timezone.utc)
DEFAULTS = {"window_hours": 48, "max_items_per_source": 25, "snippet_words": 60}


def rss(age_hours: float | None) -> bytes:
    items = ""
    if age_hours is not None:
        when = (NOW - timedelta(hours=age_hours)).strftime("%a, %d %b %Y %H:%M:%S +0000")
        items = f"<item><title>Post</title><pubDate>{when}</pubDate><description>text</description></item>"
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>{items}</channel></rss>'.encode()


class Resp:
    def __init__(self, content=b"", status=200):
        self.content, self.status_code = content, status


def src(sid="a", topic="ai", kind="blog", **extra):
    return {"id": sid, "name": sid, "url": f"https://example.com/{sid}", "topic": topic, "kind": kind, "lang": "en", **extra}


def check(source, content, status=200):
    with mock.patch.object(cf.requests, "get", return_value=Resp(content, status)):
        return cf.check_source(source, DEFAULTS, NOW)


def test_default_quiet_limit_flags_old_blog():
    assert check(src(), rss(30 * 24))["chosen"] is None  # 30 days > 21 days


def test_max_quiet_hours_waiver_lets_old_feed_pass():
    res = check(src(max_quiet_hours=1440), rss(30 * 24))  # 60-day waiver
    assert res["chosen"] is not None
    assert res["chosen"]["quiet_after_h"] == 1440


def test_max_quiet_hours_can_be_stricter_than_default():
    assert check(src(max_quiet_hours=24), rss(48))["chosen"] is None


def test_max_quiet_hours_rejects_bad_values():
    for bad in (0, -5, "100", True):
        with pytest.raises(ValueError):
            cf.quiet_limit(src(max_quiet_hours=bad))


def test_empty_feed_without_exception_says_ok_not_str():
    res = check(src(), rss(None))
    assert res["chosen"] is None
    err = res["tried"][0]["error"]
    assert err == "no entries (parser: ok)"
    assert "str" not in err


def test_empty_feed_with_exception_names_it():
    res = check(src(), b"<<< not a feed")
    assert res["tried"][0]["error"].startswith("no entries (parser: ")
    assert res["tried"][0]["error"] != "no entries (parser: ok)"


def _run_main(tmp_path, sources, responses, monkeypatch):
    path = tmp_path / "sources.yaml"
    path.write_text(yaml.safe_dump({"defaults": DEFAULTS, "sources": sources}))
    monkeypatch.setattr(sys, "argv", ["check_feeds", "--sources", str(path), "--report", str(tmp_path / "r.json")])
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    def fake_get(url, **kw):
        return responses[url]

    with mock.patch.object(cf.requests, "get", side_effect=fake_get):
        return cf.main()


def test_broken_and_quiet_sources_do_not_fail_when_each_segment_has_items(tmp_path, monkeypatch):
    sources = [src("good", "ai"), src("broken", "ai"), src("quiet", "world")]
    responses = {
        "https://example.com/good": Resp(rss(1)),
        "https://example.com/broken": Resp(b"", 500),
        "https://example.com/quiet": Resp(rss(24 * 60)),  # parses, returns items, but quiet
    }
    assert _run_main(tmp_path, sources, responses, monkeypatch) == 0


def test_segment_with_no_items_fails(tmp_path, monkeypatch):
    sources = [src("good", "ai"), src("broken", "world")]
    responses = {"https://example.com/good": Resp(rss(1)), "https://example.com/broken": Resp(b"", 500)}
    assert _run_main(tmp_path, sources, responses, monkeypatch) == 1


def test_unhealthy_segments_helper():
    ok = {"topic": "ai", "tried": [{"ok": True}]}
    bad = {"topic": "world", "tried": [{"ok": False}]}
    assert cf.unhealthy_segments([ok, bad]) == ["world"]
    assert cf.unhealthy_segments([ok]) == []
