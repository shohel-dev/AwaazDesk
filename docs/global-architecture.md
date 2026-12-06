# AwaazDesk Global — Deployment Architecture, Provider Research & Cost Comparison

## 1. Reference Hardware Audit (Development Laptop)

Observed on the target Windows workstation:
- **CPU:** `Intel(R) Core(TM) i5-7300U CPU @ 2.60GHz` (2 physical cores, 4 logical threads)
- **GPU:** `Intel(R) HD Graphics 620` (integrated, no dedicated CUDA VRAM)
- **RAM:** `7.84 GB` total (`0.66 GB` free during active desktop session)
- **Disk (`D:`):** `145.14 GB` free

**Implication:** Low-end 8 GB dual-core CPU laptops **cannot** run `Qwen3-ASR-1.7B`, `Faster-Whisper Large-v3`, or `Maya 2 Native` (2.5B) locally in real time. Therefore AwaazDesk Global separates **Mode A (Central/Cloud Inference — Primary)** from **Mode B (Local/Private Inference — Optional & Hardware-Gated)**.

---

## 2. Deployment Modes

### Mode A: Cloud / Central Inference (Primary)
- **Client PC / Clinic Desk:** Runs only the lightweight React + TypeScript dashboard and thin FastAPI gateway.
- **Central Inference Tier:** Hosts or connects to streaming ASR, LLM, and streaming TTS once across concurrent sessions.
- **Central Server Requirements (Self-Hosted GPU Node for Open Models):**
  - 1x NVIDIA GPU with >= 16 GB VRAM (e.g., L4 / A10G / RTX 4080) for concurrent `Faster-Whisper Large-v3` (3–5 GB VRAM) + `Maya 2 Native` (2.5B, ~6–8 GB VRAM) or `Qwen3-ASR-1.7B` (~5 GB VRAM), plus 16–32 GB system RAM and 4+ vCPUs.
  - Or **Managed APIs** (Sarvam + Gemini + LiveKit Cloud) requiring only a 1–2 vCPU, 1–2 GB RAM FastAPI/LiveKit worker ($5–$12/month VPS).
- **Network Requirements:** >= 100 kbps bidirectional stable bandwidth per active WebRTC/SIP audio stream (`Opus` / `G.711` 8–16 kHz), < 150 ms RTT to Mumbai/regional PoP.
- **Concurrent Call Limits:**
  - Single L4 GPU central node: ~8–15 concurrent calls (with shared loaded models + VAD turn batching).
  - Managed API + LiveKit Cloud Ship: scales up to 50+ concurrent calls subject to provider rate limits.
- **Privacy:** Audio is only transmitted to configured central endpoints when Mode A providers are explicitly enabled via `.env`; raw audio is not persisted by default.

### Mode B: Local / Private Inference (Optional)
- **Hardware Profiler (`deployment_mode.py`):** Inspects CPU cores, total/free RAM, and GPU presence before permitting model selection.
- **Resource Budget Gate:** Refuses to recommend or download models exceeding `LOCAL_MAX_RAM_BUDGET_GB`.
- **On 8 GB Dual-Core CPU Laptops:** Only lightweight CPU options (`Piper` TTS ~150–300 MB RAM, or `Faster-Whisper tiny/base INT8` ~1 GB RAM with non-real-time latency tradeoffs) or browser Web Speech fallback are permitted; large multilingual neural models are blocked.

---

## 3. ASR Provider Evaluation

| Provider | License / Type | Languages | Code-Mixed & Indian Accents | Streaming | Hardware / VRAM | Indicative Cost |
|---|---|---|---|---|---|---|
| **Sarvam Saaras (v4)** | Hosted API | 23 (22 Indian + EN) | Strong (native `codemix` & `translit` modes) | WebSocket real-time | None (cloud) | ~₹0.49/min pay-as-you-go |
| **Faster-Whisper** | MIT (Open Source) | 99+ | Good EN/major global; uneven on regional Indian | Via chunking/VAD | 1 GB (`tiny`) to 3–5 GB VRAM (`large-v3` INT8/FP16) | Self-hosted compute only |
| **WhisperLiveKit** | MIT (Open Source) | 99+ (Whisper/FunASR) | Depends on underlying Whisper model | Native WebSocket streaming | 2.5–10 GB VRAM depending on backend | Self-hosted compute only |
| **Qwen3-ASR (0.6B / 1.7B)** | Apache 2.0 (Open Source) | 52 languages & dialects | Strong multilingual + noisy speech | Yes | ~2 GB VRAM (`0.6B`) / ~5 GB VRAM (`1.7B`) | Self-hosted compute only |
| **OpenAI Whisper (Base/PyTorch)** | MIT (Open Source) | 99+ | Slower than CTranslate2 (`Faster-Whisper`) | Batch-oriented | Higher VRAM than Faster-Whisper | Self-hosted compute only |

**Recommendation:** Use **Sarvam Saaras** for Indian & code-mixed clinics in Mode A, paired with **Faster-Whisper / Qwen3-ASR** on central GPU for international languages (French, Spanish, German, Arabic, etc.).

---

## 4. TTS Provider Evaluation

| Provider | License / Type | Languages | Naturalness & Code-Mix | Streaming | Hardware / VRAM | Indicative Cost |
|---|---|---|---|---|---|---|
| **Sarvam Bulbul v4 Flash** | Hosted API | 11 (10 Indian + EN) | Very natural Indian prosody + Hinglish/code-mix | HTTP & WebSocket streaming | None (cloud) | ~₹2.00 per 1,000 chars |
| **Maya 2 Native** | Apache 2.0 (Open Weights) | 12 (11 Indian + EN) | Top-tier Indic naturalness & code-switching | ~80 ms streaming frames | Central GPU (~6–8 GB VRAM, 2.5B params) | Self-hosted GPU compute |
| **Piper TTS** | MIT (Open Source) | Selected ONNX voices (HI available; verify MR) | Moderate CPU neural | Fast sentence/chunk | ~150–300 MB RAM on CPU | Free |
| **Microsoft Edge Neural (Browser)** | Browser-hosted | EN-IN, HI-IN, MR-IN + global | Near-natural | Browser `speechSynthesis` | Client browser + internet | Free inside Edge |

**Recommendation:** Use **Sarvam Bulbul v4 Flash** (managed) or **Maya 2 Native** (central GPU) for Indian languages + **Piper** / **Browser SpeechSynthesis** as zero-cost fallbacks.

---

## 5. Telephony Evaluation & Costs

- **LiveKit Agents + SIP Trunking:**
  - **LiveKit Cloud:** Build (`$0/mo`, 1,000 agent min), Ship (`$50/mo`, 5,000 min then `$0.01/min`), Scale (`$500/mo`, 50,000 min then `$0.01/min`). Supports Mumbai region for low India latency.
  - **SIP Trunk / PSTN Carrier (separate cost):** Indian DID/SIP (`Exotel`, `Plivo`) or global (`Twilio`, `Telnyx`) incurs number rental + per-minute PSTN charges.
  - **Local Dev Mode:** When `LIVEKIT_URL` / `SIP_TRUNK_ID` are unset, AwaazDesk activates `LocalWebRTCSIPSimulatorProvider` for isolated session & handoff testing without claiming live PSTN connectivity.

---

## 6. Phase 4A + 4B: Sarvam Saaras Realtime WS ASR & Bulbul TTS Integration

### Active Endpoints Wired in Backend
- **Realtime Streaming ASR (`SarvamSaarasASRProvider` + `SarvamRealtimeSession`):** Connects server-side via `websockets` to `wss://api.sarvam.ai/speech-to-text-realtime/ws` (`model="saaras:v4"`, `stream_type="fast"`, `language_code="auto"` or BCP-47, `input_audio_codec="pcm_s16le"`, `sample_rate=16000`, `vad_signals=true`, `high_vad_sensitivity=true`, header `Api-Subscription-Key`). Frontend captures microphone audio via `AudioContext` -> linear downsampled 16 kHz `pcm_s16le` chunks streamed continuously over backend proxy `WS /api/voice/asr/ws` (with automatic reconnect tracking, duplicate-final filtering, and REST `/speech-to-text` fallback).
- **REST Fallback ASR:** `POST https://api.sarvam.ai/speech-to-text` (`model="saaras:v4"`, `mode="codemix"` / `"transcribe"`, header `api-subscription-key`, max 30s clip per request) via `POST /api/voice/asr/transcribe`.
- **TTS (`SarvamBulbulTTSProvider`):**
  - REST `POST https://api.sarvam.ai/text-to-speech` (`model="bulbul:v4-flash"`, `speech_sample_rate=22050`, `enable_preprocessing=True`, strict 11 supported Indian + English codes, max 2,500 chars).
  - HTTP Stream `POST https://api.sarvam.ai/text-to-speech/stream` (`output_audio_codec="mp3"`, chunked response, max 3,500 chars, cancellable per `session_id` via `POST /api/voice/tts/cancel`).
- **Backend Proxy Security:** `SARVAM_API_KEY` stays strictly server-side in backend `Settings` and is never returned to browser clients. Frontend captures mic audio via `MediaRecorder` and fetches synthesized audio from `/api/voice/asr/transcribe` and `/api/voice/tts/stream` only when Sarvam is active in `/api/global/capabilities`.

### Official Sarvam Pricing & Sample Call Cost Estimate (as documented on `docs.sarvam.ai`)
- **Saaras Speech-to-Text (`saaras:v4`):** ₹30.00 per audio hour (~₹0.50/min standard pay-as-you-go; up to ₹45/hr with diarization).
- **Bulbul v4 Flash (`bulbul:v4-flash`):** ~₹2.00 per 1,000 characters (~₹2.85–₹3.00 per 1,000 characters for `bulbul:v3`).
- **Estimated Speech Cost for a 10-Minute Clinic Call** *(synthetic estimate assuming ~5 min caller speech + ~5 min AI speech ≈ 4,000 TTS characters; excludes Gemini LLM & LiveKit/SIP PSTN charges)*:
  - Caller ASR (~5 min audio): ~₹2.50
  - Receptionist Bulbul v4 Flash TTS (~4,000 chars): ~₹8.00
  - **Combined Sarvam ASR + TTS total:** **~₹10.50 per 10-minute call** (~₹1.05/min).

### Data Transmitted & Retention / Privacy Controls
- **Data sent when enabled:** Microphone/call audio uploaded by backend to `POST /speech-to-text`, and normalized clinic response text (`Dr.` -> `Doctor`/`डॉक्टर`) sent to `POST /text-to-speech[/stream]`. When `SARVAM_API_KEY` is unset, AwaazDesk sends zero audio/text to Sarvam and uses Browser Web Speech locally.
- **Retention & Training Policy (`docs.sarvam.ai`):** Sarvam workspaces default to indefinite retention unless configured otherwise, and expose **Data Policy / Data Retention** settings supporting **0-day Zero Data Retention (ZDR)** up to **24 months**. Under Sarvam's EULA, customer inputs/outputs are not used to train foundational models without explicit opt-in consent. Clinic deployments handling patient health conversations should enable **0-day ZDR** in Sarvam workspace settings before production launch.

---

## 7. Phase 5: Full-Duplex Hands-Free Voice Architecture

- **WebRTC Audio Processing & AEC (`fullDuplexController.ts`):** Browser `getUserMedia` explicitly requests `{ channelCount: 1, sampleRate: 16000, echoCancellation: true, noiseSuppression: true, autoGainControl: true }` and reads `MediaStreamTrack.getSettings()` honestly (`echoCancellation`, `noiseSuppression`, `autoGainControl`) for UI display.
- **Zero-Loopback Monitor & Adaptive VAD (`VadInterruptionEngine`):** `AudioContext` `ScriptProcessorNode` routes mic capture through a zero-gain sink (`gain.value = 0`) into `ctx.destination` so mic audio never loops out speakers. During `assistant_speaking`, `VadInterruptionEngine` enforces a 140 ms speaker-onset guard, double-talk RMS multiplier (`2.2x` elevated threshold), speech zero-crossing band check (`0.015–0.50`), and `200 ms` sustained speech duration requirement so speaker echo and brief clicks do not trigger false barge-in.
- **Turn-Scoped Interruption & Privacy Controls (`FullDuplexStateMachine`):** Models explicit states (`idle`, `listening`, `user_speaking`, `processing`, `assistant_speaking`, `interruption_detected`, `recovering`, `error`), blocks stale turn TTS playback, isolates `tts_id` cancellations so Turn 1 aborts never kill Turn 2, and strictly releases all hardware `MediaStreamTrack`s on `Pause Listening`, `End Conversation`, or `New Chat`.
- **Natural Delivery (`select_tts_prosody`):** Uses only documented Sarvam Bulbul controls (`pace`, `pitch`, `loudness`, `enable_preprocessing=True` on `bulbul:v4-flash`; `pace` only on `bulbul:v3`) calibrated by context (`greeting`, `question`, `apology`, `emergency`, `explanation`) with medical/Indian clinic normalization (`Dr.`, `OPD`, `ENT`, `ECG`, `MBBS`, `₹`).
