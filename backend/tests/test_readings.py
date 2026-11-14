import pytest
from fastapi.testclient import TestClient

from app.db.session import db_configured
from app.main import app

pytestmark = pytest.mark.skipif(not db_configured(), reason="DATABASE_URL is not set in .env")


def test_list_readings_page_shape():
    with TestClient(app) as client:
        r = client.get("/readings", params={"limit": 5})
    assert r.status_code == 200
    page = r.json()
    assert {"items", "count", "limit", "offset", "has_more"} <= set(page)
    assert page["limit"] == 5
    assert page["count"] == len(page["items"]) <= 5
    if page["items"]:  # empty is fine after a reset
        assert {"sensor_id", "timestamp", "value", "delayed"} <= set(page["items"][0])


def test_filter_by_sensor():
    with TestClient(app) as client:
        r = client.get("/readings", params={"sensor_id": "METER-001", "limit": 15})
    assert r.status_code == 200
    assert all(item["sensor_id"] == "METER-001" for item in r.json()["items"])


def test_limit_above_1000_is_rejected():
    with TestClient(app) as client:
        r = client.get("/readings", params={"limit": 5000})
    assert r.status_code == 422


def test_since_after_until_is_rejected():
    with TestClient(app) as client:
        r = client.get("/readings", params={"since": "2026-11-14T12:00:00Z", "until": "2026-11-14T11:00:00Z"})
    assert r.status_code == 422


def test_latest_readings_one_per_meter():
    with TestClient(app) as client:
        r = client.get("/readings/latest")
    assert r.status_code == 200
    ids = [item["sensor_id"] for item in r.json()]
    assert len(ids) == len(set(ids))  # never two rows for the same meter