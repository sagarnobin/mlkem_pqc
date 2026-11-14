import pytest
from fastapi.testclient import TestClient

from app.db.session import db_configured
from app.main import app

pytestmark = pytest.mark.skipif(not db_configured(), reason="DATABASE_URL is not set in .env")


def test_list_devices():
    with TestClient(app) as client:
        r = client.get("/devices")
    assert r.status_code == 200
    devices = r.json()
    assert isinstance(devices, list)
    if devices:  # empty is fine after a reset
        assert {"device_id", "status", "current_mode", "firmware_version"} <= set(devices[0])


def test_unknown_device_is_404():
    with TestClient(app) as client:
        r = client.get("/devices/METER-999")
    assert r.status_code == 404