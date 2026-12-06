"""Exotel AgentStream bidirectional WebSocket handler and telephone audio adapter.

Implements official Exotel AgentStream WebSocket protocol:
- Incoming events: connected, start, media, dtmf, mark, stop
- Outgoing events: media, mark, clear
- Audio spec: Raw linear PCM16 mono little-endian, 8000 / 16000 / 24000 Hz,
  chunk sizes strictly multiples of 320 bytes within [3200, 100000] bytes.

Maintains strict per-CallSid session isolation, real-time VAD barge-in (`clear` + TTS cancel),
adaptive silence windows (2.5s during phone capture), and clean disconnect resource cleanup.
"""

from __future__ import annotations

import asyncio
import audioop
import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
import io
import json
import logging
import struct
from typing import Any, Callable
import uuid
import wave

from fastapi import WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import CallLog, ConversationMessage, ConversationSession
from app.schemas import VoiceTurnRequest
from app.services.asr_provider import ASRProvider, SarvamSaarasASRProvider, get_asr_provider
from app.services.llm_provider import get_llm_provider
from app.services.reception_service import (
    LANGUAGE_TO_SPEECH_CODE,
    build_clinic_greeting,
    get_clinic_context,
    handle_voice_turn,
)
from app.services.telephony_provider import parse_caller_id
from app.services.tts_provider import SarvamBulbulTTSProvider, TTSProvider, get_tts_provider

logger = logging.getLogger(__name__)

EXOTEL_MIN_CHUNK_BYTES = 3200
EXOTEL_MAX_CHUNK_BYTES = 100_000
EXOTEL_FRAME_ALIGN_BYTES = 320
EXOTEL_DEFAULT_OUT_CHUNK_BYTES = 6400  # 200ms @ 16kHz / 400ms @ 8kHz (exact multiple of 320)
ALLOWED_EXOTEL_RATES = {8000, 16000, 24000}


def decode_exotel_media_payload(payload_b64: str) -> bytes:
    """Decode base64 Exotel PCM16 audio chunk safely on 2-byte PCM sample boundaries."""
    if not payload_b64:
        return b""
    try:
        raw = base64.b64decode(payload_b64)
    except Exception:
        return b""
    if len(raw) % 2 == 1:
        raw = raw[:-1]
    return raw


def encode_exotel_media_payload(pcm_bytes: bytes) -> str:
    """Encode raw PCM16 bytes as base64 string for Exotel `media.payload`."""
    return base64.b64encode(pcm_bytes).decode("ascii")


def strip_wav_header_if_present(raw_audio: bytes) -> bytes:
    """Strip standard 44-byte RIFF/WAV header cleanly to yield raw PCM16 samples."""
    if len(raw_audio) >= 44 and raw_audio[:4] == b"RIFF" and raw_audio[8:12] == b"WAVE":
        data_idx = raw_audio.find(b"data")
        if data_idx != -1 and data_idx + 8 <= len(raw_audio):
            return raw_audio[data_idx + 8 :]
        return raw_audio[44:]
    return raw_audio


def pcm16_to_wav(pcm_bytes: bytes, sample_rate: int = 16000) -> bytes:
    """Wrap raw 16-bit mono PCM bytes in a standard RIFF WAV container for REST ASR fallback."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def resample_pcm16(pcm_bytes: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Resample mono 16-bit signed linear PCM between telephony/ASR rates cleanly."""
    if not pcm_bytes or src_rate == dst_rate:
        return pcm_bytes
    if len(pcm_bytes) % 2 == 1:
        pcm_bytes = pcm_bytes[:-1]
    converted, _ = audioop.ratecv(pcm_bytes, 2, 1, src_rate, dst_rate, None)
    return converted


def pcm16_rms(pcm_bytes: bytes) -> int:
    """Return 16-bit mono PCM RMS amplitude safely (0..32767)."""
    if len(pcm_bytes) < 2:
        return 0
    if len(pcm_bytes) % 2 == 1:
        pcm_bytes = pcm_bytes[:-1]
    return int(audioop.rms(pcm_bytes, 2))


def chunk_pcm16_for_exotel(
    pcm_bytes: bytes,
    *,
    chunk_bytes: int = EXOTEL_DEFAULT_OUT_CHUNK_BYTES,
) -> list[bytes]:
    """Slice PCM16 audio into Exotel-compliant frames (exact 320-byte multiples, [3200, 100000])."""
    clean = strip_wav_header_if_present(pcm_bytes)
    if not clean:
        return []
    if len(clean) % 2 == 1:
        clean = clean[:-1]

    # Clamp target chunk_bytes strictly within Exotel documented bounds and 320-byte alignment
    target = max(EXOTEL_MIN_CHUNK_BYTES, min(EXOTEL_MAX_CHUNK_BYTES, chunk_bytes))
    target = (target // EXOTEL_FRAME_ALIGN_BYTES) * EXOTEL_FRAME_ALIGN_BYTES
    if target < EXOTEL_MIN_CHUNK_BYTES:
        target = EXOTEL_MIN_CHUNK_BYTES

    chunks: list[bytes] = []
    for offset in range(0, len(clean), target):
        slice_bytes = clean[offset : offset + target]
        # Pad final slice cleanly to satisfy both 320-byte alignment AND >= 3200 bytes Exotel minimum
        if len(slice_bytes) < EXOTEL_MIN_CHUNK_BYTES:
            pad_len = EXOTEL_MIN_CHUNK_BYTES - len(slice_bytes)
            slice_bytes = slice_bytes + (b"\x00" * pad_len)
        elif len(slice_bytes) % EXOTEL_FRAME_ALIGN_BYTES != 0:
            rem = EXOTEL_FRAME_ALIGN_BYTES - (len(slice_bytes) % EXOTEL_FRAME_ALIGN_BYTES)
            slice_bytes = slice_bytes + (b"\x00" * rem)
        chunks.append(slice_bytes)
    return chunks


def normalize_exotel_sample_rate(raw_rate: Any, default_rate: int = 8000) -> int:
    """Validate Exotel stream sample rate against documented 8000 / 16000 / 24000 Hz specs."""
    try:
        parsed = int(str(raw_rate).strip())
        if parsed in ALLOWED_EXOTEL_RATES:
            return parsed
    except Exception:
        pass
    return default_rate if default_rate in ALLOWED_EXOTEL_RATES else 8000


def parse_wav_sample_rate(raw_audio: bytes, fallback_rate: int = 16000) -> int:
    """Read actual sample rate from WAV header if present."""
    if len(raw_audio) >= 28 and raw_audio[:4] == b"RIFF" and raw_audio[8:12] == b"WAVE":
        try:
            return int(struct.unpack("<I", raw_audio[24:28])[0])
        except Exception:
            return fallback_rate
    return fallback_rate


@dataclass
class ExotelCallSession:
    """Isolated runtime state for one live Exotel AgentStream CallSid."""

    call_sid: str
    stream_sid: str
    session_id: str
    caller_number_masked: str
    caller_number_normalized: str | None
    called_number: str
    sample_rate: int = 8000
    language_code: str = "hinglish"
    speech_buffer_16k: bytearray = field(default_factory=bytearray)
    speech_active: bool = False
    silence_ms: float = 0.0
    in_phone_capture: bool = False
    awaiting_confirmation: bool = False
    tts_playing: bool = False
    active_tts_id: str | None = None
    active_mark_id: str | None = None
    barge_in_streak: int = 0
    dtmf_buffer: str = ""
    closed: bool = False
    conversation_ended: bool = False
    last_partial_transcript: str = ""
    pending_final_transcripts: list[str] = field(default_factory=list)
    tts_cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    turn_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    tts_task: asyncio.Task[Any] | None = None
    asr_session: Any | None = None
    asr_reader_task: asyncio.Task[Any] | None = None


_ACTIVE_EXOTEL_CALLS: dict[str, ExotelCallSession] = {}


def get_active_exotel_call_count() -> int:
    """Return number of live active Exotel AgentStream WebSocket call sessions."""
    return len(_ACTIVE_EXOTEL_CALLS)


def get_active_exotel_call(call_sid: str) -> ExotelCallSession | None:
    """Return isolated runtime call session by CallSid (testing / telemetry inspection)."""
    return _ACTIVE_EXOTEL_CALLS.get(call_sid)


def _upsert_call_log(
    db: Session,
    *,
    call_sid: str,
    stream_sid: str | None,
    caller_masked: str,
    called_number: str,
    session_id: str,
    status: str,
    end_reason: str | None = None,
    error_detail: str | None = None,
    ended: bool = False,
) -> None:
    existing = db.scalar(select(CallLog).where(CallLog.call_sid == call_sid))
    now = datetime.now(timezone.utc)
    if existing is None:
        rec = CallLog(
            call_sid=call_sid,
            stream_sid=stream_sid,
            provider="exotel",
            direction="inbound",
            caller_masked=caller_masked,
            called_number=called_number,
            session_id=session_id,
            status=status,
            end_reason=end_reason,
            error_detail=error_detail,
            started_at=now,
            ended_at=now if ended else None,
        )
        db.add(rec)
    else:
        if stream_sid:
            existing.stream_sid = stream_sid
        existing.status = status
        if end_reason is not None:
            existing.end_reason = end_reason
        if error_detail is not None:
            existing.error_detail = error_detail
        if ended:
            existing.ended_at = now
    db.commit()


def _init_call_conversation_session(
    db: Session,
    *,
    session_id: str,
    call_sid: str,
    caller_info: dict[str, Any],
) -> str:
    session = db.get(ConversationSession, session_id)
    if session is None:
        session = ConversationSession(
            session_id=session_id,
            preferred_language="Hinglish",
            pending_action_json=None,
            context_json="{}",
        )
        db.add(session)
        db.flush()

    clinic_info = get_clinic_context(db)["clinic"]
    greeting = build_clinic_greeting(clinic_info["name"], "Hinglish")

    ctx = json.loads(session.context_json or "{}")
    ctx["telephony"] = {
        "channel": "telephony",
        "call_id": call_sid,
        "provider": "exotel-agentstream",
        "is_live_telephony": True,
        "caller_id_available": caller_info["caller_id_available"],
        "caller_id_verified": caller_info["caller_id_verified"],
        "caller_id_status": caller_info["caller_id_status"],
        "caller_number_masked": caller_info["caller_number_masked"],
        "caller_number": caller_info["caller_number_normalized"],
    }
    ctx["has_greeted"] = True
    ctx["greeted_language"] = "Hinglish"
    session.context_json = json.dumps(ctx)
    db.add(
        ConversationMessage(
            session_id=session_id,
            speaker="assistant",
            language="Hinglish",
            text=greeting,
            intent="greeting",
        )
    )
    db.commit()
    return greeting


async def _send_exotel_json(websocket: WebSocket, call: ExotelCallSession, payload: dict[str, Any]) -> None:
    if call.closed:
        return
    async with call.send_lock:
        if call.closed:
            return
        await websocket.send_text(json.dumps(payload))


async def _interrupt_ai_playback(
    websocket: WebSocket,
    call: ExotelCallSession,
    tts_provider: TTSProvider,
) -> None:
    """Stop AI speech immediately on caller barge-in and clear Exotel's buffered playback."""
    was_playing = call.tts_playing or (call.tts_task is not None and not call.tts_task.done())
    call.tts_cancel_event.set()
    if isinstance(tts_provider, SarvamBulbulTTSProvider):
        tts_provider.cancel(call.session_id, call.active_tts_id)
    else:
        tts_provider.cancel(call.session_id)
    call.tts_playing = False
    call.active_tts_id = None
    call.active_mark_id = None
    if call.tts_task is not None and not call.tts_task.done():
        call.tts_task.cancel()
    if was_playing and call.stream_sid:
        try:
            await _send_exotel_json(
                websocket,
                call,
                {"event": "clear", "stream_sid": call.stream_sid},
            )
            logger.info("Sent Exotel clear (barge-in) for call_sid=%s", call.call_sid)
        except Exception:
            pass


async def _synthesize_pcm16_for_call(
    tts_provider: TTSProvider,
    *,
    text: str,
    speech_lang_code: str,
    target_sample_rate: int,
    session_id: str,
    tts_id: str,
    intent: str | None = None,
) -> bytes:
    """Synthesize spoken audio via Sarvam Bulbul (or custom backend PCM TTS) matching Exotel stream rate."""
    if getattr(tts_provider, "mode", "") == "browser" or not getattr(tts_provider, "is_configured", False):
        raise RuntimeError(
            "Telephone audio requires backend Sarvam Bulbul TTS; browser SpeechSynthesis cannot stream over PSTN."
        )

    if isinstance(tts_provider, SarvamBulbulTTSProvider):
        chunks: list[bytes] = []
        try:
            async for raw_chunk in tts_provider.synthesize_stream(
                text=text,
                language=speech_lang_code,
                session_id=session_id,
                tts_id=tts_id,
                intent=intent,
                speech_sample_rate=target_sample_rate,
                output_audio_codec="linear16",
            ):
                if raw_chunk:
                    chunks.append(raw_chunk)
            combined = strip_wav_header_if_present(b"".join(chunks))
            if combined:
                return combined
        except Exception as stream_exc:
            logger.warning(
                "Sarvam TTS stream fallback to REST linear16 (session=%s): %s",
                session_id,
                stream_exc,
            )

        res = await tts_provider.synthesize_rest(
            text=text,
            language=speech_lang_code,
            session_id=session_id,
            tts_id=tts_id,
            intent=intent,
            speech_sample_rate=target_sample_rate,
            output_audio_codec="wav",
        )
        raw_audio = bytes(res["audio_bytes"])
        src_rate = parse_wav_sample_rate(raw_audio, fallback_rate=target_sample_rate)
        pcm = strip_wav_header_if_present(raw_audio)
        return resample_pcm16(pcm, src_rate, target_sample_rate)

    # Generic backend PCM TTS adapter fallback (e.g. test double or central TTS)
    chunks = []
    async for raw_chunk in tts_provider.synthesize_stream(text=text, language=speech_lang_code):
        if raw_chunk:
            chunks.append(raw_chunk)
    return strip_wav_header_if_present(b"".join(chunks))


async def _stream_reply_audio(
    websocket: WebSocket,
    call: ExotelCallSession,
    tts_provider: TTSProvider,
    *,
    text: str,
    speech_lang_code: str,
    intent: str | None = None,
    close_after: bool = False,
) -> None:
    """Stream synthesized PCM16 chunks cleanly to Exotel AgentStream and tag end with `mark`."""
    tts_id = f"exo-tts-{uuid.uuid4().hex[:10]}"
    mark_id = f"turn-{uuid.uuid4().hex[:8]}"
    call.tts_cancel_event = asyncio.Event()
    call.active_tts_id = tts_id
    call.active_mark_id = mark_id
    call.tts_playing = True
    try:
        pcm = await _synthesize_pcm16_for_call(
            tts_provider,
            text=text,
            speech_lang_code=speech_lang_code,
            target_sample_rate=call.sample_rate,
            session_id=call.session_id,
            tts_id=tts_id,
            intent=intent,
        )
        frames = chunk_pcm16_for_exotel(pcm, chunk_bytes=EXOTEL_DEFAULT_OUT_CHUNK_BYTES)
        bytes_per_sec = max(1, call.sample_rate * 2)
        for frame in frames:
            if call.closed or call.tts_cancel_event.is_set():
                return
            await _send_exotel_json(
                websocket,
                call,
                {
                    "event": "media",
                    "stream_sid": call.stream_sid,
                    "media": {"payload": encode_exotel_media_payload(frame)},
                },
            )
            # Gentle real-time pacing slightly faster than 1x so playback buffer stays smooth yet interruptible
            chunk_sec = len(frame) / float(bytes_per_sec)
            await asyncio.sleep(min(0.08, chunk_sec * 0.45))

        if not call.closed and not call.tts_cancel_event.is_set():
            await _send_exotel_json(
                websocket,
                call,
                {
                    "event": "mark",
                    "stream_sid": call.stream_sid,
                    "mark": {"name": mark_id},
                },
            )
            if close_after:
                # Allow Exotel buffer to drain before closing WS cleanly on goodbye
                await asyncio.sleep(0.4)
                await websocket.close(code=1000)
                call.closed = True
    except asyncio.CancelledError:
        return
    except Exception as exc:
        logger.warning("Exotel TTS playback error for call_sid=%s: %s", call.call_sid, exc)
    finally:
        if call.active_tts_id == tts_id:
            call.tts_playing = False
            call.active_tts_id = None


async def _transcribe_caller_buffer(
    call: ExotelCallSession,
    asr_provider: ASRProvider,
    pcm_16k: bytes,
) -> str:
    """Resolve finalized transcript from realtime WS events or Sarvam REST WAV fallback."""
    if call.pending_final_transcripts:
        text = " ".join(t for t in call.pending_final_transcripts if t.strip()).strip()
        call.pending_final_transcripts.clear()
        call.last_partial_transcript = ""
        if text:
            return text

    if call.last_partial_transcript.strip():
        partial = call.last_partial_transcript.strip()
        call.last_partial_transcript = ""
        return partial

    if not pcm_16k or len(pcm_16k) < 3200:
        return ""

    if getattr(asr_provider, "mode", "") != "browser" and getattr(asr_provider, "is_configured", False) and hasattr(asr_provider, "transcribe_audio"):
        wav_bytes = pcm16_to_wav(pcm_16k, sample_rate=16000)
        res = await asr_provider.transcribe_audio(  # type: ignore[attr-defined]
            wav_bytes,
            filename="caller.wav",
            content_type="audio/wav",
            language_hint=call.language_code,
        )
        return str(res.get("transcript") or "").strip()

    return ""


async def _process_caller_utterance(
    websocket: WebSocket,
    call: ExotelCallSession,
    db_factory: Callable[[], Session],
    settings: Settings,
    tts_provider: TTSProvider,
    utterance_text: str,
) -> None:
    """Execute one isolated conversation turn against AwaazDesk reception_service & stream audio back."""
    clean = (utterance_text or "").strip()
    if not clean or call.closed:
        return

    async with call.turn_lock:
        if call.closed:
            return
        db = db_factory()
        try:
            llm_provider = get_llm_provider(settings)
            resp = handle_voice_turn(
                db,
                VoiceTurnRequest(
                    session_id=call.session_id,
                    message=clean,
                    language_code=call.language_code,
                    input_mode="voice",
                ),
                llm_provider,
                settings=settings,
            )
        finally:
            db.close()

        # Sync turn-level telemetry & adaptive silence window state
        lang_to_code = {"Marathi": "mr-IN", "Hindi": "hi-IN", "Hinglish": "hinglish", "English": "en-IN"}
        call.language_code = lang_to_code.get(resp.detected_language, call.language_code)
        call.in_phone_capture = bool(resp.phone_capture and resp.phone_capture.active)
        call.awaiting_confirmation = bool(resp.requires_confirmation)
        call.conversation_ended = bool(resp.conversation_ended)

        if call.tts_task is not None and not call.tts_task.done():
            await _interrupt_ai_playback(websocket, call, tts_provider)

        call.tts_task = asyncio.create_task(
            _stream_reply_audio(
                websocket,
                call,
                tts_provider,
                text=resp.assistant_reply,
                speech_lang_code=resp.speech_lang_code,
                intent=resp.intent,
                close_after=call.conversation_ended,
            )
        )


async def handle_exotel_agentstream_ws(
    websocket: WebSocket,
    *,
    db_factory: Callable[[], Session],
    settings: Settings,
    asr_provider: ASRProvider | None = None,
    tts_provider: TTSProvider | None = None,
) -> None:
    """Handle one full Exotel AgentStream bidirectional WebSocket call session cleanly."""
    await websocket.accept()
    active_asr = asr_provider or get_asr_provider(settings)
    active_tts = tts_provider or get_tts_provider(settings)

    # Check if backend telephony audio pipeline has live speech providers configured
    has_backend_asr = getattr(active_asr, "mode", "") != "browser" and bool(getattr(active_asr, "is_configured", False))
    has_backend_tts = getattr(active_tts, "mode", "") != "browser" and bool(getattr(active_tts, "is_configured", False))
    if not (has_backend_asr and has_backend_tts):
        err_msg = (
            "Exotel telephone audio requires SARVAM_API_KEY with ASR_PROVIDER=sarvam and TTS_PROVIDER=sarvam. "
            "Browser Web Speech API cannot process PSTN audio streams."
        )
        logger.warning("Exotel WSS rejected/closed cleanly: %s", err_msg)
        db = db_factory()
        try:
            temp_sid = f"unconfigured-{uuid.uuid4().hex[:8]}"
            _upsert_call_log(
                db,
                call_sid=temp_sid,
                stream_sid=None,
                caller_masked="***",
                called_number=settings.exotel_exophone or "",
                session_id=f"tel-exotel-{temp_sid}",
                status="failed",
                end_reason="speech_provider_unconfigured",
                error_detail=err_msg,
                ended=True,
            )
        finally:
            db.close()
        await websocket.send_text(json.dumps({"event": "error", "detail": err_msg}))
        await websocket.close(code=1011)
        return

    call: ExotelCallSession | None = None

    try:
        while True:
            raw_msg = await websocket.receive_text()
            try:
                event_data = json.loads(raw_msg)
            except Exception:
                continue

            event_type = str(event_data.get("event") or "").strip().lower()

            if event_type == "connected":
                logger.info("Exotel AgentStream WebSocket connected.")

            elif event_type == "start":
                start_meta = event_data.get("start") or {}
                stream_sid = str(
                    event_data.get("stream_sid")
                    or start_meta.get("stream_sid")
                    or f"MZ{uuid.uuid4().hex[:16]}"
                )
                call_sid = str(
                    start_meta.get("call_sid")
                    or event_data.get("call_sid")
                    or f"CA{uuid.uuid4().hex[:16]}"
                )
                raw_from = str(start_meta.get("from") or start_meta.get("caller") or "anonymous")
                raw_to = str(start_meta.get("to") or settings.exotel_exophone or "")
                media_fmt = start_meta.get("media_format") or {}
                sample_rate = normalize_exotel_sample_rate(
                    media_fmt.get("sample_rate") or start_meta.get("sample_rate"),
                    default_rate=settings.exotel_stream_sample_rate or 8000,
                )

                cid = parse_caller_id(raw_from)
                tel_session_id = f"tel-exotel-{call_sid}"
                call = ExotelCallSession(
                    call_sid=call_sid,
                    stream_sid=stream_sid,
                    session_id=tel_session_id,
                    caller_number_masked=cid["caller_number_masked"],
                    caller_number_normalized=cid["caller_number_normalized"],
                    called_number=raw_to,
                    sample_rate=sample_rate,
                )
                _ACTIVE_EXOTEL_CALLS[call_sid] = call

                db = db_factory()
                try:
                    _upsert_call_log(
                        db,
                        call_sid=call_sid,
                        stream_sid=stream_sid,
                        caller_masked=call.caller_number_masked,
                        called_number=call.called_number,
                        session_id=tel_session_id,
                        status="in_progress",
                    )
                    greeting = _init_call_conversation_session(
                        db,
                        session_id=tel_session_id,
                        call_sid=call_sid,
                        caller_info=cid,
                    )
                finally:
                    db.close()

                # Open per-CallSid Sarvam realtime ASR stream cleanly (non-blocking)
                try:
                    call.asr_session = active_asr.open_realtime_session(
                        language_hint=call.language_code,
                        encoding="linear16",
                        sample_rate=16000,
                    )
                    await call.asr_session.connect()

                    async def _consume_asr(c: ExotelCallSession) -> None:
                        try:
                            async for ev in c.asr_session.iter_events():
                                if c.closed:
                                    break
                                k = ev.get("kind")
                                if k == "vad" and ev.get("signal") == "START_SPEECH":
                                    if c.tts_playing:
                                        await _interrupt_ai_playback(websocket, c, active_tts)
                                elif k == "partial" and ev.get("transcript"):
                                    c.last_partial_transcript = str(ev["transcript"])
                                elif k == "final" and ev.get("transcript"):
                                    c.pending_final_transcripts.append(str(ev["transcript"]))
                                    c.speech_buffer_16k.clear()
                                    c.speech_active = False
                                    c.silence_ms = 0.0
                                    txt = await _transcribe_caller_buffer(c, active_asr, b"")
                                    if txt:
                                        asyncio.create_task(
                                            _process_caller_utterance(
                                                websocket, c, db_factory, settings, active_tts, txt
                                            )
                                        )
                        except Exception as asr_err:
                            logger.debug("Realtime ASR reader ended for call_sid=%s: %s", c.call_sid, asr_err)

                    call.asr_reader_task = asyncio.create_task(_consume_asr(call))
                except Exception as asr_conn_err:
                    logger.warning(
                        "Sarvam WS unavailable on call_sid=%s (%s); using turn-buffered REST fallback.",
                        call_sid,
                        asr_conn_err,
                    )
                    call.asr_session = None

                logger.info(
                    "Exotel stream started: call_sid=%s stream_sid=%s rate=%dHz caller=%s",
                    call_sid,
                    stream_sid,
                    sample_rate,
                    call.caller_number_masked,
                )
                call.tts_task = asyncio.create_task(
                    _stream_reply_audio(
                        websocket,
                        call,
                        active_tts,
                        text=greeting,
                        speech_lang_code="en-IN",
                        intent="greeting",
                    )
                )

            elif event_type == "media" and call is not None:
                media_obj = event_data.get("media") or {}
                raw_pcm = decode_exotel_media_payload(str(media_obj.get("payload") or ""))
                if not raw_pcm:
                    continue

                pcm_16k = resample_pcm16(raw_pcm, call.sample_rate, 16000)
                chunk_ms = (len(pcm_16k) / 32000.0) * 1000.0
                rms = pcm16_rms(pcm_16k)

                # Telephony barge-in detection while AI is speaking
                if call.tts_playing:
                    if rms >= 650:
                        call.barge_in_streak += 1
                        if call.barge_in_streak >= 2:
                            await _interrupt_ai_playback(websocket, call, active_tts)
                            call.speech_active = True
                            call.silence_ms = 0.0
                            call.speech_buffer_16k.extend(pcm_16k)
                    else:
                        call.barge_in_streak = 0
                    continue

                call.barge_in_streak = 0

                if call.asr_session is not None:
                    try:
                        await call.asr_session.send_audio_chunk(pcm_16k)
                    except Exception:
                        call.asr_session = None

                if rms >= 400:
                    call.speech_active = True
                    call.silence_ms = 0.0
                    call.speech_buffer_16k.extend(pcm_16k)
                elif call.speech_active:
                    call.speech_buffer_16k.extend(pcm_16k)
                    call.silence_ms += chunk_ms
                    silence_threshold_ms = 2500.0 if call.in_phone_capture else 750.0
                    if call.silence_ms >= silence_threshold_ms:
                        if call.asr_session is not None:
                            try:
                                await call.asr_session.send_end()
                            except Exception:
                                pass
                        buffered = bytes(call.speech_buffer_16k)
                        call.speech_buffer_16k.clear()
                        call.speech_active = False
                        call.silence_ms = 0.0
                        transcript = await _transcribe_caller_buffer(call, active_asr, buffered)
                        if transcript:
                            asyncio.create_task(
                                _process_caller_utterance(
                                    websocket, call, db_factory, settings, active_tts, transcript
                                )
                            )

            elif event_type == "dtmf" and call is not None:
                digit = str((event_data.get("dtmf") or {}).get("digit") or "").strip()
                if not digit:
                    continue
                if call.tts_playing:
                    await _interrupt_ai_playback(websocket, call, active_tts)

                if call.in_phone_capture:
                    if digit.isdigit():
                        call.dtmf_buffer += digit
                    if digit == "#" or len(call.dtmf_buffer) >= 10:
                        digits_to_send = call.dtmf_buffer
                        call.dtmf_buffer = ""
                        if digits_to_send:
                            asyncio.create_task(
                                _process_caller_utterance(
                                    websocket, call, db_factory, settings, active_tts, digits_to_send
                                )
                            )
                elif call.awaiting_confirmation and digit in {"1", "2"}:
                    phrase = "Yes, confirm it" if digit == "1" else "No"
                    asyncio.create_task(
                        _process_caller_utterance(
                            websocket, call, db_factory, settings, active_tts, phrase
                        )
                    )
                elif digit == "0":
                    asyncio.create_task(
                        _process_caller_utterance(
                            websocket, call, db_factory, settings, active_tts, "I want to talk to a human receptionist"
                        )
                    )

            elif event_type == "mark" and call is not None:
                mark_name = str((event_data.get("mark") or {}).get("name") or "")
                if mark_name and mark_name == call.active_mark_id:
                    call.active_mark_id = None
                    call.tts_playing = False

            elif event_type == "stop":
                stop_meta = event_data.get("stop") or {}
                reason = str(stop_meta.get("reason") or "stop_event")
                logger.info("Exotel stop event received (call_sid=%s, reason=%s)", call.call_sid if call else None, reason)
                if call is not None:
                    db = db_factory()
                    try:
                        _upsert_call_log(
                            db,
                            call_sid=call.call_sid,
                            stream_sid=call.stream_sid,
                            caller_masked=call.caller_number_masked,
                            called_number=call.called_number,
                            session_id=call.session_id,
                            status="completed",
                            end_reason=reason,
                            ended=True,
                        )
                    finally:
                        db.close()
                break

    except WebSocketDisconnect:
        if call is not None:
            db = db_factory()
            try:
                _upsert_call_log(
                    db,
                    call_sid=call.call_sid,
                    stream_sid=call.stream_sid,
                    caller_masked=call.caller_number_masked,
                    called_number=call.called_number,
                    session_id=call.session_id,
                    status="completed",
                    end_reason="caller_disconnected",
                    ended=True,
                )
            finally:
                db.close()
    except Exception as exc:
        logger.warning("Exotel WSS error: %s", exc)
        if call is not None:
            db = db_factory()
            try:
                _upsert_call_log(
                    db,
                    call_sid=call.call_sid,
                    stream_sid=call.stream_sid,
                    caller_masked=call.caller_number_masked,
                    called_number=call.called_number,
                    session_id=call.session_id,
                    status="failed",
                    end_reason="ws_error",
                    error_detail=str(exc)[:250],
                    ended=True,
                )
            finally:
                db.close()
    finally:
        if call is not None:
            call.closed = True
            call.tts_cancel_event.set()
            if call.tts_task is not None and not call.tts_task.done():
                call.tts_task.cancel()
            if call.asr_reader_task is not None and not call.asr_reader_task.done():
                call.asr_reader_task.cancel()
            if call.asr_session is not None:
                try:
                    await call.asr_session.close(send_end=False)
                except Exception:
                    pass
            _ACTIVE_EXOTEL_CALLS.pop(call.call_sid, None)
        try:
            await websocket.close()
        except Exception:
            pass
