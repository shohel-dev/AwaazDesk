"""Tests for Olostep, Crustdata, Cyberwave SDK, and Bitsbee Ops integrations."""

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings
from app.database import SessionLocal
from app.integrations.crustdata_client import discover_healthcare_businesses
from app.integrations.cyberwave_client import (
    connect_simulated_asset,
    emit_queue_token_event,
    explore_catalog_twins,
)
from app.integrations.http_utils import IntegrationHTTPError
from app.integrations.olostep_client import retrieve_clinic_knowledge
from app.main import app


def test_olostep_caching_and_live_parsing(monkeypatch) -> None:
    """Verify Olostep caches results to save credits and handles live/error responses honestly."""
    db: Session = SessionLocal()
    try:
        # 1. Demo mode caches on second call
        demo_settings = Settings(olostep_api_key="")
        first = retrieve_clinic_knowledge(
            db, demo_settings, query="Olostep Test Clinic Cache", force_refresh=True
        )
        assert first["mode"] == "demo"
        assert first["cached"] is False
        assert first["source_url"]
        assert first["retrieved_at"]

        second = retrieve_clinic_knowledge(
            db, demo_settings, query="Olostep Test Clinic Cache", force_refresh=False
        )
        assert second["cached"] is True

        # 2. Live mode calls official endpoints and extracts structured fields
        calls: list[str] = []

        def fake_post(url: str, headers: dict, payload: dict, **kwargs):
            calls.append(url)
            assert headers["Authorization"] == "Bearer test-olostep-key"
            if url.endswith("/searches"):
                return {"result": {"links": [{"url": "https://clinic-example.in"}]}}
            return {
                "result": {
                    "markdown_content": (
                        "# Care Clinic\n"
                        "- Dr. Kavita Rao — General Physician\n"
                        "- Services: General OPD Consultation, ECG & Blood Checkup\n"
                        "- Mon-Sat 9:00 AM - 8:00 PM\n"
                        "- Appointment confirmation required before booking.\n"
                    )
                }
            }

        monkeypatch.setattr(
            "app.integrations.olostep_client.post_json_with_retries", fake_post
        )
        live_settings = Settings(olostep_api_key="test-olostep-key")
        live_res = retrieve_clinic_knowledge(
            db, live_settings, query="Care Clinic Pune", force_refresh=True
        )
        assert live_res["mode"] == "live"
        assert live_res["provider"] == "olostep"
        assert live_res["source_url"] == "https://clinic-example.in"
        assert any("Dr. Kavita Rao" in d for d in live_res["doctors"])
        assert len(calls) == 2

        # 3. Error mode returns honest error without faking live success
        def failing_post(*args, **kwargs):
            raise IntegrationHTTPError("HTTP 401 Unauthorized", status_code=401)

        monkeypatch.setattr(
            "app.integrations.olostep_client.post_json_with_retries", failing_post
        )
        err_res = retrieve_clinic_knowledge(
            db, live_settings, url="https://uncached-fail-clinic.in", force_refresh=True
        )
        assert err_res["mode"] == "error"
        assert "401" in err_res["error"]
    finally:
        db.close()


def test_crustdata_discovery_and_privacy_redaction(monkeypatch) -> None:
    """Verify Crustdata uses official headers, isolates from patients, and strips private contacts."""
    db: Session = SessionLocal()
    try:
        demo_res = discover_healthcare_businesses(
            db, Settings(crustdata_api_key=""), query="Pune", limit=3
        )
        assert demo_res["mode"] == "demo"
        assert demo_res["isolated_from_patients"] is True
        assert demo_res["private_contacts_redacted"] is True
        assert len(demo_res["results"]) >= 1

        def fake_crustdata(url: str, headers: dict, payload: dict, **kwargs):
            assert headers["Authorization"] == "Bearer test-crust-key"
            assert headers["x-api-version"] == "2025-11-01"
            return {
                "companies": [
                    {
                        "company_name": "Metro Care Polyclinic",
                        "company_website_domain": "metrocare.in",
                        "city": "Pune",
                        "country": "India",
                        "industry": "Healthcare",
                        "employee_count_range": "11-50",
                        "personal_email": "founder@private-mail.com",
                        "mobile": "+919999999999",
                        "specialties": ["OPD", "Pediatrics"],
                    }
                ]
            }

        monkeypatch.setattr(
            "app.integrations.crustdata_client.post_json_with_retries", fake_crustdata
        )
        live_res = discover_healthcare_businesses(
            db,
            Settings(crustdata_api_key="test-crust-key"),
            query="clinics Pune",
            limit=3,
        )
        assert live_res["mode"] == "live"
        item = live_res["results"][0]
        assert item["company_name"] == "Metro Care Polyclinic"
        assert "personal_email" not in item
        assert "mobile" not in item
    finally:
        db.close()


def test_cyberwave_never_fakes_success_and_logs_real_status() -> None:
    """Verify Cyberwave records unconfigured/error states honestly and never fakes success."""
    db: Session = SessionLocal()
    try:
        unconf = Settings(cyberwave_api_key="")
        cat_res = explore_catalog_twins(db, unconf, query="kiosk")
        assert cat_res["connected"] is False
        assert cat_res["mode"] == "unconfigured"

        twin_res = connect_simulated_asset(db, unconf, asset_key="cyberwave/clinic-display")
        assert twin_res["connected"] is False
        assert twin_res["mode"] == "unconfigured"

        tok_res = emit_queue_token_event(
            db, unconf, token_number="A-999", token_status="waiting", doctor_name="Dr. Ananya"
        )
        assert tok_res["synced"] is False
        assert tok_res["status"] == "unconfigured"

        # Simulate SDK failure with configured key -> must log error, not fake success
        bad_key_settings = Settings(cyberwave_api_key="invalid-key", cyberwave_twin_id="twin-123")
        err_tok = emit_queue_token_event(
            db,
            bad_key_settings,
            token_number="A-998",
            token_status="waiting",
            doctor_name="Dr. Ananya",
        )
        assert err_tok["synced"] is False
        assert err_tok["status"] == "error"
    finally:
        db.close()


def test_bitsbee_honest_status_and_human_review_workflow() -> None:
    """Verify Bitsbee Ops MCP reports not_configured honestly and human-review workflow operates."""
    with TestClient(app) as client:
        status_res = client.get("/api/integrations/bitsbee/status")
        assert status_res.status_code == 200
        payload = status_res.json()
        assert payload["mcp"]["connected"] is False
        assert payload["mcp"]["tested"] is True
        assert payload["mcp"]["status"] == "not_configured"

        created = client.post(
            "/api/integrations/human-review/tasks",
            json={
                "session_id": "test-review-1",
                "patient_name": "Rohan",
                "reason": "Callback requested",
                "summary": "Patient wants evening pediatric follow-up callback.",
            },
        )
        assert created.status_code == 200
        task = created.json()
        assert task["status"] == "pending_review"
        assert task["mcp_sync_status"] == "not_configured"

        updated = client.patch(
            f"/api/integrations/human-review/tasks/{task['id']}",
            json={"status": "resolved"},
        )
        assert updated.status_code == 200
        assert updated.json()["status"] == "resolved"
