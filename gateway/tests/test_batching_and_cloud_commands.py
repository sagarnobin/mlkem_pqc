"""The two things the cloud relies on the gateway for: a batch every second, and commands.

The batcher is checked twice. Once with the clock taken out, so every assertion is exact,
and once with a real fleet of 15 over real sockets on the real clock, in each of the three
modes. Then commands are sent the way FastAPI sends them, down the gateway's own ML-KEM
session: a meter is moved from classical to pure ML-KEM, walked up the ladder and back down
one step at a time, and refused a step down the policy forbids, all watched in the batches
that come back up. The last test reads the logs a toggle leaves behind.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import socket
import statistics
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import websockets

from pqc_common.crypto import Identity, ensure_pki, load_identity
from pqc_common.models import Batch, CryptoMode, Reading
from pqc_common.protocol import ChannelClosed, ProtocolError, Reason, WebSocketChannel, server_handshake
from pqc_common.protocol.messages import BATCH, COMMAND, POLICY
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
                assert all({"sensor_id", "timestamp", "value", "delayed"} <= set(r) for r in readings)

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


@pytest.mark.parametrize("mode", [CryptoMode.classical, CryptoMode.hybrid, CryptoMode.pq_only])
def test_a_fleet_of_fifteen_fills_one_batch_a_second(tmp_path: Path, mode: CryptoMode) -> None:
    async def scenario() -> None:
        async with running_gateway(tmp_path, meters=15) as (fleet, state, uplink):
            assert await until(lambda: len(state.connected) == 15), "all 15 meters should connect"
            if mode != CryptoMode.classical:
                # Every meter starts classical, so the other mode is reached the way an
                # operator reaches it: by toggling. Batching must not care which it is.
                result = await fleet.apply_command("all", "request_migration", {"to_mode": mode.value})
                assert result["ok"]
                assert await until(lambda: all(d.current_mode == mode for d in state.devices.values()))
                assert await until(lambda: len(state.connected) == 15)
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
            assert all(d["current_mode"] == mode.value and d["status"] == "online"
                       for b in batches for d in b["devices"])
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

    async def policy(self, values: dict) -> None:
        await self._session.send(self._channel, {"type": POLICY, "set_by": "test", "policy": values})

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

                # Only the meter that was asked moved, and readings keep coming from both: the
                # one now on ML-KEM and the one still on classical share the same batches.
                assert meter("METER-002")["current_mode"] == "classical"
                seen = len(cloud.batches)

                def readings_since(device_id: str) -> int:
                    return sum(1 for batch in cloud.batches[seen:] for r in batch["readings"]
                               if r["sensor_id"] == device_id and not r["delayed"])

                assert await until(lambda: readings_since("METER-001") >= 2 and readings_since("METER-002") >= 2)
                assert (meter()["current_mode"], meter("METER-002")["current_mode"]) == ("pq_only", "classical")

    asyncio.run(scenario())


def test_one_meter_walks_the_ladder_up_and_back_down_while_its_neighbour_stays_put(tmp_path: Path) -> None:
    ladder = ["hybrid", "pq_only", "hybrid", "classical"]
    rank = {"classical": 0, "hybrid": 1, "pq_only": 2}

    async def scenario() -> None:
        ensure_pki(tmp_path, ["GATEWAY", "FASTAPI"])
        cloud = StubCloud(load_identity(tmp_path, "FASTAPI"))

        async with websockets.serve(cloud.handle, "127.0.0.1", 0, max_size=16 * 1024 * 1024) as listener:
            url = f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}/ws/gateway"
            async with running_gateway(tmp_path, meters=2, cloud_url=url):
                def meter(device_id: str = "METER-001") -> dict:
                    return cloud.device(device_id) or {}

                def migrations() -> list[dict]:
                    return [m for m in cloud.events("migration_events") if m["device_id"] == "METER-001"]

                assert await until(lambda: meter().get("status") == "online" and meter("METER-002").get("status") == "online")
                neighbour_session = meter("METER-002")["session_id"]
                current = "classical"

                for step, target in enumerate(ladder, start=1):
                    old_session = meter()["session_id"]
                    await cloud.command("METER-001", "request_migration", {"to_mode": target})

                    # The meter, named by its ID, ends up in the mode it was asked for.
                    assert await until(lambda: meter().get("current_mode") == target and meter().get("status") == "online"), \
                        f"METER-001 should reach {target} from {current}"
                    new_session = meter()["session_id"]
                    assert new_session and new_session != old_session

                    # The attempt is reported: which meter, from where, to where, when, how it went.
                    assert await until(lambda: len(migrations()) == step)
                    report = migrations()[-1]
                    assert (report["from_mode"], report["to_mode"], report["resulting_mode"]) == (current, target, target)
                    assert (report["success"], report["failure_reason"]) == (True, None)
                    assert report["occurred_at"]

                    # The mode came from a fresh handshake on a new session, and the old one
                    # closed because of the migration and nothing else.
                    handshake = next(h for h in cloud.events("handshake_events") if h["session_id"] == new_session)
                    assert (handshake["success"], handshake["mode_agreed"]) == (True, target)
                    assert await until(lambda: any(
                        s["session_id"] == old_session and s["end_reason"] == Reason.MIGRATION
                        for s in cloud.events("sessions")))

                    # A step down is an operator's rollback, and is logged as one.
                    if rank[target] < rank[current]:
                        assert await until(lambda: any(
                            f["session_id"] == new_session for f in cloud.events("fallback_events")))
                        rollback = next(f for f in cloud.events("fallback_events") if f["session_id"] == new_session)
                        assert (rollback["device_id"], rollback["fallback_type"], rollback["reason"]) == (
                            "METER-001", "deliberate_rollback", Reason.OPERATOR_ROLLBACK)

                    # The neighbour was never asked, so it has not moved: same mode, same session.
                    assert (meter("METER-002")["current_mode"], meter("METER-002")["session_id"]) == (
                        "classical", neighbour_session)

                    # And both keep sending, whatever mode the first one is in now.
                    seen = len(cloud.batches)
                    assert await until(lambda: {
                        r["sensor_id"] for batch in cloud.batches[seen:] for r in batch["readings"] if not r["delayed"]
                    } == {"METER-001", "METER-002"})
                    current = target

                # Four steps, four reports, in order, and only the two steps down were rollbacks.
                assert [(m["from_mode"], m["to_mode"]) for m in migrations()] == [
                    ("classical", "hybrid"), ("hybrid", "pq_only"), ("pq_only", "hybrid"), ("hybrid", "classical")]
                assert len(cloud.events("fallback_events")) == 2
                assert not any(m["device_id"] == "METER-002" for m in cloud.events("migration_events"))

    asyncio.run(scenario())


def test_a_step_down_the_policy_forbids_is_refused_and_reported(tmp_path: Path) -> None:
    async def scenario() -> None:
        ensure_pki(tmp_path, ["GATEWAY", "FASTAPI"])
        cloud = StubCloud(load_identity(tmp_path, "FASTAPI"))

        async with websockets.serve(cloud.handle, "127.0.0.1", 0, max_size=16 * 1024 * 1024) as listener:
            url = f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}/ws/gateway"
            async with running_gateway(tmp_path, meters=1, cloud_url=url) as (fleet, state, uplink):
                def meter() -> dict:
                    return cloud.device("METER-001") or {}

                assert await until(lambda: meter().get("status") == "online")
                await cloud.command("METER-001", "request_migration", {"to_mode": "hybrid"})
                assert await until(lambda: meter().get("current_mode") == "hybrid" and meter().get("status") == "online")
                session = meter()["session_id"]

                # The dashboard forbids a protected meter from coming back weaker, then asks
                # for exactly that.
                await cloud.policy({"allow_classical_fallback": False})
                assert await until(lambda: state.policy.allow_classical_fallback is False)
                await cloud.command("METER-001", "request_migration", {"to_mode": "classical"})

                # The attempt fails, and says so with the meter, both modes and the reason.
                assert await until(lambda: any(not m["success"] for m in cloud.events("migration_events")))
                refused = next(m for m in cloud.events("migration_events") if not m["success"])
                assert (refused["device_id"], refused["from_mode"], refused["to_mode"]) == (
                    "METER-001", "hybrid", "classical")
                assert refused["failure_reason"] == Reason.CLASSICAL_NOT_ALLOWED
                assert refused["resulting_mode"] == "hybrid"  # it stays where it was
                assert refused["occurred_at"]

                assert await until(lambda: any(not h["success"] for h in cloud.events("handshake_events")))
                handshake = next(h for h in cloud.events("handshake_events") if not h["success"])
                assert (handshake["device_id"], handshake["failure_reason"]) == (
                    "METER-001", Reason.CLASSICAL_NOT_ALLOWED)

                # Nothing changed for the meter: same mode, same session, not asking again.
                assert await until(lambda: meter().get("status") == "online" and meter().get("target_mode") == "hybrid")
                assert (meter()["current_mode"], meter()["session_id"]) == ("hybrid", session)
                # It did not fall back to anything, so no fallback is logged.
                assert cloud.events("fallback_events") == []

                # And it keeps sending on the session it kept.
                seen = len(cloud.batches)
                assert await until(lambda: sum(
                    1 for batch in cloud.batches[seen:] for r in batch["readings"] if not r["delayed"]) >= 2)
                assert meter()["session_id"] == session

    asyncio.run(scenario())


def test_the_logs_name_the_meter_the_mode_and_how_each_handshake_ended(tmp_path: Path, caplog) -> None:
    async def scenario() -> None:
        async with running_gateway(tmp_path, meters=1) as (fleet, state, uplink):
            assert await until(lambda: len(state.connected) == 1)

            # First toggle with a failure armed, so the ML-KEM handshake is attempted and fails.
            await fleet.apply_command("METER-001", "simulate_mlkem_failure", {"reason": "simulated_mlkem_failure"})
            await fleet.apply_command("METER-001", "request_migration", {"to_mode": "pq_only"})
            assert await until(lambda: fleet.meters["METER-001"].last_reason == "simulated_mlkem_failure")

            # Second toggle with nothing armed, so it is attempted and succeeds.
            await fleet.apply_command("METER-001", "request_migration", {"to_mode": "pq_only"})
            assert await until(lambda: state.devices["METER-001"].current_mode == CryptoMode.pq_only)

    with caplog.at_level(logging.INFO):
        asyncio.run(scenario())

    edge = [r.getMessage() for r in caplog.records if r.name == "edge.link.METER-001"]
    gateway = [r.getMessage() for r in caplog.records if r.name == "gateway.meters"]

    # The meter's side: attempted, failed, attempted again, up. Each line carries the mode.
    attempts = [line for line in edge if "attempting" in line]
    assert attempts == [
        "METER-001 attempting a classical handshake",
        "METER-001 attempting a pq_only handshake",
        "METER-001 attempting a pq_only handshake",
    ]
    assert "METER-001 pq_only handshake failed (simulated_mlkem_failure)" in edge
    assert any(line.startswith("METER-001 session up in pq_only mode") for line in edge)
    assert edge.index("METER-001 pq_only handshake failed (simulated_mlkem_failure)") < max(
        i for i, line in enumerate(edge) if line.startswith("METER-001 session up in pq_only mode"))

    # The gateway's side tells the same story from where the session terminates.
    assert "handshake failed for METER-001: simulated_mlkem_failure" in gateway
    assert any(line.startswith("METER-001 connected in classical mode") for line in gateway)
    assert any(line.startswith("METER-001 connected in pq_only mode") for line in gateway)
