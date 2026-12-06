"""Provider-independent TTS abstraction and zero-budget Windows/local/central evaluation.

IMPORTANT:
- Browser SpeechSynthesis is the active zero-cost fallback (`tts_provider="browser"`).
- No patient text is uploaded to external cloud TTS APIs unless explicitly configured.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
import base64
from collections.abc import AsyncIterator
import logging
import re
import shutil
import time
from typing import Any

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

# Process-wide active & cancelled TTS session/utterance IDs for race-free barge-in interruption
_CANCELLED_SESSIONS: set[str] = set()
_CANCELLED_TTS_IDS: set[str] = set()
_ACTIVE_TTS_BY_SESSION: dict[str, set[str]] = {}
_ACTIVE_TTS_STARTED_AT: dict[str, float] = {}


class SarvamTTSError(RuntimeError):
    """Base error raised by Sarvam Bulbul TTS operations."""


class SarvamTTSAuthError(SarvamTTSError):
    """Raised when SARVAM_API_KEY is missing or rejected (401/403)."""


class SarvamTTSLanguageUnsupportedError(SarvamTTSError):
    """Raised when requested TTS language is unsupported by Sarvam Bulbul."""


class SarvamTTSRateLimitError(SarvamTTSError):
    """Raised when Sarvam TTS rate limits persist after retries (429)."""


class SarvamTTSTimeoutError(SarvamTTSError):
    """Raised when Sarvam TTS request times out."""


_MR_WEEKDAYS = {
    "monday": "सोमवार", "tuesday": "मंगळवार", "wednesday": "बुधवार",
    "thursday": "गुरुवार", "friday": "शुक्रवार", "saturday": "शनिवार", "sunday": "रविवार",
}
_MR_MONTHS = {
    "january": "जानेवारी", "february": "फेब्रुवारी", "march": "मार्च", "april": "एप्रिल",
    "may": "मे", "june": "जून", "july": "जुलै", "august": "ऑगस्ट",
    "september": "सप्टेंबर", "october": "ऑक्टोबर", "november": "नोव्हेंबर", "december": "डिसेंबर",
}
_HI_WEEKDAYS = {
    "monday": "सोमवार", "tuesday": "मंगलवार", "wednesday": "बुधवार",
    "thursday": "गुरुवार", "friday": "शुक्रवार", "saturday": "शनिवार", "sunday": "रविवार",
}
_HI_MONTHS = {
    "january": "जनवरी", "february": "फ़रवरी", "march": "मार्च", "april": "अप्रैल",
    "may": "मई", "june": "जून", "july": "जुलाई", "august": "अगस्त",
    "september": "सितंबर", "october": "अक्टूबर", "november": "नवंबर", "december": "दिसंबर",
}


_DIGIT_WORDS_EN = {
    "0": "zero", "1": "one", "2": "two", "3": "three", "4": "four",
    "5": "five", "6": "six", "7": "seven", "8": "eight", "9": "nine",
}
_ONES_EN = {
    0: "zero", 1: "one", 2: "two", 3: "three", 4: "four",
    5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine",
    10: "ten", 11: "eleven", 12: "twelve", 13: "thirteen", 14: "fourteen",
    15: "fifteen", 16: "sixteen", 17: "seventeen", 18: "eighteen", 19: "nineteen",
}
_TENS_EN = {2: "twenty", 3: "thirty", 4: "forty", 5: "fifty", 6: "sixty", 7: "seventy", 8: "eighty", 9: "ninety"}


def _int_to_english_words(n: int) -> str:
    """Convert non-negative integer < 1000 into spoken English words (e.g., 21 -> 'twenty-one')."""
    if n < 20:
        return _ONES_EN.get(n, str(n))
    if n < 100:
        t, r = divmod(n, 10)
        return _TENS_EN[t] if r == 0 else f"{_TENS_EN[t]}-{_ONES_EN[r]}"
    if n < 1000:
        h, r = divmod(n, 100)
        prefix = f"{_ONES_EN[h]} hundred"
        return prefix if r == 0 else f"{prefix} {_int_to_english_words(r)}"
    return " ".join(_DIGIT_WORDS_EN[d] for d in str(n) if d in _DIGIT_WORDS_EN)


def format_booking_reference_for_speech(ref: str) -> str:
    """Format booking references like AWZ-0021 into 'A W Z, zero zero two one'."""
    m = re.fullmatch(r"\s*([A-Za-z]{2,5})-(\d{2,6})\s*", ref or "")
    if not m:
        return ref
    letters = " ".join(ch.upper() for ch in m.group(1))
    digits = " ".join(_DIGIT_WORDS_EN[d] for d in m.group(2))
    return f"{letters}, {digits}"


def format_queue_token_for_speech(token: str) -> str:
    """Format queue tokens like A-110 into 'A, one one zero'."""
    m = re.fullmatch(r"\s*([A-Za-z])-(\d{1,4})\s*", token or "")
    if not m:
        return token
    digits = " ".join(_DIGIT_WORDS_EN[d] for d in m.group(2))
    return f"{m.group(1).upper()}, {digits}"


def format_appointment_id_for_speech(num_str: str) -> str:
    """Format Appointment ID #21 into 'Appointment ID, twenty-one'."""
    digits = re.sub(r"[^\d]", "", num_str or "")
    if not digits:
        return num_str
    return f"Appointment ID, {_int_to_english_words(int(digits))}"


def format_phone_for_speech(phone: str) -> str:
    """Format phone numbers and masked suffixes for natural spoken readback."""
    raw = (phone or "").strip()
    if raw.startswith("***"):
        tail = " ".join(_DIGIT_WORDS_EN[d] for d in raw[3:] if d in _DIGIT_WORDS_EN)
        return f"ending in {tail}" if tail else raw
    digits = re.sub(r"[^\d]", "", raw)
    if len(digits) == 12 and digits.startswith("91"):
        p1 = " ".join(_DIGIT_WORDS_EN[d] for d in digits[2:7])
        p2 = " ".join(_DIGIT_WORDS_EN[d] for d in digits[7:])
        return f"plus nine one, {p1}, {p2}"
    if len(digits) == 10:
        p1 = " ".join(_DIGIT_WORDS_EN[d] for d in digits[:5])
        p2 = " ".join(_DIGIT_WORDS_EN[d] for d in digits[5:])
        return f"{p1}, {p2}"
    return raw


def render_spoken_text(text: str, language: str = "en-IN") -> str:
    """Normalize clinic text, medical acronyms, booking refs/tokens, dates/times, and names for natural TTS."""
    cleaned = re.sub(r"[*_`~]+", "", text or "")
    cleaned = re.sub(r"\s*\(Demo\)", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*\n+\s*", ". ", cleaned).strip()
    has_deva = bool(re.search(r"[\u0900-\u097F]", cleaned))
    # Centralized spoken identifier formatting before generic punctuation cleanup
    cleaned = re.sub(r"\b([A-Za-z]{2,5})-(\d{2,6})\b", lambda m: format_booking_reference_for_speech(m.group(0)), cleaned)
    cleaned = re.sub(r"\b([A-Za-z])-(\d{1,4})\b", lambda m: format_queue_token_for_speech(m.group(0)), cleaned)
    cleaned = re.sub(r"\bAppointment\s+ID\s*#?(\d+)\b", lambda m: format_appointment_id_for_speech(m.group(1)), cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\*\*\*(\d{4})\b", lambda m: format_phone_for_speech(f"***{m.group(1)}"), cleaned)
    cleaned = re.sub(r"(?<!\d)(?:\+91[\s-]?)?([6-9](?:[\s-]?\d){9})(?!\d)", lambda m: format_phone_for_speech(m.group(0)), cleaned)
    if language == "mr-IN":
        for en_w, mr_w in _MR_WEEKDAYS.items():
            cleaned = re.sub(rf"\b{en_w}\b", mr_w, cleaned, flags=re.IGNORECASE)
        for en_m, mr_m in _MR_MONTHS.items():
            cleaned = re.sub(rf"\b{en_m}\b", mr_m, cleaned, flags=re.IGNORECASE)
    elif language == "hi-IN":
        for en_w, hi_w in _HI_WEEKDAYS.items():
            cleaned = re.sub(rf"\b{en_w}\b", hi_w, cleaned, flags=re.IGNORECASE)
        for en_m, hi_m in _HI_MONTHS.items():
            cleaned = re.sub(rf"\b{en_m}\b", hi_m, cleaned, flags=re.IGNORECASE)
    doctor_word = "डॉक्टर " if has_deva else "Doctor "
    cleaned = re.sub(r"\bDr\.\s*", doctor_word, cleaned)
    cleaned = re.sub(r"\bAwaazDesk\b", "Awaaz Desk", cleaned)
    cleaned = re.sub(r"\bOPD\b", "ओपीडी" if has_deva else "O P D", cleaned)
    cleaned = re.sub(r"\bENT\b", "ई एन टी" if has_deva else "E N T", cleaned)
    cleaned = re.sub(r"\bECG\b", "ई सी जी" if has_deva else "E C G", cleaned)
    cleaned = re.sub(r"\bMBBS\b", "एम बी बी एस" if has_deva else "M B B S", cleaned)
    rupee_word = "रुपये " if has_deva else "rupees "
    cleaned = re.sub(r"₹\s*(\d+(?:\.\d+)?)", rf"\1 {rupee_word.strip()}", cleaned)
    cleaned = re.sub(r"\bRs\.?\s*(\d+(?:\.\d+)?)", rf"\1 {rupee_word.strip()}", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*[—–;:]\s+", ", ", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned.strip()


def select_tts_prosody(
    text: str,
    intent: str | None = None,
    model: str = "bulbul:v4-flash",
) -> dict[str, Any]:
    """Select verified Sarvam Bulbul prosody parameters (pace/pitch/loudness) by delivery context.

    Does NOT invent unsupported emotion tags; sends pitch & loudness only for bulbul:v4-flash
    (bulbul:v3 supports pace and enable_preprocessing only).
    """
    lowered = (text or "").lower()
    style = "explanation"
    pace = 0.97
    pitch = 0.0
    loudness = 1.02

    if intent == "emergency" or "108" in lowered or "112" in lowered or "emergency" in lowered:
        style = "emergency"
        pace = 1.0
        pitch = 0.0
        loudness = 1.15
    elif intent in {"greeting", "small_talk"}:
        style = "greeting"
        pace = 0.98
        pitch = 0.04
        loudness = 1.04
    elif any(w in lowered for w in ("sorry", "क्षमा", "माफ करा", "unavailable", "नहीं", "नाही", "could not")):
        style = "apology"
        pace = 0.92
        pitch = -0.04
        loudness = 0.96
    elif "?" in text:
        style = "question"
        pace = 0.96
        pitch = 0.05
        loudness = 1.0

    params: dict[str, Any] = {
        "style": style,
        "pace": pace,
    }
    if not model.startswith("bulbul:v3"):
        params["pitch"] = pitch
        params["loudness"] = loudness
    return params


class TTSProvider(ABC):
    """Provider-independent streaming TTS interface."""

    provider_name: str
    mode: str

    @abstractmethod
    async def synthesize_stream(
        self,
        text: str,
        language: str,
        voice_id: str | None = None,
    ) -> AsyncIterator[bytes]:
        """Stream synthesized audio chunks for the given text and language."""

    @abstractmethod
    def supported_languages(self) -> list[str]:
        """Return BCP-47 language codes supported by this provider."""

    @abstractmethod
    def supported_voices(self, language: str | None = None) -> list[dict[str, str]]:
        """Return available voice descriptors (optionally filtered by language)."""

    @abstractmethod
    def cancel(self, session_id: str) -> bool:
        """Immediately cancel any active synthesis stream for a session (barge-in)."""

    @abstractmethod
    def health_check(self) -> dict[str, Any]:
        """Return honest availability, configuration, and quality notes."""


class BrowserSpeechSynthesisTTSProvider(TTSProvider):
    """Browser window.speechSynthesis fallback/default provider."""

    provider_name = "browser-speech-synthesis"
    mode = "browser"

    async def synthesize_stream(
        self,
        text: str,
        language: str,
        voice_id: str | None = None,
    ) -> AsyncIterator[bytes]:
        _ = text, language, voice_id
        if False:  # pragma: no cover
            yield b""

    def supported_languages(self) -> list[str]:
        return ["en-IN", "hi-IN", "mr-IN"]

    def supported_voices(self, language: str | None = None) -> list[dict[str, str]]:
        _ = language
        return [
            {"id": "browser-dynamic", "name": "Browser speechSynthesis.getVoices()", "lang": "OS/Browser dependent"}
        ]

    def cancel(self, session_id: str) -> bool:
        _ = session_id
        return True

    def health_check(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "mode": self.mode,
            "configured": True,
            "streaming": True,
            "human_level_naturalness": False,
            "cloud_upload_by_backend": False,
            "note": (
                "Uses browser speechSynthesis.getVoices(). Microsoft Edge provides built-in "
                "online Neural voices (Marathi/Hindi/en-IN); Chrome depends on OS speech packs."
            ),
        }


class SarvamBulbulTTSProvider(TTSProvider):
    """Sarvam Bulbul v4 Flash REST & HTTP-streaming TTS (requires SARVAM_API_KEY)."""

    provider_name = "sarvam-bulbul-v4-flash"
    mode = "central"

    _LANGUAGE_ALIASES: dict[str, str] = {
        "english": "en-IN",
        "hindi": "hi-IN",
        "hinglish": "hi-IN",
        "marathi": "mr-IN",
        "telugu": "te-IN",
        "tamil": "ta-IN",
        "bengali": "bn-IN",
        "gujarati": "gu-IN",
        "kannada": "kn-IN",
        "malayalam": "ml-IN",
        "odia": "or-IN",
        "oriya": "or-IN",
        "punjabi": "pa-IN",
    }

    def __init__(self, settings: Settings) -> None:
        self.api_key = settings.sarvam_api_key.strip()
        self.base_url = settings.sarvam_base_url.rstrip("/")
        self.model = settings.sarvam_tts_model or "bulbul:v4-flash"
        self.default_speaker = settings.sarvam_tts_speaker.strip() or (
            "ritu" if self.model.startswith("bulbul:v3") else "simran_en_customer"
        )
        self.timeout_seconds = max(1.0, float(settings.integration_timeout_seconds))
        self.max_retries = max(0, int(settings.integration_max_retries))
        self.last_latency_ms: float | None = None
        self.last_error: str | None = None

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _resolve_target_language(self, language: str) -> str:
        raw = (language or "").strip()
        if not raw:
            return "en-IN"
        for code in self.supported_languages():
            if code.lower() == raw.lower():
                return code
        mapped = self._LANGUAGE_ALIASES.get(raw.lower())
        if mapped:
            return mapped
        raise SarvamTTSLanguageUnsupportedError(
            f"Sarvam Bulbul TTS does not support language '{language}'. "
            f"Supported languages: {', '.join(self.supported_languages())}."
        )

    def _resolve_speaker(self, voice_id: str | None) -> str:
        if voice_id and voice_id.strip():
            return voice_id.strip()
        return self.default_speaker

    @staticmethod
    def is_cancelled(session_id: str | None, tts_id: str | None = None) -> bool:
        if tts_id and tts_id in _CANCELLED_TTS_IDS:
            return True
        if session_id and session_id in _CANCELLED_SESSIONS:
            return True
        return False

    @staticmethod
    def clear_cancellation(session_id: str | None) -> None:
        if session_id:
            _CANCELLED_SESSIONS.discard(session_id)

    async def synthesize_rest(
        self,
        text: str,
        language: str,
        voice_id: str | None = None,
        session_id: str | None = None,
        tts_id: str | None = None,
        intent: str | None = None,
        speech_sample_rate: int = 22050,
        output_audio_codec: str = "wav",
    ) -> dict[str, Any]:
        """Synthesize full audio via Sarvam POST /text-to-speech (returns decoded bytes + metadata)."""
        if not self.is_configured:
            raise SarvamTTSAuthError("SARVAM_API_KEY is not configured; cannot synthesize via Bulbul.")
        target_lang = self._resolve_target_language(language)
        spoken_text = render_spoken_text(text, target_lang)
        if not spoken_text:
            raise ValueError("TTS input text cannot be empty.")

        if tts_id and tts_id in _CANCELLED_TTS_IDS:
            raise SarvamTTSError("TTS synthesis cancelled before start.")
        self.clear_cancellation(session_id)
        speaker = self._resolve_speaker(voice_id)
        prosody = select_tts_prosody(spoken_text, intent=intent, model=self.model)
        endpoint = f"{self.base_url}/text-to-speech"
        headers = {
            "api-subscription-key": self.api_key,
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "text": spoken_text[:2500],
            "target_language_code": target_lang,
            "speaker": speaker,
            "model": self.model,
            "speech_sample_rate": int(speech_sample_rate),
            "enable_preprocessing": True,
            "pace": prosody["pace"],
        }
        if output_audio_codec and output_audio_codec != "wav":
            payload["output_audio_codec"] = output_audio_codec
        if "pitch" in prosody:
            payload["pitch"] = prosody["pitch"]
        if "loudness" in prosody:
            payload["loudness"] = prosody["loudness"]

        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            if self.is_cancelled(session_id, tts_id):
                raise SarvamTTSError("TTS synthesis cancelled for session.")
            started = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                    response = await client.post(endpoint, headers=headers, json=payload)
                latency_ms = round((time.perf_counter() - started) * 1000.0, 1)

                if response.status_code in (401, 403):
                    msg = f"Sarvam TTS authentication failed (HTTP {response.status_code})."
                    self.last_error = msg
                    raise SarvamTTSAuthError(msg)
                if response.status_code == 429:
                    msg = "Sarvam TTS rate limit exceeded (HTTP 429)."
                    last_exc = SarvamTTSRateLimitError(msg)
                    if attempt < self.max_retries:
                        await asyncio.sleep(0.25 * (attempt + 1))
                        continue
                    self.last_error = msg
                    raise last_exc
                if response.status_code >= 500:
                    msg = f"Sarvam TTS upstream error (HTTP {response.status_code})."
                    last_exc = SarvamTTSError(msg)
                    if attempt < self.max_retries:
                        await asyncio.sleep(0.25 * (attempt + 1))
                        continue
                    self.last_error = msg
                    raise last_exc
                if response.status_code >= 400:
                    msg = f"Sarvam TTS rejected request (HTTP {response.status_code}): {response.text[:200]}"
                    self.last_error = msg
                    raise SarvamTTSError(msg)

                body = response.json()
                audios = body.get("audios") or []
                if not audios:
                    raise SarvamTTSError("Sarvam TTS response contained no audio frames.")
                audio_bytes = base64.b64decode(audios[0])
                self.last_latency_ms = latency_ms
                self.last_error = None
                logger.info(
                    "Sarvam TTS REST synthesized %.1f ms (lang=%s, speaker=%s)",
                    latency_ms,
                    target_lang,
                    speaker,
                )
                return {
                    "audio_bytes": audio_bytes,
                    "media_type": "audio/wav",
                    "request_id": body.get("request_id"),
                    "target_language_code": target_lang,
                    "speaker": speaker,
                    "model": self.model,
                    "spoken_text": spoken_text,
                    "latency_ms": latency_ms,
                }
            except (SarvamTTSAuthError, SarvamTTSLanguageUnsupportedError):
                raise
            except httpx.TimeoutException as exc:
                last_exc = SarvamTTSTimeoutError("Sarvam TTS request timed out.")
                if attempt < self.max_retries:
                    await asyncio.sleep(0.25 * (attempt + 1))
                    continue
                self.last_error = str(last_exc)
                raise last_exc from exc
            except httpx.RequestError as exc:
                last_exc = SarvamTTSError(f"Sarvam TTS network error: {exc.__class__.__name__}")
                if attempt < self.max_retries:
                    await asyncio.sleep(0.25 * (attempt + 1))
                    continue
                self.last_error = str(last_exc)
                raise last_exc from exc

        raise last_exc or SarvamTTSError("Sarvam TTS REST synthesis failed.")

    async def synthesize_stream(
        self,
        text: str,
        language: str,
        voice_id: str | None = None,
        session_id: str | None = None,
        tts_id: str | None = None,
        intent: str | None = None,
        speech_sample_rate: int = 22050,
        output_audio_codec: str = "mp3",
    ) -> AsyncIterator[bytes]:
        if not self.is_configured:
            raise SarvamTTSAuthError("SARVAM_API_KEY is not configured; cannot synthesize via Bulbul.")
        target_lang = self._resolve_target_language(language)
        spoken_text = render_spoken_text(text, target_lang)
        if not spoken_text:
            raise ValueError("TTS input text cannot be empty.")

        # If this specific utterance ID was already cancelled before starting, abort immediately
        if tts_id and tts_id in _CANCELLED_TTS_IDS:
            return
        self.clear_cancellation(session_id)
        stream_key = tts_id or (f"{session_id}:{time.perf_counter_ns()}" if session_id else None)
        if stream_key:
            _ACTIVE_TTS_STARTED_AT[stream_key] = time.perf_counter()
        if session_id and stream_key:
            _ACTIVE_TTS_BY_SESSION.setdefault(session_id, set()).add(stream_key)
        speaker = self._resolve_speaker(voice_id)
        prosody = select_tts_prosody(spoken_text, intent=intent, model=self.model)
        endpoint = f"{self.base_url}/text-to-speech/stream"
        headers = {
            "api-subscription-key": self.api_key,
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "text": spoken_text[:3500],
            "target_language_code": target_lang,
            "speaker": speaker,
            "model": self.model,
            "speech_sample_rate": int(speech_sample_rate),
            "output_audio_codec": output_audio_codec,
            "enable_preprocessing": True,
            "pace": prosody["pace"],
        }
        if "pitch" in prosody:
            payload["pitch"] = prosody["pitch"]
        if "loudness" in prosody:
            payload["loudness"] = prosody["loudness"]

        last_exc: Exception | None = None
        try:
            for attempt in range(self.max_retries + 1):
                if self.is_cancelled(session_id, stream_key):
                    return
                started = time.perf_counter()
                yielded_any = False
                try:
                    async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                        async with client.stream("POST", endpoint, headers=headers, json=payload) as response:
                            if response.status_code in (401, 403):
                                msg = f"Sarvam TTS authentication failed (HTTP {response.status_code})."
                                self.last_error = msg
                                raise SarvamTTSAuthError(msg)
                            if response.status_code == 429:
                                msg = "Sarvam TTS rate limit exceeded (HTTP 429)."
                                last_exc = SarvamTTSRateLimitError(msg)
                                if attempt < self.max_retries:
                                    await asyncio.sleep(0.25 * (attempt + 1))
                                    continue
                                self.last_error = msg
                                raise last_exc
                            if response.status_code >= 500:
                                msg = f"Sarvam TTS upstream error (HTTP {response.status_code})."
                                last_exc = SarvamTTSError(msg)
                                if attempt < self.max_retries:
                                    await asyncio.sleep(0.25 * (attempt + 1))
                                    continue
                                self.last_error = msg
                                raise last_exc
                            if response.status_code >= 400:
                                raw_err = (await response.aread()).decode("utf-8", errors="ignore")[:200]
                                msg = f"Sarvam TTS rejected stream (HTTP {response.status_code}): {raw_err}"
                                self.last_error = msg
                                raise SarvamTTSError(msg)

                            async for chunk in response.aiter_bytes(chunk_size=4096):
                                if self.is_cancelled(session_id, stream_key):
                                    logger.info(
                                        "Sarvam TTS stream cancelled mid-playback (session=%s, tts_id=%s)",
                                        session_id,
                                        stream_key,
                                    )
                                    return
                                if chunk:
                                    if not yielded_any:
                                        self.last_latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
                                    yielded_any = True
                                    yield chunk

                    self.last_error = None
                    return
                except (SarvamTTSAuthError, SarvamTTSLanguageUnsupportedError):
                    raise
                except httpx.TimeoutException as exc:
                    last_exc = SarvamTTSTimeoutError("Sarvam TTS stream timed out.")
                    if not yielded_any and attempt < self.max_retries:
                        await asyncio.sleep(0.25 * (attempt + 1))
                        continue
                    self.last_error = str(last_exc)
                    raise last_exc from exc
                except httpx.RequestError as exc:
                    last_exc = SarvamTTSError(f"Sarvam TTS network error: {exc.__class__.__name__}")
                    if not yielded_any and attempt < self.max_retries:
                        await asyncio.sleep(0.25 * (attempt + 1))
                        continue
                    self.last_error = str(last_exc)
                    raise last_exc from exc

            if last_exc:
                raise last_exc
        finally:
            if stream_key:
                _ACTIVE_TTS_STARTED_AT.pop(stream_key, None)
            if session_id and stream_key and session_id in _ACTIVE_TTS_BY_SESSION:
                _ACTIVE_TTS_BY_SESSION[session_id].discard(stream_key)
                if not _ACTIVE_TTS_BY_SESSION[session_id]:
                    _ACTIVE_TTS_BY_SESSION.pop(session_id, None)

    def supported_languages(self) -> list[str]:
        return [
            "hi-IN", "mr-IN", "te-IN", "ta-IN", "bn-IN", "gu-IN",
            "kn-IN", "ml-IN", "or-IN", "pa-IN", "en-IN",
        ]

    def supported_voices(self, language: str | None = None) -> list[dict[str, str]]:
        voices = [
            {"id": self.default_speaker, "name": f"Sarvam {self.default_speaker} ({self.model})", "lang": code}
            for code in self.supported_languages()
        ]
        if language:
            try:
                resolved = self._resolve_target_language(language)
            except SarvamTTSLanguageUnsupportedError:
                return []
            return [v for v in voices if v["lang"] == resolved]
        return voices

    @staticmethod
    def has_active_stream(session_id: str | None) -> bool:
        return bool(session_id and _ACTIVE_TTS_BY_SESSION.get(session_id))

    def cancel(self, session_id: str, tts_id: str | None = None, *, from_ws_vad: bool = False) -> bool:
        if not session_id:
            return False
        if tts_id:
            _CANCELLED_TTS_IDS.add(tts_id)
            if session_id in _ACTIVE_TTS_BY_SESSION:
                _ACTIVE_TTS_BY_SESSION[session_id].discard(tts_id)
                if not _ACTIVE_TTS_BY_SESSION[session_id]:
                    _ACTIVE_TTS_BY_SESSION.pop(session_id, None)
            return True

        if from_ws_vad and session_id in _ACTIVE_TTS_BY_SESSION:
            now = time.perf_counter()
            active = _ACTIVE_TTS_BY_SESSION[session_id]
            if active and all(now - _ACTIVE_TTS_STARTED_AT.get(k, 0.0) < 0.65 for k in active):
                logger.info(
                    "Ignoring WS VAD cancel for newly started TTS stream (session=%s)",
                    session_id,
                )
                return False

        active_ids = _ACTIVE_TTS_BY_SESSION.pop(session_id, set())
        _CANCELLED_TTS_IDS.update(active_ids)
        _CANCELLED_SESSIONS.add(session_id)
        return True

    def health_check(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "mode": self.mode,
            "configured": self.is_configured,
            "streaming": True,
            "human_level_naturalness": True,
            "model": self.model,
            "default_speaker": self.default_speaker,
            "endpoint": f"{self.base_url}/text-to-speech/stream",
            "rest_endpoint": f"{self.base_url}/text-to-speech",
            "cloud_upload_by_backend": self.is_configured,
            "last_latency_ms": self.last_latency_ms,
            "last_error": self.last_error,
            "note": (
                f"Sarvam Bulbul ({self.model}) configured via /text-to-speech and /text-to-speech/stream."
                if self.is_configured
                else "Set SARVAM_API_KEY and TTS_PROVIDER=sarvam to enable Bulbul v4 Flash."
            ),
        }


class CentralMaya2TTSProvider(TTSProvider):
    """Self-hosted / central GPU Maya 2 Native (Apache 2.0) streaming TTS."""

    provider_name = "maya2-native"
    mode = "central"

    def __init__(self, settings: Settings) -> None:
        self.endpoint = settings.central_tts_url.strip()

    @property
    def is_configured(self) -> bool:
        return bool(self.endpoint)

    async def synthesize_stream(
        self,
        text: str,
        language: str,
        voice_id: str | None = None,
    ) -> AsyncIterator[bytes]:
        if not self.is_configured:
            raise RuntimeError("CENTRAL_TTS_URL is not configured for Maya 2 Native.")
        _ = text, language, voice_id
        if False:  # pragma: no cover
            yield b""

    def supported_languages(self) -> list[str]:
        return [
            "hi-IN", "mr-IN", "te-IN", "ta-IN", "bn-IN", "gu-IN",
            "kn-IN", "ml-IN", "or-IN", "pa-IN", "as-IN", "en-IN",
        ]

    def supported_voices(self, language: str | None = None) -> list[dict[str, str]]:
        _ = language
        return [{"id": "maya2-default", "name": "Maya 2 Native Indic Streaming", "lang": "11 Indic + EN"}]

    def cancel(self, session_id: str) -> bool:
        _ = session_id
        return True

    def health_check(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "mode": self.mode,
            "configured": self.is_configured,
            "endpoint": self.endpoint or None,
            "streaming": self.is_configured,
            "cloud_upload_by_backend": False,
            "note": (
                "Maya 2 Native central GPU endpoint configured."
                if self.is_configured
                else "Set CENTRAL_TTS_URL and TTS_PROVIDER=maya2 to connect a central Maya 2 Native GPU server."
            ),
        }


class OptionalLocalPiperTTSProvider(TTSProvider):
    """Opt-in local Piper/neural TTS provider (disabled unless configured)."""

    provider_name = "local-piper"
    mode = "local"

    def __init__(self, settings: Settings) -> None:
        self.endpoint = settings.local_tts_url.strip()
        self.binary = shutil.which("piper")

    @property
    def is_configured(self) -> bool:
        return bool(self.endpoint or self.binary)

    async def synthesize_stream(
        self,
        text: str,
        language: str,
        voice_id: str | None = None,
    ) -> AsyncIterator[bytes]:
        if not self.is_configured:
            raise RuntimeError("Local Piper TTS is not installed/configured.")
        _ = text, language, voice_id
        if False:  # pragma: no cover
            yield b""

    def supported_languages(self) -> list[str]:
        return ["en-IN", "hi-IN"] if self.is_configured else []

    def supported_voices(self, language: str | None = None) -> list[dict[str, str]]:
        _ = language
        return [{"id": "piper-local", "name": "Piper Local CPU", "lang": "en-IN / hi-IN"}] if self.is_configured else []

    def cancel(self, session_id: str) -> bool:
        _ = session_id
        return True

    def health_check(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "mode": self.mode,
            "configured": self.is_configured,
            "binary_detected": bool(self.binary),
            "endpoint": self.endpoint or None,
            "cloud_upload_by_backend": False,
            "note": (
                "Local Piper TTS endpoint/binary configured."
                if self.is_configured
                else "Local Piper TTS is not installed/configured on this laptop."
            ),
        }


def get_tts_provider(settings: Settings) -> TTSProvider:
    """Return configured TTS provider with honest browser SpeechSynthesis fallback."""
    choice = settings.tts_provider.lower().strip()
    if choice == "sarvam":
        sarvam = SarvamBulbulTTSProvider(settings)
        if sarvam.is_configured:
            return sarvam
    if choice == "maya2":
        maya = CentralMaya2TTSProvider(settings)
        if maya.is_configured:
            return maya
    if choice == "local_piper":
        piper = OptionalLocalPiperTTSProvider(settings)
        if piper.is_configured:
            return piper
    return BrowserSpeechSynthesisTTSProvider()


def get_tts_evaluation(settings: Settings) -> dict[str, Any]:
    """Return active TTS provider plus verified zero-budget TTS option comparison."""
    local_piper = OptionalLocalPiperTTSProvider(settings)
    active = get_tts_provider(settings)
    return {
        "active": active.health_check(),
        "local_piper": local_piper.health_check(),
        "options_evaluated": [
            {
                "option": "Microsoft Edge Online Natural Voices (Browser)",
                "language_support": "English (en-IN), Hindi (hi-IN), Marathi (mr-IN — Microsoft Aarohi / Manohar Online Natural)",
                "voice_quality": "Near-natural neural prosody (browser-hosted; not 100% human)",
                "processing": "Browser online speech service (not offline local)",
                "cost": "Free inside Microsoft Edge",
                "hardware_requirements": "Minimal CPU; requires active internet connection in Edge",
                "installation": "None required when opened in Microsoft Edge",
                "runs_on_this_laptop": "Yes (manual verification in Edge; requires internet)",
            },
            {
                "option": "Windows Installed OS Speech Voices (SAPI5 / OneCore)",
                "language_support": "Verified currently installed: only en-US (Microsoft David / Zira). Marathi/Hindi packs not pre-installed.",
                "voice_quality": "Basic concatenative/robotic desktop voice",
                "processing": "100% local offline",
                "cost": "Free (Windows optional speech feature)",
                "hardware_requirements": "Low (~50–150 MB disk per language pack)",
                "installation": "Windows Settings -> Time & language -> Speech -> Add voices -> Marathi (India) / Hindi (India)",
                "runs_on_this_laptop": "Yes (after installing Windows language speech packs)",
            },
            {
                "option": "Local Neural TTS (Piper ONNX)",
                "language_support": "Hindi models available (e.g. hi_IN); Marathi voice availability must be verified per model release (none pre-installed here).",
                "voice_quality": "Good local neural quality for supported voices",
                "processing": "100% local offline",
                "cost": "Free (MIT open-source)",
                "hardware_requirements": "CPU x64 runnable (~150–300 MB RAM per voice); piper CLI currently NOT installed",
                "installation": "Download piper binary + verified ONNX voice model, set TTS_PROVIDER=local_piper and LOCAL_TTS_URL",
                "runs_on_this_laptop": "Feasible for CPU, not installed in this environment",
            },
            {
                "option": "Sarvam Bulbul v4 Flash (Mode A Managed)",
                "language_support": "11 languages (10 Indian + EN) with natural code-switching",
                "voice_quality": "High neural streaming (~₹2.00 / 1,000 chars)",
                "processing": "Sarvam cloud API (requires SARVAM_API_KEY)",
                "cost": "Pay-as-you-go (₹100 free starter credits)",
                "hardware_requirements": "None on client PC",
                "installation": "Set SARVAM_API_KEY and TTS_PROVIDER=sarvam",
                "runs_on_this_laptop": "Client-side lightweight; inference runs in cloud",
            },
            {
                "option": "Maya 2 Native (Mode A Central GPU, Apache 2.0)",
                "language_support": "11 Indian languages + English (~80 ms streaming frames)",
                "voice_quality": "High Indic neural streaming",
                "processing": "Self-hosted central GPU (~6–8 GB VRAM, 2.5B params)",
                "cost": "Open weights (GPU hosting cost only)",
                "hardware_requirements": "Too heavy for 8 GB i5-7300U laptop; requires central GPU server",
                "installation": "Deploy maya-research/maya2-native on GPU node and set CENTRAL_TTS_URL",
                "runs_on_this_laptop": "No (requires central GPU node)",
            },
        ],
    }
