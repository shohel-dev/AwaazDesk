"""Global language capability registry reporting actual ASR, TTS, streaming, and test status."""

from __future__ import annotations

from typing import Any

from app.config import Settings
from app.services.asr_provider import get_asr_provider
from app.services.tts_provider import get_tts_provider

TARGET_LANGUAGE_CATALOG: list[dict[str, str]] = [
    # Prioritized Indian languages
    {"code": "hi-IN", "name": "Hindi", "region": "India"},
    {"code": "mr-IN", "name": "Marathi", "region": "India"},
    {"code": "te-IN", "name": "Telugu", "region": "India"},
    {"code": "ta-IN", "name": "Tamil", "region": "India"},
    {"code": "bn-IN", "name": "Bengali", "region": "India"},
    {"code": "gu-IN", "name": "Gujarati", "region": "India"},
    {"code": "kn-IN", "name": "Kannada", "region": "India"},
    {"code": "ml-IN", "name": "Malayalam", "region": "India"},
    {"code": "pa-IN", "name": "Punjabi", "region": "India"},
    {"code": "or-IN", "name": "Odia", "region": "India"},
    {"code": "as-IN", "name": "Assamese", "region": "India"},
    {"code": "ur-IN", "name": "Urdu", "region": "India"},
    {"code": "ne-NP", "name": "Nepali", "region": "India / Nepal"},
    # Prioritized International languages
    {"code": "en-IN", "name": "English (India & Global)", "region": "Global"},
    {"code": "fr-FR", "name": "French", "region": "International"},
    {"code": "es-ES", "name": "Spanish", "region": "International"},
    {"code": "de-DE", "name": "German", "region": "International"},
    {"code": "ar-SA", "name": "Arabic", "region": "International"},
    {"code": "pt-BR", "name": "Portuguese", "region": "International"},
    {"code": "it-IT", "name": "Italian", "region": "International"},
    {"code": "zh-CN", "name": "Chinese (Mandarin)", "region": "International"},
    {"code": "ja-JP", "name": "Japanese", "region": "International"},
    {"code": "ko-KR", "name": "Korean", "region": "International"},
    {"code": "tr-TR", "name": "Turkish", "region": "International"},
]

# Only languages whose NLU/workflow & speech support were directly exercised in tests
_TESTED_NLU_CODES = {"hi-IN", "mr-IN", "en-IN"}


def build_capability_registry(settings: Settings) -> dict[str, Any]:
    """Compute per-language ASR, TTS, streaming, voice, and tested quality matrix."""
    asr = get_asr_provider(settings)
    tts = get_tts_provider(settings)
    asr_langs = set(asr.supported_languages())
    tts_langs = set(tts.supported_languages())
    asr_health = asr.health_check()
    tts_health = tts.health_check()
    asr_streaming = bool(asr_health.get("streaming"))
    tts_streaming = bool(tts_health.get("streaming"))
    is_sarvam_active = asr.provider_name == "sarvam-saaras" or tts.provider_name == "sarvam-bulbul-v4-flash"

    entries: list[dict[str, Any]] = []
    for item in TARGET_LANGUAGE_CATALOG:
        code = item["code"]
        has_asr = code in asr_langs
        has_tts = code in tts_langs
        streaming = asr_streaming and tts_streaming

        if has_asr and has_tts:
            if is_sarvam_active:
                quality_status = "untested_configured"
            elif code in _TESTED_NLU_CODES:
                # Browser audio remains OS/browser dependent; never claim live PSTN/audio tested if unverified
                quality_status = "nlu_tested_browser_audio_dependent"
            else:
                quality_status = "untested_configured"
        elif has_asr or has_tts:
            quality_status = "partial_support_untested"
        else:
            quality_status = "provider_not_configured"

        entries.append(
            {
                "code": code,
                "name": item["name"],
                "region": item["region"],
                "asr_supported": has_asr,
                "tts_supported": has_tts,
                "asr_streaming_supported": asr_streaming and has_asr,
                "tts_streaming_supported": tts_streaming and has_tts,
                "streaming_supported": streaming and has_asr and has_tts,
                "voice_available": has_tts,
                "live_verified": False,
                "tested_quality_status": quality_status,
            }
        )

    return {
        "asr_provider": asr.provider_name,
        "tts_provider": tts.provider_name,
        "asr_streaming": asr_streaming,
        "tts_streaming": tts_streaming,
        "live_verified": False,
        "total_catalog_languages": len(entries),
        "fully_supported_count": sum(1 for e in entries if e["asr_supported"] and e["tts_supported"]),
        "languages": entries,
    }
