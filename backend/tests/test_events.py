import uuid

import pytest
from fastapi.testclient import TestClient

from app.db.session import db_configured
from app.main import app

pytestmark = pytest.mark.skipif(not db_configured(), reason="DATABASE_URL is not set in .env")


def test_list_sessions_shape():
    with TestClient(app) as client:
        r = client.get("/sessions", params={"limit": 5})
    assert r.status_code == 200
    items = r.json()
    assert len(items) <= 5
    if items:  # empty is fine after a reset
        assert {"session_id", "participant_a", "participant_b", "mode", "started_at", "active"} <= set(items[0])


def test_active_filter_only_returns_open_sessions():
    with TestClient(app) as client:
        r = client.get("/sessions", params={"active": True})
    assert r.status_code == 200
    assert all(item["active"] and item["ended_at"] is None for item in r.json())


def test_unknown_session_is_404():
    with TestClient(app) as client:
        r = client.get(f"/sessions/{uuid.uuid4()}")
    assert r.status_code == 404


def test_invalid_session_id_is_422():
    with TestClient(app) as client:
        r = client.get("/sessions/not-a-uuid")
    assert r.status_code == 422


def test_event_lists_return_200():
    with TestClient(app) as client:
        for path in ("/handshake-events", "/migration-events", "/fallback-events"):
            r = client.get(path, params={"limit": 5})
            assert r.status_code == 200, path
            assert isinstance(r.json(), list)


def test_failed_handshake_filter():
    with TestClient(app) as client:
        r = client.get("/handshake-events", params={"success": False})
    assert r.status_code == 200
    assert all(item["success"] is False for item in r.json())


def test_acknowledge_unknown_event_is_404():
    with TestClient(app) as client:
        r = client.patch(f"/fallback-events/{uuid.uuid4()}/acknowledge")
    assert r.status_code == 404