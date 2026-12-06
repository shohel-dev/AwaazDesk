"""Phase 7.1 regression tests for Hindi/Hinglish/Marathi date & time parsing,
booking state transitions, database-driven slot re-queries, language consistency,
and structured PII-safe debug logging using 2026-12-05 as test reference date.
"""

from __future__ import annotations

from datetime import date
import json
import logging
import uuid

from fastapi.testclient import TestClient
import pytest

from app.main import app
import app.services.appointment_service as appt_svc
import app.services.llm_provider as llm_mod
import app.services.reception_service as rec_mod


def _sid(prefix: str = "p71") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@pytest.fixture
def ref_dec_5_2026(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fix clinic_today ONLY in test fixture to 2026-12-05 (Saturday IST).
    Sunday=2026-12-06, Monday=2026-12-07, Tuesday=2026-12-08, Wednesday=2026-12-09.
    """
    fixed_today = lambda clinic_timezone="Asia/Kolkata": date(2026, 12, 5)
    monkeypatch.setattr(llm_mod, "clinic_today", fixed_today)
    monkeypatch.setattr(rec_mod, "clinic_today", fixed_today)
    monkeypatch.setattr(appt_svc, "clinic_today", fixed_today)


def test_phase71_hindi_marathi_hinglish_date_and_time_variants(ref_dec_5_2026: None) -> None:
    """Verify Hindi, Marathi, and code-mixed calendar dates, weekdays, and time expressions."""
    with TestClient(app) as client:
        # 1. Standalone "मुझे 9 दिसंबर।" in Hindi (hi-IN) extracts 2026-12-09 cleanly (never generic unknown)
        r_date = client.post(
            "/api/voice/turn",
            json={"session_id": _sid(), "message": "मुझे 9 दिसंबर।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert r_date["intent"] == "appointment_booking"
        assert r_date["detected_language"] == "Hindi"
        assert r_date["booking_state"]["appointment_date"] == "2026-12-09"
        assert r_date["booking_state"]["workflow_step"] == "selecting_doctor"
        assert "दिसंबर" in r_date["assistant_reply"]

        # 2. "9 दिसंबर की अपॉइंटमेंट चाहिए 12 बजे की।" -> bare 12 asks AM/PM clarification in Hindi
        r_12 = client.post(
            "/api/voice/turn",
            json={
                "session_id": _sid(),
                "message": "Dr. Ananya Deshmukh की 9 दिसंबर की अपॉइंटमेंट चाहिए 12 बजे की।",
                "language_code": "hi-IN",
                "input_mode": "voice",
            },
        ).json()
        assert r_12["detected_language"] == "Hindi"
        assert r_12["booking_state"]["appointment_date"] == "2026-12-09"
        assert r_12["booking_state"]["workflow_step"] == "clarifying_time"
        assert r_12["requires_confirmation"] is False

        # 3. "ट्यूसडे की अपॉइंटमेंट बुक करो।" -> 2026-12-08
        r_tue = client.post(
            "/api/voice/turn",
            json={"session_id": _sid(), "message": "Dr. Ananya Deshmukh ट्यूसडे की अपॉइंटमेंट बुक करो।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert r_tue["booking_state"]["appointment_date"] == "2026-12-08"
        assert r_tue["booking_state"]["workflow_step"] == "selecting_time"

        # 4. "मंडे की अपॉइंटमेंट बुक करो 6 बजे की।" -> 2026-12-07 + 06:00 PM
        r_mon6 = client.post(
            "/api/voice/turn",
            json={"session_id": _sid(), "message": "Dr. Ananya Deshmukh मंडे की अपॉइंटमेंट बुक करो 6 बजे की।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert r_mon6["booking_state"]["appointment_date"] == "2026-12-07"
        assert r_mon6["booking_state"]["appointment_time"] == "06:00 PM"

        # 5. "सात तारीख के मंडे की अपॉइंटमेंट बुक करो।" -> 2026-12-07
        r_7mon = client.post(
            "/api/voice/turn",
            json={"session_id": _sid(), "message": "Dr. Ananya Deshmukh सात तारीख के मंडे की अपॉइंटमेंट बुक करो।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert r_7mon["booking_state"]["appointment_date"] == "2026-12-07"
        assert r_7mon["booking_state"]["workflow_step"] == "selecting_time"

        # 6. Conflicting weekday + date ("9 तारीख के मंडे") asks clarification cleanly instead of picking one
        r_conf = client.post(
            "/api/voice/turn",
            json={"session_id": _sid(), "message": "Dr. Ananya Deshmukh 9 तारीख के मंडे की अपॉइंटमेंट बुक करो।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert r_conf["booking_state"]["workflow_step"] == "clarifying_date"
        assert "9 दिसंबर" in r_conf["assistant_reply"] and "7 दिसंबर" in r_conf["assistant_reply"]

        # 7. Time variants: सुबह साढ़े दस बजे -> 10:30 AM; सुबह 12 बजे -> clarifying_time; दोपहर 12 बजे -> 12:00 PM
        r_1030 = client.post(
            "/api/voice/turn",
            json={"session_id": _sid(), "message": "Dr. Ananya Deshmukh 9 दिसंबर सुबह साढ़े दस बजे।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert r_1030["booking_state"]["appointment_time"] == "10:30 AM"
        assert r_1030["booking_state"]["workflow_step"] == "collecting_patient_name"

        r_subah12 = client.post(
            "/api/voice/turn",
            json={"session_id": _sid(), "message": "Dr. Ananya Deshmukh 9 दिसंबर सुबह 12 बजे।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert r_subah12["booking_state"]["workflow_step"] == "clarifying_time"
        assert r_subah12["booking_state"]["appointment_time"] is None
        assert "noon" in r_subah12["assistant_reply"].lower() or "दोपहर" in r_subah12["assistant_reply"]

        r_dop12 = client.post(
            "/api/voice/turn",
            json={"session_id": _sid(), "message": "Dr. Ananya Deshmukh 9 दिसंबर दोपहर 12 बजे।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert r_dop12["booking_state"]["appointment_time"] == "12:00 PM"
        assert r_dop12["booking_state"]["workflow_step"] == "collecting_patient_name"

        # 8. Incomplete time "सुबह साढ़े" asks to repeat complete time cleanly without losing doctor/date
        r_inc = client.post(
            "/api/voice/turn",
            json={"session_id": _sid(), "message": "Dr. Ananya Deshmukh 9 दिसंबर सुबह साढ़े।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert r_inc["booking_state"]["selected_doctor_name"] == "Dr. Ananya Deshmukh"
        assert r_inc["booking_state"]["appointment_date"] == "2026-12-09"
        assert r_inc["booking_state"]["workflow_step"] == "selecting_time"
        assert r_inc["booking_state"]["appointment_time"] is None

        # 9. Marathi weekday & calendar date + natural Marathi response (verify compound साडेदहा -> 10:30 AM directly & booking slot cleanly)
        from app.services.llm_provider import _extract_time_details
        assert _extract_time_details("डॉक्टर अनन्या देशमुख मंगळवार, ८ डिसेंबर सकाळी साडेदहा वाजता अपॉइंटमेंट पाहिजे.")[0] == "10:30 AM"

        r_mr = client.post(
            "/api/voice/turn",
            json={"session_id": _sid(), "message": "डॉक्टर अनन्या देशमुख मंगळवार, ८ डिसेंबर संध्याकाळी साडेसात वाजता अपॉइंटमेंट पाहिजे.", "language_code": "mr-IN", "input_mode": "voice"},
        ).json()
        assert r_mr["detected_language"] == "Marathi"
        assert r_mr["booking_state"]["appointment_date"] == "2026-12-08"
        assert r_mr["booking_state"]["appointment_time"] == "07:30 PM"

        # 10. Hinglish date-switch + slot selection Scenarios C, D, E
        s_scen = _sid("scen")
        c1 = client.post(
            "/api/voice/turn",
            json={"session_id": s_scen, "message": "Dr. Ananya Deshmukh Monday appointment chahiye", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert c1["booking_state"]["appointment_date"] == "2026-12-07"
        assert c1["booking_state"]["workflow_step"] == "selecting_time"

        # Scenario C: "6 बजे बुक करो।" after Monday slots shown -> selects 06:00 PM cleanly
        c2 = client.post(
            "/api/voice/turn",
            json={"session_id": s_scen, "message": "6 बजे बुक करो।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert c2["booking_state"]["appointment_date"] == "2026-12-07"
        assert c2["booking_state"]["appointment_time"] == "06:00 PM"
        assert c2["booking_state"]["workflow_step"] == "collecting_patient_name"

        # Explicit mid-flow date switch: "मुझे तारीख बदलकर 9 दिसंबर करनी है।"
        c3 = client.post(
            "/api/voice/turn",
            json={"session_id": s_scen, "message": "मुझे तारीख बदलकर 9 दिसंबर करनी है।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert c3["intent"] == "appointment_booking"
        assert c3["detected_language"] == "Hindi"
        assert c3["booking_state"]["selected_doctor_name"] == "Dr. Ananya Deshmukh"
        assert c3["booking_state"]["appointment_date"] == "2026-12-09"
        assert c3["booking_state"]["workflow_step"] == "selecting_time"
        assert "9 दिसंबर" in c3["assistant_reply"]
        assert "7 दिसंबर" not in c3["assistant_reply"]  # Never repeat stale Monday 7 Dec slots!


def test_phase71_exact_failing_conversation_reproduction_and_debug_logging(
    ref_dec_5_2026: None, caplog: pytest.LogCaptureFixture
) -> None:
    """Reproduce the exact multi-turn voice failure sequence end-to-end and verify structured PII-safe logs."""
    caplog.set_level(logging.INFO, logger="awaazdesk.voice_turn")
    sid = _sid("repro")

    with TestClient(app) as client:
        # Turn 0: Doctor + Monday selected in Hindi mode
        t0 = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Dr. Ananya Deshmukh Monday appointment chahiye", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert t0["booking_state"]["appointment_date"] == "2026-12-07"
        assert t0["booking_state"]["workflow_step"] == "selecting_time"

        # Turn 1: "मुझे 9 दिसंबर।" in Hindi UI mode -> updates to 2026-12-09 in Hindi, shows 9 Dec slots
        t1 = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "मुझे 9 दिसंबर।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert t1["intent"] == "appointment_booking"
        assert t1["detected_language"] == "Hindi"
        assert t1["booking_state"]["selected_doctor_name"] == "Dr. Ananya Deshmukh"
        assert t1["booking_state"]["appointment_date"] == "2026-12-09"
        assert t1["booking_state"]["workflow_step"] == "selecting_time"
        assert "9 दिसंबर" in t1["assistant_reply"]
        assert "7 दिसंबर" not in t1["assistant_reply"]

        # Turn 2: "मुझे 9 दिसंबर की अपॉइंटमेंट चाहिए 12:00 बजे की।" -> preserves 2026-12-09 & clarifies 12:00 AM/PM
        t2 = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "मुझे 9 दिसंबर की अपॉइंटमेंट चाहिए 12:00 बजे की।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert t2["detected_language"] == "Hindi"
        assert t2["booking_state"]["appointment_date"] == "2026-12-09"
        assert t2["booking_state"]["workflow_step"] == "clarifying_time"
        assert t2["requires_confirmation"] is False

        # Turn 3: "ट्यूसडे की अपॉइंटमेंट बुक करो सुबह 12:00 बजे की।" -> switches to Tuesday 2026-12-08 & clarifies morning 12
        t3 = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "ट्यूसडे की अपॉइंटमेंट बुक करो सुबह 12:00 बजे की।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert t3["detected_language"] == "Hindi"
        assert t3["booking_state"]["appointment_date"] == "2026-12-08"
        assert t3["booking_state"]["workflow_step"] == "clarifying_time"
        assert t3["executed_action"] is None

        # Turn 4: "अपॉइंटमेंट बुक करो 6:00 बजे की।" -> binds 06:00 PM to Tuesday 2026-12-08 and advances!
        t4 = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "अपॉइंटमेंट बुक करो 6:00 बजे की।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert t4["detected_language"] == "Hindi"
        assert t4["booking_state"]["appointment_date"] == "2026-12-08"
        assert t4["booking_state"]["appointment_time"] == "06:00 PM"
        assert t4["booking_state"]["workflow_step"] == "collecting_patient_name"
        assert "8 दिसंबर" in t4["assistant_reply"]

        # Turn 5: "तारीख मंडे की अपॉइंटमेंट बुक करो 6:00 बजे की।" -> switches to Monday 2026-12-07 + 06:00 PM!
        t5 = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "तारीख मंडे की अपॉइंटमेंट बुक करो 6:00 बजे की।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert t5["booking_state"]["appointment_date"] == "2026-12-07"
        assert t5["booking_state"]["appointment_time"] == "06:00 PM"
        assert "7 दिसंबर" in t5["assistant_reply"]

        # Turn 6: "सात तारीख के मंडे की अपॉइंटमेंट बुक करो।" -> stays cleanly on Monday 2026-12-07 (NO false name-error loop!)
        t6 = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "सात तारीख के मंडे की अपॉइंटमेंट बुक करो।", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert t6["booking_state"]["appointment_date"] == "2026-12-07"
        assert "साफ समझ नहीं आया" not in t6["assistant_reply"]
        assert t6["executed_action"] is None

        # Complete booking ONLY after valid name + mobile + explicit confirmation
        t_name = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "रोहित कुलकर्णी", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert t_name["booking_state"]["workflow_step"] == "collecting_contact"

        t_phone = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "9822001122", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert t_phone["requires_confirmation"] is True

        t_done = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "हाँ बुक करें", "language_code": "hi-IN", "input_mode": "voice"},
        ).json()
        assert t_done["executed_action"]["status"] == "confirmed"
        assert t_done["executed_action"]["appointment_date"] == "2026-12-07"
        assert t_done["executed_action"]["time_slot"] == "06:00 PM"

    # Verify structured debug logs emitted required keys and masked PII (no raw phone/name leaked!)
    trace_records = [
        json.loads(rec.message.split("voice_turn_trace ", 1)[1])
        for rec in caplog.records
        if "voice_turn_trace " in rec.message
    ]
    assert len(trace_records) >= 9
    required_keys = {
        "session_id", "raw_transcript", "normalized_transcript", "detected_language",
        "detected_intent", "extracted_doctor", "extracted_date", "extracted_time",
        "date_confidence", "time_confidence", "workflow_step_before", "workflow_step_after",
        "selected_date", "selected_time", "available_slots", "clarification_reason",
    }
    assert required_keys <= set(trace_records[0].keys())
    all_log_text = "\n".join(rec.message for rec in caplog.records)
    assert "9822001122" not in all_log_text
    assert "रोहित कुलकर्णी" not in all_log_text
