"""Pydantic schemas for AwaazDesk API, structured intents, and voice turns."""

from datetime import datetime
from typing import Literal
from pydantic import BaseModel, Field

IntentType = Literal[
    "greeting",
    "small_talk",
    "identity",
    "capabilities",
    "open_ended_help",
    "voice_check",
    "clinic_info",
    "doctor_availability",
    "appointment_booking",
    "appointment_lookup",
    "appointment_cancel",
    "appointment_reschedule",
    "queue_status",
    "emergency",
    "human_handoff",
    "unknown",
]

LanguageLabel = Literal["Marathi", "Hindi", "Hinglish", "English"]


class DatabaseHealth(BaseModel):
    """Database connectivity and record summary."""

    status: str
    dialect: str
    records: dict[str, int]


class LLMIntegrationStatus(BaseModel):
    """Explicit LLM integration status distinguishing demo vs live mode."""

    provider: str
    mode: str
    configured: bool
    model: str
    note: str


class VoiceIntegrationStatus(BaseModel):
    """Voice integration capability description."""

    mode: str
    note: str


class IntegrationsHealth(BaseModel):
    """Status of external and browser integrations."""

    llm: LLMIntegrationStatus
    voice: VoiceIntegrationStatus


class HealthResponse(BaseModel):
    """Response model for /api/health."""

    status: str
    service: str
    version: str
    environment: str
    demo_mode: bool
    clinic_name: str
    database: DatabaseHealth
    integrations: IntegrationsHealth


class ExtractedEntities(BaseModel):
    """Structured entities extracted by an LLM or deterministic NLU provider."""

    doctor_id: int | None = None
    doctor_name: str | None = None
    doctor_ambiguous: bool = False
    doctor_candidates: list[str] = Field(default_factory=list)
    doctor_match_type: Literal["exact", "partial", "fuzzy", "specialty", "none"] = "none"
    appointment_date: str | None = None
    date_confidence: float = 0.0
    date_conflict: bool = False
    date_conflict_calendar: str | None = None
    date_conflict_weekday: str | None = None
    time_slot: str | None = None
    time_confidence: float = 0.0
    time_ambiguous: bool = False
    ambiguous_time_display: str | None = None
    ambiguous_time_reason: str | None = None
    incomplete_time_detected: bool = False
    new_time_slot: str | None = None
    patient_name: str | None = None
    patient_phone: str | None = None
    incomplete_phone_detected: bool = False
    invalid_name_rejected: bool = False
    same_number_requested: bool = False
    small_talk_kind: Literal["goodbye", "thanks", "acknowledgement", "compliment", "repeat", "general"] | None = None
    explicit_language_request: LanguageLabel | None = None
    query_scope: Literal["general", "token", "reference", "appointment_details"] | None = None
    requested_specialty: str | None = None
    doctor_query_kind: Literal["availability", "specialization", "specialty_search", "timings", "none"] = "none"
    unmatched_doctor_name: str | None = None
    reason: str | None = None


class PhoneCaptureState(BaseModel):
    """Unified multi-part phone capture state shared across booking, lookup, and frontend mic/VAD."""

    active: bool = False
    purpose: Literal["booking", "lookup"] = "booking"
    partial_digits: str = ""
    digits_collected: int = 0
    remaining_digits: int = 10
    awaiting_confirmation: bool = False
    masked_preview: str | None = None
    chunks_received: int = 0
    listening_silence_timeout_ms: int = 2500
    collection_window_ms: int = 25000


class AppointmentBookingState(BaseModel):
    """Persistent multi-turn appointment booking state saved per conversation session."""

    intent: str = "appointment_booking"
    workflow_step: Literal[
        "selecting_doctor",
        "confirming_doctor",
        "selecting_date",
        "clarifying_date",
        "selecting_time",
        "clarifying_time",
        "checking_availability",
        "offering_alternative",
        "collecting_patient_name",
        "collecting_contact",
        "confirming_phone_number",
        "confirming_caller_id",
        "awaiting_confirmation",
        "booking_in_progress",
        "booking_confirmed",
        "booking_failed",
    ] = "selecting_doctor"
    selected_doctor_id: int | None = None
    selected_doctor_name: str | None = None
    doctor_confirmed: bool = True
    appointment_date: str | None = None
    appointment_time: str | None = None
    ambiguous_time_display: str | None = None
    offered_alternative_slot: str | None = None
    offered_alternative_date: str | None = None
    patient_name: str | None = None
    patient_phone: str | None = None
    slot_available: bool | None = None
    confirmation_status: Literal[
        "collecting", "awaiting_confirmation", "confirmed", "declined"
    ] = "collecting"
    pending_booking_id: int | None = None
    pending_idempotency_key: str | None = None


class StructuredIntentResult(BaseModel):
    """Strict output contract for any LLM provider (no direct DB mutations)."""

    intent: IntentType
    language: LanguageLabel
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    entities: ExtractedEntities = Field(default_factory=ExtractedEntities)
    confirmation_decision: Literal["confirm", "decline", "accept_alternative", "none"] = "none"
    safety_blocked: bool = False
    emergency_escalated: bool = False
    safety_reason: str | None = None


class PendingConfirmation(BaseModel):
    """Pending appointment mutation awaiting explicit patient confirmation."""

    action_type: Literal["appointment_booking", "appointment_reschedule", "appointment_cancel"]
    summary: str
    doctor_id: int
    doctor_name: str
    appointment_date: str
    time_slot: str
    new_time_slot: str | None = None
    patient_name: str
    patient_phone: str
    reason: str = "General consultation"
    appointment_id: int | None = None
    idempotency_key: str | None = None


class ExecutedActionSummary(BaseModel):
    """Verified backend database action result after confirmation."""

    action_type: Literal["appointment_booking", "appointment_reschedule", "appointment_cancel"]
    appointment_id: int
    status: str
    doctor_name: str
    appointment_date: str
    time_slot: str
    patient_name: str
    token_number: str | None = None
    cyberwave_status: str | None = None
    cyberwave_detail: str | None = None
    sms_status: str | None = None
    sms_provider: str | None = None
    sms_message_id: str | None = None
    sms_detail: str | None = None


class SourceCitation(BaseModel):
    """Source-backed attribution for Olostep-retrieved or verified clinic knowledge."""

    source_url: str
    retrieved_at: str
    provider: str
    mode: str
    cached: bool


class TranscriptEntry(BaseModel):
    """Single message in the conversation transcript."""

    id: int
    speaker: Literal["patient", "assistant"]
    language: str
    text: str
    intent: str
    created_at: datetime


class VoiceTurnRequest(BaseModel):
    """Incoming patient voice transcript or typed fallback message."""

    session_id: str = Field(min_length=3, max_length=64)
    message: str = Field(min_length=1, max_length=1000)
    language_code: Literal["hi-IN", "mr-IN", "en-IN", "hinglish"] = "en-IN"
    input_mode: Literal["voice", "text"] = "voice"
    explicit_action: Literal["confirm", "decline"] | None = None
    idempotency_key: str | None = None


class VoiceTurnResponse(BaseModel):
    """Structured response returned to the voice receptionist UI."""

    session_id: str
    intent: IntentType
    detected_language: LanguageLabel
    speech_lang_code: Literal["hi-IN", "mr-IN", "en-IN"]
    assistant_reply: str
    provider_used: str
    mode: Literal["demo", "live"]
    fallback_note: str | None = None
    requires_confirmation: bool = False
    pending_confirmation: PendingConfirmation | None = None
    booking_state: AppointmentBookingState | None = None
    executed_action: ExecutedActionSummary | None = None
    source_citation: SourceCitation | None = None
    safety_blocked: bool = False
    emergency_escalated: bool = False
    caller_id_verified: bool = False
    caller_id_masked: str | None = None
    appointment_reference: str | None = None
    conversation_ended: bool = False
    phone_capture: PhoneCaptureState | None = None
    transcript: list[TranscriptEntry]


class ConversationHistoryResponse(BaseModel):
    """Persisted conversation state for a session."""

    session_id: str
    preferred_language: str
    pending_confirmation: PendingConfirmation | None = None
    booking_state: AppointmentBookingState | None = None
    transcript: list[TranscriptEntry]


class OlostepRetrieveRequest(BaseModel):
    """Request to search/scrape clinic information via Olostep."""

    query: str | None = None
    url: str | None = None
    force_refresh: bool = False


class CrustdataDiscoverRequest(BaseModel):
    """Request to search or enrich healthcare businesses via Crustdata."""

    query: str = "outpatient clinics India"
    domain: str | None = None
    limit: int = Field(default=5, ge=1, le=20)


class CyberwaveCatalogRequest(BaseModel):
    """Request to search Cyberwave catalog twins."""

    query: str = "display"
    limit: int = Field(default=8, ge=1, le=25)


class CyberwaveConnectRequest(BaseModel):
    """Request to connect or create a simulated physical twin."""

    asset_key: str | None = None
    twin_id: str | None = None


class CyberwaveTokenEventRequest(BaseModel):
    """Request to emit a queue-token telemetry event to Cyberwave."""

    token_number: str
    token_status: str = "waiting"
    doctor_name: str = "Dr. Ananya Deshmukh"
    appointment_id: int | None = None


class HumanReviewTaskCreateRequest(BaseModel):
    """Create a human-review escalation task."""

    session_id: str = "manual-desk"
    patient_name: str = "Walk-in / Caller"
    reason: str = "Receptionist escalation"
    summary: str


class HumanReviewTaskUpdateRequest(BaseModel):
    """Update human-review task status."""

    status: Literal["pending_review", "approved", "resolved"]


class AppointmentStatusUpdateRequest(BaseModel):
    """Update appointment status from dashboard."""

    status: Literal["confirmed", "completed", "cancelled"]


class QueueTokenStatusUpdateRequest(BaseModel):
    """Update queue token status and reflect onto Cyberwave twin."""

    status: Literal["waiting", "in_consultation", "completed", "skipped"]


class AppointmentPrepareRequest(BaseModel):
    """Prepare and read back an appointment before explicit patient confirmation."""

    doctor_id: int
    appointment_date: str
    time_slot: str
    patient_name: str
    patient_phone: str
    visit_type: Literal[
        "OPD Consultation",
        "Follow-up Visit",
        "Pediatric Checkup",
        "Routine Health Check",
    ] = "OPD Consultation"


class AppointmentConfirmRequest(AppointmentPrepareRequest):
    """Confirm and commit a validated appointment + queue token transaction."""

    confirmed_by_patient: bool = False
    idempotency_key: str | None = None


class QueueTokenIssueRequest(BaseModel):
    """Idempotently ensure a single queue token exists for a confirmed appointment."""

    appointment_id: int


class AppointmentRescheduleRequest(BaseModel):
    """Reschedule an existing appointment with explicit confirmation."""

    new_date: str
    new_time_slot: str
    confirmed_by_patient: bool = False


class AppointmentCancelRequest(BaseModel):
    """Cancel an existing appointment with explicit confirmation."""

    confirmed_by_patient: bool = False
    reason: str = "Patient requested cancellation"
