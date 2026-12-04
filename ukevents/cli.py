"""uk-events: every upcoming UK Meetup and Luma event, in one command.

    uv run uk-events                    # all 40 UK areas, Meetup via ZenRows Browser
    uv run uk-events --cities 3         # quick run: London, Birmingham, Manchester
    uv run uk-events --no-browser       # free-plan mode: first page per city only
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv

from . import luma, meetup
from .cities import UK_CITIES
from .fetch import Fetcher

# The community seed list behind search.notanother.pizza (public, notanotherpizza/meetup-map).
SEED_URL = "https://raw.githubusercontent.com/notanotherpizza/meetup-map/main/community/groups.txt"


def luma_calendars(limit: int | None) -> list[str]:
    text = httpx.get(SEED_URL, timeout=30, follow_redirects=True).text
    slugs = sorted({line.strip().rstrip("/").split("/")[-1] for line in text.splitlines()
                    if line.strip().startswith(("https://lu.ma/", "https://luma.com/"))})
    return slugs[:limit] if limit else slugs


def write(events, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    rows = sorted((e.to_dict() for e in events), key=lambda r: r["starts_at"] or "")
    with (out / "events.jsonl").open("w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with (out / "events.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["event_id"])
        w.writeheader()
        w.writerows(rows)


def dedupe(events):
    seen = {}
    for e in events:
        seen.setdefault((e.platform, e.event_id), e)
    return list(seen.values())


async def run(args) -> dict:
    t0 = time.time()
    cities = UK_CITIES[: args.cities] if args.cities else UK_CITIES
    f = Fetcher(concurrency=args.concurrency)
    summary: dict = {"started_at": datetime.now(timezone.utc).isoformat(), "cities": len(cities)}
    events = []
    try:
        if "meetup" in args.sources:
            if args.no_browser:
                print(f"Meetup: first server-rendered page for {len(cities)} UK areas (plain HTTP)")
                raw = await meetup.scrape_ssr(f, cities)
            else:
                print(f"Meetup: scrolling {len(cities)} UK areas in ZenRows Browser")
                raw, bstats = await meetup.scrape_browser(cities, max_scrolls=args.max_scrolls,
                                                          sessions=args.sessions)
                summary["zenrows_browser"] = bstats
            got = meetup.uk_upcoming(dedupe(raw))
            print(f"  meetup {len(got)} upcoming UK events (from {len(raw)} seen)")
            events += got
        if "luma" in args.sources:
            cals = luma_calendars(args.luma_calendars)
            print(f"Luma: London discover page + {len(cals)} community calendars (plain HTTP)")
            got = await luma.scrape(f, cals)
            print(f"  luma {len(got)} upcoming UK events")
            events += got
    finally:
        await f.close()

    events = dedupe(events)
    write(events, Path(args.out))
    s = f.stats
    summary.update({
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "seconds": round(time.time() - t0, 1),
        "events": len(events),
        "by_platform": dict(Counter(e.platform for e in events)),
        "in_person": sum(not e.is_online for e in events),
        "top_cities": Counter(e.city for e in events if e.city).most_common(10),
        "http": {"plain_ok": s.plain_ok, "rate_limited_429": s.rate_limited,
                 "backoff_seconds": round(s.backoff_seconds), "escalated_to_zenrows_fetch": s.escalated,
                 "zenrows_fetch_ok": s.zenrows_ok, "failed": s.failed,
                 "escalation_reasons": s.escalation_reasons,
                 "zenrows_fetch_usd": round(s.zenrows_usd, 4)},
    })
    (Path(args.out) / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    return summary


def main() -> None:
    load_dotenv()
    p = argparse.ArgumentParser(prog="uk-events", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--sources", default="meetup,luma", help="comma list: meetup,luma")
    p.add_argument("--cities", type=int, default=0, help="first N UK areas (0 = all 40)")
    p.add_argument("--no-browser", action="store_true", help="skip ZenRows Browser (free plan)")
    p.add_argument("--max-scrolls", type=int, default=150, help="safety cap on scrolls per Meetup area")
    p.add_argument("--sessions", type=int, default=3, help="parallel ZenRows Browser sessions")
    p.add_argument("--concurrency", type=int, default=2, help="parallel plain HTTP requests")
    p.add_argument("--luma-calendars", type=int, default=0, help="first N Luma calendars (0 = all)")
    p.add_argument("--out", default="data", help="output folder")
    args = p.parse_args()
    if "meetup" in args.sources and not args.no_browser and not os.environ.get("ZENROWS_API_KEY"):
        p.error("ZENROWS_API_KEY not set (put it in .env), or pass --no-browser")
    s = asyncio.run(run(args))
    print(f"\n{s['events']} upcoming UK events {s['by_platform']} in {s['seconds']}s → {args.out}/events.csv")
    print("plain HTTP ok:", s["http"]["plain_ok"], "| escalated to ZenRows Fetch:",
          s["http"]["escalated_to_zenrows_fetch"], "| Browser:", s.get("zenrows_browser", {}).get("cities", 0), "areas")


if __name__ == "__main__":
    main()
