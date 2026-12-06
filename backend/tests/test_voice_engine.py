"""End-to-end tests for the AwaazDesk voice interaction engine, intent system, and multilingual NLU."""

from datetime import date, timedelta
import uuid
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app
from app.services.llm_provider import (
    DeterministicDemoLLMProvider,
    GeminiLLMProvider,
    get_llm_provider,
)


def _new_session_id() -> str:
    return f"test-{uuid.uuid4().hex[:10]}"


def test_provider_abstraction_switches_honestly() -> None:
    """Verify demo provider is used without key, and Gemini only when key is configured."""
    demo_settings = Settings(llm_provider="gemini", gemini_api_key="")
    assert isinstance(get_llm_provider(demo_settings), DeterministicDemoLLMProvider)

    live_settings = Settings(llm_provider="gemini", gemini_api_key="test-key-value")
    assert isinstance(get_llm_provider(live_settings), GeminiLLMProvider)


def test_greetings_voice_check_small_talk_and_unknown_do_not_dump_clinic_info() -> None:
    """Verify greetings, voice_check, small_talk, and unknown queries never return clinic info."""
    session_id = _new_session_id()
    with TestClient(app) as client:
        # 1. English greeting
        en_greet = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "Hey",
                "language_code": "en-IN",
                "input_mode": "voice",
            },
        ).json()
        assert en_greet["intent"] == "greeting"
        assert en_greet["detected_language"] == "English"
        assert "Paud Road" not in en_greet["assistant_reply"]

        # 2. Hinglish greeting ("Hello bhai")
        hg_greet = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "Hello bhai",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert hg_greet["intent"] == "greeting"
        assert hg_greet["detected_language"] == "Hinglish"
        assert "Paud Road" not in hg_greet["assistant_reply"]

        # 3. Hindi greeting
        hi_greet = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "नमस्ते",
                "language_code": "hi-IN",
                "input_mode": "voice",
            },
        ).json()
        assert hi_greet["intent"] == "greeting"
        assert hi_greet["detected_language"] == "Hindi"
        assert "स्वागत" in hi_greet["assistant_reply"]
        assert "Paud Road" not in hi_greet["assistant_reply"]

        # 4. Marathi greeting & small talk ("काय पाहिजे तुला?")
        mr_greet = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "हॅलो",
                "language_code": "mr-IN",
                "input_mode": "voice",
            },
        ).json()
        assert mr_greet["intent"] == "greeting"
        assert mr_greet["detected_language"] == "Marathi"
        assert "स्वागत" in mr_greet["assistant_reply"]

        mr_smalltalk = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "काय पाहिजे तुला?",
                "language_code": "mr-IN",
                "input_mode": "voice",
            },
        ).json()
        assert mr_smalltalk["intent"] == "small_talk"
        assert mr_smalltalk["detected_language"] == "Marathi"
        assert "Paud Road" not in mr_smalltalk["assistant_reply"]

        # 5. Voice-check question ("Kya meri awaaz aa rahi hai?")
        vc_res = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "Kya meri awaaz aa rahi hai?",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert vc_res["intent"] == "voice_check"
        assert vc_res["detected_language"] == "Hinglish"
        assert "awaaz" in vc_res["assistant_reply"].lower()
        assert "Paud Road" not in vc_res["assistant_reply"]

        # 6. Unknown query triggers polite clarification, never clinic address/fees
        unk_res = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "Tell me about Mars rover telemetry",
                "language_code": "en-IN",
                "input_mode": "text",
            },
        ).json()
        assert unk_res["intent"] == "unknown"
        assert "Paud Road" not in unk_res["assistant_reply"]
        assert "₹" not in unk_res["assistant_reply"]


def test_multilingual_intents_queue_status_and_safety_guardrail() -> None:
    """Verify clinic_info, doctor_availability, queue_status, human_handoff, and safety block."""
    session_id = _new_session_id()
    with TestClient(app) as client:
        # 1. Clinic information (English)
        res = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "What are the clinic timings and fees?",
                "language_code": "en-IN",
                "input_mode": "voice",
            },
        )
        assert res.status_code == 200
        data = res.json()
        assert data["intent"] == "clinic_info"
        assert "Arogya Seva" in data["assistant_reply"]
        assert data["mode"] == "demo"

        # 2. Doctor availability (Marathi)
        res = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "क्लिनिकमध्ये कोणते डॉक्टर आहेत?",
                "language_code": "mr-IN",
                "input_mode": "voice",
            },
        )
        assert res.status_code == 200
        data = res.json()
        assert data["intent"] == "doctor_availability"
        assert data["detected_language"] == "Marathi"
        assert data["speech_lang_code"] == "mr-IN"
        assert "Dr. Ananya Deshmukh" in data["assistant_reply"]

        # 3. Available slots (Hinglish)
        res = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "Dr. Ananya ke kal ke available slots dikhao",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        )
        assert res.status_code == 200
        data = res.json()
        assert data["intent"] == "doctor_availability"
        assert data["detected_language"] == "Hinglish"

        # 4. Queue status (Hinglish)
        res = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "Abhi kaunsa token chal raha hai?",
                "language_code": "hinglish",
                "input_mode": "text",
            },
        )
        assert res.status_code == 200
        data = res.json()
        assert data["intent"] == "queue_status"
        assert "token" in data["assistant_reply"].lower()

        # 5. Medical diagnosis / prescription blocked safely
        res = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "Mujhe bukhar hai, kaunsi dawai ya antibiotic tablet khau?",
                "language_code": "hi-IN",
                "input_mode": "text",
            },
        )
        assert res.status_code == 200
        data = res.json()
        assert data["safety_blocked"] is True

        # 6. Human handoff
        res = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "Please connect me to a human receptionist",
                "language_code": "en-IN",
                "input_mode": "text",
            },
        )
        assert res.status_code == 200
        data = res.json()
        assert data["intent"] == "human_handoff"
        assert "+91 90000 00100" in data["assistant_reply"]


def test_booking_reschedule_and_cancel_require_explicit_confirmation() -> None:
    """Verify no DB mutation happens before confirmation, then booking -> reschedule -> cancel works."""
    session_id = _new_session_id()
    target_date_obj = date.today() + timedelta(days=2)
    while target_date_obj.weekday() == 6:  # Sunday (Dr. Ananya is Mon-Sat)
        target_date_obj += timedelta(days=1)
    target_date = target_date_obj.isoformat()

    with TestClient(app) as client:
        before_health = client.get("/api/health").json()
        before_appts = before_health["database"]["records"]["appointments"]

        # Step 1: Request booking in Hindi/Hinglish (should NOT write appointment yet)
        res = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": f"Mujhe {target_date} 11:30 AM par Dr. Ananya ke saath appointment book karni hai, mera naam Kiran hai phone 9876543210",
                "language_code": "hi-IN",
                "input_mode": "voice",
            },
        )
        assert res.status_code == 200
        pending_res = res.json()
        assert pending_res["intent"] == "appointment_booking"
        assert pending_res["requires_confirmation"] is True
        assert pending_res["pending_confirmation"] is not None
        assert pending_res["executed_action"] is None

        mid_health = client.get("/api/health").json()
        assert mid_health["database"]["records"]["appointments"] == before_appts

        # Step 2: Explicit confirmation -> creates Appointment + QueueToken
        confirm_res = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "Haan confirm kar do",
                "language_code": "hi-IN",
                "input_mode": "voice",
            },
        )
        assert confirm_res.status_code == 200
        confirmed = confirm_res.json()
        assert confirmed["executed_action"] is not None
        assert confirmed["executed_action"]["status"] == "confirmed"
        assert confirmed["executed_action"]["token_number"].startswith("A-")
        assert confirmed["pending_confirmation"] is None

        after_book_health = client.get("/api/health").json()
        assert after_book_health["database"]["records"]["appointments"] == before_appts + 1

        # Step 3: Reschedule request -> requires confirmation -> confirm
        resched_req = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "Please reschedule Kiran phone 9876543210 to 12:00 PM",
                "language_code": "en-IN",
                "input_mode": "text",
            },
        ).json()
        assert resched_req["intent"] == "appointment_reschedule"
        assert resched_req["requires_confirmation"] is True

        resched_confirm = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "Yes confirm",
                "language_code": "en-IN",
                "input_mode": "text",
                "explicit_action": "confirm",
            },
        ).json()
        assert resched_confirm["executed_action"]["action_type"] == "appointment_reschedule"
        assert resched_confirm["executed_action"]["time_slot"] == "12:00 PM"

        # Step 4: Cancel request -> requires confirmation -> confirm
        cancel_req = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "Cancel appointment for 9876543210",
                "language_code": "en-IN",
                "input_mode": "text",
            },
        ).json()
        assert cancel_req["intent"] == "appointment_cancel"
        assert cancel_req["requires_confirmation"] is True

        cancel_confirm = client.post(
            "/api/voice/turn",
            json={
                "session_id": session_id,
                "message": "Yes cancel it",
                "language_code": "en-IN",
                "input_mode": "text",
                "explicit_action": "confirm",
            },
        ).json()
        assert cancel_confirm["executed_action"]["action_type"] == "appointment_cancel"
        assert cancel_confirm["executed_action"]["status"] == "cancelled"

        # Step 5: Session history persisted & reset works
        hist = client.get(f"/api/voice/sessions/{session_id}").json()
        assert len(hist["transcript"]) >= 10
        assert client.delete(f"/api/voice/sessions/{session_id}").status_code == 200
        hist_after = client.get(f"/api/voice/sessions/{session_id}").json()
        assert hist_after["transcript"] == []


def test_required_intent_examples_and_multiturn_booking() -> None:
    """Verify all required intent examples, Hinglish normalization, and multi-turn booking without guessing."""
    session_id = _new_session_id()
    cases = [
        ("Hey, hello", "en-IN", "greeting", "English"),
        ("Namaste", "hi-IN", "greeting", "Hindi"),
        ("Kya meri awaaz aa rahi hai?", "hinglish", "voice_check", "Hinglish"),
        ("kya meri aavaz aa rhi h", "hinglish", "voice_check", "Hinglish"),
        ("Can you hear me?", "en-IN", "voice_check", "English"),
        ("Tum kaise ho?", "hinglish", "small_talk", "Hinglish"),
        ("Clinic ka address kya hai?", "hinglish", "clinic_info", "Hinglish"),
        ("Doctor available hai?", "hinglish", "doctor_availability", "Hinglish"),
        ("Mujhe appointment chahiye", "hinglish", "appointment_booking", "Hinglish"),
        ("Mala appointment pahije", "mr-IN", "appointment_booking", "Marathi"),
        ("मला डॉक्टरांची वेळ पाहिजे", "mr-IN", "doctor_availability", "Marathi"),
        ("I need to talk to a human", "en-IN", "human_handoff", "English"),
    ]
    with TestClient(app) as client:
        for idx, (text, lang_code, expected_intent, expected_lang) in enumerate(cases):
            res = client.post(
                "/api/voice/turn",
                json={
                    "session_id": f"{session_id}-{idx}",
                    "message": text,
                    "language_code": lang_code,
                    "input_mode": "voice",
                },
            )
            assert res.status_code == 200
            data = res.json()
            assert data["intent"] == expected_intent, f"Failed intent for {text}: {data}"
            assert data["detected_language"] == expected_lang, f"Failed lang for {text}: {data}"
            if expected_intent == "clinic_info":
                assert "Paud Road" in data["assistant_reply"]
            elif expected_intent != "human_handoff":
                assert "Paud Road" not in data["assistant_reply"]

        # Do not guess doctor when omitted; follow multi-turn answers to confirmation prompt
        conv = f"{session_id}-multiturn"
        step1 = client.post(
            "/api/voice/turn",
            json={
                "session_id": conv,
                "message": "नमस्कार, मला अपॉइंटमेंट पाहिजे.",
                "language_code": "mr-IN",
                "input_mode": "voice",
            },
        ).json()
        assert step1["intent"] == "appointment_booking"
        assert step1["requires_confirmation"] is False
        assert "कोणत्या डॉक्टरांची" in step1["assistant_reply"]

        target_date_obj = date.today() + timedelta(days=3)
        while target_date_obj.weekday() == 6:
            target_date_obj += timedelta(days=1)
        target_date = target_date_obj.isoformat()

        step2 = client.post(
            "/api/voice/turn",
            json={
                "session_id": conv,
                "message": f"Dr. Ananya {target_date} 10:30 AM Rohit Patil 9876501234",
                "language_code": "hinglish",
                "input_mode": "text",
            },
        ).json()
        assert step2["intent"] == "appointment_booking"
        assert step2["requires_confirmation"] is True
        assert step2["pending_confirmation"] is not None
        assert step2["pending_confirmation"]["idempotency_key"]


def test_sunday_slot_check_finds_working_doctor_without_false_empty() -> None:
    """Verify date-wide slot check without a doctor name returns actually working doctors (e.g. Dr. Meera on Sunday)."""
    sunday = date.today() + timedelta(days=1)
    while sunday.weekday() != 6:
        sunday += timedelta(days=1)
    with TestClient(app) as client:
        res = client.post(
            "/api/voice/turn",
            json={
                "session_id": _new_session_id(),
                "message": f"Are any slots available on {sunday.isoformat()}?",
                "language_code": "en-IN",
                "input_mode": "voice",
            },
        )
        assert res.status_code == 200
        data = res.json()
        assert data["intent"] == "doctor_availability"
        assert "Dr. Meera Joshi" in data["assistant_reply"]
        assert "no doctors have open slots" not in data["assistant_reply"].lower()


def test_hinglish_mixed_stt_outputs_and_romanized_variants() -> None:
    """Verify Romanized Hinglish, mixed Devanagari+English Hinglish, and pure Devanagari Hindi STT transcripts."""
    hinglish_phrases = [
        ("Mujhe doctor se appointment leni hai.", "appointment_booking", "Hinglish"),
        ("मुझे doctor से appointment लेनी है", "appointment_booking", "Hinglish"),
        ("mujay aap point ment layni hai", "appointment_booking", "Hinglish"),
        ("Kal ke liye slot available hai kya?", "doctor_availability", "Hinglish"),
        ("कल के लिए slot available है क्या?", "doctor_availability", "Hinglish"),
        ("Meri appointment book kar do.", "appointment_booking", "Hinglish"),
        ("मेरी अपॉइंटमेंट बुक कर दो", "appointment_booking", "Hinglish"),
        ("Mujhe doctor se baat karni hai.", "appointment_booking", "Hinglish"),
        ("मुझे डॉक्टर से बात करनी है", "appointment_booking", "Hinglish"),
        ("Hello, mujhe appointment chahiye.", "appointment_booking", "Hinglish"),
        ("हेलो मुझे appointment चाहिए", "appointment_booking", "Hinglish"),
    ]
    with TestClient(app) as client:
        for idx, (text, expected_intent, expected_lang) in enumerate(hinglish_phrases):
            res = client.post(
                "/api/voice/turn",
                json={
                    "session_id": f"{_new_session_id()}-{idx}",
                    "message": text,
                    "language_code": "hinglish",
                    "input_mode": "voice",
                },
            )
            assert res.status_code == 200
            data = res.json()
            assert data["intent"] == expected_intent, f"Failed for '{text}': {data}"
            assert data["detected_language"] == expected_lang, f"Wrong language for '{text}': {data}"
            assert "Paud Road" not in data["assistant_reply"]


def test_conversational_intents_and_continuity() -> None:
    """Verify identity, capabilities, open_ended_help, small_talk, and Conversations 1-4."""
    with TestClient(app) as client:
        # Conversation 1: Hello -> How are you? -> I need an appointment.
        c1 = f"conv1-{_new_session_id()}"
        t1 = client.post("/api/voice/turn", json={"session_id": c1, "message": "Hello.", "language_code": "en-IN", "input_mode": "voice"}).json()
        assert t1["intent"] == "greeting"
        assert "Paud Road" not in t1["assistant_reply"]

        t2 = client.post("/api/voice/turn", json={"session_id": c1, "message": "How are you?", "language_code": "en-IN", "input_mode": "voice"}).json()
        assert t2["intent"] == "small_talk"
        assert "well" in t2["assistant_reply"].lower()

        t3 = client.post("/api/voice/turn", json={"session_id": c1, "message": "I need an appointment.", "language_code": "en-IN", "input_mode": "voice"}).json()
        assert t3["intent"] == "appointment_booking"
        assert "which doctor" in t3["assistant_reply"].lower()

        # Conversation 2 (Test D): General Hindi/Hinglish open-ended help -> appointment request
        c2 = f"conv2-{_new_session_id()}"
        d1 = client.post(
            "/api/voice/turn",
            json={
                "session_id": c2,
                "message": "Haan mujhe kaam tha, tum kar sakte ho mere liye woh kaam?",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert d1["intent"] == "open_ended_help"
        assert "bataiye" in d1["assistant_reply"].lower()
        assert "appointment" not in d1["assistant_reply"].lower()

        d2 = client.post(
            "/api/voice/turn",
            json={
                "session_id": c2,
                "message": "Mujhe doctor se appointment leni hai.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert d2["intent"] == "appointment_booking"
        assert "kis doctor" in d2["assistant_reply"].lower()

        # Conversation 3 (Test E): Marathi identity -> Marathi appointment booking
        c3 = f"conv3-{_new_session_id()}"
        m1 = client.post(
            "/api/voice/turn",
            json={
                "session_id": c3,
                "message": "तुझं नाव काय आहे?",
                "language_code": "mr-IN",
                "input_mode": "voice",
            },
        ).json()
        assert m1["intent"] == "identity"
        assert m1["detected_language"] == "Marathi"
        assert "माझं नाव AwaazDesk आहे" in m1["assistant_reply"]
        assert "AI" in m1["assistant_reply"]

        m1b = client.post(
            "/api/voice/turn",
            json={
                "session_id": f"{c3}-who",
                "message": "तुम्ही कोण आहात?",
                "language_code": "mr-IN",
                "input_mode": "voice",
            },
        ).json()
        assert m1b["intent"] == "identity"
        assert "AwaazDesk" in m1b["assistant_reply"]

        m2 = client.post(
            "/api/voice/turn",
            json={
                "session_id": c3,
                "message": "मला अपॉइंटमेंट पाहिजे.",
                "language_code": "mr-IN",
                "input_mode": "voice",
            },
        ).json()
        assert m2["intent"] == "appointment_booking"
        assert "कोणत्या डॉक्टरांची" in m2["assistant_reply"]

        # Conversation 4: Capabilities
        c4 = f"conv4-{_new_session_id()}"
        cap = client.post(
            "/api/voice/turn",
            json={
                "session_id": c4,
                "message": "Aap kya kya kar sakte ho?",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert cap["intent"] == "capabilities"
        assert "appointment" in cap["assistant_reply"].lower()
        assert "availability" in cap["assistant_reply"].lower()

        # Standalone checks from table
        for text, lang_code, expected_intent in [
            ("Tum kaise ho?", "hinglish", "small_talk"),
            ("Aapka naam kya hai?", "hi-IN", "identity"),
            ("What can you do?", "en-IN", "capabilities"),
            ("Mujhe ek baat poochni thi", "hinglish", "open_ended_help"),
            ("Thank you", "en-IN", "small_talk"),
            ("Bye", "en-IN", "small_talk"),
        ]:
            out = client.post(
                "/api/voice/turn",
                json={"session_id": _new_session_id(), "message": text, "language_code": lang_code, "input_mode": "text"},
            ).json()
            assert out["intent"] == expected_intent, f"Expected {expected_intent} for '{text}', got {out}"


def test_voice_capabilities_endpoint_is_honest() -> None:
    """Verify /api/voice/capabilities reports browser Web Speech limits and unconfigured Whisper honestly."""
    with TestClient(app) as client:
        res = client.get("/api/voice/capabilities")
        assert res.status_code == 200
        body = res.json()
        assert body["asr"]["provider"] == "browser-webspeech"
        assert body["asr"]["true_mixed_language_asr"] is False
        assert body["asr"]["hinglish_strategy"]["recommended_locale"] == "hi-IN"
        assert body["asr"]["cloud_upload_by_backend"] is False
        assert body["local_whisper"]["configured"] is False
        assert body["tts"]["cloud_upload_by_backend"] is False
        assert len(body["tts"]["options_evaluated"]) >= 4


def test_multilingual_doctor_extraction_and_ambiguity_safeguard() -> None:
    """Verify Hindi, Marathi, Hinglish doctor name extraction & ambiguous-match refusal."""
    with TestClient(app) as client:
        cases = [
            ("मुझे अनन्या देशमुख की अपॉइंटमेंट चाहिए।", "hi-IN", "Dr. Ananya Deshmukh", 1),
            ("मला अनन्या देशमुख यांची अपॉइंटमेंट पाहिजे", "mr-IN", "Dr. Ananya Deshmukh", 1),
            ("डॉक्टर राजेश कुलकर्णी यांच्यासोबत अपॉइंटमेंट हवी", "mr-IN", "Dr. Rajesh Kulkarni", 2),
            ("Mujhe Meera Joshi ki appointment leni hai", "hinglish", "Dr. Meera Joshi", 3),
        ]
        for msg, lang_code, expected_doc, expected_id in cases:
            res = client.post(
                "/api/voice/turn",
                json={"session_id": _new_session_id(), "message": msg, "language_code": lang_code, "input_mode": "voice"},
            ).json()
            assert res["intent"] == "appointment_booking"
            assert res["booking_state"]["selected_doctor_id"] == expected_id
            assert res["booking_state"]["selected_doctor_name"] == expected_doc

        # Ambiguous mention naming multiple doctors must NOT silently pick one
        amb = client.post(
            "/api/voice/turn",
            json={
                "session_id": _new_session_id(),
                "message": "Ananya Deshmukh ya Rajesh Kulkarni ki appointment chahiye",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert amb["intent"] == "appointment_booking"
        assert amb["booking_state"]["selected_doctor_id"] is None
        assert "Ananya" in amb["assistant_reply"] and "Rajesh" in amb["assistant_reply"]


def test_booking_state_machine_preserves_datetime_checks_hours_and_books_one_token() -> None:
    """Verify the exact failing multi-turn flow progresses cleanly to 1 confirmed token."""
    sid = f"state-{_new_session_id()}"
    with TestClient(app) as client:
        # Turn 1: patient gives aaj raat 8:30 baje (outside OPD slot list 09:30 AM - 08:00 PM) without doctor
        t1 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": "हाँ, मुझे एक अपॉइंटमेंट बुक करनी थी डॉक्टर की रात के 8:30 बजे आज की।",
                "language_code": "hi-IN",
                "input_mode": "voice",
            },
        ).json()
        assert t1["intent"] == "appointment_booking"
        assert t1["booking_state"]["appointment_date"] == date.today().isoformat()
        assert t1["booking_state"]["appointment_time"] == "08:30 PM"
        assert t1["booking_state"]["selected_doctor_id"] is None

        # Turn 2: patient names Dr. Ananya Deshmukh in Devanagari Hindi -> must NOT repeat doctor list,
        # must preserve today's date & check 08:30 PM availability against clinic schedule/DB
        t2 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": "मुझे अनन्या देशमुख की अपॉइंटमेंट चाहिए।",
                "language_code": "hi-IN",
                "input_mode": "voice",
            },
        ).json()
        assert t2["intent"] == "appointment_booking"
        assert t2["booking_state"]["selected_doctor_id"] == 1
        assert t2["booking_state"]["selected_doctor_name"] == "Dr. Ananya Deshmukh"
        assert t2["booking_state"]["appointment_date"] == date.today().isoformat()
        assert t2["booking_state"]["slot_available"] is False
        assert "किस डॉक्टर" not in t2["assistant_reply"]

        # Turn 3: patient selects a valid future working date + open slot (07:30 PM) without repeating doctor!
        work_d = date.today() + timedelta(days=2)
        while work_d.weekday() == 6:
            work_d += timedelta(days=1)
        t3 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": f"{work_d.isoformat()} 07:30 PM",
                "language_code": "hi-IN",
                "input_mode": "voice",
            },
        ).json()
        assert t3["intent"] == "appointment_booking"
        assert t3["booking_state"]["selected_doctor_id"] == 1
        assert t3["booking_state"]["appointment_time"] == "07:30 PM"
        assert t3["booking_state"]["slot_available"] is True
        assert t3["requires_confirmation"] is False

        # Turn 4: patient provides synthetic name + phone -> prepares confirmation without repeating doctor/slot prompt
        t4 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": "मेरा नाम अनिकेत शर्मा है फोन 9822334455",
                "language_code": "hi-IN",
                "input_mode": "voice",
            },
        ).json()
        assert t4["requires_confirmation"] is True
        assert t4["pending_confirmation"]["doctor_id"] == 1
        assert t4["pending_confirmation"]["time_slot"] == "07:30 PM"
        assert t4["booking_state"]["confirmation_status"] == "awaiting_confirmation"

        # Turn 5: explicit confirmation -> creates 1 appointment & exactly 1 queue token
        t5 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": "हाँ",
                "language_code": "hi-IN",
                "input_mode": "voice",
            },
        ).json()
        assert t5["executed_action"] is not None
        assert t5["executed_action"]["status"] == "confirmed"
        assert t5["executed_action"]["token_number"].startswith("A-")
        assert t5["booking_state"]["confirmation_status"] == "confirmed"

        # Turn 6: trying to book the same 07:30 PM slot for Dr. Ananya on the same date fails as unavailable!
        t_dup = client.post(
            "/api/voice/turn",
            json={
                "session_id": f"dup-{_new_session_id()}",
                "message": f"Book Dr. Ananya Deshmukh on {work_d.isoformat()} at 07:30 PM",
                "language_code": "en-IN",
                "input_mode": "voice",
            },
        ).json()
        assert t_dup["intent"] == "appointment_booking"
        assert t_dup["booking_state"]["slot_available"] is False
        assert "already booked" in t_dup["assistant_reply"].lower()


def test_voice_check_priority_in_english_hindi_hinglish_and_marathi() -> None:
    """Verify Priority 2 voice-check phrases route cleanly without clinic/booking leaks."""
    cases = [
        ("Can you hear me?", "en-IN", "English", "Yes, I can hear you clearly. How can I help?"),
        ("Is my voice audible?", "en-IN", "English", "Yes, I can hear you clearly. How can I help?"),
        ("Are you listening?", "en-IN", "English", "Yes, I can hear you clearly. How can I help?"),
        ("Kya meri awaaz aa rahi hai?", "hi-IN", "Hinglish", "Haan ji, aapki awaaz bilkul aa rahi hai. Bataiye."),
        ("Meri awaaz sunai de rahi hai?", "hi-IN", "Hinglish", "Haan ji, aapki awaaz bilkul aa rahi hai. Bataiye."),
        ("Meri awaaz aa rahi hai kya?", "hinglish", "Hinglish", "Haan ji, aapki awaaz bilkul aa rahi hai. Bataiye."),
        ("Hello, kya meri awaaz tumhe sunai de rahi hai?", "hinglish", "Hinglish", "Haan ji, aapki awaaz bilkul aa rahi hai. Bataiye."),
        ("तुला माझा आवाज येतो का?", "mr-IN", "Marathi", "हो जी, तुमचा आवाज मला स्पष्ट ऐकू येतोय. सांगा, कशी मदत करू?"),
        ("माझा आवाज ऐकू येतोय का?", "mr-IN", "Marathi", "हो जी, तुमचा आवाज मला स्पष्ट ऐकू येतोय. सांगा, कशी मदत करू?"),
        ("तुम्हाला माझा आवाज ऐकू येतो का?", "mr-IN", "Marathi", "हो जी, तुमचा आवाज मला स्पष्ट ऐकू येतोय. सांगा, कशी मदत करू?"),
    ]
    with TestClient(app) as client:
        for text, lang_code, expected_lang, expected_reply in cases:
            res = client.post(
                "/api/voice/turn",
                json={
                    "session_id": _new_session_id(),
                    "message": text,
                    "language_code": lang_code,
                    "input_mode": "voice",
                },
            ).json()
            assert res["intent"] == "voice_check", f"Wrong intent for '{text}': {res}"
            assert res["detected_language"] == expected_lang, f"Wrong language for '{text}': {res}"
            assert res["assistant_reply"] == expected_reply
