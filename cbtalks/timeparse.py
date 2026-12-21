from __future__ import annotations

import email.utils
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from .models import Published


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception as exc:  # ZoneInfoNotFoundError on Windows without tzdata
        raise RuntimeError(
            f"time zone {name!r} is unavailable; install the tzdata package (pip install tzdata)"
        ) from exc


def from_instant(instant: datetime, source_tz: str, provenance: str) -> Published:
    """An upstream timestamp with an explicit zone.

    A value at exactly local midnight is treated as a date, not a time: banks
    often stamp date-only entries with 00:00, and turning a date into midnight
    would invent a publication clock.
    """
    if instant.tzinfo is None:
        raise ValueError("instant must carry its zone")
    local = instant.astimezone(zone(source_tz))
    if (local.hour, local.minute, local.second) == (0, 0, 0):
        return Published(
            at=None,
            local_date=local.date(),
            precision="date",
            provenance=f"{provenance}; local midnight read as a date only",
        )
    precision = "second" if local.second else "minute"
    return Published(
        at=instant.astimezone(timezone.utc),
        local_date=local.date(),
        precision=precision,
        provenance=provenance,
    )


def from_wall_time(wall: datetime, source_tz: str, provenance: str) -> Published:
    """A local clock reading from a page that states no zone of its own."""
    if wall.tzinfo is not None:
        raise ValueError("wall time must be naive")
    return from_instant(wall.replace(tzinfo=zone(source_tz)), source_tz, provenance)


def from_date(day: date, provenance: str) -> Published:
    return Published(at=None, local_date=day, precision="date", provenance=provenance)


def rfc822(value: str, source_tz: str, provenance: str) -> Published:
    """An RSS pubDate. A missing or "-0000" zone means the zone is unknown."""
    value = (value or "").strip()
    if not value:
        return Published(provenance=f"{provenance}: empty")
    parsed = email.utils.parsedate_to_datetime(value)
    if parsed.tzinfo is None:
        # parsedate_to_datetime returns a naive value for "-0000": the
        # producer declared that it does not know the zone.
        return from_date(parsed.date(), f"{provenance}: no zone given, date only")
    return from_instant(parsed, source_tz, provenance)


def iso(value: str, source_tz: str, provenance: str) -> Published:
    """An ISO 8601 timestamp. Without an offset the zone is unknown: date only."""
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return from_date(parsed.date(), f"{provenance}: no zone given, date only")
    return from_instant(parsed, source_tz, provenance)
