# AwaazDesk

A multilingual, voice-first AI clinic receptionist and OPD queue management system built for small neighborhood clinics in India. Patients can speak naturally (or use typed fallback) in **Hindi (`hi-IN`)**, **Hinglish**, **Marathi (`mr-IN`)**, or **English (`en-IN`)** to check clinic timings, browse doctor slot availability, book/reschedule/cancel appointments after explicit read-back confirmation, and receive sequential OPD queue tokens.

---

## 1. Problem Statement

Small clinics in India handle high volumes of routine patient queries and appointment requests every day, yet most digital booking portals assume fluent English and form-based typing:

- **Language mismatch:** Patients naturally speak regional languages or code-mixed Hinglish, while web forms and generic bots force formal English.
- **Typing and form friction:** Multi-step date pickers and dropdowns slow down elderly patients, caregivers, and mobile callers.
- **Repetitive front-desk load:** Clinic staff repeatedly answer the same questions about OPD timings, fees, doctor schedules, and current queue tokens.
- **Scheduling errors:** Manual logs and stateless chat flows risk double-booking slots, mishearing phone numbers, or saving unconfirmed appointments.

---

## 2. Product Overview

AwaazDesk replaces rigid appointment forms with a guided, voice-first clinic reception console. It separates **conversational AI intent extraction** from **validated transactional execution**:

- Speech and language models (`Sarvam Saaras` ASR, `Google Gemini`, and `Sarvam Bulbul` TTS—or zero-cost browser Web Speech + deterministic NLU fallbacks) handle natural multilingual conversation.
- All database reads, doctor schedule checks, slot availability lookups, confirmation gates, and OPD token generation run inside validated Python services backed by SQLite uniqueness constraints.

---

## 3. Main Features

- **Multilingual Voice & Text Reception:** Supports Hindi, Hinglish, Marathi, and English with spoken replies, live/final transcript display, mute/replay controls, and typed fallback.
- **Conversational Slot Gathering:** Requests missing doctor, date, time, patient name, and 10-digit Indian mobile number across multiple turns, including multi-part phone capture across pauses and rejection of invalid ASR noise.
- **Live Schedule & Slot Validation:** Matches active doctors, verifies working days (`Mon–Sat`, `Tue/Thu/Sat/Sun`), and suggests nearest open SQLite slots when a requested time is unavailable.
- **Mandatory Read-Back Confirmation Gate:** Summarizes full booking details and requires explicit patient confirmation (spoken or via button) with replay-safe `idempotency_key` handling before committing to SQLite.
- **OPD Queue Tokens & Audit Trail:** Generates unique daily sequential tokens (`A-101+`), booking references (`AWZ-xxxx`), and immutable `AppointmentAuditLog` entries, with returning-patient appointment/token lookup.
- **Clinical Safety Guardrails:** Refuses diagnosis or prescription queries, redirects clinical questions to OPD scheduling, and escalates emergency symptoms immediately to **108 / 112** with a `HumanReviewTask` record.
- **Echo-Gated Hands-Free Voice Loop:** Includes `VadInterruptionEngine`, PCM16 downsampling (`16 kHz`), duplicate final suppression, and TTS cancellation (`Stop Speaking` / barge-in).
- **Optional Telephony Module Preserved:** Includes backend webhook and WebSocket adapters for Exotel AgentStream (`/api/telephony/exotel/ws`), while running the primary interactive demo cleanly in the browser with `DEMO_MODE=true`.

---

## 4. How the Voice Conversation Works

1. **Audio Capture & VAD:** The browser captures microphone audio (`16 kHz` mono with echo cancellation, noise suppression, and auto-gain control) and gates out speaker playback echo using `VadInterruptionEngine`.
2. **Speech-to-Text (`ASRProvider`):** When configured, audio streams over `WS /api/voice/asr/ws` to **Sarvam Saaras (`saaras:v4`)** (`codemix` / `transcribe`), with automatic fallback to browser `SpeechRecognition` when cloud keys are unset.
3. **Structured NLU (`LLMProvider`):** **Gemini (`gemini-2.5-flash`)** combined with deterministic clinic guardrails extracts structured JSON (`intent`, `language`, `entities`, `confirmation_decision`, `safety_blocked`) without direct database access.
4. **Validated Workflow & Confirmation:** `reception_service.py` checks doctor availability in SQLite, clarifies incomplete dates/times/phones, and creates a `PendingConfirmation` read-back before writing any `Appointment`.
5. **Atomic Persistence:** Upon explicit confirmation, `appointment_service.py` commits the `Appointment`, `QueueToken`, and `AppointmentAuditLog` inside a single SQLite transaction.
6. **Spoken Audio Response (`TTSProvider`):** The assistant reply is normalized for natural speech (`Dr.` -> `Doctor`/`डॉक्टर`, spelled references/tokens) and streamed via **Sarvam Bulbul (`bulbul:v4-flash`)** (`/api/voice/tts/stream`), or spoken locally via browser `speechSynthesis` in fallback mode.

---

## 5. System Architecture

```mermaid
flowchart TD
    Patient["Patient / Reception UI (Browser)"] -->|16kHz PCM16 WS / Web Speech / Text| UI["React 19 + TypeScript + Vite"]
    UI -->|Streaming Audio / SpeechSynthesis| Patient
    UI -->|REST JSON + WS| API["FastAPI Backend"]

    subgraph Speech & NLU Layer
        API -->|WS /api/voice/asr/ws| ASR["Sarvam Saaras ASR (or Browser Fallback)"]
        API -->|POST /api/voice/turn| LLM["Gemini 2.5 Flash + Deterministic Guardrails"]
        API -->|POST /api/voice/tts/stream| TTS["Sarvam Bulbul TTS (or Browser Fallback)"]
    end

    subgraph Validated Reception & Safety Layer
        LLM -->|Structured Intent + Entities Only| Orch["reception_service.py & appointment_service.py"]
        Orch -->|Medical Emergency| Escalate["108 / 112 Escalation + HumanReviewTask"]
        Orch -->|Diagnosis / Rx Ask| Block["Safe Refusal + Offer OPD Booking"]
        Orch -->|Explicit Confirmation| Tx["Atomic SQLite Transaction"]
    end

    subgraph Persistence
        Tx --> DB["SQLite (SQLAlchemy ORM + Unique Partial Indexes)"]
    end
```

---

## 6. Technology Stack

| Layer | Technologies |
|---|---|
| **Frontend** | React 19, TypeScript, Vite 6, Tailwind CSS v4, Lucide Icons, Web Audio / Web Speech API |
| **Backend** | Python 3.10+, FastAPI, Uvicorn, SQLAlchemy 2.0, Pydantic v2, `httpx`, `websockets` |
| **AI & Speech** | Google Gemini API (`gemini-2.5-flash`), Sarvam Saaras ASR (`saaras:v4`), Sarvam Bulbul TTS (`bulbul:v4-flash`) + offline/browser fallbacks |
| **Database** | SQLite with SQLAlchemy partial unique indexes (`ix_unique_active_doctor_slot`, `ix_unique_daily_queue_token`) |
| **Testing** | `pytest` (backend), Node built-in test runner `node --test` (frontend), `tsc -b && vite build` |

---

## 7. Project Folder Structure

```text
.
├── backend/
│   ├── app/
│   │   ├── main.py                     # FastAPI routes & WebSocket endpoints
│   │   ├── config.py                   # Pydantic Settings (.env loading)
│   │   ├── database.py                 # SQLite engine & unique index constraints
│   │   ├── models.py                   # SQLAlchemy ORM models
│   │   ├── schemas.py                  # Request/response & intent contracts
│   │   ├── seed.py                     # Synthetic clinic, doctor, patient & token seed
│   │   ├── integrations/               # Optional Olostep, Crustdata, Cyberwave, Bitsbee clients
│   │   └── services/
│   │       ├── asr_provider.py         # Sarvam Saaras WS/REST & Browser ASR abstractions
│   │       ├── tts_provider.py         # Sarvam Bulbul streaming TTS & Browser fallback
│   │       ├── llm_provider.py         # Gemini + deterministic NLU & entity validators
│   │       ├── reception_service.py    # Multi-turn conversation state & confirmation gate
│   │       ├── appointment_service.py  # Atomic booking, reschedule, cancel & audit logs
│   │       ├── patient_validation.py   # Strict name & multi-part Indian phone parsing
│   │       ├── telephony_provider.py   # Exotel/Twilio/local call abstraction
│   │       ├── exotel_agentstream.py   # Exotel bidirectional AgentStream WS adapter
│   │       └── sms_service.py          # Confirmation SMS adapter (guarded by DEMO_MODE)
│   ├── tests/                          # Backend pytest test suite (108 tests)
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── App.tsx                     # App shell & section navigation
│   │   ├── components/
│   │   │   ├── VoiceReceptionist.tsx   # Main voice console, transcript & OPD slip UI
│   │   │   ├── AppointmentsPanel.tsx   # Live availability, booking & audit table
│   │   │   ├── QueueTokensPanel.tsx    # OPD queue callboard & escalation tasks
│   │   │   ├── ClinicInfoPanel.tsx     # Clinic details, doctors & cached knowledge
│   │   │   └── ClinicDiscoveryPanel.tsx
│   │   ├── hooks/useVoiceEngine.ts     # Sarvam WS/TTS + Web Speech + VAD loop
│   │   ├── services/api.ts             # Typed backend REST/streaming client
│   │   └── utils/                      # Full-duplex controller, PCM16 resampler & tests
│   └── package.json
├── docs/                               # Architecture, API, walkthrough & integration docs
├── .env.example                        # Safe configuration template (no secrets)
├── .gitignore
└── README.md
```

---

## 8. Installation & Setup

### Prerequisites
- **Python** 3.10+
- **Node.js** 20+ and **npm**

### 1. Clone and Configure Environment

```bash
git clone https://github.com/shohel-dev/AwaazDesk.git
cd AwaazDesk
cp .env.example .env
```

Leave API keys blank in `.env` to run in **Demo Mode** (deterministic NLU + browser Web Speech API). To enable live cloud NLU and Sarvam streaming speech:

```env
DEMO_MODE=true
LLM_PROVIDER=gemini
GEMINI_API_KEY=your_gemini_api_key
GEMINI_MODEL=gemini-2.5-flash

ASR_PROVIDER=sarvam
TTS_PROVIDER=sarvam
SARVAM_API_KEY=your_sarvam_api_key
SMS_PROVIDER=disabled
```

> Never commit `.env` or any real API keys. Set `DEMO_MODE=true` and `SMS_PROVIDER=disabled` during local demos to prevent accidental SMS dispatch.

### 2. Backend Startup (FastAPI + SQLite)

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1      # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- Health endpoint: `http://127.0.0.1:8000/api/health`
- Interactive OpenAPI docs: `http://127.0.0.1:8000/docs`

### 3. Frontend Startup (React + Vite)

```powershell
cd frontend
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```

Open `http://127.0.0.1:5173` in **Google Chrome** or **Microsoft Edge** for microphone capture and audio playback.

---

## 9. Testing Instructions

```powershell
# Backend tests (isolated temporary SQLite DB)
cd backend
.\.venv\Scripts\python.exe -m pytest -q

# Frontend utility unit tests + TypeScript typecheck & production build
cd ..\frontend
npm test
npm run build
```

---

## 10. API Overview

| Method & Path | Purpose |
|---|---|
| `GET /api/health` | Service health, SQLite record counts, active LLM and voice provider status |
| `GET /api/global/capabilities` | Deployment profile, hardware check, and ASR/TTS/LLM readiness |
| `GET /api/voice/greeting` | Clinic-configured opening greeting in selected language |
| `POST /api/voice/turn` | Process one voice/text turn (`intent`, `detected_language`, `pending_confirmation`, `executed_action`) |
| `WS /api/voice/asr/ws` | Bidirectional 16 kHz PCM16 streaming proxy to Sarvam Saaras ASR |
| `POST /api/voice/asr/transcribe` | REST audio transcription fallback via Sarvam Saaras |
| `POST /api/voice/tts/stream` | Streaming speech audio via Sarvam Bulbul v4 Flash with barge-in cancellation |
| `POST /api/voice/tts/cancel` | Cancel active TTS synthesis for a session/utterance |
| `GET /api/appointments/availability` | Query active doctors, working days, and open SQLite slots |
| `POST /api/appointments/prepare` | Validate details and return read-back summary without DB write |
| `POST /api/appointments/confirm` | Commit confirmed booking + unique daily queue token + audit log |
| `POST /api/demo/reset` | Reset local SQLite state back to clean synthetic demo clinic records |

See [docs/api.md](docs/api.md) and [docs/architecture.md](docs/architecture.md) for detailed schemas and flows.

---

## 11. Product Visuals & Example Conversation

Static screenshots are not bundled in this repository; launch the frontend locally at `http://127.0.0.1:5173` to interact with the live **Voice Receptionist**, **Appointments**, and **Queue & Tokens** views.

**Example Hinglish Appointment Booking Flow:**

1. **Patient:** *"Mujhe Tuesday ko 11:30 AM par Dr. Ananya se appointment chahiye."*
2. **AwaazDesk:** *"Tuesday, 8 December ko 11:30 AM ka slot available hai. Aapka naam bata dijiye."*
3. **Patient:** *"Mera naam Rahul Verma hai."*
4. **AwaazDesk:** *"Thanks Rahul Verma. Apna 10-digit mobile number boliye. Aap use parts mein bhi bata sakte hain."*
5. **Patient:** *"9822223333"*
6. **AwaazDesk:** *"Aapki Tuesday, 8 December, 11:30 AM ki appointment Dr. Ananya Deshmukh ke saath (Rahul Verma, 98222 23333) confirm kar doon?"*
7. **Patient:** *"Haan confirm kar do."*
8. **AwaazDesk:** *"Done, aapki appointment confirm ho gayi hai! Rahul Verma ka appointment Dr. Ananya Deshmukh ke saath 2026-12-08 ko 11:30 AM par book ho gaya hai. Aapka token A-102 hai."*

---

## 12. Privacy & Security Considerations

- **No Secrets in Client or VCS:** `.env` and `*.db` files are excluded via `.gitignore`; Gemini, Sarvam, and optional integration keys remain strictly server-side in FastAPI.
- **Synthetic Demo Data:** All seeded clinic records (`Arogya Seva Polyclinic (Demo)`), doctors, patients, and sample mobile numbers (`9000000001`–`9000000005`) are synthetic.
- **Partial Phone Masking:** Multi-part phone capture masks buffered digits in API telemetry (`phone_capture.masked_preview`) and logs.
- **Strict Medical Boundaries:** AwaazDesk does not diagnose conditions, recommend medicines, or store unnecessary clinical histories; emergency phrases immediately trigger **108 / 112** guidance.

---

## 13. Acknowledgements

Built with [FastAPI](https://fastapi.tiangolo.com/), [React](https://react.dev/), [Tailwind CSS](https://tailwindcss.com/), [SQLAlchemy](https://www.sqlalchemy.org/), [Lucide Icons](https://lucide.dev/), [Google Gemini](https://ai.google.dev/), and [Sarvam AI](https://www.sarvam.ai/). See [docs/attribution.md](docs/attribution.md) for package licenses.
