"""The device object. Fifteen of these live in one process, each with its own state and keys.

A meter holds the four attributes the spec names (crypto capability, current mode,
firmware version, status), its reading buffer, and the switches the simulator controls
flip. It does no I/O: the link owns the socket, the fleet owns the clock.
"""
from __future__ import annotations

import asyncio
import random
from datetime import datetime

from pqc_common.models import CryptoMode, DeviceState, DeviceStatus, Reading, modes_up_to
from pqc_common.timeutil import now

from edge.buffer import ReadingBuffer
from edge.config import EdgeConfig


class Meter:
    def __init__(self, device_id: str, display_name: str | None, config: EdgeConfig) -> None:
        self.device_id = device_id
        self.display_name = display_name
        self.config = config
        self.firmware_version = config.firmware_version

        # Crypto capability is fixed unless the firmware changes. All 15 can do ML-KEM.
        self.ml_kem_capable = True
        self.current_mode = CryptoMode.classical  # every meter starts classical
        self.target_mode = CryptoMode.classical
        self.status = DeviceStatus.offline

        # Simulator switches.
        self.running = True
        self.forced_legacy = False
        self.outage = False
        self.fail_next_kem: str | None = None

        self.buffer = ReadingBuffer(config.buffer_capacity)
        self.outbound: asyncio.Queue[Reading] = asyncio.Queue()
        self.link_up = False
        self.session_id: str | None = None
        self.next_renewal_at: datetime | None = None
        # Who asked for the next renewal: the hourly timer, or an operator's "renew now".
        self.renewal_trigger = "scheduled"
        self.last_reading_at: datetime | None = None
        self.readings_generated = 0
        self.readings_sent = 0
        self.delayed_sent = 0
        self.last_reason: str | None = None  # why the last session ended or fell back

        seed = None if config.seed is None else config.seed + int(device_id.split("-")[-1])
        self._rng = random.Random(seed)
        self._wake = asyncio.Event()  # the link waits on this when the meter is stopped
        if self.running:
            self._wake.set()

    # ---------------------------------------------------------------- readings

    def generate(self, timestamp: datetime) -> Reading:
        """One reading at this second: uniform 200.0 to 300.0 watts, one decimal."""
        value = round(self._rng.uniform(self.config.value_min, self.config.value_max), 1)
        self.readings_generated += 1
        self.last_reading_at = timestamp
        return Reading(sensor_id=self.device_id, timestamp=timestamp, value=value, delayed=False)

    def tick(self, timestamp: datetime) -> None:
        """Called once a second by the fleet clock. Readings keep coming while the link is down."""
        if not self.running:
            return
        reading = self.generate(timestamp)
        if self.link_up:
            self.outbound.put_nowait(reading)
        else:
            self.buffer.add(reading)

    def requeue(self, readings: list[Reading]) -> None:
        """Readings that were about to be sent when the link dropped. They go back to the buffer."""
        for reading in readings:
            self.buffer.add(reading)

    def drain_outbound(self) -> list[Reading]:
        out = []
        while True:
            try:
                out.append(self.outbound.get_nowait())
            except asyncio.QueueEmpty:
                return out

    # ------------------------------------------------------------------- modes

    def effective_target(self) -> CryptoMode:
        """What the meter will ask for next. Force legacy pins it to classical."""
        return CryptoMode.classical if self.forced_legacy else self.target_mode

    def offered_modes(self) -> list[str]:
        """The modes the meter offers, weakest first. Signed as part of the handshake."""
        return modes_up_to(self.effective_target())

    # ------------------------------------------------------------------ control

    def start(self) -> None:
        self.running = True
        self._wake.set()

    def stop(self) -> None:
        self.running = False
        self.status = DeviceStatus.offline
        self._wake.clear()

    async def wait_until_running(self) -> None:
        await self._wake.wait()

    def take_kem_failure(self) -> str | None:
        """Read and clear the one-shot ML-KEM failure injection."""
        reason, self.fail_next_kem = self.fail_next_kem, None
        return reason

    # -------------------------------------------------------------------- view

    def state(self) -> DeviceState:
        return DeviceState(
            device_id=self.device_id,
            display_name=self.display_name,
            firmware_version=self.firmware_version,
            status=self.status,
            current_mode=self.current_mode,
            target_mode=self.target_mode,
            ml_kem_capable=self.ml_kem_capable,
            buffer_held=len(self.buffer),
            next_renewal_at=self.next_renewal_at,
            session_id=self.session_id,
            last_reading_at=self.last_reading_at,
        )

    def summary(self) -> dict:
        return {
            "device_id": self.device_id,
            "name": self.display_name,
            "status": self.status.value,
            "mode": self.current_mode.value,
            "target": self.target_mode.value,
            "buffer": len(self.buffer),
            "dropped": self.buffer.dropped,
            "sent": self.readings_sent,
            "delayed": self.delayed_sent,
            "running": self.running,
            "outage": self.outage,
            "legacy": self.forced_legacy,
            "renewal_in": (
                int((self.next_renewal_at - now()).total_seconds()) if self.next_renewal_at else None
            ),
            "reason": self.last_reason,
        }
