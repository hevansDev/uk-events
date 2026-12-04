"""HTTP fetching: plain first, ZenRows only when the plain request is blocked.

A 429 (rate limit) is *not* a block. It's the site asking us to slow down, so every
worker pauses for Retry-After (or an exponential backoff) and retries plain. Routing
around a rate limit through other IPs would be evading it, so we never do that.

Most public Meetup and Luma pages answer a plain client today, so paying for every
request would be waste. A request "escalates" to ZenRows Fetch (premium UK proxies)
only when the plain response looks blocked. Every request is counted so the run
summary shows exactly what ZenRows was used for and what it cost.
"""
from __future__ import annotations

import asyncio
import os
import random
from dataclasses import dataclass, field

import httpx

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
HEADERS = {"User-Agent": UA, "Accept-Language": "en-GB,en;q=0.9",
           "Accept": "text/html,application/json;q=0.9,*/*;q=0.8"}
BLOCK_STATUS = {401, 403, 407}          # bot blocks: escalate to ZenRows
RATE_LIMIT_STATUS = {429, 503}           # slow down: back off, retry plain
MAX_BACKOFFS = 4
TRIP_AFTER = 5                           # consecutive give-ups before we stop asking
ACCOUNT_URL = "https://api.zenrows.com/v1/subscriptions/self/details"
BLOCK_MARKERS = ("Just a moment", "cf-chl", "captcha", "Access denied", "Pardon Our Interruption")
ZENROWS_URL = "https://api.zenrows.com/v1/"


@dataclass
class FetchStats:
    plain_ok: int = 0
    escalated: int = 0
    zenrows_ok: int = 0
    failed: int = 0
    zenrows_usd: float = 0.0              # X-Request-Cost is the request's price in USD
    rate_limited: int = 0
    tripped: bool = False                 # site kept rate-limiting us, so we stopped
    backoff_seconds: float = 0.0
    escalation_reasons: dict[str, int] = field(default_factory=dict)


class Fetcher:
    def __init__(self, concurrency: int = 2, polite_delay: float = 0.8,
                 zenrows_key: str | None = None, force_zenrows: bool = False):
        self.client = httpx.AsyncClient(headers=HEADERS, follow_redirects=True, timeout=30)
        self.sem = asyncio.Semaphore(concurrency)
        self.delay = polite_delay
        self.key = zenrows_key or os.environ.get("ZENROWS_API_KEY")
        self.force = force_zenrows
        self.stats = FetchStats()
        self.cool_until = 0.0                 # shared pause after a 429, across all workers
        self.consecutive_giveups = 0

    async def close(self) -> None:
        await self.client.aclose()

    @staticmethod
    def _blocked(resp: httpx.Response, expect: str | None) -> str | None:
        if resp.status_code in BLOCK_STATUS:
            return f"http_{resp.status_code}"
        head = resp.text[:4000]
        for m in BLOCK_MARKERS:
            if m.lower() in head.lower():
                return f"marker:{m}"
        if expect and expect not in resp.text:
            return f"missing:{expect}"
        return None

    async def get(self, url: str, *, expect: str | None = None, params: dict | None = None) -> str | None:
        """Return the body, or None if both plain and ZenRows failed.

        `expect` is a string the real page always contains (e.g. "__NEXT_DATA__").
        A 200 without it is treated as blocked, which catches soft blocks.
        """
        if self.stats.tripped:
            return None
        async with self.sem:
            if self.stats.tripped:
                return None
            await asyncio.sleep(self.delay * (0.5 + random.random()))
            reason = "forced"
            if not self.force:
                try:
                    r = await self._polite_get(url, params)
                    if r.status_code == 404:
                        return None
                    if r.status_code in RATE_LIMIT_STATUS:
                        # Still rate limited after backing off: give up on this URL, and stop
                        # the whole source if it keeps happening.
                        self.stats.failed += 1
                        self.consecutive_giveups += 1
                        if self.consecutive_giveups >= TRIP_AFTER:
                            self.stats.tripped = True
                        return None
                    self.consecutive_giveups = 0
                    reason = self._blocked(r, expect)
                    if reason is None:
                        self.stats.plain_ok += 1
                        return r.text
                except httpx.HTTPError as e:
                    reason = type(e).__name__
            return await self._zenrows(str(httpx.URL(url, params=params)), reason, expect)

    async def _polite_get(self, url: str, params: dict | None) -> httpx.Response:
        loop = asyncio.get_running_loop()
        for attempt in range(MAX_BACKOFFS + 1):
            wait = self.cool_until - loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
            r = await self.client.get(url, params=params)
            if r.status_code not in RATE_LIMIT_STATUS or attempt == MAX_BACKOFFS:
                return r
            self.stats.rate_limited += 1
            try:
                pause = float(r.headers.get("Retry-After", ""))
            except ValueError:
                pause = 5 * 3 ** attempt            # 5s, 15s, 45s, 135s
            self.stats.backoff_seconds += pause
            self.cool_until = max(self.cool_until, loop.time() + pause)
        return r

    async def _zenrows(self, url: str, reason: str, expect: str | None) -> str | None:
        self.stats.escalation_reasons[reason] = self.stats.escalation_reasons.get(reason, 0) + 1
        if not self.key:
            self.stats.failed += 1
            return None
        self.stats.escalated += 1
        try:
            r = await self.client.get(ZENROWS_URL, timeout=120, params={
                "apikey": self.key, "url": url, "premium_proxy": "true", "proxy_country": "gb"})
            self.stats.zenrows_usd += float(r.headers.get("X-Request-Cost", 0) or 0)
            if r.status_code == 200 and (not expect or expect in r.text):
                self.stats.zenrows_ok += 1
                return r.text
        except httpx.HTTPError:
            pass
        self.stats.failed += 1
        return None


def zenrows_credits_used(key: str | None = None) -> float | None:
    """Credits used so far this billing period, from the ZenRows account endpoint."""
    key = key or os.environ.get("ZENROWS_API_KEY")
    if not key:
        return None
    try:
        r = httpx.get(ACCOUNT_URL, headers={"X-API-Key": key}, timeout=20)
        return float(r.json()["usage_credits"])
    except Exception:
        return None
