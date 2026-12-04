"""One flat event record for both platforms.

Field names follow meetup-map's EventRaw/VenueRaw/GroupRaw so the output can be loaded
straight into the search.notanother.pizza pipeline.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone


@dataclass
class Event:
    platform: str                    # "meetup" | "luma"
    event_id: str
    title: str
    event_url: str
    starts_at: str | None            # ISO 8601, UTC
    ends_at: str | None = None
    is_online: bool = False
    group_urlname: str | None = None
    group_name: str | None = None
    group_timezone: str | None = None   # Meetup: "Europe/London" marks a UK group
    venue_name: str | None = None
    venue_address: str | None = None
    city: str | None = None
    country: str | None = None       # ISO-3166 alpha-2, lower case ("gb")
    lat: float | None = None
    lon: float | None = None
    rsvp_count: int | None = None
    found_via: str = ""              # which page or calendar surfaced it
    scrape_method: str = ""          # "plain" | "zenrows_fetch" | "zenrows_browser"
    scraped_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict:
        return asdict(self)


UK_NAMES = {"gb", "uk", "united kingdom", "england", "scotland", "wales", "northern ireland"}


def norm_country(value: str | None) -> str | None:
    if not value:
        return None
    v = value.strip().lower()
    return "gb" if v in UK_NAMES else v


def is_upcoming(starts_at: str | None, now: datetime | None = None) -> bool:
    if not starts_at:
        return False
    now = now or datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(starts_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt >= now
