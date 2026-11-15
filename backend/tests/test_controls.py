import pytest
from fastapi.testclient import TestClient

from app.db.session import db_configured
from app.main import app
from app.services.gateway_link import gateway_link

pytestmark = pytest.mark.skipif(not db_configured(), reason="DATABASE_URL is not set in .env")

DEVICE_ROUTES = ["migrate", "rollback", "start", "stop", "simulate-outage", "simulate-mlkem-failure"]


class FakeGatewaySocket:
    """Stands in for the real gateway connection so the 'command sent' path can be tested."""

    def __init__(self):
        self.sent = []

    async def send_json(self, data):
        self.sent.append(data)


@pytest.fixture
def fake_gateway():
    socket = FakeGatewaySocket()
    gateway_link.attach(socket)
    yield socket
    gateway_link.detach()


def pick_device(client, *, status, mode=None):
    """Find a device in the wanted state, or skip the test (the data may have been reset)."""
    for d in client.get("/devices").json():
        if d["status"] == status and (mode is None or d["current_mode"] == mode):
            return d["device_id"]
    pytest.skip(f"no device with status={status} mode={mode}")


@pytest.mark.parametrize("route", DEVICE_ROUTES)
def test_unknown_device_is_404(route):
    with TestClient(app) as client:
        r = client.post(f"/devices/METER-999/{route}")
    assert r.status_code == 404


def test_no_gateway_means_503():
    with TestClient(app) as client:
        device = pick_device(client, status="online", mode="classical")
        r = client.post(f"/devices/{device}/migrate")
        renew = client.post("/gateway/renew-keys")
    assert r.status_code == 503
    assert renew.status_code == 503


def test_migrate_sends_next_mode(fake_gateway):
    with TestClient(app) as client:
        device = pick_device(client, status="online", mode="classical")
        r = client.post(f"/devices/{device}/migrate")
    assert r.status_code == 202
    assert r.json()["status"] == "sent"
    msg = fake_gateway.sent[0]
    assert msg["type"] == "command" and msg["device_id"] == device
    assert msg["command"] == "migrate" and msg["params"] == {"target_mode": "hybrid"}


def test_migrate_pure_ml_kem_is_409(fake_gateway):
    with TestClient(app) as client:
        device = pick_device(client, status="online", mode="pq_only")
        r = client.post(f"/devices/{device}/migrate")
    assert r.status_code == 409
    assert fake_gateway.sent == []  # a refused request sends nothing


def test_migrate_while_migrating_is_409(fake_gateway):
    with TestClient(app) as client:
        device = pick_device(client, status="migrating")
        r = client.post(f"/devices/{device}/migrate")
    assert r.status_code == 409


def test_rollback_classical_is_409(fake_gateway):
    with TestClient(app) as client:
        device = pick_device(client, status="online", mode="classical")
        r = client.post(f"/devices/{device}/rollback")
    assert r.status_code == 409


def test_rollback_blocked_by_policy(fake_gateway):
    with TestClient(app) as client:
        policy = client.get("/gateway/policy").json()
        if policy["min_required_mode"] != "classical":
            pytest.skip("policy already above classical")
        device = pick_device(client, status="online", mode="hybrid")
        ok = client.post(f"/devices/{device}/rollback")
        assert ok.status_code == 202
        assert fake_gateway.sent[0]["params"] == {"target_mode": "classical"}
        body = {"allow_classical_fallback": False, "allow_classical_only_meters": False,
                "min_required_mode": "hybrid", "set_by": policy["set_by"]}
        try:
            assert client.put("/gateway/policy", json=body).status_code == 200
            blocked = client.post(f"/devices/{device}/rollback")
        finally:  # put the policy back
            restore = {k: policy[k] for k in ("allow_classical_fallback", "allow_classical_only_meters",
                                              "min_required_mode", "set_by")}
            client.put("/gateway/policy", json=restore)
    assert blocked.status_code == 409


def test_start_and_stop_rules(fake_gateway):
    with TestClient(app) as client:
        online = pick_device(client, status="online")
        offline = pick_device(client, status="offline")
        assert client.post(f"/devices/{online}/start").status_code == 409
        assert client.post(f"/devices/{offline}/stop").status_code == 409
        assert client.post(f"/devices/{online}/stop").status_code == 202
        assert client.post(f"/devices/{offline}/start").status_code == 202
    assert [m["command"] for m in fake_gateway.sent] == ["stop", "start"]


def test_simulate_outage_and_failure(fake_gateway):
    with TestClient(app) as client:
        online = pick_device(client, status="online")
        offline = pick_device(client, status="offline")
        assert client.post(f"/devices/{offline}/simulate-outage").status_code == 409
        assert client.post(f"/devices/{online}/simulate-outage").status_code == 202
        assert client.post(f"/devices/{online}/simulate-mlkem-failure").status_code == 202
        custom = client.post(f"/devices/{online}/simulate-mlkem-failure", json={"reason": "peer_rejected"})
        assert custom.status_code == 202
    assert fake_gateway.sent[1]["params"] == {"reason": "mlkem_handshake_failed"}  # default reason
    assert fake_gateway.sent[2]["params"] == {"reason": "peer_rejected"}


def test_renew_keys_sends_message(fake_gateway):
    with TestClient(app) as client:
        r = client.post("/gateway/renew-keys")
    assert r.status_code == 202
    assert r.json()["device_id"] is None
    assert fake_gateway.sent[0]["type"] == "renew_keys"