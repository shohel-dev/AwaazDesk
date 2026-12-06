<div align="center">

<a href="https://github.com/shohel-dev/AwaazDesk">
  <img src="docs/assets/awaazdesk-banner.svg" alt="AwaazDesk — Your Clinic's Voice-First AI Receptionist" width="100%" />
</a>

<br />

<h1>AwaazDesk</h1>

<p><strong>Your Clinic's Voice-First AI Receptionist.</strong></p>

<p>
  AwaazDesk lets patients speak naturally in <strong>Hindi, Hinglish, Marathi, or English</strong> to check clinic timings,
  explore live doctor availability, confirm appointments safely, and receive sequential OPD queue tokens —
  all backed by validated SQLite transactions rather than rigid forms.
</p>

<p>
  <a href="https://github.com/shohel-dev/AwaazDesk"><img src="https://img.shields.io/badge/Status-Active%20MVP-14532D?style=for-the-badge" alt="Status: Active MVP" /></a>
  <a href="#-how-it-works"><img src="https://img.shields.io/badge/Voice--First-AI%20Receptionist-E0533C?style=for-the-badge" alt="Voice-First AI Receptionist" /></a>
  <a href="#-key-features"><img src="https://img.shields.io/badge/Languages-HI%20%7C%20Hinglish%20%7C%20MR%20%7C%20EN-166534?style=for-the-badge" alt="Languages: Hindi, Hinglish, Marathi, English" /></a>
</p>

<p>
  <img src="https://img.shields.io/badge/Python-3.10%2B-14532D?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/React-19-0F172A?style=flat-square&logo=react&logoColor=61DAFB" alt="React 19" />
  <img src="https://img.shields.io/badge/TypeScript-5.7-1D4ED8?style=flat-square&logo=typescript&logoColor=white" alt="TypeScript" />
  <img src="https://img.shields.io/badge/Vite-6-475569?style=flat-square&logo=vite&logoColor=white" alt="Vite 6" />
  <img src="https://img.shields.io/badge/SQLite-SQLAlchemy-0F766E?style=flat-square&logo=sqlite&logoColor=white" alt="SQLite & SQLAlchemy" />
  <a href="https://github.com/shohel-dev/AwaazDesk/stargazers"><img src="https://img.shields.io/github/stars/shohel-dev/AwaazDesk?style=flat-square&color=14532D" alt="GitHub Stars" /></a>
  <a href="https://github.com/shohel-dev/AwaazDesk/network/members"><img src="https://img.shields.io/github/forks/shohel-dev/AwaazDesk?style=flat-square&color=166534" alt="GitHub Forks" /></a>
  <a href="https://github.com/shohel-dev/AwaazDesk/issues"><img src="https://img.shields.io/github/issues/shohel-dev/AwaazDesk?style=flat-square&color=E0533C" alt="GitHub Issues" /></a>
</p>

<p>
  <a href="#️-overview">Overview</a> •
  <a href="#️-product-preview">Product Preview</a> •
  <a href="#️-architecture">Architecture</a> •
  <a href="#-getting-started">Getting Started</a> •
  <a href="#-testing">Testing</a> •
  <a href="#-api-reference">API Reference</a>
</p>

</div>

---

## 📋 Table of Contents

- [🎙️ Overview](#️-overview)
- [💡 Why AwaazDesk?](#-why-awaazdesk)
- [✨ Key Features](#-key-features)
- [🖥️ Product Preview](#️-product-preview)
- [🧠 How It Works](#-how-it-works)
- [🏗️ Architecture](#️-architecture)
- [⚙️ Tech Stack](#️-tech-stack)
- [🚀 Getting Started](#-getting-started)
- [⚙️ Configuration](#️-configuration)
- [💬 Usage](#-usage)
- [🧪 Testing](#-testing)
- [📡 API Reference](#-api-reference)
- [🔐 Privacy & Security](#-privacy--security)
- [🙏 Acknowledgements](#-acknowledgements)

---

## 🎙️ Overview

Most clinic booking interfaces assume patients can read English menus and fill out multi-field web forms cleanly. In practice, callers at neighborhood clinics prefer to speak naturally in their own language, often switching mid-sentence between Hindi, regional phrasing, and English medical terms.

**AwaazDesk** bridges conversational voice AI and deterministic clinic operations:

- **Voice is the primary interface:** Captures speech cleanly, understands mixed-language phrasing, clarifies missing details naturally, and speaks replies aloud.
- **Database safety is strictly enforced:** AI models extract structured intents and entities only — they never write SQL or commit appointments without explicit patient confirmation and SQLite uniqueness validation.

---

## 💡 Why AwaazDesk?

| Traditional Clinic Portals & Front Desk | AwaazDesk Approach |
|---|---|
| English-only web forms, dropdowns, and rigid date pickers | Natural conversation in **Hindi, Hinglish, Marathi, and English** |
| Patients struggle to type full names or 10-digit numbers on small screens | Stateful multi-turn capture accepts spoken digits across pauses |
| Repeated walk-in/phone interruptions for clinic hours, fees, and token numbers | Instant spoken answers grounded directly in clinic SQLite records |
| Unvalidated chatbots risk double-booking or fabricating unavailable slots | Mandatory read-back confirmation gate + SQLite partial unique indexes |

---

## ✨ Key Features

| Capability | Implementation Details | Code Module |
|---|---|---|
| **Multilingual Voice Interaction** | Supports **Hindi (`hi-IN`), Hinglish, Marathi (`mr-IN`), and English (`en-IN`)** with consistent language locking across turns. | [`reception_service.py`](backend/app/services/reception_service.py), [`voiceSupport.ts`](frontend/src/utils/voiceSupport.ts) |
| **Streaming Speech-to-Text** | Streams `16 kHz` `PCM16` audio over WebSocket to **Sarvam Saaras (`saaras:v4`)** (`codemix` / `transcribe`), with browser `SpeechRecognition` fallback. | [`asr_provider.py`](backend/app/services/asr_provider.py), [`useVoiceEngine.ts`](frontend/src/hooks/useVoiceEngine.ts) |
| **AI Intent & Entity Understanding** | **Google Gemini (`gemini-2.5-flash`)** paired with deterministic clinic validators parses dates, times, fuzzy doctor names, and confirmations cleanly. | [`llm_provider.py`](backend/app/services/llm_provider.py) |
| **Natural Text-to-Speech** | Streams spoken replies via **Sarvam Bulbul (`bulbul:v4-flash`)** (`/api/voice/tts/stream`) or browser `speechSynthesis` fallback, pronouncing times, `AWZ` refs, and tokens clearly. | [`tts_provider.py`](backend/app/services/tts_provider.py) |
| **Appointment Scheduling & Slot Checks** | Validates doctor working days (`Mon–Sat` / `Tue, Thu, Sat, Sun`) and live SQLite availability; suggests nearest open slots when full or off-day. | [`appointment_service.py`](backend/app/services/appointment_service.py) |
| **Explicit Booking Confirmation** | Builds a spoken & visual read-back (`PendingConfirmation`) and commits to SQLite only after explicit patient confirmation with idempotency protection. | [`reception_service.py`](backend/app/services/reception_service.py), [`VoiceReceptionist.tsx`](frontend/src/components/VoiceReceptionist.tsx) |
| **OPD Queue Tokens & Audit Log** | Issues unique daily tokens (`A-101+`), booking references (`AWZ-xxxx`), returning-patient lookup, and immutable `AppointmentAuditLog` entries. | [`models.py`](backend/app/models.py), [`QueueTokensPanel.tsx`](frontend/src/components/QueueTokensPanel.tsx) |
| **Medical Safety Boundaries** | Refuses diagnosis, dosage, or medicine requests; immediately escalates emergency symptoms to **108 / 112** and logs a `HumanReviewTask`. | [`llm_provider.py`](backend/app/services/llm_provider.py), [`reception_service.py`](backend/app/services/reception_service.py) |
| **Echo Gating & Barge-In** | Suppresses speaker feedback with `VadInterruptionEngine`, gates mic frames during active TTS, prevents duplicate finals, and exposes **Stop Speaking**. | [`fullDuplexController.ts`](frontend/src/utils/fullDuplexController.ts), [`audioStreaming.ts`](frontend/src/utils/audioStreaming.ts) |
| **Typed Fallback & Quick Prompts** | Full keyboard input, transcript edit rescue, and multilingual sample chips guarantee usability even without microphone access. | [`VoiceReceptionist.tsx`](frontend/src/components/VoiceReceptionist.tsx) |

> **Scope Note:** Backend webhook and AgentStream WebSocket adapters for Exotel telephony exist in [`exotel_agentstream.py`](backend/app/services/exotel_agentstream.py) and [`sms_service.py`](backend/app/services/sms_service.py), with `DEMO_MODE=true` and `SMS_PROVIDER=disabled` by default. Live PSTN carrier calls and live SMS delivery have not been verified end-to-end and are not required for the browser voice interface.

---

## 🖥️ Product Preview

### End-to-End Booking Flow (Live Browser Capture)

<div align="center">
  <img src="docs/assets/awaazdesk-booking-demo.gif" alt="AwaazDesk Hinglish Appointment Booking Flow Demo" width="92%" />
  <br />
  <em>Live Hinglish booking walkthrough in the running browser app: language selection → multi-turn slot &amp; contact capture → read-back confirmation gate → SQLite persistence &amp; OPD Token slip.</em>
</div>

<br />

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/voice-receptionist-home.png" alt="Voice Receptionist Home Screen" />
      <br />
      <strong>Voice Receptionist Console</strong><br />
      <sub>Language selector, live Listening / Processing / Speaking stage pills, Start Voice Conversation button, and Sarvam ASR/TTS indicators.</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/conversation-transcript-confirmed.png" alt="Confirmed Booking Transcript and OPD Slip" />
      <br />
      <strong>Verified Booking Transcript &amp; OPD Slip</strong><br />
      <sub>Read-back confirmation followed by persisted booking reference (<code>AWZ-0005</code>), <code>Token A-101</code>, and live Sarvam Bulbul speech playback.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/appointments-booking.png" alt="Appointments & Live Slot Availability" />
      <br />
      <strong>Appointments &amp; Live Slot Management</strong><br />
      <sub>Doctor schedules, working-day checks, confirmed appointments table, reschedule/cancel actions, and synthetic data guard.</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/queue-tokens-board.png" alt="OPD Queue & Tokens Callboard" />
      <br />
      <strong>OPD Queue &amp; Tokens Callboard</strong><br />
      <sub>Live callboard (<code>Now Serving</code>, <code>Call Next</code>, <code>Complete</code>), queue status list, and front-desk escalation tasks.</sub>
    </td>
  </tr>
</table>

<details>
<summary><strong>Additional View: Clinic Information &amp; Active Doctors Roster</strong></summary>
<br />
<div align="center">
  <img src="docs/assets/clinic-information.png" alt="Clinic Information and Doctors Roster" width="88%" />
  <br />
  <sub>Displays clinic hours, fee structure, active doctors with per-doctor schedules, and cached clinic knowledge state.</sub>
</div>
</details>

---

## 🧠 How It Works

Every patient turn passes through a six-stage pipeline designed so spoken audio feels natural while clinic state transitions remain predictable:

1. **Microphone Capture (`useVoiceEngine.ts`):** Acquires `16 kHz` mono audio with browser echo cancellation and noise suppression; pauses PCM upload while TTS audio plays unless `VadInterruptionEngine` confirms genuine user speech.
2. **Speech Recognition (`WS /api/voice/asr/ws`):** Streams PCM16 frames to Sarvam Saaras (`saaras:v4`), suppresses duplicate finals (`FinalTranscriptDeduplicator`), and falls back cleanly to browser Web Speech if Sarvam is unconfigured.
3. **Structured AI Understanding (`LLMProvider`):** Gemini (`gemini-2.5-flash`) + clinic guardrails output strict `StructuredIntentResult` JSON across 16 canonical intents (`appointment_booking`, `doctor_availability`, `appointment_lookup`, `queue_status`, `clinic_info`, `emergency`, etc.).
4. **Validated Workflow (`reception_service.py`):** Resolves missing fields across turns, rejects ASR noise (such as `"Take ."`), accumulates partial mobile digits, checks SQLite slots, and gates mutations behind `PendingConfirmation`.
5. **Atomic SQLite Persistence (`appointment_service.py`):** Commits `Appointment`, sequential daily `QueueToken`, and `AppointmentAuditLog` atomically once confirmed.
6. **Spoken Audio Response (`POST /api/voice/tts/stream`):** Normalizes numbers, times, references (`AWZ-0005`), and tokens (`A-101`) for natural speech and streams audio via Sarvam Bulbul v4 Flash (with `Stop Speaking` barge-in cancellation).

<details>
<summary><strong>Sample Multi-Turn Hinglish Conversation (Transcript)</strong></summary>

```text
Patient    : "Mujhe Tuesday ko 11:30 AM par Dr. Ananya se appointment chahiye."
AwaazDesk  : "Tuesday, 8 December ko 11:30 AM ka slot available hai. Aapka naam bata dijiye."
Patient    : "Mera naam Rahul Verma hai."
AwaazDesk  : "Thanks Rahul Verma. Apna 10-digit mobile number boliye. Aap use parts mein bhi bata sakte hain."
Patient    : "9822223333"
AwaazDesk  : "Aapki Tuesday, 8 December, 11:30 AM ki appointment Dr. Ananya Deshmukh ke saath (Rahul Verma, 98222 23333) confirm kar doon?"
Patient    : "Haan confirm kar do."
AwaazDesk  : "Done, aapki appointment confirm ho gayi hai! Rahul Verma ka appointment Dr. Ananya Deshmukh ke saath 2026-12-08 ko 11:30 AM par book ho gaya hai. Aapka token A-102 hai."
```

</details>

---

## 🏗️ Architecture

```mermaid
flowchart LR
    Patient["Patient (Voice / Text)"] --> UI["React Voice Interface<br/>(useVoiceEngine + VAD)"]
    UI -->|"16 kHz PCM16 WS / REST"| ASR["Speech Recognition<br/>(Sarvam Saaras / Web Speech Fallback)"]
    ASR -->|"Normalized Transcript"| NLU["AI Understanding<br/>(Gemini 2.5 Flash + Guardrails)"]
    NLU -->|"Structured Intent + Entities"| Workflow["Validated Booking Workflow<br/>(reception_service + appointment_service)"]
    Workflow -->|"Confirmed Atomic Tx"| DB[("SQLite Database<br/>(Unique Slot & Token Indexes)")]
    Workflow -->|"Normalized Reply"| TTS["Spoken Response<br/>(Sarvam Bulbul / SpeechSynthesis)"]
    TTS -->|"Streaming Audio"| Patient
```

<details>
<summary><strong>Repository Folder Structure</strong></summary>

```text
AwaazDesk/
├── backend/
│   ├── app/
│   │   ├── main.py                     # FastAPI REST & WebSocket entry point
│   │   ├── config.py                   # Pydantic environment settings
│   │   ├── database.py                 # SQLite setup & unique partial indexes
│   │   ├── models.py                   # ORM models (Clinic, Doctor, Appointment, QueueToken, ...)
│   │   ├── schemas.py                  # Request/response & StructuredIntentResult contracts
│   │   ├── seed.py                     # Synthetic clinic, doctor, patient & queue seed data
│   │   ├── integrations/               # Optional Olostep, Crustdata, Cyberwave & Bitsbee clients
│   │   └── services/
│   │       ├── asr_provider.py         # Sarvam Saaras WS/REST & Browser ASR providers
│   │       ├── tts_provider.py         # Sarvam Bulbul streaming TTS & Browser fallback
│   │       ├── llm_provider.py         # Gemini NLU + deterministic clinic entity guardrails
│   │       ├── reception_service.py    # Multi-turn dialog state, phone capture & confirmation
│   │       ├── appointment_service.py  # Atomic booking, reschedule, cancel & audit logging
│   │       ├── patient_validation.py   # Strict name & multi-part phone validation
│   │       ├── telephony_provider.py   # Optional telephony abstraction
│   │       ├── exotel_agentstream.py   # Optional Exotel AgentStream WebSocket adapter
│   │       └── sms_service.py          # Optional SMS dispatcher (disabled in demo mode)
│   ├── tests/                          # 108 backend pytest tests
│   ├── pyproject.toml
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── App.tsx                     # Application shell & view routing
│   │   ├── components/                 # VoiceReceptionist, AppointmentsPanel, QueueTokensPanel, ClinicInfoPanel
│   │   ├── hooks/useVoiceEngine.ts     # Audio capture, Sarvam WS/TTS & fallback loop
│   │   ├── services/api.ts             # Backend REST & audio streaming client
│   │   ├── types/                      # Shared TypeScript contracts
│   │   └── utils/                      # VAD, PCM16 resampler, deduplicator & unit tests
│   └── package.json
├── docs/                               # Architecture, API reference, walkthrough & visual assets
├── .env.example                        # Safe configuration template (no secrets)
├── .gitignore
└── README.md
```

</details>

---

## ⚙️ Tech Stack

| Category | Stack |
|---|---|
| **Frontend** | React 19, TypeScript 5.7, Vite 6, Tailwind CSS v4, Lucide Icons, Web Audio API, Web Speech API |
| **Backend** | Python 3.10+, FastAPI, Uvicorn, SQLAlchemy 2.0, Pydantic v2, `httpx`, `websockets` |
| **Speech & LLM** | Sarvam Saaras ASR (`saaras:v4`), Google Gemini (`gemini-2.5-flash`), Sarvam Bulbul TTS (`bulbul:v4-flash`) |
| **Database** | SQLite (with `ix_unique_active_doctor_slot`, `ix_unique_daily_queue_token`, `ix_unique_token_per_appointment`) |
| **Verification** | `pytest`, Node built-in test runner (`node --experimental-strip-types --test`), `tsc -b && vite build` |

---

## 🚀 Getting Started

### Prerequisites

- **Python 3.10+**
- **Node.js 20+** and **npm**
- **Google Chrome** or **Microsoft Edge** (recommended for Web Audio / microphone APIs)

### 1. Clone the Repository

```powershell
git clone https://github.com/shohel-dev/AwaazDesk.git
cd AwaazDesk
```

### 2. Configure Environment

```powershell
Copy-Item .env.example .env
```

Leave API keys empty to run in zero-cost **Demo Mode** (uses deterministic local NLU + browser Web Speech), or configure Gemini and Sarvam keys in `.env` (never commit `.env`).

### 3. Backend Setup & Startup (Windows PowerShell)

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

> **macOS / Linux:** Activate with `source .venv/bin/activate` before running `pip install` and `uvicorn`.

Verify backend health at `http://127.0.0.1:8000/api/health` and OpenAPI docs at `http://127.0.0.1:8000/docs`.

### 4. Frontend Setup & Startup (New Terminal)

```powershell
cd frontend
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```

Open `http://127.0.0.1:5173` in Chrome or Edge.

---

## ⚙️ Configuration

See [`.env.example`](.env.example) for the complete list of supported environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `DEMO_MODE` | `true` | Keeps demo clinic guards active and blocks billable outbound SMS |
| `LLM_PROVIDER` | `demo` | Set to `gemini` to enable Google Gemini NLU |
| `GEMINI_API_KEY` | *(empty)* | Server-side Gemini API key (keep secret in `.env`) |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Gemini model used for structured intent & entity extraction |
| `ASR_PROVIDER` | `browser` | Set to `sarvam` for Sarvam Saaras ASR streaming + REST |
| `TTS_PROVIDER` | `browser` | Set to `sarvam` for Sarvam Bulbul streaming TTS |
| `SARVAM_API_KEY` | *(empty)* | Server-side Sarvam AI subscription key |
| `SMS_PROVIDER` | `exotel` | Set to `disabled` during local browser demos |
| `VITE_API_BASE_URL` | `http://127.0.0.1:8000` | Backend base URL used by the React frontend |

---

## 💬 Usage

1. Confirm the header shows **Desk Ready** (and **Live Gemini** if configured, or **Demo Mode** otherwise).
2. Choose **हिन्दी · Hindi**, **Hinglish**, **मराठी · Marathi**, or **English**.
3. Click **Start Voice Conversation** (or tap the round microphone button) and grant microphone permission.
4. Speak naturally — for example: *"Mujhe kal 11:30 AM par Dr. Ananya se appointment chahiye"*.
5. Watch the **Listening → Processing → Speaking** stage indicators, respond to prompts for your name and 10-digit synthetic mobile number, and confirm on the read-back prompt.
6. Verify the **OPD Slip Verified** card (`AWZ-xxxx` and `Token A-1xx`), then browse **Appointments** and **Queue & Tokens** to inspect persisted SQLite records. Click **Reset Demo** at any time to restore clean synthetic clinic data.

<details>
<summary><strong>Troubleshooting Common Errors</strong></summary>

- **Microphone permission denied (`not-allowed`):** Allow microphone access in browser site settings for `http://127.0.0.1:5173`, click **Retry Microphone**, or use the typed input bar and quick sample chips.
- **No Indian TTS voice in Chrome fallback mode:** When `TTS_PROVIDER=browser`, install Windows Speech language packs (`Settings → Time & language → Speech → Add voices`) or open the app in **Microsoft Edge** for built-in neural voices — or configure `SARVAM_API_KEY` with `TTS_PROVIDER=sarvam`.
- **Port `8000` or `5173` already in use:** Stop existing `uvicorn`/`vite` processes or start on custom ports and update `CORS_ORIGINS` and `VITE_API_BASE_URL` in `.env`.
- **PowerShell script execution policy blocks `Activate.ps1`:** Run `.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000` directly without activating the script.

</details>

---

## 🧪 Testing

Run the full automated verification suites from the repository root:

```powershell
# Backend suite (uses an isolated temporary SQLite database)
cd backend
.\.venv\Scripts\python.exe -m pytest -q

# Frontend utility tests + TypeScript typecheck + production Vite bundle
cd ..\frontend
npm test
npm run build
```

**Latest Verified Automated & E2E Scope:**
- **Backend (`pytest -q`):** `108` tests covering appointment validation, double-booking conflict protection, queue token uniqueness, safety guardrails, multi-part phone capture, Hinglish/Hindi/Marathi state machines, Sarvam mocked streaming/WS, and Exotel/SMS adapter guards.
- **Frontend (`npm test` & `npm run build`):** `25` unit tests covering PCM16 resampling, transcript deduplication, VAD echo gating, barge-in classification, and Marathi/Hindi/Hinglish voice selection, plus clean `tsc -b && vite build`.
- **Headless Browser Walkthrough:** The screenshots and demo GIF in [`docs/assets/`](docs/assets/) were captured against the live local React + FastAPI + Gemini + Sarvam + SQLite stack using synthetic patient data; live human microphone hardware and PSTN carrier phone calls were not part of automated test execution.

---

## 📡 API Reference

| Method & Endpoint | Description |
|---|---|
| `GET /api/health` | Service status, SQLite record counts, active LLM & voice configuration |
| `GET /api/global/capabilities` | Deployment profile and live ASR / TTS / LLM capability state |
| `GET /api/voice/greeting` | Clinic-configured opening greeting in the selected language |
| `POST /api/voice/turn` | Executes one patient turn (`intent`, `detected_language`, `pending_confirmation`, `executed_action`) |
| `WS /api/voice/asr/ws` | Bidirectional 16 kHz PCM16 WebSocket proxy to Sarvam Saaras ASR |
| `POST /api/voice/asr/transcribe` | REST audio transcription via Sarvam Saaras |
| `POST /api/voice/tts/stream` | Streaming speech synthesis via Sarvam Bulbul v4 Flash |
| `POST /api/voice/tts/cancel` | Cancels active TTS playback on barge-in |
| `GET /api/appointments/availability` | Live active doctors, working days, and unbooked SQLite slots |
| `POST /api/appointments/prepare` | Validates inputs and builds appointment read-back without DB mutation |
| `POST /api/appointments/confirm` | Commits confirmed booking + daily queue token + audit log |
| `POST /api/demo/reset` | Resets SQLite database to clean synthetic demo data |

Full endpoint schemas and integration guides are documented in [`docs/api.md`](docs/api.md) and [`docs/architecture.md`](docs/architecture.md).

---

## 🔐 Privacy & Security

- **Server-Side Credentials Only:** `.env` is excluded via `.gitignore`. Gemini, Sarvam, and optional integration keys are never sent to browser clients.
- **Synthetic Seed Data:** Default clinic profile (`Arogya Seva Polyclinic (Demo)`), doctors, and patient phone numbers (`9000000001`–`9000000005`) are synthetic.
- **Masked Telemetry:** Multi-part phone capture masks buffered digits (`phone_capture.masked_preview`) in API payloads and turn logs.
- **Medical Guardrails:** AwaazDesk handles scheduling and front-desk information only; it refuses diagnosis or medication advice and directs urgent emergencies to **108 / 112**.

---

## 🙏 Acknowledgements

Built using [FastAPI](https://fastapi.tiangolo.com/), [React](https://react.dev/), [TypeScript](https://www.typescriptlang.org/), [Vite](https://vite.dev/), [Tailwind CSS](https://tailwindcss.com/), [SQLAlchemy](https://www.sqlalchemy.org/), [Lucide Icons](https://lucide.dev/), [Google Gemini](https://ai.google.dev/), and [Sarvam AI](https://www.sarvam.ai/). See [`docs/attribution.md`](docs/attribution.md) for package attributions.

---

<div align="center">

**Let people speak. Let the service get done.**

<p>
  <a href="#️-overview">Overview</a> •
  <a href="#️-product-preview">Screenshots</a> •
  <a href="#️-architecture">Architecture</a> •
  <a href="#-getting-started">Setup</a> •
  <a href="https://github.com/shohel-dev/AwaazDesk/issues">Report an Issue</a>
</p>

<sub>Contributions, bug reports, and multilingual UX improvements are welcome via pull requests and GitHub issues.</sub>

</div>
