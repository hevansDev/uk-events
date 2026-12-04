"""Luma: upcoming UK events from public pages. Plain HTTP is enough for Luma today.

Two discovery paths:
  1. Luma's "London" discover place. It's the only UK place Luma publishes. Its page
     embeds the place id, and the same JSON endpoint the page uses returns every event.
  2. Known Luma calendars (seeds/luma_calendars.txt, from the meetup-map community
     list). Each calendar page embeds its upcoming events; we keep those in the UK.
"""
from __future__ import annotations

import asyncio
import json
import re

from .fetch import Fetcher
from .models import Event, is_upcoming, norm_country

BASE = "https://luma.com"
DISCOVER_API = "https://api.lu.ma/discover/get-paginated-events"
NEXT_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


def next_data(html: str | None) -> dict:
    m = NEXT_RE.search(html or "")
    return json.loads(m.group(1)) if m else {}


def to_event(item: dict, found_via: str) -> Event | None:
    ev = item.get("event") or item
    if not ev.get("api_id") or not ev.get("start_at"):
        return None
    geo = ev.get("geo_address_info") or {}
    loc = (geo.get("localized") or {}).get("en-GB") or geo
    coord = ev.get("coordinate") or {}
    cal = item.get("calendar") or {}
    return Event(
        platform="luma",
        event_id=ev["api_id"],
        title=ev.get("name") or "",
        event_url=f"{BASE}/{ev.get('url')}",
        starts_at=ev.get("start_at"),
        ends_at=ev.get("end_at"),
        is_online=ev.get("location_type") == "online",
        group_urlname=cal.get("slug") or ev.get("calendar_api_id"),
        group_name=cal.get("name"),
        venue_name=loc.get("address"),
        venue_address=loc.get("full_address"),
        city=loc.get("city"),
        country=norm_country(loc.get("country")),
        lat=coord.get("latitude"),
        lon=coord.get("longitude"),
        rsvp_count=item.get("guest_count"),
        found_via=found_via,
        scrape_method="plain",
    )


async def london(f: Fetcher) -> list[Event]:
    page = next_data(await f.get(f"{BASE}/london", expect="__NEXT_DATA__"))
    place = (((page.get("props") or {}).get("pageProps") or {}).get("initialData") or {}).get("data", {}).get("place") or {}
    if not place.get("api_id"):
        return []
    out, cursor = [], None
    while True:
        params = {"discover_place_api_id": place["api_id"], "pagination_limit": 50}
        if cursor:
            params["pagination_cursor"] = cursor
        body = await f.get(DISCOVER_API, params=params, expect="entries")
        data = json.loads(body) if body else {}
        out += [e for e in (to_event(x, "luma:discover/london") for x in data.get("entries", [])) if e]
        cursor = data.get("next_cursor")
        if not data.get("has_more") or not cursor:
            return out


async def calendar(f: Fetcher, slug: str) -> list[Event]:
    d = next_data(await f.get(f"{BASE}/{slug}", expect="__NEXT_DATA__"))
    data = (((d.get("props") or {}).get("pageProps") or {}).get("initialData") or {}).get("data") or {}
    cal = data.get("calendar") or {}
    events = []
    for item in data.get("featured_items") or []:
        item.setdefault("calendar", {"slug": slug, "name": cal.get("name")})
        e = to_event(item, f"luma:calendar/{slug}")
        if e:
            events.append(e)
    return events


async def scrape(f: Fetcher, calendars: list[str]) -> list[Event]:
    results = await asyncio.gather(london(f), *(calendar(f, s) for s in calendars))
    events = [e for batch in results for e in batch]
    # UK only: in-person events in the UK, plus online events from calendars whose
    # other events are in the UK (a London calendar's webinar still counts).
    uk_calendars = {e.group_urlname for e in events if e.country == "gb"}
    return [e for e in events if is_upcoming(e.starts_at)
            and (e.country == "gb" or (e.is_online and e.group_urlname in uk_calendars))]
