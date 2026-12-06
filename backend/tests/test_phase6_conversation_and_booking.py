"""Phase 6 comprehensive tests for natural conversation, topic switching, and stateful appointment booking."""

from __future__ import annotations

from datetime import date, timedelta
import uuid

from fastapi.testclient import TestClient

from app.main import app
from app.services.llm_provider import STANDARD_SLOTS, _normalize_time_slot, clinic_today


def _sid(prefix: str = "p6") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _next_working_weekday_iso(min_days: int = 2) -> str:
    d = clinic_today("Asia/Kolkata") + timedelta(days=min_days)
    while d.weekday() == 6:  # Sunday closed for Dr. Ananya Deshmukh
        d += timedelta(days=1)
    return d.isoformat()


def test_phase6_multilingual_intents_and_topic_switching() -> None:
    """Verify identity, general help, small talk, Hinglish/Marathi, and switching away from appointment."""
    with TestClient(app) as client:
        intent_cases = [
            ("Hello, what's your name?", "en-IN", "identity", "awaazdesk"),
            ("Tumhara naam kya hai?", "hinglish", "identity", "awaazdesk"),
            ("Naam kya hai?", "hi-IN", "identity", "awaazdesk"),
            ("आपका नाम क्या है?", "hi-IN", "identity", "awaazdesk"),
            ("तुझं नाव काय आहे?", "mr-IN", "identity", "awaazdesk"),
            ("I need your help.", "en-IN", "open_ended_help", "help"),
            ("Actually, I have another question.", "en-IN", "open_ended_help", "question"),
            ("Mujhe ek baat poochni hai.", "hinglish", "open_ended_help", "madad"),
            ("मला तू लई आवडते.", "mr-IN", "small_talk", "धन्यवाद"),
            ("hmm", "en-IN", "small_talk", "listening"),
        ]
        for msg, lang_code, exp_intent, exp_word in intent_cases:
            sid = _sid("intent")
            res = client.post(
                "/api/voice/turn",
                json={"session_id": sid, "message": msg, "language_code": lang_code, "input_mode": "voice"},
            )
            assert res.status_code == 200
            body = res.json()
            assert body["intent"] == exp_intent, f"Failed for '{msg}': {body}"
            assert exp_word in body["assistant_reply"].lower()

        # Topic switching: patient starts with appointment request, then switches to doctor timings
        switch_sid = _sid("switch")
        t1 = client.post(
            "/api/voice/turn",
            json={
                "session_id": switch_sid,
                "message": "Kal ka appointment chahiye.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert t1["intent"] == "appointment_booking"

        t2 = client.post(
            "/api/voice/turn",
            json={
                "session_id": switch_sid,
                "message": "Nahi, mujhe doctor ke timings poochne hain.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert t2["intent"] == "doctor_availability"
        assert "timings" in t2["assistant_reply"].lower()
        assert "samajh nahi" not in t2["assistant_reply"].lower()


def test_phase6_hindi_time_and_relative_date_parsing() -> None:
    """Verify Hindi/Hinglish spoken time expressions and clinic-timezone relative dates."""
    assert _normalize_time_slot("saade chaar baje") == "04:30 PM"
    assert _normalize_time_slot("साढ़े चार") == "04:30 PM"
    assert _normalize_time_slot("paune paanch") == "04:45 PM"
    assert _normalize_time_slot("shaam ke 6") == "06:00 PM"
    assert _normalize_time_slot("kal subah 10") == "10:00 AM"
    assert _normalize_time_slot("5:30") == "05:30 PM"


def test_phase6_human_style_slot_filling_alternative_accept_reject_and_doctor_date_change() -> None:
    """Verify full stateful multi-turn booking, alternative consent/reject, doctor/date switching, and DB commit."""
    with TestClient(app) as client:
        sid = _sid("book")
        work_iso = _next_working_weekday_iso(min_days=2)

        # 1. Start booking without doctor -> asks only for doctor
        s1 = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Mujhe appointment book karni hai.", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert s1["intent"] == "appointment_booking"
        assert s1["booking_state"]["workflow_step"] == "selecting_doctor"
        assert "kis doctor" in s1["assistant_reply"].lower()

        # 2. Short follow-up naming doctor -> preserves booking, asks today vs tomorrow (NO silent tomorrow!)
        s2 = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Dr. Ananya Deshmukh se.", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert s2["booking_state"]["selected_doctor_name"] == "Dr. Ananya Deshmukh"
        assert s2["booking_state"]["appointment_date"] is None
        assert s2["booking_state"]["workflow_step"] == "selecting_date"
        assert "aaj" in s2["assistant_reply"].lower() and "kal" in s2["assistant_reply"].lower()

        # 3. Choose valid working date + 4:00 PM (unavailable slot, nearest open is 05:30 PM) -> offers alternative
        s3 = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": f"{work_iso}, 4 baje.", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert s3["booking_state"]["appointment_date"] == work_iso
        assert s3["booking_state"]["slot_available"] is False
        assert s3["booking_state"]["workflow_step"] == "offering_alternative"
        assert s3["booking_state"]["offered_alternative_slot"] == "05:30 PM"
        assert "5:30" in s3["assistant_reply"]
        assert work_iso not in s3["assistant_reply"]  # natural speech, no raw YYYY-MM-DD

        # 4a. Reject alternative -> stays open and asks preferred time
        s4_rej = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Nahi", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert s4_rej["booking_state"]["workflow_step"] == "selecting_time"
        assert s4_rej["booking_state"]["offered_alternative_slot"] is None

        # 4b. Change doctor mid-flow -> checks new doctor's schedule cleanly
        s4_doc = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Dr. Rajesh Kulkarni", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert s4_doc["booking_state"]["selected_doctor_name"] == "Dr. Rajesh Kulkarni"
        assert s4_doc["booking_state"]["appointment_date"] == work_iso

        # Switch back to Dr. Ananya Deshmukh, ask 4:00 PM again, and ACCEPT alternative "Haan, theek hai"
        s4_back = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Dr. Ananya Deshmukh, 4 baje", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert s4_back["booking_state"]["workflow_step"] == "offering_alternative"

        s5_acc = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Haan, theek hai.", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert s5_acc["booking_state"]["appointment_time"] == "05:30 PM"
        assert s5_acc["booking_state"]["workflow_step"] == "collecting_patient_name"
        assert "naam" in s5_acc["assistant_reply"].lower()

        # 6. Bare name reply (no "Mera naam ..." wrapper!) -> advances to collecting_contact
        s6_name = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Kavita Nair", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert s6_name["booking_state"]["patient_name"] == "Kavita Nair"
        assert s6_name["booking_state"]["workflow_step"] == "collecting_contact"
        assert "phone number" in s6_name["assistant_reply"].lower()
        assert "10-digit" not in s6_name["assistant_reply"].lower()
        assert "parts" not in s6_name["assistant_reply"].lower()

        # 7. Phone number -> prepares confirmation without repeating earlier steps
        s7_phone = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "9811223345", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert s7_phone["requires_confirmation"] is True
        assert s7_phone["booking_state"]["workflow_step"] == "awaiting_confirmation"
        assert s7_phone["pending_confirmation"]["time_slot"] == "05:30 PM"

        # 8. Decline confirmation -> nothing booked
        s8_no = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Nahi", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert s8_no["executed_action"] is None
        assert s8_no["booking_state"]["confirmation_status"] == "declined"

        # 9. Re-select 05:30 PM with preserved date/doctor + confirm -> commits DB & queue token
        s9_re = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": f"{work_iso} 5:30 ki book kar do", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert s9_re["requires_confirmation"] is True
        s10_ok = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Haan.", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert s10_ok["executed_action"]["status"] == "confirmed"
        assert s10_ok["executed_action"]["token_number"].startswith("A-")
        assert s10_ok["booking_state"]["workflow_step"] == "booking_confirmed"


def test_phase6_full_booked_day_and_sunday_natural_responses() -> None:
    """Verify natural Sunday/closed response and empty-availability day handling."""
    with TestClient(app) as client:
        # Find next Sunday and verify Dr. Ananya Deshmukh Sunday check returns natural spoken response
        sun = clinic_today("Asia/Kolkata") + timedelta(days=1)
        while sun.weekday() != 6:
            sun += timedelta(days=1)
        sid = _sid("sunday")
        res = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": f"Book Dr. Ananya Deshmukh on {sun.isoformat()} at 11:00 AM",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert res["intent"] == "appointment_booking"
        assert res["booking_state"]["slot_available"] is False
        assert sun.isoformat() not in res["assistant_reply"]

        # Book every slot on a fresh working day for Dr. Meera Joshi (id=3: Tue, Thu, Sat, Sun)
        work_d = clinic_today("Asia/Kolkata") + timedelta(days=14)
        while work_d.weekday() not in (1, 3, 5, 6):
            work_d += timedelta(days=1)
        work_iso = work_d.isoformat()
        for idx, slot in enumerate(STANDARD_SLOTS):
            r = client.post(
                "/api/appointments/confirm",
                json={
                    "doctor_id": 3,
                    "appointment_date": work_iso,
                    "time_slot": slot,
                    "patient_name": f"Test Patient {idx}",
                    "patient_phone": f"98765432{idx:02d}",
                    "visit_type": "OPD Consultation",
                    "confirmed_by_patient": True,
                },
            )
            assert r.status_code in (200, 201, 409)

        full_res = client.post(
            "/api/voice/turn",
            json={
                "session_id": _sid("full"),
                "message": f"Book Dr. Meera Joshi on {work_iso} at 11:00 AM",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert full_res["booking_state"]["slot_available"] is False
        assert "full" in full_res["assistant_reply"].lower() or "available" in full_res["assistant_reply"].lower()


def test_alternative_slot_accept_hinglish_confirm_phrase() -> None:
    """Replying 'Haan confirm kar do' during offering_alternative accepts the offered slot."""
    with TestClient(app) as client:
        mon = clinic_today("Asia/Kolkata") + timedelta(days=7)
        while mon.weekday() != 0:
            mon += timedelta(days=1)
        mon_iso = mon.isoformat()
        # Occupy 11:30 AM for Dr. Ananya Deshmukh (id=1)
        client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": 1,
                "appointment_date": mon_iso,
                "time_slot": "11:30 AM",
                "patient_name": "Existing Holder",
                "patient_phone": "9000011111",
                "visit_type": "OPD Consultation",
                "confirmed_by_patient": True,
            },
        )
        sid = _sid("alt-hinglish")
        r1 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": f"Book Dr. Ananya Deshmukh on {mon_iso} at 11:30 AM",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r1["booking_state"]["workflow_step"] == "offering_alternative"
        r2 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": "Haan confirm kar do",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r2["intent"] == "appointment_booking"
        assert r2["booking_state"]["workflow_step"] == "collecting_patient_name"
        assert r2["booking_state"]["appointment_time"] is not None
