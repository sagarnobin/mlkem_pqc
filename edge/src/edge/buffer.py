"""The meter's local buffer for when the gateway is unreachable.

One hour of readings (3,600), drop the oldest when full, send oldest first after a
reconnect. Everything that passes through here is marked delayed, which is how the
dashboard can show catch-up traffic instead of hiding it.
"""
from __future__ import annotations

from collections import deque
from dataclasses import replace

from pqc_common.models import Reading


class ReadingBuffer:
    def __init__(self, capacity: int = 3600) -> None:
        if capacity < 1:
            raise ValueError("buffer capacity must be at least one reading")
        self.capacity = capacity
        self._items: deque[Reading] = deque(maxlen=capacity)
        self.dropped = 0  # readings lost because the buffer was full

    def add(self, reading: Reading) -> None:
        """Hold a reading, marked delayed. Drops the oldest one when already full."""
        if len(self._items) == self.capacity:
            self.dropped += 1
        self._items.append(reading if reading.delayed else replace(reading, delayed=True))

    def take(self, limit: int) -> list[Reading]:
        """Up to `limit` readings, oldest first, removed from the buffer."""
        out = []
        while self._items and len(out) < limit:
            out.append(self._items.popleft())
        return out

    def peek_oldest(self) -> Reading | None:
        return self._items[0] if self._items else None

    def clear(self) -> None:
        self._items.clear()

    @property
    def is_full(self) -> bool:
        return len(self._items) == self.capacity

    def __len__(self) -> int:
        return len(self._items)
