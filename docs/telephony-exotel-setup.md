# AwaazDesk Real Telephony & Exotel Setup Guide

This guide explains how to connect your real mobile phone calls to AwaazDesk using **Exotel AgentStream (India)** and send post-booking **appointment confirmation SMS**.

---

## 1. Prerequisites & Account Restrictions

1. **Public HTTPS/WSS Tunnel:** Exotel cannot connect to `127.0.0.1` or `localhost`. You must expose port `8000` over HTTPS/WSS during development (Cloudflare Tunnel or ngrok).
2. **Backend Speech Pipeline (`SARVAM_API_KEY`):** Browser Web Speech API only runs inside a browser tab and **cannot** decode PSTN telephone audio. Live incoming phone calls over Exotel WSS require `SARVAM_API_KEY`, `ASR_PROVIDER=sarvam`, and `TTS_PROVIDER=sarvam` in your local `.env`.
3. **India DLT Compliance for Exotel SMS:** Custom transactional SMS in India requires a registered TRAI DLT **Principal Entity ID**, **Sender ID / Header (`EXOTEL_SMS_SENDER_ID`)**, and **Content Template ID (`EXOTEL_DLT_TEMPLATE_ID`)**. On trial credits without DLT approval, Exotel may restrict SMS to KYC-verified sandbox numbers or block unapproved bodies.
4. **Twilio Optional Fallback:** Twilio 30-day trial accounts can only send SMS/calls to OTP-verified recipient numbers and enforce trial message constraints.

---

## 2. Configure Local `.env` (Never Commit Secrets)

Copy `.env.example` to `.env` (or `backend/.env` — both are ignored by `.gitignore`):

```env
DEMO_MODE=false
LLM_PROVIDER=gemini
GEMINI_API_KEY=your_gemini_key

# Backend streaming telephony speech pipeline
ASR_PROVIDER=sarvam
TTS_PROVIDER=sarvam
SARVAM_API_KEY=your_sarvam_key

# Primary Telephony: Exotel AgentStream + SMS (India Cluster)
TELEPHONY_PROVIDER=exotel
EXOTEL_ENABLED=true
EXOTEL_REGION=in
EXOTEL_API_KEY=your_exotel_api_key
EXOTEL_API_TOKEN=your_exotel_api_token
EXOTEL_ACCOUNT_SID=your_exotel_account_sid
EXOTEL_EXOPHONE=0XXXXXXXXXX
EXOTEL_STREAM_SAMPLE_RATE=16000

# Exotel SMS (India DLT)
SMS_PROVIDER=exotel
EXOTEL_SMS_SENDER_ID=YOUR_6_CHAR_HEADER
EXOTEL_DLT_ENTITY_ID=your_dlt_entity_id
EXOTEL_DLT_TEMPLATE_ID=your_dlt_template_id

# Optional Twilio fallback (keep TWILIO_ENABLED=false unless needed)
TWILIO_ENABLED=false
TWILIO_ACCOUNT_SID=
TWILIO_AUTH_TOKEN=
TWILIO_PHONE_NUMBER=
```

> Keep `DEMO_MODE=true` when showcasing browser-only UI clicks so demo clicks **do not** accidentally charge or trigger live SMS.

---

## 3. Start Backend & Frontend

Terminal 1 (Backend):
```powershell
cd "d:\imntership gitproject\hackthon\backend"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Terminal 2 (Frontend):
```powershell
cd "d:\imntership gitproject\hackthon\frontend"
npm run dev -- --host 127.0.0.1 --port 5173
```

---

## 4. Expose Backend with Cloudflare Tunnel or ngrok

### Option A: Cloudflare Tunnel (Quick Zero-Router-Port HTTPS/WSS)
```powershell
cloudflared tunnel --url http://127.0.0.1:8000
```
Copy the printed URL, e.g. `https://random-words.trycloudflare.com`.

### Option B: ngrok
```powershell
ngrok http 8000
```
Copy the printed `https://xxxx.ngrok-free.app` URL.

Set in `.env` and restart the backend:
```env
PUBLIC_BASE_URL=https://your-tunnel-domain
PUBLIC_WSS_URL=wss://your-tunnel-domain/api/telephony/exotel/ws?sample-rate=16000
```

Verify tunnel health from browser/curl:
- `https://your-tunnel-domain/api/telephony/status`
- `https://your-tunnel-domain/api/telephony/exotel/voicebot-url` -> returns `{"url": "wss://your-tunnel-domain/api/telephony/exotel/ws?sample-rate=16000"}`

---

## 5. Exotel Dashboard Setup (App Bazaar Flow + ExoPhone)

1. Log in to **my.exotel.com** -> go to **App Bazaar**.
2. Click **Create** to build a new Inbound Call Flow (e.g. `AwaazDesk AI Receptionist`).
3. Drag the **Voicebot** (Bidirectional AgentStream) applet into the call start slot.
4. Configure the **Voicebot Applet**:
   - **WebSocket URL:** Enter either:
     - Static URL: `wss://your-tunnel-domain/api/telephony/exotel/ws?sample-rate=16000`
     - Or Dynamic URL (`HTTPS`): `https://your-tunnel-domain/api/telephony/exotel/voicebot-url`
   - **Status Callback URL (optional call lifecycle tracking):** `https://your-tunnel-domain/api/telephony/exotel/status-callback`
   - **Next Applet (optional human handoff / fallback):** Connect to a **Connect** applet forwarding to your clinic desk phone when the call closes or transfers.
5. Save the App Bazaar flow.
6. Go to **ExoPhones** -> select your ExoPhone -> click **Edit** -> under **Incoming Call Flow / Installed App**, select `AwaazDesk AI Receptionist` -> **Save**.

---

## 6. Test a Real Incoming Call & Verify Logs

1. Dial your **ExoPhone** from your mobile phone.
2. Expected flow:
   - Exotel answers and opens bidirectional PCM16 `16000 Hz` WebSocket to `/api/telephony/exotel/ws`.
   - AwaazDesk greets you in Hinglish/English/Hindi and captures audio + supports voice barge-in (`clear` event).
   - Book an appointment (e.g., *"Dr. Ananya ke saath kal 5:30 PM"* -> Name -> 10-digit Phone -> *"Haan confirm kar do"*).
   - Once confirmed in SQLite, AwaazDesk speaks the token/reference AND dispatches confirmation SMS via Exotel (`/v1/Accounts/{AccountSid}/Sms/send`).
3. Check results:
   - UI **Voice Receptionist → Telephony & SMS Status** shows Last Call & Last SMS status.
   - `GET http://127.0.0.1:8000/api/telephony/status` shows call + SMS audit records.
   - Exotel Dashboard → **Inbox / Call Logs** & **SMS Logs** show carrier statuses.
