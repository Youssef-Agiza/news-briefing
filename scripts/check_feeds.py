"""Feed check: every feed parses, is not quiet, and how much stage-1 input it produces.

Liveness: broken (HTTP error / parse failure) is flagged immediately; quiet is flagged when
the newest post is older than 4 days (news) or 21 days (blog). No median-gap logic.

Usage: python scripts/check_feeds.py --sources sources.yaml [--candidates candidates.yaml] [--report report.json]

Checks the approved sources file and, optionally, a file of candidate sources.
Source health never fails the run (D50): broken and quiet sources are reported, and the exit code
is 0 as long as the check could run and every segment (topic) has at least one source that returned
items. Exit code 1 otherwise (e.g. a segment where no source returned items). Bad input (missing
file, invalid YAML) raises an error and also exits non-zero.
A source may set `max_quiet_hours` to override the default quiet limit for its kind.
Writes a Markdown summary to stdout and to $GITHUB_STEP_SUMMARY when set.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import feedparser
import requests
import yaml

QUIET_AFTER = {"news": timedelta(days=4), "blog": timedelta(days=21)}  # D35
USER_AGENT = "news-briefing-feed-check/1.0 (+https://github.com/Youssef-Agiza/news-briefing)"
TIMEOUT_S = 25
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")


def clean(text: str) -> str:
    return WS_RE.sub(" ", html.unescape(TAG_RE.sub(" ", text or ""))).strip()


def entry_time(entry) -> datetime | None:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        value = entry.get(key)
        if value:
            return datetime(*value[:6], tzinfo=timezone.utc)  # feedparser normalises to UTC
    return None


def stage1_line(source_id: str, when: datetime | None, title: str, snippet: str, words: int) -> str:
    """Approximates one stage-1 input row (D9): id, source, date, title, snippet cut to ~60 words."""
    cut = " ".join(snippet.split()[:words])
    stamp = when.strftime("%Y-%m-%d %H:%M") if when else "?"
    return f"[{source_id}-00] {source_id} | {stamp} | {title} | {cut}"


def quiet_limit(src: dict) -> timedelta:
    """Quiet limit for a source: its own `max_quiet_hours` if set, else the default for its kind (D35)."""
    override = src.get("max_quiet_hours")
    if override is None:
        return QUIET_AFTER[src["kind"]]
    if isinstance(override, bool) or not isinstance(override, (int, float)) or override <= 0:
        raise ValueError(f"source {src.get('id')!r}: max_quiet_hours must be a positive number, got {override!r}")
    return timedelta(hours=override)


def unhealthy_segments(rows: list[dict]) -> list[str]:
    """Segments (topics) where no source returned items (D50). Quiet sources still count: they returned items."""
    segments = {s["topic"] for s in rows}
    return sorted(t for t in segments if not any(r["topic"] == t and any(x["ok"] for x in r["tried"]) for r in rows))


def check_url(url: str, src: dict, defaults: dict, now: datetime) -> dict:
    res: dict = {"url": url, "ok": False}
    try:
        r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT_S)
        res["http"] = r.status_code
        if r.status_code != 200:
            res["error"] = f"HTTP {r.status_code}"
            return res
        feed = feedparser.parse(r.content)
    except requests.RequestException as exc:
        res["error"] = type(exc).__name__
        return res

    entries = feed.entries
    res["entries"] = len(entries)
    if not entries:
        exc = feed.get("bozo_exception")
        res["error"] = f"no entries (parser: {type(exc).__name__ if exc else 'ok'})"
        return res
    res["parse_warning"] = bool(feed.get("bozo"))

    dated = [(entry_time(e), e) for e in entries]
    times = [t for t, _ in dated if t]
    res["undated"] = len(entries) - len(times)
    newest = max(times) if times else None
    res["newest"] = newest.isoformat() if newest else None
    res["newest_age_h"] = round((now - newest).total_seconds() / 3600, 1) if newest else None

    limit = quiet_limit(src)
    res["quiet_after_h"] = round(limit.total_seconds() / 3600)
    res["fresh"] = bool(newest and now - newest <= limit)  # not quiet under D35

    window = timedelta(hours=defaults["window_hours"])
    in_window = sorted(
        ((t, e) for t, e in dated if t and now - t <= window), key=lambda x: x[0], reverse=True
    )
    res["in_window_raw"] = len(in_window)
    kept = in_window[: defaults["max_items_per_source"]]
    res["in_window"] = len(kept)

    lines = [
        stage1_line(src["id"], t, clean(e.get("title", "")), clean(e.get("summary", "")), defaults["snippet_words"])
        for t, e in kept
    ]
    res["stage1_chars"] = sum(len(x) for x in lines)
    snippets = [len(clean(e.get("summary", "")).split()) for _, e in kept]
    res["median_snippet_words"] = sorted(snippets)[len(snippets) // 2] if snippets else 0
    sample = entries[0]
    res["sample_title"] = clean(sample.get("title", ""))[:100]
    res["ok"] = True
    return res


def check_source(src: dict, defaults: dict, now: datetime) -> dict:
    urls = [src["url"], *src.get("alternates", [])]
    results = [check_url(u, src, defaults, now) for u in urls]
    chosen = next((r for r in results if r["ok"] and r["fresh"]), None)
    out = {k: src[k] for k in ("id", "name", "topic", "kind", "lang")}
    return {**out, "never_miss": bool(src.get("never_miss")), "chosen": chosen, "tried": results}


def est_tokens(chars: int) -> int:
    return round(chars / 4)


def fmt_row(s: dict) -> str:
    c = s["chosen"]
    if c:
        alt = "" if c["url"] == s["tried"][0]["url"] else f" (alternate: `{c['url'][:70]}`)"
        return (
            f"| {s['id']} | {s['kind']}/{s['lang']} | ✅{alt} | {c['newest_age_h']}h | "
            f"{c['in_window']}{'*' if c['in_window_raw'] > c['in_window'] else ''} | "
            f"{c['median_snippet_words']} | ~{est_tokens(c['stage1_chars'])} |"
        )
    def why(r: dict) -> str:
        if r.get("error"):
            return f"❌ broken: {r['error']}"
        if r.get("newest_age_h") is None:
            return f"❌ broken: no dated items ({r.get('entries')} entries)"
        return f"⚠️ quiet: newest {r['newest_age_h']}h > {r['quiet_after_h']}h"

    reasons = "; ".join(why(r) for r in s["tried"])
    return f"| {s['id']} | {s['kind']}/{s['lang']} | {reasons} | | | | |"


def summarize(title: str, rows: list[dict]) -> list[str]:
    out = [
        f"### {title}",
        "",
        "| id | kind/lang | status | newest | items 48h | median snippet words | stage-1 tokens |",
        "|---|---|---|---|---|---|---|",
    ]
    out += [fmt_row(s) for s in rows]
    ok = [s for s in rows if s["chosen"]]
    items = sum(s["chosen"]["in_window"] for s in ok)
    chars = sum(s["chosen"]["stage1_chars"] for s in ok)
    ar_chars = sum(s["chosen"]["stage1_chars"] for s in ok if s["lang"] == "ar")
    out += [
        "",
        f"**{len(ok)}/{len(rows)} pass (not broken, not quiet). Items in window (after 25/source cap): {items}. "
        f"Stage-1 item tokens ≈ {est_tokens(chars)} (chars/4; {est_tokens(ar_chars)} of it Arabic, likely undercounted).**",
        "",
    ]
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sources", required=True, type=Path, help="approved sources YAML")
    ap.add_argument("--candidates", type=Path, help="optional candidate sources YAML")
    ap.add_argument("--report", default="report.json")
    args = ap.parse_args()

    cfg = yaml.safe_load(args.sources.read_text(encoding="utf-8"))
    cand_path = args.candidates
    cands = yaml.safe_load(cand_path.read_text(encoding="utf-8"))["candidates"] if cand_path and cand_path.exists() else []
    defaults = cfg["defaults"]
    now = datetime.now(timezone.utc)

    with ThreadPoolExecutor(max_workers=12) as pool:
        approved = list(pool.map(lambda s: check_source(s, defaults, now), cfg["sources"]))
        candidates = list(pool.map(lambda s: check_source(s, defaults, now), cands))

    lines = [f"## Feed check — {now:%Y-%m-%d %H:%M} UTC", ""]
    lines += summarize(f"Approved sources ({args.sources.name})", approved)
    if cands:
        lines += summarize("Candidates (not in the pipeline)", candidates)
    lines += ["`*` = more than 25 items in 48h, capped. Tokens exclude fingerprints, weights and interests (~4.5k, D9)."]
    text = "\n".join(lines)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    Path(args.report).write_text(
        json.dumps({"checked_at": now.isoformat(), "approved": approved, "candidates": candidates}, indent=1, ensure_ascii=False),
        encoding="utf-8",
    )
    flagged = [s["id"] for s in approved if not s["chosen"]]
    if flagged:  # reported only (D50): never fails the run
        print(f"\nBroken or quiet sources (reported, not failing): {', '.join(flagged)}", file=sys.stderr)
    empty = unhealthy_segments(approved)
    if empty:
        print(f"\nFAILED: no source returned items in segment(s): {', '.join(empty)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
