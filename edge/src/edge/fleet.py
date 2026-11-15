"""The fleet: 15 device objects, one clock, one link each, in a single process.

The clock matters. All 15 meters produce their reading for the same second, which is why
the unique key has to be (sensor_id, timestamp) rather than the timestamp alone.
"""
from __future__ import annotations

import asyncio
import logging
import time

from pqc_common.crypto import Identity, ensure_pki, load_identity
from pqc_common.timeutil import now_second

from edge.config import EdgeConfig
from edge.controls import apply_control, resolve_device_id
from edge.link import MeterLink
from edge.meter import Meter

log = logging.getLogger("edge.fleet")


class Fleet:
    def __init__(self, config: EdgeConfig) -> None:
        self.config = config
        self.meters: dict[str, Meter] = {}
        self.links: dict[str, MeterLink] = {}
        self._identities: dict[str, Identity] = {}
        self._tasks: list[asyncio.Task] = []

        device_ids = config.device_ids()
        ensure_pki(config.pki_root, device_ids + [config.gateway_name])
        for index, device_id in enumerate(device_ids):
            meter = Meter(device_id, config.display_name(index), config)
            self.meters[device_id] = meter
            self._identities[device_id] = load_identity(config.pki_root, device_id)

    # ---------------------------------------------------------------------- run

    async def run(self) -> None:
        for device_id, meter in self.meters.items():
            link = MeterLink(meter, self.config, self._identities[device_id], self.apply_command)
            self.links[device_id] = link
            self._tasks.append(asyncio.create_task(link.run(), name=f"link-{device_id}"))
        self._tasks.append(asyncio.create_task(self._clock(), name="fleet-clock"))
        log.info("fleet of %d meters started, gateway %s:%d",
                 len(self.meters), self.config.gateway_host, self.config.gateway_port)
        await asyncio.gather(*self._tasks)

    async def shutdown(self) -> None:
        for link in self.links.values():
            await link.stop()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _clock(self) -> None:
        """One reading per meter per second, on the second, whatever the links are doing."""
        interval = self.config.reading_interval
        last: object = None
        while True:
            # Wake just after the next whole second, so every meter stamps the same second.
            await asyncio.sleep(interval - (time.time() % interval) + 0.01)
            timestamp = now_second()
            if timestamp == last:  # woke a hair early: do not emit the same second twice
                continue
            last = timestamp
            for meter in self.meters.values():
                meter.tick(timestamp)

    # ------------------------------------------------------------------ commands

    async def apply_command(self, target: str, command: str, params: dict, source: str = "local") -> dict:
        """One entry point for every control, whether typed here or sent from the cloud."""
        if command in ("list", "status"):
            return {"ok": True, "detail": "fleet status", "fleet": self.snapshot()}

        targets: list[str]
        if target in ("all", "ALL", "*"):
            targets = list(self.meters)
        else:
            try:
                targets = [resolve_device_id(str(target), list(self.meters))]
            except ValueError as exc:
                return {"ok": False, "detail": str(exc)}

        results = []
        for device_id in targets:
            outcome = apply_control(self.meters[device_id], command, params)
            results.append({"device_id": device_id, **outcome})
            log.info("control %s %s from %s: %s", command, device_id, source, outcome["detail"])

        if len(results) == 1:
            return results[0]
        failed = [r for r in results if not r["ok"]]
        return {
            "ok": not failed,
            "detail": f"{command} applied to {len(results) - len(failed)}/{len(results)} meters",
            "results": results,
        }

    # -------------------------------------------------------------------- views

    def snapshot(self) -> list[dict]:
        return [meter.summary() for meter in self.meters.values()]

    def table(self) -> str:
        header = f"{'METER':<11} {'NAME':<5} {'STATUS':<10} {'MODE':<10} {'TARGET':<10} {'BUF':>5} {'SENT':>7} {'DELAYED':>8}  NOTE"
        rows = [header, "-" * len(header)]
        for meter in self.meters.values():
            s = meter.summary()
            note = []
            if not s["running"]:
                note.append("stopped")
            if s["outage"]:
                note.append("outage")
            if s["legacy"]:
                note.append("forced legacy")
            if s["dropped"]:
                note.append(f"{s['dropped']} dropped")
            if s["reason"]:
                note.append(s["reason"])
            rows.append(
                f"{s['device_id']:<11} {s['name'] or '':<5} {s['status']:<10} {s['mode']:<10} "
                f"{s['target']:<10} {s['buffer']:>5} {s['sent']:>7} {s['delayed']:>8}  {', '.join(note)}"
            )
        online = sum(1 for m in self.meters.values() if m.status.value == "online")
        pq = sum(1 for m in self.meters.values() if m.current_mode.value == "pq_only")
        hybrid = sum(1 for m in self.meters.values() if m.current_mode.value == "hybrid")
        rows.append(f"\n{online}/{len(self.meters)} online · {pq} pure ML-KEM · {hybrid} hybrid")
        return "\n".join(rows)
