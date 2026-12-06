"""Transaction-safe appointment booking, availability, rescheduling, cancellation, and audit logging."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Settings
from app.integrations.cyberwave_client import emit_queue_token_event
from app.models import Appointment, AppointmentAuditLog, Clinic, Doctor, Patient, QueueToken
from app.services.llm_provider import STANDARD_SLOTS, clinic_today
from app.services.patient_validation import (
    validate_and_normalize_patient_name,
    validate_and_normalize_phone,
)
from app.services.sms_service import send_booking_confirmation_sms

WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
PHONE_REGEX = re.compile(r"^[6-9]\d{9}$")


class AppointmentValidationError(ValueError):
    """Raised when slot, doctor, date, or patient input is invalid."""


class AppointmentConflictError(RuntimeError):
    """Raised when a slot is already booked or blocked by DB uniqueness constraints."""


class AppointmentDatabaseError(RuntimeError):
    """Raised when an unexpected database failure occurs during an appointment transaction."""


def is_doctor_working_on_date(doctor: Doctor, target_date: date) -> bool:
    """Parse doctor's available_days string (e.g., 'Mon–Sat' or 'Tue, Thu, Sat, Sun') accurately."""
    day_abbr = WEEKDAY_NAMES[target_date.weekday()]
    spec = doctor.available_days.replace("—", "-").replace("–", "-")

    if "-" in spec and "," not in spec:
        parts = [p.strip()[:3] for p in spec.split("-", 1)]
        if len(parts) == 2 and parts[0] in WEEKDAY_NAMES and parts[1] in WEEKDAY_NAMES:
            start_idx = WEEKDAY_NAMES.index(parts[0])
            end_idx = WEEKDAY_NAMES.index(parts[1])
            if start_idx <= end_idx:
                return start_idx <= target_date.weekday() <= end_idx
            return target_date.weekday() >= start_idx or target_date.weekday() <= end_idx

    allowed = {token.strip()[:3] for token in spec.split(",") if token.strip()}
    return day_abbr in allowed if allowed else True


def get_booked_slots_for_doctor(
    db: Session, doctor_id: int, target_date: str, exclude_appointment_id: int | None = None
) -> set[str]:
    """Return all currently active booked slots from SQLite for a doctor & date."""
    stmt = select(Appointment.time_slot).where(
        Appointment.doctor_id == doctor_id,
        Appointment.appointment_date == target_date,
        Appointment.status.in_(["confirmed", "pending_confirmation"]),
    )
    if exclude_appointment_id is not None:
        stmt = stmt.where(Appointment.id != exclude_appointment_id)
    return set(db.scalars(stmt).all())


def get_available_slots_for_doctor(
    db: Session, doctor_id: int, target_date: str, exclude_appointment_id: int | None = None
) -> list[str]:
    """Return unbooked valid slots from SQLite, respecting doctor's working days."""
    doctor = db.get(Doctor, doctor_id)
    if not doctor or not doctor.is_active:
        return []
    try:
        parsed_date = date.fromisoformat(target_date)
    except ValueError:
        return []
    if parsed_date < clinic_today() or not is_doctor_working_on_date(doctor, parsed_date):
        return []

    booked = get_booked_slots_for_doctor(db, doctor_id, target_date, exclude_appointment_id)
    return [slot for slot in STANDARD_SLOTS if slot not in booked]


def get_availability_overview(
    db: Session, target_date: str | None = None, doctor_id: int | None = None
) -> dict[str, Any]:
    """Return active doctors, upcoming 7 dates, and live SQLite slot availability."""
    today = clinic_today()
    chosen_date = target_date or today.isoformat()
    upcoming_dates = [
        {
            "date": (today + timedelta(days=i)).isoformat(),
            "label": "Today" if i == 0 else ("Tomorrow" if i == 1 else (today + timedelta(days=i)).strftime("%a, %d %b")),
            "weekday": WEEKDAY_NAMES[(today + timedelta(days=i)).weekday()],
        }
        for i in range(7)
    ]

    stmt = select(Doctor).where(Doctor.is_active.is_(True)).order_by(Doctor.id)
    if doctor_id is not None:
        stmt = stmt.where(Doctor.id == doctor_id)
    doctors = db.scalars(stmt).all()

    try:
        parsed_chosen = date.fromisoformat(chosen_date)
    except ValueError as exc:
        raise AppointmentValidationError("Invalid date format; expected YYYY-MM-DD.") from exc

    doctor_availability = []
    for doc in doctors:
        works_today = parsed_chosen >= today and is_doctor_working_on_date(doc, parsed_chosen)
        booked = get_booked_slots_for_doctor(db, doc.id, chosen_date) if works_today else set()
        available = [s for s in STANDARD_SLOTS if s not in booked] if works_today else []
        doctor_availability.append(
            {
                "id": doc.id,
                "name": doc.name,
                "specialty": doc.specialty,
                "languages": doc.languages,
                "available_days": doc.available_days,
                "morning_hours": doc.morning_hours,
                "evening_hours": doc.evening_hours,
                "consultation_fee_inr": doc.consultation_fee_inr,
                "works_on_date": works_today,
                "available_slots": available,
                "booked_slots": sorted(booked),
            }
        )

    return {
        "selected_date": chosen_date,
        "upcoming_dates": upcoming_dates,
        "doctors": doctor_availability,
    }


def _next_unique_token_number(db: Session, clinic_id: int, target_date: str) -> str:
    """Compute strictly unique daily token number (A-101+) scoped by clinic_id and date."""
    existing = db.scalars(
        select(QueueToken.token_number).where(
            QueueToken.clinic_id == clinic_id,
            QueueToken.token_date == target_date,
        )
    ).all()
    max_num = 100
    for tok in existing:
        if "-" in tok:
            suffix = tok.split("-")[-1]
            if suffix.isdigit():
                max_num = max(max_num, int(suffix))
    return f"A-{max_num + 1}"


def _write_audit_log_safe(
    db: Session,
    *,
    action: str,
    actor: str,
    appointment_id: int | None = None,
    doctor_id: int | None = None,
    appointment_date: str | None = None,
    time_slot: str | None = None,
    patient_name: str | None = None,
    token_number: str | None = None,
    details: str = "",
) -> None:
    """Record an immutable audit entry (safe even after a rolled-back transaction)."""
    try:
        db.add(
            AppointmentAuditLog(
                appointment_id=appointment_id,
                action=action,
                actor=actor,
                doctor_id=doctor_id,
                appointment_date=appointment_date,
                time_slot=time_slot,
                patient_name=patient_name,
                token_number=token_number,
                details=details,
            )
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()


def _validate_patient_inputs(patient_name: str, patient_phone: str) -> tuple[str, str]:
    clean_name = validate_and_normalize_patient_name(patient_name)
    if not clean_name:
        raise AppointmentValidationError(
            "Valid patient full name (letters only, at least 2 characters) is required."
        )
    clean_phone = validate_and_normalize_phone(patient_phone)
    if not clean_phone:
        raise AppointmentValidationError(
            "Valid 10-digit Indian phone number (starting with 6-9) is required."
        )
    return clean_name, clean_phone


def validate_and_prepare_booking(
    db: Session,
    *,
    doctor_id: int,
    appointment_date: str,
    time_slot: str,
    patient_name: str,
    patient_phone: str,
    visit_type: str = "OPD Consultation",
    actor: str = "desk_ui",
) -> dict[str, Any]:
    """Validate doctor, date, slot, and patient info against SQLite and build read-back summary."""
    clean_name, clean_phone = _validate_patient_inputs(patient_name, patient_phone)

    doctor = db.get(Doctor, doctor_id)
    if not doctor or not doctor.is_active:
        _write_audit_log_safe(
            db,
            action="invalid_doctor_rejected",
            actor=actor,
            doctor_id=doctor_id,
            appointment_date=appointment_date,
            time_slot=time_slot,
            patient_name=clean_name,
            details=f"Requested doctor_id={doctor_id} does not exist or is inactive.",
        )
        raise AppointmentValidationError("Selected doctor does not exist or is inactive.")

    try:
        parsed_date = date.fromisoformat(appointment_date)
    except ValueError as exc:
        raise AppointmentValidationError("Invalid appointment date; expected YYYY-MM-DD.") from exc

    if parsed_date < clinic_today():
        raise AppointmentValidationError("Cannot book an appointment in the past.")

    if not is_doctor_working_on_date(doctor, parsed_date):
        _write_audit_log_safe(
            db,
            action="invalid_slot_rejected",
            actor=actor,
            doctor_id=doctor.id,
            appointment_date=appointment_date,
            time_slot=time_slot,
            patient_name=clean_name,
            details=f"{doctor.name} does not practice on {appointment_date} ({doctor.available_days}).",
        )
        raise AppointmentValidationError(
            f"{doctor.name} is only available on {doctor.available_days}."
        )

    if time_slot not in STANDARD_SLOTS:
        _write_audit_log_safe(
            db,
            action="invalid_slot_rejected",
            actor=actor,
            doctor_id=doctor.id,
            appointment_date=appointment_date,
            time_slot=time_slot,
            patient_name=clean_name,
            details=f"Time slot '{time_slot}' is not a valid clinic OPD slot.",
        )
        raise AppointmentValidationError(
            f"Invalid time slot '{time_slot}'. Valid slots: {', '.join(STANDARD_SLOTS)}."
        )

    booked = get_booked_slots_for_doctor(db, doctor.id, appointment_date)
    if time_slot in booked:
        raise AppointmentConflictError(
            f"{time_slot} with {doctor.name} on {appointment_date} is already booked."
        )

    readback = (
        f"Appointment read-back: {clean_name} (Phone: {clean_phone}) with {doctor.name} "
        f"({doctor.specialty}) on {appointment_date} at {time_slot} for {visit_type}. "
        f"Consultation fee: ₹{doctor.consultation_fee_inr}. Please confirm to lock this slot."
    )

    return {
        "doctor_id": doctor.id,
        "doctor_name": doctor.name,
        "specialty": doctor.specialty,
        "consultation_fee_inr": doctor.consultation_fee_inr,
        "appointment_date": appointment_date,
        "time_slot": time_slot,
        "patient_name": clean_name,
        "patient_phone": clean_phone,
        "visit_type": visit_type,
        "readback_summary": readback,
        "requires_confirmation": True,
    }


def confirm_booking_transaction(
    db: Session,
    settings: Settings,
    *,
    doctor_id: int,
    appointment_date: str,
    time_slot: str,
    patient_name: str,
    patient_phone: str,
    visit_type: str = "OPD Consultation",
    confirmed_by_patient: bool = False,
    idempotency_key: str | None = None,
    actor: str = "desk_ui",
    is_live_telephony: bool = False,
) -> dict[str, Any]:
    """Commit appointment + unique queue token inside an atomic SQLite transaction."""
    if not confirmed_by_patient:
        raise AppointmentValidationError(
            "Explicit patient confirmation (confirmed_by_patient=true) is required before booking."
        )

    clean_idem = idempotency_key.strip() if idempotency_key and idempotency_key.strip() else None
    if clean_idem:
        existing_appt = db.scalar(
            select(Appointment).where(Appointment.idempotency_key == clean_idem)
        )
        if existing_appt:
            tok = existing_appt.queue_token
            return {
                "id": existing_appt.id,
                "status": existing_appt.status,
                "confirmed_by_patient": existing_appt.confirmed_by_patient,
                "doctor_id": existing_appt.doctor_id,
                "doctor_name": existing_appt.doctor.name,
                "appointment_date": existing_appt.appointment_date,
                "time_slot": existing_appt.time_slot,
                "patient_name": existing_appt.patient.full_name,
                "patient_phone": existing_appt.patient.phone,
                "visit_type": existing_appt.reason,
                "token_number": tok.token_number if tok else None,
                "token_id": tok.id if tok else None,
                "idempotent_replay": True,
                "cyberwave": None,
            }

    prepared = validate_and_prepare_booking(
        db,
        doctor_id=doctor_id,
        appointment_date=appointment_date,
        time_slot=time_slot,
        patient_name=patient_name,
        patient_phone=patient_phone,
        visit_type=visit_type,
        actor=actor,
    )

    try:
        clinic = db.scalar(select(Clinic).limit(1))
        clinic_id = clinic.id if clinic else 1

        patient = db.scalar(select(Patient).where(Patient.phone == prepared["patient_phone"]))
        if patient:
            patient.full_name = prepared["patient_name"]
        else:
            patient = Patient(
                full_name=prepared["patient_name"],
                phone=prepared["patient_phone"],
                preferred_language="English",
            )
            db.add(patient)
        db.flush()

        appointment = Appointment(
            clinic_id=clinic_id,
            doctor_id=prepared["doctor_id"],
            patient_id=patient.id,
            appointment_date=appointment_date,
            time_slot=time_slot,
            status="confirmed",
            reason=visit_type,
            confirmed_by_patient=True,
            idempotency_key=clean_idem,
        )
        db.add(appointment)
        db.flush()

        token_number = _next_unique_token_number(db, clinic_id, appointment_date)
        token = QueueToken(
            clinic_id=clinic_id,
            doctor_id=prepared["doctor_id"],
            patient_id=patient.id,
            appointment_id=appointment.id,
            token_number=token_number,
            token_date=appointment_date,
            status="waiting",
        )
        db.add(token)
        db.flush()

        db.add(
            AppointmentAuditLog(
                appointment_id=appointment.id,
                action="booked_and_confirmed",
                actor=actor,
                doctor_id=prepared["doctor_id"],
                appointment_date=appointment_date,
                time_slot=time_slot,
                patient_name=patient.full_name,
                token_number=token_number,
                details=f"Confirmed {visit_type} with {prepared['doctor_name']}.",
            )
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if clean_idem:
            replayed = db.scalar(
                select(Appointment).where(Appointment.idempotency_key == clean_idem)
            )
            if replayed:
                tok = replayed.queue_token
                return {
                    "id": replayed.id,
                    "status": replayed.status,
                    "confirmed_by_patient": replayed.confirmed_by_patient,
                    "doctor_id": replayed.doctor_id,
                    "doctor_name": replayed.doctor.name,
                    "appointment_date": replayed.appointment_date,
                    "time_slot": replayed.time_slot,
                    "patient_name": replayed.patient.full_name,
                    "patient_phone": replayed.patient.phone,
                    "visit_type": replayed.reason,
                    "token_number": tok.token_number if tok else None,
                    "token_id": tok.id if tok else None,
                    "idempotent_replay": True,
                    "cyberwave": None,
                }
        _write_audit_log_safe(
            db,
            action="double_booking_prevented",
            actor=actor,
            doctor_id=doctor_id,
            appointment_date=appointment_date,
            time_slot=time_slot,
            patient_name=prepared["patient_name"],
            details=f"Database constraint prevented double booking: {exc.orig}",
        )
        raise AppointmentConflictError(
            f"Slot {time_slot} on {appointment_date} is already occupied."
        ) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        _write_audit_log_safe(
            db,
            action="db_error",
            actor=actor,
            doctor_id=doctor_id,
            appointment_date=appointment_date,
            time_slot=time_slot,
            patient_name=prepared["patient_name"],
            details=f"Transaction rolled back due to database error: {type(exc).__name__}",
        )
        raise AppointmentDatabaseError(
            f"Database transaction failed and was rolled back cleanly ({type(exc).__name__})."
        ) from exc

    cw_sync = emit_queue_token_event(
        db=db,
        settings=settings,
        token_number=token_number,
        token_status="waiting",
        doctor_name=prepared["doctor_name"],
        appointment_id=appointment.id,
    )

    try:
        sms_result = send_booking_confirmation_sms(
            db,
            settings,
            appointment_id=appointment.id,
            patient_name=patient.full_name,
            patient_phone=patient.phone,
            doctor_name=prepared["doctor_name"],
            appointment_date=appointment_date,
            time_slot=time_slot,
            booking_reference=format_booking_reference(appointment.id),
            token_number=token_number,
            clinic_name=clinic.name if clinic else "Arogya Seva Polyclinic",
            clinic_phone=clinic.phone if clinic else "+91 90000 00100",
            idempotency_key=clean_idem,
            is_live_telephony=is_live_telephony,
        )
    except Exception as sms_exc:
        sms_result = {
            "status": "failed",
            "provider": settings.sms_provider,
            "message_id": None,
            "detail": f"SMS hook error: {sms_exc}",
        }

    return {
        "id": appointment.id,
        "status": appointment.status,
        "confirmed_by_patient": appointment.confirmed_by_patient,
        "doctor_id": prepared["doctor_id"],
        "doctor_name": prepared["doctor_name"],
        "appointment_date": appointment_date,
        "time_slot": time_slot,
        "patient_name": patient.full_name,
        "patient_phone": patient.phone,
        "visit_type": visit_type,
        "token_number": token_number,
        "token_id": token.id,
        "idempotent_replay": False,
        "cyberwave": cw_sync,
        "sms": sms_result,
    }


def reschedule_appointment_transaction(
    db: Session,
    *,
    appointment_id: int,
    new_date: str,
    new_time_slot: str,
    confirmed_by_patient: bool = False,
    actor: str = "desk_ui",
) -> dict[str, Any]:
    """Reschedule an existing appointment atomically after availability validation & confirmation."""
    if not confirmed_by_patient:
        raise AppointmentValidationError(
            "Explicit patient confirmation (confirmed_by_patient=true) is required to reschedule."
        )

    appointment = db.get(Appointment, appointment_id)
    if not appointment:
        raise AppointmentValidationError(f"Appointment #{appointment_id} was not found.")
    if appointment.status in ("cancelled", "completed"):
        raise AppointmentValidationError(
            f"{appointment.status.title()} appointments cannot be rescheduled."
        )

    doctor = appointment.doctor
    try:
        parsed_date = date.fromisoformat(new_date)
    except ValueError as exc:
        raise AppointmentValidationError("Invalid new_date; expected YYYY-MM-DD.") from exc

    if parsed_date < clinic_today():
        raise AppointmentValidationError("Cannot reschedule to a past date.")
    if not is_doctor_working_on_date(doctor, parsed_date):
        raise AppointmentValidationError(
            f"{doctor.name} does not practice on {new_date} ({doctor.available_days})."
        )
    if new_time_slot not in STANDARD_SLOTS:
        raise AppointmentValidationError(
            f"Invalid time slot '{new_time_slot}'. Valid slots: {', '.join(STANDARD_SLOTS)}."
        )

    booked = get_booked_slots_for_doctor(
        db, doctor.id, new_date, exclude_appointment_id=appointment.id
    )
    if new_time_slot in booked:
        raise AppointmentConflictError(
            f"Target slot {new_time_slot} on {new_date} with {doctor.name} is already booked."
        )

    old_date = appointment.appointment_date
    old_slot = appointment.time_slot

    try:
        appointment.appointment_date = new_date
        appointment.time_slot = new_time_slot
        appointment.status = "confirmed"
        appointment.confirmed_by_patient = True

        if appointment.queue_token:
            if old_date != new_date:
                new_tok = _next_unique_token_number(db, appointment.clinic_id, new_date)
                appointment.queue_token.token_date = new_date
                appointment.queue_token.token_number = new_tok
            if appointment.queue_token.status == "skipped":
                appointment.queue_token.status = "waiting"

        token_no = appointment.queue_token.token_number if appointment.queue_token else None
        db.add(
            AppointmentAuditLog(
                appointment_id=appointment.id,
                action="rescheduled",
                actor=actor,
                doctor_id=doctor.id,
                appointment_date=new_date,
                time_slot=new_time_slot,
                patient_name=appointment.patient.full_name,
                token_number=token_no,
                details=f"Moved from {old_date} {old_slot} to {new_date} {new_time_slot}.",
            )
        )
        db.commit()
        return {
            "id": appointment.id,
            "status": appointment.status,
            "doctor_name": doctor.name,
            "appointment_date": appointment.appointment_date,
            "time_slot": appointment.time_slot,
            "patient_name": appointment.patient.full_name,
            "token_number": token_no,
        }
    except IntegrityError as exc:
        db.rollback()
        _write_audit_log_safe(
            db,
            action="double_booking_prevented",
            actor=actor,
            appointment_id=appointment_id,
            doctor_id=doctor.id,
            appointment_date=new_date,
            time_slot=new_time_slot,
            details=f"Constraint blocked reschedule conflict: {exc.orig}",
        )
        raise AppointmentConflictError(
            f"Target slot {new_time_slot} on {new_date} is already booked."
        ) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppointmentDatabaseError(
            f"Database error during reschedule ({type(exc).__name__})."
        ) from exc


def cancel_appointment_transaction(
    db: Session,
    *,
    appointment_id: int,
    confirmed_by_patient: bool = False,
    reason: str = "Patient requested cancellation",
    actor: str = "desk_ui",
) -> dict[str, Any]:
    """Cancel an existing appointment atomically after explicit confirmation."""
    if not confirmed_by_patient:
        raise AppointmentValidationError(
            "Explicit patient confirmation (confirmed_by_patient=true) is required to cancel."
        )

    appointment = db.get(Appointment, appointment_id)
    if not appointment:
        raise AppointmentValidationError(f"Appointment #{appointment_id} was not found.")

    try:
        appointment.status = "cancelled"
        if appointment.queue_token and appointment.queue_token.status == "waiting":
            appointment.queue_token.status = "skipped"

        db.add(
            AppointmentAuditLog(
                appointment_id=appointment.id,
                action="cancelled",
                actor=actor,
                doctor_id=appointment.doctor_id,
                appointment_date=appointment.appointment_date,
                time_slot=appointment.time_slot,
                patient_name=appointment.patient.full_name,
                token_number=appointment.queue_token.token_number if appointment.queue_token else None,
                details=reason[:200],
            )
        )
        db.commit()
        return {
            "id": appointment.id,
            "status": appointment.status,
            "doctor_name": appointment.doctor.name,
            "appointment_date": appointment.appointment_date,
            "time_slot": appointment.time_slot,
            "patient_name": appointment.patient.full_name,
        }
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppointmentDatabaseError(
            f"Database error during cancellation ({type(exc).__name__})."
        ) from exc


def list_appointment_audit_logs(db: Session, limit: int = 40) -> list[dict[str, Any]]:
    """Return immutable appointment audit history newest-first."""
    rows = db.scalars(
        select(AppointmentAuditLog).order_by(AppointmentAuditLog.id.desc()).limit(limit)
    ).all()
    return [
        {
            "id": r.id,
            "appointment_id": r.appointment_id,
            "action": r.action,
            "actor": r.actor,
            "doctor_id": r.doctor_id,
            "appointment_date": r.appointment_date,
            "time_slot": r.time_slot,
            "patient_name": r.patient_name,
            "token_number": r.token_number,
            "details": r.details,
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]


def ensure_token_for_appointment(
    db: Session,
    settings: Settings,
    appointment_id: int,
) -> dict[str, Any]:
    """Idempotently issue or return the single QueueToken for a confirmed appointment."""
    appointment = db.get(Appointment, appointment_id)
    if not appointment:
        raise AppointmentValidationError(f"Appointment #{appointment_id} was not found.")
    if appointment.status != "confirmed":
        raise AppointmentValidationError(
            f"Cannot issue a queue token for an appointment with status '{appointment.status}'."
        )
    if not appointment.confirmed_by_patient:
        raise AppointmentValidationError("Appointment must be confirmed before issuing a token.")

    existing = db.scalar(
        select(QueueToken).where(QueueToken.appointment_id == appointment_id)
    )
    if existing:
        return {
            "created": False,
            "id": existing.id,
            "token_number": existing.token_number,
            "token_date": existing.token_date,
            "status": existing.status,
            "appointment_id": existing.appointment_id,
            "doctor_id": existing.doctor_id,
        }

    try:
        token_number = _next_unique_token_number(
            db, appointment.clinic_id, appointment.appointment_date
        )
        token = QueueToken(
            clinic_id=appointment.clinic_id,
            doctor_id=appointment.doctor_id,
            patient_id=appointment.patient_id,
            appointment_id=appointment.id,
            token_number=token_number,
            token_date=appointment.appointment_date,
            status="waiting",
        )
        db.add(token)
        db.commit()
        db.refresh(token)
    except IntegrityError:
        db.rollback()
        existing = db.scalar(
            select(QueueToken).where(QueueToken.appointment_id == appointment_id)
        )
        if existing:
            return {
                "created": False,
                "id": existing.id,
                "token_number": existing.token_number,
                "token_date": existing.token_date,
                "status": existing.status,
                "appointment_id": existing.appointment_id,
                "doctor_id": existing.doctor_id,
            }
        raise AppointmentConflictError("Could not allocate a unique queue token.")
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppointmentDatabaseError(
            f"Database error issuing queue token ({type(exc).__name__})."
        ) from exc

    emit_queue_token_event(
        db=db,
        settings=settings,
        token_number=token.token_number,
        token_status=token.status,
        doctor_name=appointment.doctor.name,
        appointment_id=appointment.id,
    )
    return {
        "created": True,
        "id": token.id,
        "token_number": token.token_number,
        "token_date": token.token_date,
        "status": token.status,
        "appointment_id": token.appointment_id,
        "doctor_id": token.doctor_id,
    }


def update_queue_token_status_transaction(
    db: Session,
    settings: Settings,
    token_id: int,
    new_status: str,
) -> dict[str, Any]:
    """Update existing queue token status in-place, preserving token ID & number."""
    token = db.get(QueueToken, token_id)
    if not token:
        raise AppointmentValidationError(f"Queue token #{token_id} not found.")

    token.status = new_status
    db.commit()
    db.refresh(token)

    doctor = db.get(Doctor, token.doctor_id)
    cw_sync = emit_queue_token_event(
        db=db,
        settings=settings,
        token_number=token.token_number,
        token_status=token.status,
        doctor_name=doctor.name if doctor else "Clinic Doctor",
        appointment_id=token.appointment_id,
    )
    return {
        "id": token.id,
        "token_number": token.token_number,
        "token_date": token.token_date,
        "status": token.status,
        "appointment_id": token.appointment_id,
        "cyberwave": cw_sync,
    }


def format_booking_reference(appointment_id: int) -> str:
    """Deterministic human-readable booking reference linked to database Appointment.id."""
    return f"AWZ-{appointment_id:04d}"


def lookup_patient_appointments(
    db: Session,
    *,
    patient_phone: str | None,
    patient_name: str | None = None,
    today_iso: str | None = None,
) -> dict[str, Any]:
    """Retrieve patient appointments strictly by verified mobile number (+ optional name check).

    Never discloses appointment records based solely on an unverified name.
    Distinguishes active upcoming appointments from cancelled/completed history, and keeps
    appointment ID, booking reference, and queue token distinct.
    """
    norm_phone = validate_and_normalize_phone(patient_phone)
    if not norm_phone:
        return {
            "verified": False,
            "reason": "verified_phone_required",
            "patient_found": False,
            "name_mismatch": False,
            "patient_name": None,
            "upcoming": [],
            "cancelled_or_past": [],
        }

    patient = db.scalar(select(Patient).where(Patient.phone == norm_phone))
    if not patient:
        return {
            "verified": True,
            "reason": "no_patient_record",
            "patient_found": False,
            "name_mismatch": False,
            "patient_name": None,
            "upcoming": [],
            "cancelled_or_past": [],
        }

    # Verify supplied name overlaps patient's stored name when both are present
    name_mismatch = False
    if patient_name:
        clean_query_name = validate_and_normalize_patient_name(patient_name)
        stored_tokens = {w.lower() for w in patient.full_name.split() if len(w) >= 2}
        query_tokens = {w.lower() for w in (clean_query_name or patient_name).split() if len(w) >= 2}
        if stored_tokens and query_tokens and not (stored_tokens & query_tokens):
            name_mismatch = True

    if name_mismatch:
        return {
            "verified": False,
            "reason": "identity_mismatch",
            "patient_found": True,
            "name_mismatch": True,
            "patient_name": None,
            "upcoming": [],
            "cancelled_or_past": [],
        }

    ref_today = today_iso or clinic_today().isoformat()
    appts = db.scalars(
        select(Appointment)
        .where(Appointment.patient_id == patient.id)
        .order_by(Appointment.appointment_date.asc(), Appointment.id.asc())
    ).all()

    upcoming: list[dict[str, Any]] = []
    cancelled_or_past: list[dict[str, Any]] = []
    for appt in appts:
        tok = appt.queue_token
        entry = {
            "appointment_id": appt.id,
            "booking_reference": format_booking_reference(appt.id),
            "doctor_id": appt.doctor_id,
            "doctor_name": appt.doctor.name if appt.doctor else "Clinic Doctor",
            "appointment_date": appt.appointment_date,
            "time_slot": appt.time_slot,
            "status": appt.status,
            "patient_name": patient.full_name,
            "queue_token": tok.token_number if tok else None,
            "queue_token_status": tok.status if tok else None,
        }
        if appt.status in ("confirmed", "pending_confirmation") and appt.appointment_date >= ref_today:
            upcoming.append(entry)
        else:
            cancelled_or_past.append(entry)

    return {
        "verified": True,
        "reason": "ok",
        "patient_found": True,
        "name_mismatch": False,
        "patient_name": patient.full_name,
        "upcoming": upcoming,
        "cancelled_or_past": cancelled_or_past,
    }


def get_queue_status_summary(
    db: Session,
    patient_phone: str | None = None,
    patient_name: str | None = None,
    verified: bool = True,
) -> dict[str, Any]:
    """Read live SQLite OPD queue summary and verified patient queue token."""
    today_iso = clinic_today().isoformat()
    today_tokens = db.scalars(
        select(QueueToken)
        .where(QueueToken.token_date == today_iso)
        .order_by(QueueToken.id.asc())
    ).all()

    now_serving = next((t for t in today_tokens if t.status == "in_consultation"), None)
    waiting = [t for t in today_tokens if t.status == "waiting"]

    patient_token: QueueToken | None = None
    norm_phone = validate_and_normalize_phone(patient_phone) if patient_phone else None
    if norm_phone and verified:
        patient_token = db.scalar(
            select(QueueToken)
            .join(Patient, QueueToken.patient_id == Patient.id)
            .outerjoin(Appointment, QueueToken.appointment_id == Appointment.id)
            .where(
                Patient.phone == norm_phone,
                (Appointment.status.is_(None) | Appointment.status.in_(["confirmed", "pending_confirmation"])),
            )
            .order_by(QueueToken.token_date.desc(), QueueToken.id.desc())
        )
    elif patient_name and verified and norm_phone:
        patient_token = db.scalar(
            select(QueueToken)
            .join(Patient, QueueToken.patient_id == Patient.id)
            .where(Patient.phone == norm_phone, Patient.full_name.ilike(f"%{patient_name}%"))
            .order_by(QueueToken.id.desc())
        )

    appt_obj = patient_token.appointment if patient_token else None
    return {
        "date": today_iso,
        "now_serving": now_serving.token_number if now_serving else None,
        "waiting_count": len(waiting),
        "next_waiting": waiting[0].token_number if waiting else None,
        "patient_token": (
            {
                "token_number": patient_token.token_number,
                "status": patient_token.status,
                "token_date": patient_token.token_date,
                "appointment_id": patient_token.appointment_id,
                "booking_reference": format_booking_reference(appt_obj.id) if appt_obj else None,
                "doctor_name": appt_obj.doctor.name if appt_obj and appt_obj.doctor else None,
                "time_slot": appt_obj.time_slot if appt_obj else None,
            }
            if patient_token
            else None
        ),
    }
