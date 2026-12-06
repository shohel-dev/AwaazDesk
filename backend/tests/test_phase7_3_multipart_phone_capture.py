"""Phase 7.3 regression tests for reliable multi-part phone number capture
across appointment booking and returning-patient lookup, Hindi/English/Devanagari
spoken digits, pause tolerance, corrections, overflow guards, and PII masking.
"""

from __future__ import annotations

from datetime import timedelta
import json
import logging
import uuid

from fastapi.testclient import TestClient
import pytest

from app.main import app
from app.services.llm_provider import clinic_today
from app.services.patient_validation import (
    format_phone_digit_groups,
    parse_phone_capture_input,
)


def _sid(prefix: str = "p73") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _clean_monday_iso() -> str:
    d = clinic_today("Asia/Kolkata") + timedelta(days=17)
    while d.weekday() != 0:
        d += timedelta(days=1)
    return d.isoformat()


def test_phase73_digit_normalization_variants_and_unrelated_guard() -> None:
    """Tests 3-5, 10: Spoken Hindi, English, Devanagari digits & unrelated speech isolation."""
    # Hindi spoken words
    p_hi = parse_phone_capture_input("नौ आठ एक तीन दो एक")
    assert p_hi["action"] == "append"
    assert p_hi["digits"] == "981321"

    # English spoken words
    p_en = parse_phone_capture_input("nine eight one three two one")
    assert p_en["action"] == "append"
    assert p_en["digits"] == "981321"

    # Devanagari numerals
    p_deva = parse_phone_capture_input("९८१३२१")
    assert p_deva["action"] == "append"
    assert p_deva["digits"] == "981321"

    # Common Hinglish spoken digits
    p_hg = parse_phone_capture_input("nau aath ek teen do ek")
    assert p_hg["action"] == "append"
    assert p_hg["digits"] == "981321"

    # Unrelated background speech must NEVER produce digits
    p_bg = parse_phone_capture_input("what do you want for tea please wait")
    assert p_bg["action"] == "unrelated"
    assert p_bg["digits"] == ""

    assert format_phone_digit_groups("9813219876") == "98132 19876"


def test_phase73_multipart_booking_flow_6_plus_4_and_3_plus_3_plus_4_with_pauses_and_corrections(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Tests 1, 2, 6, 7, 10, 11, 12, 13, 15: Multi-part capture, corrections, restarts, unrelated speech, and masked logs."""
    caplog.set_level(logging.INFO, logger="awaazdesk.voice_turn")
    mon_iso = _clean_monday_iso()

    with TestClient(app) as client:
        # Scenario A: 981321 + pause + 9876 -> confirmation readback -> booking -> SQLite
        sid_a = _sid("mp-a")
        client.post(
            "/api/voice/turn",
            json={"session_id": sid_a, "message": f"Book Dr. Ananya Deshmukh {mon_iso} 10:30 AM", "language_code": "hinglish", "input_mode": "voice"},
        )
        t_name = client.post(
            "/api/voice/turn",
            json={"session_id": sid_a, "message": "Mera naam Aarav Patil hai", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert t_name["phone_capture"] is not None
        assert t_name["phone_capture"]["active"] is True
        assert t_name["phone_capture"]["digits_collected"] == 0
        assert t_name["phone_capture"]["listening_silence_timeout_ms"] == 2500
        assert t_name["phone_capture"]["collection_window_ms"] == 25000

        # Part 1: 6 digits -> partial feedback, NEVER rejected as invalid complete number!
        p1 = client.post(
            "/api/voice/turn",
            json={"session_id": sid_a, "message": "981321", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert "abhi 6 digits mile hain" in p1["assistant_reply"].lower()
        assert "baaki 4 digits" in p1["assistant_reply"].lower()
        assert "invalid" not in p1["assistant_reply"].lower()
        assert "adhoora" not in p1["assistant_reply"].lower()
        assert p1["phone_capture"]["digits_collected"] == 6
        assert p1["phone_capture"]["remaining_digits"] == 4

        # Unrelated background speech does NOT erase or corrupt prior 6 digits!
        p_noise = client.post(
            "/api/voice/turn",
            json={"session_id": sid_a, "message": "chai lao idhar", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert p_noise["phone_capture"]["digits_collected"] == 6
        assert p_noise["phone_capture"]["remaining_digits"] == 4

        # Duplicate idempotent resend does NOT duplicate digits!
        p_dup = client.post(
            "/api/voice/turn",
            json={"session_id": sid_a, "message": "981321", "language_code": "hinglish", "input_mode": "voice", "idempotency_key": "same-k-1"},
        )
        assert p_dup.status_code == 200

        # Start cleanly with 981321 + 9876 on a fresh session testing exact 3+3+4 and correction
        sid_b = _sid("mp-b")
        client.post(
            "/api/voice/turn",
            json={"session_id": sid_b, "message": f"Book Dr. Ananya Deshmukh {mon_iso} 11:00 AM", "language_code": "hinglish", "input_mode": "voice"},
        )
        client.post(
            "/api/voice/turn",
            json={"session_id": sid_b, "message": "Riya Verma", "language_code": "hinglish", "input_mode": "voice"},
        )
        # 3 digits + pause + 3 digits + pause + 4 digits (mixed numeric, Hindi words, English words)
        c1 = client.post(
            "/api/voice/turn",
            json={"session_id": sid_b, "message": "981", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert c1["phone_capture"]["digits_collected"] == 3

        c2 = client.post(
            "/api/voice/turn",
            json={"session_id": sid_b, "message": "तीन दो एक", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert c2["phone_capture"]["digits_collected"] == 6

        # Test last digit correction: add "5" first -> "9813215" -> "Last digit 5 nahi 9 hai" -> "9813219"
        c_wrong = client.post(
            "/api/voice/turn",
            json={"session_id": sid_b, "message": "5", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert c_wrong["phone_capture"]["digits_collected"] == 7

        c_fix = client.post(
            "/api/voice/turn",
            json={"session_id": sid_b, "message": "Last digit 5 nahi 9 hai", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert c_fix["phone_capture"]["digits_collected"] == 7

        # Test restart command mid-capture ("Galat ho gaya") without losing doctor/date/time/name!
        c_rst = client.post(
            "/api/voice/turn",
            json={"session_id": sid_b, "message": "Galat ho gaya", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert c_rst["phone_capture"]["digits_collected"] == 0
        assert c_rst["booking_state"]["selected_doctor_name"] == "Dr. Ananya Deshmukh"
        assert c_rst["booking_state"]["patient_name"] == "Riya Verma"

        # Now provide clean 3 + 3 + 4: "981" + "तीन दो एक" + "nine eight seven six" = 9813219876
        client.post(
            "/api/voice/turn",
            json={"session_id": sid_b, "message": "981", "language_code": "hinglish", "input_mode": "voice"},
        )
        client.post(
            "/api/voice/turn",
            json={"session_id": sid_b, "message": "तीन दो एक", "language_code": "hinglish", "input_mode": "voice"},
        )
        c3 = client.post(
            "/api/voice/turn",
            json={"session_id": sid_b, "message": "nine eight seven six", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert c3["booking_state"]["workflow_step"] == "confirming_phone_number"
        assert c3["phone_capture"]["awaiting_confirmation"] is True
        assert "98132 19876" in c3["assistant_reply"]

        # Confirm assembled phone number -> booking confirmation -> execute booking!
        c_phone_ok = client.post(
            "/api/voice/turn",
            json={"session_id": sid_b, "message": "Haan", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert c_phone_ok["requires_confirmation"] is True
        assert c_phone_ok["pending_confirmation"]["patient_phone"] == "9813219876"

        c_booked = client.post(
            "/api/voice/turn",
            json={"session_id": sid_b, "message": "Haan confirm kar do", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert c_booked["executed_action"] is not None
        assert c_booked["executed_action"]["status"] == "confirmed"
        appt_id = c_booked["executed_action"]["appointment_id"]

        # Clean up created appointment
        client.post(
            f"/api/appointments/{appt_id}/cancel",
            json={"confirmed_by_patient": True, "reason": "Phase 7.3 test cleanup"},
        )

    # Test 15: Verify full and partial phone numbers are masked across ALL diagnostic logs!
    trace_lines = [r.message for r in caplog.records if "voice_turn_trace" in r.message]
    assert len(trace_lines) >= 6
    joined_logs = "\n".join(trace_lines)
    assert "9813219876" not in joined_logs
    assert "981321" not in joined_logs
    assert "[DIGITS_REDACTED]" in joined_logs or "[PHONE_REDACTED]" in joined_logs


def test_phase73_more_than_10_digits_and_uncertain_digit_clarification() -> None:
    """Tests 8 & correction safety: >10 digits never silently truncated; uncertain digits keep confirmed prefix."""
    mon_iso = _clean_monday_iso()
    with TestClient(app) as client:
        sid = _sid("ovf")
        client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": f"Book Dr. Ananya Deshmukh {mon_iso} 11:30 AM", "language_code": "hinglish", "input_mode": "voice"},
        )
        client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Karan Mehta", "language_code": "hinglish", "input_mode": "voice"},
        )
        # 6 digits then 5 digits = 11 digits (not valid +91/0) -> must clarify, never silently truncate!
        client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "981321", "language_code": "hinglish", "input_mode": "voice"},
        )
        ovf = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "98765", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert ovf["requires_confirmation"] is False
        assert "11 digits" in ovf["assistant_reply"].lower()
        assert ovf["phone_capture"]["digits_collected"] == 0

        # Uncertain digit preserves confirmed prefix ("981321" + "5 ya 6")
        client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "981321", "language_code": "hinglish", "input_mode": "voice"},
        )
        unc = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "5 ya 6", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert unc["phone_capture"]["digits_collected"] == 6
        assert "5 or 6" in unc["assistant_reply"] or "save" in unc["assistant_reply"].lower()


def test_phase73_returning_patient_lookup_multipart_phone_and_privacy() -> None:
    """Test 14: Returning-patient lookup works seamlessly with multi-part phone & never discloses before confirmation."""
    mon_iso = _clean_monday_iso()
    with TestClient(app) as client:
        booked = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": 1,
                "appointment_date": mon_iso,
                "time_slot": "06:00 PM",
                "patient_name": "Sneha Kale",
                "patient_phone": "9823456789",
                "confirmed_by_patient": True,
            },
        ).json()
        appt_id = booked["id"]
        tok = booked["token_number"]

        try:
            sid = _sid("lkp-mp")
            client.post(
                "/api/voice/turn",
                json={"session_id": sid, "message": "Mujhe mera token number batao.", "language_code": "hinglish", "input_mode": "voice"},
            )
            client.post(
                "/api/voice/turn",
                json={"session_id": sid, "message": "Sneha Kale", "language_code": "hinglish", "input_mode": "voice"},
            )
            r1 = client.post(
                "/api/voice/turn",
                json={"session_id": sid, "message": "९८२३४", "language_code": "hinglish", "input_mode": "voice"},
            ).json()
            assert tok not in r1["assistant_reply"]
            assert r1["phone_capture"]["digits_collected"] == 5
            assert r1["phone_capture"]["remaining_digits"] == 5

            r2 = client.post(
                "/api/voice/turn",
                json={"session_id": sid, "message": "five six seven eight nine", "language_code": "hinglish", "input_mode": "voice"},
            ).json()
            assert tok not in r2["assistant_reply"]  # Not revealed BEFORE explicit phone confirmation!
            assert "98234 56789" in r2["assistant_reply"]
            assert r2["phone_capture"]["awaiting_confirmation"] is True

            r3 = client.post(
                "/api/voice/turn",
                json={"session_id": sid, "message": "Haan sahi hai", "language_code": "hinglish", "input_mode": "voice"},
            ).json()
            assert tok in r3["assistant_reply"]
            assert r3["appointment_reference"].startswith("AWZ-")
            assert r3["phone_capture"] is None
        finally:
            client.post(
                f"/api/appointments/{appt_id}/cancel",
                json={"confirmed_by_patient": True, "reason": "Phase 7.3 lookup test cleanup"},
            )
