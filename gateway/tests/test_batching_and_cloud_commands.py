"""The two things the cloud relies on the gateway for: a batch every second, and commands.

The batcher is checked twice. Once with the clock taken out, so every assertion is exact,
and once with a real fleet of 15 over real sockets on the real clock. The last test sends a
command the way FastAPI does, down the gateway's own ML-KEM session, and watches a meter
move from classical to pure ML-KEM in the batches that come back up.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import statistics
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import websockets

from pqc_common.crypto import Identity, ensure_pki, load_identity
from pqc_common.models import Batch, CryptoMode, Reading
from pqc_common.protocol import ChannelClosed, ProtocolError, Reason, WebSocketChannel, server_handshake
from pqc_common.protocol.messages import BATCH, COMMAND
from pqc_common.timeutil import iso_second

from edge.config import EdgeConfig
from edge.fleet import Fleet
from gateway import batcher as batcher_module
from gateway.batcher import Batcher
from gateway.config import GatewayConfig
from gateway.meter_server import MeterServer
from gateway.state import GatewayState
from gateway.uplink import Uplink

FLEET = [f"METER-{i:03d}" for i in range(1, 16)]


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


async def until(predicate, timeout: float = 20.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.1)
    return predicate()


class RecordingUplink:
    """Takes the place of the cloud link and keeps what the batcher hands it."""

    def __init__(self) -> None:
        self.buffer: list[Batch] = []  # the batcher reports its length in every batch
        self.batches: list[Batch] = []
        self.arrived: list[float] = []

    async def submit(self, batch: Batch) -> None:
        self.batches.append(batch)
        self.arrived.append(asyncio.get_running_loop().time())

    def status(self) -> str:
        return "recording"


def on_the_wire(batch: Batch) -> dict:
    """The batch as FastAPI receives it: through JSON and back."""
    return json.loads(json.dumps(batch.to_dict()))


@contextlib.asynccontextmanager
async def running_gateway(pki: Path, *, meters: int, cloud_url: str | None = None):
    """A real fleet and a real gateway. With a cloud_url the real uplink dials it."""
    port = free_port()
    ensure_pki(pki, FLEET[:meters] + ["GATEWAY", "FASTAPI"])

    config = GatewayConfig(listen_port=port, pki_root=pki, cloud_url=cloud_url or "", reconnect_delay=0.2)
    state = GatewayState(config)
    identity = load_identity(pki, "GATEWAY")
    server = MeterServer(config, state, identity)
    uplink = Uplink(config, state, identity) if cloud_url else RecordingUplink()
    batcher = Batcher(config, state, uplink)
    fleet = Fleet(
        EdgeConfig(gateway_port=port, fleet_size=meters, pki_root=pki, seed=11,
                   reconnect_delay=0.5, reconnect_delay_max=1.0)
    )

    tasks = [
        asyncio.create_task(server.run(), name="server"),
        asyncio.create_task(fleet.run(), name="fleet"),
        asyncio.create_task(batcher.run(), name="batcher"),
    ]
    if cloud_url:
        tasks.append(asyncio.create_task(uplink.run(), name="uplink"))
    try:
        yield fleet, state, uplink
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await fleet.shutdown()


# ------------------------------------------------------------------ the batcher


class Ticker:
    """Stands in for the batcher's sleep, so the test decides when a second has passed."""

    def __init__(self) -> None:
        self.waits: list[float] = []
        self._gate: asyncio.Queue = asyncio.Queue()

    async def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        await self._gate.get()

    def tick(self) -> None:
        self._gate.put_nowait(None)


def test_each_tick_sends_that_seconds_fifteen_readings_as_one_json_array(monkeypatch) -> None:
    async def scenario() -> None:
        config = GatewayConfig()
        state = GatewayState(config)
        uplink = RecordingUplink()
        ticker = Ticker()
        # The batcher only ever sleeps, so swapping its asyncio for the ticker removes the
        # clock and nothing else. Everything below is exact, with no timing to get lucky on.
        monkeypatch.setattr(batcher_module, "asyncio", SimpleNamespace(sleep=ticker.sleep))
        task = asyncio.create_task(Batcher(config, state, uplink).run())

        async def next_batch() -> dict:
            sent = len(uplink.batches)
            ticker.tick()
            assert await until(lambda: len(uplink.batches) == sent + 1, timeout=2.0)
            return on_the_wire(uplink.batches[-1])

        try:
            start = datetime(2026, 11, 16, 12, 0, 0, tzinfo=timezone.utc)
            for second in range(3):
                timestamp = start + timedelta(seconds=second)
                for index, meter in enumerate(FLEET):
                    state.add_reading(Reading(sensor_id=meter, timestamp=timestamp, value=200.0 + index))

                batch = await next_batch()
                assert batch["type"] == "batch"
                assert batch["sequence"] == second + 1

                # One array, 15 entries, one per meter, all for the second just ended.
                readings = batch["readings"]
                assert isinstance(readings, list)
                assert len(readings) == 15
                assert sorted(r["sensor_id"] for r in readings) == FLEET
                assert {r["timestamp"] for r in readings} == {iso_second(timestamp)}
                assert all(set(r) == {"sensor_id", "timestamp", "value", "delayed"} for r in readings)

                # The device table rides along, one row per meter.
                assert sorted(d["device_id"] for d in batch["devices"]) == FLEET

            # A second with no readings still produces a batch, and nothing is sent twice.
            quiet = await next_batch()
            assert quiet["sequence"] == 4
            assert quiet["readings"] == []
            assert len(quiet["devices"]) == 15

            # It asks to wake just after the next whole second, never further away than that.
            assert len(ticker.waits) == 5
            assert all(0.0 < wait <= config.batch_interval + 0.05 for wait in ticker.waits)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_a_fleet_of_fifteen_fills_one_batch_a_second(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with running_gateway(tmp_path, meters=15) as (fleet, state, uplink):
            assert await until(lambda: len(state.connected) == 15), "all 15 meters should connect"
            # A cold start can buffer a meter's first reading, because the first tick can land
            # before its handshake finishes. Let those drain, then measure the steady state.
            assert await until(lambda: all(len(m.buffer) == 0 for m in fleet.meters.values()))
            settled = len(uplink.batches) + 2
            assert await until(lambda: len(uplink.batches) >= settled + 6)

            window = uplink.batches[settled:settled + 6]
            arrived = uplink.arrived[settled:settled + 6]
            batches = [on_the_wire(batch) for batch in window]

            # One batch a second, in order.
            assert [b["sequence"] for b in batches] == list(range(batches[0]["sequence"], batches[0]["sequence"] + 6))
            gaps = [later - earlier for earlier, later in zip(arrived, arrived[1:])]
            assert all(0.75 <= gap <= 1.25 for gap in gaps), gaps

            # Each one carries the whole fleet's readings as a single array.
            assert all(isinstance(b["readings"], list) for b in batches)
            assert statistics.median(len(b["readings"]) for b in batches) == 15
            assert all(len(b["devices"]) == 15 for b in batches)
            assert not any(b["rejected_readings"] for b in batches)

            readings = [r for b in batches for r in b["readings"]]
            assert not any(r["delayed"] for r in readings)
            assert len({(r["sensor_id"], r["timestamp"]) for r in readings}) == len(readings)

            # Nothing is lost between batches: every meter's seconds run on without a gap.
            seconds: dict[str, list[datetime]] = {meter: [] for meter in FLEET}
            for reading in readings:
                seconds[reading["sensor_id"]].append(datetime.fromisoformat(reading["timestamp"].replace("Z", "+00:00")))
            for meter, stamps in seconds.items():
                assert stamps, f"{meter} sent nothing"
                assert stamps == sorted(stamps)
                steps = {(later - earlier).total_seconds() for earlier, later in zip(stamps, stamps[1:])}
                assert steps <= {1.0}, f"{meter} skipped or repeated a second"

            # So every second the whole window covers holds exactly 15 readings, one per
            # meter. The first and last second are left out on purpose: a batch is cut by
            # arrival time, so a reading can land one batch either side of its neighbours.
            first = max(stamps[0] for stamps in seconds.values())
            last = min(stamps[-1] for stamps in seconds.values())
            covered = int((last - first).total_seconds()) + 1
            assert covered >= 3
            per_second: dict[str, list[str]] = {}
            for reading in readings:
                per_second.setdefault(reading["timestamp"], []).append(reading["sensor_id"])
            for offset in range(covered):
                stamp = iso_second(first + timedelta(seconds=offset))
                assert sorted(per_second[stamp]) == FLEET, stamp

    asyncio.run(scenario())


# ------------------------------------------------------- commands from the cloud


class StubCloud:
    """What FastAPI does on /ws/gateway as far as the gateway can tell.

    The server half of the handshake, then batches up and commands down the same session.
    """

    def __init__(self, identity: Identity) -> None:
        self.identity = identity
        self.batches: list[dict] = []
        self.mode: CryptoMode | None = None
        self.peer_id: str | None = None
        self._session = None
        self._channel: WebSocketChannel | None = None

    async def handle(self, websocket) -> None:
        channel = WebSocketChannel(websocket, peer="gateway")
        outcome = await server_handshake(
            channel, self.identity,
            choose_mode=lambda offered, preferred, client: (CryptoMode(preferred), None),
        )
        self.mode, self.peer_id = outcome.mode_agreed, outcome.peer_id
        self._session, self._channel = outcome.session, channel
        with contextlib.suppress(ChannelClosed, ProtocolError):
            while True:
                message = await outcome.session.recv(channel)
                if message.get("type") == BATCH:
                    self.batches.append(message)

    @property
    def connected(self) -> bool:
        return self._session is not None

    async def command(self, target: str, command: str, params: dict) -> None:
        await self._session.send(self._channel, {
            "type": COMMAND, "command_id": str(uuid.uuid4()),
            "target": target, "command": command, "params": params,
        })

    def device(self, device_id: str) -> dict | None:
        """The meter's row in the newest batch, which is what a dashboard would show."""
        for batch in reversed(self.batches):
            for device in batch["devices"]:
                if device["device_id"] == device_id:
                    return device
        return None

    def events(self, table: str) -> list[dict]:
        return [event for batch in self.batches for event in batch[table]]


def test_a_command_from_the_cloud_moves_a_meter_from_classical_to_pq_only(tmp_path: Path) -> None:
    async def scenario() -> None:
        ensure_pki(tmp_path, ["GATEWAY", "FASTAPI"])
        cloud = StubCloud(load_identity(tmp_path, "FASTAPI"))

        async with websockets.serve(cloud.handle, "127.0.0.1", 0, max_size=16 * 1024 * 1024) as listener:
            url = f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}/ws/gateway"
            async with running_gateway(tmp_path, meters=2, cloud_url=url):
                # The gateway's own link is authenticated and runs at the top of the ladder.
                assert await until(lambda: cloud.connected), "the gateway should dial the cloud"
                assert (cloud.peer_id, cloud.mode) == ("GATEWAY", CryptoMode.pq_only)

                def meter(device_id: str = "METER-001") -> dict:
                    return cloud.device(device_id) or {}

                # Both meters arrive classical, as every meter starts.
                assert await until(lambda: meter().get("status") == "online" and meter("METER-002").get("status") == "online")
                assert meter()["current_mode"] == "classical"
                old_session = meter()["session_id"]

                await cloud.command("METER-001", "request_migration", {"to_mode": "pq_only"})

                # The toggle shows up where a dashboard reads it: the device table.
                assert await until(lambda: meter().get("current_mode") == "pq_only"), "the meter should reach pq_only"
                assert await until(lambda: meter().get("status") == "online")
                new_session = meter()["session_id"]
                assert new_session and new_session != old_session
                assert meter()["target_mode"] == "pq_only"

                # It was a migration, and it succeeded.
                assert await until(lambda: any(m["device_id"] == "METER-001" for m in cloud.events("migration_events")))
                migration = next(m for m in cloud.events("migration_events") if m["device_id"] == "METER-001")
                assert (migration["from_mode"], migration["to_mode"], migration["success"]) == ("classical", "pq_only", True)

                # A fresh ML-KEM handshake made the new session, and the old one closed for
                # that reason and no other.
                handshake = next(h for h in cloud.events("handshake_events") if h["session_id"] == new_session)
                assert handshake["success"] and handshake["mode_agreed"] == "pq_only"
                assert handshake["modes_offered"] == ["classical", "hybrid", "pq_only"]
                sessions = cloud.events("sessions")
                opened = next(s for s in sessions if s["session_id"] == new_session)
                assert (opened["participant_a"], opened["mode"], opened["ended_at"]) == ("METER-001", "pq_only", None)
                assert await until(lambda: any(
                    s["session_id"] == old_session and s["ended_at"] for s in cloud.events("sessions")))
                closed = next(s for s in cloud.events("sessions") if s["session_id"] == old_session and s["ended_at"])
                assert closed["end_reason"] == Reason.MIGRATION

                # Only the meter that was asked moved, and its readings keep coming.
                assert meter("METER-002")["current_mode"] == "classical"
                seen = len(cloud.batches)
                assert await until(lambda: sum(
                    1 for batch in cloud.batches[seen:] for r in batch["readings"] if r["sensor_id"] == "METER-001") >= 2)

    asyncio.run(scenario())
