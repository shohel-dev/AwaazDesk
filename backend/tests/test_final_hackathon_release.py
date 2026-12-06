"""Final Hackathon Release regression tests for P0 confirmation, time parsing,
Hinglish consistency, natural conversations, demo reset, and Section 12 E2E script.
"""

from __future__ import annotations

from datetime import timedelta
import re
import uuid

from fastapi.testclient import TestClient
import pytest

from app.main import app
from app.services.llm_provider import clinic_today


def _sid(prefix: str = "rel") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _next_working_day(min_days: int = 1) -> str:
    d = clinic_today("Asia/Kolkata") + timedelta(days=min_days)
    while d.weekday() == 6:
        d += timedelta(days=1)
    return d.isoformat()


def _create_pending_booking_session(
    client: TestClient,
    *,
    sid: str,
    language_code: str = "hinglish",
    patient_name: str = "Vikram Verma",
    phone: str = "9820112233",
    time_slot: str = "05:30 PM",
) -> None:
    target_date = _next_working_day(2)
    r1 = client.post(
        "/api/voice/turn",
        json={
            "session_id": sid,
            "message": f"Book Dr. Ananya Deshmukh on {target_date} at {time_slot}",
            "language_code": language_code,
            "input_mode": "voice",
        },
    )
    assert r1.status_code == 200
    r2 = client.post(
        "/api/voice/turn",
        json={
            "session_id": sid,
            "message": patient_name,
            "language_code": language_code,
            "input_mode": "voice",
        },
    )
    assert r2.status_code == 200
    r3 = client.post(
        "/api/voice/turn",
        json={
            "session_id": sid,
            "message": phone,
            "language_code": language_code,
            "input_mode": "voice",
        },
    )
    assert r3.status_code == 200
    body = r3.json()
    if body["booking_state"]["workflow_step"] == "confirming_phone_number":
        confirm_phone = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": "Yes" if language_code == "en-IN" else "Haan",
                "language_code": language_code,
                "input_mode": "voice",
            },
        )
        assert confirm_phone.status_code == 200
        body = confirm_phone.json()
    assert body["requires_confirmation"] is True
    assert body["pending_confirmation"] is not None
    assert body["booking_state"]["workflow_step"] == "awaiting_confirmation"


@pytest.mark.parametrize(
    ("lang_code", "phrase"),
    [
        ("en-IN", "Confirm"),
        ("en-IN", "Yes"),
        ("en-IN", "Yes, confirm it"),
        ("en-IN", "Book it"),
        ("en-IN", "Go ahead"),
        ("en-IN", "Sure"),
        ("hinglish", "Haan"),
        ("hinglish", "Haan confirm kar do"),
        ("hinglish", "Confirm kar do"),
        ("hinglish", "Book kar do"),
        ("hinglish", "Pakka kar do"),
        ("hinglish", "Haan ji"),
        ("hinglish", "Bilkul"),
        ("hinglish", "Theek hai, kar do"),
        ("hi-IN", "हाँ"),
        ("hi-IN", "हाँ कन्फर्म कर दो"),
        ("hi-IN", "कन्फर्म कर दो।"),
        ("hi-IN", "बुक कर दो"),
        ("hi-IN", "पक्का कर दो"),
        ("hi-IN", "जी हाँ"),
        ("hi-IN", "ठीक है, कर दो"),
        ("hi-IN", "दो"),
        ("hi-IN", "तो कन्फर्म कर दो।"),
        ("mr-IN", "हो"),
        ("mr-IN", "हो बुक करा"),
        ("mr-IN", "कन्फर्म करा"),
        ("mr-IN", "नक्की करा"),
    ],
)
def test_confirmation_phrases_commit_booking_and_repeat_is_idempotent(
    lang_code: str, phrase: str
) -> None:
    """Every documented confirmation phrase (incl. clipped Hindi ASR) commits once cleanly."""
    with TestClient(app) as client:
        client.post("/api/demo/reset")
        before_count = len(client.get("/api/appointments").json()["appointments"])

        sid = _sid("conf")
        _create_pending_booking_session(client, sid=sid, language_code=lang_code)

        confirm_res = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": phrase,
                "language_code": lang_code,
                "input_mode": "voice",
            },
        )
        assert confirm_res.status_code == 200
        body = confirm_res.json()
        assert body["requires_confirmation"] is False
        assert body["pending_confirmation"] is None
        assert body["executed_action"] is not None
        assert body["executed_action"]["status"] == "confirmed"
        assert body["booking_state"]["workflow_step"] == "booking_confirmed"

        after_count = len(client.get("/api/appointments").json()["appointments"])
        assert after_count == before_count + 1

        # Repeated confirmation right after booking must be idempotent (zero duplicate rows)
        repeat_res = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": phrase,
                "language_code": lang_code,
                "input_mode": "voice",
            },
        )
        assert repeat_res.status_code == 200
        rep_body = repeat_res.json()
        assert rep_body["executed_action"] is None
        assert rep_body["booking_state"]["workflow_step"] == "booking_confirmed"
        assert "AWZ-" in (rep_body.get("appointment_reference") or rep_body["assistant_reply"])
        assert len(client.get("/api/appointments").json()["appointments"]) == after_count


def test_pending_decline_and_mid_confirmation_time_change() -> None:
    """Declining cancels pending draft; changing time mid-confirmation returns to slot selection."""
    with TestClient(app) as client:
        client.post("/api/demo/reset")
        before_count = len(client.get("/api/appointments").json()["appointments"])

        # 1. Decline clears pending draft
        sid1 = _sid("dec")
        _create_pending_booking_session(client, sid=sid1, language_code="en-IN")
        dec = client.post(
            "/api/voice/turn",
            json={"session_id": sid1, "message": "No", "language_code": "en-IN", "input_mode": "voice"},
        ).json()
        assert dec["pending_confirmation"] is None
        assert dec["executed_action"] is None
        assert len(client.get("/api/appointments").json()["appointments"]) == before_count

        # 2. Time change mid-confirmation cancels old draft and moves to selecting/collecting cleanly
        sid2 = _sid("tchg")
        _create_pending_booking_session(client, sid=sid2, language_code="hinglish", time_slot="05:30 PM")
        tchg = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid2,
                "message": "Time badal do",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert tchg["pending_confirmation"] is None
        assert tchg["executed_action"] is None
        assert tchg["booking_state"]["workflow_step"] == "selecting_time"
        assert len(client.get("/api/appointments").json()["appointments"]) == before_count


def test_exact_unsupported_time_not_snapped_to_two_pm() -> None:
    """02:12 PM must NOT silently become 02:00 PM; must offer valid OPD slots and keep doctor/date."""
    with TestClient(app) as client:
        sid = _sid("time212")
        target_date = _next_working_day(2)
        t1 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": f"Dr. Ananya ke saath {target_date} ko appointment chahiye",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert t1["booking_state"]["selected_doctor_name"] == "Dr. Ananya Deshmukh"

        t2 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": "02:12 PM",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert t2["booking_state"]["appointment_time"] is None
        assert t2["booking_state"]["selected_doctor_name"] == "Dr. Ananya Deshmukh"
        assert t2["booking_state"]["appointment_date"] == target_date
        assert "02:00" not in t2["assistant_reply"]
        assert "17:30" in t2["assistant_reply"] or "5:30 PM" in t2["assistant_reply"] or "10:00" in t2["assistant_reply"]


def test_hinglish_consistency_and_explicit_language_switch_persistence() -> None:
    """Hinglish mode replies in Roman Hinglish even on Devanagari ASR; explicit switches persist."""
    with TestClient(app) as client:
        sid = _sid("langsw")

        # Devanagari transcript in Hinglish mode -> must respond in Roman Hinglish (zero Devanagari)
        t1 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": "नमस्ते मुझे डॉक्टर अनन्या से अपॉइंटमेंट चाहिए",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert t1["detected_language"] == "Hinglish"
        assert not re.search(r"[\u0900-\u097f]", t1["assistant_reply"])

        # Explicit switch to English persists across follow-up turns even if UI dropdown stays hinglish
        t2 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": "Please speak in English",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert t2["detected_language"] == "English"

        t3 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": "What are clinic timings?",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert t3["detected_language"] == "English"

        # Explicit switch to Hindi updates persistence
        t4 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid,
                "message": "Ab Hindi mein baat karo",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert t4["detected_language"] == "Hindi"
        assert re.search(r"[\u0900-\u097f]", t4["assistant_reply"])


def test_natural_conversations_and_demo_reset_endpoint() -> None:
    """Section 4 natural Hinglish small talk + doctor prompt + POST /api/demo/reset."""
    with TestClient(app) as client:
        sid = _sid("nat")

        g1 = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Hello", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert "Arogya Seva Polyclinic" in g1["assistant_reply"]
        assert "AI receptionist" in g1["assistant_reply"]
        assert not re.search(r"[\u0900-\u097f]", g1["assistant_reply"])

        g2 = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Hello", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert g2["assistant_reply"] == "Hi! Kaise help kar sakti hoon?"

        ack = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Theek hai", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert ack["assistant_reply"] == "Perfect!"

        thx = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Thank you", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert thx["assistant_reply"] == "You're welcome! Aur koi help chahiye?"

        doc_q = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Mujhe doctor se milna hai", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert doc_q["intent"] == "appointment_booking"
        assert "kis doctor" in doc_q["assistant_reply"].lower()

        bye = client.post(
            "/api/voice/turn",
            json={"session_id": sid, "message": "Bye", "language_code": "hinglish", "input_mode": "voice"},
        ).json()
        assert bye["conversation_ended"] is True
        assert bye["assistant_reply"] == "Thank you for calling Arogya Seva Polyclinic. Take care!"

        # Test demo reset clears custom bookings and restores seeded counts
        reset_res = client.post("/api/demo/reset")
        assert reset_res.status_code == 200
        r_body = reset_res.json()
        assert r_body["status"] == "reset"
        assert r_body["counts"]["clinics"] == 1
        assert r_body["counts"]["doctors"] >= 2


def test_section12_full_hinglish_booking_flow_e2e() -> None:
    """Run exact 8-turn Hinglish booking flow end-to-end against FastAPI + SQLite."""
    with TestClient(app) as client:
        client.post("/api/demo/reset")
        before_count = len(client.get("/api/appointments").json()["appointments"])
        sid = _sid("sec12")

        def turn(msg: str) -> dict:
            res = client.post(
                "/api/voice/turn",
                json={"session_id": sid, "message": msg, "language_code": "hinglish", "input_mode": "voice"},
            )
            assert res.status_code == 200
            return res.json()

        # 1. Greeting
        r1 = turn("Hello")
        assert "Arogya Seva Polyclinic" in r1["assistant_reply"]
        assert r1["detected_language"] == "Hinglish"

        # 2. Request Dr. Ananya
        r2 = turn("Mujhe doctor Ananya se milna hai")
        assert r2["intent"] == "appointment_booking"
        assert r2["booking_state"]["selected_doctor_name"] == "Dr. Ananya Deshmukh"

        # 3. Date (tomorrow / kal)
        r3 = turn("Kal")
        assert r3["booking_state"]["appointment_date"] is not None

        # 4. Time slot
        r4 = turn("5:30 PM")
        assert r4["booking_state"]["appointment_time"] == "05:30 PM"
        assert r4["booking_state"]["workflow_step"] == "collecting_patient_name"

        # 5. Name
        r5 = turn("Rahul Sharma")
        assert r5["booking_state"]["patient_name"] == "Rahul Sharma"
        assert r5["booking_state"]["workflow_step"] == "collecting_contact"

        # 6. Multi-part phone part 1
        r6 = turn("98765")
        assert r6["booking_state"]["workflow_step"] == "collecting_contact"
        assert r6["phone_capture"]["digits_collected"] == 5
        assert r6["phone_capture"]["remaining_digits"] == 5
        assert r6["phone_capture"]["masked_preview"] == "***** (5 digits)"

        # 7. Multi-part phone part 2 -> confirm readback OR immediate pending
        r7 = turn("43210")
        assert "98765" in r7["assistant_reply"]
        if r7["booking_state"]["workflow_step"] == "confirming_phone_number":
            r7b = turn("Haan sahi hai")
            assert r7b["requires_confirmation"] is True
        else:
            assert r7["requires_confirmation"] is True

        # 8. Final booking confirm
        r8 = turn("Haan confirm kar do")
        assert r8["executed_action"] is not None
        assert r8["executed_action"]["status"] == "confirmed"
        assert r8["executed_action"]["token_number"] is not None
        assert r8["booking_state"]["workflow_step"] == "booking_confirmed"

        # Duplicate confirm right after -> idempotent, zero duplicate DB booking
        r9 = turn("Confirm")
        assert r9["executed_action"] is None
        after_count = len(client.get("/api/appointments").json()["appointments"])
        assert after_count == before_count + 1

        # Clean up via reset
        client.post("/api/demo/reset")
