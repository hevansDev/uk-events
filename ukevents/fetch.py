"""HTTP fetching: plain first, ZenRows only when the plain request is blocked.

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
BLOCK_STATUS = {401, 403, 407, 429, 503}
BLOCK_MARKERS = ("Just a moment", "cf-chl", "captcha", "Access denied", "Pardon Our Interruption")
ZENROWS_URL = "https://api.zenrows.com/v1/"


@dataclass
class FetchStats:
    plain_ok: int = 0
    escalated: int = 0
    zenrows_ok: int = 0
    failed: int = 0
    zenrows_usd: float = 0.0              # X-Request-Cost is the request's price in USD
    escalation_reasons: dict[str, int] = field(default_factory=dict)


class Fetcher:
    def __init__(self, concurrency: int = 4, polite_delay: float = 0.4,
                 zenrows_key: str | None = None, force_zenrows: bool = False):
        self.client = httpx.AsyncClient(headers=HEADERS, follow_redirects=True, timeout=30)
        self.sem = asyncio.Semaphore(concurrency)
        self.delay = polite_delay
        self.key = zenrows_key or os.environ.get("ZENROWS_API_KEY")
        self.force = force_zenrows
        self.stats = FetchStats()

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
        async with self.sem:
            await asyncio.sleep(self.delay * (0.5 + random.random()))
            reason = "forced"
            if not self.force:
                try:
                    r = await self.client.get(url, params=params)
                    if r.status_code == 404:
                        return None
                    reason = self._blocked(r, expect)
                    if reason is None:
                        self.stats.plain_ok += 1
                        return r.text
                except httpx.HTTPError as e:
                    reason = type(e).__name__
            return await self._zenrows(str(httpx.URL(url, params=params)), reason, expect)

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
