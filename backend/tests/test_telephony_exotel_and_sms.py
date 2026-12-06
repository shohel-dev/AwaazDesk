"""Phase 9 comprehensive tests for Exotel AgentStream WSS, telephone PCM16 framing,
CallSid session isolation, barge-in clear/stop cleanup, Exotel + Twilio SMS,
demo-mode SMS guard, and Phase 3 human-like NLU / phone correction.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import json
import math
import struct
import uuid

from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
import httpx
from sqlalchemy import select
import pytest

from app.config import Settings
from app.database import SessionLocal
from app.main import app
from app.models import Appointment, CallLog, SmsDeliveryLog
from app.services.appointment_service import AppointmentValidationError, confirm_booking_transaction
from app.services.exotel_agentstream import (
    EXOTEL_FRAME_ALIGN_BYTES,
    EXOTEL_MAX_CHUNK_BYTES,
    EXOTEL_MIN_CHUNK_BYTES,
    chunk_pcm16_for_exotel,
    decode_exotel_media_payload,
    encode_exotel_media_payload,
    get_active_exotel_call,
    get_active_exotel_call_count,
    handle_exotel_agentstream_ws,
    pcm16_rms,
    resample_pcm16,
)
from app.services.llm_provider import clinic_today
from app.services.sms_service import ExotelSMSProvider, TwilioSMSProvider, send_booking_confirmation_sms


def _make_tone_pcm16(sample_rate: int = 8000, duration_ms: int = 120, amplitude: int = 4000) -> bytes:
    """Generate clean mono 16-bit signed LE PCM tone bytes (deterministic non-silence)."""
    num_samples = int(sample_rate * duration_ms / 1000)
    samples = [
        int(amplitude * math.sin(2.0 * math.pi * 440.0 * i / sample_rate))
        for i in range(num_samples)
    ]
    return struct.pack(f"<{num_samples}h", *samples)


def _make_silence_pcm16(sample_rate: int = 8000, duration_ms: int = 120) -> bytes:
    num_samples = int(sample_rate * duration_ms / 1000)
    return b"\x00\x00" * num_samples


def _next_working_day(min_days: int = 1) -> str:
    d = clinic_today("Asia/Kolkata") + timedelta(days=min_days)
    while d.weekday() == 6:
        d += timedelta(days=1)
    return d.isoformat()


class _FakeRealtimeASRSession:
    """Deterministic fake realtime WS session for telephone audio adapter testing."""

    def __init__(self, script_transcripts: list[str] | None = None) -> None:
        self._queue: asyncio.Queue[dict] = asyncio.Queue()
        self._script = list(script_transcripts or [])
        self._chunk_count = 0
        self.closed = False

    async def connect(self) -> None:
        await self._queue.put({"kind": "session_begin", "request_id": "fake-ws-1"})

    async def send_audio_chunk(self, pcm_bytes: bytes, *, encoding: str = "pcm_s16le", sample_rate: int = 16000) -> None:
        _ = pcm_bytes, encoding, sample_rate
        self._chunk_count += 1

    async def send_end(self) -> None:
        if self._script:
            txt = self._script.pop(0)
            await self._queue.put(
                {"kind": "final", "transcript": txt, "detected_language": "Hinglish", "bcp47": "hi-IN", "confidence": 0.92}
            )

    async def iter_events(self):
        while not self.closed:
            ev = await self._queue.get()
            if ev.get("kind") == "_stop":
                return
            yield ev

    async def close(self, *, send_end: bool = True) -> None:
        _ = send_end
        self.closed = True
        await self._queue.put({"kind": "_stop"})


class _FakeTelephonyASR:
    provider_name = "fake-sarvam-asr"
    mode = "central"
    is_configured = True

    def __init__(self, transcripts: list[str]) -> None:
        self._transcripts = list(transcripts)

    def open_realtime_session(self, **kwargs) -> _FakeRealtimeASRSession:
        _ = kwargs
        return _FakeRealtimeASRSession(self._transcripts)

    async def transcribe_audio(self, audio_bytes: bytes, **kwargs) -> dict:
        _ = audio_bytes, kwargs
        txt = self._transcripts.pop(0) if self._transcripts else ""
        return {"transcript": txt, "detected_language": "Hinglish", "confidence": 0.9}


class _FakeTelephonyTTS:
    provider_name = "fake-sarvam-tts"
    mode = "central"
    is_configured = True

    def __init__(self) -> None:
        self.spoken_texts: list[str] = []
        self.cancelled_sessions: list[str] = []

    async def synthesize_stream(self, text: str, language: str, **kwargs):
        _ = language, kwargs
        self.spoken_texts.append(text)
        # Emit ~3200 bytes PCM16 tone
        yield _make_tone_pcm16(sample_rate=8000, duration_ms=250, amplitude=2500)

    def cancel(self, session_id: str) -> bool:
        self.cancelled_sessions.append(session_id)
        return True


def test_audio_frame_parsing_resampling_and_exotel_chunk_alignment() -> None:
    """Verify base64 PCM16 encode/decode, resampling, RMS, and 320-byte / 3200B..100KB Exotel bounds."""
    pcm_8k = _make_tone_pcm16(sample_rate=8000, duration_ms=100, amplitude=3500)
    assert len(pcm_8k) == 1600
    assert pcm16_rms(pcm_8k) > 1500

    b64 = encode_exotel_media_payload(pcm_8k)
    decoded = decode_exotel_media_payload(b64)
    assert decoded == pcm_8k

    pcm_16k = resample_pcm16(pcm_8k, 8000, 16000)
    assert 3000 <= len(pcm_16k) <= 3400

    # Oversized + undersized tail slicing must always stay inside Exotel documented limits
    chunks = chunk_pcm16_for_exotel(b"\x01\x02" * 5200, chunk_bytes=6400)
    assert len(chunks) >= 2
    for ch in chunks:
        assert EXOTEL_MIN_CHUNK_BYTES <= len(ch) <= EXOTEL_MAX_CHUNK_BYTES
        assert len(ch) % EXOTEL_FRAME_ALIGN_BYTES == 0


def test_exotel_ws_rejects_honestly_when_speech_providers_unconfigured() -> None:
    """Live PSTN WS must fail honestly when SARVAM_API_KEY / central speech is unconfigured."""
    with TestClient(app) as client:
        client.post("/api/demo/reset")
        with client.websocket_connect("/api/telephony/exotel/ws") as ws:
            raw = ws.receive_text()
            ev = json.loads(raw)
            assert ev["event"] == "error"
            assert "SARVAM_API_KEY" in ev["detail"]

        db = SessionLocal()
        try:
            latest = db.scalar(select(CallLog).order_by(CallLog.id.desc()).limit(1))
            assert latest is not None
            assert latest.status == "failed"
            assert latest.end_reason == "speech_provider_unconfigured"
        finally:
            db.close()


def test_exotel_ws_events_call_isolation_dtmf_and_stop_cleanup() -> None:
    """Simulate full Exotel AgentStream lifecycle, 2 concurrent CallSids, booking, and cleanup."""
    asr_a = _FakeTelephonyASR(["Kal 5:30 PM Dr. Ananya", "Rohan Kulkarni", "9876543210"])
    tts_a = _FakeTelephonyTTS()
    asr_b = _FakeTelephonyASR(["Clinic timings kya hai?"])
    tts_b = _FakeTelephonyTTS()

    test_app = FastAPI()
    live_settings = Settings(demo_mode=False, exotel_enabled=False, twilio_enabled=False)

    @test_app.websocket("/ws-a")
    async def ws_a(ws: WebSocket) -> None:
        await handle_exotel_agentstream_ws(
            ws, db_factory=SessionLocal, settings=live_settings, asr_provider=asr_a, tts_provider=tts_a
        )

    @test_app.websocket("/ws-b")
    async def ws_b(ws: WebSocket) -> None:
        await handle_exotel_agentstream_ws(
            ws, db_factory=SessionLocal, settings=live_settings, asr_provider=asr_b, tts_provider=tts_b
        )

    with TestClient(app) as main_client:
        main_client.post("/api/demo/reset")
        before_count = len(main_client.get("/api/appointments").json()["appointments"])

    call_a = f"CA-{uuid.uuid4().hex[:8]}"
    call_b = f"CA-{uuid.uuid4().hex[:8]}"
    stream_a = f"MZ-{uuid.uuid4().hex[:8]}"
    stream_b = f"MZ-{uuid.uuid4().hex[:8]}"

    with TestClient(test_app) as ws_client:
        with ws_client.websocket_connect("/ws-a") as sock_a, ws_client.websocket_connect("/ws-b") as sock_b:
            sock_a.send_text(json.dumps({"event": "connected"}))
            sock_b.send_text(json.dumps({"event": "connected"}))

            sock_a.send_text(
                json.dumps(
                    {
                        "event": "start",
                        "stream_sid": stream_a,
                        "start": {
                            "stream_sid": stream_a,
                            "call_sid": call_a,
                            "from": "+919822334455",
                            "to": "08012345678",
                            "media_format": {"encoding": "linear16", "sample_rate": "8000"},
                        },
                    }
                )
            )
            sock_b.send_text(
                json.dumps(
                    {
                        "event": "start",
                        "stream_sid": stream_b,
                        "start": {
                            "stream_sid": stream_b,
                            "call_sid": call_b,
                            "from": "+919811112222",
                            "to": "08012345678",
                            "media_format": {"encoding": "linear16", "sample_rate": "8000"},
                        },
                    }
                )
            )

            # Drain greeting media + mark frames on both isolated calls
            mark_a = None
            for _ in range(5):
                msg = json.loads(sock_a.receive_text())
                if msg["event"] == "mark":
                    mark_a = msg["mark"]["name"]
                    sock_a.send_text(json.dumps({"event": "mark", "stream_sid": stream_a, "mark": {"name": mark_a}}))
                    break
                assert msg["event"] == "media"
                assert msg["stream_sid"] == stream_a
                decoded = decode_exotel_media_payload(msg["media"]["payload"])
                assert len(decoded) >= EXOTEL_MIN_CHUNK_BYTES

            for _ in range(5):
                msg_b = json.loads(sock_b.receive_text())
                if msg_b["event"] == "mark":
                    sock_b.send_text(
                        json.dumps({"event": "mark", "stream_sid": stream_b, "mark": {"name": msg_b["mark"]["name"]}})
                    )
                    break

            assert get_active_exotel_call(call_a) is not None
            assert get_active_exotel_call(call_b) is not None
            assert get_active_exotel_call(call_a).session_id != get_active_exotel_call(call_b).session_id

            # Helper to stream one speech burst + 900ms silence on sock_a
            tone_b64 = encode_exotel_media_payload(_make_tone_pcm16(8000, 120, 3200))
            silence_b64 = encode_exotel_media_payload(_make_silence_pcm16(8000, 120))

            def send_utterance_and_drain(sock, stream_sid: str) -> None:
                for _ in range(2):
                    sock.send_text(json.dumps({"event": "media", "stream_sid": stream_sid, "media": {"payload": tone_b64}}))
                for _ in range(8):
                    sock.send_text(json.dumps({"event": "media", "stream_sid": stream_sid, "media": {"payload": silence_b64}}))
                for _ in range(6):
                    frame = json.loads(sock.receive_text())
                    if frame["event"] == "mark":
                        sock.send_text(json.dumps({"event": "mark", "stream_sid": stream_sid, "mark": {"name": frame["mark"]["name"]}}))
                        break

            # Call B asks clinic timings (unrelated to Call A's booking)
            send_utterance_and_drain(sock_b, stream_b)
            assert any("Paud Road" in txt or "9:30 AM" in txt for txt in tts_b.spoken_texts)

            # Call A executes full booking -> Slot -> Name -> Phone -> DTMF "1" confirm!
            send_utterance_and_drain(sock_a, stream_a)  # Kal 5:30 PM Dr. Ananya
            send_utterance_and_drain(sock_a, stream_a)  # Rohan Kulkarni
            send_utterance_and_drain(sock_a, stream_a)  # 9876543210

            # Confirm via DTMF "1" keypad press!
            sock_a.send_text(json.dumps({"event": "dtmf", "stream_sid": stream_a, "dtmf": {"digit": "1", "duration": "100"}}))
            for _ in range(6):
                frame = json.loads(sock_a.receive_text())
                if frame["event"] == "mark":
                    break

            # Stop events cleanly finalize both sessions
            sock_a.send_text(json.dumps({"event": "stop", "stream_sid": stream_a, "stop": {"call_sid": call_a, "reason": "callended"}}))
            sock_b.send_text(json.dumps({"event": "stop", "stream_sid": stream_b, "stop": {"call_sid": call_b, "reason": "callended"}}))

    assert get_active_exotel_call_count() == 0

    with TestClient(app) as check_client:
        appts = check_client.get("/api/appointments").json()["appointments"]
        assert len(appts) == before_count + 1
        assert appts[0]["patient_name"] == "Rohan Kulkarni"
        assert appts[0]["status"] == "confirmed"
        check_client.post("/api/demo/reset")


def test_exotel_barge_in_sends_clear_event_and_cancels_tts() -> None:
    """Loud caller speech during AI TTS must immediately trigger Exotel `clear` and cancel TTS."""
    asr = _FakeTelephonyASR(["Clinic address?"])
    tts = _FakeTelephonyTTS()

    class _SlowTTS(_FakeTelephonyTTS):
        async def synthesize_stream(self, text: str, language: str, **kwargs):
            _ = language, kwargs
            self.spoken_texts.append(text)
            for _ in range(10):
                yield _make_tone_pcm16(sample_rate=8000, duration_ms=100, amplitude=2500)
                await asyncio.sleep(0.05)

    slow_tts = _SlowTTS()
    test_app = FastAPI()
    live_settings = Settings(demo_mode=False)

    @test_app.websocket("/ws-bi")
    async def ws_bi(ws: WebSocket) -> None:
        await handle_exotel_agentstream_ws(
            ws, db_factory=SessionLocal, settings=live_settings, asr_provider=asr, tts_provider=slow_tts
        )

    call_sid = f"CA-bi-{uuid.uuid4().hex[:6]}"
    stream_sid = f"MZ-bi-{uuid.uuid4().hex[:6]}"
    tone_b64 = encode_exotel_media_payload(_make_tone_pcm16(8000, 120, 4000))

    with TestClient(test_app) as client:
        with client.websocket_connect("/ws-bi") as sock:
            sock.send_text(json.dumps({"event": "connected"}))
            sock.send_text(
                json.dumps(
                    {
                        "event": "start",
                        "stream_sid": stream_sid,
                        "start": {"stream_sid": stream_sid, "call_sid": call_sid, "from": "9876543210"},
                    }
                )
            )
            first_media = json.loads(sock.receive_text())
            assert first_media["event"] == "media"

            # Send 2 loud speech bursts while AI greeting is mid-playback
            sock.send_text(json.dumps({"event": "media", "stream_sid": stream_sid, "media": {"payload": tone_b64}}))
            sock.send_text(json.dumps({"event": "media", "stream_sid": stream_sid, "media": {"payload": tone_b64}}))

            events_seen = []
            for _ in range(12):
                ev = json.loads(sock.receive_text())
                events_seen.append(ev["event"])
                if ev["event"] == "clear":
                    break
            assert "clear" in events_seen
            assert len(slow_tts.cancelled_sessions) >= 1
            sock.send_text(json.dumps({"event": "stop", "stream_sid": stream_sid, "stop": {"call_sid": call_sid}}))

    assert get_active_exotel_call_count() == 0


def test_sms_sent_post_commit_idempotent_demo_guard_failure_and_twilio_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test Exotel SMS v1 payload, demo guard, idempotency, failure grace, and Twilio fallback."""
    with TestClient(app) as client:
        client.post("/api/demo/reset")

    db = SessionLocal()
    try:
        # 1. Failed/unconfirmed booking must NEVER call SMS
        live_exo_settings = Settings(
            demo_mode=False,
            exotel_enabled=True,
            exotel_api_key="key1",
            exotel_api_token="tok1",
            exotel_account_sid="sid1",
            exotel_exophone="08011223344",
            exotel_region="in",
            exotel_sms_sender_id="AWZDSK",
            exotel_dlt_entity_id="1234567890",
            exotel_dlt_template_id="9876543210",
            sms_provider="exotel",
        )
        sent_calls: list[dict] = []

        def fake_post(self, url, **kwargs):
            sent_calls.append({"url": url, "auth": kwargs.get("auth"), "data": kwargs.get("data")})
            return httpx.Response(
                200,
                json={"SMSMessage": {"Sid": "sms-exo-1001", "Status": "queued"}},
                request=httpx.Request("POST", url),
            )

        monkeypatch.setattr(httpx.Client, "post", fake_post)

        with pytest.raises(AppointmentValidationError):
            confirm_booking_transaction(
                db,
                live_exo_settings,
                doctor_id=1,
                appointment_date=_next_working_day(2),
                time_slot="05:30 PM",
                patient_name="Suresh Nair",
                patient_phone="9823456789",
                confirmed_by_patient=False,
            )
        assert len(sent_calls) == 0

        # 2. Safe Demo Mode guard: browser booking when demo_mode=True must NOT send billable SMS
        demo_settings = Settings(
            demo_mode=True,
            exotel_enabled=True,
            exotel_api_key="key1",
            exotel_api_token="tok1",
            exotel_account_sid="sid1",
            exotel_exophone="08011223344",
            exotel_sms_sender_id="AWZDSK",
        )
        demo_booked = confirm_booking_transaction(
            db,
            demo_settings,
            doctor_id=1,
            appointment_date=_next_working_day(2),
            time_slot="05:30 PM",
            patient_name="Suresh Nair",
            patient_phone="9823456789",
            confirmed_by_patient=True,
            idempotency_key=f"demo-{uuid.uuid4().hex[:6]}",
            is_live_telephony=False,
        )
        assert demo_booked["sms"]["status"] == "skipped_demo"
        assert len(sent_calls) == 0

        # 3. Live Exotel booking triggers single DLT-compliant SMS & idempotent replay prevents duplicates
        live_idem = f"live-{uuid.uuid4().hex[:6]}"
        live_booked = confirm_booking_transaction(
            db,
            live_exo_settings,
            doctor_id=1,
            appointment_date=_next_working_day(3),
            time_slot="06:00 PM",
            patient_name="Anjali Rao",
            patient_phone="9845612345",
            confirmed_by_patient=True,
            idempotency_key=live_idem,
            is_live_telephony=True,
        )
        assert live_booked["sms"]["status"] == "queued"
        assert live_booked["sms"]["provider"] == "exotel"
        assert live_booked["sms"]["message_id"] == "sms-exo-1001"
        assert len(sent_calls) == 1
        assert "api.in.exotel.com/v1/Accounts/sid1/Sms/send" in sent_calls[0]["url"]
        assert sent_calls[0]["data"]["To"] == "+919845612345"
        assert sent_calls[0]["data"]["DltEntityId"] == "1234567890"
        assert sent_calls[0]["data"]["DltTemplateId"] == "9876543210"
        assert "AWZ-" in sent_calls[0]["data"]["Body"]

        # Retry SMS for same appointment/idempotency key -> zero additional provider calls
        replay = send_booking_confirmation_sms(
            db,
            live_exo_settings,
            appointment_id=live_booked["id"],
            patient_name="Anjali Rao",
            patient_phone="9845612345",
            doctor_name=live_booked["doctor_name"],
            appointment_date=live_booked["appointment_date"],
            time_slot=live_booked["time_slot"],
            booking_reference=f"AWZ-{live_booked['id']:04d}",
            token_number=live_booked["token_number"],
            clinic_name="Arogya Seva Polyclinic",
            clinic_phone="+91 90000 00100",
            idempotency_key=live_idem,
            is_live_telephony=True,
        )
        assert replay["idempotent_replay"] is True
        assert len(sent_calls) == 1

        # 4. Exotel failure + Twilio fallback (strictly no duplicate when Exotel succeeds, falls back only on failure)
        sent_calls.clear()

        def fake_exotel_fail_twilio_ok(self, url, **kwargs):
            sent_calls.append({"url": url, "data": kwargs.get("data")})
            if "exotel.com" in url:
                return httpx.Response(
                    400,
                    json={"RestException": {"Message": "DLT template mismatch"}},
                    request=httpx.Request("POST", url),
                )
            return httpx.Response(
                201,
                json={"sid": "SM-twilio-999", "status": "queued"},
                request=httpx.Request("POST", url),
            )

        monkeypatch.setattr(httpx.Client, "post", fake_exotel_fail_twilio_ok)
        fallback_settings = Settings(
            demo_mode=False,
            exotel_enabled=True,
            exotel_api_key="k",
            exotel_api_token="t",
            exotel_account_sid="s",
            exotel_sms_sender_id="AWZ",
            twilio_enabled=True,
            twilio_account_sid="AC123",
            twilio_auth_token="twtok",
            twilio_phone_number="+15550001111",
            sms_provider="exotel",
        )
        fb_booked = confirm_booking_transaction(
            db,
            fallback_settings,
            doctor_id=2,
            appointment_date=_next_working_day(3),
            time_slot="10:00 AM",
            patient_name="Kavita More",
            patient_phone="9867890123",
            confirmed_by_patient=True,
            idempotency_key=f"fb-{uuid.uuid4().hex[:6]}",
            is_live_telephony=True,
        )
        assert fb_booked["status"] == "confirmed"
        assert fb_booked["sms"]["provider"] == "twilio"
        assert fb_booked["sms"]["message_id"] == "SM-twilio-999"
        assert len(sent_calls) == 2

        # 5. Total SMS provider outage must NEVER fail appointment booking
        def fake_all_fail(self, url, **kwargs):
            return httpx.Response(503, text="Upstream down", request=httpx.Request("POST", url))

        monkeypatch.setattr(httpx.Client, "post", fake_all_fail)
        fail_booked = confirm_booking_transaction(
            db,
            fallback_settings,
            doctor_id=2,
            appointment_date=_next_working_day(3),
            time_slot="10:30 AM",
            patient_name="Manish Patwardhan",
            patient_phone="9876001122",
            confirmed_by_patient=True,
            idempotency_key=f"fail-{uuid.uuid4().hex[:6]}",
            is_live_telephony=True,
        )
        assert fail_booked["status"] == "confirmed"
        assert fail_booked["sms"]["status"] == "failed"
    finally:
        db.close()

    with TestClient(app) as client:
        client.post("/api/demo/reset")


def test_phase3_phone_correction_late_slots_noon_and_telephony_status_api() -> None:
    """Verify phone replacement without concat bug, 12:30 afternoon, late slots, and status endpoints."""
    with TestClient(app) as client:
        client.post("/api/demo/reset")
        sid = f"p3-{uuid.uuid4().hex[:8]}"
        target_date = _next_working_day(2)

        # Late slot request shows evening/afternoon slots instead of morning ones
        r_late = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": "Dr. Ananya ke saath kal thoda late slot dikhao",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r_late["intent"] == "doctor_availability"
        assert "5:30 PM" in r_late["assistant_reply"] or "6 PM" in r_late["assistant_reply"]

        # Explicit "Available hai?" routes to doctor_availability cleanly
        r_avail = client.post(
            "/api/voice/turn",
            json={"session_id": f"av-{uuid.uuid4().hex[:6]}", "message": "Available hai?", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert r_avail["intent"] == "doctor_availability"

        # 12:30 afternoon resolves to 12:30 PM (not 12:30 AM)
        r_1230 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": f"Dr. Ananya on {target_date} at 12:30 afternoon",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert "12:30" in r_1230["assistant_reply"]

        # Use open valid slot -> enter name -> partial phone -> full replacement correction
        client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": f"Dr. Ananya Deshmukh on {target_date} at 05:30 PM",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        )
        client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Deepak Mehta", "language_code": "hinglish", "input_mode": "voice"},
        )
        p1 = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "98765", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert p1["phone_capture"]["digits_collected"] == 5

        # Caller corrects with full replacement number -> must NOT concatenate into 15-digit overflow!
        p2 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": "Nahi mera number 9811223344 hai",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert p2["requires_confirmation"] is True
        assert p2["pending_confirmation"]["patient_phone"] == "9811223344"

        # Status & Exotel callback endpoints
        cb = client.post(
            "/api/telephony/exotel/status-callback",
            data={"CallSid": "CA-cb-1", "Status": "completed", "From": "+919811223344", "To": "08011112222"},
        )
        assert cb.status_code == 200
        assert cb.json()["call_status"] == "completed"

        st = client.get("/api/telephony/status")
        assert st.status_code == 200
        body = st.json()
        assert "exotel" in body and "twilio" in body and "sms" in body and "public_ws" in body
        assert body["last_call"]["call_sid"] == "CA-cb-1"
        assert body["last_call"]["caller_masked"] == "***3344"

        client.post("/api/demo/reset")
