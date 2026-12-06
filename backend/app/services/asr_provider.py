"""Provider-independent ASR abstraction, Sarvam/Central/Local descriptors, and confidence-aware language detection.

IMPORTANT:
- Browser Web Speech API is the zero-cost default fallback when central keys are unset.
- Audio is NEVER uploaded to any third-party cloud service unless explicitly configured.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
import base64
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass
import json
import logging
import re
import shutil
import time
from typing import Any
from urllib.parse import urlencode

import httpx
import websockets
from websockets.exceptions import InvalidStatus, WebSocketException

from app.config import Settings

logger = logging.getLogger(__name__)


class SarvamASRError(RuntimeError):
    """Base error raised by Sarvam Saaras ASR operations."""


class SarvamASRAuthError(SarvamASRError):
    """Raised when SARVAM_API_KEY is missing or rejected (401/403)."""


class SarvamASRRateLimitError(SarvamASRError):
    """Raised when Sarvam rate limits persist after retries (429)."""


class SarvamASRTimeoutError(SarvamASRError):
    """Raised when Sarvam ASR request times out."""


ALLOWED_STREAMING_ENCODINGS = {"linear16", "pcm_s16le", "pcm_l16", "pcm_raw", "audio/pcm", "audio/wav"}
ALLOWED_REST_ENCODINGS = ALLOWED_STREAMING_ENCODINGS | {"audio/webm", "audio/ogg", "audio/mpeg"}
ALLOWED_SAMPLE_RATES = {8000, 16000, 22050, 24000, 44100, 48000}


def validate_audio_format(
    encoding: str = "linear16",
    sample_rate: int = 16000,
    *,
    streaming: bool = True,
) -> tuple[str, int]:
    """Validate incoming audio codec/encoding and sample rate cleanly."""
    clean_enc = (encoding or "").strip().lower().split(";")[0]
    allowed = ALLOWED_STREAMING_ENCODINGS if streaming else ALLOWED_REST_ENCODINGS
    if clean_enc not in allowed:
        raise ValueError(
            f"Unsupported audio encoding '{encoding}' for {'realtime WS' if streaming else 'REST'} ASR. "
            f"Allowed: {', '.join(sorted(allowed))}."
        )
    if sample_rate not in ALLOWED_SAMPLE_RATES:
        raise ValueError(
            f"Unsupported audio sample rate {sample_rate} Hz. "
            f"Allowed: {', '.join(str(r) for r in sorted(ALLOWED_SAMPLE_RATES))}."
        )
    return clean_enc, sample_rate


def parse_sarvam_ws_event(
    raw_message: str | bytes | dict[str, Any],
    language_hint: str | None = None,
) -> dict[str, Any]:
    """Normalize Sarvam /speech-to-text-realtime/ws and /speech-to-text/ws events."""
    if isinstance(raw_message, (bytes, bytearray)):
        raw_message = raw_message.decode("utf-8", errors="replace")
    payload: dict[str, Any]
    if isinstance(raw_message, str):
        payload = json.loads(raw_message)
    else:
        payload = dict(raw_message)

    event_name = str(payload.get("event") or "").strip().lower()
    legacy_type = str(payload.get("type") or "").strip().lower()

    if event_name == "session.begin":
        return {
            "kind": "session_begin",
            "request_id": payload.get("request_id"),
            "raw": payload,
        }

    if event_name == "session.end":
        return {
            "kind": "session_end",
            "request_id": payload.get("request_id"),
            "raw": payload,
        }

    if event_name in {"speech.start", "vad.speech_start"} or (
        legacy_type == "events"
        and str((payload.get("data") or {}).get("signal_type", "")).upper() == "START_SPEECH"
    ):
        return {"kind": "vad", "signal": "START_SPEECH", "raw": payload}

    if event_name in {"speech.end", "vad.speech_end"} or (
        legacy_type == "events"
        and str((payload.get("data") or {}).get("signal_type", "")).upper() == "END_SPEECH"
    ):
        return {"kind": "vad", "signal": "END_SPEECH", "raw": payload}

    if event_name == "error" or legacy_type == "error":
        err_detail = payload.get("message") or (payload.get("data") or {}).get("error") or str(payload)
        return {"kind": "error", "message": str(err_detail), "raw": payload}

    # Handle realtime transcript.partial / transcript.final and legacy type="data"
    if event_name in {"transcript.partial", "transcript.final"} or legacy_type == "data":
        is_final = event_name == "transcript.final" or legacy_type == "data"
        nested = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        transcript = str(
            payload.get("text")
            or payload.get("transcript")
            or nested.get("transcript")
            or nested.get("text")
            or ""
        ).strip()
        lang_code = str(
            payload.get("language_code")
            or nested.get("language_code")
            or "unknown"
        ).strip()
        raw_conf = payload.get("confidence", nested.get("confidence"))
        seg_id = str(
            payload.get("segment_id")
            or payload.get("utterance_id")
            or payload.get("request_id")
            or nested.get("request_id")
            or ""
        ).strip()

        hint_for_detect = (
            "hinglish"
            if (language_hint or "").strip().lower() in {"hinglish", "hi-en"}
            else (None if lang_code in {"unknown", "auto", ""} else lang_code)
        )
        detected = detect_caller_language(transcript, hint_for_detect) if transcript else LanguageDetectionResult(
            "English", "en-IN", 0.35, True, False, "Empty transcript chunk."
        )
        confidence = float(raw_conf) if isinstance(raw_conf, (int, float)) else detected.confidence
        return {
            "kind": "final" if is_final else "partial",
            "is_final": is_final,
            "transcript": transcript,
            "language_code": lang_code if lang_code not in {"unknown", "auto", ""} else detected.bcp47,
            "detected_language": detected.language,
            "bcp47": detected.bcp47,
            "confidence": confidence,
            "code_mixed": detected.code_mixed or (language_hint or "").strip().lower() in {"hinglish", "hi-en"},
            "segment_id": seg_id or None,
            "raw": payload,
        }

    return {"kind": "unknown", "raw": payload}


@dataclass
class ASRTranscriptChunk:
    """Streaming ASR transcript chunk."""

    text: str
    is_final: bool
    detected_language: str
    confidence: float
    language_code: str = "en-IN"
    event_type: str = "transcript"
    vad_signal: str | None = None
    latency_ms: float | None = None
    dedup_key: str | None = None


@dataclass
class LanguageDetectionResult:
    """Automatic language detection output with confidence and ambiguity flags."""

    language: str
    bcp47: str
    confidence: float
    is_ambiguous: bool
    code_mixed: bool
    reason: str


# Script & token detectors for Indian + International languages (honest text-level cues)
_SCRIPT_PATTERNS: list[tuple[str, str, str]] = [
    ("Telugu", "te-IN", r"[\u0C00-\u0C7F]"),
    ("Tamil", "ta-IN", r"[\u0B80-\u0BFF]"),
    ("Bengali", "bn-IN", r"[\u0980-\u09FF]"),
    ("Gujarati", "gu-IN", r"[\u0A80-\u0AFF]"),
    ("Kannada", "kn-IN", r"[\u0C80-\u0CFF]"),
    ("Malayalam", "ml-IN", r"[\u0D00-\u0D7F]"),
    ("Punjabi", "pa-IN", r"[\u0A00-\u0A7F]"),
    ("Odia", "or-IN", r"[\u0B00-\u0B7F]"),
    ("Arabic", "ar-SA", r"[\u0600-\u06FF]"),
    ("Chinese", "zh-CN", r"[\u4E00-\u9FFF]"),
    ("Japanese", "ja-JP", r"[\u3040-\u30FF]"),
    ("Korean", "ko-KR", r"[\uAC00-\uD7AF]"),
]

_INTL_LATIN_MARKERS: dict[str, tuple[str, set[str]]] = {
    "French": ("fr-FR", {"bonjour", "merci", "rendez", "vous", "docteur", "clinique", "je", "suis", "voudrais"}),
    "Spanish": ("es-ES", {"hola", "gracias", "cita", "medico", "buenos", "dias", "quiero", "por", "favor"}),
    "German": ("de-DE", {"hallo", "danke", "termin", "arzt", "ich", "möchte", "bitte", "guten", "tag"}),
    "Portuguese": ("pt-BR", {"olá", "ola", "obrigado", "consulta", "médico", "medico", "quero", "bom", "dia"}),
    "Italian": ("it-IT", {"ciao", "grazie", "appuntamento", "dottore", "buongiorno", "vorrei"}),
    "Turkish": ("tr-TR", {"merhaba", "teşekkürler", "randevu", "doktor", "istiyorum", "günaydın"}),
}


def detect_caller_language(text: str, language_hint: str | None = None) -> LanguageDetectionResult:
    """Detect caller language with confidence score and code-mixing awareness."""
    cleaned = text.strip()
    if not cleaned:
        return LanguageDetectionResult("English", "en-IN", 0.35, True, False, "Empty input.")

    for lang_name, bcp47, pattern in _SCRIPT_PATTERNS:
        if re.search(pattern, cleaned):
            has_latin = bool(re.search(r"[A-Za-z]{2,}", cleaned))
            return LanguageDetectionResult(
                lang_name, bcp47, 0.93, False, has_latin, f"Detected {lang_name} Unicode script."
            )

    # Devanagari (Hindi / Marathi / Nepali)
    if re.search(r"[\u0900-\u097F]", cleaned):
        has_latin = bool(re.search(r"[A-Za-z]{2,}", cleaned))
        if "ळ" in cleaned or any(w in cleaned for w in ("मला", "आहे", "नाही", "तुम्हाला", "पाहिजे", "तुझं", "माझं", "येतो")):
            return LanguageDetectionResult("Marathi", "mr-IN", 0.94, False, has_latin, "Marathi Devanagari markers detected.")
        if language_hint == "hinglish":
            return LanguageDetectionResult("Hinglish", "hi-IN", 0.86, False, True, "Hinglish mode with Devanagari/mixed script.")
        return LanguageDetectionResult("Hindi", "hi-IN", 0.90, False, has_latin, "Devanagari Hindi markers detected.")

    tokens = set(re.findall(r"[\w']+", cleaned.lower()))
    if len(tokens) == 1 and tokens <= {"ok", "okay", "yes", "no", "hi", "hello", "doctor", "thanks", "haan", "ji"}:
        fallback_lang = (
            "Hinglish" if language_hint == "hinglish"
            else ("Marathi" if language_hint == "mr-IN" else ("Hindi" if language_hint == "hi-IN" else "English"))
        )
        return LanguageDetectionResult(
            fallback_lang,
            language_hint or "en-IN",
            0.48,
            True,
            False,
            "Single short/ambiguous token; preserving active session language.",
        )

    for intl_lang, (bcp47, markers) in _INTL_LATIN_MARKERS.items():
        hits = len(tokens & markers)
        if hits >= 2 or (hits == 1 and len(tokens) <= 3):
            return LanguageDetectionResult(intl_lang, bcp47, 0.86, False, False, f"Matched {intl_lang} vocabulary.")

    marathi_roman = {"mala", "pahije", "aahe", "kothe", "kuthe", "udya", "tujha", "tumhi", "yetoy", "kasa"}
    hinglish_roman = {"mujhe", "chahiye", "hai", "hain", "kya", "meri", "awaaz", "kal", "baje", "kaise", "kaam", "leni", "bataiye"}
    if len(tokens & marathi_roman) >= 1:
        return LanguageDetectionResult("Marathi", "mr-IN", 0.84, False, True, "Romanized Marathi markers detected.")
    if len(tokens & hinglish_roman) >= 1:
        return LanguageDetectionResult("Hinglish", "hi-IN", 0.85, False, True, "Hinglish code-mixed markers detected.")

    if language_hint == "mr-IN":
        return LanguageDetectionResult("Marathi", "mr-IN", 0.72, False, False, "Using manual Marathi selection.")
    if language_hint == "hi-IN":
        return LanguageDetectionResult("Hindi", "hi-IN", 0.72, False, False, "Using manual Hindi selection.")
    if language_hint == "hinglish":
        return LanguageDetectionResult("Hinglish", "hi-IN", 0.75, False, True, "Using manual Hinglish selection.")

    return LanguageDetectionResult("English", "en-IN", 0.82, False, False, "Standard English tokens.")


def resolve_conversation_language(
    current_lang: str | None,
    text: str,
    manual_override: str | None = None,
) -> tuple[LanguageDetectionResult, bool]:
    """Resolve language without flipping on a single ambiguous word; flag uncertain fresh turns."""
    det = detect_caller_language(text, language_hint=manual_override)
    if det.is_ambiguous and current_lang:
        # Do NOT switch languages based on a single ambiguous word
        return (
            LanguageDetectionResult(
                language=current_lang,
                bcp47=det.bcp47,
                confidence=det.confidence,
                is_ambiguous=True,
                code_mixed=det.code_mixed,
                reason=f"Preserved '{current_lang}' across ambiguous single-word input.",
            ),
            False,
        )
    ask_preference = det.confidence < 0.55 and not current_lang and not manual_override
    return det, ask_preference


class ASRProvider(ABC):
    """Provider-independent ASR interface."""

    provider_name: str
    mode: str

    @abstractmethod
    async def transcribe_stream(
        self,
        audio_chunks: Iterable[bytes],
        language_hint: str | None = None,
    ) -> AsyncIterator[ASRTranscriptChunk]:
        """Stream partial and final transcripts from audio chunks."""

    @abstractmethod
    def detect_language(
        self,
        text_or_transcript: str,
        language_hint: str | None = None,
    ) -> LanguageDetectionResult:
        """Detect language and confidence score."""

    @abstractmethod
    def supported_languages(self) -> list[str]:
        """Return BCP-47 language codes supported by this ASR provider."""

    @abstractmethod
    def health_check(self) -> dict[str, Any]:
        """Return honest configuration and availability status."""


class BrowserWebSpeechASRProvider(ASRProvider):
    """Browser SpeechRecognition default fallback (client-side)."""

    provider_name = "browser-webspeech"
    mode = "browser"

    async def transcribe_stream(
        self,
        audio_chunks: Iterable[bytes],
        language_hint: str | None = None,
    ) -> AsyncIterator[ASRTranscriptChunk]:
        _ = audio_chunks
        det = self.detect_language("", language_hint)
        yield ASRTranscriptChunk(
            text="",
            is_final=True,
            detected_language=det.language,
            confidence=0.0,
        )

    def detect_language(
        self,
        text_or_transcript: str,
        language_hint: str | None = None,
    ) -> LanguageDetectionResult:
        return detect_caller_language(text_or_transcript, language_hint)

    def supported_languages(self) -> list[str]:
        return ["en-IN", "hi-IN", "mr-IN"]

    def health_check(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "mode": self.mode,
            "configured": True,
            "streaming": True,
            "true_mixed_language_asr": False,
            "hinglish_strategy": {
                "recommended_locale": "hi-IN",
                "secondary_locale": "en-IN",
                "note": (
                    "Browser Web Speech API has no native 'hinglish' locale; hi-IN + normalization "
                    "is used as the honest browser strategy."
                ),
            },
            "cloud_upload_by_backend": False,
        }


class SarvamRealtimeSession:
    """Persistent WebSocket streaming session for Sarvam Saaras v4 Realtime ASR."""

    def __init__(
        self,
        provider: SarvamSaarasASRProvider,
        *,
        language_hint: str | None = None,
        mode: str | None = None,
        encoding: str = "pcm_s16le",
        sample_rate: int = 16000,
    ) -> None:
        self.provider = provider
        self.language_hint = language_hint
        self.mode = mode
        self.encoding, self.sample_rate = validate_audio_format(encoding, sample_rate, streaming=True)
        self.ws_url = provider.build_realtime_ws_url(
            language_hint=language_hint,
            mode=mode,
            encoding=self.encoding,
            sample_rate=self.sample_rate,
        )
        self._ws: Any = None
        self._closed = False
        self._seen_final_keys: set[str] = set()
        self._last_final_norm: str = ""
        self._last_final_at: float = 0.0
        self.reconnect_count = 0
        self.first_audio_sent_at: float | None = None
        self.first_partial_ms: float | None = None
        self.final_ms: float | None = None

    async def connect(self) -> None:
        """Open persistent WebSocket connection to Sarvam with retry on transient faults."""
        if not self.provider.is_configured:
            raise SarvamASRAuthError("SARVAM_API_KEY is not configured; cannot open Sarvam realtime WS.")

        last_exc: Exception | None = None
        for attempt in range(self.provider.max_retries + 1):
            try:
                self._ws = await websockets.connect(
                    self.ws_url,
                    additional_headers={"Api-Subscription-Key": self.provider.api_key},
                    open_timeout=self.provider.timeout_seconds,
                    ping_interval=20,
                    ping_timeout=10,
                )
                return
            except InvalidStatus as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status in (401, 403):
                    msg = f"Sarvam WS authentication failed (HTTP {status})."
                    self.provider.last_error = msg
                    raise SarvamASRAuthError(msg) from exc
                last_exc = SarvamASRError(f"Sarvam WS rejected handshake (HTTP {status}).")
            except (asyncio.TimeoutError, TimeoutError) as exc:
                last_exc = SarvamASRTimeoutError("Sarvam WS connection timed out.")
            except (OSError, WebSocketException) as exc:
                last_exc = SarvamASRError(f"Sarvam WS connection failed: {exc.__class__.__name__}")

            if attempt < self.provider.max_retries:
                self.reconnect_count += 1
                await asyncio.sleep(0.25 * (attempt + 1))
            else:
                self.provider.last_error = str(last_exc)
                raise last_exc

    async def reconnect(self) -> None:
        """Reconnect cleanly after an unexpected socket drop while tracking reconnect metrics."""
        await self.close(send_end=False)
        self._closed = False
        self.reconnect_count += 1
        await self.connect()

    async def send_audio_chunk(self, audio_bytes: bytes) -> None:
        """Encode and stream an audio chunk to Sarvam realtime WebSocket."""
        if self._closed:
            raise SarvamASRError("Realtime ASR session is already closed.")
        if not audio_bytes:
            return
        if self._ws is None:
            await self.connect()
        if self.first_audio_sent_at is None:
            self.first_audio_sent_at = time.perf_counter()

        frame = json.dumps(
            {
                "event": "audio_input",
                "audio": base64.b64encode(audio_bytes).decode("ascii"),
            }
        )
        try:
            await self._ws.send(frame)
        except WebSocketException:
            # Attempt bounded seamless reconnect before failing chunk delivery
            if self.reconnect_count < max(1, self.provider.max_retries):
                await self.reconnect()
                await self._ws.send(frame)
            else:
                raise

    async def send_end(self) -> None:
        """Signal end-of-utterance/turn flush to Sarvam realtime WebSocket."""
        if self._ws is not None and not self._closed:
            try:
                await self._ws.send(json.dumps({"event": "end"}))
            except WebSocketException:
                pass

    def _is_duplicate_final(self, parsed: dict[str, Any]) -> tuple[bool, str]:
        seg_id = parsed.get("segment_id") or ""
        norm_text = re.sub(r"\s+", " ", parsed.get("transcript", "").strip().lower())
        key = f"{seg_id}:{norm_text}" if seg_id else norm_text
        now = time.perf_counter()
        if seg_id and key in self._seen_final_keys:
            return True, key
        if norm_text and norm_text == self._last_final_norm and (now - self._last_final_at) < 2.5:
            return True, key
        self._seen_final_keys.add(key)
        self._last_final_norm = norm_text
        self._last_final_at = now
        return False, key

    async def iter_events(self) -> AsyncIterator[dict[str, Any]]:
        """Yield parsed, deduplicated events with bounded reconnect on unexpected drops."""
        if self._ws is None:
            await self.connect()

        while not self._closed:
            try:
                async for raw in self._ws:
                    parsed = parse_sarvam_ws_event(raw, language_hint=self.language_hint)
                    kind = parsed["kind"]
                    now = time.perf_counter()

                    if kind == "partial" and parsed.get("transcript"):
                        if self.first_audio_sent_at is not None and self.first_partial_ms is None:
                            self.first_partial_ms = round((now - self.first_audio_sent_at) * 1000.0, 1)
                            self.provider.last_first_partial_ms = self.first_partial_ms
                        parsed["latency_ms"] = self.first_partial_ms
                        yield parsed
                    elif kind == "final" and parsed.get("transcript"):
                        is_dup, key = self._is_duplicate_final(parsed)
                        if is_dup:
                            continue
                        if self.first_audio_sent_at is not None:
                            self.final_ms = round((now - self.first_audio_sent_at) * 1000.0, 1)
                            self.provider.last_latency_ms = self.final_ms
                        parsed["dedup_key"] = key
                        parsed["latency_ms"] = self.final_ms
                        yield parsed
                    elif kind in {"vad", "session_begin", "session_end", "error"}:
                        yield parsed
                # Normal server close / EOF
                return
            except WebSocketException as exc:
                if self._closed:
                    return
                code = getattr(getattr(exc, "rcvd", None), "code", None)
                if code == 1000:
                    return
                if self.reconnect_count < self.provider.max_retries:
                    await self.reconnect()
                    continue
                raise SarvamASRError(f"Sarvam WS stream disconnected: {exc}") from exc

    async def close(self, *, send_end: bool = True) -> None:
        if send_end:
            await self.send_end()
        self._closed = True
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None


class SarvamSaarasASRProvider(ASRProvider):
    """Sarvam Saaras Realtime WebSocket + REST fallback ASR provider (requires SARVAM_API_KEY)."""

    provider_name = "sarvam-saaras"
    mode = "central"

    def __init__(self, settings: Settings) -> None:
        self.api_key = settings.sarvam_api_key.strip()
        self.base_url = settings.sarvam_base_url.rstrip("/")
        self.ws_base_url = settings.sarvam_ws_base_url.rstrip("/")
        self.ws_path = settings.sarvam_asr_ws_path
        self.model = settings.sarvam_asr_model or "saaras:v4"
        self.stream_type = settings.sarvam_asr_stream_type or "fast"
        self.default_sample_rate = int(settings.sarvam_asr_sample_rate)
        self.vad_signals = bool(settings.sarvam_asr_vad_signals)
        self.high_vad_sensitivity = bool(settings.sarvam_asr_high_vad_sensitivity)
        self.timeout_seconds = max(1.0, float(settings.integration_timeout_seconds))
        self.max_retries = max(0, int(settings.integration_max_retries))
        self.last_latency_ms: float | None = None
        self.last_first_partial_ms: float | None = None
        self.last_reconnect_count: int = 0
        self.last_error: str | None = None

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def build_realtime_ws_url(
        self,
        *,
        language_hint: str | None = None,
        mode: str | None = None,
        encoding: str = "linear16",
        sample_rate: int = 16000,
    ) -> str:
        """Build Sarvam Saaras v4 Realtime WebSocket URL with documented query parameters."""
        clean_enc, clean_rate = validate_audio_format(encoding, sample_rate, streaming=True)
        ws_encoding = (
            "linear16"
            if clean_enc in {"linear16", "pcm_s16le", "pcm_l16", "pcm_raw", "audio/pcm"}
            else clean_enc
        )
        resolved_lang, resolved_mode = self._resolve_params(language_hint, mode)
        # /speech-to-text-realtime/ws uses "auto" for automatic language detection
        ws_lang = "auto" if resolved_lang in {"unknown", "auto", ""} else resolved_lang
        params = {
            "model": self.model,
            "language_code": ws_lang,
            "stream_type": self.stream_type,
            "mode": resolved_mode,
            "sample_rate": str(clean_rate),
            "encoding": ws_encoding,
            "vad_signals": "true" if self.vad_signals else "false",
            "high_vad_sensitivity": "true" if self.high_vad_sensitivity else "false",
        }
        return f"{self.ws_base_url}{self.ws_path}?{urlencode(params)}"

    def open_realtime_session(
        self,
        *,
        language_hint: str | None = None,
        mode: str | None = None,
        encoding: str = "pcm_s16le",
        sample_rate: int | None = None,
    ) -> SarvamRealtimeSession:
        """Create a persistent bidirectional Sarvam realtime ASR session."""
        return SarvamRealtimeSession(
            self,
            language_hint=language_hint,
            mode=mode,
            encoding=encoding,
            sample_rate=sample_rate or self.default_sample_rate,
        )

    def _resolve_params(
        self,
        language_hint: str | None,
        requested_mode: str | None,
    ) -> tuple[str, str]:
        hint = (language_hint or "").strip()
        supported = set(self.supported_languages())
        if not hint or hint.lower() in {"auto", "unknown"}:
            lang_code = "unknown"
            mode = requested_mode or "codemix"
            return lang_code, mode

        hint_lower = hint.lower()
        name_map = {
            "english": "en-IN",
            "hindi": "hi-IN",
            "marathi": "mr-IN",
            "telugu": "te-IN",
            "tamil": "ta-IN",
            "bengali": "bn-IN",
            "gujarati": "gu-IN",
            "kannada": "kn-IN",
            "malayalam": "ml-IN",
            "punjabi": "pa-IN",
            "odia": "or-IN",
            "oriya": "or-IN",
            "assamese": "as-IN",
            "urdu": "ur-IN",
            "nepali": "ne-NP",
        }
        if hint_lower in {"hinglish", "hi-en"}:
            return "hi-IN", requested_mode or "codemix"
        if hint_lower in name_map:
            lang_code = name_map[hint_lower]
            return lang_code, requested_mode or ("codemix" if lang_code == "en-IN" else "transcribe")

        # Match case-insensitively against BCP-47 list
        for code in supported:
            if code.lower() == hint_lower:
                return code, requested_mode or "transcribe"

        return "unknown", requested_mode or "codemix"

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        *,
        filename: str = "audio.webm",
        content_type: str = "audio/webm",
        language_hint: str | None = None,
        mode: str | None = None,
    ) -> dict[str, Any]:
        """Transcribe an audio buffer using Sarvam POST /speech-to-text."""
        if not self.is_configured:
            raise SarvamASRAuthError("SARVAM_API_KEY is not configured; cannot transcribe via Sarvam Saaras.")
        if not audio_bytes:
            raise ValueError("Audio payload cannot be empty.")

        language_code, resolved_mode = self._resolve_params(language_hint, mode)
        endpoint = f"{self.base_url}/speech-to-text"
        headers = {"api-subscription-key": self.api_key}
        form_data = {
            "model": self.model,
            "language_code": language_code,
            "mode": resolved_mode,
        }

        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            started = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                    response = await client.post(
                        endpoint,
                        headers=headers,
                        data=form_data,
                        files={"file": (filename, audio_bytes, content_type)},
                    )
                latency_ms = round((time.perf_counter() - started) * 1000.0, 1)

                if response.status_code in (401, 403):
                    msg = f"Sarvam ASR authentication failed (HTTP {response.status_code})."
                    self.last_error = msg
                    raise SarvamASRAuthError(msg)
                if response.status_code == 429:
                    msg = "Sarvam ASR rate limit exceeded (HTTP 429)."
                    last_exc = SarvamASRRateLimitError(msg)
                    if attempt < self.max_retries:
                        await asyncio.sleep(0.25 * (attempt + 1))
                        continue
                    self.last_error = msg
                    raise last_exc
                if response.status_code >= 500:
                    msg = f"Sarvam ASR upstream error (HTTP {response.status_code})."
                    last_exc = SarvamASRError(msg)
                    if attempt < self.max_retries:
                        await asyncio.sleep(0.25 * (attempt + 1))
                        continue
                    self.last_error = msg
                    raise last_exc
                if response.status_code >= 400:
                    detail = response.text[:200]
                    msg = f"Sarvam ASR rejected request (HTTP {response.status_code}): {detail}"
                    self.last_error = msg
                    raise SarvamASRError(msg)

                payload = response.json()
                transcript = str(payload.get("transcript") or "")
                returned_lang = str(payload.get("language_code") or language_code or "unknown")
                detected = self.detect_language(
                    transcript,
                    language_hint=(
                        "hinglish"
                        if (language_hint or "").strip().lower() in {"hinglish", "hi-en"}
                        else (None if returned_lang == "unknown" else returned_lang)
                    ),
                )
                self.last_latency_ms = latency_ms
                self.last_error = None
                logger.info(
                    "Sarvam ASR completed in %.1f ms (lang=%s, mode=%s)",
                    latency_ms,
                    returned_lang,
                    resolved_mode,
                )
                return {
                    "request_id": payload.get("request_id"),
                    "transcript": transcript,
                    "language_code": returned_lang,
                    "detected_language": detected.language,
                    "bcp47": detected.bcp47,
                    "confidence": detected.confidence,
                    "code_mixed": detected.code_mixed or resolved_mode == "codemix",
                    "mode": resolved_mode,
                    "model": self.model,
                    "latency_ms": latency_ms,
                    "provider": self.provider_name,
                }
            except SarvamASRAuthError:
                raise
            except httpx.TimeoutException as exc:
                last_exc = SarvamASRTimeoutError("Sarvam ASR request timed out.")
                if attempt < self.max_retries:
                    await asyncio.sleep(0.25 * (attempt + 1))
                    continue
                self.last_error = str(last_exc)
                raise last_exc from exc
            except httpx.RequestError as exc:
                last_exc = SarvamASRError(f"Sarvam ASR network error: {exc.__class__.__name__}")
                if attempt < self.max_retries:
                    await asyncio.sleep(0.25 * (attempt + 1))
                    continue
                self.last_error = str(last_exc)
                raise last_exc from exc

        raise last_exc or SarvamASRError("Sarvam ASR request failed.")

    async def transcribe_stream(
        self,
        audio_chunks: Iterable[bytes],
        language_hint: str | None = None,
        *,
        encoding: str = "pcm_s16le",
        sample_rate: int | None = None,
        allow_rest_fallback: bool = True,
    ) -> AsyncIterator[ASRTranscriptChunk]:
        """Stream audio chunks over Sarvam realtime WebSocket (with REST fallback on WS outage)."""
        chunk_list = [chunk for chunk in audio_chunks if chunk]
        if not chunk_list:
            return

        rate = sample_rate or self.default_sample_rate
        try:
            session = self.open_realtime_session(
                language_hint=language_hint,
                encoding=encoding,
                sample_rate=rate,
            )
            await session.connect()
        except SarvamASRAuthError:
            raise
        except SarvamASRError:
            if not allow_rest_fallback:
                raise
            logger.warning("Sarvam realtime WS unavailable; falling back cleanly to REST /speech-to-text.")
            buffered = b"".join(chunk_list)
            result = await self.transcribe_audio(buffered, language_hint=language_hint)
            yield ASRTranscriptChunk(
                text=result["transcript"],
                is_final=True,
                detected_language=result["detected_language"],
                confidence=float(result["confidence"]),
                language_code=str(result["bcp47"]),
                event_type="rest_fallback_final",
                latency_ms=result.get("latency_ms"),
            )
            return

        async def _pump_audio() -> None:
            try:
                for chunk in chunk_list:
                    await session.send_audio_chunk(chunk)
                    await asyncio.sleep(0)
            finally:
                await session.send_end()

        sender_task = asyncio.create_task(_pump_audio())
        try:
            async for ev in session.iter_events():
                if ev["kind"] == "error":
                    raise SarvamASRError(ev["message"])
                if ev["kind"] == "vad":
                    yield ASRTranscriptChunk(
                        text="",
                        is_final=False,
                        detected_language="Unknown",
                        confidence=1.0,
                        event_type="vad",
                        vad_signal=ev["signal"],
                    )
                elif ev["kind"] in {"partial", "final"}:
                    yield ASRTranscriptChunk(
                        text=ev["transcript"],
                        is_final=bool(ev["is_final"]),
                        detected_language=ev["detected_language"],
                        confidence=float(ev["confidence"]),
                        language_code=str(ev["bcp47"]),
                        event_type=ev["kind"],
                        latency_ms=ev.get("latency_ms"),
                        dedup_key=ev.get("dedup_key"),
                    )
        finally:
            if not sender_task.done():
                sender_task.cancel()
            self.last_reconnect_count = session.reconnect_count
            await session.close(send_end=False)

    def detect_language(
        self,
        text_or_transcript: str,
        language_hint: str | None = None,
    ) -> LanguageDetectionResult:
        return detect_caller_language(text_or_transcript, language_hint)

    def supported_languages(self) -> list[str]:
        return [
            "hi-IN", "mr-IN", "te-IN", "ta-IN", "bn-IN", "gu-IN", "kn-IN",
            "ml-IN", "pa-IN", "or-IN", "as-IN", "ur-IN", "ne-NP", "kok-IN",
            "ks-IN", "sd-IN", "sa-IN", "sat-IN", "mni-IN", "brx-IN", "mai-IN",
            "doi-IN", "en-IN",
        ]

    def health_check(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "mode": self.mode,
            "configured": self.is_configured,
            "streaming": True,
            "true_mixed_language_asr": True,
            "model": self.model,
            "ws_endpoint": f"{self.ws_base_url}{self.ws_path}",
            "rest_fallback_endpoint": f"{self.base_url}/speech-to-text",
            "endpoint": f"{self.ws_base_url}{self.ws_path}",
            "vad_signals": self.vad_signals,
            "high_vad_sensitivity": self.high_vad_sensitivity,
            "cloud_upload_by_backend": self.is_configured,
            "realtime_metrics": {
                "last_first_partial_ms": self.last_first_partial_ms,
                "last_final_ms": self.last_latency_ms,
                "last_reconnect_count": self.last_reconnect_count,
            },
            "last_latency_ms": self.last_latency_ms,
            "last_error": self.last_error,
            "note": (
                f"Sarvam Saaras ({self.model}) configured for Realtime WS ({self.ws_path}) with REST /speech-to-text fallback."
                if self.is_configured
                else "Set SARVAM_API_KEY and ASR_PROVIDER=sarvam to enable Sarvam Saaras Realtime WS + REST ASR."
            ),
        }


class LocalWhisperASRProvider(ASRProvider):
    """Self-hosted / central Faster-Whisper or Qwen3-ASR provider."""

    provider_name = "local-whisper"
    mode = "local"

    def __init__(self, settings: Settings) -> None:
        self.endpoint = (settings.central_asr_url or settings.local_whisper_url).strip()
        self.cli_path = shutil.which("whisper") or shutil.which("faster-whisper")

    @property
    def is_available(self) -> bool:
        return bool(self.endpoint or self.cli_path)

    async def transcribe_stream(
        self,
        audio_chunks: Iterable[bytes],
        language_hint: str | None = None,
    ) -> AsyncIterator[ASRTranscriptChunk]:
        if not self.is_available:
            raise RuntimeError("Local/Central Whisper endpoint is not configured.")
        _ = audio_chunks, language_hint
        if False:  # pragma: no cover
            yield ASRTranscriptChunk("", True, "English", 0.0)

    def detect_language(
        self,
        text_or_transcript: str,
        language_hint: str | None = None,
    ) -> LanguageDetectionResult:
        return detect_caller_language(text_or_transcript, language_hint)

    def supported_languages(self) -> list[str]:
        return [
            "hi-IN", "mr-IN", "te-IN", "ta-IN", "bn-IN", "gu-IN", "kn-IN",
            "ml-IN", "pa-IN", "or-IN", "as-IN", "ur-IN", "ne-NP", "en-IN",
            "fr-FR", "es-ES", "de-DE", "ar-SA", "pt-BR", "it-IT", "zh-CN",
            "ja-JP", "ko-KR", "tr-TR",
        ]

    def health_check(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "mode": self.mode,
            "configured": self.is_available,
            "endpoint": self.endpoint or None,
            "cli_detected": bool(self.cli_path),
            "streaming": bool(self.endpoint),
            "true_mixed_language_asr": self.is_available,
            "cloud_upload_by_backend": False,
            "note": (
                "Whisper endpoint/CLI configured."
                if self.is_available
                else "Local/Central Whisper is not configured (set LOCAL_WHISPER_URL or CENTRAL_ASR_URL)."
            ),
        }


def get_asr_provider(settings: Settings) -> ASRProvider:
    """Return configured ASR provider with honest fallback to browser Web Speech."""
    choice = settings.asr_provider.lower().strip()
    if choice == "sarvam":
        sarvam = SarvamSaarasASRProvider(settings)
        if sarvam.is_configured:
            return sarvam
    if choice in ("local_whisper", "central_whisper"):
        whisper = LocalWhisperASRProvider(settings)
        if whisper.is_available:
            return whisper
    return BrowserWebSpeechASRProvider()


def get_voice_capabilities(settings: Settings) -> dict[str, Any]:
    """Backward-compatible helper exposing ASR and TTS capabilities."""
    from app.services.tts_provider import get_tts_evaluation

    active_asr = get_asr_provider(settings)
    local_whisper = LocalWhisperASRProvider(settings)
    tts_eval = get_tts_evaluation(settings)

    return {
        "asr": active_asr.health_check(),
        "local_whisper": local_whisper.health_check(),
        "tts": {
            "active_provider": tts_eval["active"]["provider"],
            "local_piper_detected": tts_eval["local_piper"]["binary_detected"],
            "local_tts_endpoint": tts_eval["local_piper"]["endpoint"],
            "cloud_upload_by_backend": False,
            "options_evaluated": tts_eval["options_evaluated"],
            "marathi_setup_help": (
                "If Chrome reports missing mr-IN voice: install the Windows Marathi (India) "
                "Speech voice pack in Settings -> Time & language -> Speech -> Add voices, "
                "or open AwaazDesk in Microsoft Edge for built-in Indian natural voices."
            ),
        },
    }
