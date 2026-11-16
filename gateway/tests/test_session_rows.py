"""What the cloud is told about sessions: each one opens, each one closes, one row a batch.

FastAPI upserts sessions on session_id, and one statement cannot write the same row twice.
So a batch that names a session twice is refused whole, readings and all. These tests hold
the gateway to one row per session per batch, and to closing its own session to FastAPI.
"""
from __future__ import annotations

import asyncio
import contextlib
import uuid
from pathlib import Path

import websockets

from pqc_common.crypto import Identity, ensure_pki, load_identity
from pqc_common.models import CryptoMode, DeviceStatus
from pqc_common.protocol import (
    ChannelClosed,
    HandshakeFailed,
    ProtocolError,
    Reason,
    WebSocketChannel,
    server_handshake,
)
from pqc_common.protocol.messages import BATCH
from pqc_common.timeutil import now, parse_iso

from gateway.config import GatewayConfig
from gateway.meter_server import MeterServer
from gateway.state import GatewayState
from gateway.uplink import Uplink


async def until(predicate, timeout: float = 20.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.05)
    return predicate()


def test_a_session_that_opens_and_closes_in_one_second_is_one_closed_row() -> None:
    state = GatewayState(GatewayConfig())
    session_id, started = str(uuid.uuid4()), now()
    still_open = str(uuid.uuid4())

    state.open_session("METER-001", session_id, CryptoMode.hybrid, started)
    state.open_session("METER-002", still_open, CryptoMode.classical, started)
    state.close_session("METER-001", session_id, CryptoMode.hybrid, Reason.LINK_DOWN)

    sessions = state.build_batch(1).to_dict()["sessions"]
    assert sorted(s["session_id"] for s in sessions) == sorted([session_id, still_open])

    closed = next(s for s in sessions if s["session_id"] == session_id)
    assert closed["end_reason"] == Reason.LINK_DOWN and closed["ended_at"]
    # The row that survives still says when the session really began.
    assert parse_iso(closed["started_at"]) == started
    assert next(s for s in sessions if s["session_id"] == still_open)["ended_at"] is None

    # A close that arrives a second later is its own row in its own batch, as before.
    state.close_session("METER-002", still_open, CryptoMode.classical, Reason.TIMEOUT)
    later = state.build_batch(2).to_dict()["sessions"]
    assert [(s["session_id"], s["end_reason"]) for s in later] == [(still_open, Reason.TIMEOUT)]
    assert parse_iso(later[0]["started_at"]) == started


def test_a_failed_handshake_is_one_already_closed_session_row() -> None:
    config = GatewayConfig()
    state = GatewayState(config)
    session_id = str(uuid.uuid4())
    failure = HandshakeFailed(
        Reason.SIMULATED_MLKEM_FAILURE,
        peer_id="METER-004",
        modes_offered=["classical", "hybrid", "pq_only"],
        mode_agreed=CryptoMode.pq_only,
        session_id=session_id,
    )

    MeterServer(config, state, identity=None)._record_failed_handshake(failure, now())
    batch = state.build_batch(1).to_dict()

    # The event needs a session to point at, and gets exactly one, already closed.
    assert len(batch["sessions"]) == 1
    row = batch["sessions"][0]
    assert (row["session_id"], row["participant_a"], row["end_reason"]) == (
        session_id, "METER-004", Reason.SIMULATED_MLKEM_FAILURE)
    assert row["ended_at"] is not None
    event = batch["handshake_events"][0]
    assert (event["session_id"], event["success"], event["failure_reason"]) == (
        session_id, False, Reason.SIMULATED_MLKEM_FAILURE)


def test_a_failed_migration_keeps_a_connected_meter_online() -> None:
    """The meter's old session is still up, so it must not be reported offline."""
    config = GatewayConfig()
    state = GatewayState(config)
    server = MeterServer(config, state, identity=None)
    live_session = str(uuid.uuid4())
    state.open_session("METER-007", live_session, CryptoMode.classical, now())
    device = state.device("METER-007")
    device.status, device.session_id = DeviceStatus.online, live_session
    state.connected.add("METER-007")

    failure = HandshakeFailed(
        Reason.SIMULATED_MLKEM_FAILURE,
        peer_id="METER-007",
        modes_offered=["classical", "hybrid"],
        mode_agreed=CryptoMode.hybrid,
        session_id=str(uuid.uuid4()),
    )
    server._record_failed_handshake(failure, now())

    meter = next(d for d in state.build_batch(1).to_dict()["devices"] if d["device_id"] == "METER-007")
    assert meter["status"] == "online"
    assert meter["session_id"] == live_session


def test_a_failed_first_connection_leaves_the_meter_offline() -> None:
    config = GatewayConfig()
    state = GatewayState(config)
    failure = HandshakeFailed(Reason.SIMULATED_MLKEM_FAILURE, peer_id="METER-008", session_id=str(uuid.uuid4()))

    MeterServer(config, state, identity=None)._record_failed_handshake(failure, now())

    meter = next(d for d in state.build_batch(1).to_dict()["devices"] if d["device_id"] == "METER-008")
    assert meter["status"] == "offline"


class FlakyCloud:
    """The server half of the uplink, which hangs up once it has seen the gateway's session."""

    def __init__(self, identity: Identity) -> None:
        self.identity = identity
        self.connections = 0
        self.batches: list[dict] = []

    async def handle(self, websocket) -> None:
        channel = WebSocketChannel(websocket, peer="gateway")
        outcome = await server_handshake(
            channel, self.identity,
            choose_mode=lambda offered, preferred, client: (CryptoMode(preferred), None),
        )
        self.connections += 1
        first = self.connections == 1
        with contextlib.suppress(ChannelClosed, ProtocolError):
            while True:
                message = await outcome.session.recv(channel)
                if message.get("type") != BATCH:
                    continue
                self.batches.append(message)
                if first and self.own_sessions():
                    return  # leaving the handler closes the socket: the link is down

    def own_sessions(self) -> list[dict]:
        """Rows for the gateway's own session to the cloud, in the order they arrived."""
        return [s for batch in self.batches for s in batch["sessions"] if s["participant_a"] == "GATEWAY"]


def test_the_gateways_own_session_is_closed_when_the_cloud_link_drops(tmp_path: Path) -> None:
    async def scenario() -> None:
        ensure_pki(tmp_path, ["GATEWAY", "FASTAPI"])
        cloud = FlakyCloud(load_identity(tmp_path, "FASTAPI"))

        async with websockets.serve(cloud.handle, "127.0.0.1", 0, max_size=16 * 1024 * 1024) as listener:
            url = f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}/ws/gateway"
            config = GatewayConfig(pki_root=tmp_path, cloud_url=url, reconnect_delay=0.2)
            state = GatewayState(config)
            uplink = Uplink(config, state, load_identity(tmp_path, "GATEWAY"))

            async def batch_often() -> None:
                sequence = 0
                while True:
                    await asyncio.sleep(0.1)
                    sequence += 1
                    await uplink.submit(state.build_batch(sequence))

            tasks = [asyncio.create_task(uplink.run()), asyncio.create_task(batch_often())]
            try:
                assert await until(lambda: any(s["ended_at"] for s in cloud.own_sessions())), \
                    "the dropped session should arrive closed once the link is back"
                assert cloud.connections >= 2

                opened = cloud.own_sessions()[0]
                assert (opened["participant_b"], opened["mode"], opened["ended_at"]) == ("FASTAPI", "pq_only", None)

                closed = next(s for s in cloud.own_sessions() if s["ended_at"])
                assert closed["session_id"] == opened["session_id"]
                assert (closed["participant_b"], closed["mode"]) == ("FASTAPI", "pq_only")
                assert closed["end_reason"] == Reason.LINK_DOWN
                # Same start as the opening row, so the upsert completes it instead of moving it.
                assert closed["started_at"] == opened["started_at"]
                assert parse_iso(closed["ended_at"]) > parse_iso(closed["started_at"])

                # The link that replaced it is a new session, and that one is open.
                assert await until(lambda: any(
                    s["session_id"] != opened["session_id"] and s["ended_at"] is None for s in cloud.own_sessions()))

                # No batch names a session twice, which is what the upsert cannot take.
                for batch in cloud.batches:
                    ids = [s["session_id"] for s in batch["sessions"]]
                    assert len(ids) == len(set(ids))
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(scenario())
