"""Tests for simplified phone collection, doctor specialization knowledge, and multi-turn context."""

from __future__ import annotations

from datetime import timedelta
import uuid

from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.models import Doctor
from app.services.llm_provider import clinic_today


def _sid(prefix: str = "spec") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _next_workday_iso() -> str:
    d = clinic_today("Asia/Kolkata") + timedelta(days=14)
    while d.weekday() != 0:
        d += timedelta(days=1)
    return d.isoformat()


def test_simplified_phone_prompts_in_all_four_languages() -> None:
    """Case 1: After patient gives their name, phone prompt is simple & natural in all 4 languages."""
    work_iso = _next_workday_iso()
    cases = [
        ("hinglish", "Mera naam Rahul hai", "Thanks Rahul. Apna phone number boliye."),
        ("en-IN", "My name is Rahul", "Thanks, Rahul. Please tell me your phone number."),
        ("hi-IN", "मेरा नाम राहुल है", "धन्यवाद राहुल। अपना फोन नंबर बताइए।"),
        ("mr-IN", "माझे नाव राहुल आहे", "धन्यवाद राहुल. तुमचा फोन नंबर सांगा."),
    ]
    with TestClient(app) as client:
        for idx, (lang_code, name_msg, expected_reply) in enumerate(cases):
            sid = _sid(f"ph-{idx}")
            r1 = client.post(
                "/api/voice/turn",
                json={
                    "session_id": sid,
                    "message": f"Book Dr. Ananya Deshmukh {work_iso} 10:30 AM",
                    "language_code": lang_code,
                    "input_mode": "voice",
                },
            )
            assert r1.status_code == 200
            r2 = client.post(
                "/api/voice/turn",
                json={
                    "session_id": sid,
                    "message": name_msg,
                    "language_code": lang_code,
                    "input_mode": "voice",
                },
            )
            assert r2.status_code == 200
            reply = r2.json()["assistant_reply"]
            assert reply == expected_reply
            lowered = reply.lower()
            assert "10-digit" not in lowered
            assert "10 अंकों" not in reply
            assert "१० अंकी" not in reply
            assert "parts" not in lowered
            assert "टुकड़ों" not in reply
            assert "टप्प्याटप्प्याने" not in reply


def test_doctor_specialization_queries_and_pronoun_context_with_real_and_extended_db() -> None:
    """Cases 2-7: Specialization search, specific doctor lookup, pronoun context, and missing/nonexistent guards."""
    with TestClient(app) as client:
        # 1. Default clinic DB has NO gynecologist or eye doctor -> must NEVER fabricate one!
        sid_no_spec = _sid("nospec")
        g_missing = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_no_spec,
                "message": "Aapke clinic mein gynecologist doctor hai?",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert g_missing["intent"] == "doctor_availability"
        assert "available nahi hain" in g_missing["assistant_reply"].lower()
        assert "Dr. Ananya Deshmukh" in g_missing["assistant_reply"]

        # Real specialty present in default DB: Pediatrician / child specialist -> matches Dr. Rajesh Kulkarni, then pronoun follow-up!
        sid_child = _sid("child")
        c1 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_child,
                "message": "Mujhe child specialist chahiye.",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert c1["intent"] == "doctor_availability"
        assert "Dr. Rajesh Kulkarni" in c1["assistant_reply"]
        assert "Pediatrician" in c1["assistant_reply"]

        c2 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_child,
                "message": "Unki specialization kya hai?",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert c2["intent"] == "doctor_availability"
        assert "Dr. Rajesh Kulkarni" in c2["assistant_reply"]
        assert "bachon" in c2["assistant_reply"].lower()

        # Context after availability check: "Dr. Deshmukh available hain?" -> "Woh kis cheez ke specialist hain?"
        sid_avail = _sid("avail")
        a1 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_avail,
                "message": "Dr. Deshmukh available hain?",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert a1["intent"] == "doctor_availability"
        assert "Dr. Ananya Deshmukh" in a1["assistant_reply"]

        a2 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_avail,
                "message": "Woh kis cheez ke specialist hain?",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert a2["intent"] == "doctor_availability"
        assert "Dr. Ananya Deshmukh" in a2["assistant_reply"]
        assert "General Physician" in a2["assistant_reply"]

        # Nonexistent doctor query must never fabricate a specialization!
        sid_fake = _sid("nonexist")
        f1 = client.post(
            "/api/voice/turn",
            json={
                "session_id": sid_fake,
                "message": "Dr. Kapoor kis cheez ke specialist hain?",
                "language_code": "hinglish",
                "input_mode": "voice",
            },
        ).json()
        assert f1["intent"] == "doctor_availability"
        assert "nahi hain" in f1["assistant_reply"].lower()
        assert "Dr. Ananya Deshmukh" in f1["assistant_reply"]

        # Repeat nonexistent doctor check in English
        f_en = client.post(
            "/api/voice/turn",
            json={
                "session_id": _sid("nonexist-en"),
                "message": "What does Dr. Kapoor specialize in?",
                "language_code": "en-IN",
                "input_mode": "voice",
            },
        ).json()
        assert f_en["intent"] == "doctor_availability"
        assert "could not find" in f_en["assistant_reply"].lower()

    # 2. Verify Gynecology & Ophthalmology & empty-specialization behavior using temporary clinic rows (cleaned up cleanly!)
    db = SessionLocal()
    temp_ids: list[int] = []
    try:
        doc_gyn = Doctor(
            clinic_id=1,
            name="Dr. Sneha Deshpande",
            specialty="Gynecology",
            languages="English, Hindi",
            available_days="Mon–Sat",
            morning_hours="10:00–13:00",
            evening_hours="17:30–20:00",
            consultation_fee_inr=500,
            is_active=True,
        )
        doc_eye = Doctor(
            clinic_id=1,
            name="Dr. Vivek Patil",
            specialty="Ophthalmology",
            languages="English, Marathi, Hindi",
            available_days="Mon–Sat",
            morning_hours="09:30–13:00",
            evening_hours="17:30–20:00",
            consultation_fee_inr=450,
            is_active=True,
        )
        doc_blank = Doctor(
            clinic_id=1,
            name="Dr. BlankSpec Rao",
            specialty="",
            languages="English",
            available_days="Mon–Sat",
            morning_hours="10:00–13:00",
            evening_hours="17:30–20:00",
            consultation_fee_inr=300,
            is_active=True,
        )
        db.add_all([doc_gyn, doc_eye, doc_blank])
        db.commit()
        temp_ids = [doc_gyn.id, doc_eye.id, doc_blank.id]

        with TestClient(app) as client:
            # Hinglish: gynecologist query -> Dr. Sneha Deshpande -> follow-up specialization
            sid_hg = _sid("gyn-hg")
            r_g1 = client.post(
                "/api/voice/turn",
                json={"session_id": sid_hg, "message": "Aapke clinic mein gynecologist doctor hai?", "language_code": "hinglish", "input_mode": "voice"},
            ).json()
            assert "Dr. Sneha Deshpande" in r_g1["assistant_reply"]
            assert "Gynecology" in r_g1["assistant_reply"]

            r_g2 = client.post(
                "/api/voice/turn",
                json={"session_id": sid_hg, "message": "Woh kis cheez ke specialist hain?", "language_code": "hinglish", "input_mode": "voice"},
            ).json()
            assert "Dr. Sneha Deshpande" in r_g2["assistant_reply"]
            assert "reproductive health" in r_g2["assistant_reply"].lower()

            # Hinglish: eye doctor -> Dr. Vivek Patil -> pronoun "Unki specialization kya hai?"
            sid_eye = _sid("eye-hg")
            r_e1 = client.post(
                "/api/voice/turn",
                json={"session_id": sid_eye, "message": "Mujhe eye doctor chahiye.", "language_code": "hinglish", "input_mode": "voice"},
            ).json()
            assert "Dr. Vivek Patil" in r_e1["assistant_reply"]
            assert "Ophthalmology" in r_e1["assistant_reply"]

            r_e2 = client.post(
                "/api/voice/turn",
                json={"session_id": sid_eye, "message": "Unki specialization kya hai?", "language_code": "hinglish", "input_mode": "voice"},
            ).json()
            assert "Dr. Vivek Patil" in r_e2["assistant_reply"]
            assert "eye specialist" in r_e2["assistant_reply"].lower()
            assert "aankhon" in r_e2["assistant_reply"].lower()

            # English: eye doctor + pronoun follow-up
            sid_en = _sid("eye-en")
            e_en1 = client.post(
                "/api/voice/turn",
                json={"session_id": sid_en, "message": "Do you have an eye doctor?", "language_code": "en-IN", "input_mode": "voice"},
            ).json()
            assert "Dr. Vivek Patil" in e_en1["assistant_reply"]
            e_en2 = client.post(
                "/api/voice/turn",
                json={"session_id": sid_en, "message": "What is their specialization?", "language_code": "en-IN", "input_mode": "voice"},
            ).json()
            assert "Dr. Vivek Patil" in e_en2["assistant_reply"]
            assert "eye and vision" in e_en2["assistant_reply"].lower()

            # Doctor with missing specialty -> exact honest fallback
            r_blank = client.post(
                "/api/voice/turn",
                json={"session_id": _sid("blank"), "message": "Dr. BlankSpec Rao kis cheez ke specialist hain?", "language_code": "hinglish", "input_mode": "voice"},
            ).json()
            assert (
                r_blank["assistant_reply"]
                == "Is doctor ki specialization ki information abhi mere paas available nahi hai."
            )
    finally:
        for tid in temp_ids:
            obj = db.get(Doctor, tid)
            if obj is not None:
                db.delete(obj)
        db.commit()
        db.close()
