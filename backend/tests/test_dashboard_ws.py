"""Integration tests for the dashboard live feed, WS /ws/dashboard (SCRUM-40)."""
import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.schemas.gateway import GatewayBatch
from app.ws import dashboard as dashboard_ws
from app.ws import gateway as gateway_ws
from app.ws.dashboard import CLOSE_TRY_AGAIN_LATER, DashboardHub, _sender
from tests.test_gateway import sample_batch


@pytest.fixture
def hub():
    """A fresh hub per test, so clients and gateway status never leak between tests."""
    original = app.state.dashboard_hub
    app.state.dashboard_hub = DashboardHub()
    yield app.state.dashboard_hub
    app.state.dashboard_hub = original


def publish(client: TestClient, hub: DashboardHub, payload: dict | None = None) -> dict:
    """Publish a batch on the server's event loop, as gateway ingest does."""
    payload = payload or sample_batch()
    client.portal.call(hub.publish_batch, GatewayBatch.model_validate(payload))
    return payload


def wait_for_clients(client: TestClient, hub: DashboardHub, expected: int) -> None:
    deadline = time.monotonic() + 2
    while client.portal.call(lambda: hub.client_count) != expected:
        assert time.monotonic() < deadline, f"expected {expected} clients, have {hub.client_count}"
        time.sleep(0.01)


def receive_types(websocket, count: int) -> list[dict]:
    return [websocket.receive_json() for _ in range(count)]


def assert_envelope(message: dict) -> None:
    assert set(message) == {"type", "timestamp", "payload"}
    assert message["timestamp"].endswith("Z")
    assert isinstance(message["payload"], dict)


def test_welcome_reports_protocol_and_gateway_status(hub) -> None:
    with TestClient(app) as client:
        with client.websocket_connect("/ws/dashboard") as websocket:
            welcome = websocket.receive_json()
    assert_envelope(welcome)
    assert welcome["type"] == "welcome"
    assert welcome["payload"] == {
        "protocol_version": 1,
        "gateway": {"connected": False, "uplink_mode": None},
    }


def test_batch_is_broadcast_as_telemetry_then_one_message_per_event(hub) -> None:
    with TestClient(app) as client:
        with client.websocket_connect("/ws/dashboard") as websocket:
            websocket.receive_json()  # welcome
            payload = publish(client, hub)
            messages = receive_types(websocket, 6)

    for message in messages:
        assert_envelope(message)
    assert [message["type"] for message in messages] == [
        "telemetry",
        "session_changed",
        "handshake_result",
        "migration_completed",
        "fallback_occurred",
        "key_renewal_done",
    ]
    telemetry = messages[0]["payload"]
    assert telemetry["batch_id"] == payload["batch_id"]
    assert telemetry["readings"][0]["sensor_id"] == "METER-001"
    assert telemetry["readings"][0]["value"] == 247.3
    assert telemetry["devices"][0]["current_mode"] == "hybrid"
    fallback = messages[4]["payload"]
    assert fallback["event_id"] == payload["fallback_events"][0]["event_id"]
    assert fallback["reason"] == "mlkem_handshake_failed"


def test_every_client_receives_the_broadcast(hub) -> None:
    with TestClient(app) as client:
        with client.websocket_connect("/ws/dashboard") as first, client.websocket_connect(
            "/ws/dashboard"
        ) as second:
            first.receive_json()
            second.receive_json()
            payload = publish(client, hub)
            for websocket in (first, second):
                telemetry = websocket.receive_json()
                assert telemetry["type"] == "telemetry"
                assert telemetry["payload"]["batch_id"] == payload["batch_id"]


def test_one_client_leaving_does_not_affect_the_others_and_clients_can_reconnect(hub) -> None:
    with TestClient(app) as client:
        with client.websocket_connect("/ws/dashboard") as staying:
            staying.receive_json()
            with client.websocket_connect("/ws/dashboard") as leaving:
                leaving.receive_json()
                wait_for_clients(client, hub, 2)
            wait_for_clients(client, hub, 1)

            payload = publish(client, hub)
            assert staying.receive_json()["payload"]["batch_id"] == payload["batch_id"]

            # The client that left reconnects and gets a fresh welcome, then live data again.
            with client.websocket_connect("/ws/dashboard") as returning:
                assert returning.receive_json()["type"] == "welcome"
                wait_for_clients(client, hub, 2)
                payload = publish(client, hub)
                assert returning.receive_json()["payload"]["batch_id"] == payload["batch_id"]
        wait_for_clients(client, hub, 0)


def test_invalid_and_unsupported_messages_get_an_error_and_the_socket_stays_open(hub) -> None:
    with TestClient(app) as client:
        with client.websocket_connect("/ws/dashboard") as offender, client.websocket_connect(
            "/ws/dashboard"
        ) as bystander:
            offender.receive_json()
            bystander.receive_json()

            offender.send_text("{not json")
            error = offender.receive_json()
            assert error["type"] == "error"
            assert error["payload"]["code"] == "invalid_json"

            offender.send_json({"type": "migrate", "device_id": "METER-001"})
            error = offender.receive_json()
            assert error["payload"]["code"] == "unsupported_message"
            assert error["payload"]["received_type"] == "migrate"

            offender.send_json(["not", "an", "object"])
            assert offender.receive_json()["payload"]["code"] == "unsupported_message"

            offender.send_json({"type": "ping"})
            assert offender.receive_json()["type"] == "pong"

            # Both sockets are still open and still receive broadcasts.
            payload = publish(client, hub)
            for websocket in (offender, bystander):
                assert websocket.receive_json()["payload"]["batch_id"] == payload["batch_id"]
            assert client.portal.call(lambda: hub.client_count) == 2


class FailingWebSocket:
    """A browser that vanished without a close frame: every send fails."""

    def __init__(self) -> None:
        self.closed_with = None

    async def send_text(self, _message: str) -> None:
        raise ConnectionResetError("connection reset by peer")

    async def close(self, code: int, reason: str = "") -> None:
        self.closed_with = code


class RecordingWebSocket:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.closed_with = None

    async def send_text(self, message: str) -> None:
        self.sent.append(message)

    async def close(self, code: int, reason: str = "") -> None:
        self.closed_with = code


def test_abrupt_disconnect_removes_only_that_client() -> None:
    async def scenario() -> None:
        hub = DashboardHub()
        dead = hub.register(FailingWebSocket())
        alive_socket = RecordingWebSocket()
        alive = hub.register(alive_socket)
        senders = [asyncio.create_task(_sender(hub, client)) for client in (dead, alive)]

        hub.publish_batch(GatewayBatch.model_validate(sample_batch()))
        await asyncio.wait_for(senders[0], timeout=1)  # the dead client's sender ends
        await asyncio.sleep(0)

        assert dead.closed
        assert hub.client_count == 1
        assert len(alive_socket.sent) == 6
        assert not senders[1].done()
        senders[1].cancel()

    asyncio.run(scenario())


def test_slow_client_is_disconnected_with_try_again_later_and_others_continue(monkeypatch) -> None:
    monkeypatch.setattr(dashboard_ws, "QUEUE_LIMIT", 6)

    async def scenario() -> None:
        hub = DashboardHub()
        slow_socket = RecordingWebSocket()
        slow = hub.register(slow_socket)  # its sender is not running: it never drains
        fast_socket = RecordingWebSocket()
        fast = hub.register(fast_socket)
        fast_sender = asyncio.create_task(_sender(hub, fast))

        hub.set_gateway_status(True, "pq_only")
        await asyncio.sleep(0)
        hub.publish_batch(GatewayBatch.model_validate(sample_batch()))  # slow: 1 + 6 > 6; fast: drained, 6 fit

        assert slow.closed
        assert hub.client_count == 1
        await asyncio.wait_for(_sender(hub, slow), timeout=1)
        assert slow_socket.closed_with == CLOSE_TRY_AGAIN_LATER
        assert slow_socket.sent == []

        await asyncio.sleep(0.01)
        assert [json.loads(message)["type"] for message in fast_socket.sent][:2] == [
            "gateway_status",
            "telemetry",
        ]
        fast_sender.cancel()

    asyncio.run(scenario())


def test_broadcast_failure_is_logged_and_never_raised(hub, monkeypatch, caplog) -> None:
    original = dashboard_ws.batch_messages

    def broken(_batch):
        raise RuntimeError("serializer exploded")

    monkeypatch.setattr(dashboard_ws, "batch_messages", broken)
    with TestClient(app) as client:
        with client.websocket_connect("/ws/dashboard") as websocket:
            websocket.receive_json()
            with caplog.at_level(logging.ERROR, logger="app.ws.dashboard"):
                publish(client, hub)  # must not raise
            assert "could not broadcast gateway batch" in caplog.text

            # The connection survives and the next good batch is delivered.
            monkeypatch.setattr(dashboard_ws, "batch_messages", original)
            payload = publish(client, hub)
            assert websocket.receive_json()["payload"]["batch_id"] == payload["batch_id"]


def test_gateway_ingest_reaches_dashboards_with_connect_and_disconnect_status(
    hub, monkeypatch, tmp_path
) -> None:
    settings = app.state.settings
    monkeypatch.setattr(settings, "allow_plain_gateway_uplink", True)
    monkeypatch.setattr(settings, "pki_root", tmp_path / "pki")

    class FakeSession:
        async def commit(self):
            return None

    @asynccontextmanager
    async def fake_session_context():
        yield FakeSession()

    async def fake_get_or_create_policy(_session):
        return SimpleNamespace(
            set_by="test",
            allow_classical_fallback=True,
            allow_classical_only_meters=True,
            min_required_mode=SimpleNamespace(value="classical"),
        )

    async def fake_persist(_session, _batch):
        return None

    monkeypatch.setattr(gateway_ws, "session_context", fake_session_context)
    monkeypatch.setattr(gateway_ws, "get_or_create_policy", fake_get_or_create_policy)
    monkeypatch.setattr(gateway_ws, "persist_batch", fake_persist)

    with TestClient(app) as client:
        with client.websocket_connect("/ws/dashboard") as dashboard:
            dashboard.receive_json()
            with client.websocket_connect("/ws/gateway") as gateway:
                gateway.send_json({"type": "gateway_hello", "gateway_id": "GATEWAY", "uplink_mode": "plain"})
                gateway.receive_json()  # policy
                status = dashboard.receive_json()
                assert status["type"] == "gateway_status"
                assert status["payload"] == {"connected": True, "uplink_mode": "plain"}

                payload = sample_batch()
                gateway.send_json(payload)
                gateway.receive_json()  # ack
                telemetry = dashboard.receive_json()
                assert telemetry["type"] == "telemetry"
                assert telemetry["payload"]["batch_id"] == payload["batch_id"]
                receive_types(dashboard, 5)

            status = dashboard.receive_json()
            assert status["payload"] == {"connected": False, "uplink_mode": None}

        # A dashboard that connects later learns the status from its welcome.
        with client.websocket_connect("/ws/dashboard") as late:
            assert late.receive_json()["payload"]["gateway"]["connected"] is False
