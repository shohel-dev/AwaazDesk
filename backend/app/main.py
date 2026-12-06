"""FastAPI entry point for AwaazDesk backend."""

import asyncio
import base64
import binascii
from contextlib import asynccontextmanager
import json
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal, engine, ensure_schema_constraints, get_db
from app.integrations.bitsbee_client import (
    create_human_review_task,
    inspect_bitsbee_mcp_status,
    list_human_review_tasks,
    update_human_review_task_status,
)
from app.integrations.crustdata_client import discover_healthcare_businesses
from app.integrations.cyberwave_client import (
    connect_simulated_asset,
    emit_queue_token_event,
    explore_catalog_twins,
    get_cyberwave_status_and_logs,
)
from app.integrations.olostep_client import (
    get_latest_cached_knowledge,
    retrieve_clinic_knowledge,
)
from app.models import (
    Appointment,
    CallLog,
    Clinic,
    ConversationMessage,
    ConversationSession,
    Doctor,
    QueueToken,
    SmsDeliveryLog,
)
from app.schemas import (
    AppointmentCancelRequest,
    AppointmentConfirmRequest,
    AppointmentPrepareRequest,
    AppointmentRescheduleRequest,
    AppointmentStatusUpdateRequest,
    ConversationHistoryResponse,
    CrustdataDiscoverRequest,
    CyberwaveCatalogRequest,
    CyberwaveConnectRequest,
    CyberwaveTokenEventRequest,
    DatabaseHealth,
    HealthResponse,
    HumanReviewTaskCreateRequest,
    HumanReviewTaskUpdateRequest,
    IntegrationsHealth,
    LLMIntegrationStatus,
    OlostepRetrieveRequest,
    QueueTokenIssueRequest,
    QueueTokenStatusUpdateRequest,
    VoiceIntegrationStatus,
    VoiceTurnRequest,
    VoiceTurnResponse,
)
from app.seed import get_record_counts, reset_demo_data, seed_demo_data
from app.services.appointment_service import (
    AppointmentConflictError,
    AppointmentDatabaseError,
    AppointmentValidationError,
    cancel_appointment_transaction,
    confirm_booking_transaction,
    ensure_token_for_appointment,
    get_availability_overview,
    list_appointment_audit_logs,
    reschedule_appointment_transaction,
    update_queue_token_status_transaction,
    validate_and_prepare_booking,
)
from app.services.asr_provider import (
    SarvamASRAuthError,
    SarvamASRError,
    SarvamASRRateLimitError,
    SarvamASRTimeoutError,
    SarvamSaarasASRProvider,
    get_asr_provider,
    get_voice_capabilities,
    resolve_conversation_language,
    validate_audio_format,
)
from app.services.capability_registry import build_capability_registry
from app.services.deployment_mode import evaluate_deployment_mode
from app.services.exotel_agentstream import (
    get_active_exotel_call_count,
    handle_exotel_agentstream_ws,
)
from app.services.llm_provider import get_llm_provider
from app.services.sms_service import get_sms_status_summary
from app.services.telephony_provider import (
    ExotelTelephonyProvider,
    TwilioTelephonyProvider,
    get_telephony_provider,
    parse_caller_id,
    verify_webhook_signature,
)
from app.services.tts_provider import (
    SarvamBulbulTTSProvider,
    SarvamTTSAuthError,
    SarvamTTSError,
    SarvamTTSLanguageUnsupportedError,
    SarvamTTSRateLimitError,
    SarvamTTSTimeoutError,
    get_tts_provider,
)
from app.services.reception_service import (
    SPEECH_CODE_TO_LANGUAGE,
    build_clinic_greeting,
    clear_conversation_history,
    get_clinic_context,
    get_conversation_history,
    handle_voice_turn,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Create database tables, unique constraints, and seed synthetic demo data on startup."""
    ensure_schema_constraints()
    db = SessionLocal()
    try:
        seed_demo_data(db)
    finally:
        db.close()
    yield


settings = get_settings()

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Multilingual voice-first AI receptionist API for small clinics in India.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/", tags=["system"])
def root() -> dict[str, str]:
    """Root metadata pointer."""
    return {
        "service": settings.app_name,
        "version": settings.app_version,
        "health": "/api/health",
        "docs": "/docs",
    }


@app.get("/api/health", response_model=HealthResponse, tags=["system"])
def health_check(db: Session = Depends(get_db)) -> HealthResponse:
    """Report API health, SQLite database state, and demo vs. real integration status."""
    db.execute(text("SELECT 1"))
    counts = get_record_counts(db)
    clinic = db.scalar(select(Clinic).limit(1))
    clinic_name = clinic.name if clinic else "Unseeded Clinic"

    if settings.is_gemini_configured:
        llm_status = LLMIntegrationStatus(
            provider="gemini",
            mode="live",
            configured=True,
            model=settings.gemini_model,
            note="Gemini API key loaded from environment variables.",
        )
    else:
        note = (
            "Running deterministic demo fallback. Set LLM_PROVIDER=gemini and GEMINI_API_KEY in .env to enable live Gemini API."
        )
        if settings.llm_provider.lower() == "gemini" and not settings.gemini_api_key.strip():
            note = (
                "LLM_PROVIDER=gemini is set without GEMINI_API_KEY; falling back to deterministic demo mode."
            )
        llm_status = LLMIntegrationStatus(
            provider="demo",
            mode="demo",
            configured=False,
            model="deterministic-local-v1",
            note=note,
        )

    active_asr = get_asr_provider(settings)
    active_tts = get_tts_provider(settings)
    voice_mode = (
        f"{active_asr.mode}+{active_tts.mode}"
        if (active_asr.mode != "browser" or active_tts.mode != "browser")
        else "browser"
    )
    voice_note = (
        f"ASR={active_asr.provider_name}, TTS={active_tts.provider_name} (cloud audio only when Sarvam/central provider configured)."
        if voice_mode != "browser"
        else "Uses browser Web Speech API (SpeechRecognition & SpeechSynthesis) with text fallback."
    )

    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        demo_mode=settings.demo_mode or not settings.is_gemini_configured,
        clinic_name=clinic_name,
        database=DatabaseHealth(
            status="connected",
            dialect=engine.dialect.name,
            records=counts,
        ),
        integrations=IntegrationsHealth(
            llm=llm_status,
            voice=VoiceIntegrationStatus(
                mode=voice_mode,
                note=voice_note,
            ),
        ),
    )


@app.get("/api/voice/capabilities", tags=["voice"])
def read_voice_capabilities() -> dict[str, Any]:
    """Expose honest browser/local ASR & TTS provider capabilities."""
    return get_voice_capabilities(settings)


@app.get("/api/global/capabilities", tags=["global"])
def read_global_capabilities() -> dict[str, Any]:
    """Expose Mode A/B deployment profile, hardware audit, provider health, and language registry."""
    return {
        "deployment": evaluate_deployment_mode(settings),
        "providers": {
            "asr": get_asr_provider(settings).health_check(),
            "tts": get_tts_provider(settings).health_check(),
            "llm": {
                "provider": get_llm_provider(settings).provider_name,
                "mode": get_llm_provider(settings).mode,
            },
            "telephony": get_telephony_provider(settings).health_check(),
        },
        "capability_registry": build_capability_registry(settings),
    }


@app.post("/api/voice/language/detect", tags=["global"])
def detect_language_endpoint(payload: dict[str, Any]) -> dict[str, Any]:
    """Detect caller language with confidence & ambiguity protection."""
    text = str(payload.get("text", ""))
    current_lang = payload.get("current_language")
    manual_override = payload.get("manual_override")
    det, ask_pref = resolve_conversation_language(
        current_lang=str(current_lang) if current_lang else None,
        text=text,
        manual_override=str(manual_override) if manual_override else None,
    )
    return {
        "language": det.language,
        "bcp47": det.bcp47,
        "confidence": det.confidence,
        "is_ambiguous": det.is_ambiguous,
        "code_mixed": det.code_mixed,
        "ask_language_preference": ask_pref,
        "reason": det.reason,
    }


@app.post("/api/voice/asr/transcribe", tags=["voice"])
async def transcribe_voice_audio(request: Request) -> dict[str, Any]:
    """Transcribe recorded audio via backend Sarvam Saaras ASR (no API keys exposed to client)."""
    provider = get_asr_provider(settings)
    if not isinstance(provider, SarvamSaarasASRProvider):
        raise HTTPException(
            status_code=503,
            detail="Backend Sarvam Saaras ASR is not active. Set SARVAM_API_KEY and ASR_PROVIDER=sarvam, or use browser Web Speech.",
        )

    req_ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in req_ctype:
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        b64_audio = str(body.get("audio_base64") or "").strip()
        if not b64_audio:
            raise HTTPException(status_code=400, detail="audio_base64 is required.")
        if "," in b64_audio and b64_audio.startswith("data:"):
            b64_audio = b64_audio.split(",", 1)[1]
        try:
            audio_bytes = base64.b64decode(b64_audio, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(status_code=400, detail="audio_base64 is not valid base64 audio.") from exc
        filename = str(body.get("filename") or "recording.webm")
        audio_ctype = str(body.get("content_type") or "audio/webm")
        language_hint = body.get("language_code") or body.get("language_hint")
        mode = body.get("mode")
    else:
        audio_bytes = await request.body()
        if not audio_bytes:
            raise HTTPException(status_code=400, detail="Empty audio body.")
        filename = request.query_params.get("filename") or "recording.webm"
        audio_ctype = req_ctype.split(";")[0] or "audio/webm"
        language_hint = request.query_params.get("language_code") or request.query_params.get("language_hint")
        mode = request.query_params.get("mode")

    try:
        return await provider.transcribe_audio(
            audio_bytes,
            filename=filename,
            content_type=audio_ctype,
            language_hint=str(language_hint) if language_hint else None,
            mode=str(mode) if mode else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SarvamASRAuthError as exc:
        status_code = 503 if not provider.is_configured else 502
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except SarvamASRRateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except SarvamASRTimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except SarvamASRError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/voice/tts/synthesize", tags=["voice"])
async def synthesize_tts_rest(payload: dict[str, Any]) -> Response:
    """Synthesize natural speech audio via Sarvam Bulbul REST API."""
    provider = get_tts_provider(settings)
    if not isinstance(provider, SarvamBulbulTTSProvider):
        raise HTTPException(
            status_code=503,
            detail="Backend Sarvam Bulbul TTS is not active. Set SARVAM_API_KEY and TTS_PROVIDER=sarvam, or use browser speechSynthesis.",
        )

    text = str(payload.get("text") or "").strip()
    language = str(payload.get("language") or "en-IN").strip()
    voice_id = str(payload["voice_id"]) if payload.get("voice_id") else None
    session_id = str(payload["session_id"]) if payload.get("session_id") else None

    try:
        result = await provider.synthesize_rest(
            text=text,
            language=language,
            voice_id=voice_id,
            session_id=session_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SarvamTTSLanguageUnsupportedError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except SarvamTTSAuthError as exc:
        status_code = 503 if not provider.is_configured else 502
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except SarvamTTSRateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except SarvamTTSTimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except SarvamTTSError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return Response(
        content=result["audio_bytes"],
        media_type=str(result["media_type"]),
        headers={
            "Cache-Control": "no-store",
            "X-Sarvam-Language": str(result["target_language_code"]),
            "X-Sarvam-Speaker": str(result["speaker"]),
            "X-Sarvam-Model": str(result["model"]),
        },
    )


@app.post("/api/voice/tts/stream", tags=["voice"])
async def synthesize_tts_stream(payload: dict[str, Any]) -> Response:
    """Stream natural speech audio via Sarvam Bulbul streaming TTS with barge-in cancel support."""
    provider = get_tts_provider(settings)
    if not isinstance(provider, SarvamBulbulTTSProvider):
        raise HTTPException(
            status_code=503,
            detail="Backend Sarvam Bulbul TTS is not active. Set SARVAM_API_KEY and TTS_PROVIDER=sarvam.",
        )

    text = str(payload.get("text") or "").strip()
    language = str(payload.get("language") or "en-IN").strip()
    voice_id = str(payload["voice_id"]) if payload.get("voice_id") else None
    session_id = str(payload["session_id"]) if payload.get("session_id") else None
    tts_id = str(payload["tts_id"]) if payload.get("tts_id") else None
    intent = str(payload["intent"]) if payload.get("intent") else None

    if not text:
        raise HTTPException(status_code=400, detail="TTS input text cannot be empty.")

    try:
        resolved_lang = provider._resolve_target_language(language)
        stream_iter = provider.synthesize_stream(
            text=text,
            language=resolved_lang,
            voice_id=voice_id,
            session_id=session_id,
            tts_id=tts_id,
            intent=intent,
        )
        first_chunk = await stream_iter.__anext__()
    except StopAsyncIteration:
        return Response(status_code=204)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SarvamTTSLanguageUnsupportedError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except SarvamTTSAuthError as exc:
        status_code = 503 if not provider.is_configured else 502
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except SarvamTTSRateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except SarvamTTSTimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except SarvamTTSError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    async def audio_generator():
        yield first_chunk
        async for chunk in stream_iter:
            yield chunk

    return StreamingResponse(
        audio_generator(),
        media_type="audio/mpeg",
        headers={
            "Cache-Control": "no-store",
            "X-Sarvam-Language": resolved_lang,
            "X-Sarvam-Model": provider.model,
            "X-TTS-First-Chunk-Ms": str(provider.last_latency_ms or 0),
        },
    )


@app.post("/api/voice/tts/cancel", tags=["voice"])
def cancel_tts_stream(payload: dict[str, Any]) -> dict[str, Any]:
    """Cancel an active backend TTS playback stream for barge-in/interruption."""
    session_id = str(payload.get("session_id") or "").strip()
    if not session_id:
        raise HTTPException(status_code=400, detail="session_id is required.")
    tts_id = str(payload["tts_id"]) if payload.get("tts_id") else None
    provider = get_tts_provider(settings)
    was_streaming = isinstance(provider, SarvamBulbulTTSProvider) and provider.has_active_stream(session_id)
    if isinstance(provider, SarvamBulbulTTSProvider):
        cancelled = provider.cancel(session_id, tts_id=tts_id)
    else:
        cancelled = provider.cancel(session_id)
    return {"cancelled": cancelled, "was_streaming": was_streaming, "session_id": session_id, "tts_id": tts_id}


@app.websocket("/api/voice/asr/ws")
async def realtime_asr_websocket(websocket: WebSocket) -> None:
    """Persistent bidirectional WebSocket proxy to Sarvam Saaras v4 Realtime Streaming."""
    await websocket.accept()
    params = websocket.query_params
    session_id = str(params.get("session_id") or "").strip()
    language_code = str(params.get("language_code") or "auto").strip()
    mode = params.get("mode")
    encoding = str(params.get("encoding") or "pcm_s16le").strip()
    try:
        sample_rate = int(params.get("sample_rate") or 16000)
    except ValueError:
        await websocket.send_json({"type": "error", "code": "invalid_sample_rate", "detail": "sample_rate must be an integer."})
        await websocket.close(code=1008)
        return

    provider = get_asr_provider(settings)
    if not isinstance(provider, SarvamSaarasASRProvider):
        await websocket.send_json({
            "type": "error",
            "code": "unconfigured",
            "detail": "Backend Sarvam Saaras Realtime ASR is not active. Configure SARVAM_API_KEY and ASR_PROVIDER=sarvam.",
        })
        await websocket.close(code=1008)
        return

    try:
        clean_enc, clean_rate = validate_audio_format(encoding, sample_rate, streaming=True)
    except ValueError as exc:
        await websocket.send_json({"type": "error", "code": "invalid_audio_format", "detail": str(exc)})
        await websocket.close(code=1008)
        return

    realtime = provider.open_realtime_session(
        language_hint=language_code,
        mode=str(mode) if mode else None,
        encoding=clean_enc,
        sample_rate=clean_rate,
    )
    try:
        await realtime.connect()
    except SarvamASRAuthError as exc:
        await websocket.send_json({"type": "error", "code": "auth_failed", "detail": str(exc)})
        await websocket.close(code=1008)
        return
    except SarvamASRError as exc:
        await websocket.send_json({"type": "error", "code": "upstream_unavailable", "detail": str(exc)})
        await websocket.close(code=1011)
        return

    await websocket.send_json({
        "type": "ready",
        "provider": provider.provider_name,
        "model": provider.model,
        "encoding": clean_enc,
        "sample_rate": clean_rate,
        "language_code": language_code,
        "vad_signals": provider.vad_signals,
    })

    tts_provider = get_tts_provider(settings)

    async def forward_client_to_sarvam() -> None:
        while True:
            message = await websocket.receive()
            msg_type = message.get("type")
            if msg_type == "websocket.disconnect":
                break
            if message.get("bytes"):
                await realtime.send_audio_chunk(bytes(message["bytes"]))
            elif message.get("text"):
                try:
                    frame = json.loads(message["text"])
                except json.JSONDecodeError:
                    await websocket.send_json({"type": "error", "code": "invalid_json", "detail": "Expected JSON control frame."})
                    continue
                kind = str(frame.get("type") or frame.get("event") or "").lower()
                if kind in {"audio", "audio_input"}:
                    raw_b64 = str(frame.get("audio") or "").strip()
                    if raw_b64:
                        try:
                            pcm_bytes = base64.b64decode(raw_b64, validate=True)
                        except (binascii.Error, ValueError):
                            await websocket.send_json({"type": "error", "code": "invalid_audio", "detail": "Invalid base64 audio chunk."})
                            continue
                        await realtime.send_audio_chunk(pcm_bytes)
                elif kind == "end":
                    await realtime.send_end()
                elif kind == "ping":
                    await websocket.send_json({"type": "pong"})
                elif kind == "close":
                    break

    async def forward_sarvam_to_client() -> None:
        async for ev in realtime.iter_events():
            kind = ev["kind"]
            if kind == "session_begin":
                await websocket.send_json({"type": "session_begin", "request_id": ev.get("request_id")})
            elif kind == "session_end":
                await websocket.send_json({"type": "session_end", "request_id": ev.get("request_id")})
            elif kind == "vad":
                tts_cancelled = False
                if ev["signal"] == "START_SPEECH" and session_id:
                    if isinstance(tts_provider, SarvamBulbulTTSProvider):
                        tts_cancelled = tts_provider.cancel(session_id, from_ws_vad=True)
                    else:
                        tts_cancelled = tts_provider.cancel(session_id)
                await websocket.send_json({
                    "type": "vad",
                    "signal": ev["signal"],
                    "tts_cancelled": tts_cancelled,
                })
            elif kind == "partial":
                await websocket.send_json({
                    "type": "partial",
                    "transcript": ev["transcript"],
                    "detected_language": ev["detected_language"],
                    "bcp47": ev["bcp47"],
                    "confidence": ev["confidence"],
                    "code_mixed": ev["code_mixed"],
                    "latency_ms": ev.get("latency_ms"),
                })
            elif kind == "final":
                await websocket.send_json({
                    "type": "final",
                    "transcript": ev["transcript"],
                    "detected_language": ev["detected_language"],
                    "bcp47": ev["bcp47"],
                    "confidence": ev["confidence"],
                    "code_mixed": ev["code_mixed"],
                    "dedup_key": ev.get("dedup_key"),
                    "latency_ms": ev.get("latency_ms"),
                    "first_partial_ms": realtime.first_partial_ms,
                    "reconnect_count": realtime.reconnect_count,
                })
            elif kind == "error":
                await websocket.send_json({"type": "error", "code": "upstream_error", "detail": ev["message"]})

    client_task = asyncio.create_task(forward_client_to_sarvam())
    sarvam_task = asyncio.create_task(forward_sarvam_to_client())
    try:
        done, pending = await asyncio.wait(
            [client_task, sarvam_task],
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        for task in done:
            exc = task.exception()
            if exc and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                try:
                    await websocket.send_json({"type": "error", "code": "stream_error", "detail": str(exc)})
                except Exception:
                    pass
    except WebSocketDisconnect:
        pass
    finally:
        provider.last_reconnect_count = realtime.reconnect_count
        await realtime.close(send_end=False)
        try:
            await websocket.close()
        except Exception:
            pass


@app.post("/api/telephony/inbound", tags=["telephony"])
async def telephony_inbound_webhook(
    request: Request,
    x_telephony_signature: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Answer an inbound SIP/WebRTC call with HMAC webhook verification and caller-ID session context."""
    raw = await request.body()
    if not verify_webhook_signature(raw, x_telephony_signature, settings.telephony_webhook_secret):
        raise HTTPException(status_code=401, detail="Invalid telephony webhook signature.")
    payload = await request.json() if raw else {}
    call_id = str(payload.get("call_id") or f"call-{hash(raw) & 0xfffffff}")
    caller = str(payload.get("caller_number") or "anonymous")
    called = str(payload.get("called_number") or "+91-clinic-demo")
    telephony = get_telephony_provider(settings)
    result = telephony.answer_call(call_id=call_id, caller_number=caller, called_number=called)

    cid = parse_caller_id(caller)
    clinic_info = get_clinic_context(db)["clinic"]
    greeting_text = build_clinic_greeting(clinic_info["name"], "English")

    tel_session_id = str(result.get("session_id") or f"tel-{call_id}")
    session = db.get(ConversationSession, tel_session_id)
    if session is None:
        session = ConversationSession(
            session_id=tel_session_id,
            preferred_language="English",
            pending_action_json=None,
            context_json="{}",
        )
        db.add(session)
        db.flush()
    ctx = json.loads(session.context_json or "{}")
    ctx["telephony"] = {
        "channel": "telephony",
        "call_id": call_id,
        "provider": telephony.provider_name,
        "caller_id_available": cid["caller_id_available"],
        "caller_id_verified": cid["caller_id_verified"],
        "caller_id_status": cid["caller_id_status"],
        "caller_number_masked": cid["caller_number_masked"],
        "caller_number": cid["caller_number_normalized"],
    }
    ctx["has_greeted"] = True
    session.context_json = json.dumps(ctx)
    db.add(
        ConversationMessage(
            session_id=tel_session_id,
            speaker="assistant",
            language="English",
            text=greeting_text,
            intent="greeting",
        )
    )
    db.commit()

    return {**result, "greeting_message": greeting_text}


@app.post("/api/telephony/{call_id}/transfer", tags=["telephony"])
def telephony_transfer_call(
    call_id: str,
    payload: dict[str, Any],
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Transfer an active call to a human receptionist and log a human-review task."""
    telephony = get_telephony_provider(settings)
    target = str(payload.get("target_number") or "+91 90000 00100")
    reason = str(payload.get("reason") or "Caller requested human receptionist")
    create_human_review_task(
        db=db,
        settings=settings,
        session_id=f"tel-{call_id}",
        patient_name=str(payload.get("patient_name") or "Inbound Caller"),
        reason=reason,
        summary=f"Call transfer requested to {target}",
    )
    return telephony.transfer_call(call_id=call_id, target_number=target, reason=reason)


@app.post("/api/telephony/{call_id}/end", tags=["telephony"])
def telephony_end_call(call_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Terminate an active call session."""
    reason = str((payload or {}).get("reason") or "completed")
    return get_telephony_provider(settings).end_call(call_id=call_id, reason=reason)


@app.get("/api/telephony/status", tags=["telephony"])
def telephony_system_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Return honest Exotel, public WSS, SMS, Twilio fallback, and last call/SMS status (no secrets)."""
    exotel_desc = ExotelTelephonyProvider(settings).health_check()
    twilio_desc = TwilioTelephonyProvider(settings).health_check()
    sms_summary = get_sms_status_summary(db, settings)
    asr_prov = get_asr_provider(settings)
    tts_prov = get_tts_provider(settings)
    asr_ready = getattr(asr_prov, "mode", "") != "browser" and bool(getattr(asr_prov, "is_configured", False))
    tts_ready = getattr(tts_prov, "mode", "") != "browser" and bool(getattr(tts_prov, "is_configured", False))

    wss_url = settings.resolved_public_wss_url
    latest_call = db.scalar(select(CallLog).order_by(CallLog.id.desc()).limit(1))
    last_call_payload = (
        {
            "call_sid": latest_call.call_sid,
            "provider": latest_call.provider,
            "direction": latest_call.direction,
            "caller_masked": latest_call.caller_masked,
            "status": latest_call.status,
            "end_reason": latest_call.end_reason,
            "error_detail": latest_call.error_detail,
            "started_at": latest_call.started_at.isoformat() if latest_call.started_at else None,
            "ended_at": latest_call.ended_at.isoformat() if latest_call.ended_at else None,
        }
        if latest_call
        else None
    )

    recent_calls = [
        {
            "call_sid": c.call_sid,
            "caller_masked": c.caller_masked,
            "status": c.status,
            "end_reason": c.end_reason,
            "started_at": c.started_at.isoformat() if c.started_at else None,
        }
        for c in db.scalars(select(CallLog).order_by(CallLog.id.desc()).limit(5)).all()
    ]

    return {
        "demo_mode": settings.demo_mode,
        "active_provider": get_telephony_provider(settings).provider_name,
        "exotel": exotel_desc,
        "twilio": twilio_desc,
        "public_ws": {
            "configured": bool(wss_url),
            "wss_url": wss_url or None,
            "base_url": settings.public_base_url.strip() or None,
            "reachable_note": (
                f"Configured public WSS endpoint: {wss_url} (external reachability requires active tunnel + dashboard setup)."
                if wss_url
                else "Not configured. Start Cloudflare Tunnel or ngrok and set PUBLIC_BASE_URL / PUBLIC_WSS_URL."
            ),
        },
        "speech_pipeline": {
            "asr_provider": asr_prov.provider_name,
            "tts_provider": tts_prov.provider_name,
            "asr_configured": asr_ready,
            "tts_configured": tts_ready,
            "ready_for_pstn_audio": asr_ready and tts_ready,
            "note": (
                "Backend Sarvam realtime ASR + Bulbul linear16 TTS ready for Exotel PSTN audio."
                if (asr_ready and tts_ready)
                else "Set SARVAM_API_KEY, ASR_PROVIDER=sarvam, and TTS_PROVIDER=sarvam for live phone call audio."
            ),
        },
        "sms": sms_summary,
        "active_calls": get_active_exotel_call_count(),
        "last_call": last_call_payload,
        "recent_calls": recent_calls,
    }


@app.get("/api/telephony/exotel/voicebot-url", tags=["telephony"])
def exotel_dynamic_voicebot_url(request: Request) -> dict[str, str]:
    """Return dynamic WebSocket URL JSON expected by Exotel App Bazaar Voicebot Applet."""
    wss_url = settings.resolved_public_wss_url
    if wss_url:
        return {"url": wss_url, "source": "configured_env"}

    fwd_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").strip()
    fwd_proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").strip().lower()
    if fwd_host and fwd_proto == "https" and not any(h in fwd_host.lower() for h in ("127.0.0.1", "localhost")):
        rate = int(settings.exotel_stream_sample_rate)
        return {"url": f"wss://{fwd_host}/api/telephony/exotel/ws?sample-rate={rate}", "source": "forwarded_https_host"}

    raise HTTPException(
        status_code=503,
        detail="PUBLIC_BASE_URL or PUBLIC_WSS_URL is not configured yet for Exotel Voicebot streaming.",
    )


@app.websocket("/api/telephony/exotel/ws")
async def exotel_agentstream_ws(websocket: WebSocket) -> None:
    """Bidirectional Exotel AgentStream WebSocket endpoint for live phone calls."""
    await handle_exotel_agentstream_ws(
        websocket,
        db_factory=SessionLocal,
        settings=settings,
    )


@app.post("/api/telephony/exotel/status-callback", tags=["telephony"])
async def exotel_status_callback(
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Receive Exotel call lifecycle StatusCallback (form-urlencoded or JSON) and update CallLog."""
    from urllib.parse import parse_qs

    content_type = (request.headers.get("content-type") or "").lower()
    raw_body = await request.body()
    data: dict[str, Any]
    if "application/json" in content_type:
        data = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    else:
        parsed_qs = parse_qs(raw_body.decode("utf-8", errors="ignore"), keep_blank_values=True)
        data = {k: vals[0] for k, vals in parsed_qs.items() if vals}

    call_sid = str(data.get("CallSid") or data.get("call_sid") or "").strip()
    if not call_sid:
        raise HTTPException(status_code=400, detail="CallSid is required.")

    raw_status = str(data.get("Status") or data.get("CallStatus") or data.get("status") or "completed").strip().lower()
    raw_from = str(data.get("From") or data.get("CallFrom") or data.get("from") or "")
    raw_to = str(data.get("To") or data.get("CallTo") or data.get("to") or settings.exotel_exophone or "")
    err_detail = str(data.get("ErrorMessage") or data.get("DetailedStatus") or "").strip() or None
    cid = parse_caller_id(raw_from)

    existing = db.scalar(select(CallLog).where(CallLog.call_sid == call_sid))
    is_terminal = raw_status in {"completed", "failed", "busy", "no-answer", "canceled", "cancelled"}
    if existing is None:
        rec = CallLog(
            call_sid=call_sid,
            provider="exotel",
            direction="inbound",
            caller_masked=cid["caller_number_masked"],
            called_number=raw_to,
            session_id=f"tel-exotel-{call_sid}",
            status=raw_status,
            end_reason=raw_status if is_terminal else None,
            error_detail=err_detail,
        )
        db.add(rec)
    else:
        existing.status = raw_status
        if is_terminal:
            existing.end_reason = existing.end_reason or raw_status
            from app.models import utc_now

            existing.ended_at = existing.ended_at or utc_now()
        if err_detail:
            existing.error_detail = err_detail
    db.commit()
    return {"status": "recorded", "call_sid": call_sid, "call_status": raw_status}


@app.get("/api/telephony/{call_id}", tags=["telephony"])
def telephony_call_status(call_id: str) -> dict[str, Any]:
    """Retrieve isolated call session status."""
    return get_telephony_provider(settings).get_call_status(call_id=call_id)


@app.post("/api/telephony/outbound", tags=["telephony"])
def telephony_outbound_guard() -> dict[str, Any]:
    """Outbound calls are blocked unless ALLOW_OUTBOUND_CALLS=true is explicitly set."""
    if not settings.allow_outbound_calls:
        raise HTTPException(
            status_code=403,
            detail="Outbound calling is disabled by default (ALLOW_OUTBOUND_CALLS=false).",
        )
    return {"allowed": True, "telephony": get_telephony_provider(settings).health_check()}


@app.get("/api/voice/greeting", tags=["voice"])
def voice_greeting(
    language_code: str = "en-IN",
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Return dynamic clinic-configured opening greeting in the caller's selected language."""
    clinic_info = get_clinic_context(db)["clinic"]
    lang = SPEECH_CODE_TO_LANGUAGE.get(language_code, "English")
    return {
        "clinic_name": clinic_info["name"],
        "language": lang,
        "greeting_text": build_clinic_greeting(clinic_info["name"], lang),
    }


@app.post("/api/voice/turn", response_model=VoiceTurnResponse, tags=["voice"])
def voice_turn(
    payload: VoiceTurnRequest,
    db: Session = Depends(get_db),
) -> VoiceTurnResponse:
    """Process one multilingual patient voice/text turn via structured intent + validated DB handlers."""
    provider = get_llm_provider(settings)
    return handle_voice_turn(db, payload, provider, settings=settings)


@app.get(
    "/api/voice/sessions/{session_id}",
    response_model=ConversationHistoryResponse,
    tags=["voice"],
)
def read_voice_session(
    session_id: str,
    db: Session = Depends(get_db),
) -> ConversationHistoryResponse:
    """Fetch persisted conversation transcript and pending confirmation state."""
    return get_conversation_history(db, session_id)


@app.delete("/api/voice/sessions/{session_id}", tags=["voice"])
def reset_voice_session(
    session_id: str,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Clear conversation transcript and pending confirmation state for a session."""
    clear_conversation_history(db, session_id)
    return {"status": "cleared", "session_id": session_id}


# --- Clinic, Appointments & Queue Dashboard Endpoints ---


@app.get("/api/clinic/info", tags=["clinic"])
def read_clinic_info(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Return verified clinic profile, doctors, and latest cached Olostep source knowledge."""
    context = get_clinic_context(db)
    cached_knowledge = get_latest_cached_knowledge(db)
    return {
        **context,
        "olostep_configured": settings.is_olostep_configured,
        "source_knowledge": cached_knowledge,
    }


@app.get("/api/appointments", tags=["appointments"])
def list_appointments(db: Session = Depends(get_db)) -> dict[str, Any]:
    """List appointments ordered by date and ID."""
    rows = db.scalars(
        select(Appointment).order_by(Appointment.appointment_date.desc(), Appointment.id.desc())
    ).all()
    return {
        "appointments": [
            {
                "id": a.id,
                "patient_name": a.patient.full_name,
                "patient_phone": a.patient.phone,
                "doctor_id": a.doctor_id,
                "doctor_name": a.doctor.name,
                "appointment_date": a.appointment_date,
                "time_slot": a.time_slot,
                "status": a.status,
                "reason": a.reason,
                "confirmed_by_patient": a.confirmed_by_patient,
                "token_number": a.queue_token.token_number if a.queue_token else None,
            }
            for a in rows
        ]
    }


@app.get("/api/appointments/availability", tags=["appointments"])
def read_appointment_availability(
    date: str | None = None,
    doctor_id: int | None = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Return available doctors, upcoming dates, and live SQLite time slots."""
    try:
        return get_availability_overview(db, target_date=date, doctor_id=doctor_id)
    except AppointmentValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/appointments/prepare", tags=["appointments"])
def prepare_appointment(
    payload: AppointmentPrepareRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Validate slot and patient info and produce appointment read-back before confirmation."""
    try:
        return validate_and_prepare_booking(
            db,
            doctor_id=payload.doctor_id,
            appointment_date=payload.appointment_date,
            time_slot=payload.time_slot,
            patient_name=payload.patient_name,
            patient_phone=payload.patient_phone,
            visit_type=payload.visit_type,
            actor="desk_ui",
        )
    except AppointmentValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except AppointmentConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/appointments/confirm", tags=["appointments"])
def confirm_appointment(
    payload: AppointmentConfirmRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Commit appointment + queue token transactionally after explicit patient confirmation."""
    try:
        return confirm_booking_transaction(
            db,
            settings,
            doctor_id=payload.doctor_id,
            appointment_date=payload.appointment_date,
            time_slot=payload.time_slot,
            patient_name=payload.patient_name,
            patient_phone=payload.patient_phone,
            visit_type=payload.visit_type,
            confirmed_by_patient=payload.confirmed_by_patient,
            idempotency_key=payload.idempotency_key,
            actor="desk_ui",
        )
    except AppointmentValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except AppointmentConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except AppointmentDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/appointments/{appointment_id}/reschedule", tags=["appointments"])
def reschedule_appointment(
    appointment_id: int,
    payload: AppointmentRescheduleRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Reschedule an appointment atomically after availability validation & confirmation."""
    try:
        return reschedule_appointment_transaction(
            db,
            appointment_id=appointment_id,
            new_date=payload.new_date,
            new_time_slot=payload.new_time_slot,
            confirmed_by_patient=payload.confirmed_by_patient,
            actor="desk_ui",
        )
    except AppointmentValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except AppointmentConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except AppointmentDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/appointments/{appointment_id}/cancel", tags=["appointments"])
def cancel_appointment(
    appointment_id: int,
    payload: AppointmentCancelRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Cancel an appointment atomically after explicit confirmation."""
    try:
        return cancel_appointment_transaction(
            db,
            appointment_id=appointment_id,
            confirmed_by_patient=payload.confirmed_by_patient,
            reason=payload.reason,
            actor="desk_ui",
        )
    except AppointmentValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except AppointmentDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/appointments/audit", tags=["appointments"])
def read_appointment_audit(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Return immutable appointment audit history."""
    return {"logs": list_appointment_audit_logs(db)}


@app.patch("/api/appointments/{appointment_id}", tags=["appointments"])
def update_appointment_status(
    appointment_id: int,
    payload: AppointmentStatusUpdateRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Update an appointment status safely from the clinic desk."""
    appt = db.get(Appointment, appointment_id)
    if not appt:
        raise HTTPException(status_code=404, detail="Appointment not found")
    if appt.status in ("cancelled", "completed") and payload.status == "confirmed":
        raise HTTPException(
            status_code=400,
            detail=f"{appt.status.title()} appointments cannot be reverted to confirmed.",
        )

    appt.status = payload.status
    if payload.status == "confirmed":
        appt.confirmed_by_patient = True
    elif payload.status == "cancelled" and appt.queue_token and appt.queue_token.status == "waiting":
        appt.queue_token.status = "skipped"
    elif payload.status == "completed" and appt.queue_token and appt.queue_token.status in ("waiting", "in_consultation"):
        appt.queue_token.status = "completed"

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Cannot update status due to a scheduling conflict.",
        ) from exc

    token_number = appt.queue_token.token_number if appt.queue_token else None
    if payload.status == "confirmed":
        tok = ensure_token_for_appointment(db, settings, appt.id)
        token_number = tok["token_number"]
    return {"id": appt.id, "status": appt.status, "token_number": token_number}


@app.post("/api/queue/tokens/issue", tags=["queue"])
def issue_queue_token(
    payload: QueueTokenIssueRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Idempotently issue or return the single queue token for a confirmed appointment."""
    try:
        return ensure_token_for_appointment(db, settings, payload.appointment_id)
    except AppointmentValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except AppointmentConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except AppointmentDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/queue/tokens", tags=["queue"])
def list_queue_tokens(db: Session = Depends(get_db)) -> dict[str, Any]:
    """List queue tokens alongside actual Cyberwave twin status."""
    tokens = db.scalars(select(QueueToken).order_by(QueueToken.id.desc())).all()
    doctors_by_id = {d.id: d.name for d in db.scalars(select(Doctor)).all()}
    return {
        "tokens": [
            {
                "id": t.id,
                "token_number": t.token_number,
                "token_date": t.token_date,
                "status": t.status,
                "doctor_name": doctors_by_id.get(t.doctor_id, "Doctor"),
                "appointment_id": t.appointment_id,
                "issued_at": t.issued_at.isoformat(),
            }
            for t in tokens
        ],
        "cyberwave": get_cyberwave_status_and_logs(db, settings),
    }


@app.patch("/api/queue/tokens/{token_id}", tags=["queue"])
def update_queue_token_status(
    token_id: int,
    payload: QueueTokenStatusUpdateRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Update queue token status in-place (preserving token ID) and emit Cyberwave event."""
    try:
        return update_queue_token_status_transaction(db, settings, token_id, payload.status)
    except AppointmentValidationError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# --- Sponsor Integrations ---


@app.post("/api/integrations/olostep/retrieve", tags=["integrations-olostep"])
def olostep_retrieve(
    payload: OlostepRetrieveRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Search/scrape clinic website information via Olostep with SQLite caching."""
    return retrieve_clinic_knowledge(
        db=db,
        settings=settings,
        query=payload.query,
        url=payload.url,
        force_refresh=payload.force_refresh,
    )


@app.post("/api/integrations/crustdata/discover", tags=["integrations-crustdata"])
def crustdata_discover(
    payload: CrustdataDiscoverRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Discover healthcare businesses via Crustdata (isolated from patient records)."""
    return discover_healthcare_businesses(
        db=db,
        settings=settings,
        query=payload.query,
        domain=payload.domain,
        limit=payload.limit,
    )


@app.get("/api/integrations/cyberwave/status", tags=["integrations-cyberwave"])
def cyberwave_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Return actual Cyberwave SDK configuration status and twin event logs."""
    return get_cyberwave_status_and_logs(db, settings)


@app.post("/api/integrations/cyberwave/catalog", tags=["integrations-cyberwave"])
def cyberwave_catalog(
    payload: CyberwaveCatalogRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Explore Cyberwave catalog twins via the official Cyberwave SDK."""
    return explore_catalog_twins(
        db=db,
        settings=settings,
        query=payload.query,
        limit=payload.limit,
    )


@app.post("/api/integrations/cyberwave/connect", tags=["integrations-cyberwave"])
def cyberwave_connect(
    payload: CyberwaveConnectRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Connect or create a simulated Cyberwave physical asset twin."""
    return connect_simulated_asset(
        db=db,
        settings=settings,
        asset_key=payload.asset_key,
        twin_id=payload.twin_id,
    )


@app.post("/api/integrations/cyberwave/token-event", tags=["integrations-cyberwave"])
def cyberwave_token_event(
    payload: CyberwaveTokenEventRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Emit a queue-token telemetry event to Cyberwave and record actual result."""
    return emit_queue_token_event(
        db=db,
        settings=settings,
        token_number=payload.token_number,
        token_status=payload.token_status,
        doctor_name=payload.doctor_name,
        appointment_id=payload.appointment_id,
    )


@app.get("/api/integrations/bitsbee/status", tags=["integrations-bitsbee"])
def bitsbee_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Return honest Bitsbee Ops MCP investigation status and local human-review tasks."""
    return {
        "mcp": inspect_bitsbee_mcp_status(settings),
        "tasks": list_human_review_tasks(db),
    }


@app.post("/api/integrations/human-review/tasks", tags=["integrations-bitsbee"])
def create_review_task(
    payload: HumanReviewTaskCreateRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Create a human-review task in the local queue and check Bitsbee Ops MCP."""
    return create_human_review_task(
        db=db,
        settings=settings,
        session_id=payload.session_id,
        patient_name=payload.patient_name,
        reason=payload.reason,
        summary=payload.summary,
    )


@app.patch("/api/integrations/human-review/tasks/{task_id}", tags=["integrations-bitsbee"])
def update_review_task(
    task_id: int,
    payload: HumanReviewTaskUpdateRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Approve or resolve a human-review task."""
    updated = update_human_review_task_status(db, task_id, payload.status)
    if not updated:
        raise HTTPException(status_code=404, detail="Human review task not found")
    return updated


@app.post("/api/demo/reset", tags=["demo"])
def reset_demo_endpoint(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Reset transactional demo data and restore clean synthetic clinic defaults."""
    counts = reset_demo_data(db)
    return {"status": "reset", "counts": counts}
