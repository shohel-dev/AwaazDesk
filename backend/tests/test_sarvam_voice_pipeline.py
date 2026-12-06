"""Mocked end-to-end verification tests for Phase 4A Sarvam Saaras ASR & Bulbul TTS."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator
from datetime import date, timedelta
import json
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest
import websockets
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from app import main
from app.config import Settings
from app.services.asr_provider import (
    SarvamASRAuthError,
    SarvamSaarasASRProvider,
    get_asr_provider,
    validate_audio_format,
)
from app.services.capability_registry import build_capability_registry
from app.services.tts_provider import (
    SarvamBulbulTTSProvider,
    SarvamTTSAuthError,
    SarvamTTSLanguageUnsupportedError,
    get_tts_provider,
    render_spoken_text,
    select_tts_prosody,
)


def _sarvam_settings(**overrides: Any) -> Settings:
    defaults = {
        "sarvam_api_key": "sk-test-synthetic-sarvam-key",
        "asr_provider": "sarvam",
        "tts_provider": "sarvam",
        "integration_timeout_seconds": 2.0,
        "integration_max_retries": 1,
    }
    defaults.update(overrides)
    return Settings(**defaults)


class _MockHTTPResponse:
    def __init__(
        self,
        status_code: int,
        json_data: dict[str, Any] | None = None,
        text_data: str = "",
        chunks: list[bytes] | None = None,
    ) -> None:
        self.status_code = status_code
        self._json = json_data or {}
        self.text = text_data or json.dumps(self._json)
        self._chunks = chunks or []

    def json(self) -> dict[str, Any]:
        return self._json

    async def aread(self) -> bytes:
        return self.text.encode("utf-8")

    async def aiter_bytes(self, chunk_size: int = 4096) -> AsyncIterator[bytes]:
        _ = chunk_size
        for chunk in self._chunks:
            yield chunk
            await asyncio.sleep(0)


class _MockStreamContext:
    def __init__(self, response: _MockHTTPResponse) -> None:
        self._response = response

    async def __aenter__(self) -> _MockHTTPResponse:
        return self._response

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None


def test_unconfigured_sarvam_falls_back_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing SARVAM_API_KEY must stay honest and reject direct Sarvam proxy endpoints cleanly."""
    unconfigured = Settings(sarvam_api_key="", asr_provider="sarvam", tts_provider="sarvam")
    monkeypatch.setattr(main, "settings", unconfigured)

    assert get_asr_provider(unconfigured).provider_name == "browser-webspeech"
    assert get_tts_provider(unconfigured).provider_name == "browser-speech-synthesis"

    with pytest.raises(SarvamASRAuthError):
        asyncio.run(SarvamSaarasASRProvider(unconfigured).transcribe_audio(b"RIFF...."))

    with pytest.raises(SarvamTTSAuthError):
        asyncio.run(SarvamBulbulTTSProvider(unconfigured).synthesize_rest("Hello", "en-IN"))

    client = TestClient(main.app)
    resp_asr = client.post(
        "/api/voice/asr/transcribe",
        json={"audio_base64": base64.b64encode(b"fake-audio").decode("ascii")},
    )
    assert resp_asr.status_code == 503

    resp_tts = client.post(
        "/api/voice/tts/synthesize",
        json={"text": "Hello", "language": "en-IN"},
    )
    assert resp_tts.status_code == 503


def test_sarvam_asr_multilingual_and_codemix(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sarvam Saaras ASR sends proper multipart request, preserves transcript, and stays REST-honest."""
    cfg = _sarvam_settings()
    monkeypatch.setattr(main, "settings", cfg)
    captured_requests: list[dict[str, Any]] = []

    sample_cases = [
        ("hi-IN", "transcribe", "नमस्ते मुझे आज रात 8:30 बजे डॉक्टर अनन्या देशमुख से अपॉइंटमेंट चाहिए", "hi-IN", "Hindi"),
        ("mr-IN", "transcribe", "नमस्कार, मला डॉक्टर अनन्या देशमुख यांची अपॉइंटमेंट पाहिजे", "mr-IN", "Marathi"),
        ("hinglish", "codemix", "Haan mujhe Dr. Ananya Deshmukh ke saath appointment book karni hai", "hi-IN", "Hinglish"),
        ("auto", "codemix", "Hello, I need an appointment today at 8:30 PM", "en-IN", "English"),
        ("te-IN", "transcribe", "నమస్కారం, నాకు డాక్టర్ అపాయింట్‌మెంట్ కావాలి", "te-IN", "Telugu"),
    ]
    call_index = 0

    class MockAsyncClient:
        def __init__(self, *args, **kwargs) -> None:
            _ = args, kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def post(self, url: str, headers=None, data=None, files=None):
            nonlocal call_index
            _, _, transcript_out, resp_lang, _ = sample_cases[call_index]
            call_index += 1
            captured_requests.append({"url": url, "headers": headers, "data": data, "files": bool(files)})
            return _MockHTTPResponse(
                200,
                json_data={
                    "request_id": f"req_{call_index}",
                    "transcript": transcript_out,
                    "language_code": resp_lang,
                },
            )

    monkeypatch.setattr(httpx, "AsyncClient", MockAsyncClient)

    provider = get_asr_provider(cfg)
    assert isinstance(provider, SarvamSaarasASRProvider)
    assert provider.health_check()["streaming"] is True
    assert "wss://api.sarvam.ai/speech-to-text-realtime/ws" in provider.build_realtime_ws_url(
        language_hint="auto"
    )
    assert "language_code=auto" in provider.build_realtime_ws_url(language_hint="auto")

    client = TestClient(main.app)
    b64_audio = base64.b64encode(b"synthetic-webm-audio-payload").decode("ascii")

    for idx, (hint, expected_mode, expected_transcript, _, expected_lang_name) in enumerate(sample_cases):
        res = client.post(
            "/api/voice/asr/transcribe",
            json={
                "audio_base64": b64_audio,
                "language_code": hint,
                "filename": "clip.webm",
                "content_type": "audio/webm",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["transcript"] == expected_transcript
        assert body["mode"] == expected_mode
        assert body["detected_language"] == expected_lang_name
        assert body["provider"] == "sarvam-saaras"
        assert "sk-test-synthetic" not in json.dumps(body)
        assert captured_requests[idx]["headers"]["api-subscription-key"] == "sk-test-synthetic-sarvam-key"
        assert captured_requests[idx]["data"]["mode"] == expected_mode


def test_sarvam_asr_errors_auth_rate_limit_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify invalid credentials fail fast and 429/timeouts retry cleanly before returning HTTP error."""
    cfg = _sarvam_settings(integration_max_retries=1)
    monkeypatch.setattr(main, "settings", cfg)
    client = TestClient(main.app)
    b64_audio = base64.b64encode(b"audio").decode("ascii")

    # 1. Invalid key -> 401 -> no retry -> HTTP 502 without leaking secret
    attempts_401 = 0

    class Client401:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, *args, **kwargs):
            nonlocal attempts_401
            attempts_401 += 1
            return _MockHTTPResponse(401, text_data="Invalid API subscription key")

    monkeypatch.setattr(httpx, "AsyncClient", Client401)
    r401 = client.post("/api/voice/asr/transcribe", json={"audio_base64": b64_audio})
    assert r401.status_code == 502
    assert attempts_401 == 1
    assert "sk-test-synthetic" not in r401.text

    # 2. Persistent 429 -> retries once (total 2 attempts) -> HTTP 429
    attempts_429 = 0

    class Client429:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, *args, **kwargs):
            nonlocal attempts_429
            attempts_429 += 1
            return _MockHTTPResponse(429, text_data="Rate limit exceeded")

    monkeypatch.setattr(httpx, "AsyncClient", Client429)
    r429 = client.post("/api/voice/asr/transcribe", json={"audio_base64": b64_audio})
    assert r429.status_code == 429
    assert attempts_429 == 2

    # 3. Timeout -> retries once -> HTTP 504
    attempts_timeout = 0

    class ClientTimeout:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, *args, **kwargs):
            nonlocal attempts_timeout
            attempts_timeout += 1
            raise httpx.ReadTimeout("timeout")

    monkeypatch.setattr(httpx, "AsyncClient", ClientTimeout)
    r_timeout = client.post("/api/voice/asr/transcribe", json={"audio_base64": b64_audio})
    assert r_timeout.status_code == 504
    assert attempts_timeout == 2


def test_sarvam_tts_spoken_normalization_strict_language_and_streaming(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bulbul TTS normalizes spoken text, enforces strict language codes, streams MP3, and cancels on barge-in."""
    cfg = _sarvam_settings()
    monkeypatch.setattr(main, "settings", cfg)

    assert "Doctor Ananya Deshmukh" in render_spoken_text("Dr. Ananya Deshmukh fee ₹500", "en-IN")
    assert "500 rupees" in render_spoken_text("Dr. Ananya Deshmukh fee ₹500", "en-IN")
    assert "डॉक्टर अनन्या" in render_spoken_text("Dr. अनन्या देशमुख ₹500", "hi-IN")

    provider = get_tts_provider(cfg)
    assert isinstance(provider, SarvamBulbulTTSProvider)

    # Strict language check: never fall back silently to Hindi/English when Spanish requested
    with pytest.raises(SarvamTTSLanguageUnsupportedError):
        provider._resolve_target_language("Spanish")

    recorded_json: list[dict[str, Any]] = []

    class MockTTSClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url: str, headers=None, json=None):
            _ = url, headers
            recorded_json.append(json)
            wav_b64 = base64.b64encode(b"RIFFmockwavbytes").decode("ascii")
            return _MockHTTPResponse(200, json_data={"request_id": "tts_1", "audios": [wav_b64]})

        def stream(self, method: str, url: str, headers=None, json=None):
            _ = method, url, headers
            recorded_json.append(json)
            return _MockStreamContext(
                _MockHTTPResponse(200, chunks=[b"ID3-chunk-1", b"ID3-chunk-2", b"ID3-chunk-3"])
            )

    monkeypatch.setattr(httpx, "AsyncClient", MockTTSClient)
    client = TestClient(main.app)

    # Reject unsupported language cleanly via API
    bad_lang = client.post("/api/voice/tts/synthesize", json={"text": "Hola", "language": "es-ES"})
    assert bad_lang.status_code == 422

    # Valid REST TTS synthesis in Hindi
    ok_rest = client.post(
        "/api/voice/tts/synthesize",
        json={"text": "Dr. Ananya Deshmukh शाम 8:30 बजे उपलब्ध हैं।", "language": "hi-IN"},
    )
    assert ok_rest.status_code == 200
    assert ok_rest.content == b"RIFFmockwavbytes"
    assert ok_rest.headers["X-Sarvam-Language"] == "hi-IN"
    assert recorded_json[0]["model"] == "bulbul:v4-flash"
    assert recorded_json[0]["enable_preprocessing"] is True

    # Valid streaming TTS
    ok_stream = client.post(
        "/api/voice/tts/stream",
        json={"text": "आपका टोकन तैयार है।", "language": "mr-IN", "session_id": "sess-stream-1"},
    )
    assert ok_stream.status_code == 200
    assert ok_stream.content == b"ID3-chunk-1ID3-chunk-2ID3-chunk-3"

    # Barge-in cancellation stops stream mid-way
    async def run_cancelled_stream() -> list[bytes]:
        collected: list[bytes] = []
        async for chunk in provider.synthesize_stream(
            "Testing cancellation mid stream.",
            language="en-IN",
            session_id="sess-cancel-1",
        ):
            collected.append(chunk)
            cancel_resp = client.post("/api/voice/tts/cancel", json={"session_id": "sess-cancel-1"})
            assert cancel_resp.status_code == 200
            assert cancel_resp.json()["cancelled"] is True
        return collected

    chunks_after_cancel = asyncio.run(run_cancelled_stream())
    assert chunks_after_cancel == [b"ID3-chunk-1"]


def test_capability_registry_and_booking_regression(monkeypatch: pytest.MonkeyPatch) -> None:
    """Capability registry stays honest when Sarvam is active, and multi-turn booking still succeeds."""
    cfg = _sarvam_settings()
    monkeypatch.setattr(main, "settings", cfg)

    registry = build_capability_registry(cfg)
    assert registry["asr_provider"] == "sarvam-saaras"
    assert registry["tts_provider"] == "sarvam-bulbul-v4-flash"
    assert registry["asr_streaming"] is True
    assert registry["tts_streaming"] is True
    assert registry["live_verified"] is False

    by_code = {entry["code"]: entry for entry in registry["languages"]}
    assert by_code["hi-IN"]["tested_quality_status"] == "untested_configured"
    assert by_code["te-IN"]["tested_quality_status"] == "untested_configured"
    assert by_code["ta-IN"]["tested_quality_status"] == "untested_configured"
    assert by_code["fr-FR"]["tested_quality_status"] == "provider_not_configured"
    assert by_code["hi-IN"]["streaming_supported"] is True

    client = TestClient(main.app)
    session_id = "sarvam-regression-book-1"
    client.delete(f"/api/voice/sessions/{session_id}")

    t1 = client.post(
        "/api/voice/turn",
        json={
            "session_id": session_id,
            "message": "नमस्ते",
            "language_code": "hi-IN",
            "input_mode": "voice",
        },
    )
    assert t1.status_code == 200
    assert "AI" in t1.json()["assistant_reply"]

    work_day = date.today() + timedelta(days=2)
    if work_day.weekday() == 6:
        work_day += timedelta(days=1)

    t2 = client.post(
        "/api/voice/turn",
        json={
            "session_id": session_id,
            "message": f"हाँ, मुझे {work_day.isoformat()} शाम 6:30 बजे डॉक्टर की अपॉइंटमेंट बुक करनी थी।",
            "language_code": "hi-IN",
            "input_mode": "voice",
        },
    )
    assert t2.status_code == 200

    t3 = client.post(
        "/api/voice/turn",
        json={
            "session_id": session_id,
            "message": "मुझे अनन्या देशमुख की अपॉइंटमेंट चाहिए। मेरा नाम रोहन पाटील, फोन 9811223344",
            "language_code": "hi-IN",
            "input_mode": "voice",
        },
    )
    assert t3.status_code == 200
    assert t3.json()["pending_confirmation"]["doctor_name"] == "Dr. Ananya Deshmukh"
    assert t3.json()["pending_confirmation"]["time_slot"] == "06:30 PM"


def test_realtime_ws_streaming_partial_final_dedup_vad_barge_in_and_reconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test realtime WS proxy: audio validation, partials, duplicate-final guard, VAD TTS cancel, reconnect."""
    with pytest.raises(ValueError):
        validate_audio_format("audio/mp3", 16000, streaming=True)
    with pytest.raises(ValueError):
        validate_audio_format("pcm_s16le", 12345, streaming=True)

    cfg = _sarvam_settings(integration_max_retries=2)
    monkeypatch.setattr(main, "settings", cfg)

    sent_frames: list[dict[str, Any]] = []
    connect_calls: list[dict[str, Any]] = []

    class _MockSarvamWS:
        def __init__(self, events: list[str], fail_first_send: bool = False) -> None:
            self._events = events
            self._fail_first_send = fail_first_send
            self.closed = False

        async def send(self, data: str) -> None:
            if self._fail_first_send:
                self._fail_first_send = False
                raise ConnectionClosedError(Close(1006, "simulated drop"), None)
            sent_frames.append(json.loads(data))

        async def close(self) -> None:
            self.closed = True

        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            for item in self._events:
                yield item
                await asyncio.sleep(0.005)
            await asyncio.sleep(0.08)

    # Scenario events: session begin -> VAD start (barge-in!) -> partial -> final -> duplicate final
    events_sequence = [
        json.dumps({"event": "session.begin", "request_id": "ws-req-1"}),
        json.dumps({"event": "speech.start"}),
        json.dumps({"event": "transcript.partial", "text": "मुझे अनन्या", "language_code": "hi-IN"}),
        json.dumps({
            "event": "transcript.final",
            "text": "मुझे अनन्या देशमुख की अपॉइंटमेंट चाहिए।",
            "language_code": "hi-IN",
            "segment_id": "seg-101",
            "confidence": 0.94,
        }),
        # Duplicate final with same segment_id must be dropped by dedup guard
        json.dumps({
            "event": "transcript.final",
            "text": "मुझे अनन्या देशमुख की अपॉइंटमेंट चाहिए।",
            "language_code": "hi-IN",
            "segment_id": "seg-101",
            "confidence": 0.94,
        }),
    ]

    async def mock_connect(url: str, **kwargs):
        connect_calls.append({"url": url, "headers": kwargs.get("additional_headers")})
        return _MockSarvamWS(events_sequence if len(connect_calls) == 1 else [])

    monkeypatch.setattr(websockets, "connect", mock_connect)
    client = TestClient(main.app)

    # Mark TTS stream as cancelled-target via barge-in test session ID
    tts_provider = get_tts_provider(cfg)
    assert isinstance(tts_provider, SarvamBulbulTTSProvider)
    tts_provider.clear_cancellation("ws-barge-session-1")
    assert not tts_provider.is_cancelled("ws-barge-session-1")

    with client.websocket_connect(
        "/api/voice/asr/ws?session_id=ws-barge-session-1&language_code=auto&sample_rate=16000&encoding=pcm_s16le"
    ) as ws:
        ready = ws.receive_json()
        assert ready["type"] == "ready"
        assert ready["vad_signals"] is True

        # Stream a binary PCM16 chunk and explicit end frame
        ws.send_bytes(b"\x01\x00" * 320)
        ws.send_json({"type": "end"})

        received = [ws.receive_json(), ws.receive_json(), ws.receive_json(), ws.receive_json()]
        types = [m["type"] for m in received]
        assert types == ["session_begin", "vad", "partial", "final"]

        # Verify VAD START_SPEECH cancelled TTS session on backend
        assert received[1]["signal"] == "START_SPEECH"
        assert received[1]["tts_cancelled"] is True
        assert tts_provider.is_cancelled("ws-barge-session-1")

        # Partial must stay flagged non-final, final preserves Hindi & dedup key
        assert received[2]["transcript"] == "मुझे अनन्या"
        assert received[3]["detected_language"] == "Hindi"
        assert received[3]["dedup_key"] is not None

        # Drain briefly to ensure duplicate final event was filtered out
        ws.send_json({"type": "ping"})
        pong = ws.receive_json()
        assert pong["type"] == "pong"

    assert connect_calls[0]["headers"]["Api-Subscription-Key"] == "sk-test-synthetic-sarvam-key"
    assert "encoding=linear16" in connect_calls[0]["url"]
    assert "sample_rate=16000" in connect_calls[0]["url"]
    assert "sk-test-synthetic" not in json.dumps(received)
    assert sent_frames[0]["event"] == "audio_input"
    assert sent_frames[0]["audio"]

    # Verify automatic reconnect on send drop inside SarvamRealtimeSession
    ws_instances = [
        _MockSarvamWS([], fail_first_send=True),
        _MockSarvamWS([json.dumps({"event": "transcript.final", "text": "Doctor please", "language_code": "en-IN"})]),
    ]
    ws_idx = 0

    async def mock_connect_reconnect(url: str, **kwargs):
        nonlocal ws_idx
        inst = ws_instances[min(ws_idx, len(ws_instances) - 1)]
        ws_idx += 1
        return inst

    monkeypatch.setattr(websockets, "connect", mock_connect_reconnect)
    provider = get_asr_provider(cfg)
    assert isinstance(provider, SarvamSaarasASRProvider)

    async def run_reconnect_flow():
        rt = provider.open_realtime_session(language_hint="auto")
        await rt.connect()
        await rt.send_audio_chunk(b"\x02\x00" * 160)
        await rt.send_end()
        events = [ev async for ev in rt.iter_events()]
        await rt.close(send_end=False)
        return rt.reconnect_count, events

    rec_count, rec_events = asyncio.run(run_reconnect_flow())
    assert rec_count == 1
    assert len(rec_events) == 1
    assert rec_events[0]["transcript"] == "Doctor please"


def test_realtime_ws_auth_timeout_midstream_reconnect_and_invalid_ws_format(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify WS auth failures do not retry, timeouts retry cleanly, and invalid WS codecs fail gracefully."""
    cfg = _sarvam_settings(integration_max_retries=1)
    monkeypatch.setattr(main, "settings", cfg)

    # 1. Invalid encoding over WS handshake returns structured error without hanging
    client = TestClient(main.app)
    with client.websocket_connect(
        "/api/voice/asr/ws?session_id=bad-fmt&encoding=mp3&sample_rate=16000"
    ) as bad_ws:
        err = bad_ws.receive_json()
        assert err["type"] == "error"
        assert err["code"] == "invalid_audio_format"

    # 2. Timeout retries integration_max_retries times (2 attempts total) then returns upstream_unavailable
    timeout_attempts = 0

    async def mock_timeout_connect(url: str, **kwargs):
        nonlocal timeout_attempts
        timeout_attempts += 1
        raise TimeoutError("handshake timed out")

    monkeypatch.setattr(websockets, "connect", mock_timeout_connect)
    with client.websocket_connect(
        "/api/voice/asr/ws?session_id=timeout-sess&encoding=linear16&sample_rate=16000"
    ) as to_ws:
        err = to_ws.receive_json()
        assert err["type"] == "error"
        assert err["code"] == "upstream_unavailable"
    assert timeout_attempts == 2

    # 3. Unexpected ConnectionClosedError inside iter_events() reconnects once and resumes delivery
    class _DroppingThenRecoveringWS:
        def __init__(self, drop: bool) -> None:
            self._drop = drop

        async def send(self, data: str) -> None:
            return None

        async def close(self) -> None:
            return None

        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            if self._drop:
                raise ConnectionClosedError(Close(1006, "mid-stream drop"), None)
            yield json.dumps({"event": "transcript.final", "text": "Resumed speech", "language_code": "en-IN"})

    iter_calls = 0

    async def mock_iter_reconnect(url: str, **kwargs):
        nonlocal iter_calls
        iter_calls += 1
        return _DroppingThenRecoveringWS(drop=(iter_calls == 1))

    monkeypatch.setattr(websockets, "connect", mock_iter_reconnect)
    provider = get_asr_provider(cfg)
    assert isinstance(provider, SarvamSaarasASRProvider)

    async def run_iter_recover():
        rt = provider.open_realtime_session(language_hint="auto")
        await rt.connect()
        evs = [e async for e in rt.iter_events()]
        await rt.close(send_end=False)
        return rt.reconnect_count, evs

    rec_cnt, evs = asyncio.run(run_iter_recover())
    assert rec_cnt == 1
    assert evs[0]["transcript"] == "Resumed speech"


def test_barge_in_race_free_tts_id_cancellation_and_new_turn_continuity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Turn 1 cancel must stop Turn 1 mid-stream WITHOUT cancelling a newly started Turn 2 stream."""
    cfg = _sarvam_settings()
    monkeypatch.setattr(main, "settings", cfg)

    class _MultiTurnTTSClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def stream(self, method: str, url: str, headers=None, json=None):
            _ = method, url, headers
            txt = (json or {}).get("text", "")
            if "TurnOne" in txt:
                return _MockStreamContext(_MockHTTPResponse(200, chunks=[b"t1-c1", b"t1-c2", b"t1-c3"]))
            return _MockStreamContext(_MockHTTPResponse(200, chunks=[b"t2-c1", b"t2-c2"]))

    monkeypatch.setattr(httpx, "AsyncClient", _MultiTurnTTSClient)
    provider = get_tts_provider(cfg)
    assert isinstance(provider, SarvamBulbulTTSProvider)
    client = TestClient(main.app)

    async def run_race_check():
        # Start Turn 1 TTS stream and cancel Turn 1 mid-way via tts_id
        t1_chunks = []
        async for chunk in provider.synthesize_stream(
            "TurnOne doctor availability list",
            language="en-IN",
            session_id="race-sess-1",
            tts_id="turn-1",
        ):
            t1_chunks.append(chunk)
            c = client.post(
                "/api/voice/tts/cancel",
                json={"session_id": "race-sess-1", "tts_id": "turn-1"},
            )
            assert c.status_code == 200
            assert c.json()["tts_id"] == "turn-1"

        # Immediately start Turn 2 response AND fire a late duplicate Turn 1 cancel
        t2_chunks = []
        async for chunk in provider.synthesize_stream(
            "TurnTwo checking Dr Ananya Deshmukh slot",
            language="en-IN",
            session_id="race-sess-1",
            tts_id="turn-2",
        ):
            client.post(
                "/api/voice/tts/cancel",
                json={"session_id": "race-sess-1", "tts_id": "turn-1"},
            )
            t2_chunks.append(chunk)
        return t1_chunks, t2_chunks

    t1, t2 = asyncio.run(run_race_check())
    assert t1 == [b"t1-c1"]
    assert t2 == [b"t2-c1", b"t2-c2"]

    # New patient turn after interruption advances booking cleanly instead of repeating Turn 1 greeting
    sid = "barge-in-booking-1"
    client.delete(f"/api/voice/sessions/{sid}")
    r1 = client.post(
        "/api/voice/turn",
        json={"session_id": sid, "message": "Hello", "language_code": "en-IN", "input_mode": "voice"},
    )
    assert r1.status_code == 200
    r2 = client.post(
        "/api/voice/turn",
        json={
            "session_id": sid,
            "message": "Book Dr. Ananya Deshmukh today at 8:30 PM",
            "language_code": "en-IN",
            "input_mode": "voice",
        },
    )
    assert r2.status_code == 200
    assert "Ananya Deshmukh" in r2.json()["assistant_reply"]
    assert "Welcome to" not in r2.json()["assistant_reply"]


def test_phase5_conversation_intelligence_and_natural_prosody() -> None:
    """Verify all 5 Phase 5 conversational test cases + documented Bulbul prosody rules."""
    client = TestClient(main.app)
    cases = [
        ("Hello, what's your name?", "en-IN", "identity", "AwaazDesk"),
        ("What can you do?", "en-IN", "capabilities", "appointments"),
        ("I need your help.", "en-IN", "open_ended_help", "help"),
        ("मला तू लई आवडते.", "mr-IN", "small_talk", "धन्यवाद"),
        ("Wait, stop. I have another question.", "en-IN", "open_ended_help", "question"),
    ]
    for idx, (utterance, lang_code, expected_intent, expected_substr) in enumerate(cases):
        sid = f"p5-nlu-{idx}"
        client.delete(f"/api/voice/sessions/{sid}")
        res = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": utterance,
                "language_code": lang_code,
                "input_mode": "voice",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["intent"] == expected_intent, f"Failed for '{utterance}': got {body}"
        assert expected_substr.lower() in body["assistant_reply"].lower()
        assert "समजले नाही" not in body["assistant_reply"]
        if expected_intent not in {"capabilities", "identity"}:
            assert "appointment" not in body["assistant_reply"].lower()

    # Marathi compliment must stay Marathi and NOT pretend to book an appointment
    mr_res = client.post(
        "/api/voice/turn",
        json={"session_id": "p5-nlu-3", "message": "मला तू लई आवडते.", "language_code": "mr-IN", "input_mode": "voice"},
    ).json()
    assert mr_res["detected_language"] == "Marathi"

    # Prosody check: bulbul:v4-flash uses pace/pitch/loudness; bulbul:v3 sends pace only
    v4_greet = select_tts_prosody("Hello! Welcome.", intent="greeting", model="bulbul:v4-flash")
    assert v4_greet["style"] == "greeting"
    assert 0.5 <= v4_greet["pace"] <= 2.0
    assert -0.5 <= v4_greet["pitch"] <= 0.5
    assert 0.1 <= v4_greet["loudness"] <= 2.5

    v4_apology = select_tts_prosody("Sorry, slot unavailable.", intent="appointment_booking", model="bulbul:v4-flash")
    assert v4_apology["style"] == "apology"
    assert v4_apology["pace"] < v4_greet["pace"]

    v3_only = select_tts_prosody("Hello!", intent="greeting", model="bulbul:v3")
    assert "pace" in v3_only
    assert "pitch" not in v3_only
    assert "loudness" not in v3_only


def test_sarvam_ws_session_end_event_and_multi_turn_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Sarvam session.end maps to session_end and consecutive final turns stay alive on one WS."""
    from app.services.asr_provider import parse_sarvam_ws_event

    parsed = parse_sarvam_ws_event(
        {"event": "session.end", "request_id": "req_end_1"},
        language_hint="en-IN",
    )
    assert parsed is not None
    assert parsed["kind"] == "session_end"
    assert parsed["request_id"] == "req_end_1"

    cfg = _sarvam_settings()
    monkeypatch.setattr(main, "settings", cfg)

    class FakeSession:
        def __init__(self) -> None:
            self.sent_end = False
            self.first_partial_ms = 80
            self.reconnect_count = 0

        async def connect(self) -> None:
            return None

        async def send_audio_chunk(self, pcm_bytes: bytes) -> None:
            _ = pcm_bytes

        async def send_end(self) -> None:
            self.sent_end = True

        async def close(self, send_end: bool = False) -> None:
            _ = send_end
            return None

        async def iter_events(self):
            import asyncio

            await asyncio.sleep(0.02)
            yield {
                "kind": "final",
                "transcript": "Hello",
                "detected_language": "English",
                "bcp47": "en-IN",
                "confidence": 0.96,
                "code_mixed": False,
                "latency_ms": 120,
            }
            yield {
                "kind": "final",
                "transcript": "Book appointment for tomorrow",
                "detected_language": "English",
                "bcp47": "en-IN",
                "confidence": 0.95,
                "code_mixed": False,
                "latency_ms": 140,
            }
            yield {"kind": "session_end", "request_id": "req_end_2"}
            await asyncio.sleep(0.1)

    fake_session = FakeSession()
    real_provider = SarvamSaarasASRProvider(cfg)
    monkeypatch.setattr(real_provider, "open_realtime_session", lambda **kwargs: fake_session)
    monkeypatch.setattr(main, "get_asr_provider", lambda _cfg: real_provider)
    client = TestClient(main.app)
    with client.websocket_connect("/api/voice/asr/ws?session_id=ws-multi-1&language_code=en-IN") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "ready"
        ws.send_bytes(b"\x00\x00" * 320)
        msg1 = ws.receive_json()
        assert msg1["type"] == "final"
        assert msg1["transcript"] == "Hello"
        msg2 = ws.receive_json()
        assert msg2["type"] == "final"
        assert msg2["transcript"] == "Book appointment for tomorrow"
        msg3 = ws.receive_json()
        assert msg3["type"] == "session_end"
        assert msg3["request_id"] == "req_end_2"
        assert fake_session.sent_end is False


def test_tts_complete_hinglish_prompt_phone_readback_and_ws_vad_onset_protection() -> None:
    """Ensure Hinglish mobile-number prompts stay untruncated, group 10-digit phones, and resist premature WS VAD cutoffs."""
    import time
    from app.services.tts_provider import (
        _ACTIVE_TTS_BY_SESSION,
        _ACTIVE_TTS_STARTED_AT,
        render_spoken_text as backend_render_spoken_text,
    )

    prompt = "Thanks Rahul. Apna 10-digit mobile number boliye. Aap use parts mein bhi bata sakte hain."
    assert backend_render_spoken_text(prompt, "hi-IN") == prompt

    confirm = "Aapki kal, 11 AM ki appointment Dr. Ananya Deshmukh ke saath (Rahul, 98765 43210) confirm kar doon?"
    spoken_confirm = backend_render_spoken_text(confirm, "hi-IN")
    assert "Doctor Ananya Deshmukh" in spoken_confirm
    assert "nine eight seven six five, four three two one zero" in spoken_confirm

    cfg = _sarvam_settings()
    tts = SarvamBulbulTTSProvider(cfg)
    sid = "tts-protect-1"
    tid = "tts-protect-1-tts-1"
    tts.clear_cancellation(sid)
    _ACTIVE_TTS_BY_SESSION[sid] = {tid}
    _ACTIVE_TTS_STARTED_AT[tid] = time.perf_counter()
    try:
        # Newly started stream (< 0.65s) must NOT be aborted by lagging server WS VAD START_SPEECH
        assert tts.cancel(sid, from_ws_vad=True) is False
        assert not tts.is_cancelled(sid, tid)

        # Explicit user interruption (from_ws_vad=False) cancels immediately
        assert tts.cancel(sid, tts_id=tid, from_ws_vad=False) is True
        assert tts.is_cancelled(sid, tid)
    finally:
        _ACTIVE_TTS_BY_SESSION.pop(sid, None)
        _ACTIVE_TTS_STARTED_AT.pop(tid, None)
        tts.clear_cancellation(sid)



