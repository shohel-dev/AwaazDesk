"""SQLAlchemy ORM models for AwaazDesk."""

from datetime import datetime, timezone
from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utc_now() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class Clinic(Base):
    """Verified clinic profile and operational metadata."""

    __tablename__ = "clinics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    tagline: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    address: Mapped[str] = mapped_column(String(255), nullable=False)
    city: Mapped[str] = mapped_column(String(80), nullable=False)
    phone: Mapped[str] = mapped_column(String(30), nullable=False)
    hours_summary: Mapped[str] = mapped_column(String(160), nullable=False)
    consultation_fee_inr: Mapped[int] = mapped_column(Integer, nullable=False, default=300)
    supported_languages: Mapped[str] = mapped_column(
        String(120), nullable=False, default="Marathi, Hindi, Hinglish, English"
    )
    services: Mapped[str] = mapped_column(Text, nullable=False, default="")
    emergency_note: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        default="For medical emergencies, please visit the nearest hospital casualty immediately.",
    )
    is_demo_data: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    doctors: Mapped[list["Doctor"]] = relationship(back_populates="clinic", cascade="all, delete-orphan")


class Doctor(Base):
    """Clinic doctor and regular consultation schedule."""

    __tablename__ = "doctors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    clinic_id: Mapped[int] = mapped_column(ForeignKey("clinics.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    specialty: Mapped[str] = mapped_column(String(120), nullable=False)
    languages: Mapped[str] = mapped_column(String(120), nullable=False)
    available_days: Mapped[str] = mapped_column(String(120), nullable=False)
    morning_hours: Mapped[str] = mapped_column(String(60), nullable=False)
    evening_hours: Mapped[str] = mapped_column(String(60), nullable=False)
    consultation_fee_inr: Mapped[int] = mapped_column(Integer, nullable=False, default=300)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    clinic: Mapped["Clinic"] = relationship(back_populates="doctors")
    appointments: Mapped[list["Appointment"]] = relationship(back_populates="doctor")


class Patient(Base):
    """Synthetic patient directory record."""

    __tablename__ = "patients"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    phone: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    preferred_language: Mapped[str] = mapped_column(String(30), nullable=False, default="Hinglish")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    appointments: Mapped[list["Appointment"]] = relationship(back_populates="patient")


class Appointment(Base):
    """Scheduled clinic appointment requiring explicit patient confirmation."""

    __tablename__ = "appointments"
    __table_args__ = (
        Index(
            "ix_unique_active_doctor_slot",
            "doctor_id",
            "appointment_date",
            "time_slot",
            unique=True,
            sqlite_where=text("status IN ('confirmed', 'pending_confirmation')"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    clinic_id: Mapped[int] = mapped_column(ForeignKey("clinics.id"), nullable=False)
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id"), nullable=False)
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), nullable=False)
    appointment_date: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    time_slot: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="confirmed")
    reason: Mapped[str] = mapped_column(String(200), nullable=False, default="General consultation")
    confirmed_by_patient: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(80), nullable=True, unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    doctor: Mapped["Doctor"] = relationship(back_populates="appointments")
    patient: Mapped["Patient"] = relationship(back_populates="appointments")
    queue_token: Mapped["QueueToken | None"] = relationship(back_populates="appointment", uselist=False)


class QueueToken(Base):
    """Live clinic queue token for walk-in or booked patients."""

    __tablename__ = "queue_tokens"
    __table_args__ = (
        Index(
            "ix_unique_daily_queue_token",
            "clinic_id",
            "token_date",
            "token_number",
            unique=True,
        ),
        Index(
            "ix_unique_token_per_appointment",
            "appointment_id",
            unique=True,
            sqlite_where=text("appointment_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    clinic_id: Mapped[int] = mapped_column(ForeignKey("clinics.id"), nullable=False)
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id"), nullable=False)
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), nullable=False)
    appointment_id: Mapped[int | None] = mapped_column(ForeignKey("appointments.id"), nullable=True)
    token_number: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    token_date: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="waiting")
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    appointment: Mapped["Appointment | None"] = relationship(back_populates="queue_token")


class ConversationSession(Base):
    """Persisted voice/text conversation state for context & pending confirmations."""

    __tablename__ = "conversation_sessions"

    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    preferred_language: Mapped[str] = mapped_column(String(30), nullable=False, default="English")
    pending_action_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    context_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class ConversationMessage(Base):
    """Reception conversation transcript entry."""

    __tablename__ = "conversation_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    session_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    speaker: Mapped[str] = mapped_column(String(20), nullable=False)
    language: Mapped[str] = mapped_column(String(30), nullable=False, default="English")
    text: Mapped[str] = mapped_column(Text, nullable=False)
    intent: Mapped[str] = mapped_column(String(60), nullable=False, default="general")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ClinicKnowledgeCache(Base):
    """Cached Olostep / verified clinic knowledge with source URL & retrieval timestamp."""

    __tablename__ = "clinic_knowledge_cache"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    cache_key: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    query_or_target: Mapped[str] = mapped_column(String(255), nullable=False)
    source_url: Mapped[str] = mapped_column(String(500), nullable=False)
    provider: Mapped[str] = mapped_column(String(30), nullable=False, default="demo")
    mode: Mapped[str] = mapped_column(String(20), nullable=False, default="demo")
    services_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    doctors_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    opening_hours: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    appointment_policies: Mapped[str] = mapped_column(Text, nullable=False, default="")
    raw_excerpt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ClinicDiscoveryCache(Base):
    """Sanitized B2B clinic/healthcare company discovery results (isolated from patients)."""

    __tablename__ = "clinic_discovery_cache"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    cache_key: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    provider: Mapped[str] = mapped_column(String(30), nullable=False, default="demo")
    mode: Mapped[str] = mapped_column(String(20), nullable=False, default="demo")
    results_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class CyberwaveTwinLog(Base):
    """Audit log of actual Cyberwave SDK calls, twin connections, and token events."""

    __tablename__ = "cyberwave_twin_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    asset_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    twin_uuid: Mapped[str | None] = mapped_column(String(120), nullable=True)
    token_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    appointment_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    mode: Mapped[str] = mapped_column(String(20), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class HumanReviewTask(Base):
    """Human-review task queue (local workflow + optional Bitsbee Ops MCP status)."""

    __tablename__ = "human_review_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    session_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    patient_name: Mapped[str] = mapped_column(String(120), nullable=False, default="Walk-in / Caller")
    reason: Mapped[str] = mapped_column(String(120), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="pending_review")
    mcp_provider: Mapped[str] = mapped_column(String(40), nullable=False, default="bitsbee_ops")
    mcp_sync_status: Mapped[str] = mapped_column(String(30), nullable=False, default="not_connected")
    mcp_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AppointmentAuditLog(Base):
    """Immutable audit trail for appointment bookings, confirmations, changes, and rejections."""

    __tablename__ = "appointment_audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    appointment_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String(40), nullable=False, default="system")
    doctor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    appointment_date: Mapped[str | None] = mapped_column(String(20), nullable=True)
    time_slot: Mapped[str | None] = mapped_column(String(20), nullable=True)
    patient_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    token_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    details: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class CallLog(Base):
    """Audit log of telephony call sessions (Exotel AgentStream, Twilio, or simulator)."""

    __tablename__ = "call_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    call_sid: Mapped[str] = mapped_column(String(80), unique=True, nullable=False, index=True)
    stream_sid: Mapped[str | None] = mapped_column(String(80), nullable=True)
    provider: Mapped[str] = mapped_column(String(30), nullable=False, default="exotel")
    direction: Mapped[str] = mapped_column(String(20), nullable=False, default="inbound")
    caller_masked: Mapped[str] = mapped_column(String(30), nullable=False, default="***")
    called_number: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    session_id: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="connected")
    end_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SmsDeliveryLog(Base):
    """Audit log and idempotency guard for post-booking confirmation SMS deliveries."""

    __tablename__ = "sms_delivery_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    appointment_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    provider: Mapped[str] = mapped_column(String(30), nullable=False, default="exotel")
    recipient_masked: Mapped[str] = mapped_column(String(30), nullable=False, default="***")
    provider_message_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="pending")
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    body_preview: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
