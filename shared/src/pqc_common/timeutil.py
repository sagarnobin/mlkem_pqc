"""UTC time formatting. One place, so the edge, gateway and cloud agree on the wire format."""
from __future__ import annotations

from datetime import datetime, timezone


def now() -> datetime:
    return datetime.now(timezone.utc)


def now_second() -> datetime:
    """The current UTC second. Readings are keyed by (sensor_id, timestamp) at this resolution."""
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(value: datetime) -> str:
    """ISO 8601 in UTC with a Z suffix, e.g. 2026-11-09T17:47:03.512000Z."""
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def iso_second(value: datetime) -> str:
    """ISO 8601 UTC at one-second resolution, e.g. 2026-11-09T17:47:03Z."""
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
