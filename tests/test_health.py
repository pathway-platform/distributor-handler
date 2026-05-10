from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_ok():
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert "app" in body


def test_create_and_get_distributor():
    payload = {"name": "Acme", "email": "ops@acme.example.com", "region": "NA"}
    created = client.post("/api/v1/distributors", json=payload)
    assert created.status_code == 201
    distributor_id = created.json()["id"]

    fetched = client.get(f"/api/v1/distributors/{distributor_id}")
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "Acme"
