"""Phase 7.2 regression tests for Hinglish priority, patient name extraction,
spoken TTS identifier formatting, concise/natural replies, goodbye handling,
returning-patient lookup recovery, and incomplete ASR fragments.
"""

from __future__ import annotations

from datetime import date, timedelta
import re
import uuid

from fastapi.testclient import TestClient
import pytest

from app.main import app
from app.services.llm_provider import DeterministicDemoLLMProvider, clinic_today
from app.services.patient_validation import validate_and_normalize_patient_name
from app.services.tts_provider import (
    format_appointment_id_for_speech,
    format_booking_reference_for_speech,
    format_phone_for_speech,
    format_queue_token_for_speech,
    render_spoken_text,
)


def _sid(prefix: str = "p72") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _next_monday_iso() -> str:
    # Pick a clean future Monday (>10 days out) so seeded/prior-test slots don't collide on 05:30 PM
    d = clinic_today("Asia/Kolkata") + timedelta(days=10)
    while d.weekday() != 0:
        d += timedelta(days=1)
    return d.isoformat()


def _has_devanagari(text: str) -> bool:
    return bool(re.search(r"[\u0900-\u097f]", text))


def test_phase72_hinglish_priority_and_explicit_language_modes() -> None:
    """Tests 1-4: Explicit Hinglish stays Roman Hinglish on Roman & Devanagari ASR transcripts; Hindi/English modes respected."""
    with TestClient(app) as client:
        # 1. Hinglish selected + Roman Hinglish conversation -> consistent Roman Hinglish (no Devanagari, no ji spam)
        sid_hg = _sid("hg-roman")
        t1 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_hg,
                "message": "Mujhe doctor Ananya se appointment book karni hai.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert t1["detected_language"] == "Hinglish"
        assert not _has_devanagari(t1["assistant_reply"])
        assert t1["booking_state"]["selected_doctor_name"] == "Dr. Ananya Deshmukh"

        mon_iso = _next_monday_iso()
        t2 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_hg,
                "message": f"{mon_iso} 5:30 PM",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert t2["detected_language"] == "Hinglish"
        assert not _has_devanagari(t2["assistant_reply"])
        assert "5:30 PM" in t2["assistant_reply"]
        assert t2["booking_state"]["workflow_step"] == "collecting_patient_name"

        t3 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_hg,
                "message": "Mera naam Rahul hai.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert t3["detected_language"] == "Hinglish"
        assert t3["booking_state"]["patient_name"] == "Rahul"
        assert "Rahul" in t3["assistant_reply"]
        assert not _has_devanagari(t3["assistant_reply"])

        t4 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_hg,
                "message": "9812345670",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert t4["detected_language"] == "Hinglish"
        assert t4["requires_confirmation"] is True

        t5 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_hg,
                "message": "Haan confirm kar do.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert t5["detected_language"] == "Hinglish"
        assert not _has_devanagari(t5["assistant_reply"])
        assert t5["executed_action"] is not None
        assert t5["executed_action"]["token_number"]

        # Clean up created appointment so demo DB stays clean
        client.post(
            f"/api/appointments/{t5['executed_action']['appointment_id']}/cancel",
            json={"confirmed_by_patient": True, "reason": "Phase 7.2 test cleanup"},
        )

        # 2. Hinglish selected + Devanagari ASR transcript -> MUST stay Roman Hinglish (not override to Hindi)
        sid_deva = _sid("hg-deva")
        r_deva = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_deva,
                "message": "मुझे डॉक्टर अनन्या से अपॉइंटमेंट बुक करनी है।",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r_deva["detected_language"] == "Hinglish"
        assert not _has_devanagari(r_deva["assistant_reply"])

        # 3. Explicit Hindi selection -> Hindi response (even with English doctor name)
        r_hi = client.post(
            "/api/voice/turn",
            json={
                "session_id": _sid("hi-exp"),
                "message": "Dr. Ananya Deshmukh appointment",
                "language_code": "hi-IN",
                "input_mode": "voice",
            },
        ).json()
        assert r_hi["detected_language"] == "Hindi"
        assert _has_devanagari(r_hi["assistant_reply"])

        # 4. Explicit English selection -> English response
        r_en = client.post(
            "/api/voice/turn",
            json={
                "session_id": _sid("en-exp"),
                "message": "Book appointment with Dr. Ananya Deshmukh",
                "language_code": "en-IN",
                "input_mode": "voice",
            },
        ).json()
        assert r_en["detected_language"] == "English"

        # Mid-conversation explicit language switch request
        r_sw = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_deva,
                "message": "Please speak in English.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r_sw["detected_language"] == "English"


def test_phase72_patient_name_extraction_all_patterns_and_suffixes() -> None:
    """Tests 5-8: Hindi/Hinglish/Marathi/English name extraction strips suffixes safely without breaking real names."""
    llm = DeterministicDemoLLMProvider()
    clinic_ctx = {"doctors": [{"id": 1, "name": "Dr. Ananya Deshmukh"}, {"id": 2, "name": "Dr. Rajesh Kulkarni"}]}

    cases = [
        ("Mera naam Rahul hai.", "Rahul"),
        ("मेरा नाम राहुल है।", "राहुल"),
        ("My name is Rahul Shaikh.", "Rahul Shaikh"),
        ("Rahul mera naam hai.", "Rahul"),
        ("राहुल मेरा नाम है।", "राहुल"),
        ("Naam Rahul Kumar hai.", "Rahul Kumar"),
        ("Mera naam Neha Kulkarni hai.", "Neha Kulkarni"),
        ("माझं नाव राहुल आहे.", "राहुल"),
        ("My name is John D'Souza", "John D'Souza"),
        ("Mera naam Jiya hai.", "Jiya"),
        ("मेरा नाम इस्माइल है", "इस्माइल"),
    ]
    for utt, expected in cases:
        res, _ = llm.analyze_utterance(utt, "hinglish", [], clinic_ctx, has_pending_confirmation=False)
        assert res.entities.patient_name == expected, f"Failed name extraction for '{utt}': got {res.entities.patient_name}"

    assert validate_and_normalize_patient_name("राहुल है।") == "राहुल"
    assert validate_and_normalize_patient_name("Rahul ji") == "Rahul"
    assert validate_and_normalize_patient_name("Jiya") == "Jiya"
    assert validate_and_normalize_patient_name("Ismail") == "Ismail"


def test_phase72_backend_spoken_formatting_ids_tokens_refs_and_phones() -> None:
    """Tests 9-10 (Backend TTS layer): Pronounce refs, tokens, Appointment IDs, and phones clearly."""
    assert format_booking_reference_for_speech("AWZ-0021") == "A W Z, zero zero two one"
    assert format_queue_token_for_speech("A-110") == "A, one one zero"
    assert format_appointment_id_for_speech("21") == "Appointment ID, twenty-one"
    assert format_phone_for_speech("***3210") == "ending in three two one zero"
    assert format_phone_for_speech("9876501234") == "nine eight seven six five, zero one two three four"

    rendered = render_spoken_text("Ref AWZ-0021, Token A-110, Appointment ID #21", "en-IN")
    assert "A W Z, zero zero two one" in rendered
    assert "A, one one zero" in rendered
    assert "Appointment ID, twenty-one" in rendered
    assert "AWZ-0021" not in rendered
    assert "AWS" not in rendered


def test_phase72_acknowledgements_goodbyes_and_concise_replies() -> None:
    """Tests 11-12: 'Theek hai' -> concise acknowledgement; 'Bye'/'Chalo bye'/'ठीक है, बाय' -> polite goodbye."""
    with TestClient(app) as client:
        for ack_msg in ("Theek hai.", "Thanks."):
            r_ack = client.post(
                "/api/voice/turn",
                json={"session_id": _sid("ack"), "message": ack_msg, "language_code": "hinglish", "input_mode": "voice"},
            ).json()
            assert r_ack["intent"] == "small_talk"
            assert r_ack["conversation_ended"] is False
            assert "samajh nahi" not in r_ack["assistant_reply"].lower()
            assert "didn't catch" not in r_ack["assistant_reply"].lower()

        for bye_msg, lc in (
            ("Bye", "en-IN"),
            ("Chalo bye", "hinglish"),
            ("Thank you, bye", "hinglish"),
            ("ठीक है, बाय", "hi-IN"),
        ):
            r_bye = client.post(
                "/api/voice/turn",
                json={"session_id": _sid("bye"), "message": bye_msg, "language_code": lc, "input_mode": "voice"},
            ).json()
            assert r_bye["intent"] == "small_talk"
            assert r_bye["conversation_ended"] is True
            assert "arogya seva polyclinic" in r_bye["assistant_reply"].lower()


def test_phase72_returning_patient_rahul_question_and_isi_mobile_behavior() -> None:
    """Tests 13-14: Lookup accepts 'Rahul?' as name, handles 'Isi mobile number se' safely in browser vs telephony."""
    target_date = (date.today() + timedelta(days=5)).isoformat()
    if date.fromisoformat(target_date).weekday() == 6:
        target_date = (date.today() + timedelta(days=6)).isoformat()

    with TestClient(app) as client:
        booked = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": 1,
                "appointment_date": target_date,
                "time_slot": "05:30 PM",
                "patient_name": "Rahul",
                "patient_phone": "9811155599",
                "confirmed_by_patient": True,
            },
        )
        assert booked.status_code in (200, 201)
        appt_id = booked.json()["id"]
        tok = booked.json()["token_number"]

        try:
            # A. Browser mode: asks token -> says "Rahul?" -> says "Isi mobile number se" -> explains browser mode needs 10-digit number -> gives number -> returns real record!
            sid_browser = _sid("lkp-br")
            q1 = client.post(
                "/api/voice/turn",
                json={"session_id": sid_browser, "message": "Mujhe token number batao.", "language_code": "hinglish", "input_mode": "voice"},
            ).json()
            assert q1["intent"] == "queue_status"
            assert "naam" in q1["assistant_reply"].lower()

            q2 = client.post(
                "/api/voice/turn",
                json={"session_id": sid_browser, "message": "Rahul?", "language_code": "hinglish", "input_mode": "voice"},
            ).json()
            assert q2["intent"] in ("queue_status", "appointment_lookup")
            assert "phone" in q2["assistant_reply"].lower()

            q3 = client.post(
                "/api/voice/turn",
                json={"session_id": sid_browser, "message": "Isi mobile number se.", "language_code": "hinglish", "input_mode": "voice"},
            ).json()
            assert tok not in q3["assistant_reply"]
            assert "browser mode" in q3["assistant_reply"].lower()
            assert "phone number" in q3["assistant_reply"].lower()

            q4 = client.post(
                "/api/voice/turn",
                json={"session_id": sid_browser, "message": "9811155599", "language_code": "hinglish", "input_mode": "voice"},
            ).json()
            assert tok in q4["assistant_reply"]
            assert q4["appointment_reference"].startswith("AWZ-")

            # B. Verified telephony caller ID mode: asks explicit confirmation for caller ID before revealing token
            call_id = f"call-{uuid.uuid4().hex[:8]}"
            inb = client.post(
                "/api/telephony/inbound",
                json={"call_id": call_id, "caller_number": "+919811155599", "called_number": "+919000000100"},
            )
            assert inb.status_code == 200
            sid_tel = inb.json()["session_id"]

            client.post(
                "/api/voice/turn",
                json={"session_id": sid_tel, "message": "Mujhe token number batao.", "language_code": "hinglish", "input_mode": "voice"},
            )
            tel_name = client.post(
                "/api/voice/turn",
                json={"session_id": sid_tel, "message": "Rahul?", "language_code": "hinglish", "input_mode": "voice"},
            ).json()
            assert tel_name["caller_id_verified"] is True
            assert "***5599" in tel_name["assistant_reply"]
            assert tok not in tel_name["assistant_reply"]  # Requires explicit confirmation!

            tel_ok = client.post(
                "/api/voice/turn",
                json={"session_id": sid_tel, "message": "Isi mobile number se.", "language_code": "hinglish", "input_mode": "voice"},
            ).json()
            assert tok in tel_ok["assistant_reply"]
            client.post(f"/api/telephony/{call_id}/end", json={"reason": "test done"})
        finally:
            client.post(
                f"/api/appointments/{appt_id}/cancel",
                json={"confirmed_by_patient": True, "reason": "Phase 7.2 lookup test cleanup"},
            )


def test_phase72_incomplete_asr_fragments_never_fabricate_details() -> None:
    """Test 15: 'Mere Mande K.', '530', 'Take .' never fabricate a patient name or phone number."""
    with TestClient(app) as client:
        sid = _sid("frag")
        mon_iso = _next_monday_iso()
        client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": f"Book Dr. Ananya Deshmukh on {mon_iso} at 5:30 PM", "language_code": "hinglish", "input_mode": "voice"},
        )
        for bad_name in ("Mere Mande K.", "Take .", "530"):
            r_bad = client.post(
                "/api/voice/turn",
                json={"session_id": sid, "message": bad_name, "language_code": "hinglish", "input_mode": "voice"},
            ).json()
            assert not r_bad["booking_state"] or r_bad["booking_state"]["patient_name"] is None
            assert r_bad["requires_confirmation"] is False
            assert r_bad["executed_action"] is None

        # Valid name, then fragment "530" when phone is requested -> never fabricates phone!
        client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Rahul", "language_code": "hinglish", "input_mode": "voice"},
        )
        r_num_frag = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "530", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert r_num_frag["booking_state"]["patient_phone"] is None
        assert r_num_frag["requires_confirmation"] is False
        assert r_num_frag["phone_capture"]["digits_collected"] == 3
        assert "digits" in r_num_frag["assistant_reply"].lower()
