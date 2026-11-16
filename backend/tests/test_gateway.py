import pytest
from fastapi.testclient import TestClient

from app.db.session import db_configured
from app.main import app

pytestmark = pytest.mark.skipif(not db_configured(), reason="DATABASE_URL is not set in .env")


def test_get_policy_shape():
    with TestClient(app) as client:
        r = client.get("/gateway/policy")
    assert r.status_code == 200
    assert {
        "policy_id", "allow_classical_fallback", "allow_classical_only_meters",
        "min_required_mode", "set_at", "set_by",
    } <= set(r.json())


def test_put_same_values_keeps_policy():
    with TestClient(app) as client:
        before = client.get("/gateway/policy").json()
        body = {k: before[k] for k in ("allow_classical_fallback", "allow_classical_only_meters",
                                       "min_required_mode", "set_by")}
        r = client.put("/gateway/policy", json=body)
        after = client.get("/gateway/policy").json()
    assert r.status_code == 200
    assert after["policy_id"] == before["policy_id"]  # updated in place, no new row
    assert after["min_required_mode"] == before["min_required_mode"]


def test_contradictory_combination_is_rejected_and_policy_unchanged():
    with TestClient(app) as client:
        before = client.get("/gateway/policy").json()
        r = client.put("/gateway/policy", json={
            "allow_classical_fallback": True,
            "allow_classical_only_meters": True,
            "min_required_mode": "pq_only",
        })
        after = client.get("/gateway/policy").json()
    assert r.status_code == 422
    assert after == before


def test_unknown_field_is_rejected():
    with TestClient(app) as client:
        r = client.put("/gateway/policy", json={
            "allow_classical_fallback": False,
            "allow_classical_only_meters": False,
            "min_required_mode": "hybrid",
            "min_mode": "hybrid",
        })
    assert r.status_code == 422
import asyncio
import socket
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
import uvicorn
import websockets
import httpx2 as httpx

from app.api import gateway as gateway_api
from app.db.session import get_session
from app.main import app
from app.schemas.gateway import GatewayBatch
from app.services.gateway import persist_batch
from app.ws import gateway as gateway_ws
from pqc_common.crypto import ensure_pki, load_identity
from pqc_common.models import CryptoMode, modes_up_to
from pqc_common.protocol import WebSocketChannel, client_handshake


def sample_batch() -> dict:
    timestamp = datetime.now(timezone.utc).isoformat()
    session_id = str(uuid.uuid4())
    handshake_id = str(uuid.uuid4())
    migration_id = str(uuid.uuid4())
    fallback_id = str(uuid.uuid4())
    renewal_id = str(uuid.uuid4())
    return {
        "type": "batch",
        "protocol_version": 1,
        "batch_id": str(uuid.uuid4()),
        "sequence": 1,
        "gateway_id": "GATEWAY",
        "sent_at": timestamp,
        "readings": [
            {"sensor_id": "METER-001", "timestamp": timestamp, "value": 247.3, "delayed": False}
        ],
        "devices": [
            {
                "device_id": "METER-001",
                "display_name": "A",
                "firmware_version": "1.4.2",
                "status": "online",
                "current_mode": "hybrid",
                "target_mode": "pq_only",
                "ml_kem_capable": True,
                "buffer_held": 0,
                "next_renewal_at": timestamp,
                "session_id": session_id,
                "last_reading_at": timestamp,
            }
        ],
        "sessions": [
            {
                "session_id": session_id,
                "participant_a": "METER-001",
                "participant_b": "GATEWAY",
                "mode": "hybrid",
                "started_at": timestamp,
                "ended_at": None,
                "end_reason": None,
            }
        ],
        "handshake_events": [
            {
                "event_id": handshake_id,
                "session_id": session_id,
                "device_id": "METER-001",
                "modes_offered": ["classical", "hybrid", "pq_only"],
                "mode_agreed": "hybrid",
                "success": True,
                "failure_reason": None,
                "occurred_at": timestamp,
            }
        ],
        "migration_events": [
            {
                "event_id": migration_id,
                "device_id": "METER-001",
                "from_mode": "classical",
                "to_mode": "hybrid",
                "success": True,
                "failure_reason": None,
                "occurred_at": timestamp,
            }
        ],
        "fallback_events": [
            {
                "event_id": fallback_id,
                "device_id": "METER-001",
                "session_id": session_id,
                "fallback_type": "automatic",
                "reason": "mlkem_handshake_failed",
                "occurred_at": timestamp,
                "alert_acknowledged": False,
            }
        ],
        "key_renewals": [
            {
                "renewal_id": renewal_id,
                "session_id": session_id,
                "renewed_at": timestamp,
                "triggered_by": "scheduled",
            }
        ],
    }


class RecordingSession:
    def __init__(self) -> None:
        self.statements = []
        self.committed = False

    async def execute(self, statement) -> None:
        self.statements.append(statement)

    async def commit(self) -> None:
        self.committed = True


def test_batch_upserts_in_foreign_key_order_and_is_idempotent() -> None:
    async def scenario() -> None:
        session = RecordingSession()
        batch = GatewayBatch.model_validate(sample_batch())

        await persist_batch(session, batch)

        assert [statement.table.name for statement in session.statements] == [
            "devices",
            "sessions",
            "handshake_events",
            "migration_events",
            "fallback_events",
            "key_renewals",
            "readings",
        ]
        sql = [str(statement.compile(dialect=postgresql.dialect())).upper() for statement in session.statements]
        assert "ON CONFLICT (DEVICE_ID) DO UPDATE" in sql[0]
        assert "ON CONFLICT (SESSION_ID) DO UPDATE" in sql[1]
        assert "ON CONFLICT (EVENT_ID) DO NOTHING" in sql[2]
        assert "ON CONFLICT (EVENT_ID) DO NOTHING" in sql[4]
        assert "ON CONFLICT (RENEWAL_ID) DO NOTHING" in sql[5]
        assert "ON CONFLICT (SENSOR_ID, TIMESTAMP) DO NOTHING" in sql[6]
        assert session.committed

    asyncio.run(scenario())


def test_session_opened_and_closed_in_one_batch_is_upserted_once() -> None:
    """A failed handshake opens and closes its session within one second, so the batch
    carries that session twice. Postgres rejects an upsert that touches a row twice, so
    only the later (closed) row may be sent."""

    async def scenario() -> None:
        payload = sample_batch()
        opened = payload["sessions"][0]
        closed = {**opened, "ended_at": opened["started_at"], "end_reason": "mlkem_handshake_failed"}
        other = {**opened, "session_id": str(uuid.uuid4()), "participant_a": "METER-002"}
        payload["sessions"] = [opened, other, closed]

        session = RecordingSession()
        await persist_batch(session, GatewayBatch.model_validate(payload))

        sessions_stmt = next(s for s in session.statements if s.table.name == "sessions")
        params = sessions_stmt.compile(dialect=postgresql.dialect()).params
        sent = [
            (str(params[f"session_id_m{i}"]), params[f"end_reason_m{i}"])
            for i in range(len(payload["sessions"]))
            if f"session_id_m{i}" in params
        ]
        assert sent == [
            (opened["session_id"], "mlkem_handshake_failed"),
            (other["session_id"], None),
        ]

    asyncio.run(scenario())


def test_batch_rejects_bad_values_and_timezone_naive_timestamps() -> None:
    payload = sample_batch()
    payload["readings"][0]["value"] = 1200
    with pytest.raises(ValueError):
        GatewayBatch.model_validate(payload)

    payload = sample_batch()
    payload["sent_at"] = datetime.now().replace(tzinfo=None).isoformat()
    with pytest.raises(ValueError, match="timezone"):
        GatewayBatch.model_validate(payload)


def test_secure_uplink_policy_rejects_classical_and_allows_configured_floor() -> None:
    assert gateway_ws._choose_uplink_mode(["classical"], "classical", "pq_only") == (
        None,
        "policy_requires_pq",
    )
    assert gateway_ws._choose_uplink_mode(["classical", "hybrid"], "classical", "hybrid") == (
        "hybrid",
        None,
    )


def test_plain_gateway_socket_ingests_and_acknowledges_batches(monkeypatch, tmp_path) -> None:
    settings = app.state.settings
    monkeypatch.setattr(settings, "allow_plain_gateway_uplink", True)
    monkeypatch.setattr(settings, "pki_root", tmp_path / "pki")
    persisted = []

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

    async def fake_persist(_session, batch):
        persisted.append(batch)

    monkeypatch.setattr(gateway_ws, "session_context", fake_session_context)
    monkeypatch.setattr(gateway_ws, "get_or_create_policy", fake_get_or_create_policy)
    monkeypatch.setattr(gateway_ws, "persist_batch", fake_persist)

    with TestClient(app) as client:
        with client.websocket_connect("/ws/gateway") as websocket:
            websocket.send_json({"type": "gateway_hello", "gateway_id": "GATEWAY", "uplink_mode": "plain"})
            policy = websocket.receive_json()
            assert policy["type"] == "policy"
            assert policy["set_by"] == "test"

            payload = sample_batch()
            websocket.send_json(payload)
            ack = websocket.receive_json()
            assert ack == {"type": "batch_ack", "batch_id": payload["batch_id"]}

    assert len(persisted) == 1
    assert persisted[0].gateway_id == "GATEWAY"


def test_secure_gateway_socket_requires_authenticated_pq_and_ingests(monkeypatch, tmp_path) -> None:
    async def scenario() -> None:
        settings = app.state.settings
        monkeypatch.setattr(settings, "allow_plain_gateway_uplink", False)
        monkeypatch.setattr(settings, "gateway_min_mode", "pq_only")
        monkeypatch.setattr(settings, "pki_root", tmp_path / "pki")
        ensure_pki(settings.pki_root, ["FASTAPI", "GATEWAY"])
        app.state.gateway_identity = load_identity(settings.pki_root, "FASTAPI")
        persisted = []
        current_policy = SimpleNamespace(
            policy_id=uuid.uuid4(),
            set_by="test",
            allow_classical_fallback=True,
            allow_classical_only_meters=True,
            min_required_mode=CryptoMode.classical,
            set_at=datetime.now(timezone.utc),
        )

        class FakeSession:
            async def commit(self):
                return None

            async def get(self, _model, _key):
                return SimpleNamespace(device_id="METER-001")

        @asynccontextmanager
        async def fake_session_context():
            yield FakeSession()

        async def fake_get_or_create_policy(_session):
            return current_policy

        async def fake_persist(_session, batch):
            persisted.append(batch)

        async def fake_session_dependency():
            yield FakeSession()

        monkeypatch.setattr(gateway_ws, "session_context", fake_session_context)
        monkeypatch.setattr(gateway_ws, "get_or_create_policy", fake_get_or_create_policy)
        monkeypatch.setattr(gateway_ws, "persist_batch", fake_persist)
        monkeypatch.setattr(gateway_api, "get_or_create_policy", fake_get_or_create_policy)
        app.dependency_overrides[get_session] = fake_session_dependency

        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="on"))
            server_task = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                while not server.started:
                    await asyncio.sleep(0.01)

                async with websockets.connect(f"ws://127.0.0.1:{port}/ws/gateway") as websocket:
                    channel = WebSocketChannel(websocket, peer="FASTAPI")
                    outcome = await client_handshake(
                        channel,
                        load_identity(settings.pki_root, "GATEWAY"),
                        client_id="GATEWAY",
                        firmware_version="gateway-test",
                        target_mode=CryptoMode.pq_only,
                        modes_offered=modes_up_to(CryptoMode.pq_only),
                        server_name="FASTAPI",
                    )
                    await outcome.session.send(
                        channel,
                        {"type": "gateway_hello", "gateway_id": "GATEWAY", "uplink_mode": "secure"},
                    )
                    policy = await outcome.session.recv(channel)
                    assert policy["type"] == "policy"

                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app),
                        base_url="http://testserver",
                    ) as api_client:
                        policy_response = await api_client.put(
                            "/gateway/policy",
                            json={
                                "allow_classical_fallback": False,
                                "allow_classical_only_meters": False,
                                "min_required_mode": "hybrid",
                                "set_by": "test-operator",
                            },
                        )
                        assert policy_response.status_code == 200
                        assert policy_response.json()["delivery"] == "sent"
                        policy_update = await outcome.session.recv(channel)
                        assert policy_update["type"] == "policy"
                        assert policy_update["policy"]["min_required_mode"] == "hybrid"

                        command_response = await api_client.post(
                            "/gateway/commands",
                            json={
                                "target": "METER-001",
                                "command": "request_migration",
                                "params": {"to_mode": "pq_only"},
                            },
                        )
                        assert command_response.status_code == 202
                        command = await outcome.session.recv(channel)
                        assert command["type"] == "command"
                        assert command["target"] == "METER-001"
                        assert command["params"]["to_mode"] == "pq_only"

                    payload = sample_batch()
                    await outcome.session.send(channel, payload)
                    ack = await outcome.session.recv(channel)
                    assert ack == {"type": "batch_ack", "batch_id": payload["batch_id"]}
            finally:
                server.should_exit = True
                await server_task
                app.dependency_overrides.pop(get_session, None)

        assert len(persisted) == 1
        assert persisted[0].gateway_id == "GATEWAY"

    asyncio.run(scenario())
