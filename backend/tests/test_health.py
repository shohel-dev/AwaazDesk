"""Smoke tests for AwaazDesk backend health and seed data."""

from fastapi.testclient import TestClient

from app.main import app


def test_health_endpoint_reports_seeded_database() -> None:
    """Verify /api/health initializes SQLite, seeds synthetic data, and reports demo mode honestly."""
    with TestClient(app) as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["database"]["status"] == "connected"
    assert payload["database"]["dialect"] == "sqlite"
    assert payload["database"]["records"]["clinics"] >= 1
    assert payload["database"]["records"]["doctors"] >= 3
    assert payload["database"]["records"]["patients"] >= 5
    assert payload["database"]["records"]["appointments"] >= 4
    assert payload["database"]["records"]["queue_tokens"] >= 4
    assert payload["integrations"]["llm"]["mode"] in {"demo", "live"}
