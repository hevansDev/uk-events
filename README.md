# uk-events

**Every upcoming UK Meetup and Luma event, as one CSV, in one command.**

This is a small rebuild of the data layer behind [search.notanother.pizza](https://search.notanother.pizza), a community index of meetup groups and events. It's aimed at **community organisers and developers building event discovery**: people who want "what's on in the UK" as data, not 40 browser tabs.

```bash
uv run uk-events
# → data/events.csv, data/events.jsonl, data/summary.json
```

<!-- results -->

## Why ZenRows is needed

Meetup's public "find events" page only **server-renders the first ~13 events** for a location. The rest load as you scroll, and the page's own JavaScript fetches them from Meetup's internal search API. A plain HTTP client can't get past that first batch:

| What a plain HTTP client tries | Result (tested 2026-12-04) |
|---|---|
| `GET /find/?location=gb--london&source=EVENTS` | 200, but **13 events**. That's all of the server-rendered HTML. |
| Same with `&page=2`, `&page=3` | **The same 13 events.** Meetup ignores the parameter. |
| `POST /gql2` (`eventSearch`, the page's own API) | **403**. This is what broke the original meetup-map discovery worker. |
| The same `POST` forwarded through ZenRows' residential proxies | 403. It isn't an IP block, so don't fight it. |
| **ZenRows Browser**: load the public page, scroll like a person | **210 upcoming London events in 138 s.** The page's own search calls succeed inside a real browser. |

So the job is browser-only, and ZenRows Browser does it without running a headless Chrome fleet. The scraper connects with Playwright over CDP, scrolls each UK area, and reads events from the JSON responses the page receives. That's more robust than parsing the DOM, and it gets the venue, group, timezone and RSVPs for free.

Everything that doesn't need a browser doesn't use one. Luma's pages answer plain HTTP today, so Luma costs nothing. Every plain request also escalates to ZenRows Fetch (premium UK proxies) if it ever comes back blocked, and the run summary counts those escalations.

## Quickstart (under 5 minutes)

You need [uv](https://docs.astral.sh/uv/) and a ZenRows API key. Browser needs a paid plan; see "Free plan" below.

```bash
git clone https://github.com/hevansDev/uk-events && cd uk-events
cp .env.example .env            # paste your ZENROWS_API_KEY
uv run uk-events --cities 3     # London, Birmingham, Manchester + all Luma: about 3 minutes
```

There's no local browser to install: Playwright connects to ZenRows' cloud browser. Open `data/events.csv`.

| Flag | Default | |
|---|---|---|
| `--cities N` | all 40 | the first N UK areas from [`cities.py`](ukevents/cities.py), ordered by size, 25-mile radius each |
| `--sources` | `meetup,luma` | one or both |
| `--no-browser` | off | **free-plan mode**: plain HTTP only. You get ~13 Meetup events per area instead of hundreds. |
| `--sessions` | 3 | parallel ZenRows Browser sessions |
| `--max-scrolls` | 40 | per area; it stops earlier after 4 scrolls with nothing new |
| `--luma-calendars N` | all | limit the Luma calendar list, for quick tests |

### Free plan
ZenRows Browser and `js_instructions` (scroll and click) are refused on the Free plan with 402 `AUTH012` / `AUTH010`. `--no-browser` still works on Free and shows the gap: ~13 events per area.

## How it works

```
                ┌───────────── Meetup ─────────────┐   ┌──────────────── Luma ────────────────┐
 40 UK areas ─▶ │ ZenRows Browser (Playwright CDP) │   │ plain HTTP (escalates to ZenRows     │
                │  load /find?location=gb--<city>  │   │ Fetch only if blocked)               │
                │  scroll → capture page's own     │   │  • London discover place → its JSON  │
                │  gql2 responses → events         │   │  • ~770 community calendars from     │
                └───────────────┬──────────────────┘   │    notanotherpizza/meetup-map        │
                                │                      └──────────────────┬───────────────────┘
                                └──────────── dedupe · upcoming · UK only ┘
                                                    ▼
                                    data/events.csv · events.jsonl · summary.json
```

**UK filter:**
- In-person events count if the venue is in the UK.
- Online events count only if the group is based in the UK, meaning a Meetup group timezone of Europe/London, or a Luma calendar whose other events are in the UK.
- Meetup's find page mixes in online events from anywhere. When in doubt, the event is dropped.

**Output schema:** fields follow meetup-map's `EventRaw`/`VenueRaw` names (`event_id`, `group_urlname`, `starts_at`, `is_online`, `rsvp_count`…), so the CSV can feed the existing search.notanother.pizza pipeline. Each row records `scrape_method` (`plain` / `zenrows_fetch` / `zenrows_browser`) and `found_via`, so you can audit where every event came from.

## Technical decisions

- **Public pages only, and no private APIs called directly.** Meetup's `eventSearch` 403 is a deliberate access control, so this doesn't spoof headers or replay cookies to get past it. It uses the public page the way a visitor does. robots.txt allows `/find/`. Plain requests are polite: 4 concurrent, with jittered delays.
- **A browser only where a browser is the point.** Browser time is the expensive part, at roughly 540 credits a minute on Build. Luma and the escalation path are plain HTTP or ZenRows Fetch.
- **Read the network, not the DOM.** Meetup's page receives clean JSON event objects. Capturing those responses avoids brittle CSS selectors and gives richer fields.
- **Stop scrolling on evidence, not a timer.** Each area scrolls until four scrolls in a row add nothing new, capped at 40.
- **Measure ZenRows' contribution.** `summary.json` counts plain successes, Fetch escalations (with reasons and USD cost) and Browser sessions, so you can see what you paid for.

## Challenges hit while building
1. **Meetup ignores `?page=`.** Pagination only exists as infinite scroll. That's the core reason for the browser.
2. **The `eventSearch` 403.** The original project's discovery path is now blocked for plain clients, and even residential proxies get a 403.
3. **Free-plan paywall.** Browser and `js_instructions` both 402 on Free, and the pricing page doesn't make that obvious.
4. **Request interception stalls over remote CDP.** `page.route()`, which I wanted for skipping images to save Browser bandwidth, hangs the session. It's removed.
5. **Apollo `__ref` cycles.** Following event → group → event references looped forever until the walker tracked visited nodes.
6. **`X-Request-Cost` units.** The header is the request price in USD at your plan's rate, and the response doesn't say so.

## Improvements
- **Run it nightly with a diff:** "new UK events since yesterday", posted to a Discord channel.
- **Better Meetup coverage:** add the 17k UK `/find/gb--<city>/<topic>/` slices from Meetup's sitemap for long-tail areas, scrolling only those with more than 13 events.
- **Luma beyond London:** Luma publishes only one UK discover place. Crawl Luma's sitemap to find UK calendars automatically instead of relying on the community list.
- **Eventbrite as a third platform:** its public UK listings answer plain HTTP today.
- **Publish to meetup-map's Kafka topics**, so this becomes a drop-in discovery worker.
- **Wrap it as an MCP tool**, so a coding agent can ask "what's on in Leeds next week?".

## Licence
MIT © Hugh Evans. Event data belongs to its organisers and platforms; use it in line with Meetup's and Luma's terms.
