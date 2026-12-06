"""Phase 7 comprehensive tests for multilingual greeting, fuzzy doctor match,
strict patient validation, returning patient lookup, queue/reference distinction,
natural Marathi pronunciation, and telephony caller ID handling.
"""

from __future__ import annotations

from datetime import timedelta
import uuid

from fastapi.testclient import TestClient

from app.main import app
from app.services.appointment_service import format_booking_reference
from app.services.llm_provider import clinic_today
from app.services.patient_validation import (
    validate_and_normalize_patient_name,
    validate_and_normalize_phone,
)
from app.services.reception_service import _format_spoken_date, _format_spoken_time
from app.services.tts_provider import render_spoken_text


def _sid(prefix: str = "p7") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _next_working_weekday_iso(min_days: int = 2) -> str:
    d = clinic_today("Asia/Kolkata") + timedelta(days=min_days)
    while d.weekday() == 6:  # Sunday off for Dr. Ananya & Dr. Rajesh
        d += timedelta(days=1)
    return d.isoformat()


def test_phase7_greeting_dynamic_clinic_and_multilingual_switching() -> None:
    """Verify clinic-configured greeting (no repeat loop) & seamless EN/HI/HG/MR switching."""
    with TestClient(app) as client:
        # Dynamic greeting endpoint strips demo tag cleanly and reads from SQLite Clinic
        g = client.get("/api/voice/greeting?language_code=en-IN")
        assert g.status_code == 200
        g_body = g.json()
        assert "Arogya Seva Polyclinic" in g_body["greeting_text"]
        assert "AI receptionist" in g_body["greeting_text"]

        sid = _sid("lang")
        # Turn 1 greeting identifies AI receptionist & clinic once
        t1 = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Hi", "language_code": "en-IN", "input_mode": "voice"},
        ).json()
        assert t1["intent"] == "greeting"
        assert "Arogya Seva Polyclinic" in t1["assistant_reply"]
        assert "AI receptionist" in t1["assistant_reply"]

        # Turn 2 repeated hello must NOT repeat full AI introduction
        t2 = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Hello", "language_code": "en-IN", "input_mode": "voice"},
        ).json()
        assert t2["intent"] == "greeting"
        assert "welcome to arogy" not in t2["assistant_reply"].lower()

        # Seamless automatic language adaptation (even when UI dropdown stays 'hinglish')
        s_switch = _sid("switch")
        r_hg = client.post(
            "/api/voice/turn",
            json={
                "session_id": s_switch,
                "message": "Hello, mujhe appointment book karni thi.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r_hg["detected_language"] == "Hinglish"
        assert r_hg["intent"] == "appointment_booking"

        r_mr = client.post(
            "/api/voice/turn",
            json={
                "session_id": s_switch,
                "message": "मला डॉक्टरांची अपॉइंटमेंट हवी आहे.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r_mr["detected_language"] == "Marathi"
        assert r_mr["speech_lang_code"] == "mr-IN"

        r_en = client.post(
            "/api/voice/turn",
            json={
                "session_id": s_switch,
                "message": "Can you tell me today's available slots?",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r_en["detected_language"] == "English"
        assert r_en["intent"] == "doctor_availability"
        assert r_en["speech_lang_code"] == "en-IN"


def test_phase7_marathi_natural_date_time_formatting() -> None:
    """Verify Marathi date/time uses native weekdays, months, and natural time (no English Wednesday/December/AM)."""
    # 2026-12-09 is a Wednesday in the future
    spoken_mr_date = _format_spoken_date("2026-12-09", "Marathi", "Asia/Kolkata")
    assert "बुधवारी" in spoken_mr_date
    assert "डिसेंबर" in spoken_mr_date
    assert "Wednesday" not in spoken_mr_date
    assert "December" not in spoken_mr_date

    spoken_mr_time = _format_spoken_time("10:30 AM", "Marathi")
    assert "सकाळी" in spoken_mr_time
    assert "साडेदहा" in spoken_mr_time
    assert "AM" not in spoken_mr_time

    # Backend TTS spoken normalizer also translates English weekday/month leakage in mr-IN
    rendered = render_spoken_text("Wednesday, 9 December, 10:30 AM", "mr-IN")
    assert "बुधवार" in rendered
    assert "डिसेंबर" in rendered


def test_phase7_doctor_matching_variants_and_fuzzy_confirmation() -> None:
    """Verify full name, first name, surname, fuzzy pronunciation, and ambiguous doctor handling."""
    with TestClient(app) as client:
        # Full name
        r_full = client.post(
            "/api/voice/turn",
            json={
                "session_id": _sid("doc-full"),
                "message": "Ananya Deshmukh se milna hai.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r_full["booking_state"]["selected_doctor_name"] == "Dr. Ananya Deshmukh"

        # First name
        r_first = client.post(
            "/api/voice/turn",
            json={
                "session_id": _sid("doc-first"),
                "message": "Dr. Ananya se milna hai.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r_first["booking_state"]["selected_doctor_name"] == "Dr. Ananya Deshmukh"

        # Surname only
        r_sur = client.post(
            "/api/voice/turn",
            json={
                "session_id": _sid("doc-sur"),
                "message": "Kulkarni ki appointment chahiye.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r_sur["booking_state"]["selected_doctor_name"] == "Dr. Rajesh Kulkarni"

        # Pronunciation variation ("Anaya") -> matches Dr. Ananya Deshmukh AND asks natural confirmation
        sid_fuz = _sid("doc-fuz")
        r_fuz1 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_fuz,
                "message": "Doctor Anaya ki appointment book karo.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r_fuz1["booking_state"]["selected_doctor_name"] == "Dr. Ananya Deshmukh"
        assert r_fuz1["booking_state"]["workflow_step"] == "confirming_doctor"
        assert "sahi hai" in r_fuz1["assistant_reply"].lower()

        r_fuz2 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_fuz,
                "message": "Haan sahi hai",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r_fuz2["booking_state"]["workflow_step"] == "selecting_date"

        # Ambiguous mention -> asks which doctor
        r_amb = client.post(
            "/api/voice/turn",
            json={
                "session_id": _sid("doc-amb"),
                "message": "Ananya ya Meera ki appointment chahiye",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r_amb["booking_state"]["selected_doctor_id"] is None
        assert "Ananya" in r_amb["assistant_reply"] and "Meera" in r_amb["assistant_reply"]


def test_phase7_one_shot_ambiguous_time_and_date_correction_context() -> None:
    """Verify one-shot parsing, ambiguous 12:30 clarification, nearest-later alternatives, and date switch."""
    with TestClient(app) as client:
        # 1. Ambiguous 12:30 asks dopahar vs raat without forgetting doctor or date (use working weekday so Sundays don't shortcut to off-day prompt)
        sid = _sid("ambtime")
        open_day = _next_working_weekday_iso(1)
        r1 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": f"Doctor Ananya Deshmukh ki {open_day} 12:30 ki appointment book karni hai.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r1["intent"] == "appointment_booking"
        assert r1["booking_state"]["selected_doctor_name"] == "Dr. Ananya Deshmukh"
        assert r1["booking_state"]["workflow_step"] == "clarifying_time"
        assert "dopahar" in r1["assistant_reply"].lower() and "raat" in r1["assistant_reply"].lower()

        # Clarify dopahar on a clean future working weekday -> checks DB & offers nearest later open slots when 12:30 unavailable
        work_iso = _next_working_weekday_iso(10)
        r2 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": f"{work_iso} dopahar",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r2["booking_state"]["appointment_date"] == work_iso
        assert r2["booking_state"]["workflow_step"] == "offering_alternative"
        # Nearest later slots after 12:30 PM are 05:30 PM / 06:00 PM (not fixed +30m)
        assert r2["booking_state"]["offered_alternative_slot"] == "05:30 PM"

        # 2. Mid-conversation date correction ("Kal ki" -> "Actually, Tuesday ki chahiye.")
        sid_corr = _sid("corr")
        client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_corr,
                "message": "Doctor Ananya ki appointment chahiye.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        )
        client.post(
            "/api/voice/turn",
            json={"session_id": sid_corr, "message": "Kal ki.", "language_code": "hinglish", "input_mode": "voice"},
        )
        r_tue = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_corr,
                "message": "Actually, Tuesday ki chahiye.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert r_tue["intent"] == "appointment_booking"
        assert r_tue["booking_state"]["selected_doctor_name"] == "Dr. Ananya Deshmukh"
        # Resolved to a Tuesday (weekday() == 1)
        from datetime import date as _date

        assert _date.fromisoformat(r_tue["booking_state"]["appointment_date"]).weekday() == 1


def test_phase7_strict_patient_validation_blocks_take_dot_and_incomplete_phone() -> None:
    """Ensure ASR junk like 'Take .' and partial mobile digits NEVER create pending or DB bookings."""
    assert validate_and_normalize_patient_name("Take .") is None
    assert validate_and_normalize_patient_name(".") is None
    assert validate_and_normalize_patient_name("Ok") is None
    assert validate_and_normalize_patient_name("राहुल पाटील") == "राहुल पाटील"
    assert validate_and_normalize_patient_name("Kavita Nair") == "Kavita Nair"
    assert validate_and_normalize_phone("+91 98765 43210") == "9876543210"
    assert validate_and_normalize_phone("98765") is None

    work_iso = _next_working_weekday_iso(3)
    with TestClient(app) as client:
        # Direct confirm API must reject 'Take .' cleanly with 400
        bad_api = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": 1,
                "appointment_date": work_iso,
                "time_slot": "10:00 AM",
                "patient_name": "Take .",
                "patient_phone": "9876543210",
                "visit_type": "OPD Consultation",
                "confirmed_by_patient": True,
            },
        )
        assert bad_api.status_code == 400

        # Voice workflow: ASR failure during name & phone collection keeps workflow on track cleanly
        sid = _sid("strict")
        t1 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": f"Book Dr. Ananya Deshmukh on {work_iso} at 10:30 AM",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert t1["booking_state"]["workflow_step"] == "collecting_patient_name"

        # Invalid ASR noise "Take ." must be rejected & re-ask ONLY name
        t_junk = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Take .", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert t_junk["intent"] == "appointment_booking"
        assert t_junk["booking_state"]["workflow_step"] == "collecting_patient_name"
        assert t_junk["booking_state"]["patient_name"] is None
        assert t_junk["requires_confirmation"] is False

        # Valid Hindi/Marathi name -> moves to collecting_contact
        t_name = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "राहुल पाटील", "language_code": "mr-IN", "input_mode": "voice"},
        ).json()
        assert t_name["booking_state"]["patient_name"] == "राहुल पाटील"
        assert t_name["booking_state"]["workflow_step"] == "collecting_contact"

        # Incomplete phone "98765" -> rejected & stays on collecting_contact
        t_short = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "98765", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert t_short["intent"] == "appointment_booking"
        assert t_short["booking_state"]["workflow_step"] == "collecting_contact"
        assert t_short["booking_state"]["patient_phone"] is None
        assert t_short["requires_confirmation"] is False

        # Valid +91 phone -> normalizes cleanly & asks confirmation
        t_ok_ph = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "+91 98234 56789", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert t_ok_ph["requires_confirmation"] is True
        assert t_ok_ph["pending_confirmation"]["patient_phone"] == "9823456789"


def test_phase7_returning_patient_lookup_security_and_token_vs_reference() -> None:
    """Verify verified lookup, unauthorized rejection, multiple appts, cancelled distinction, and token/ref clarity."""
    d1 = _next_working_weekday_iso(2)
    d2 = _next_working_weekday_iso(4)
    phone = "9899001122"
    with TestClient(app) as client:
        # Seed 2 appointments for Rahul Mane (+ 1 cancelled appointment for Priya Gore)
        b1 = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": 1,
                "appointment_date": d1,
                "time_slot": "11:00 AM",
                "patient_name": "Rahul Mane",
                "patient_phone": phone,
                "visit_type": "OPD Consultation",
                "confirmed_by_patient": True,
            },
        ).json()
        b2 = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": 2,
                "appointment_date": d2,
                "time_slot": "06:00 PM",
                "patient_name": "Rahul Mane",
                "patient_phone": phone,
                "visit_type": "OPD Consultation",
                "confirmed_by_patient": True,
            },
        ).json()

        cancel_phone = "9899003344"
        b_canc = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": 1,
                "appointment_date": d1,
                "time_slot": "12:00 PM",
                "patient_name": "Priya Gore",
                "patient_phone": cancel_phone,
                "visit_type": "OPD Consultation",
                "confirmed_by_patient": True,
            },
        ).json()
        client.post(
            f"/api/appointments/{b_canc['id']}/cancel",
            json={"confirmed_by_patient": True, "reason": "Test cancel"},
        )

        # 1. Unauthorized lookup with ONLY a name must NEVER disclose details
        sid_unauth = _sid("unauth")
        u1 = client.post(
            "/api/voice/turn",
            json={"session_id": sid_unauth, "message": "Meri appointment kab ki hai?", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert u1["intent"] == "appointment_lookup"
        u2 = client.post(
            "/api/voice/turn",
            json={"session_id": sid_unauth, "message": "Rahul Mane", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert "mobile number" in u2["assistant_reply"].lower()
        assert b1["token_number"] not in u2["assistant_reply"]

        # Wrong phone for Rahul Mane -> rejects verification
        u3 = client.post(
            "/api/voice/turn",
            json={"session_id": sid_unauth, "message": "9811111111", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert "verify" in u3["assistant_reply"].lower() or "nahi mila" in u3["assistant_reply"].lower()
        assert b1["token_number"] not in u3["assistant_reply"]

        # 2. Correct verification -> detects multiple upcoming appointments -> picks specific one -> shows token & ref
        sid_ok = _sid("lookup-ok")
        client.post(
            "/api/voice/turn",
            json={"session_id": sid_ok, "message": "Meri appointment kitne baje ki hai?", "language_code": "hinglish", "input_mode": "voice"},
        )
        client.post(
            "/api/voice/turn",
            json={"session_id": sid_ok, "message": "Rahul", "language_code": "hinglish", "input_mode": "voice"},
        )
        l_multi = client.post(
            "/api/voice/turn",
            json={"session_id": sid_ok, "message": phone, "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert "2" in l_multi["assistant_reply"]
        assert "Ananya Deshmukh" in l_multi["assistant_reply"] and "Rajesh Kulkarni" in l_multi["assistant_reply"]

        l_pick = client.post(
            "/api/voice/turn",
            json={"session_id": sid_ok, "message": "Dr. Ananya Deshmukh", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert b1["token_number"] in l_pick["assistant_reply"]
        assert format_booking_reference(b1["id"]) in l_pick["assistant_reply"]
        assert l_pick["appointment_reference"] == format_booking_reference(b1["id"])

        # 3. Queue token / batch vs booking reference distinction
        l_tok = client.post(
            "/api/voice/turn",
            json={"session_id": sid_ok, "message": "Mera token number batao", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert l_tok["intent"] == "queue_status"
        assert b1["token_number"] in l_tok["assistant_reply"]
        assert format_booking_reference(b1["id"]) in l_tok["assistant_reply"]

        l_ref = client.post(
            "/api/voice/turn",
            json={"session_id": sid_ok, "message": "Booking reference kya hai?", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert l_ref["intent"] == "appointment_lookup"
        assert format_booking_reference(b1["id"]) in l_ref["assistant_reply"]

        # 4. Cancelled appointment is reported honestly as cancelled, NOT active
        sid_canc = _sid("canc-lk")
        client.post(
            "/api/voice/turn",
            json={"session_id": sid_canc, "message": "Check my appointment", "language_code": "en-IN", "input_mode": "text"},
        )
        client.post(
            "/api/voice/turn",
            json={"session_id": sid_canc, "message": "Priya Gore", "language_code": "en-IN", "input_mode": "text"},
        )
        l_canc = client.post(
            "/api/voice/turn",
            json={"session_id": sid_canc, "message": cancel_phone, "language_code": "en-IN", "input_mode": "text"},
        ).json()
        assert "cancelled" in l_canc["assistant_reply"].lower()
        assert "no active upcoming" in l_canc["assistant_reply"].lower()

        # 5. ASR unclear noise during token lookup recovers without jumping into appointment_booking
        l_noise = client.post(
            "/api/voice/turn",
            json={"session_id": _sid("tok-noise"), "message": "Mera token number batao", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert l_noise["intent"] == "queue_status"
        l_noise_2 = client.post(
            "/api/voice/turn",
            json={"session_id": l_noise["session_id"], "message": "Take .", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert l_noise_2["intent"] == "queue_status"


def test_phase7_telephony_caller_id_vs_withheld_and_browser_mode() -> None:
    """Verify telephony caller ID confirmation, alternative number switch, withheld ID, and browser non-fabrication."""
    work_iso = _next_working_weekday_iso(15)
    with TestClient(app) as client:
        avail = client.get(f"/api/appointments/availability?date={work_iso}").json()
        dr_ananya = next(d for d in avail["doctors"] if d["id"] == 1)
        s1_slot, s2_slot, s3_slot = dr_ananya["available_slots"][0], dr_ananya["available_slots"][1], dr_ananya["available_slots"][2]

        # 1. Trusted Caller ID present -> asks yes/no, confirms using masked caller number without re-typing digits
        call_ok = f"cid-ok-{uuid.uuid4().hex[:6]}"
        inb = client.post(
            "/api/telephony/inbound",
            json={"call_id": call_ok, "caller_number": "+919876501122", "called_number": "+919000000100"},
        )
        assert inb.status_code == 200
        inb_data = inb.json()
        assert inb_data["caller_id_verified"] is True
        assert inb_data["caller_number_masked"] == "***1122"
        assert "Arogya Seva Polyclinic" in inb_data["greeting_message"]

        tel_sid = inb_data["session_id"]
        client.post(
            "/api/voice/turn",
            json={
                "session_id": tel_sid,
                "message": f"Book Dr. Ananya Deshmukh on {work_iso} at {s1_slot}, my name is Neha Kulkarni",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        )

        # Clean one-shot turn on fresh verified call session:
        call_ok2 = f"cid2-{uuid.uuid4().hex[:6]}"
        inb2 = client.post(
            "/api/telephony/inbound",
            json={"call_id": call_ok2, "caller_number": "+919876502233", "called_number": "+919000000100"},
        ).json()
        tel_sid2 = inb2["session_id"]
        c_turn = client.post(
            "/api/voice/turn",
            json={
                "session_id": tel_sid2,
                "message": f"Book Dr. Ananya Deshmukh on {work_iso} at {s2_slot}",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert c_turn["caller_id_verified"] is True
        assert c_turn["caller_id_masked"] == "***2233"

        c_name = client.post(
            "/api/voice/turn",
            json={"session_id": tel_sid2, "message": "Neha Kulkarni", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert c_name["booking_state"]["workflow_step"] == "confirming_caller_id"
        assert "***2233" in c_name["assistant_reply"]
        assert "9876502233" not in c_name["assistant_reply"]

        # Patient says yes -> books using provider caller number without asking them to repeat digits
        c_yes = client.post(
            "/api/voice/turn",
            json={"session_id": tel_sid2, "message": "Haan isi number par", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert c_yes["requires_confirmation"] is True
        assert c_yes["pending_confirmation"]["patient_phone"] == "9876502233"
        assert "***2233" in c_yes["assistant_reply"]

        # 2. Patient declines caller ID -> asks for alternative number
        call_alt = f"cidalt-{uuid.uuid4().hex[:6]}"
        tel_alt = client.post(
            "/api/telephony/inbound",
            json={"call_id": call_alt, "caller_number": "+919876503344", "called_number": "+919000000100"},
        ).json()["session_id"]
        client.post(
            "/api/voice/turn",
            json={
                "session_id": tel_alt,
                "message": f"Book Dr. Ananya Deshmukh on {work_iso} at {s3_slot}",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        )
        client.post(
            "/api/voice/turn",
            json={"session_id": tel_alt, "message": "Amit Joshi", "language_code": "hinglish", "input_mode": "voice"},
        )
        alt_no = client.post(
            "/api/voice/turn",
            json={"session_id": tel_alt, "message": "Nahi", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert alt_no["booking_state"]["workflow_step"] == "collecting_contact"
        assert "mobile number" in alt_no["assistant_reply"].lower()

        # 3. Withheld caller ID -> never fabricates number, asks directly
        call_wh = f"cidwh-{uuid.uuid4().hex[:6]}"
        inb_wh = client.post(
            "/api/telephony/inbound",
            json={"call_id": call_wh, "caller_number": "anonymous", "called_number": "+919000000100"},
        ).json()
        assert inb_wh["caller_id_verified"] is False
        assert inb_wh["caller_id_status"] == "withheld"

        # 4. Browser session without telephony -> caller_id_verified stays False
        br_res = client.post(
            "/api/voice/turn",
            json={"session_id": _sid("browser"), "message": "Hi", "language_code": "en-IN", "input_mode": "voice"},
        ).json()
        assert br_res["caller_id_verified"] is False
        assert br_res["caller_id_masked"] is None
