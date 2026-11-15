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