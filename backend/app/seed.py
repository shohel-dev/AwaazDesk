"""Idempotent synthetic seed data for AwaazDesk."""

from datetime import date
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import (
    Appointment,
    AppointmentAuditLog,
    CallLog,
    Clinic,
    ConversationMessage,
    ConversationSession,
    Doctor,
    HumanReviewTask,
    Patient,
    QueueToken,
    SmsDeliveryLog,
)


def seed_demo_data(db: Session) -> dict[str, int]:
    """Populate SQLite with synthetic Indian clinic demo data if empty."""
    existing_clinic = db.scalar(select(func.count(Clinic.id))) or 0
    if existing_clinic > 0:
        return get_record_counts(db)

    today = date.today().isoformat()

    clinic = Clinic(
        name="Arogya Seva Polyclinic (Demo)",
        tagline="Multilingual Neighborhood Care — Synthetic Demo Clinic",
        address="Shop 12, Shanti Arcade, Paud Road, Kothrud, Pune 411038",
        city="Pune",
        phone="+91 90000 00100",
        hours_summary="Mon–Sat: 9:30 AM – 1:30 PM & 5:30 PM – 9:00 PM | Sun: 10:00 AM – 1:00 PM",
        consultation_fee_inr=300,
        supported_languages="Marathi, Hindi, Hinglish, English",
        services=(
            "General Physician OPD, Pediatric Checkups, Blood Pressure & Sugar Monitoring, "
            "Routine Vaccinations, ECG & Basic Blood Sample Collection"
        ),
        emergency_note=(
            "AwaazDesk does not handle medical emergencies or provide diagnosis. "
            "For urgent symptoms, please call 108 or visit the nearest hospital casualty."
        ),
        is_demo_data=True,
    )
    db.add(clinic)
    db.flush()

    doctors = [
        Doctor(
            clinic_id=clinic.id,
            name="Dr. Ananya Deshmukh",
            specialty="General Physician",
            languages="Marathi, Hindi, English",
            available_days="Mon–Sat",
            morning_hours="09:30–13:30",
            evening_hours="17:30–20:30",
            consultation_fee_inr=300,
            is_active=True,
        ),
        Doctor(
            clinic_id=clinic.id,
            name="Dr. Rajesh Kulkarni",
            specialty="Pediatrician",
            languages="Marathi, Hindi, English",
            available_days="Mon–Sat",
            morning_hours="10:00–13:00",
            evening_hours="18:00–21:00",
            consultation_fee_inr=350,
            is_active=True,
        ),
        Doctor(
            clinic_id=clinic.id,
            name="Dr. Meera Joshi",
            specialty="Diabetologist & Family Care",
            languages="Marathi, Hindi, Hinglish, English",
            available_days="Tue, Thu, Sat, Sun",
            morning_hours="10:00–13:00",
            evening_hours="17:30–20:00",
            consultation_fee_inr=400,
            is_active=True,
        ),
    ]
    db.add_all(doctors)
    db.flush()

    patients = [
        Patient(full_name="Suresh Patil", phone="9000000001", preferred_language="Marathi"),
        Patient(full_name="Priya Sharma", phone="9000000002", preferred_language="Hindi"),
        Patient(full_name="Rohan Kale", phone="9000000003", preferred_language="Hinglish"),
        Patient(full_name="Sunita Nair", phone="9000000004", preferred_language="English"),
        Patient(full_name="Amit Verma", phone="9000000005", preferred_language="Hindi"),
    ]
    db.add_all(patients)
    db.flush()

    appointments = [
        Appointment(
            clinic_id=clinic.id,
            doctor_id=doctors[0].id,
            patient_id=patients[0].id,
            appointment_date=today,
            time_slot="10:00 AM",
            status="completed",
            reason="Routine blood pressure follow-up",
            confirmed_by_patient=True,
        ),
        Appointment(
            clinic_id=clinic.id,
            doctor_id=doctors[0].id,
            patient_id=patients[1].id,
            appointment_date=today,
            time_slot="10:30 AM",
            status="confirmed",
            reason="General OPD checkup",
            confirmed_by_patient=True,
        ),
        Appointment(
            clinic_id=clinic.id,
            doctor_id=doctors[1].id,
            patient_id=patients[2].id,
            appointment_date=today,
            time_slot="11:00 AM",
            status="confirmed",
            reason="Pediatric wellness visit",
            confirmed_by_patient=True,
        ),
        Appointment(
            clinic_id=clinic.id,
            doctor_id=doctors[2].id,
            patient_id=patients[3].id,
            appointment_date=today,
            time_slot="06:00 PM",
            status="pending_confirmation",
            reason="Diabetes review",
            confirmed_by_patient=False,
        ),
    ]
    db.add_all(appointments)
    db.flush()

    tokens = [
        QueueToken(
            clinic_id=clinic.id,
            doctor_id=doctors[0].id,
            patient_id=patients[0].id,
            appointment_id=appointments[0].id,
            token_number="A-101",
            token_date=today,
            status="completed",
        ),
        QueueToken(
            clinic_id=clinic.id,
            doctor_id=doctors[0].id,
            patient_id=patients[1].id,
            appointment_id=appointments[1].id,
            token_number="A-102",
            token_date=today,
            status="in_consultation",
        ),
        QueueToken(
            clinic_id=clinic.id,
            doctor_id=doctors[1].id,
            patient_id=patients[2].id,
            appointment_id=appointments[2].id,
            token_number="A-103",
            token_date=today,
            status="waiting",
        ),
        QueueToken(
            clinic_id=clinic.id,
            doctor_id=doctors[0].id,
            patient_id=patients[4].id,
            appointment_id=None,
            token_number="A-104",
            token_date=today,
            status="waiting",
        ),
    ]
    db.add_all(tokens)

    db.add(
        ConversationMessage(
            session_id="demo-seed-session",
            speaker="assistant",
            language="English",
            text=(
                "Namaste! Welcome to Arogya Seva Polyclinic. You can speak in Marathi, Hindi, "
                "Hinglish, or English for clinic timings, appointments, or queue tokens."
            ),
            intent="greeting",
        )
    )

    db.commit()
    return get_record_counts(db)


def get_record_counts(db: Session) -> dict[str, int]:
    """Return current row counts for core seeded tables."""
    return {
        "clinics": db.scalar(select(func.count(Clinic.id))) or 0,
        "doctors": db.scalar(select(func.count(Doctor.id))) or 0,
        "patients": db.scalar(select(func.count(Patient.id))) or 0,
        "appointments": db.scalar(select(func.count(Appointment.id))) or 0,
        "queue_tokens": db.scalar(select(func.count(QueueToken.id))) or 0,
    }


def reset_demo_data(db: Session) -> dict[str, int]:
    """Wipe transactional/seeded demo tables and re-seed clean synthetic defaults."""
    db.execute(delete(SmsDeliveryLog))
    db.execute(delete(CallLog))
    db.execute(delete(AppointmentAuditLog))
    db.execute(delete(QueueToken))
    db.execute(delete(Appointment))
    db.execute(delete(ConversationMessage))
    db.execute(delete(ConversationSession))
    db.execute(delete(HumanReviewTask))
    db.execute(delete(Patient))
    db.execute(delete(Doctor))
    db.execute(delete(Clinic))
    db.commit()
    return seed_demo_data(db)
