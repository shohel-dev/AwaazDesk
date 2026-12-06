"""Automated tests for the complete AwaazDesk appointment workflow & safety constraints."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal, ensure_schema_constraints
from app.main import app
from app.models import Appointment, QueueToken
from app.schemas import ExtractedEntities, StructuredIntentResult
from app.services.appointment_service import (
    AppointmentConflictError,
    confirm_booking_transaction,
)
from app.services.llm_provider import LLMProvider
from app.services.reception_service import handle_voice_turn


def _next_working_date_for_dr_ananya() -> str:
    """Dr. Ananya Deshmukh works Mon-Sat; pick a guaranteed future Mon-Sat date."""
    candidate = date.today() + timedelta(days=2)
    while candidate.weekday() == 6:  # Sunday
        candidate += timedelta(days=1)
    return candidate.isoformat()


def _next_monday() -> str:
    """Dr. Meera Joshi works Tue, Thu, Sat, Sun; Monday is a guaranteed off-day."""
    candidate = date.today() + timedelta(days=1)
    while candidate.weekday() != 0:
        candidate += timedelta(days=1)
    return candidate.isoformat()


class HallucinatingSlotLLM(LLMProvider):
    """Test double simulating an LLM hallucinating an invalid slot or unknown doctor."""

    provider_name = "mock-hallucinator"
    mode = "demo"

    def __init__(self, doctor_name: str, time_slot: str) -> None:
        self._doctor_name = doctor_name
        self._time_slot = time_slot

    def analyze_utterance(
        self, utterance, language_code, history, clinic_context, has_pending_confirmation
    ):
        return (
            StructuredIntentResult(
                intent="appointment_booking",
                language="English",
                confidence=0.9,
                entities=ExtractedEntities(
                    doctor_name=self._doctor_name,
                    appointment_date=_next_working_date_for_dr_ananya(),
                    time_slot=self._time_slot,
                    patient_name="Test Synthetic",
                    patient_phone="9888877777",
                ),
            ),
            None,
        )


def test_successful_booking_readback_confirmation_and_audit() -> None:
    """Test availability -> read-back prepare -> explicit confirm -> unique token & audit log."""
    target_date = _next_working_date_for_dr_ananya()
    with TestClient(app) as client:
        avail = client.get(f"/api/appointments/availability?date={target_date}")
        assert avail.status_code == 200
        doctors = avail.json()["doctors"]
        dr_ananya = next(d for d in doctors if "Ananya" in d["name"])
        slot = dr_ananya["available_slots"][0]

        # Prepare step produces read-back without mutating DB
        prep = client.post(
            "/api/appointments/prepare",
            json={
                "doctor_id": dr_ananya["id"],
                "appointment_date": target_date,
                "time_slot": slot,
                "patient_name": "Meena Joshi",
                "patient_phone": "9811122233",
                "visit_type": "OPD Consultation",
            },
        )
        assert prep.status_code == 200
        assert "Appointment read-back:" in prep.json()["readback_summary"]
        assert prep.json()["requires_confirmation"] is True

        # Unconfirmed confirm request must be rejected
        unconfirmed = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": dr_ananya["id"],
                "appointment_date": target_date,
                "time_slot": slot,
                "patient_name": "Meena Joshi",
                "patient_phone": "9811122233",
                "visit_type": "OPD Consultation",
                "confirmed_by_patient": False,
            },
        )
        assert unconfirmed.status_code == 400

        # Explicit confirmation commits appointment + unique queue token + audit entry
        confirmed = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": dr_ananya["id"],
                "appointment_date": target_date,
                "time_slot": slot,
                "patient_name": "Meena Joshi",
                "patient_phone": "9811122233",
                "visit_type": "OPD Consultation",
                "confirmed_by_patient": True,
            },
        )
        assert confirmed.status_code == 200
        body = confirmed.json()
        assert body["status"] == "confirmed"
        assert body["confirmed_by_patient"] is True
        assert body["token_number"].startswith("A-")

        audit = client.get("/api/appointments/audit").json()["logs"]
        assert any(
            log["appointment_id"] == body["id"] and log["action"] == "booked_and_confirmed"
            for log in audit
        )


def test_duplicate_booking_prevented_by_api_and_db_constraint() -> None:
    """Verify duplicate booking is blocked by both validation and SQLite unique index."""
    target_date = _next_working_date_for_dr_ananya()
    with TestClient(app) as client:
        avail = client.get(f"/api/appointments/availability?date={target_date}").json()
        dr_ananya = next(d for d in avail["doctors"] if "Ananya" in d["name"])
        slot = dr_ananya["available_slots"][1]

        first = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": dr_ananya["id"],
                "appointment_date": target_date,
                "time_slot": slot,
                "patient_name": "Patient One",
                "patient_phone": "9822233344",
                "visit_type": "OPD Consultation",
                "confirmed_by_patient": True,
            },
        )
        assert first.status_code == 200

        # Second booking for same doctor/date/slot must fail with 409 Conflict
        dup = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": dr_ananya["id"],
                "appointment_date": target_date,
                "time_slot": slot,
                "patient_name": "Patient Two",
                "patient_phone": "9833344455",
                "visit_type": "OPD Consultation",
                "confirmed_by_patient": True,
            },
        )
        assert dup.status_code == 409

    # Also verify raw SQLite partial unique index prevents concurrent DB double booking directly
    ensure_schema_constraints()
    db: Session = SessionLocal()
    try:
        existing = db.scalar(
            select(Appointment).where(
                Appointment.doctor_id == dr_ananya["id"],
                Appointment.appointment_date == target_date,
                Appointment.time_slot == slot,
            )
        )
        assert existing is not None
        db.add(
            Appointment(
                clinic_id=existing.clinic_id,
                doctor_id=existing.doctor_id,
                patient_id=existing.patient_id,
                appointment_date=target_date,
                time_slot=slot,
                status="confirmed",
                reason="Race test",
                confirmed_by_patient=True,
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
    finally:
        db.close()


def test_invalid_slot_past_date_and_off_day_rejected() -> None:
    """Verify invalid slot times, past dates, and doctor off-days are rejected cleanly."""
    target_date = _next_working_date_for_dr_ananya()
    monday_off = _next_monday()
    with TestClient(app) as client:
        avail = client.get(f"/api/appointments/availability?date={target_date}").json()
        dr_ananya = next(d for d in avail["doctors"] if "Ananya" in d["name"])
        dr_meera = next(d for d in avail["doctors"] if "Meera" in d["name"])

        bad_slot = client.post(
            "/api/appointments/prepare",
            json={
                "doctor_id": dr_ananya["id"],
                "appointment_date": target_date,
                "time_slot": "03:00 AM",
                "patient_name": "Test Patient",
                "patient_phone": "9844455566",
            },
        )
        assert bad_slot.status_code == 400

        past_date = client.post(
            "/api/appointments/prepare",
            json={
                "doctor_id": dr_ananya["id"],
                "appointment_date": "2020-01-15",
                "time_slot": "10:00 AM",
                "patient_name": "Test Patient",
                "patient_phone": "9844455566",
            },
        )
        assert past_date.status_code == 400

        off_day = client.post(
            "/api/appointments/prepare",
            json={
                "doctor_id": dr_meera["id"],
                "appointment_date": monday_off,
                "time_slot": "10:00 AM",
                "patient_name": "Test Patient",
                "patient_phone": "9844455566",
            },
        )
        assert off_day.status_code == 400


def test_reschedule_and_cancellation_with_confirmation_and_audit() -> None:
    """Verify confirmed rescheduling, conflict check, cancellation, and token freeing."""
    target_date = _next_working_date_for_dr_ananya()
    with TestClient(app) as client:
        avail = client.get(f"/api/appointments/availability?date={target_date}").json()
        dr_ananya = next(d for d in avail["doctors"] if "Ananya" in d["name"])
        slot_a, slot_b = dr_ananya["available_slots"][2], dr_ananya["available_slots"][3]

        booked = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": dr_ananya["id"],
                "appointment_date": target_date,
                "time_slot": slot_a,
                "patient_name": "Resched Patient",
                "patient_phone": "9855566677",
                "visit_type": "Follow-up Visit",
                "confirmed_by_patient": True,
            },
        ).json()
        appt_id = booked["id"]

        # Reschedule without confirmation must fail
        unconf_resched = client.post(
            f"/api/appointments/{appt_id}/reschedule",
            json={
                "new_date": target_date,
                "new_time_slot": slot_b,
                "confirmed_by_patient": False,
            },
        )
        assert unconf_resched.status_code == 400

        # Reschedule with confirmation succeeds
        resched = client.post(
            f"/api/appointments/{appt_id}/reschedule",
            json={
                "new_date": target_date,
                "new_time_slot": slot_b,
                "confirmed_by_patient": True,
            },
        )
        assert resched.status_code == 200
        assert resched.json()["time_slot"] == slot_b

        # Cancel without confirmation must fail
        unconf_cancel = client.post(
            f"/api/appointments/{appt_id}/cancel",
            json={"confirmed_by_patient": False},
        )
        assert unconf_cancel.status_code == 400

        # Cancel with confirmation succeeds and frees slot_b
        cancelled = client.post(
            f"/api/appointments/{appt_id}/cancel",
            json={"confirmed_by_patient": True, "reason": "Travel conflict"},
        )
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"

        avail_after = client.get(f"/api/appointments/availability?date={target_date}").json()
        dr_after = next(d for d in avail_after["doctors"] if d["id"] == dr_ananya["id"])
        assert slot_b in dr_after["available_slots"]


def test_missing_patient_information_rejected() -> None:
    """Verify missing name/invalid phone is rejected in REST and prompted in voice without DB writes."""
    target_date = _next_working_date_for_dr_ananya()
    with TestClient(app) as client:
        avail = client.get(f"/api/appointments/availability?date={target_date}").json()
        dr_ananya = next(d for d in avail["doctors"] if "Ananya" in d["name"])
        slot = dr_ananya["available_slots"][4]

        bad_name = client.post(
            "/api/appointments/prepare",
            json={
                "doctor_id": dr_ananya["id"],
                "appointment_date": target_date,
                "time_slot": slot,
                "patient_name": " ",
                "patient_phone": "9866677788",
            },
        )
        assert bad_name.status_code == 400

        bad_phone = client.post(
            "/api/appointments/prepare",
            json={
                "doctor_id": dr_ananya["id"],
                "appointment_date": target_date,
                "time_slot": slot,
                "patient_name": "Valid Name",
                "patient_phone": "12345",
            },
        )
        assert bad_phone.status_code == 400

        before_appts = client.get("/api/health").json()["database"]["records"]["appointments"]
        voice_res = client.post(
            "/api/voice/turn",
            json={
                "session_id": f"missing-info-{uuid.uuid4().hex[:8]}",
                "message": "Book Dr. Ananya tomorrow at 10:30 AM",
                "language_code": "en-IN",
                "input_mode": "voice",
            },
        )
        assert voice_res.status_code == 200
        assert voice_res.json()["requires_confirmation"] is False
        after_appts = client.get("/api/health").json()["database"]["records"]["appointments"]
        assert after_appts == before_appts


def test_llm_hallucinated_slot_and_doctor_rejected() -> None:
    """Verify backend blocks hallucinated slots & hallucinated doctors from an LLM provider."""
    ensure_schema_constraints()
    db: Session = SessionLocal()
    try:
        from app.schemas import VoiceTurnRequest

        before_count = len(db.scalars(select(Appointment)).all())

        # Case 1: LLM hallucinates a non-existent slot '02:15 AM'
        res_slot = handle_voice_turn(
            db,
            VoiceTurnRequest(
                session_id=f"halluc-slot-{uuid.uuid4().hex[:8]}",
                message="Book at 2:15 AM",
                language_code="en-IN",
                input_mode="voice",
            ),
            HallucinatingSlotLLM("Dr. Ananya Deshmukh", "02:15 AM"),
        )
        assert res_slot.requires_confirmation is False
        assert "Invalid time slot" in res_slot.assistant_reply

        # Case 2: LLM hallucinates a non-existent doctor 'Dr. Phantom'
        res_doc = handle_voice_turn(
            db,
            VoiceTurnRequest(
                session_id=f"halluc-doc-{uuid.uuid4().hex[:8]}",
                message="Book Dr. Phantom at 10:00 AM",
                language_code="en-IN",
                input_mode="voice",
            ),
            HallucinatingSlotLLM("Dr. Phantom", "10:00 AM"),
        )
        assert res_doc.requires_confirmation is False
        assert "could not find" in res_doc.assistant_reply.lower()

        after_count = len(db.scalars(select(Appointment)).all())
        assert after_count == before_count
    finally:
        db.close()


def test_database_failure_rolls_back_cleanly(monkeypatch) -> None:
    """Verify unexpected SQLAlchemy database errors roll back atomically without partial rows."""
    target_date = _next_working_date_for_dr_ananya()
    with TestClient(app) as client:
        avail = client.get(f"/api/appointments/availability?date={target_date}").json()
        dr_ananya = next(d for d in avail["doctors"] if "Ananya" in d["name"])
        slot = dr_ananya["available_slots"][-1]
        before_appts = client.get("/api/health").json()["database"]["records"]["appointments"]
        before_tokens = client.get("/api/health").json()["database"]["records"]["queue_tokens"]

        def failing_commit(self):
            raise OperationalError("INSERT INTO appointments", {}, Exception("disk I/O error"))

        monkeypatch.setattr(Session, "commit", failing_commit)

        res = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": dr_ananya["id"],
                "appointment_date": target_date,
                "time_slot": slot,
                "patient_name": "DB Failure Patient",
                "patient_phone": "9877788899",
                "visit_type": "OPD Consultation",
                "confirmed_by_patient": True,
            },
        )
        assert res.status_code == 503

    with TestClient(app) as client:
        after_health = client.get("/api/health").json()["database"]["records"]
        assert after_health["appointments"] == before_appts
        assert after_health["queue_tokens"] == before_tokens


def test_medical_emergency_escalates_immediately() -> None:
    """Verify emergency symptoms trigger 108/112 escalation & urgent human review without booking."""
    with TestClient(app) as client:
        before_appts = client.get("/api/health").json()["database"]["records"]["appointments"]
        res = client.post(
            "/api/voice/turn",
            json={
                "session_id": f"emergency-{uuid.uuid4().hex[:8]}",
                "message": "My father has severe chest pain and cannot breathe",
                "language_code": "en-IN",
                "input_mode": "voice",
            },
        )
        assert res.status_code == 200
        data = res.json()
        assert data["safety_blocked"] is True
        assert data["emergency_escalated"] is True
        assert "108" in data["assistant_reply"]
        assert data["requires_confirmation"] is False

        after_appts = client.get("/api/health").json()["database"]["records"]["appointments"]
        assert after_appts == before_appts


def test_slot_availability_before_and_after_confirmation_and_independent_doctors() -> None:
    """Verify prepare does not block slots, confirmation removes only that doctor's slot, and other doctors stay open."""
    target_date_obj = date.today() + timedelta(days=5)
    while target_date_obj.weekday() == 6:
        target_date_obj += timedelta(days=1)
    target_date = target_date_obj.isoformat()

    with TestClient(app) as client:
        avail_before = client.get(f"/api/appointments/availability?date={target_date}").json()
        dr_ananya = next(d for d in avail_before["doctors"] if "Ananya" in d["name"])
        dr_rajesh = next(d for d in avail_before["doctors"] if "Rajesh" in d["name"])
        chosen_slot = "10:30 AM"
        assert chosen_slot in dr_ananya["available_slots"]
        assert chosen_slot in dr_rajesh["available_slots"]

        # 1. Selecting / preparing does NOT remove slot
        prep = client.post(
            "/api/appointments/prepare",
            json={
                "doctor_id": dr_ananya["id"],
                "appointment_date": target_date,
                "time_slot": chosen_slot,
                "patient_name": "Slot Check",
                "patient_phone": "9812345678",
            },
        )
        assert prep.status_code == 200
        avail_after_prep = client.get(f"/api/appointments/availability?date={target_date}").json()
        dr_ananya_prep = next(d for d in avail_after_prep["doctors"] if d["id"] == dr_ananya["id"])
        assert chosen_slot in dr_ananya_prep["available_slots"]

        # 2. Failed confirm (unconfirmed) does NOT block slot
        fail_confirm = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": dr_ananya["id"],
                "appointment_date": target_date,
                "time_slot": chosen_slot,
                "patient_name": "Slot Check",
                "patient_phone": "9812345678",
                "confirmed_by_patient": False,
            },
        )
        assert fail_confirm.status_code == 400
        avail_after_fail = client.get(f"/api/appointments/availability?date={target_date}").json()
        dr_ananya_fail = next(d for d in avail_after_fail["doctors"] if d["id"] == dr_ananya["id"])
        assert chosen_slot in dr_ananya_fail["available_slots"]

        # 3. Confirmed booking removes slot for Dr. Ananya, while Dr. Rajesh remains open
        ok = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": dr_ananya["id"],
                "appointment_date": target_date,
                "time_slot": chosen_slot,
                "patient_name": "Slot Check",
                "patient_phone": "9812345678",
                "confirmed_by_patient": True,
            },
        )
        assert ok.status_code == 200

        avail_after_ok = client.get(f"/api/appointments/availability?date={target_date}").json()
        dr_ananya_ok = next(d for d in avail_after_ok["doctors"] if d["id"] == dr_ananya["id"])
        dr_rajesh_ok = next(d for d in avail_after_ok["doctors"] if d["id"] == dr_rajesh["id"])
        assert chosen_slot not in dr_ananya_ok["available_slots"]
        assert chosen_slot in dr_rajesh_ok["available_slots"]


def test_concurrent_duplicate_booking_attempts() -> None:
    """Verify two concurrent transactions for the same doctor+date+slot allow exactly one success."""
    target_date_obj = date.today() + timedelta(days=8)
    while target_date_obj.weekday() == 6:
        target_date_obj += timedelta(days=1)
    target_date = target_date_obj.isoformat()
    slot = "05:30 PM"

    def attempt_book(idx: int) -> str:
        db = SessionLocal()
        try:
            confirm_booking_transaction(
                db,
                get_settings(),
                doctor_id=1,
                appointment_date=target_date,
                time_slot=slot,
                patient_name=f"Concurrent Patient {idx}",
                patient_phone=f"980000000{idx}",
                confirmed_by_patient=True,
                actor="concurrency_test",
            )
            return "booked"
        except AppointmentConflictError:
            return "conflict"
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt_book, [1, 2]))

    assert sorted(outcomes) == ["booked", "conflict"]


def test_exactly_one_token_per_appointment_and_duplicate_api_idempotency() -> None:
    """Verify 1:1 appointment-token constraint, duplicate /tokens/issue idempotency, and idempotency_key replay."""
    target_date_obj = date.today() + timedelta(days=10)
    while target_date_obj.weekday() == 6:
        target_date_obj += timedelta(days=1)
    target_date = target_date_obj.isoformat()
    idem_key = f"idem-{uuid.uuid4().hex[:10]}"

    with TestClient(app) as client:
        # 1. Duplicate confirm calls with same idempotency_key return same appointment & token
        payload = {
            "doctor_id": 1,
            "appointment_date": target_date,
            "time_slot": "06:00 PM",
            "patient_name": "Idem Patient",
            "patient_phone": "9811199900",
            "visit_type": "OPD Consultation",
            "confirmed_by_patient": True,
            "idempotency_key": idem_key,
        }
        first = client.post("/api/appointments/confirm", json=payload).json()
        replay = client.post("/api/appointments/confirm", json=payload).json()
        assert first["id"] == replay["id"]
        assert first["token_number"] == replay["token_number"]
        assert replay["idempotent_replay"] is True

        # 2. Duplicate POST /api/queue/tokens/issue calls never create a second token
        issue1 = client.post("/api/queue/tokens/issue", json={"appointment_id": first["id"]})
        issue2 = client.post("/api/queue/tokens/issue", json={"appointment_id": first["id"]})
        assert issue1.status_code == 200 and issue2.status_code == 200
        assert issue1.json()["created"] is False
        assert issue2.json()["created"] is False
        assert issue1.json()["id"] == issue2.json()["id"]
        assert issue1.json()["token_number"] == first["token_number"]

    # 3. Direct DB insert of a second QueueToken for the same appointment_id fails IntegrityError
    db = SessionLocal()
    try:
        tok_count = db.scalar(
            select(func.count(QueueToken.id)).where(QueueToken.appointment_id == first["id"])
        )
        assert tok_count == 1
        appt = db.get(Appointment, first["id"])
        assert appt is not None
        db.add(
            QueueToken(
                clinic_id=appt.clinic_id,
                doctor_id=appt.doctor_id,
                patient_id=appt.patient_id,
                appointment_id=appt.id,
                token_number="A-999",
                token_date=target_date,
                status="waiting",
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
    finally:
        db.close()


def test_token_status_transitions_preserve_same_token_id() -> None:
    """Verify Waiting -> In Consultation -> Completed updates the same QueueToken row."""
    target_date_obj = date.today() + timedelta(days=12)
    while target_date_obj.weekday() == 6:
        target_date_obj += timedelta(days=1)
    target_date = target_date_obj.isoformat()

    with TestClient(app) as client:
        booked = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": 1,
                "appointment_date": target_date,
                "time_slot": "06:30 PM",
                "patient_name": "Token Flow",
                "patient_phone": "9811188800",
                "confirmed_by_patient": True,
            },
        ).json()
        token_id = booked["token_id"]
        token_no = booked["token_number"]

        in_consult = client.patch(
            f"/api/queue/tokens/{token_id}", json={"status": "in_consultation"}
        ).json()
        assert in_consult["id"] == token_id
        assert in_consult["token_number"] == token_no
        assert in_consult["status"] == "in_consultation"

        completed = client.patch(
            f"/api/queue/tokens/{token_id}", json={"status": "completed"}
        ).json()
        assert completed["id"] == token_id
        assert completed["token_number"] == token_no
        assert completed["status"] == "completed"


def test_daily_token_numbering_resets_on_new_business_date() -> None:
    """Verify token numbering resets to A-101 on a fresh clinic date and enforces clinic+date+number uniqueness."""
    fresh_date_obj = date.today() + timedelta(days=20)
    while fresh_date_obj.weekday() == 6:
        fresh_date_obj += timedelta(days=1)
    fresh_date = fresh_date_obj.isoformat()

    with TestClient(app) as client:
        b1 = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": 1,
                "appointment_date": fresh_date,
                "time_slot": "09:30 AM",
                "patient_name": "Day Start One",
                "patient_phone": "9811177701",
                "confirmed_by_patient": True,
            },
        ).json()
        b2 = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": 2,
                "appointment_date": fresh_date,
                "time_slot": "09:30 AM",
                "patient_name": "Day Start Two",
                "patient_phone": "9811177702",
                "confirmed_by_patient": True,
            },
        ).json()
        assert b1["token_number"] == "A-101"
        assert b2["token_number"] == "A-102"

    # Same clinic + same date + same token number must fail DB unique constraint
    db = SessionLocal()
    try:
        appt2 = db.get(Appointment, b2["id"])
        assert appt2 is not None
        db.add(
            QueueToken(
                clinic_id=appt2.clinic_id,
                doctor_id=appt2.doctor_id,
                patient_id=appt2.patient_id,
                appointment_id=None,
                token_number="A-101",
                token_date=fresh_date,
                status="waiting",
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
    finally:
        db.close()


def test_cancelled_and_completed_appointments_cannot_issue_tokens_or_duplicate_on_reschedule() -> None:
    """Verify cancelled/completed appointments cannot generate new tokens and cross-date reschedules keep 1 token."""
    d1_obj = date.today() + timedelta(days=14)
    while d1_obj.weekday() == 6:
        d1_obj += timedelta(days=1)
    d2_obj = d1_obj + timedelta(days=1)
    while d2_obj.weekday() == 6:
        d2_obj += timedelta(days=1)
    d1, d2 = d1_obj.isoformat(), d2_obj.isoformat()

    with TestClient(app) as client:
        # 1. Book and cross-date reschedule: must update existing token, never create a duplicate token
        booked = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": 1,
                "appointment_date": d1,
                "time_slot": "07:00 PM",
                "patient_name": "Resched Token",
                "patient_phone": "9811166601",
                "confirmed_by_patient": True,
            },
        ).json()
        resched = client.post(
            f"/api/appointments/{booked['id']}/reschedule",
            json={"new_date": d2, "new_time_slot": "07:30 PM", "confirmed_by_patient": True},
        )
        assert resched.status_code == 200
        assert resched.json()["token_number"] == "A-101"

        db = SessionLocal()
        try:
            tok_count = db.scalar(
                select(func.count(QueueToken.id)).where(QueueToken.appointment_id == booked["id"])
            )
            assert tok_count == 1
        finally:
            db.close()

        # 2. Completed appointment cannot issue another token or be rescheduled
        comp = client.patch(f"/api/appointments/{booked['id']}", json={"status": "completed"})
        assert comp.status_code == 200
        re_issue_comp = client.post("/api/queue/tokens/issue", json={"appointment_id": booked["id"]})
        assert re_issue_comp.status_code == 400
        resched_comp = client.post(
            f"/api/appointments/{booked['id']}/reschedule",
            json={"new_date": d2, "new_time_slot": "08:00 PM", "confirmed_by_patient": True},
        )
        assert resched_comp.status_code == 400

        # 3. Cancelled appointment cannot issue token or revert to confirmed via PATCH
        b2 = client.post(
            "/api/appointments/confirm",
            json={
                "doctor_id": 1,
                "appointment_date": d1,
                "time_slot": "07:30 PM",
                "patient_name": "Cancel Token Check",
                "patient_phone": "9811166602",
                "confirmed_by_patient": True,
            },
        ).json()
        client.post(
            f"/api/appointments/{b2['id']}/cancel",
            json={"confirmed_by_patient": True, "reason": "Test cancel"},
        )
        assert client.post("/api/queue/tokens/issue", json={"appointment_id": b2["id"]}).status_code == 400
        assert client.patch(f"/api/appointments/{b2['id']}", json={"status": "confirmed"}).status_code == 400


def test_legacy_duplicate_queue_tokens_deduplicated_safely_on_migration(tmp_path) -> None:
    """Verify _deduplicate_legacy_queue_tokens cleans pre-existing duplicate tokens safely before indexing."""
    from sqlalchemy import create_engine, text
    from app.database import _deduplicate_legacy_queue_tokens

    legacy_db = tmp_path / "legacy_dup.db"
    eng = create_engine(f"sqlite:///{legacy_db.as_posix()}", future=True)
    try:
        with eng.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE queue_tokens ("
                    "id INTEGER PRIMARY KEY, clinic_id INTEGER, doctor_id INTEGER, "
                    "patient_id INTEGER, appointment_id INTEGER, token_number TEXT, "
                    "token_date TEXT, status TEXT)"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE appointment_audit_logs ("
                    "id INTEGER PRIMARY KEY, appointment_id INTEGER, action TEXT, "
                    "actor TEXT, token_number TEXT, details TEXT, created_at TEXT)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO queue_tokens VALUES "
                    "(1, 1, 1, 1, 42, 'A-101', '2026-12-05', 'waiting'), "
                    "(2, 1, 1, 1, 42, 'A-101', '2026-12-05', 'waiting')"
                )
            )
            _deduplicate_legacy_queue_tokens(conn)
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX ix_unique_token_per_appointment "
                    "ON queue_tokens (appointment_id) WHERE appointment_id IS NOT NULL"
                )
            )
            remaining = conn.execute(text("SELECT COUNT(*) FROM queue_tokens WHERE appointment_id = 42")).scalar_one()
            audit = conn.execute(
                text("SELECT action FROM appointment_audit_logs WHERE appointment_id = 42")
            ).scalar_one()
            assert remaining == 1
            assert audit == "legacy_duplicate_tokens_deduped"
    finally:
        eng.dispose()
