# AwaazDesk API Documentation

## Overview

AwaazDesk is a multilingual voice-first AI receptionist MVP designed for small clinics in India (supporting Marathi, Hindi, Hinglish, and English).

All LLM providers only extract structured intents and entities. Database reads and mutations are executed exclusively by validated backend functions after explicit patient confirmation.

---

## System Endpoints

### `GET /api/health`
Returns service health, SQLite connectivity, seeded record counts, and active LLM/voice integration modes.

---

## Voice Receptionist Endpoints

### `POST /api/voice/turn`
Processes one patient voice or typed fallback turn, maintains multi-turn session context, enforces medical safety guardrails, requires explicit confirmation before appointment mutations, triggers Cyberwave queue-token telemetry on confirmed bookings, and logs human-review tasks on `human_handoff` / `emergency`.

Supported structured intents:
- `greeting`
- `small_talk`
- `voice_check`
- `clinic_info`
- `doctor_availability`
- `appointment_booking`
- `appointment_cancel`
- `appointment_reschedule`
- `queue_status`
- `emergency`
- `human_handoff`
- `unknown`

### `GET /api/voice/sessions/{session_id}`
Returns persisted conversation transcript and any `pending_confirmation` object.

### `DELETE /api/voice/sessions/{session_id}`
Clears conversation transcript and pending confirmation state for a session.

---

## Clinic, Appointments & Queue Endpoints

### `GET /api/clinic/info`
Returns verified clinic metadata, active doctors, and latest cached Olostep source-backed knowledge (`source_url` and `retrieved_at`).

### `GET /api/appointments`
Lists appointments with patient, doctor, slot, status, and linked queue token.

### `GET /api/appointments/availability?date=YYYY-MM-DD&doctor_id=...`
Returns active doctors, upcoming 7 dates, and live available vs. booked slots queried directly from SQLite (respecting each doctor's `available_days`).

### `POST /api/appointments/prepare`
Validates doctor, date, slot, and synthetic patient inputs, then returns a structured `readback_summary` without mutating the database.

### `POST /api/appointments/confirm`
Requires `confirmed_by_patient: true`. Supports optional `idempotency_key` for replay-safe confirmation. Atomically inserts `Appointment`, generates a unique daily `QueueToken`, records an `AppointmentAuditLog` entry, and emits a Cyberwave queue-token event. Enforces SQLite partial unique indexes `ix_unique_active_doctor_slot`, `ix_unique_daily_queue_token`, and `ix_unique_token_per_appointment` (`409 Conflict` on double booking, `503` with rollback on DB errors).

### `POST /api/appointments/{appointment_id}/reschedule`
Requires `confirmed_by_patient: true`. Validates target slot availability and updates appointment/token atomically with audit logging.

### `POST /api/appointments/{appointment_id}/cancel`
Requires `confirmed_by_patient: true`. Cancels appointment, marks linked waiting queue token `skipped`, frees the slot, and records audit history.

### `GET /api/appointments/audit`
Returns immutable `AppointmentAuditLog` entries newest-first.

### `PATCH /api/appointments/{appointment_id}`
Updates appointment status (`confirmed`, `completed`, `cancelled`).

### `GET /api/queue/tokens`
Lists OPD queue tokens along with actual Cyberwave SDK configuration status and twin audit logs.

### `POST /api/queue/tokens/issue`
Idempotently ensures a single `QueueToken` exists for a confirmed `appointment_id`. Repeated calls return the existing `QueueToken` (`created: false`) without creating duplicates.

### `PATCH /api/queue/tokens/{token_id}`
Updates queue token status (`waiting`, `in_consultation`, `completed`, `skipped`) on the existing `QueueToken` row (preserving `id` and `token_number`) and emits a Cyberwave queue-token event (recording actual sync or unconfigured/error status).

---

## Sponsor Integrations (Actual Tested Endpoints)

### 1. Olostep (`POST /api/integrations/olostep/retrieve`)
- **Official API:** `POST https://api.olostep.com/v1/searches` and `POST https://api.olostep.com/v1/scrapes` (`Authorization: Bearer <OLOSTEP_API_KEY>`).
- **Behavior:** Checks SQLite `clinic_knowledge_cache` first (`OLOSTEP_CACHE_TTL_MINUTES`) to conserve credits. Stores `source_url` and `retrieved_at`, and extracts `services`, `doctors`, `opening_hours`, and `appointment_policies`. Falls back to deterministic demo clinic profile when `OLOSTEP_API_KEY` is unset.

### 2. Crustdata (`POST /api/integrations/crustdata/discover`)
- **Official API:** `POST https://api.crustdata.com/company/search` and `POST https://api.crustdata.com/company/enrich` (`Authorization: Bearer <CRUSTDATA_API_KEY>`, `x-api-version: 2025-11-01`).
- **Privacy Boundary:** Stored in `clinic_discovery_cache`, completely isolated from `patients`. Sanitizes responses to omit private/personal contact info. Falls back to synthetic demo healthcare businesses when `CRUSTDATA_API_KEY` is unset.

### 3. Cyberwave (`GET /api/integrations/cyberwave/status`, `POST /api/integrations/cyberwave/catalog`, `POST /api/integrations/cyberwave/connect`, `POST /api/integrations/cyberwave/token-event`)
- **Official SDK:** `cyberwave==0.7.6` (`Cyberwave`, `CatalogApi`, `cw.twin(...)`, `cw.publish_event(...)`).
- **Honesty Guarantee:** Never fabricates a Cyberwave success response. When `CYBERWAVE_API_KEY` is missing or the SDK raises an error, records `unconfigured` or `error` in `cyberwave_twin_logs`.

### 4. Bitsbee Ops MCP & Human-Review Workflow (`GET /api/integrations/bitsbee/status`, `POST /api/integrations/human-review/tasks`, `PATCH /api/integrations/human-review/tasks/{task_id}`)
- **Investigation Result:** No Bitsbee Ops MCP server or plugin account is installed in this environment, and `BITSBEE_MCP_URL` is unset by default.
- **Behavior:** Reports `connected: false`, `tested: true`, `status: "not_configured"` honestly unless `BITSBEE_MCP_URL` is configured and responds to a live probe. Provides a local SQLite `human_review_tasks` workflow (`pending_review` -> `approved` -> `resolved`).
