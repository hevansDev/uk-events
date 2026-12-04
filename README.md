# uk-events

**Every upcoming UK Meetup and Luma event, as one CSV, in one command.** (The published run below is Meetup only. Luma is supported, but it rate-limited my machine on the day.)

I wanted "what's on in the UK" as data, not 40 browser tabs. This is a small rebuild of the event-collection side of [search.notanother.pizza](https://search.notanother.pizza), a community index of meetup groups and events. It's for organisers, data people and anyone building event discovery.

```bash
uv run uk-events
# → data/events.csv, data/events.jsonl, data/summary.json
```

**Latest full run (4 Dec 2026, Meetup):** **1,798 upcoming UK events** across 33 of the 40 areas. London's numbers differ by run. A London-only run in one Browser session got 349. In the full run, three sessions ran in parallel, pages loaded more slowly, and ZenRows' roughly 3-minute session cap closed London at 206 kept events. The 161 below counts events whose venue city is literally London.
- 1,591 in person and 207 online, with 24,522 RSVPs between them, dated 4 Dec to 3 Jan.
- It took 12 minutes and 13,096 ZenRows credits (about $5.50 on the Build plan).
- `--budget-credits 13000` stopped it before the last six, smallest areas.
- Busiest venue cities: London 161, Edinburgh 121, Bristol 108, Manchester 85 and Glasgow 75.
- How the areas ended: 24 reached Meetup's own end-of-list, 7 stalled, and 2 hit the roughly 3-minute Browser session cap.
- Norwich failed inside ZenRows Browser with `ERR_CERT_AUTHORITY_INVALID`.

**For comparison:** plain HTTP gets 13 events per area, so a 40-area run can't top about 520 before de-duplication. Luma isn't in these numbers. It works over plain HTTP (a test run of the London feed plus ten calendars returned 39 upcoming UK events in 4 seconds), but after my earlier burst Luma kept rate-limiting this machine, and backing off politely made a full pass over the ~770 calendars impractical on the day. So I've shipped Meetup only.

## Why it needs ZenRows

Meetup's public "find events" page only **server-renders the first ~13 events** for a location. Everything after that loads as you scroll, and the page's own JavaScript fetches it from Meetup's internal search API. Here's what I got with a plain HTTP client:

| What I tried with plain HTTP | What happened (2026-12-04) |
|---|---|
| `GET /find/?location=gb--london&source=EVENTS` | 200, but **13 events**. That's all the server-rendered HTML has. |
| The same with `&page=2` and `&page=3` | **The same 13 events.** Meetup ignores the parameter. |
| `POST /gql2` (`eventSearch`, the page's own API) | **403.** This is also what broke the original meetup-map discovery worker. |
| The same `POST` through ZenRows' residential proxies | Still 403. It isn't an IP block, so I didn't try to fight it. |
| **ZenRows Browser:** load the public page and scroll it like a person | **349 upcoming London events.** The page's own search calls succeed inside a real browser. |

So this job genuinely needs a browser, and ZenRows Browser gives me one without running a headless Chrome fleet. The scraper connects with Playwright over CDP, scrolls each UK area until Meetup says there's nothing left (`hasNextPage: false`), and reads the events out of the JSON responses the page receives. That's sturdier than parsing the DOM, and it gets me the venue, group, timezone and RSVP count for free.

**Couldn't you just run Playwright yourself?** For one city on a laptop, probably. I didn't test it, and Meetup's public page isn't bot-protected the way G2 is. What ZenRows Browser adds is the hosting: the same code runs from CI or a server without me installing or patching Chrome, it scales to parallel sessions with one API key, and when a target does start blocking, the escalation to ZenRows Fetch is already wired in. I think that's the honest pitch for this kind of job: hosted browsers when you need them, not unblocking for its own sake.

Anything that doesn't need a browser doesn't get one. Luma's pages answer plain HTTP, so Luma costs nothing. If a plain request ever comes back bot-blocked (401, 403 or a challenge page), it escalates to ZenRows Fetch with UK residential proxies, and the run summary counts every escalation and what it cost.

## Quickstart (under 5 minutes)

**ZenRows Browser needs a paid ZenRows plan.** On the Free plan, `--no-browser` still runs, with about 13 events per area. You'll also need [uv](https://docs.astral.sh/uv/) and a ZenRows API key.

```bash
git clone https://github.com/hevansDev/uk-events && cd uk-events
cp .env.example .env            # paste your ZENROWS_API_KEY
uv run uk-events --cities 3     # London, Birmingham, Manchester + Luma
```

There's no local browser to install, because Playwright connects to ZenRows' cloud browser. Then open `data/events.csv`.

| Flag | Default | What it does |
|---|---|---|
| `--cities N` | all 40 | the first N UK areas in [`cities.py`](ukevents/cities.py), biggest first, 25-mile radius each |
| `--sources` | `meetup,luma` | run one source or both. Each writes `events-<source>.jsonl`, and the combined CSV is rebuilt from all of them, so you can re-run one on its own. |
| `--budget-credits N` | no cap | stop opening Browser sessions once this run has used N ZenRows credits. It checks your account before each area. |
| `--no-browser` | off | **free-plan mode:** plain HTTP only, so ~13 Meetup events per area instead of hundreds |
| `--sessions` | 3 | parallel ZenRows Browser sessions |
| `--max-scrolls` | 150 | a safety cap per area; normally Meetup's end-of-list signal stops it first |
| `--concurrency` | 2 | parallel plain HTTP requests |
| `--luma-calendars N` | all | limit the Luma calendar list, for quick tests |

### Free plan
On the Free plan, ZenRows Browser and `js_instructions` (scroll and click) are both refused with a 402 (`AUTH012` / `AUTH010`). `--no-browser` still runs, and it shows you exactly what you're missing: about 13 events per area.

## How it works

```
                ┌───────────── Meetup ─────────────┐   ┌──────────────── Luma ────────────────┐
 40 UK areas ─▶ │ ZenRows Browser (Playwright CDP) │   │ plain HTTP (backs off on 429;        │
                │  load /find?location=gb--<city>  │   │ ZenRows Fetch only on a bot block)   │
                │  scroll until hasNextPage=false  │   │  • London discover place → its JSON  │
                │  read the page's own gql2 JSON   │   │  • ~770 calendars from the public    │
                └───────────────┬──────────────────┘   │    notanotherpizza/meetup-map list   │
                                │                      └──────────────────┬───────────────────┘
                                └──────────── dedupe · upcoming · UK only ┘
                                                    ▼
                      data/events-meetup.jsonl · events-luma.jsonl → events.csv · summary.json
```

**What counts as UK:**
- An in-person event, if the venue is in the UK.
- An online event, only if the group is UK-based: a Meetup group timezone of Europe/London, or a Luma calendar whose other events are in the UK.
- Meetup mixes online events from anywhere into its find pages, so when I can't tell, I drop the event.

**Output:** field names follow meetup-map's `EventRaw`/`VenueRaw` schema (`event_id`, `group_urlname`, `starts_at`, `is_online`, `rsvp_count`…). Every row also records `scrape_method` (`plain` / `zenrows_fetch` / `zenrows_browser`) and `found_via`, so you can see where each event came from.

## Decisions I made

- **Public pages only, and no private APIs called directly.** Meetup's `eventSearch` 403 is a deliberate access control. I don't spoof headers or replay cookies to get past it; I use the public page the way a visitor would. robots.txt allows `/find/`.
- **A 429 means slow down, not route around it.** When Luma started rate-limiting me, my first version escalated those requests to ZenRows proxies. That's dodging a rate limit, so I changed it. Now every worker pauses (Retry-After, or backoff of 5 s, 15 s, 45 s, 135 s), retries over plain HTTP, and stops asking Luma entirely after five give-ups in a row.
- **A browser only where a browser is the point.** Browser time is the expensive bit, at about 360 credits per Browser session-minute in the full run (13,096 credits across three parallel sessions in 12 minutes). Luma and the escalation path stay on plain HTTP or ZenRows Fetch, and `--budget-credits` stops a run from surprising whoever's paying.
- **Read the network, not the DOM.** Meetup's page receives clean JSON event objects, and capturing those beats brittle CSS selectors.
- **Stop when Meetup says stop.** My first version gave up after four scrolls with nothing new. That cut London to 88 events when the page was slow under load. Scrolling until `hasNextPage: false` gets 349.

## What went wrong along the way

1. **Meetup ignores `?page=`.** Pagination only exists as infinite scroll, which is the whole reason for the browser.
2. **The `eventSearch` 403.** The original project's discovery path is blocked for plain clients now, and residential proxies don't help.
3. **The Free-plan paywall.** Browser and `js_instructions` both return 402 on Free, and the pricing page doesn't make that obvious.
4. **Request interception stalls over remote CDP.** I wanted `page.route()` to skip images and save Browser bandwidth, but it hangs the session, so it's gone.
5. **Apollo `__ref` cycles.** Following event → group → event references looped forever until I tracked visited nodes.
6. **Browser sessions close after about 3 minutes.** London's longest run ended with `TargetClosedError`. Events captured before that are kept, and the area is marked `session_closed`.
7. **Luma rate-limited this machine for hours** after a few hundred quick calendar requests. Hence the backoff and the circuit breaker.
8. **`X-Request-Cost` has no unit.** It's the request's price in USD at your plan's rate, and nothing in the response tells you that.
9. **Norwich wouldn't load in ZenRows Browser** (`net::ERR_CERT_AUTHORITY_INVALID` on Meetup's own page). It's the only area that failed outright, and I haven't reproduced it yet.

## What I'd do next
- **Run it nightly with a diff:** "new UK events since yesterday", posted somewhere useful.
- **Better Meetup coverage:** Meetup's sitemap lists 17k UK `/find/gb--<city>/<topic>/` slices. I'd scroll only the ones with more than 13 events, to reach the long tail.
- **Luma beyond London:** Luma only publishes one UK discover place, so I'd crawl its sitemap to find UK calendars automatically instead of relying on a seed list. I'd crawl it slowly.
- **Eventbrite as a third source:** its public UK listings answer plain HTTP today.
- **An MCP tool,** so a coding agent can ask "what's on in Leeds next week?".

## Licence
MIT © Hugh Evans. Event data belongs to its organisers and platforms, so use it in line with Meetup's and Luma's terms.
