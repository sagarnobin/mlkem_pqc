import pytest
from fastapi.testclient import TestClient

from app.db.session import db_configured
from app.main import app


def test_root_welcome():
    with TestClient(app) as client:
        r = client.get("/")
    assert r.status_code == 200
    assert r.json()["message"] == "Welcome to the PQC Security Monitor API"


def test_health_ok():
    with TestClient(app) as client:
        r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


@pytest.mark.skipif(not db_configured(), reason="DATABASE_URL is not set in .env")
def test_health_db_ok():
    with TestClient(app) as client:
        r = client.get("/health/db")
    assert r.status_code == 200
    assert r.json()["database"] == "reachable"