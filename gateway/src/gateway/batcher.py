"""Groups one second of readings into one table and hands it to the uplink.

Every batch carries the full device table as well, 15 small rows, so the dashboard's
status view is correct even if it misses an event.
"""
from __future__ import annotations

import asyncio
import logging
import time

from gateway.config import GatewayConfig
from gateway.state import GatewayState
from gateway.uplink import Uplink

log = logging.getLogger("gateway.batcher")


class Batcher:
    def __init__(self, config: GatewayConfig, state: GatewayState, uplink: Uplink) -> None:
        self.config = config
        self.state = state
        self.uplink = uplink
        self.sequence = 0

    async def run(self) -> None:
        interval = self.config.batch_interval
        while True:
            await asyncio.sleep(interval - (time.time() % interval) + 0.05)
            self.sequence += 1
            batch = self.state.build_batch(self.sequence)
            batch.gateway_buffer_held = len(self.uplink.buffer)
            await self.uplink.submit(batch)
            if self.sequence % 10 == 0:
                log.info("%s · %s · %s", batch.summary(), self.state.summary(), self.uplink.status())
