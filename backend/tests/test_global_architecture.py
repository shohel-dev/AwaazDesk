"""Tests for AwaazDesk Global deployment modes, capability registry, language detection, and telephony."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app
from app.services.asr_provider import (
    BrowserWebSpeechASRProvider,
    SarvamSaarasASRProvider,
    get_asr_provider,
    resolve_conversation_language,
)
from app.services.capability_registry import build_capability_registry
from app.services.deployment_mode import HardwareProfile, evaluate_deployment_mode
from app.services.telephony_provider import (
    LiveKitSIPTelephonyProvider,
    LocalWebRTCSIPSimulatorProvider,
    get_telephony_provider,
    verify_webhook_signature,
)
from app.services.tts_provider import (
    BrowserSpeechSynthesisTTSProvider,
    SarvamBulbulTTSProvider,
    get_tts_provider,
)


def test_deployment_mode_a_and_mode_b_hardware_gating() -> None:
    """Verify Mode A offloads inference and Mode B blocks oversized models on 8 GB CPU laptops."""
    low_end_hw = HardwareProfile(
        os_name="Windows 10",
        cpu_model="Intel(R) Core(TM) i5-7300U CPU @ 2.60GHz",
        physical_cores=2,
        logical_cores=4,
        total_ram_gb=7.84,
        available_ram_gb=1.2,
        gpu_detected=False,
        gpu_name="Intel(R) HD Graphics 620",
        vram_gb=None,
        tier="low_end_cpu",
    )

    mode_a = evaluate_deployment_mode(Settings(deployment_mode="central"), hw=low_end_hw)
    assert mode_a["deployment_mode"] == "central"
    assert mode_a["local_model_download_blocked"] is True

    mode_b = evaluate_deployment_mode(
        Settings(deployment_mode="local", local_max_ram_budget_gb=2.5), hw=low_end_hw
    )
    assert mode_b["deployment_mode"] == "local"
    assert mode_b["reduced_capability"] is True
    assert "tiny" in mode_b["selected_local_asr"]
    assert "blocked" in mode_b["note"].lower()


def test_provider_interfaces_and_honest_capability_registry() -> None:
    """Verify provider abstractions switch via Settings and never advertise untested languages."""
    default_settings = Settings()
    assert isinstance(get_asr_provider(default_settings), BrowserWebSpeechASRProvider)
    assert isinstance(get_tts_provider(default_settings), BrowserSpeechSynthesisTTSProvider)
    assert isinstance(get_telephony_provider(default_settings), LocalWebRTCSIPSimulatorProvider)

    registry = build_capability_registry(default_settings)
    assert registry["total_catalog_languages"] >= 24
    by_code = {row["code"]: row for row in registry["languages"]}
    assert by_code["hi-IN"]["asr_supported"] is True
    assert by_code["mr-IN"]["asr_supported"] is True
    assert by_code["ta-IN"]["asr_supported"] is False
    assert by_code["fr-FR"]["tested_quality_status"] == "provider_not_configured"

    sarvam_settings = Settings(asr_provider="sarvam", tts_provider="sarvam", sarvam_api_key="test-sarvam")
    assert isinstance(get_asr_provider(sarvam_settings), SarvamSaarasASRProvider)
    assert isinstance(get_tts_provider(sarvam_settings), SarvamBulbulTTSProvider)
    sarvam_reg = build_capability_registry(sarvam_settings)
    sarvam_by_code = {row["code"]: row for row in sarvam_reg["languages"]}
    assert sarvam_by_code["te-IN"]["asr_supported"] is True
    assert sarvam_by_code["te-IN"]["tts_supported"] is True
    assert sarvam_by_code["te-IN"]["tested_quality_status"] == "untested_configured"

    lk_settings = Settings(
        telephony_provider="livekit",
        livekit_url="wss://example.livekit.cloud",
        livekit_api_key="lk_key",
        livekit_api_secret="lk_sec",
        sip_trunk_id="ST_123",
    )
    assert isinstance(get_telephony_provider(lk_settings), LiveKitSIPTelephonyProvider)


def test_confidence_aware_language_detection_does_not_flip_on_single_word() -> None:
    """Verify automatic detection scores confidence and preserves session language on single words."""
    # Single ambiguous word must keep Marathi rather than flipping to English
    res, ask_pref = resolve_conversation_language(current_lang="Marathi", text="ok")
    assert res.language == "Marathi"
    assert res.is_ambiguous is True
    assert ask_pref is False

    # Clear Telugu, French, and Arabic utterances detect accurately
    te, _ = resolve_conversation_language(None, "నాకు డాక్టర్ అపాయింట్‌మెంట్ కావాలి")
    assert te.language == "Telugu"
    assert te.confidence >= 0.9

    fr, _ = resolve_conversation_language(None, "Bonjour, je voudrais un rendez-vous avec le docteur")
    assert fr.language == "French"
    assert fr.confidence >= 0.8

    ar, _ = resolve_conversation_language(None, "مرحبا أريد حجز موعد مع الطبيب")
    assert ar.language == "Arabic"
    assert ar.confidence >= 0.9


def test_global_capabilities_and_telephony_simulator_endpoints() -> None:
    """Verify /api/global/capabilities, /api/voice/language/detect, and telephony workflows."""
    with TestClient(app) as client:
        cap = client.get("/api/global/capabilities")
        assert cap.status_code == 200
        body = cap.json()
        assert body["deployment"]["deployment_mode"] == "central"
        assert body["providers"]["telephony"]["pstn_live"] is False
        assert body["capability_registry"]["total_catalog_languages"] >= 24

        lang_res = client.post(
            "/api/voice/language/detect",
            json={"text": "Hola, quiero una cita con el medico", "current_language": None},
        )
        assert lang_res.status_code == 200
        assert lang_res.json()["language"] == "Spanish"

        # Inbound simulator call -> transfer -> end -> outbound blocked by default
        call_id = f"call-{uuid.uuid4().hex[:8]}"
        inbound = client.post(
            "/api/telephony/inbound",
            json={"call_id": call_id, "caller_number": "+919876543210", "called_number": "+919000000100"},
        )
        assert inbound.status_code == 200
        assert inbound.json()["status"] == "active"
        assert "AI reception assistant" in inbound.json()["ai_disclosure"]

        transfer = client.post(
            f"/api/telephony/{call_id}/transfer",
            json={"target_number": "+91 90000 00100", "reason": "Patient asked for human"},
        )
        assert transfer.status_code == 200
        assert transfer.json()["status"] == "transferred_to_human"

        ended = client.post(f"/api/telephony/{call_id}/end", json={"reason": "completed"})
        assert ended.status_code == 200
        assert ended.json()["status"] == "ended"

        outbound = client.post("/api/telephony/outbound")
        assert outbound.status_code == 403


def test_telephony_hmac_webhook_signature_verification() -> None:
    """Verify HMAC-SHA256 webhook verification rejects tampered or missing signatures."""
    secret = "test-webhook-secret"
    payload = json.dumps({"call_id": "c1"}).encode("utf-8")
    valid_sig = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()

    assert verify_webhook_signature(payload, valid_sig, secret) is True
    assert verify_webhook_signature(payload, f"sha256={valid_sig}", secret) is True
    assert verify_webhook_signature(payload, "bad-sig", secret) is False
    assert verify_webhook_signature(payload, None, secret) is False
