# AwaazDesk Demo Walkthrough & Pitch Deck Content

## 3-Minute Live Demo Script (Runs 100% Free in Demo Mode)

### Step 1 — Multilingual Voice & Typed Reception (`#reception`)
1. Open `http://127.0.0.1:5173`. Note the **Demo Mode (No API Key)** status in the header—zero paid credentials required.
2. Select **हिन्दी · Hindi (`hi-IN`)** or **मराठी · Marathi (`mr-IN`)** and click the orange microphone (in Chrome/Edge with mic permission) OR use the typed fallback / quick sample chips:
   - Click **Clinic Hours (EN)** or ask: *"What are the clinic timings and consultation fee?"* -> Shows verified address, hours, fee, and Olostep source-backed attribution.
   - Click **Doctors (MR)** (`"क्लिनिकमध्ये कोणते डॉक्टर उपलब्ध आहेत?"`) -> Replies in Marathi with verified clinic doctors and reads aloud via browser `SpeechSynthesis` (use **Stop Speaking** to demonstrate speech interruption).

### Step 2 — Multi-Turn Booking with Read-Back & Explicit Confirmation
1. Send in Hinglish/Hindi: `"Mujhe 2026-12-07 11:30 AM par Dr. Ananya ke saath appointment book karni hai, mera naam Kiran hai phone 9876543210"`
2. Show that **no appointment is created yet**—AwaazDesk reads back the details and presents the **Please confirm before saving your appointment** gate.
3. Say `"Haan confirm kar do"` or click **Confirm Appointment** -> Creates the appointment, issues a unique sequential **OPD Token** (e.g., `A-105`), logs an immutable `booked_and_confirmed` audit entry, and records the actual Cyberwave telemetry status (`unconfigured` when no Cyberwave token is set).

### Step 3 — Clinical Safety & Emergency Escalation
1. Send: `"My father has severe chest pain and cannot breathe"`
2. AwaazDesk immediately halts routine scheduling, displays the **Medical Emergency — Call 108 or 112 Immediately** alert, and logs an urgent task in **Queue & Tokens → Front-Desk Human Review**.

### Step 4 — Appointments, Double-Booking Prevention & Audit Trail (`#appointments`)
1. Open **Appointments**: browse live doctor working days and SQLite open slots, prepare & read back a booking, test **Reschedule** and **Cancel** with confirmation, and inspect the **Appointment Audit History** below.

### Step 5 — Queue Callboard & Sponsor Integrations (`#queue`, `#clinic`, `#discovery`)
1. In **Queue & Tokens**, advance a waiting token (`Call Next` → `Complete`) and show the honest Cyberwave audit log and Human-Review queue.
2. In **Clinic Information**, show Olostep's `Cache Hit` timestamp & source URL.
3. In **Clinic Discovery**, show Crustdata's B2B clinic search isolated from patient records with private contacts omitted.

---

## Pitch Deck Slide Outline

1. **Slide 1 — Title:** **AwaazDesk**: Multilingual Voice-First AI Receptionist for Small Clinics in India.
2. **Slide 2 — The Problem:** Overworked small-clinic receptionists juggle walk-ins, phone calls, and multilingual patients (Marathi, Hindi, Hinglish, English), leading to missed calls, double-booked slots, and chaotic waiting queues.
3. **Slide 3 — The Solution:** Browser-native multilingual voice + typed fallback receptionist that answers verified clinic questions, checks real SQLite availability, reads back details, requires explicit confirmation, and issues OPD queue tokens.
4. **Slide 4 — Safety-First Architecture:** LLM extracts *only* structured intents; validated Python transactions + SQLite partial unique indexes enforce zero double-booking, zero diagnosis/prescriptions, and instant `108/112` emergency escalation.
5. **Slide 5 — Sponsor Ecosystem & Honesty:** Modular connectors for **Olostep** (cached clinic website extraction), **Crustdata** (B2B clinic discovery isolated from patients), **Cyberwave** (Python SDK queue-token digital twin telemetry), and **Bitsbee Ops** investigation + local human-review workflow.
6. **Slide 6 — Zero-Cost Deployability:** Runs 100% locally with FastAPI + SQLite + React + Web Speech API + deterministic demo mode; swap in `GEMINI_API_KEY` or sponsor keys anytime via `.env`.
