"""Meetup: upcoming UK events from the public "find events" pages.

Why ZenRows is needed here:
  - The find page server-renders only the first ~13 events. Everything after that is
    loaded by the page's own JavaScript as you scroll. `?page=N` is ignored.
  - That JavaScript calls Meetup's internal `eventSearch` GraphQL API. Called directly
    by a plain client, that API returns 403 (it's what broke meetup-map's discovery).
  - So "every upcoming event near Manchester" needs a real browser that loads the
    public page and scrolls it like a person would. ZenRows Browser is that browser,
    hosted, so there's no headless Chrome fleet to run. We read the events from the
    responses the page itself receives.

`--no-browser` falls back to the server-rendered first page per city, using plain HTTP
first and ZenRows Fetch only if blocked. That's cheap, but you get ~13 events a city.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Iterator

from .fetch import Fetcher, zenrows_credits_used
from .models import Event, is_upcoming, norm_country

FIND = "https://www.meetup.com/find/?location=gb--{slug}&source=EVENTS&distance=twentyFiveMiles"
NEXT_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
EVENT_ID_RE = re.compile(r"/events/([^/?#]+)")
ZENROWS_BROWSER = "wss://browser.zenrows.com?apikey={key}"


# ── parsing (shared by both paths) ───────────────────────────────────────────

def _walk_events(obj, refs: dict) -> Iterator[dict]:
    """Yield every dict that looks like a Meetup event, resolving Apollo `__ref`s."""
    stack, seen = [obj], set()
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            if "__ref" in o and len(o) == 1:
                o = refs.get(o["__ref"], {})
            if id(o) in seen:            # Apollo refs form cycles (event → group → event)
                continue
            seen.add(id(o))
            if o.get("eventUrl") and o.get("dateTime"):
                yield o
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)


def _deref(v, refs):
    return refs.get(v["__ref"], {}) if isinstance(v, dict) and "__ref" in v else (v or {})


def _page_info(payload) -> bool | None:
    """Find the search result's pageInfo.hasNextPage in a gql2 response, if present."""
    stack = [payload]
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            pi = o.get("pageInfo")
            if isinstance(pi, dict) and "hasNextPage" in pi and "edges" in o:
                return bool(pi["hasNextPage"])
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)
    return None


def to_event(node: dict, refs: dict, found_via: str, method: str) -> Event:
    venue = _deref(node.get("venue"), refs)
    group = _deref(node.get("group"), refs)
    url = node["eventUrl"]
    m = EVENT_ID_RE.search(url)
    online = (node.get("eventType") == "ONLINE" or bool(node.get("isOnline"))
              or (venue.get("name") or "").lower().startswith("online"))
    return Event(
        platform="meetup",
        event_id=m.group(1) if m else url,
        title=node.get("title") or "",
        event_url=url,
        starts_at=node.get("dateTime"),
        ends_at=node.get("endTime"),
        is_online=online,
        group_urlname=group.get("urlname") or url.split("/")[3],
        group_name=group.get("name"),
        group_timezone=group.get("timezone"),
        venue_name=None if online else venue.get("name"),
        venue_address=None if online else venue.get("address"),
        city=venue.get("city") or group.get("city"),
        country=norm_country(venue.get("country") or group.get("country")),
        lat=venue.get("lat"),
        lon=venue.get("lon"),
        rsvp_count=next((v.get("totalCount") for v in (node.get("rsvps"), node.get("going"))
                         if isinstance(v, dict) and v.get("totalCount") is not None), None),
        found_via=found_via,
        scrape_method=method,
    )


def events_from_html(html: str, found_via: str, method: str) -> list[Event]:
    m = NEXT_RE.search(html or "")
    if not m:
        return []
    refs = json.loads(m.group(1)).get("props", {}).get("pageProps", {}).get("__APOLLO_STATE__") or {}
    return [to_event(n, refs, found_via, method) for n in _walk_events(refs, refs)]


def events_from_json(payload, found_via: str) -> list[Event]:
    return [to_event(n, {}, found_via, "zenrows_browser") for n in _walk_events(payload, {})]


# ── path 1: plain / ZenRows Fetch, first server-rendered page only ───────────

async def scrape_ssr(f: Fetcher, cities: list[str]) -> list[Event]:
    async def one(slug):
        html = await f.get(FIND.format(slug=slug), expect="__NEXT_DATA__")
        return events_from_html(html or "", f"meetup:find/{slug}", "plain")
    return [e for batch in await asyncio.gather(*(one(c) for c in cities)) for e in batch]


# ── path 2: ZenRows Browser, scroll until the page stops loading events ──────

async def scrape_browser(cities: list[str], max_scrolls: int = 150, sessions: int = 2,
                         budget_credits: float = 0, log=print) -> tuple[list[Event], dict]:
    from playwright.async_api import async_playwright

    key = os.environ["ZENROWS_API_KEY"]
    sem = asyncio.Semaphore(sessions)
    stats = {"cities": 0, "scrolls": 0, "gql_responses": 0, "bytes_in": 0, "errors": [],
             "skipped_for_budget": []}
    start_used = zenrows_credits_used(key) if budget_credits else None

    async def one(p, slug: str) -> list[Event]:
        async with sem:
            found: dict[str, Event] = {}
            if start_used is not None:
                used = (zenrows_credits_used(key) or start_used) - start_used
                stats["credits_used"] = used
                if used >= budget_credits:          # never surprise the person paying
                    stats["skipped_for_budget"].append(slug)
                    log(f"  meetup {slug:<16} skipped (budget {budget_credits:.0f} credits reached)")
                    return []
            state = {"has_next": None}         # Meetup's own pageInfo.hasNextPage
            try:
                browser = await p.chromium.connect_over_cdp(ZENROWS_BROWSER.format(key=key), timeout=90_000)
                ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
                page = await ctx.new_page()
                # Note: request interception (page.route) to skip images stalls over the
                # remote CDP connection, so the page loads normally.

                async def on_response(resp):
                    if "/gql" not in resp.url:
                        return
                    try:
                        body = await resp.body()
                        stats["bytes_in"] += len(body)
                        stats["gql_responses"] += 1
                        payload = json.loads(body)
                        events = events_from_json(payload, f"meetup:find/{slug}")
                        for e in events:
                            found[e.event_id] = e
                        if events:
                            info = _page_info(payload)
                            if info is not None:
                                state["has_next"] = info
                    except Exception:
                        pass
                page.on("response", on_response)

                await page.goto(FIND.format(slug=slug), wait_until="domcontentloaded", timeout=90_000)
                for e in events_from_html(await page.content(), f"meetup:find/{slug}", "zenrows_browser"):
                    found.setdefault(e.event_id, e)

                # Scroll until Meetup itself says the list has ended (hasNextPage false).
                # A slow page just takes longer; it doesn't end the area early. The stale
                # counter is only a safety net in case the page stops loading entirely.
                stale, reason = 0, "max_scrolls"
                for _ in range(max_scrolls):
                    before = len(found)
                    await page.mouse.wheel(0, 8000)
                    await page.wait_for_timeout(2500)
                    stats["scrolls"] += 1
                    if stats["scrolls"] % 5 == 0:        # live progress, so long areas don't look stuck
                        log(f"  meetup {slug:<16} {len(found):>4} events so far…")
                    if state["has_next"] is False:
                        reason = "end_of_list"
                        break
                    stale = stale + 1 if len(found) == before else 0
                    if stale >= 12:
                        reason = "stalled"
                        break
                await browser.close()
                stats["cities"] += 1
                stats.setdefault("stop_reasons", {})[slug] = reason
                log(f"  meetup {slug:<16} {len(found):>4} events  ({reason})")
            except Exception as exc:
                # ZenRows Browser closes sessions after a few minutes. Events captured before
                # that are kept, so a closed session is a partial result, not a failure.
                closed = "TargetClosed" in type(exc).__name__ or "closed" in str(exc).lower()
                reason = "session_closed" if closed else f"error:{type(exc).__name__}"
                stats.setdefault("stop_reasons", {})[slug] = reason
                if closed:
                    stats["cities"] += 1
                else:
                    stats["errors"].append(f"{slug}: {type(exc).__name__}: {str(exc)[:160]}")
                log(f"  meetup {slug:<16} {len(found):>4} events  ({reason})")
            return list(found.values())

    async with async_playwright() as p:
        batches = await asyncio.gather(*(one(p, c) for c in cities))
    return [e for b in batches for e in b], stats


def uk_upcoming(events: list[Event]) -> list[Event]:
    """Keep upcoming events that are in the UK, or online and run by a UK group.

    Meetup's find page mixes in online events from anywhere. If we can't tell where an
    online event's group is based, we drop it rather than guess.
    """
    uk_groups = {e.group_urlname for e in events if e.country == "gb"}
    uk_tz = {"Europe/London", "Europe/Belfast"}
    return [e for e in events if is_upcoming(e.starts_at)
            and (e.country == "gb" if not e.is_online
                 else (e.group_timezone in uk_tz or e.group_urlname in uk_groups))]
