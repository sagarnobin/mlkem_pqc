"""Checks every reading before it joins the batch.

The gateway decrypts each reading and checks it, so a meter cannot push a value the
database would refuse, a timestamp from next week, or the same second twice.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta

from pqc_common.models import Reading
from pqc_common.protocol import Reason
from pqc_common.timeutil import parse_iso


class SeenTimestamps:
    """Remembers the recent (sensor_id, timestamp) keys of one meter, with a bounded size."""

    def __init__(self, window: int) -> None:
        self._order: deque[datetime] = deque(maxlen=window)
        self._set: set[datetime] = set()

    def add(self, timestamp: datetime) -> None:
        if len(self._order) == self._order.maxlen and self._order:
            self._set.discard(self._order[0])
        self._order.append(timestamp)
        self._set.add(timestamp)

    def __contains__(self, timestamp: datetime) -> bool:
        return timestamp in self._set


def validate_reading(
    record: dict,
    *,
    device_id: str,
    now: datetime,
    seen: SeenTimestamps,
    value_min: float,
    value_max: float,
    max_clock_skew: float,
    max_age: float,
) -> tuple[Reading | None, str | None]:
    """Return (reading, None) when it is good, or (None, reason) when it is not."""
    try:
        sensor_id = str(record["sensor_id"])
        timestamp = parse_iso(str(record["timestamp"]))
        value = float(record["value"])
        delayed = bool(record.get("delayed", False))
    except (KeyError, TypeError, ValueError):
        return None, Reason.PROTOCOL_ERROR

    if sensor_id != device_id:
        # The session proves who the meter is, so a mismatch is the meter claiming someone else.
        return None, Reason.WRONG_SENSOR_ID
    if not value_min <= value <= value_max:
        return None, Reason.VALUE_OUT_OF_RANGE
    if timestamp > now + timedelta(seconds=max_clock_skew):
        return None, Reason.TIMESTAMP_OUT_OF_RANGE
    if timestamp < now - timedelta(seconds=max_age):
        return None, Reason.TIMESTAMP_OUT_OF_RANGE
    if timestamp in seen:
        return None, Reason.DUPLICATE_READING

    seen.add(timestamp)
    return Reading(sensor_id=sensor_id, timestamp=timestamp, value=round(value, 1), delayed=delayed), None
