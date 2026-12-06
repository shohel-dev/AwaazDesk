# AwaazDesk Architecture

AwaazDesk is a multilingual voice-first AI receptionist MVP built for small neighborhood clinics in India, supporting Marathi (`mr-IN`), Hindi (`hi-IN`), Hinglish, and English (`en-IN`).

## System Architecture Diagram

```mermaid
flowchart TD
    Patient["Patient or Desk Staff (Browser)"] -->|Mic: Web Speech API / Typed Fallback| UI["React + Vite + TypeScript UI"]
    UI -->|SpeechSynthesis| Patient
    UI -->|REST JSON| API["FastAPI Backend"]

    subgraph Voice & NLU Layer
        API --> Provider["LLMProvider Abstraction"]
        Provider -->|GEMINI_API_KEY set| Gemini["Gemini REST API"]
        Provider -->|No key / Error fallback| DemoNLU["Deterministic Multilingual NLU"]
    end

    subgraph Validated Safety & Action Layer
        Provider -->|Structured Intent + Entities Only| Orchestrator["Reception & Appointment Service"]
        Orchestrator -->|Emergency Keywords| Emergency["108/112 Escalation + Human Review Task"]
        Orchestrator -->|Diagnosis / Rx Query| Guardrail["Refusal + Offer OPD Booking"]
        Orchestrator -->|Explicit Confirmation Required| Tx["Atomic SQLite Transaction"]
    end

    subgraph SQLite Persistence
        Tx --> Appts["appointments (Unique Active Slot Index)"]
        Tx --> Tokens["queue_tokens (Unique Daily Token Index)"]
        Tx --> Audit["appointment_audit_logs"]
        API --> Cache["clinic_knowledge_cache & clinic_discovery_cache"]
        API --> Review["human_review_tasks & cyberwave_twin_logs"]
    end

    subgraph Sponsor Integrations
        API --> Olostep["Olostep API (/v1/searches, /v1/scrapes)"]
        API --> Crustdata["Crustdata API (/company/search, /company/enrich)"]
        Tx --> Cyberwave["Cyberwave Python SDK (cyberwave==0.7.6)"]
        API --> Bitsbee["Bitsbee Ops MCP Probe (Optional)"]
    end
```

## Key Architectural Principles

1. **LLM Never Executes Mutations:** Any LLM provider (`GeminiLLMProvider` or `DeterministicDemoLLMProvider`) only returns `StructuredIntentResult` JSON across canonical intents (`greeting`, `small_talk`, `identity`, `capabilities`, `open_ended_help`, `voice_check`, `clinic_info`, `doctor_availability`, `appointment_booking`, `appointment_cancel`, `appointment_reschedule`, `queue_status`, `emergency`, `human_handoff`, `unknown`). All database reads and writes pass exclusively through `appointment_service.py` and `reception_service.py`.
2. **Multilingual Voice Architecture & Honest Browser Fallbacks:**
   - **Speech Recognition (STT):** Browser Web Speech API does not natively support true bilingual code-switched Hinglish. AwaazDesk uses valid BCP-47 locales (`hi-IN`, `mr-IN`, `en-IN`), defaults Hinglish mic capture to `hi-IN` (with an `en-IN` toggle) plus mixed Devanagari/Latin normalization (`normalizeRecognizedSpeech` + `normalize_hinglish_utterance`), and exposes an editable transcript rescue + retry controls. An opt-in `ASRProvider` interface ([asr_provider.py](file:///d:/imntership%20gitproject/hackthon/backend/app/services/asr_provider.py)) supports self-hosted local Whisper (`ASR_PROVIDER=local_whisper`, `LOCAL_WHISPER_URL`) without silently uploading audio to third-party cloud services.
   - **Text-to-Speech (TTS):** Subscribes to `speechSynthesis.voiceschanged`, reports exact installed browser voices, strips awkward symbols/currency (`prepareSpeechChunks`), plays sentences sequentially with interruption support, selects `hi-IN`/`en-IN` appropriately for Hinglish, refuses to fake Marathi/Hindi output using an English voice, and surfaces Windows Speech Language Pack / Edge voice setup instructions when `mr-IN`/`hi-IN` is missing.
3. **Database-Enforced Double-Booking & Token Idempotency:** SQLite enforces `ix_unique_active_doctor_slot`, `ix_unique_daily_queue_token (clinic_id, token_date, token_number)`, `ix_unique_token_per_appointment`, and `idempotency_key` replay protection. `ensure_schema_constraints()` safely deduplicates any legacy duplicate `queue_tokens` with audit logging before index creation. Conflicts return HTTP `409`; unexpected DB failures roll back cleanly and return HTTP `503`.
4. **Strict Data Isolation:** Crustdata clinic discovery (`clinic_discovery_cache`) is completely isolated from `patients` and strips private/personal contact fields.
5. **Honest Integration Telemetry:** Missing API keys or failed external calls never return fake success responses. Cyberwave logs `unconfigured` or `error` in `cyberwave_twin_logs`, and Bitsbee Ops reports `not_configured` unless `BITSBEE_MCP_URL` passes a live probe.
