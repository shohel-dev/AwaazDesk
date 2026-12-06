"""Validated reception orchestrator and database mutation gateway.

All database reads/writes are performed strictly by these validated functions,
never by raw LLM output.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import date, timedelta
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.integrations.bitsbee_client import create_human_review_task
from app.integrations.olostep_client import get_latest_cached_knowledge, retrieve_clinic_knowledge
from app.models import (
    Appointment,
    Clinic,
    ConversationMessage,
    ConversationSession,
    Doctor,
    Patient,
    QueueToken,
)
from app.schemas import (
    AppointmentBookingState,
    ConversationHistoryResponse,
    ExecutedActionSummary,
    LanguageLabel,
    PendingConfirmation,
    PhoneCaptureState,
    SourceCitation,
    TranscriptEntry,
    VoiceTurnRequest,
    VoiceTurnResponse,
)
from app.services.appointment_service import (
    AppointmentConflictError,
    AppointmentDatabaseError,
    AppointmentValidationError,
    cancel_appointment_transaction,
    confirm_booking_transaction,
    format_booking_reference,
    get_available_slots_for_doctor as _svc_get_available_slots,
    get_queue_status_summary,
    is_doctor_working_on_date,
    lookup_patient_appointments,
    reschedule_appointment_transaction,
    validate_and_prepare_booking,
)
from app.services.doctor_knowledge import (
    build_doctor_specialization_reply,
    build_specialty_match_reply,
    match_doctors_by_specialty,
)
from app.services.llm_provider import (
    LLMProvider,
    STANDARD_SLOTS,
    clinic_today,
    normalize_hinglish_utterance,
)
from app.services.patient_validation import (
    _SPOKEN_DIGIT_WORDS,
    format_phone_digit_groups,
    mask_partial_phone_preview,
    mask_phone_number,
    parse_phone_capture_input,
    validate_and_normalize_phone,
)

turn_logger = logging.getLogger("awaazdesk.voice_turn")


def _mask_pii_for_log(
    text: str,
    patient_name: str | None = None,
    *,
    mask_phone_fragments: bool = False,
) -> str:
    """Mask mobile numbers, partial digit fragments, and patient names in diagnostic logs."""
    masked = re.sub(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?!\d)", "[PHONE_REDACTED]", text)
    masked = re.sub(r"(?<!\d)\d(?:[\s-]?\d){2,}(?!\d)", "[DIGITS_REDACTED]", masked)
    masked = re.sub(r"[०-९]{3,}", "[DIGITS_REDACTED]", masked)
    if mask_phone_fragments:
        for word in _SPOKEN_DIGIT_WORDS:
            masked = re.sub(rf"(?<![\w\u0900-\u097f]){re.escape(word)}(?![\w\u0900-\u097f])", "[D]", masked, flags=re.IGNORECASE)
    if patient_name and len(patient_name.strip()) >= 2:
        masked = re.sub(re.escape(patient_name.strip()), "[PATIENT_NAME]", masked, flags=re.IGNORECASE)
    return masked


def _build_phone_capture_state(
    context: dict[str, Any],
    booking_state: AppointmentBookingState,
    lookup_state: dict[str, Any],
    settings: Settings,
) -> PhoneCaptureState | None:
    """Build unified, privacy-masked phone capture metadata for frontend/backend coordination."""
    in_booking_phone = booking_state.workflow_step in ("collecting_contact", "confirming_phone_number")
    in_lookup_phone = (lookup_state or {}).get("step") in ("collecting_phone", "confirming_lookup_phone")
    if not in_booking_phone and not in_lookup_phone:
        return None
    buf = str(context.get("phone_capture_buffer") or "")
    awaiting = booking_state.workflow_step == "confirming_phone_number" or (lookup_state or {}).get("step") == "confirming_lookup_phone"
    purpose: Literal["booking", "lookup"] = "booking" if in_booking_phone else "lookup"
    return PhoneCaptureState(
        active=True,
        purpose=purpose,
        partial_digits="",  # Never expose raw unmasked buffered digits in API telemetry/UI state
        digits_collected=len(buf),
        remaining_digits=max(0, 10 - len(buf)),
        awaiting_confirmation=awaiting,
        masked_preview=mask_partial_phone_preview(buf),
        chunks_received=int(context.get("phone_capture_chunks") or 0),
        listening_silence_timeout_ms=2500,
        collection_window_ms=25000,
    )


def _process_phone_capture(
    *,
    context: dict[str, Any],
    message: str,
    lang: LanguageLabel,
    purpose: Literal["booking", "lookup"],
    person_name: str,
    in_confirm_step: bool,
    same_number_requested: bool,
    idempotency_key: str | None = None,
    entered_phone_step_fresh: bool = False,
) -> tuple[str | None, str | None, bool, str | None]:
    """Process stateful multi-part phone capture across booking and returning-patient lookup.

    Returns: (resolved_valid_phone, prompt_reply, awaiting_confirmation, clarification_reason)
    """
    if idempotency_key and context.get("last_phone_idempotency_key") == idempotency_key and context.get("last_phone_reply"):
        return None, str(context["last_phone_reply"]), bool(context.get("phone_capture_confirming")), "duplicate_idempotency_ignored"

    if same_number_requested:
        return None, None, False, "same_number_requested"

    def _zero_digit_prompt() -> str:
        if entered_phone_step_fresh and person_name:
            return _localized(
                lang,
                {
                    "English": f"Thanks, {person_name}. Please tell me your phone number.",
                    "Hinglish": f"Thanks {person_name}. Apna phone number boliye.",
                    "Hindi": f"धन्यवाद {person_name}। अपना फोन नंबर बताइए।",
                    "Marathi": f"धन्यवाद {person_name}. तुमचा फोन नंबर सांगा.",
                },
            )
        return _localized(
            lang,
            {
                "English": "Please tell me your phone number.",
                "Hinglish": "Apna phone number boliye.",
                "Hindi": "अपना फोन नंबर बताइए।",
                "Marathi": "तुमचा फोन नंबर सांगा.",
            },
        )

    def _partial_prompt(n: int) -> str:
        rem = 10 - n
        return _localized(
            lang,
            {
                "English": f"I have {n} digits so far. Please share the remaining {rem} digits.",
                "Hinglish": f"Abhi {n} digits mile hain. Baaki {rem} digits bataiye.",
                "Hindi": f"अभी {n} अंक मिले हैं। बाकी {rem} अंक बताइए।",
                "Marathi": f"आतापर्यंत {n} अंक मिळाले आहेत. कृपया पुढील {rem} अंक सांगा.",
            },
        )

    def _readback_confirm_prompt(phone10: str) -> str:
        grouped = format_phone_digit_groups(phone10)
        return _localized(
            lang,
            {
                "English": f"I captured {grouped}. Is this mobile number correct? Please confirm or share a correction.",
                "Hinglish": f"Mujhe number {grouped} mila hai. Kya yeh number sahi hai? Confirm karein ya correction batayein.",
                "Hindi": f"मुझे नंबर {grouped} मिला है। क्या यह नंबर सही है? पुष्टि करें या सुधार बताएं।",
                "Marathi": f"मला {grouped} हा नंबर मिळाला आहे. हा नंबर बरोबर आहे का? हो म्हणा किंवा दुरुस्ती सांगा.",
            },
        )

    buf = str(context.get("phone_capture_buffer") or "")
    chunks = int(context.get("phone_capture_chunks") or 0)
    parsed_p = parse_phone_capture_input(message)
    action = str(parsed_p.get("action") or "unrelated")

    # If user just completed name/time on THIS turn and didn't include phone digits yet -> 0-digit prompt
    if entered_phone_step_fresh and action in ("unrelated", "uncertain") and not buf:
        reply = _zero_digit_prompt()
        context["phone_capture_buffer"] = ""
        context["phone_capture_chunks"] = 0
        context["phone_capture_confirming"] = False
        return None, reply, False, "collecting_phone_initial"

    lowered = message.lower()
    tokens = set(re.findall(r"[a-z\u0900-\u0963\u0966-\u097f]+", lowered))

    if in_confirm_step and buf:
        confirm_set = {"yes", "haan", "ha", "ho", "ok", "okay", "sure", "correct", "sahi", "confirm", "हाँ", "हां", "हो", "सही", "बरोबर"}
        decline_set = {"no", "nahi", "na", "galat", "wrong", "nako", "नहीं", "नाही", "नको"}
        if action in ("unrelated", "append") and (tokens & confirm_set):
            context.pop("phone_capture_buffer", None)
            context.pop("phone_capture_chunks", None)
            context.pop("phone_capture_confirming", None)
            return buf, None, False, None
        if action in ("unrelated", "append") and (tokens & decline_set) and action != "replace_last":
            context["phone_capture_buffer"] = ""
            context["phone_capture_chunks"] = 0
            context["phone_capture_confirming"] = False
            reply = _zero_digit_prompt()
            return None, reply, False, "phone_confirmation_declined"

    if action == "restart":
        context["phone_capture_buffer"] = ""
        context["phone_capture_chunks"] = 0
        context["phone_capture_confirming"] = False
        reply = _localized(
            lang,
            {
                "English": "Okay, I cleared those digits. Please tell me your phone number again.",
                "Hinglish": "Theek hai, pehle wale digits hata diye hain. Apna phone number shuru se bataiye.",
                "Hindi": "ठीक है, पहले वाले अंक हटा दिए हैं। कृपया अपना फोन नंबर शुरू से बताएं।",
                "Marathi": "ठीक आहे, आधीचे अंक काढले आहेत. कृपया तुमचा फोन नंबर सुरुवातीपासून सांगा.",
            },
        )
        return None, reply, False, "phone_capture_restarted"

    if action == "backspace":
        if buf:
            buf = buf[:-1]
            context["phone_capture_buffer"] = buf
            context["phone_capture_confirming"] = False
            reply = (
                _localized(
                    lang,
                    {
                        "English": f"Removed the last digit. I have {len(buf)} digits so far — please share the remaining {10 - len(buf)} digits.",
                        "Hinglish": f"Aakhri digit hata diya hai. Abhi {len(buf)} digits mile hain. Baaki {10 - len(buf)} digits bataiye.",
                        "Hindi": f"आखिरी अंक हटा दिया है। अभी {len(buf)} अंक मिले हैं। बाकी {10 - len(buf)} अंक बताइए।",
                        "Marathi": f"शेवटचा अंक काढला आहे. आतापर्यंत {len(buf)} अंक मिळाले आहेत. पुढील {10 - len(buf)} अंक सांगा.",
                    },
                )
                if buf
                else _zero_digit_prompt()
            )
            return None, reply, False, "phone_digit_removed"
        return None, _zero_digit_prompt(), False, "phone_digit_removed"

    if action == "replace_last":
        rep = str(parsed_p.get("replacement_digit") or "")
        if buf and rep:
            buf = buf[:-1] + rep
            context["phone_capture_buffer"] = buf
            if len(buf) == 10:
                valid = validate_and_normalize_phone(buf)
                if valid:
                    context["phone_capture_confirming"] = True
                    return None, _readback_confirm_prompt(valid), True, "confirming_corrected_phone"
            context["phone_capture_confirming"] = False
            return None, _partial_prompt(len(buf)), False, "phone_last_digit_corrected"
        return None, _zero_digit_prompt(), False, "phone_last_digit_missing_prior"

    if action == "uncertain":
        opts = [str(o) for o in (parsed_p.get("options") or [])]  # type: ignore[union-attr]
        opt_str = " or ".join(opts) if opts else "the right digit"
        reply = _localized(
            lang,
            {
                "English": f"I wasn't sure about that digit ({opt_str}). Your previous {len(buf)} digits are saved — please repeat just the clear digit.",
                "Hinglish": f"Digit mein confusion laga ({opt_str}). Aapke pehle ke {len(buf)} digits save hain — sirf sahi digit bataiye.",
                "Hindi": f"अंक में थोड़ा संदेह है ({opt_str})। आपके पहले के {len(buf)} अंक सुरक्षित हैं — कृपया सही अंक स्पष्ट बोलें।",
                "Marathi": f"अंकामध्ये संभ्रम आहे ({opt_str}). तुमचे आधीचे {len(buf)} अंक सुरक्षित आहेत — फक्त योग्य अंक स्पष्ट सांगा.",
            },
        )
        return None, reply, False, "uncertain_phone_digit"

    if action == "unrelated":
        reply = _partial_prompt(len(buf)) if buf else _zero_digit_prompt()
        return None, reply, False, "non_digit_during_phone_capture"

    # Append or replace digits safely (never concatenate a full replacement number onto old partial digits)
    incoming = str(parsed_p.get("digits") or "")
    has_plus_91 = bool(parsed_p.get("has_plus_91"))
    replace_buffer = bool(parsed_p.get("replace_buffer"))
    single_valid_replacement = validate_and_normalize_phone(incoming) if (len(incoming) >= 10) else None
    if buf and (replace_buffer or single_valid_replacement):
        buf = ""
        chunks = 0
    raw_combined = f"{buf}{incoming}"

    # Apply +91 / 0 prefix rules strictly ONLY for explicit +91 or single-shot continuous input
    if has_plus_91 and len(raw_combined) == 12 and raw_combined.startswith("91"):
        norm_single = validate_and_normalize_phone("+" + raw_combined)
        if norm_single:
            raw_combined = norm_single
    elif chunks == 0 and not buf:
        norm_single = validate_and_normalize_phone(raw_combined)
        if norm_single:
            raw_combined = norm_single

    if len(raw_combined) > 10:
        context["phone_capture_buffer"] = ""
        context["phone_capture_chunks"] = 0
        context["phone_capture_confirming"] = False
        reply = _localized(
            lang,
            {
                "English": f"I received {len(raw_combined)} digits, please repeat your phone number.",
                "Hinglish": f"Mujhe {len(raw_combined)} digits mile hain. Kripya apna sahi phone number dobara bataiye.",
                "Hindi": f"मुझे {len(raw_combined)} अंक मिले हैं। कृपया अपना सही फोन नंबर दोबारा बताएं।",
                "Marathi": f"मला {len(raw_combined)} अंक मिळाले आहेत. कृपया तुमचा योग्य फोन नंबर पुन्हा सांगा.",
            },
        )
        return None, reply, False, "overflow_phone_digits"

    if len(raw_combined) < 10:
        context["phone_capture_buffer"] = raw_combined
        context["phone_capture_chunks"] = chunks + 1
        context["phone_capture_confirming"] = False
        reply = _partial_prompt(len(raw_combined))
        if idempotency_key:
            context["last_phone_idempotency_key"] = idempotency_key
            context["last_phone_reply"] = reply
        return None, reply, False, "partial_phone_digits"

    # Exactly 10 digits assembled
    validated = validate_and_normalize_phone(raw_combined)
    if not validated:
        context["phone_capture_buffer"] = ""
        context["phone_capture_chunks"] = 0
        context["phone_capture_confirming"] = False
        reply = _localized(
            lang,
            {
                "English": "An Indian mobile number must start with 6, 7, 8, or 9. Please repeat your phone number.",
                "Hinglish": "Sahi Indian phone number 6, 7, 8 ya 9 se shuru hona chahiye. Kripya apna phone number dobara bataiye.",
                "Hindi": "भारतीय फोन नंबर 6, 7, 8 या 9 से शुरू होना चाहिए। कृपया सही फोन नंबर दोबारा बताएं।",
                "Marathi": "भारतीय फोन नंबर ६, ७, ८ किंवा ९ ने सुरू होणे आवश्यक आहे. कृपया तुमचा फोन नंबर पुन्हा सांगा.",
            },
        )
        return None, reply, False, "invalid_indian_mobile_prefix"

    if chunks == 0:
        # Single-shot 10 digits
        context.pop("phone_capture_buffer", None)
        context.pop("phone_capture_chunks", None)
        context.pop("phone_capture_confirming", None)
        return validated, None, False, None

    # Multi-part assembly completed: read back in digit groups & ask explicit confirmation BEFORE using!
    context["phone_capture_buffer"] = validated
    context["phone_capture_chunks"] = chunks + 1
    context["phone_capture_confirming"] = True
    reply = _readback_confirm_prompt(validated)
    if idempotency_key:
        context["last_phone_idempotency_key"] = idempotency_key
        context["last_phone_reply"] = reply
    return None, reply, True, "confirming_multipart_phone"


def _emit_turn_debug_log(
    *,
    session_id: str,
    raw_transcript: str,
    normalized_transcript: str,
    detected_language: str,
    detected_intent: str,
    extracted_doctor: str | None,
    extracted_date: str | None,
    extracted_time: str | None,
    date_confidence: float,
    time_confidence: float,
    workflow_step_before: str,
    workflow_step_after: str,
    selected_date: str | None,
    selected_time: str | None,
    available_slots: list[str],
    clarification_reason: str | None,
    extracted_patient_name: str | None = None,
    phone_digits_collected: int = 0,
    mask_phone_fragments: bool = False,
) -> None:
    """Emit structured PII-safe debug telemetry for every voice/text receptionist turn."""
    payload = {
        "session_id": session_id,
        "raw_transcript": _mask_pii_for_log(raw_transcript, extracted_patient_name, mask_phone_fragments=mask_phone_fragments),
        "normalized_transcript": _mask_pii_for_log(normalized_transcript, extracted_patient_name, mask_phone_fragments=mask_phone_fragments),
        "detected_language": detected_language,
        "detected_intent": detected_intent,
        "extracted_doctor": extracted_doctor,
        "extracted_date": extracted_date,
        "extracted_time": extracted_time,
        "date_confidence": round(date_confidence, 2),
        "time_confidence": round(time_confidence, 2),
        "workflow_step_before": workflow_step_before,
        "workflow_step_after": workflow_step_after,
        "selected_date": selected_date,
        "selected_time": selected_time,
        "available_slots": available_slots,
        "phone_digits_collected": phone_digits_collected,
        "clarification_reason": clarification_reason,
    }
    turn_logger.info("voice_turn_trace %s", json.dumps(payload, ensure_ascii=False))

LANGUAGE_TO_SPEECH_CODE: dict[LanguageLabel, str] = {
    "Marathi": "mr-IN",
    "Hindi": "hi-IN",
    "Hinglish": "en-IN",
    "English": "en-IN",
}

SPEECH_CODE_TO_LANGUAGE: dict[str, LanguageLabel] = {
    "mr-IN": "Marathi",
    "hi-IN": "Hindi",
    "en-IN": "English",
    "hinglish": "Hinglish",
}


_MARATHI_WEEKDAYS_LOCATIVE = (
    "सोमवारी", "मंगळवारी", "बुधवारी", "गुरुवारी", "शुक्रवारी", "शनिवारी", "रविवारी",
)
_MARATHI_MONTHS = (
    "", "जानेवारी", "फेब्रुवारी", "मार्च", "एप्रिल", "मे", "जून",
    "जुलै", "ऑगस्ट", "सप्टेंबर", "ऑक्टोबर", "नोव्हेंबर", "डिसेंबर",
)
_HINDI_WEEKDAYS = (
    "सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार",
)
_HINDI_MONTHS = (
    "", "जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून",
    "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर",
)
_MARATHI_HOUR_WORDS = {
    1: "एक", 2: "दोन", 3: "तीन", 4: "चार", 5: "पाच", 6: "सहा",
    7: "सात", 8: "आठ", 9: "नऊ", 10: "दहा", 11: "अकरा", 12: "बारा",
}
_HINDI_HOUR_WORDS = {
    1: "एक", 2: "दो", 3: "तीन", 4: "चार", 5: "पाँच", 6: "छह",
    7: "सात", 8: "आठ", 9: "नौ", 10: "दस", 11: "ग्यारह", 12: "बारह",
}
_DEVA_DIGITS = str.maketrans("0123456789", "०१२३४५६७८९")


def _to_deva_num(value: int) -> str:
    return str(value).translate(_DEVA_DIGITS)


def build_clinic_greeting(
    clinic_name: str, lang: LanguageLabel, time_prefix: str = ""
) -> str:
    """Build dynamic, clinic-configured welcome message without hardcoded clinic names."""
    spoken_clinic = re.sub(r"\s*\(Demo\)\s*$", "", clinic_name).strip() or clinic_name
    if lang == "English":
        return f"Hi! {time_prefix}Welcome to {spoken_clinic}. This is AwaazDesk, your AI receptionist. How can I help you today?"
    if lang == "Hinglish":
        return f"Hello! Welcome to {spoken_clinic}. Main AwaazDesk hoon, aapki AI receptionist. Aaj main aapki kya help kar sakti hoon?"
    if lang == "Hindi":
        return f"नमस्ते! {spoken_clinic} में आपका स्वागत है। मैं AwaazDesk हूँ, आपकी AI रिसेप्शनिस्ट। बताइए, आज मैं आपकी क्या मदद कर सकती हूँ?"
    return f"नमस्कार! {spoken_clinic} मध्ये तुमचे स्वागत आहे. मी AwaazDesk आहे, तुमची AI रिसेप्शनिस्ट. सांगा, आज मी तुमची कशी मदत करू?"


def _slot_to_minutes(slot_str: str) -> int:
    """Convert '05:30 PM' to minutes since midnight for nearest-slot comparison."""
    try:
        parts = slot_str.strip().upper().split()
        hm, mer = parts[0], parts[1]
        h_str, m_str = hm.split(":")
        h, m = int(h_str), int(m_str)
        if mer == "PM" and h != 12:
            h += 12
        elif mer == "AM" and h == 12:
            h = 0
        return h * 60 + m
    except Exception:
        return 12 * 60


def _pick_nearest_alternatives(
    requested_slot: str, open_slots: list[str], limit: int = 2
) -> list[str]:
    """Return nearest open alternatives, strictly preferring earliest later slots first."""
    if not open_slots:
        return []
    req_min = _slot_to_minutes(requested_slot)
    later = sorted(
        (s for s in open_slots if _slot_to_minutes(s) > req_min),
        key=_slot_to_minutes,
    )
    if later:
        return later[:limit]
    earlier = sorted(
        open_slots,
        key=lambda s: abs(_slot_to_minutes(s) - req_min),
    )
    return earlier[:limit]


def _pick_nearest_slot(requested_slot: str, open_slots: list[str]) -> str | None:
    """Pick the single best open alternative (nearest later slot preferred)."""
    alts = _pick_nearest_alternatives(requested_slot, open_slots, limit=1)
    return alts[0] if alts else None


def _format_spoken_date(
    iso_date: str, lang: LanguageLabel, clinic_timezone: str = "Asia/Kolkata"
) -> str:
    """Format dates naturally per locale (including Marathi weekdays & months, zero raw ISO)."""
    try:
        target = date.fromisoformat(iso_date)
    except ValueError:
        return iso_date
    today = clinic_today(clinic_timezone)
    if target == today:
        return {"English": "today", "Hinglish": "aaj", "Hindi": "आज", "Marathi": "आज"}[lang]
    if target == today + timedelta(days=1):
        wd = target.strftime("%A")
        if lang == "English":
            return f"tomorrow ({wd})"
        if lang == "Hinglish":
            return "kal"
        if lang == "Hindi":
            return "कल"
        return "उद्या"
    if lang == "Marathi":
        wd_mr = _MARATHI_WEEKDAYS_LOCATIVE[target.weekday()]
        mon_mr = _MARATHI_MONTHS[target.month]
        return f"{wd_mr}, {_to_deva_num(target.day)} {mon_mr}ला"
    if lang == "Hindi":
        wd_hi = _HINDI_WEEKDAYS[target.weekday()]
        mon_hi = _HINDI_MONTHS[target.month]
        return f"{wd_hi}, {target.day} {mon_hi}"
    return target.strftime("%A, %d %B").replace(" 0", " ")


def _period_label(h24: int, lang: LanguageLabel) -> str:
    if lang == "Marathi":
        if h24 < 12:
            return "सकाळी"
        if h24 < 16:
            return "दुपारी"
        if h24 < 20:
            return "संध्याकाळी"
        return "रात्री"
    if lang == "Hindi":
        if h24 < 12:
            return "सुबह"
        if h24 < 16:
            return "दोपहर"
        if h24 < 20:
            return "शाम"
        return "रात"
    if lang == "Hinglish":
        if h24 < 12:
            return "subah"
        if h24 < 16:
            return "dopahar"
        if h24 < 20:
            return "shaam"
        return "raat"
    return ""


def _format_spoken_time(slot_str: str, lang: LanguageLabel) -> str:
    """Speak appointment slot naturally across English, Hinglish, Hindi, and Marathi."""
    try:
        hm, mer = slot_str.strip().upper().split()
        h_str, m_str = hm.split(":")
        h, m = int(h_str), int(m_str)
        h24 = h if mer == "AM" and h != 12 else (0 if mer == "AM" and h == 12 else (12 if h == 12 else h + 12))
        period = _period_label(h24, lang)
        short_hm = f"{h}" if m == 0 else f"{h}:{m:02d}"

        if lang == "English":
            return f"{short_hm} {mer}"
        if lang == "Hinglish":
            return f"{short_hm} {mer}"
        if lang == "Hindi":
            h_word = _HINDI_HOUR_WORDS.get(h, str(h))
            next_word = _HINDI_HOUR_WORDS.get(1 if h == 12 else h + 1, str(1 if h == 12 else h + 1))
            if m == 0:
                phrase = f"{h_word} बजे"
            elif m == 15:
                phrase = f"सवा {h_word} बजे"
            elif m == 30:
                phrase = f"साढ़े {h_word} बजे"
            elif m == 45:
                phrase = f"पौने {next_word} बजे"
            else:
                phrase = f"{short_hm} बजे"
            return f"{period} {phrase}".strip()
        # Marathi natural pronunciation (no English AM/PM words)
        h_word = _MARATHI_HOUR_WORDS.get(h, _to_deva_num(h))
        next_word = _MARATHI_HOUR_WORDS.get(1 if h == 12 else h + 1, _to_deva_num(1 if h == 12 else h + 1))
        if m == 0:
            phrase = f"{h_word} वाजता"
        elif m == 15:
            phrase = f"सव्वा {h_word} वाजता"
        elif m == 30:
            phrase = f"साडे{h_word} वाजता" if h in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12) else f"साडे {h_word} वाजता"
        elif m == 45:
            phrase = f"पावणे {next_word} वाजता"
        else:
            phrase = f"{_to_deva_num(h)} वाजून {_to_deva_num(m)} मिनिटांनी"
        return f"{period} {phrase}".strip()
    except Exception:
        return slot_str


def _format_slot_list(slots: list[str], lang: LanguageLabel, limit: int = 5) -> str:
    """Format an open-slot list concisely with natural conjunctions."""
    subset = slots[:limit]
    if not subset:
        return ""
    spoken = [_format_spoken_time(s, lang) for s in subset]
    if len(spoken) == 1:
        return spoken[0]
    conj = {"English": "and", "Hinglish": "aur", "Hindi": "और", "Marathi": "आणि"}[lang]
    return f"{', '.join(spoken[:-1])} {conj} {spoken[-1]}"


def get_clinic_context(db: Session) -> dict[str, Any]:
    """Read verified clinic and active doctor metadata for NLU context."""
    clinic = db.scalar(select(Clinic).limit(1))
    doctors = db.scalars(select(Doctor).where(Doctor.is_active.is_(True)).order_by(Doctor.id)).all()
    return {
        "clinic": {
            "id": clinic.id if clinic else 1,
            "name": clinic.name if clinic else "Arogya Seva Polyclinic",
            "address": clinic.address if clinic else "",
            "phone": clinic.phone if clinic else "",
            "hours_summary": clinic.hours_summary if clinic else "",
            "consultation_fee_inr": clinic.consultation_fee_inr if clinic else 300,
            "services": clinic.services if clinic else "",
            "emergency_note": clinic.emergency_note if clinic else "",
        },
        "doctors": [
            {
                "id": d.id,
                "name": d.name,
                "specialty": d.specialty,
                "languages": d.languages,
                "available_days": d.available_days,
                "morning_hours": d.morning_hours,
                "evening_hours": d.evening_hours,
                "consultation_fee_inr": d.consultation_fee_inr,
            }
            for d in doctors
        ],
    }


def get_available_slots_for_doctor(db: Session, doctor_id: int, target_date: str) -> list[str]:
    """Return unbooked appointment slots for a given doctor and ISO date."""
    return _svc_get_available_slots(db, doctor_id, target_date)


def _resolve_doctor(
    db: Session, doctor_name: str | None, *, allow_default: bool = True
) -> Doctor | None:
    """Resolve doctor from verified SQLite records; never substitute if explicit name is unknown."""
    doctors = db.scalars(select(Doctor).where(Doctor.is_active.is_(True)).order_by(Doctor.id)).all()
    if not doctors:
        return None
    if doctor_name:
        target = doctor_name.lower()
        for doc in doctors:
            if target in doc.name.lower() or any(
                part.lower() in target for part in doc.name.split() if len(part) > 3
            ):
                return doc
        return None
    return doctors[0] if allow_default else None


def _find_active_appointment(
    db: Session,
    patient_phone: str | None,
    patient_name: str | None,
    doctor_id: int | None,
    appointment_id: int | None = None,
) -> Appointment | None:
    """Locate an active confirmed/pending appointment safely."""
    if appointment_id:
        direct = db.get(Appointment, appointment_id)
        if direct and direct.status in ("confirmed", "pending_confirmation"):
            return direct
    stmt = (
        select(Appointment)
        .join(Patient, Appointment.patient_id == Patient.id)
        .where(Appointment.status.in_(["confirmed", "pending_confirmation"]))
        .order_by(Appointment.appointment_date.asc(), Appointment.id.desc())
    )
    if patient_phone:
        norm_phone = validate_and_normalize_phone(patient_phone) or patient_phone
        appt = db.scalar(stmt.where(Patient.phone == norm_phone))
        if appt:
            return appt
    if patient_name:
        appt = db.scalar(stmt.where(func.lower(Patient.full_name).contains(patient_name.lower())))
        if appt:
            return appt
    if doctor_id:
        return db.scalar(stmt.where(Appointment.doctor_id == doctor_id))
    return None


def _localized(lang: LanguageLabel, templates: dict[LanguageLabel, str]) -> str:
    """Select localized response text with English fallback."""
    return templates.get(lang, templates["English"])


def _load_session(db: Session, session_id: str, default_lang: LanguageLabel) -> ConversationSession:
    """Load or create persisted conversation session."""
    session = db.get(ConversationSession, session_id)
    if session is None:
        session = ConversationSession(
            session_id=session_id,
            preferred_language=default_lang,
            pending_action_json=None,
            context_json="{}",
        )
        db.add(session)
        db.flush()
    return session


def _load_transcript(db: Session, session_id: str) -> list[TranscriptEntry]:
    """Load ordered transcript messages for a session."""
    rows = db.scalars(
        select(ConversationMessage)
        .where(ConversationMessage.session_id == session_id)
        .order_by(ConversationMessage.id.asc())
    ).all()
    return [
        TranscriptEntry(
            id=row.id,
            speaker="patient" if row.speaker == "patient" else "assistant",
            language=row.language,
            text=row.text,
            intent=row.intent,
            created_at=row.created_at,
        )
        for row in rows
    ]


def _load_booking_state(context: dict[str, Any]) -> AppointmentBookingState | None:
    """Deserialize persisted AppointmentBookingState from session context JSON."""
    raw = context.get("booking_state")
    if not raw or not isinstance(raw, dict):
        return None
    try:
        return AppointmentBookingState.model_validate(raw)
    except Exception:
        return None


def get_conversation_history(db: Session, session_id: str) -> ConversationHistoryResponse:
    """Return existing conversation history and pending confirmation state."""
    session = db.get(ConversationSession, session_id)
    pending = (
        PendingConfirmation.model_validate_json(session.pending_action_json)
        if session and session.pending_action_json
        else None
    )
    context = json.loads(session.context_json or "{}") if session else {}
    return ConversationHistoryResponse(
        session_id=session_id,
        preferred_language=session.preferred_language if session else "English",
        pending_confirmation=pending,
        booking_state=_load_booking_state(context),
        transcript=_load_transcript(db, session_id),
    )


def clear_conversation_history(db: Session, session_id: str) -> None:
    """Reset a conversation session's messages and pending state."""
    session = db.get(ConversationSession, session_id)
    if session:
        session.pending_action_json = None
        session.context_json = "{}"
    msgs = db.scalars(
        select(ConversationMessage).where(ConversationMessage.session_id == session_id)
    ).all()
    for msg in msgs:
        db.delete(msg)
    db.commit()


def _execute_confirmed_action(
    db: Session,
    pending: PendingConfirmation,
    language: LanguageLabel,
    settings: Settings,
    *,
    is_live_telephony: bool = False,
) -> tuple[ExecutedActionSummary | None, str]:
    """Execute a validated appointment mutation strictly after explicit confirmation."""
    if pending.action_type == "appointment_booking":
        try:
            booked = confirm_booking_transaction(
                db,
                settings,
                doctor_id=pending.doctor_id,
                appointment_date=pending.appointment_date,
                time_slot=pending.time_slot,
                patient_name=pending.patient_name,
                patient_phone=pending.patient_phone,
                visit_type="OPD Consultation",
                confirmed_by_patient=True,
                idempotency_key=pending.idempotency_key,
                actor="voice_receptionist",
                is_live_telephony=is_live_telephony,
            )
            cw_result = booked.get("cyberwave") or {}
            sms_res = booked.get("sms") or {}
            summary = ExecutedActionSummary(
                action_type="appointment_booking",
                appointment_id=booked["id"],
                status="confirmed",
                doctor_name=booked["doctor_name"],
                appointment_date=booked["appointment_date"],
                time_slot=booked["time_slot"],
                patient_name=booked["patient_name"],
                token_number=booked["token_number"],
                cyberwave_status=cw_result.get("status"),
                cyberwave_detail=cw_result.get("detail"),
                sms_status=sms_res.get("status"),
                sms_provider=sms_res.get("provider"),
                sms_message_id=sms_res.get("message_id"),
                sms_detail=sms_res.get("detail"),
            )
            reply = _localized(
                language,
                {
                    "English": f"Confirmed! Appointment booked for {booked['patient_name']} with {booked['doctor_name']} on {booked['appointment_date']} at {booked['time_slot']}. Your queue token is {booked['token_number']}.",
                    "Hinglish": f"Done, aapki appointment confirm ho gayi hai! {booked['patient_name']} ka appointment {booked['doctor_name']} ke saath {booked['appointment_date']} ko {booked['time_slot']} par book ho gaya hai. Aapka token {booked['token_number']} hai.",
                    "Hindi": f"पुष्टि हो गई! {booked['patient_name']} की अपॉइंटमेंट {booked['doctor_name']} के साथ {booked['appointment_date']} को {booked['time_slot']} बजे बुक हो गई है। आपका टोकन नंबर {booked['token_number']} है।",
                    "Marathi": f"नोंदणी पक्की झाली! {booked['patient_name']} यांची {booked['doctor_name']} यांच्यासोबत {booked['appointment_date']} रोजी {booked['time_slot']} ची अपॉइंटमेंट बुक झाली आहे. तुमचा टोकन क्रमांक {booked['token_number']} आहे.",
                },
            )
            return summary, reply
        except AppointmentConflictError:
            available = get_available_slots_for_doctor(db, pending.doctor_id, pending.appointment_date)
            alt = ", ".join(available[:3]) if available else "none"
            msg = _localized(
                language,
                {
                    "English": f"Sorry, {pending.time_slot} with {pending.doctor_name} on {pending.appointment_date} was just taken. Open slots: {alt}.",
                    "Hinglish": f"Sorry, {pending.doctor_name} ka {pending.time_slot} ({pending.appointment_date}) slot abhi book ho gaya. Available slots: {alt}.",
                    "Hindi": f"क्षमा करें, {pending.doctor_name} का {pending.time_slot} ({pending.appointment_date}) स्लॉट अभी बुक हो गया है। उपलब्ध स्लॉट: {alt}।",
                    "Marathi": f"माफ करा, {pending.doctor_name} यांचा {pending.time_slot} ({pending.appointment_date}) स्लॉट आत्ता बुक झाला. उपलब्ध स्लॉट: {alt}.",
                },
            )
            return None, msg
        except (AppointmentValidationError, AppointmentDatabaseError) as exc:
            return None, f"Could not complete booking: {exc}"

    if pending.action_type == "appointment_reschedule" and pending.appointment_id:
        target_slot = pending.new_time_slot or pending.time_slot
        try:
            updated = reschedule_appointment_transaction(
                db,
                appointment_id=pending.appointment_id,
                new_date=pending.appointment_date,
                new_time_slot=target_slot,
                confirmed_by_patient=True,
                actor="voice_receptionist",
            )
            summary = ExecutedActionSummary(
                action_type="appointment_reschedule",
                appointment_id=updated["id"],
                status="confirmed",
                doctor_name=updated["doctor_name"],
                appointment_date=updated["appointment_date"],
                time_slot=updated["time_slot"],
                patient_name=updated["patient_name"],
                token_number=updated.get("token_number"),
            )
            reply = _localized(
                language,
                {
                    "English": f"Done! Appointment #{updated['id']} with {updated['doctor_name']} has been rescheduled to {updated['appointment_date']} at {updated['time_slot']}.",
                    "Hinglish": f"Ho gaya! Appointment #{updated['id']} ({updated['doctor_name']}) ab {updated['appointment_date']} ko {updated['time_slot']} par reschedule kar di gayi hai.",
                    "Hindi": f"हो गया! {updated['doctor_name']} के साथ अपॉइंटमेंट #{updated['id']} अब {updated['appointment_date']} को {updated['time_slot']} बजे के लिए बदल दी गई है।",
                    "Marathi": f"झाले! {updated['doctor_name']} यांच्यासोबतची अपॉइंटमेंट #{updated['id']} आता {updated['appointment_date']} रोजी {updated['time_slot']} ला बदलली आहे.",
                },
            )
            return summary, reply
        except (AppointmentConflictError, AppointmentValidationError, AppointmentDatabaseError) as exc:
            return None, f"Could not reschedule appointment: {exc}"

    if pending.action_type == "appointment_cancel" and pending.appointment_id:
        try:
            cancelled = cancel_appointment_transaction(
                db,
                appointment_id=pending.appointment_id,
                confirmed_by_patient=True,
                reason="Cancelled via voice receptionist after explicit confirmation",
                actor="voice_receptionist",
            )
            summary = ExecutedActionSummary(
                action_type="appointment_cancel",
                appointment_id=cancelled["id"],
                status="cancelled",
                doctor_name=cancelled["doctor_name"],
                appointment_date=cancelled["appointment_date"],
                time_slot=cancelled["time_slot"],
                patient_name=cancelled["patient_name"],
                token_number=None,
            )
            reply = _localized(
                language,
                {
                    "English": f"Your appointment (#{cancelled['id']}) with {cancelled['doctor_name']} on {cancelled['appointment_date']} at {cancelled['time_slot']} has been cancelled.",
                    "Hinglish": f"{cancelled['doctor_name']} ke saath {cancelled['appointment_date']} ({cancelled['time_slot']}) ki appointment cancel kar di gayi hai.",
                    "Hindi": f"{cancelled['doctor_name']} के साथ {cancelled['appointment_date']} ({cancelled['time_slot']}) की अपॉइंटमेंट रद्द कर दी गई है।",
                    "Marathi": f"{cancelled['doctor_name']} यांच्यासोबतची {cancelled['appointment_date']} ({cancelled['time_slot']}) ची अपॉइंटमेंट रद्द केली आहे.",
                },
            )
            return summary, reply
        except (AppointmentValidationError, AppointmentDatabaseError) as exc:
            return None, f"Could not cancel appointment: {exc}"

    return None, "No valid pending action found."


def handle_voice_turn(
    db: Session,
    req: VoiceTurnRequest,
    llm_provider: LLMProvider,
    settings: Settings | None = None,
) -> VoiceTurnResponse:
    """Process one conversational turn using structured LLM intent + validated DB handlers."""
    runtime_settings = settings or get_settings()
    default_lang = SPEECH_CODE_TO_LANGUAGE.get(req.language_code, "English")
    session = _load_session(db, req.session_id, default_lang)

    prior_history = [
        {"speaker": m.speaker, "text": m.text, "intent": m.intent}
        for m in _load_transcript(db, req.session_id)[-8:]
    ]
    pending = (
        PendingConfirmation.model_validate_json(session.pending_action_json)
        if session.pending_action_json
        else None
    )
    context: dict[str, Any] = json.loads(session.context_json or "{}")

    clinic_context = get_clinic_context(db)
    clinic_info = clinic_context["clinic"]
    doctors_info = clinic_context["doctors"]

    patient_msg = ConversationMessage(
        session_id=req.session_id,
        speaker="patient",
        language=default_lang,
        text=req.message.strip(),
        intent="pending",
    )
    db.add(patient_msg)
    db.flush()

    is_live_tel_ctx = bool((context.get("telephony") or {}).get("is_live_telephony"))

    if req.explicit_action == "confirm" and pending is not None:
        executed, reply = _execute_confirmed_action(
            db, pending, default_lang, runtime_settings, is_live_telephony=is_live_tel_ctx
        )
        patient_msg.intent = pending.action_type
        session.pending_action_json = None
        b_state = _load_booking_state(context) or AppointmentBookingState(
            intent=pending.action_type,
            selected_doctor_id=pending.doctor_id,
            selected_doctor_name=pending.doctor_name,
            appointment_date=pending.appointment_date,
            appointment_time=pending.time_slot,
            patient_name=pending.patient_name,
            patient_phone=pending.patient_phone,
        )
        if executed:
            b_state.confirmation_status = "confirmed"
            b_state.slot_available = True
            b_state.pending_booking_id = executed.appointment_id
            b_state.pending_idempotency_key = pending.idempotency_key
        context["booking_state"] = b_state.model_dump()
        session.context_json = json.dumps(context)
        db.add(
            ConversationMessage(
                session_id=req.session_id,
                speaker="assistant",
                language=default_lang,
                text=reply,
                intent=pending.action_type,
            )
        )
        db.commit()
        return VoiceTurnResponse(
            session_id=req.session_id,
            intent=pending.action_type,
            detected_language=default_lang,
            speech_lang_code=LANGUAGE_TO_SPEECH_CODE[default_lang],  # type: ignore[arg-type]
            assistant_reply=reply,
            provider_used="validated-backend",
            mode="demo" if llm_provider.mode == "demo" else "live",
            requires_confirmation=False,
            pending_confirmation=None,
            booking_state=b_state,
            executed_action=executed,
            transcript=_load_transcript(db, req.session_id),
        )

    if req.explicit_action == "decline" and pending is not None:
        patient_msg.intent = pending.action_type
        session.pending_action_json = None
        b_state = _load_booking_state(context)
        if b_state:
            b_state.confirmation_status = "declined"
            context["booking_state"] = b_state.model_dump()
            session.context_json = json.dumps(context)
        reply = _localized(
            default_lang,
            {
                "English": "No problem, I have not made any changes to appointments. How else can I help?",
                "Hinglish": "Theek hai, maine appointment change nahi ki hai. Aur kya madad kar sakti hoon?",
                "Hindi": "ठीक है, मैंने अपॉइंटमेंट में कोई बदलाव नहीं किया है। मैं आपकी और क्या मदद कर सकती हूँ?",
                "Marathi": "ठीक आहे, मी अपॉइंटमेंटमध्ये कोणताही बदल केलेला नाही. आणखी काय मदत करू?",
            },
        )
        db.add(
            ConversationMessage(
                session_id=req.session_id,
                speaker="assistant",
                language=default_lang,
                text=reply,
                intent=pending.action_type,
            )
        )
        db.commit()
        return VoiceTurnResponse(
            session_id=req.session_id,
            intent=pending.action_type,
            detected_language=default_lang,
            speech_lang_code=LANGUAGE_TO_SPEECH_CODE[default_lang],  # type: ignore[arg-type]
            assistant_reply=reply,
            provider_used="validated-backend",
            mode="demo" if llm_provider.mode == "demo" else "live",
            requires_confirmation=False,
            pending_confirmation=None,
            booking_state=b_state,
            transcript=_load_transcript(db, req.session_id),
        )

    from app.services.llm_provider import _detect_explicit_language_request  # noqa: PLC0415

    # Reset explicit mid-session override only if the caller explicitly changed UI language dropdown
    if context.get("last_ui_language_code") and context.get("last_ui_language_code") != req.language_code:
        context.pop("explicit_language_override", None)
    context["last_ui_language_code"] = req.language_code

    explicit_lang_req = _detect_explicit_language_request(req.message)
    if explicit_lang_req:
        context["explicit_language_override"] = explicit_lang_req

    lang_code_override_map: dict[str, str] = {
        "English": "en-IN",
        "Hinglish": "hinglish",
        "Hindi": "hi-IN",
        "Marathi": "mr-IN",
    }
    effective_language_code = (
        lang_code_override_map.get(str(context["explicit_language_override"]), req.language_code)
        if context.get("explicit_language_override")
        else req.language_code
    )

    try:
        parsed, fallback_note = llm_provider.analyze_utterance(
            utterance=req.message,
            language_code=effective_language_code,
            history=prior_history,
            clinic_context=clinic_context,
            has_pending_confirmation=pending is not None,
            booking_state=context.get("booking_state"),
            clinic_timezone=runtime_settings.clinic_timezone,
            last_reliable_language=context.get("last_reliable_language") or session.preferred_language,
            lookup_state=context.get("lookup_state"),
        )
    except TypeError:
        try:
            parsed, fallback_note = llm_provider.analyze_utterance(
                utterance=req.message,
                language_code=effective_language_code,
                history=prior_history,
                clinic_context=clinic_context,
                has_pending_confirmation=pending is not None,
                booking_state=context.get("booking_state"),
                clinic_timezone=runtime_settings.clinic_timezone,
            )
        except TypeError:
            parsed, fallback_note = llm_provider.analyze_utterance(
                utterance=req.message,
                language_code=effective_language_code,
                history=prior_history,
                clinic_context=clinic_context,
                has_pending_confirmation=pending is not None,
            )

    lang = explicit_lang_req or parsed.language
    if parsed.confidence >= 0.72:
        context["last_reliable_language"] = lang

    # Preserve active field collection / lookup recovery when ASR returns malformed input
    existing_bstate = _load_booking_state(context)
    existing_lookup = context.get("lookup_state") or {}
    if parsed.confidence < 0.6 and parsed.intent not in (
        "greeting",
        "small_talk",
        "identity",
        "capabilities",
        "open_ended_help",
        "voice_check",
        "emergency",
        "human_handoff",
        "appointment_booking",
        "appointment_lookup",
        "queue_status",
    ):
        parsed.intent = "unknown"

    # Recovery: if user was in lookup/queue flow or name/phone collection and spoke noise, keep them in context!
    if parsed.intent == "unknown":
        if existing_lookup.get("step") in ("collecting_name", "collecting_phone", "confirming_lookup_phone", "confirming_caller_id_lookup", "selecting_appointment"):
            parsed.intent = existing_lookup.get("intent") or "appointment_lookup"
        elif existing_bstate and existing_bstate.workflow_step in (
            "collecting_patient_name",
            "collecting_contact",
            "confirming_phone_number",
            "confirming_caller_id",
            "confirming_doctor",
            "clarifying_time",
        ):
            parsed.intent = "appointment_booking"

    session.preferred_language = lang
    patient_msg.language = lang
    patient_msg.intent = parsed.intent

    entities = parsed.entities
    telephony_ctx: dict[str, Any] = context.get("telephony") or {}
    caller_id_verified = bool(telephony_ctx.get("caller_id_verified"))
    caller_id_masked = telephony_ctx.get("caller_number_masked") if caller_id_verified else None
    appointment_reference: str | None = None
    conversation_ended = False
    spoken_clinic = re.sub(r"\s*\(Demo\)\s*$", "", clinic_info["name"]).strip() or clinic_info["name"]

    booking_state = existing_bstate or AppointmentBookingState()
    workflow_step_before = booking_state.workflow_step
    debug_available_slots: list[str] = []
    clarification_reason: str | None = None

    actual_mode = "demo" if (llm_provider.mode == "demo" or fallback_note) else "live"
    provider_used = (
        f"{llm_provider.provider_name}-fallback" if fallback_note else llm_provider.provider_name
    )

    # Guard: repeated spoken confirmation right after booking was already confirmed must be idempotent
    if (
        pending is None
        and booking_state.workflow_step == "booking_confirmed"
        and booking_state.pending_booking_id
        and parsed.confirmation_decision == "confirm"
        and (not entities.doctor_id or entities.doctor_id == booking_state.selected_doctor_id)
        and "doctor" not in req.message.lower()
        and "dr." not in req.message.lower()
        and not entities.appointment_date
        and not entities.time_slot
    ):
        existing_appt = db.scalar(
            select(Appointment).where(Appointment.id == booking_state.pending_booking_id)
        )
        ref_str = format_booking_reference(booking_state.pending_booking_id)
        if existing_appt is not None:
            doc_obj = db.scalar(select(Doctor).where(Doctor.id == existing_appt.doctor_id))
            doc_name = doc_obj.name if doc_obj else (booking_state.selected_doctor_name or "doctor")
            tok_obj = db.scalar(
                select(QueueToken).where(QueueToken.appointment_id == existing_appt.id)
            )
            tok_str = tok_obj.token_number if tok_obj else None
            spoken_d = _format_spoken_date(existing_appt.appointment_date, lang, runtime_settings.clinic_timezone)
            spoken_t = _format_spoken_time(existing_appt.time_slot, lang)
            tok_en = f" Queue token: {tok_str}." if tok_str else ""
            tok_hg = f" Queue token {tok_str} hai." if tok_str else ""
            tok_hi = f" कतार टोकन: {tok_str}।" if tok_str else ""
            tok_mr = f" रांग टोकन: {tok_str}." if tok_str else ""
            reply = _localized(
                lang,
                {
                    "English": f"Your appointment with {doc_name} on {spoken_d} at {spoken_t} is already confirmed (Booking Reference: {ref_str}).{tok_en}",
                    "Hinglish": f"Aapki appointment pehle hi confirm ho chuki hai — {doc_name}, {spoken_d} at {spoken_t} (Booking Reference: {ref_str}).{tok_hg}",
                    "Hindi": f"आपकी अपॉइंटमेंट पहले ही कन्फर्म हो चुकी है — {doc_name}, {spoken_d}, {spoken_t} (बुकिंग रेफरेंस: {ref_str})।{tok_hi}",
                    "Marathi": f"तुमची अपॉइंटमेंट आधीच कन्फर्म झाली आहे — {doc_name}, {spoken_d} {spoken_t} (बुकिंग रेफरन्स: {ref_str}).{tok_mr}",
                },
            )
            context["booking_state"] = booking_state.model_dump()
            session.context_json = json.dumps(context)
            db.add(
                ConversationMessage(
                    session_id=req.session_id,
                    speaker="assistant",
                    language=lang,
                    text=reply,
                    intent="appointment_booking",
                )
            )
            db.commit()
            return VoiceTurnResponse(
                session_id=req.session_id,
                intent="appointment_booking",
                detected_language=lang,
                speech_lang_code=LANGUAGE_TO_SPEECH_CODE[lang],  # type: ignore[arg-type]
                assistant_reply=reply,
                provider_used=provider_used,
                mode=actual_mode,  # type: ignore[arg-type]
                fallback_note=fallback_note,
                requires_confirmation=False,
                pending_confirmation=None,
                booking_state=booking_state,
                appointment_reference=ref_str,
                transcript=_load_transcript(db, req.session_id),
            )

    if (
        booking_state.confirmation_status in ("confirmed", "declined")
        and parsed.intent == "appointment_booking"
        and pending is None
    ):
        # Reset booking slot state cleanly for a brand-new booking
        booking_state = AppointmentBookingState(
            intent="appointment_booking",
            workflow_step="selecting_doctor",
            patient_name=context.get("patient_name"),
            patient_phone=context.get("patient_phone"),
        )

    if entities.doctor_id and entities.doctor_id != booking_state.selected_doctor_id:
        context["doctor_id"] = entities.doctor_id
        booking_state.selected_doctor_id = entities.doctor_id
        booking_state.slot_available = None
        booking_state.offered_alternative_slot = None
        booking_state.offered_alternative_date = None
        booking_state.doctor_confirmed = (
            False
            if entities.doctor_match_type == "fuzzy"
            and not (entities.appointment_date or booking_state.appointment_date)
            and not (entities.time_slot or booking_state.appointment_time)
            else True
        )
        session.pending_action_json = None
        pending = None
    if entities.doctor_name:
        context["doctor_name"] = entities.doctor_name
        if entities.doctor_name != booking_state.selected_doctor_name:
            booking_state.selected_doctor_name = entities.doctor_name
            booking_state.slot_available = None
            booking_state.offered_alternative_slot = None
            if entities.doctor_match_type == "fuzzy" and not (
                entities.appointment_date or booking_state.appointment_date or entities.time_slot or booking_state.appointment_time
            ):
                booking_state.doctor_confirmed = False
        if not entities.doctor_id:
            matched_doc = _resolve_doctor(db, entities.doctor_name, allow_default=False)
            if matched_doc:
                if matched_doc.id != booking_state.selected_doctor_id:
                    booking_state.slot_available = None
                    booking_state.offered_alternative_slot = None
                context["doctor_id"] = matched_doc.id
                booking_state.selected_doctor_id = matched_doc.id
                booking_state.selected_doctor_name = matched_doc.name
    previous_date = booking_state.appointment_date
    if entities.appointment_date and entities.appointment_date != previous_date:
        context["appointment_date"] = entities.appointment_date
        booking_state.appointment_date = entities.appointment_date
        booking_state.slot_available = None
        booking_state.offered_alternative_slot = None
        booking_state.offered_alternative_date = None
        booking_state.doctor_confirmed = True
        session.pending_action_json = None
        pending = None
        # When switching dates without specifying a new time in this utterance, drop stale slot selection
        if (
            not entities.time_slot
            and not entities.time_ambiguous
            and (
                previous_date is not None
                or workflow_step_before in ("offering_alternative", "collecting_patient_name", "collecting_contact", "awaiting_confirmation")
            )
        ):
            booking_state.appointment_time = None
            booking_state.ambiguous_time_display = None
    if entities.time_slot:
        context["time_slot"] = entities.time_slot
        booking_state.appointment_time = entities.time_slot
        booking_state.ambiguous_time_display = None
        booking_state.offered_alternative_slot = None
        booking_state.doctor_confirmed = True
    elif entities.time_ambiguous and entities.ambiguous_time_display:
        booking_state.appointment_time = None
        booking_state.ambiguous_time_display = entities.ambiguous_time_display
        booking_state.slot_available = None
    elif entities.incomplete_time_detected:
        booking_state.appointment_time = None
        booking_state.ambiguous_time_display = None
        booking_state.slot_available = None
    if entities.patient_name:
        context["patient_name"] = entities.patient_name
        booking_state.patient_name = entities.patient_name
    if entities.patient_phone:
        context["patient_phone"] = entities.patient_phone
        booking_state.patient_phone = entities.patient_phone
        context.pop("phone_capture_buffer", None)
        context.pop("phone_capture_chunks", None)
        context.pop("phone_capture_confirming", None)

    context["booking_state"] = booking_state.model_dump()
    session.context_json = json.dumps(context)

    # 1. Emergency escalation & diagnosis/prescription guardrail
    if parsed.safety_blocked or parsed.intent == "emergency":
        is_emergency = parsed.emergency_escalated or parsed.intent == "emergency"
        if is_emergency:
            create_human_review_task(
                db=db,
                settings=runtime_settings,
                session_id=req.session_id,
                patient_name=context.get("patient_name") or "URGENT CALLER",
                reason="URGENT: Medical Emergency Escalation",
                summary=f"Emergency utterance detected: {req.message.strip()}",
            )
            reply = _localized(
                lang,
                {
                    "English": (
                        "This sounds like a medical emergency. Please call 108 or 112 immediately, "
                        "or go to the nearest hospital emergency casualty right away. Do not wait for an OPD appointment."
                    ),
                    "Hinglish": (
                        "Yeh medical emergency lag rahi hai. Kripya turant 108 ya 112 par call karein "
                        "ya nazdeeki hospital ke emergency ward mein jaayein. OPD slot ka intezaar na karein."
                    ),
                    "Hindi": (
                        "यह मेडिकल इमरजेंसी लग रही है। कृपया तुरंत 108 या 112 पर कॉल करें "
                        "या नजदीकी अस्पताल के इमरजेंसी वार्ड में जाएं।"
                    ),
                    "Marathi": (
                        "ही वैद्यकीय आणीबाणी (Emergency) वाटत आहे. कृपया ताबडतोब १०८ किंवा ११२ वर कॉल करा "
                        "किंवा जवळच्या रुग्णालयाच्या इमर्जन्सी विभागात जा."
                    ),
                },
            )
        else:
            reply = _localized(
                lang,
                {
                    "English": (
                        "I'm at the reception desk, so I cannot diagnose conditions or prescribe medicines. "
                        "Would you like me to check a doctor's slot or book an OPD consultation?"
                    ),
                    "Hinglish": (
                        "Main clinic receptionist hoon, medical diagnosis ya dawai prescribe nahi kar sakta. "
                        "Kya main aapke liye doctor ka appointment book kar doon?"
                    ),
                    "Hindi": (
                        "मैं क्लिनिक रिसेप्शनिस्ट हूँ और बीमारी की जांच या दवाई नहीं बता सकता। "
                        "क्या मैं आपके लिए डॉक्टर की अपॉइंटमेंट बुक कर दूँ?"
                    ),
                    "Marathi": (
                        "मी क्लिनिक रिसेप्शनिस्ट आहे; मी आजाराचे निदान किंवा औषधे सुचवू शकत नाही. "
                        "मी तुमच्यासाठी डॉक्टरांची अपॉइंटमेंट बुक करू का?"
                    ),
                },
            )
        db.add(
            ConversationMessage(
                session_id=req.session_id,
                speaker="assistant",
                language=lang,
                text=reply,
                intent=parsed.intent,
            )
        )
        db.commit()
        return VoiceTurnResponse(
            session_id=req.session_id,
            intent=parsed.intent,
            detected_language=lang,
            speech_lang_code=LANGUAGE_TO_SPEECH_CODE[lang],  # type: ignore[arg-type]
            assistant_reply=reply,
            provider_used=provider_used,
            mode=actual_mode,  # type: ignore[arg-type]
            fallback_note=fallback_note,
            safety_blocked=True,
            emergency_escalated=is_emergency,
            pending_confirmation=pending,
            transcript=_load_transcript(db, req.session_id),
        )

    # 2. Pending confirmation resolution via voice/text (allow last-minute phone correction without losing booking)
    if pending is not None and pending.action_type == "appointment_booking" and parsed.confirmation_decision != "confirm":
        pending_p_fix = parse_phone_capture_input(req.message)
        if pending_p_fix["action"] in ("restart", "backspace", "replace_last"):
            if pending_p_fix["action"] == "replace_last" and pending.patient_phone and pending_p_fix.get("replacement_digit"):
                candidate_p = pending.patient_phone[:-1] + str(pending_p_fix["replacement_digit"])
                valid_p = validate_and_normalize_phone(candidate_p)
                if valid_p:
                    pending.patient_phone = valid_p
                    booking_state.patient_phone = valid_p
                    context["patient_phone"] = valid_p
                    shown_p = mask_phone_number(valid_p) if context.get("caller_id_accepted") else format_phone_digit_groups(valid_p)
                    pending.summary = f"Book {pending.doctor_name} on {pending.appointment_date} at {pending.time_slot} for {pending.patient_name} ({shown_p})"
                    session.pending_action_json = pending.model_dump_json()
                    context["booking_state"] = booking_state.model_dump()
                    session.context_json = json.dumps(context)
                    spoken_t = _format_spoken_time(pending.time_slot, lang)
                    confirm_d = _format_spoken_date(pending.appointment_date, lang, runtime_settings.clinic_timezone)
                    reply = _localized(
                        lang,
                        {
                            "English": f"Updated mobile number to {shown_p}. Should I confirm your appointment with {pending.doctor_name} {confirm_d} at {spoken_t}?",
                            "Hinglish": f"Number update kar diya hai ({shown_p}). Kya {confirm_d}, {spoken_t} ki appointment {pending.doctor_name} ke saath confirm kar doon?",
                            "Hindi": f"नंबर अपडेट कर दिया है ({shown_p})। क्या {confirm_d}, {spoken_t} की अपॉइंटमेंट {pending.doctor_name} के साथ कन्फर्म कर दूँ?",
                            "Marathi": f"नंबर अपडेट केला आहे ({shown_p}). {confirm_d} {spoken_t} ची अपॉइंटमेंट {pending.doctor_name} यांच्यासोबत कन्फर्म करू का?",
                        },
                    )
                    db.add(ConversationMessage(session_id=req.session_id, speaker="assistant", language=lang, text=reply, intent="appointment_booking"))
                    db.commit()
                    return VoiceTurnResponse(
                        session_id=req.session_id,
                        intent="appointment_booking",
                        detected_language=lang,
                        speech_lang_code=LANGUAGE_TO_SPEECH_CODE[lang],  # type: ignore[arg-type]
                        assistant_reply=reply,
                        provider_used=provider_used,
                        mode=actual_mode,  # type: ignore[arg-type]
                        fallback_note=fallback_note,
                        requires_confirmation=True,
                        pending_confirmation=pending,
                        booking_state=booking_state,
                        transcript=_load_transcript(db, req.session_id),
                    )
            # Restart / backspace phone number cleanly while keeping doctor, date, time, and name intact
            prior_phone = pending.patient_phone or ""
            session.pending_action_json = None
            pending = None
            booking_state.patient_phone = None
            booking_state.confirmation_status = "collecting"
            booking_state.workflow_step = "collecting_contact"
            context.pop("patient_phone", None)
            if pending_p_fix["action"] == "backspace" and prior_phone:
                new_buf = prior_phone[:-1]
                context["phone_capture_buffer"] = new_buf
                context["phone_capture_chunks"] = 1
                reply = _localized(
                    lang,
                    {
                        "English": f"Removed the last digit. Please share the remaining {10 - len(new_buf)} digits.",
                        "Hinglish": f"Aakhri digit hata diya hai. Abhi {len(new_buf)} digits mile hain. Baaki {10 - len(new_buf)} digits bataiye.",
                        "Hindi": f"आखिरी अंक हटा दिया है। अभी {len(new_buf)} अंक मिले हैं। बाकी {10 - len(new_buf)} अंक बताइए।",
                        "Marathi": f"शेवटचा अंक काढला आहे. आतापर्यंत {len(new_buf)} अंक मिळाले आहेत. पुढील {10 - len(new_buf)} अंक सांगा.",
                    },
                )
            else:
                context["phone_capture_buffer"] = ""
                context["phone_capture_chunks"] = 0
                reply = _localized(
                    lang,
                    {
                        "English": "Okay, I cleared that number. Please tell me your phone number again.",
                        "Hinglish": "Theek hai, pehle wale digits hata diye hain. Apna phone number shuru se bataiye.",
                        "Hindi": "ठीक है, पहले वाले अंक हटा दिए हैं। कृपया अपना फोन नंबर शुरू से बताएं।",
                        "Marathi": "ठीक आहे, आधीचे अंक काढले आहेत. कृपया तुमचा फोन नंबर सुरुवातीपासून सांगा.",
                    },
                )
            context["phone_capture_confirming"] = False
            context["booking_state"] = booking_state.model_dump()
            session.context_json = json.dumps(context)
            pc_state = _build_phone_capture_state(context, booking_state, context.get("lookup_state") or {}, runtime_settings)
            db.add(ConversationMessage(session_id=req.session_id, speaker="assistant", language=lang, text=reply, intent="appointment_booking"))
            db.commit()
            return VoiceTurnResponse(
                session_id=req.session_id,
                intent="appointment_booking",
                detected_language=lang,
                speech_lang_code=LANGUAGE_TO_SPEECH_CODE[lang],  # type: ignore[arg-type]
                assistant_reply=reply,
                provider_used=provider_used,
                mode=actual_mode,  # type: ignore[arg-type]
                fallback_note=fallback_note,
                requires_confirmation=False,
                pending_confirmation=None,
                booking_state=booking_state,
                phone_capture=pc_state,
                transcript=_load_transcript(db, req.session_id),
            )

    # Handle mid-confirmation time changes smoothly by returning to slot selection
    if (
        pending is not None
        and pending.action_type == "appointment_booking"
        and parsed.confirmation_decision not in ("confirm", "decline")
        and (
            entities.time_slot
            or entities.time_ambiguous
            or any(
                p in req.message.lower()
                for p in ("change time", "time badal", "dusra time", "alag time", "different time")
            )
        )
    ):
        session.pending_action_json = None
        pending = None
        booking_state.confirmation_status = "collecting"
        booking_state.workflow_step = "selecting_time"
        if not entities.time_slot:
            booking_state.appointment_time = None
            booking_state.ambiguous_time_display = None
        parsed.intent = "appointment_booking"

    if pending is not None and parsed.confirmation_decision == "confirm":
        booking_state.workflow_step = "booking_in_progress"
        executed, reply = _execute_confirmed_action(
            db, pending, lang, runtime_settings, is_live_telephony=bool(telephony_ctx.get("is_live_telephony"))
        )
        session.pending_action_json = None
        if executed:
            booking_state.confirmation_status = "confirmed"
            booking_state.workflow_step = "booking_confirmed"
            booking_state.slot_available = True
            booking_state.pending_booking_id = executed.appointment_id
            booking_state.pending_idempotency_key = pending.idempotency_key
            context["booking_state"] = booking_state.model_dump()
            session.context_json = json.dumps(context)
        else:
            booking_state.workflow_step = "booking_failed"
            context["booking_state"] = booking_state.model_dump()
            session.context_json = json.dumps(context)
        db.add(
            ConversationMessage(
                session_id=req.session_id,
                speaker="assistant",
                language=lang,
                text=reply,
                intent=pending.action_type,
            )
        )
        db.commit()
        return VoiceTurnResponse(
            session_id=req.session_id,
            intent=pending.action_type,
            detected_language=lang,
            speech_lang_code=LANGUAGE_TO_SPEECH_CODE[lang],  # type: ignore[arg-type]
            assistant_reply=reply,
            provider_used=provider_used,
            mode=actual_mode,  # type: ignore[arg-type]
            fallback_note=fallback_note,
            requires_confirmation=False,
            pending_confirmation=None,
            booking_state=booking_state,
            executed_action=executed,
            transcript=_load_transcript(db, req.session_id),
        )

    if pending is not None and parsed.confirmation_decision == "decline":
        session.pending_action_json = None
        booking_state.confirmation_status = "declined"
        context["booking_state"] = booking_state.model_dump()
        session.context_json = json.dumps(context)
        reply = _localized(
            lang,
            {
                "English": "Okay, cancelled that request. Nothing was changed. How else can I assist you?",
                "Hinglish": "Theek hai, request cancel kar di gayi hai. Koi change nahi hua. Aur kya madad chahiye?",
                "Hindi": "ठीक है, यह अनुरोध रद्द कर दिया गया है। कोई बदलाव नहीं किया गया।",
                "Marathi": "ठीक आहे, ही विनंती रद्द केली आहे. कोणताही बदल केलेला नाही.",
            },
        )
        db.add(
            ConversationMessage(
                session_id=req.session_id,
                speaker="assistant",
                language=lang,
                text=reply,
                intent=pending.action_type,
            )
        )
        db.commit()
        return VoiceTurnResponse(
            session_id=req.session_id,
            intent=pending.action_type,
            detected_language=lang,
            speech_lang_code=LANGUAGE_TO_SPEECH_CODE[lang],  # type: ignore[arg-type]
            assistant_reply=reply,
            provider_used=provider_used,
            mode=actual_mode,  # type: ignore[arg-type]
            fallback_note=fallback_note,
            requires_confirmation=False,
            pending_confirmation=None,
            booking_state=booking_state,
            transcript=_load_transcript(db, req.session_id),
        )

    # 3. Intent Handlers
    new_pending: PendingConfirmation | None = None
    requires_confirmation = False
    source_citation: SourceCitation | None = None
    reply = ""

    if explicit_lang_req and parsed.intent in ("unknown", "small_talk", "greeting") and not any(
        [entities.doctor_id, entities.doctor_name, entities.appointment_date, entities.time_slot, entities.patient_name, entities.patient_phone]
    ):
        reply = _localized(
            lang,
            {
                "English": "Sure, I'll speak in English. How can I help you today?",
                "Hinglish": "Sure, ab main Hinglish mein baat karungi. Bataiye, kya help chahiye?",
                "Hindi": "जी ज़रूर, अब मैं हिंदी में बात करूँगी। बताइए, मैं आपकी क्या मदद कर सकती हूँ?",
                "Marathi": "हो नक्की, आता मी मराठीत बोलेन. सांगा, तुम्हाला कशात मदत हवी आहे?",
            },
        )
    elif parsed.intent == "greeting":
        lowered_greet = req.message.lower()
        morning_prefix = (
            "Good morning! "
            if "morning" in lowered_greet
            else ("Good afternoon! " if "afternoon" in lowered_greet else ("Good evening! " if "evening" in lowered_greet else ""))
        )
        if not context.get("has_greeted") or context.get("greeted_language") != lang:
            reply = build_clinic_greeting(clinic_info["name"], lang, time_prefix=morning_prefix)
            context["has_greeted"] = True
            context["greeted_language"] = lang
            session.context_json = json.dumps(context)
        else:
            reply = _localized(
                lang,
                {
                    "English": "Hi! I'm right here — how can I help you next?",
                    "Hinglish": "Hi! Kaise help kar sakti hoon?",
                    "Hindi": "जी बिल्कुल! बताइए, मैं आपकी क्या मदद कर सकती हूँ?",
                    "Marathi": "हो, मी इथेच आहे! सांगा, पुढे काय मदत करू?",
                },
            )

    elif parsed.intent == "small_talk":
        lowered_st = req.message.lower()
        st_kind = entities.small_talk_kind
        if st_kind == "goodbye" or any(w in lowered_st for w in ("bye", "goodbye", "see you", "alvida", "chalo bye", "बाय", "अलविदा")):
            conversation_ended = True
            reply = _localized(
                lang,
                {
                    "English": f"Thank you for calling {spoken_clinic}. Take care!",
                    "Hinglish": f"Thank you for calling {spoken_clinic}. Take care!",
                    "Hindi": f"{spoken_clinic} में कॉल करने के लिए धन्यवाद। अपना ख्याल रखिएगा, नमस्ते!",
                    "Marathi": f"{spoken_clinic} ला कॉल केल्याबद्दल धन्यवाद. स्वतःची काळजी घ्या!",
                },
            )
        elif st_kind == "thanks" or any(w in lowered_st for w in ("thank", "dhanyawad", "shukriya", "धन्यवाद")):
            reply = _localized(
                lang,
                {
                    "English": "You're welcome! Let me know if you need anything else.",
                    "Hinglish": "You're welcome! Aur koi help chahiye?",
                    "Hindi": "कोई बात नहीं! कुछ और मदद चाहिए तो बताइए।",
                    "Marathi": "काही हरकत नाही! आणखी काही मदत लागली तर सांगा.",
                },
            )
        elif st_kind == "repeat":
            prev_assistant = next(
                (item["text"] for item in reversed(prior_history) if item.get("speaker") == "assistant"),
                None,
            )
            if prev_assistant:
                reply = _localized(
                    lang,
                    {
                        "English": f"Sure, repeating that: {prev_assistant}",
                        "Hinglish": f"Sure, main dobara bata deti hoon: {prev_assistant}",
                        "Hindi": f"ज़रूर, मैं दोबारा बताती हूँ: {prev_assistant}",
                        "Marathi": f"नक्की, मी पुन्हा सांगते: {prev_assistant}",
                    },
                )
            else:
                reply = _localized(
                    lang,
                    {
                        "English": "How can I help you with appointments or clinic details?",
                        "Hinglish": "Bataiye, appointment ya clinic ke baare mein kya help karoon?",
                        "Hindi": "बताइए, अपॉइंटमेंट या क्लिनिक के बारे में क्या मदद करूँ?",
                        "Marathi": "सांगा, अपॉइंटमेंट किंवा क्लिनिकबद्दल काय मदत करू?",
                    },
                )
        elif st_kind == "compliment" or any(
            w in lowered_st
            for w in ("आवडते", "आवडतो", "छान", "मस्त", "भारी", "pasand", "good job", "nice", "great", "awesome", "bahut achha", "bahut badhiya")
        ):
            reply = _localized(
                lang,
                {
                    "English": "Thank you! How can I help you with the clinic today?",
                    "Hinglish": "Shukriya! Clinic se judi kya madad karoon?",
                    "Hindi": "धन्यवाद! क्लिनिक से जुड़ी क्या मदद करूँ?",
                    "Marathi": "धन्यवाद! मला तुमची मदत करायला नेहमीच आवडते. क्लिनिकबद्दल काय मदत करू?",
                },
            )
        elif st_kind == "acknowledgement" or lowered_st.strip(" .!।") in {
            "ok", "okay", "hmm", "hm", "uh huh", "haan", "ji", "ho", "yes", "yeah", "right", "achha", "theek hai", "thik hai", "ठीक है", "fine", "perfect"
        }:
            reply = _localized(
                lang,
                {
                    "English": "Perfect, I'm listening — go ahead.",
                    "Hinglish": "Perfect!",
                    "Hindi": "ठीक है, आगे बताइए।",
                    "Marathi": "ठीक आहे, पुढे सांगा.",
                },
            )
        else:
            reply = _localized(
                lang,
                {
                    "English": "I'm doing well, thank you! How can I help you today?",
                    "Hinglish": "Main bilkul theek hoon, thanks! Bataiye, kya madad chahiye?",
                    "Hindi": "मैं बिल्कुल ठीक हूँ, धन्यवाद! बताइए, मैं आपकी क्या मदद कर सकती हूँ?",
                    "Marathi": "मी मजेत आहे, धन्यवाद! सांगा, मी तुमची कशी मदत करू?",
                },
            )

    elif parsed.intent == "identity":
        reply = _localized(
            lang,
            {
                "English": "I'm AwaazDesk, the clinic's AI receptionist. I can help with appointments, doctor timings, queue tokens, or connect you to human staff.",
                "Hinglish": "Mera naam AwaazDesk hai, main clinic ki AI receptionist hoon. Bataiye, main aapki kya madad kar sakti hoon?",
                "Hindi": "मेरा नाम AwaazDesk है, मैं क्लिनिक की AI रिसेप्शनिस्ट हूँ। बताइए, मैं आपकी क्या मदद कर सकती हूँ?",
                "Marathi": "माझं नाव AwaazDesk आहे, मी क्लिनिकची AI रिसेप्शनिस्ट आहे. सांगा, मी तुमची कशी मदत करू?",
            },
        )

    elif parsed.intent == "capabilities":
        reply = _localized(
            lang,
            {
                "English": (
                    "I can help book, reschedule, or cancel appointments, check doctor availability "
                    "and clinic hours, share queue status, or connect you with our front desk staff. What do you need?"
                ),
                "Hinglish": (
                    "Main appointments book, reschedule ya cancel kar sakti hoon, doctors ki availability, "
                    "clinic timings aur queue status bata sakti hoon, ya front desk se connect kar sakti hoon. Bataiye, kya madad karoon?"
                ),
                "Hindi": (
                    "मैं अपॉइंटमेंट बुक, रीशेड्यूल या रद्द कर सकती हूँ, डॉक्टर की उपलब्धता, क्लिनिक का समय "
                    "और टोकन स्थिति बता सकती हूँ, और क्लिनिक स्टाफ से बात करा सकती हूँ। बताइए, क्या मदद करूँ?"
                ),
                "Marathi": (
                    "मी अपॉइंटमेंट बुक करणे, बदलणे किंवा रद्द करणे, डॉक्टरांची उपलब्धता, क्लिनिकची वेळ "
                    "आणि टोकन स्थिती सांगू शकते, तसेच क्लिनिक स्टाफशी जोडून देऊ शकते. सांगा, तुम्हाला कशात मदत हवी आहे?"
                ),
            },
        )

    elif parsed.intent == "open_ended_help":
        lowered_help = req.message.lower()
        if any(w in lowered_help for w in ("wait", "stop", "another question", "dusra sawal", "आणखी एक प्रश्न", "थांबा", "रुको")):
            reply = _localized(
                lang,
                {
                    "English": "Sure, I've paused. Go ahead with your question!",
                    "Hinglish": "Ji bilkul, main ruk gayi hoon. Bataiye, kya poochna tha?",
                    "Hindi": "जी बिल्कुल, मैं रुक गई हूँ। बताइए, आपका क्या सवाल है?",
                    "Marathi": "हो नक्की, मी थांबले आहे. विचारा, तुमचा पुढचा प्रश्न काय आहे?",
                },
            )
        else:
            reply = _localized(
                lang,
                {
                    "English": "Of course! Please go ahead and tell me what you need help with.",
                    "Hinglish": "Haan ji, bilkul. Bataiye, aapko kis cheez mein madad chahiye?",
                    "Hindi": "हाँ जी, बिल्कुल। बताइए, आपको किस चीज़ में मदद चाहिए?",
                    "Marathi": "हो नक्की! सांगा, तुम्हाला नेमकी कशात मदत हवी आहे?",
                },
            )

    elif parsed.intent == "voice_check":
        reply = _localized(
            lang,
            {
                "English": "Yes, I can hear you clearly. How can I help?",
                "Hinglish": "Haan ji, aapki awaaz bilkul aa rahi hai. Bataiye.",
                "Hindi": "हाँ जी, आपकी आवाज़ बिल्कुल आ रही है। बताइए।",
                "Marathi": "हो जी, तुमचा आवाज मला स्पष्ट ऐकू येतोय. सांगा, कशी मदत करू?",
            },
        )

    elif parsed.intent == "clinic_info":
        cached = get_latest_cached_knowledge(db) or retrieve_clinic_knowledge(
            db, runtime_settings, query=clinic_info["name"]
        )
        if cached and cached.get("source_url"):
            source_citation = SourceCitation(
                source_url=cached["source_url"],
                retrieved_at=cached["retrieved_at"],
                provider=cached["provider"],
                mode=cached["mode"],
                cached=bool(cached.get("cached", False)),
            )
        reply = _localized(
            lang,
            {
                "English": (
                    f"{clinic_info['name']} is located at {clinic_info['address']}. "
                    f"Hours: {clinic_info['hours_summary']}. Standard OPD fee starts at ₹{clinic_info['consultation_fee_inr']}. "
                    f"Phone: {clinic_info['phone']}."
                ),
                "Hinglish": (
                    f"{clinic_info['name']} ka address hai: {clinic_info['address']}. "
                    f"Clinic timings: {clinic_info['hours_summary']}. Consultation fee ₹{clinic_info['consultation_fee_inr']} se shuru hoti hai."
                ),
                "Hindi": (
                    f"{clinic_info['name']} का पता: {clinic_info['address']}। "
                    f"समय: {clinic_info['hours_summary']}। परामर्श शुल्क ₹{clinic_info['consultation_fee_inr']} से शुरू होता है।"
                ),
                "Marathi": (
                    f"{clinic_info['name']} चा पत्ता: {clinic_info['address']}. "
                    f"वेळ: {clinic_info['hours_summary']}. तपासणी फी ₹{clinic_info['consultation_fee_inr']} पासून सुरू होते."
                ),
            },
        )

    elif parsed.intent == "doctor_availability":
        lowered_msg = req.message.lower()
        asking_slots = any(
            w in lowered_msg
            for w in (
                "slot", "slots", "available", "availability", "khali", "rikama",
                "kitne baje", "स्लॉट", "कधी मिळेल", "kal", "udya", "today", "tomorrow",
            )
        ) and not ("doctor" in lowered_msg and any(w in lowered_msg for w in ("timing", "timings")))
        unmatched_name = entities.unmatched_doctor_name or (
            str(context.get("last_unmatched_doctor"))
            if not entities.doctor_name
            and not entities.requested_specialty
            and context.get("last_unmatched_doctor")
            and not context.get("doctor_name")
            else None
        )
        requested_doc_name = entities.doctor_name or context.get("doctor_name")
        target_date = entities.appointment_date or context.get("appointment_date") or clinic_today(runtime_settings.clinic_timezone).isoformat()
        spoken_date = _format_spoken_date(target_date, lang, runtime_settings.clinic_timezone)

        if unmatched_name:
            context["last_unmatched_doctor"] = unmatched_name
            context.pop("doctor_id", None)
            context.pop("doctor_name", None)
            session.context_json = json.dumps(context)
            doc_lines = ", ".join(
                f"{d['name']} ({d['specialty']})" if d.get("specialty") else str(d["name"])
                for d in doctors_info
            )
            reply = _localized(
                lang,
                {
                    "English": f"I could not find {unmatched_name} in our clinic records. Our clinic doctors are: {doc_lines}.",
                    "Hinglish": f"{unmatched_name} hamare clinic records mein nahi hain. Hamare clinic mein yeh doctors hain: {doc_lines}.",
                    "Hindi": f"{unmatched_name} हमारे क्लिनिक रिकॉर्ड में नहीं हैं। हमारे क्लिनिक में ये डॉक्टर उपलब्ध हैं: {doc_lines}।",
                    "Marathi": f"{unmatched_name} आमच्या क्लिनिकच्या नोंदीत नाहीत. आमच्या क्लिनिकमध्ये हे डॉक्टर आहेत: {doc_lines}.",
                },
            )
        elif entities.doctor_query_kind == "specialty_search" and entities.requested_specialty:
            spec_matches = match_doctors_by_specialty(entities.requested_specialty, doctors_info)
            context.pop("last_unmatched_doctor", None)
            if len(spec_matches) == 1:
                context["doctor_id"] = int(spec_matches[0]["id"])
                context["doctor_name"] = str(spec_matches[0]["name"])
            else:
                context.pop("doctor_id", None)
                context.pop("doctor_name", None)
            session.context_json = json.dumps(context)
            reply = build_specialty_match_reply(
                entities.requested_specialty,
                spec_matches,
                doctors_info,
                lang,
            )
        elif entities.doctor_query_kind == "specialization":
            context.pop("last_unmatched_doctor", None)
            if requested_doc_name:
                doctor = _resolve_doctor(db, requested_doc_name, allow_default=False)
                if not doctor:
                    doc_lines = ", ".join(
                        f"{d['name']} ({d['specialty']})" if d.get("specialty") else str(d["name"])
                        for d in doctors_info
                    )
                    reply = _localized(
                        lang,
                        {
                            "English": f"I could not find '{requested_doc_name}' in our clinic records. Available doctors: {doc_lines}.",
                            "Hinglish": f"'{requested_doc_name}' hamare clinic records mein nahi hain. Available doctors: {doc_lines}.",
                            "Hindi": f"'{requested_doc_name}' हमारे क्लिनिक रिकॉर्ड में नहीं हैं। उपलब्ध डॉक्टर: {doc_lines}।",
                            "Marathi": f"'{requested_doc_name}' आमच्या क्लिनिकच्या नोंदीत नाहीत. उपलब्ध डॉक्टर: {doc_lines}.",
                        },
                    )
                else:
                    context["doctor_id"] = doctor.id
                    context["doctor_name"] = doctor.name
                    session.context_json = json.dumps(context)
                    reply = build_doctor_specialization_reply(
                        {"name": doctor.name, "specialty": doctor.specialty},
                        lang,
                    )
            else:
                doc_lines = ", ".join(
                    f"{d['name']} ({d['specialty']})" if d.get("specialty") else str(d["name"])
                    for d in doctors_info
                )
                reply = _localized(
                    lang,
                    {
                        "English": f"Which doctor's specialization would you like to know? Our doctors are: {doc_lines}.",
                        "Hinglish": f"Aap kis doctor ki specialization jaanna chahte hain? Hamare clinic ke doctors hain: {doc_lines}.",
                        "Hindi": f"आप किस डॉक्टर की स्पेशलाइजेशन जानना चाहते हैं? हमारे क्लिनिक के डॉक्टर हैं: {doc_lines}।",
                        "Marathi": f"तुम्हाला कोणत्या डॉक्टरांच्या स्पेशलायझेशनबद्दल माहिती हवी आहे? आमचे डॉक्टर आहेत: {doc_lines}.",
                    },
                )
        elif requested_doc_name:
            doctor = _resolve_doctor(db, requested_doc_name, allow_default=False)
            if not doctor:
                doc_names = ", ".join(d["name"] for d in doctors_info)
                reply = _localized(
                    lang,
                    {
                        "English": f"I could not find '{requested_doc_name}' in our clinic roster. Active doctors: {doc_names}.",
                        "Hinglish": f"'{requested_doc_name}' hamare clinic mein nahi hain. Active doctors: {doc_names}.",
                        "Hindi": f"'{requested_doc_name}' हमारे क्लिनिक में नहीं हैं। उपलब्ध डॉक्टर: {doc_names}।",
                        "Marathi": f"'{requested_doc_name}' आमच्या क्लिनिकमध्ये नाहीत. उपलब्ध डॉक्टर: {doc_names}.",
                    },
                )
            else:
                context.pop("last_unmatched_doctor", None)
                context["doctor_id"] = doctor.id
                context["doctor_name"] = doctor.name
                session.context_json = json.dumps(context)
                slots = get_available_slots_for_doctor(db, doctor.id, target_date)
                if not slots:
                    try:
                        parsed_td = date.fromisoformat(target_date)
                        is_closed = not is_doctor_working_on_date(doctor, parsed_td)
                        next_d = parsed_td + timedelta(days=1)
                        while not is_doctor_working_on_date(doctor, next_d) and (next_d - parsed_td).days < 8:
                            next_d += timedelta(days=1)
                        next_slots = get_available_slots_for_doctor(db, doctor.id, next_d.isoformat())
                    except ValueError:
                        is_closed = False
                        next_d = clinic_today(runtime_settings.clinic_timezone) + timedelta(days=1)
                        next_slots = []
                    next_label = _format_spoken_date(next_d.isoformat(), lang, runtime_settings.clinic_timezone)
                    next_list = _format_slot_list(next_slots, lang, limit=4)
                    if is_closed and target_date == (clinic_today(runtime_settings.clinic_timezone) + timedelta(days=1)).isoformat():
                        closed_prefix_hg = "Kal Sunday hai ji, clinic band rahega." if date.fromisoformat(target_date).weekday() == 6 else f"{doctor.name} {spoken_date} ko available nahi hain."
                    else:
                        closed_prefix_hg = f"{doctor.name} {spoken_date} ko available nahi hain."
                    reply = _localized(
                        lang,
                        {
                            "English": f"{doctor.name} has no available slots {spoken_date}. Next open on {next_label}: {next_list or 'none'}. Which time works for you?",
                            "Hinglish": f"{closed_prefix_hg} {next_label} ko {next_list or 'alag slots check karein'} ke slots available hain. Aapko kaunsa time chahiye?",
                            "Hindi": f"{doctor.name} {spoken_date} को उपलब्ध नहीं हैं। {next_label} को {next_list or 'कोई स्लॉट नहीं'} स्लॉट उपलब्ध हैं। आपको कौन सा समय चाहिए?",
                            "Marathi": f"{doctor.name} {spoken_date} रोजी उपलब्ध नाहीत. {next_label} रोजी {next_list or 'पुढील दिवस तपासा'} स्लॉट उपलब्ध आहेत. तुम्हाला कोणती वेळ हवी?",
                        },
                    )
                else:
                    wants_later = any(
                        w in lowered_msg
                        for w in ("late", "later", "evening", "shaam", "sham", "baad", "after", "dopahar", "afternoon")
                    )
                    display_slots = [s for s in slots if _slot_to_minutes(s) >= 12 * 60] if wants_later else slots
                    if not display_slots:
                        display_slots = slots
                    slot_preview = _format_slot_list(display_slots, lang, limit=5)
                    reply = _localized(
                        lang,
                        {
                            "English": f"Yes, {doctor.name} is available {spoken_date} at {slot_preview}. Which time would you prefer?",
                            "Hinglish": f"Ji, {doctor.name} {spoken_date} {slot_preview} ke slots mein available hain. Aapko kaunsa time chahiye?",
                            "Hindi": f"जी, {doctor.name} {spoken_date} {slot_preview} के स्लॉट में उपलब्ध हैं। आपको कौन सा समय चाहिए?",
                            "Marathi": f"हो, {doctor.name} {spoken_date} {slot_preview} या वेळेत उपलब्ध आहेत. तुम्हाला कोणती वेळ हवी आहे?",
                        },
                    )
        elif asking_slots:
            open_summary = []
            for doc_item in doctors_info:
                doc_slots = get_available_slots_for_doctor(db, int(doc_item["id"]), target_date)
                if doc_slots:
                    open_summary.append(f"{doc_item['name']} ({_format_slot_list(doc_slots, lang, limit=3)})")
            if open_summary:
                joined = "; ".join(open_summary)
                reply = _localized(
                    lang,
                    {
                        "English": f"Yes, {spoken_date} we have openings with: {joined}. Which doctor and time would you like?",
                        "Hinglish": f"Ji, {spoken_date} yeh slots available hain: {joined}. Aapko kis doctor aur time ka slot chahiye?",
                        "Hindi": f"जी, {spoken_date} ये स्लॉट उपलब्ध हैं: {joined}। आपको किस डॉक्टर और समय की अपॉइंटमेंट चाहिए?",
                        "Marathi": f"हो, {spoken_date} हे स्लॉट उपलब्ध आहेत: {joined}. तुम्हाला कोणत्या डॉक्टरांची आणि वेळेची अपॉइंटमेंट हवी आहे?",
                    },
                )
            else:
                reply = _localized(
                    lang,
                    {
                        "English": f"No doctors have open slots {spoken_date} as the clinic is closed or full. Would you like me to check the next open day?",
                        "Hinglish": f"Maaf kijiye ji, {spoken_date} clinic band hai ya koi slot khali nahi hai. Kya main agle din ke slots check karoon?",
                        "Hindi": f"क्षमा करें जी, {spoken_date} क्लिनिक बंद है या कोई स्लॉट उपलब्ध नहीं है। क्या मैं अगले दिन के स्लॉट देखूँ?",
                        "Marathi": f"माफ करा, {spoken_date} क्लिनिक बंद आहे किंवा स्लॉट उपलब्ध नाही. मी पुढच्या दिवसाचे स्लॉट पाहू का?",
                    },
                )
        else:
            doc_lines = "; ".join(
                f"{d['name']} ({d['specialty']}, {d['morning_hours']} & {d['evening_hours']})"
                for d in doctors_info
            )
            reply = _localized(
                lang,
                {
                    "English": f"Our clinic doctors and OPD timings are: {doc_lines}. Would you like to check slots or book one?",
                    "Hinglish": f"Hamare clinic ke doctors aur OPD timings hain: {doc_lines}. Kya aapko kisi doctor ka slot dekhna hai?",
                    "Hindi": f"हमारे क्लिनिक के डॉक्टर और OPD समय हैं: {doc_lines}। क्या आप किसी डॉक्टर का स्लॉट देखना चाहेंगे?",
                    "Marathi": f"आमच्या क्लिनिकचे डॉक्टर आणि OPD वेळा आहेत: {doc_lines}. तुम्हाला कोणत्या डॉक्टरांचा स्लॉट पाहायचा आहे?",
                },
            )

    elif parsed.intent in ("queue_status", "appointment_lookup"):
        clinic_tz = runtime_settings.clinic_timezone
        query_scope = entities.query_scope or (
            existing_lookup.get("query_scope")
            if existing_lookup.get("intent") == parsed.intent
            else ("general" if parsed.intent == "queue_status" else "appointment_details")
        )
        is_general_queue = parsed.intent == "queue_status" and query_scope == "general" and existing_lookup.get("step") not in ("collecting_name", "collecting_phone")

        if is_general_queue:
            q = get_queue_status_summary(db, verified=False)
            now_serving = q["now_serving"] or "None"
            waiting_count = q["waiting_count"]
            spoken_q_date = _format_spoken_date(q["date"], lang, clinic_tz)
            reply = _localized(
                lang,
                {
                    "English": f"OPD Queue Update ({spoken_q_date}): Now serving token {now_serving}. Waiting patients: {waiting_count}.",
                    "Hinglish": f"OPD Queue Update ({spoken_q_date}): Abhi token {now_serving} chal raha hai. Waiting mein {waiting_count} log hain.",
                    "Hindi": f"OPD कतार स्थिति ({spoken_q_date}): अभी टोकन {now_serving} चल रहा है। प्रतीक्षा में {waiting_count} मरीज हैं।",
                    "Marathi": f"OPD रांग स्थिती ({spoken_q_date}): सध्या टोकन {now_serving} सुरू आहे. प्रतीक्षेत {waiting_count} रुग्ण आहेत.",
                },
            )
            context["lookup_state"] = {}
            session.context_json = json.dumps(context)
        else:
            # Verified returning-patient appointment, token, batch, or booking-reference lookup
            lookup_state: dict[str, Any] = dict(existing_lookup) if isinstance(existing_lookup, dict) else {}
            lookup_state["intent"] = parsed.intent
            lookup_state["query_scope"] = query_scope
            if entities.patient_name:
                lookup_state["patient_name"] = entities.patient_name
            elif not lookup_state.get("patient_name") and context.get("patient_name"):
                lookup_state["patient_name"] = context.get("patient_name")
            if entities.patient_phone:
                lookup_state["patient_phone"] = entities.patient_phone
            elif not lookup_state.get("patient_phone") and context.get("patient_phone"):
                lookup_state["patient_phone"] = context.get("patient_phone")
            # Caller ID confirmation during lookup (never auto-disclose before caller confirms name + phone!)
            if (
                lookup_state.get("step") == "confirming_caller_id_lookup"
                and caller_id_verified
                and telephony_ctx.get("caller_number")
            ):
                lowered_msg = req.message.lower()
                if any(w in lowered_msg for w in ("yes", "haan", "ha", "ho", "ok", "okay", "isi", "same", "हाँ", "हो")):
                    lookup_state["patient_phone"] = telephony_ctx["caller_number"]
                elif any(w in lowered_msg for w in ("no", "nahi", "nako", "other", "dusra", "नहीं", "नाही")):
                    lookup_state["caller_id_declined"] = True

            l_name = lookup_state.get("patient_name")
            l_phone = lookup_state.get("patient_phone")
            lookup_step_before = str(lookup_state.get("step") or "none")

            if entities.invalid_name_rejected and not l_name:
                lookup_state["step"] = "collecting_name"
                reply = _localized(
                    lang,
                    {
                        "English": "I couldn't catch your name clearly. Could you please repeat your full name?",
                        "Hinglish": "Aapka naam saaf samajh nahi aaya ji. Kripya apna naam dobara batayein.",
                        "Hindi": "आपका नाम साफ समझ नहीं आया जी। कृपया अपना नाम दोबारा बताएं।",
                        "Marathi": "तुमचे नाव स्पष्ट समजले नाही. कृपया तुमचे नाव पुन्हा सांगाल का?",
                    },
                )
            elif not l_name:
                lookup_state["step"] = "collecting_name"
                reply = _localized(
                    lang,
                    {
                        "English": "Sure, I can check that for you. May I know your name please?",
                        "Hinglish": "Zaroor, apna naam bata dijiye.",
                        "Hindi": "ज़रूर, कृपया अपना नाम बता दीजिए।",
                        "Marathi": "नक्की! कृपया तुमचे नाव सांगा.",
                    },
                )
            elif entities.same_number_requested and not l_phone:
                if caller_id_verified and caller_id_masked and not lookup_state.get("caller_id_declined"):
                    lookup_state["step"] = "confirming_caller_id_lookup"
                    reply = _localized(
                        lang,
                        {
                            "English": f"Got it, {l_name}. Should I check using your verified caller ID ({caller_id_masked})?",
                            "Hinglish": f"{l_name}, kya main aapke caller number ({caller_id_masked}) se appointment check karoon?",
                            "Hindi": f"{l_name}, क्या मैं आपके कॉलर नंबर ({caller_id_masked}) से अपॉइंटमेंट चेक करूँ?",
                            "Marathi": f"{l_name}, तुमच्या कॉलर नंबरवरून ({caller_id_masked}) अपॉइंटमेंट तपासू का?",
                        },
                    )
                else:
                    lookup_state["step"] = "collecting_phone"
                    reply = _localized(
                        lang,
                        {
                            "English": f"Since you are calling from the browser, I cannot see your caller ID, {l_name}. Please tell me your booking phone number.",
                            "Hinglish": f"Browser mode mein mujhe aapka caller number nahi dikhta, {l_name}. Kripya apna booking phone number bata dijiye.",
                            "Hindi": f"ब्राउज़र मोड में मुझे आपका कॉलर नंबर दिखाई नहीं देता, {l_name}। कृपया अपना बुकिंग फोन नंबर बताइए।",
                            "Marathi": f"ब्राउझर मोडमध्ये तुमचा कॉलर नंबर दिसत नाही, {l_name}. कृपया तुमचा बुकिंग फोन नंबर सांगा.",
                        },
                    )
            elif not l_phone:
                if (
                    caller_id_verified
                    and caller_id_masked
                    and not lookup_state.get("caller_id_declined")
                    and not context.get("phone_capture_buffer")
                ):
                    lookup_state["step"] = "confirming_caller_id_lookup"
                    reply = _localized(
                        lang,
                        {
                            "English": f"Thank you, {l_name}. Did you book using the number you're calling from ({caller_id_masked}), or another mobile number?",
                            "Hinglish": f"{l_name}, kya appointment isi number ({caller_id_masked}) se book ki thi, ya kisi aur mobile number se?",
                            "Hindi": f"{l_name}, क्या आपने इसी नंबर ({caller_id_masked}) से अपॉइंटमेंट बुक की थी, या कोई और मोबाइल नंबर है?",
                            "Marathi": f"{l_name}, तुम्ही याच नंबरवरून ({caller_id_masked}) अपॉइंटमेंट बुक केली होती का, की दुसऱ्या नंबरवरून?",
                        },
                    )
                else:
                    resolved_phone, pc_reply, pc_confirming, pc_reason = _process_phone_capture(
                        context=context,
                        message=req.message,
                        lang=lang,
                        purpose="lookup",
                        person_name=str(l_name),
                        in_confirm_step=(lookup_step_before == "confirming_lookup_phone"),
                        same_number_requested=False,
                        idempotency_key=req.idempotency_key,
                        entered_phone_step_fresh=(lookup_step_before not in ("collecting_phone", "confirming_lookup_phone")),
                    )
                    if pc_reason:
                        clarification_reason = pc_reason
                    if resolved_phone:
                        l_phone = resolved_phone
                        lookup_state["patient_phone"] = resolved_phone
                    else:
                        lookup_state["step"] = "confirming_lookup_phone" if pc_confirming else "collecting_phone"
                        reply = pc_reply or ""
            if l_phone and l_name:
                res_lookup = lookup_patient_appointments(
                    db,
                    patient_phone=l_phone,
                    patient_name=l_name,
                    today_iso=clinic_today(clinic_tz).isoformat(),
                )
                if not res_lookup["verified"] or res_lookup["name_mismatch"] or not res_lookup["patient_found"]:
                    lookup_state["step"] = "resolved"
                    reply = _localized(
                        lang,
                        {
                            "English": "I could not verify any appointment under that name and mobile number. Please double-check the registered name or mobile number.",
                            "Hinglish": "Is naam aur mobile number ke saath koi verified appointment record nahi mila ji. Kripya registered naam aur number check kar lein.",
                            "Hindi": "इस नाम और मोबाइल नंबर के साथ कोई सत्यापित अपॉइंटमेंट रिकॉर्ड नहीं मिला। कृपया नाम और नंबर जांच लें।",
                            "Marathi": "या नावाशी आणि मोबाईल नंबरशी जुळणारी कोणतीही सत्यापित अपॉइंटमेंट सापडली नाही. कृपया नाव आणि नंबर तपासा.",
                        },
                    )
                else:
                    upcoming = res_lookup["upcoming"]
                    past_or_cancelled = res_lookup["cancelled_or_past"]
                    # Filter by requested doctor, ordinal choice, or already-selected appointment from prior turn
                    if len(upcoming) > 1:
                        if entities.doctor_name:
                            filtered = [u for u in upcoming if u["doctor_name"] == entities.doctor_name]
                            if filtered:
                                upcoming = filtered
                        else:
                            m_idx = re.search(r"\b(1|2|3|first|second|pehli|dusri|पहिली|दुसरी)\b", req.message.lower())
                            if m_idx:
                                idx_map = {"1": 0, "first": 0, "pehli": 0, "पहिली": 0, "2": 1, "second": 1, "dusri": 1, "दुसरी": 1, "3": 2}
                                chosen_idx = idx_map.get(m_idx.group(1), 0)
                                if chosen_idx < len(upcoming):
                                    upcoming = [upcoming[chosen_idx]]
                            elif context.get("selected_appointment_id") and query_scope in ("token", "reference"):
                                sel = [u for u in upcoming if u["appointment_id"] == context["selected_appointment_id"]]
                                if sel:
                                    upcoming = sel

                    if len(upcoming) > 1:
                        lookup_state["step"] = "selecting_appointment"
                        summary_items = [
                            f"{idx + 1}. {u['doctor_name']} ({_format_spoken_date(u['appointment_date'], lang, clinic_tz)}, {_format_spoken_time(u['time_slot'], lang)})"
                            for idx, u in enumerate(upcoming[:3])
                        ]
                        joined = "; ".join(summary_items)
                        reply = _localized(
                            lang,
                            {
                                "English": f"You have {len(upcoming)} upcoming appointments: {joined}. Which one would you like details for?",
                                "Hinglish": f"Aapki {len(upcoming)} upcoming appointments mili hain: {joined}. Aap kaunsi appointment ki details chahte hain?",
                                "Hindi": f"आपकी {len(upcoming)} आगामी अपॉइंटमेंट हैं: {joined}। आपको किस अपॉइंटमेंट की जानकारी चाहिए?",
                                "Marathi": f"तुमच्या {len(upcoming)} आगामी अपॉइंटमेंट्स आहेत: {joined}. तुम्हाला कोणत्या अपॉइंटमेंटची माहिती हवी आहे?",
                            },
                        )
                    elif len(upcoming) == 1:
                        u = upcoming[0]
                        lookup_state["step"] = "resolved"
                        context["selected_appointment_id"] = u["appointment_id"]
                        context["patient_name"] = u["patient_name"]
                        context["patient_phone"] = l_phone
                        appointment_reference = u["booking_reference"]
                        spoken_d = _format_spoken_date(u["appointment_date"], lang, clinic_tz)
                        spoken_t = _format_spoken_time(u["time_slot"], lang)
                        tok = u["queue_token"]
                        ref = u["booking_reference"]
                        aid = u["appointment_id"]
                        if query_scope == "token":
                            if tok:
                                reply = _localized(
                                    lang,
                                    {
                                        "English": f"Your OPD queue token for {u['doctor_name']} ({spoken_d} at {spoken_t}) is {tok} (status: {u['queue_token_status']}). Note that your booking reference is {ref} (Appointment ID #{aid}).",
                                        "Hinglish": f"Aapki {u['doctor_name']} ({spoken_d}, {spoken_t}) wali appointment ka queue token {tok} hai (status: {u['queue_token_status']}). Booking reference {ref} (Appointment ID #{aid}) alag hota hai.",
                                        "Hindi": f"{u['doctor_name']} ({spoken_d}, {spoken_t}) के लिए आपका कतार टोकन नंबर {tok} है। आपकी बुकिंग रेफरेंस {ref} (अपॉइंटमेंट ID #{aid}) है।",
                                        "Marathi": f"{u['doctor_name']} यांच्यासोबत ({spoken_d} {spoken_t}) तुमचा रांग टोकन नंबर {tok} आहे. तुमचा बुकिंग रेफरन्स {ref} (अपॉइंटमेंट ID #{aid}) आहे.",
                                    },
                                )
                            else:
                                reply = _localized(
                                    lang,
                                    {
                                        "English": f"Your appointment with {u['doctor_name']} ({spoken_d} at {spoken_t}) is confirmed under booking reference {ref} (ID #{aid}), and a queue token has not been issued yet.",
                                        "Hinglish": f"Aapki {u['doctor_name']} ke saath {spoken_d} ({spoken_t}) appointment booking reference {ref} (ID #{aid}) par confirmed hai, lekin queue token abhi issue nahi hua hai.",
                                        "Hindi": f"{u['doctor_name']} के साथ {spoken_d} ({spoken_t}) अपॉइंटमेंट रेफरेंस {ref} (ID #{aid}) पर कन्फर्म है, लेकिन टोकन अभी जारी नहीं हुआ है।",
                                        "Marathi": f"{u['doctor_name']} यांच्यासोबत {spoken_d} ({spoken_t}) अपॉइंटमेंट रेफरन्स {ref} वर पक्की आहे, पण टोकन अजून जारी झालेले नाही.",
                                    },
                                )
                        elif query_scope == "reference":
                            tok_note = f" Queue token: {tok}." if tok else " No queue token has been issued yet."
                            reply = _localized(
                                lang,
                                {
                                    "English": f"Your booking reference is {ref} (Appointment ID #{aid}) for {u['doctor_name']} on {spoken_d} at {spoken_t}.{tok_note}",
                                    "Hinglish": f"Aapka booking reference {ref} (Appointment ID #{aid}) hai — {u['doctor_name']}, {spoken_d}, {spoken_t}." + (f" Queue token {tok} hai." if tok else " Abhi queue token issue nahi hua hai."),
                                    "Hindi": f"आपकी बुकिंग रेफरेंस {ref} (अपॉइंटमेंट ID #{aid}) है — {u['doctor_name']}, {spoken_d}, {spoken_t}।" + (f" कतार टोकन {tok} है।" if tok else ""),
                                    "Marathi": f"तुमचा बुकिंग रेफरन्स {ref} (अपॉइंटमेंट ID #{aid}) आहे — {u['doctor_name']}, {spoken_d}, {spoken_t}." + (f" रांग टोकन {tok} आहे." if tok else ""),
                                },
                            )
                        else:
                            tok_en = f" Your queue token is {tok}." if tok else ""
                            tok_hg = f" Aapka queue token {tok} hai." if tok else ""
                            tok_hi = f" आपका कतार टोकन {tok} है।" if tok else ""
                            tok_mr = f" तुमचा रांग टोकन {tok} आहे." if tok else ""
                            reply = _localized(
                                lang,
                                {
                                    "English": f"You have an appointment with {u['doctor_name']} on {spoken_d} at {spoken_t} (Ref: {ref}).{tok_en}",
                                    "Hinglish": f"Ji, aapki {u['doctor_name']} ke saath {spoken_d} ko {spoken_t} appointment hai (Ref: {ref}).{tok_hg}",
                                    "Hindi": f"जी, आपकी {u['doctor_name']} के साथ {spoken_d} को {spoken_t} अपॉइंटमेंट है (रेफरेंस: {ref})।{tok_hi}",
                                    "Marathi": f"हो, तुमची {u['doctor_name']} यांच्यासोबत {spoken_d} {spoken_t} अपॉइंटमेंट आहे (रेफरन्स: {ref}).{tok_mr}",
                                },
                            )
                    else:
                        lookup_state["step"] = "resolved"
                        if past_or_cancelled:
                            latest = past_or_cancelled[-1]
                            spoken_d = _format_spoken_date(latest["appointment_date"], lang, clinic_tz)
                            spoken_t = _format_spoken_time(latest["time_slot"], lang)
                            st = latest["status"]
                            reply = _localized(
                                lang,
                                {
                                    "English": f"You have no active upcoming appointments. Your previous appointment with {latest['doctor_name']} on {spoken_d} at {spoken_t} is marked as {st}. Would you like to book a new one?",
                                    "Hinglish": f"Aapki koi upcoming active appointment nahi hai ji. Aapki {latest['doctor_name']} ke saath {spoken_d} ({spoken_t}) wali appointment {st} ho chuki hai. Kya nayi appointment book karoon?",
                                    "Hindi": f"आपकी कोई आगामी सक्रिय अपॉइंटमेंट नहीं है। {latest['doctor_name']} के साथ {spoken_d} ({spoken_t}) की अपॉइंटमेंट {st} है। क्या नई अपॉइंटमेंट बुक करें?",
                                    "Marathi": f"तुमची कोणतीही सक्रिय आगामी अपॉइंटमेंट नाही. {latest['doctor_name']} यांच्यासोबतची {spoken_d} ({spoken_t}) ची अपॉइंटमेंट {st} आहे. नवीन अपॉइंटमेंट बुक करू का?",
                                },
                            )
                        else:
                            reply = _localized(
                                lang,
                                {
                                    "English": "No appointments were found under your verified details. Would you like to book a new appointment?",
                                    "Hinglish": "Aapke details par koi appointment nahi mili ji. Kya main nayi appointment book kar doon?",
                                    "Hindi": "आपके विवरण पर कोई अपॉइंटमेंट नहीं मिली। क्या मैं नई अपॉइंटमेंट बुक कर दूँ?",
                                    "Marathi": "तुमच्या तपशीलांवर कोणतीही अपॉइंटमेंट सापडली नाही. नवीन अपॉइंटमेंट बुक करू का?",
                                },
                            )
            context["lookup_state"] = lookup_state
            session.context_json = json.dumps(context)

    elif parsed.intent == "appointment_booking":
        clinic_tz = runtime_settings.clinic_timezone
        today_local = clinic_today(clinic_tz)

        doctor: Doctor | None = None
        if booking_state.selected_doctor_id:
            candidate_doc = db.get(Doctor, booking_state.selected_doctor_id)
            if candidate_doc and candidate_doc.is_active:
                doctor = candidate_doc
        if not doctor and (entities.doctor_name or booking_state.selected_doctor_name):
            doctor = _resolve_doctor(
                db, entities.doctor_name or booking_state.selected_doctor_name, allow_default=False
            )
            if doctor:
                booking_state.selected_doctor_id = doctor.id
                booking_state.selected_doctor_name = doctor.name

        # Handle doctor fuzzy-match confirmation ("Ji, Dr. Ananya Deshmukh ki appointment chahiye, sahi hai?")
        if booking_state.workflow_step == "confirming_doctor":
            if parsed.confirmation_decision == "confirm":
                booking_state.doctor_confirmed = True
            elif parsed.confirmation_decision == "decline":
                booking_state.selected_doctor_id = None
                booking_state.selected_doctor_name = None
                booking_state.doctor_confirmed = True
                booking_state.workflow_step = "selecting_doctor"
                doctor = None

        # Handle trusted Caller ID confirmation ("kya appointment isi number par rakhni hai?")
        if (
            booking_state.workflow_step == "confirming_caller_id"
            and caller_id_verified
            and telephony_ctx.get("caller_number")
        ):
            if parsed.confirmation_decision == "confirm":
                accepted_phone = telephony_ctx["caller_number"]
                booking_state.patient_phone = accepted_phone
                context["patient_phone"] = accepted_phone
                context["caller_id_accepted"] = True
            elif parsed.confirmation_decision == "decline":
                context["caller_id_declined"] = True
                booking_state.workflow_step = "collecting_contact"

        # Handle accept/decline of an offered alternative slot explicitly before re-validating
        if (
            booking_state.workflow_step == "offering_alternative"
            and parsed.confirmation_decision == "accept_alternative"
            and booking_state.offered_alternative_slot
        ):
            booking_state.appointment_time = booking_state.offered_alternative_slot
            if booking_state.offered_alternative_date:
                booking_state.appointment_date = booking_state.offered_alternative_date
            booking_state.offered_alternative_slot = None
            booking_state.offered_alternative_date = None
        elif (
            booking_state.workflow_step == "offering_alternative"
            and parsed.confirmation_decision == "decline"
        ):
            booking_state.offered_alternative_slot = None
            booking_state.offered_alternative_date = None
            booking_state.appointment_time = None
            booking_state.slot_available = None
            booking_state.workflow_step = "selecting_time"
            reply = _localized(
                lang,
                {
                    "English": "No problem. Which time or day would work better for you?",
                    "Hinglish": "Koi baat nahi ji. Aapko kaunsa time ya din suit karega?",
                    "Hindi": "कोई बात नहीं जी। आपको कौन सा समय या दिन सही रहेगा?",
                    "Marathi": "काही हरकत नाही. तुम्हाला कोणती वेळ किंवा दिवस सोयीचा ठरेल?",
                },
            )
            context["booking_state"] = booking_state.model_dump()
            session.context_json = json.dumps(context)
            db.add(
                ConversationMessage(
                    session_id=req.session_id,
                    speaker="assistant",
                    language=lang,
                    text=reply,
                    intent=parsed.intent,
                )
            )
            db.commit()
            return VoiceTurnResponse(
                session_id=req.session_id,
                intent=parsed.intent,
                detected_language=lang,
                speech_lang_code=LANGUAGE_TO_SPEECH_CODE[lang],  # type: ignore[arg-type]
                assistant_reply=reply,
                provider_used=provider_used,
                mode=actual_mode,  # type: ignore[arg-type]
                fallback_note=fallback_note,
                requires_confirmation=False,
                pending_confirmation=pending,
                booking_state=booking_state,
                caller_id_verified=caller_id_verified,
                caller_id_masked=caller_id_masked,
                transcript=_load_transcript(db, req.session_id),
            )

        target_date = entities.appointment_date or booking_state.appointment_date
        if entities.appointment_date:
            booking_state.appointment_date = entities.appointment_date
        time_slot = booking_state.appointment_time
        patient_name = booking_state.patient_name
        patient_phone = booking_state.patient_phone

        if entities.date_conflict and entities.date_conflict_calendar and entities.date_conflict_weekday:
            booking_state.workflow_step = "clarifying_date"
            clarification_reason = "weekday_calendar_date_conflict"
            cal_spoken = _format_spoken_date(entities.date_conflict_calendar, lang, clinic_tz)
            wd_spoken = _format_spoken_date(entities.date_conflict_weekday, lang, clinic_tz)
            reply = _localized(
                lang,
                {
                    "English": f"Those two dates don't match the same day — did you mean {cal_spoken} or {wd_spoken}?",
                    "Hinglish": f"Tarikh aur din alag hain ji — kya aapko {cal_spoken} ki appointment chahiye ya {wd_spoken} ki?",
                    "Hindi": f"तारीख और दिन आपस में मेल नहीं खा रहे हैं जी — क्या आपको {cal_spoken} की अपॉइंटमेंट चाहिए या {wd_spoken} की?",
                    "Marathi": f"तारीख आणि वार जुळत नाहीत — तुम्हाला {cal_spoken} ची अपॉइंटमेंट हवी आहे की {wd_spoken} ची?",
                },
            )
        elif entities.doctor_ambiguous and entities.doctor_candidates:
            booking_state.workflow_step = "selecting_doctor"
            clarification_reason = "ambiguous_doctor"
            cand_str = ", ".join(entities.doctor_candidates)
            reply = _localized(
                lang,
                {
                    "English": f"Multiple doctors matched ({cand_str}). Which specific doctor would you like to book?",
                    "Hinglish": f"Ek se zyada doctors match hue ({cand_str}). Aapko kis doctor ki appointment chahiye?",
                    "Hindi": f"एक से अधिक डॉक्टर मिले ({cand_str})। कृपया बताएं आपको किस डॉक्टर की अपॉइंटमेंट चाहिए?",
                    "Marathi": f"एकापेक्षा जास्त डॉक्टर जुळले ({cand_str}). तुम्हाला नेमक्या कोणत्या डॉक्टरांची अपॉइंटमेंट हवी आहे?",
                },
            )
        elif entities.doctor_name and not doctor:
            booking_state.workflow_step = "selecting_doctor"
            clarification_reason = "unknown_doctor"
            doc_names = ", ".join(d["name"] for d in doctors_info)
            reply = _localized(
                lang,
                {
                    "English": f"I could not find '{entities.doctor_name}' at our clinic. Our available doctors are {doc_names}. Which doctor would you like?",
                    "Hinglish": f"'{entities.doctor_name}' hamare clinic mein nahi hain. Available doctors: {doc_names}. Aapko kis doctor se milna hai?",
                    "Hindi": f"'{entities.doctor_name}' हमारे क्लिनिक में उपलब्ध नहीं हैं। हमारे डॉक्टर: {doc_names}। आप किस डॉक्टर से मिलना चाहेंगे?",
                    "Marathi": f"'{entities.doctor_name}' आमच्या क्लिनिकमध्ये नाहीत. उपलब्ध डॉक्टर: {doc_names}. तुम्हाला कोणत्या डॉक्टरांची अपॉइंटमेंट हवी आहे?",
                },
            )
        elif not doctor:
            booking_state.workflow_step = "selecting_doctor"
            clarification_reason = "missing_doctor"
            date_time_note = ""
            if target_date and time_slot:
                date_time_note = f" ({_format_spoken_date(target_date, lang, clinic_tz)}, {_format_spoken_time(time_slot, lang)})"
            elif target_date:
                date_time_note = f" ({_format_spoken_date(target_date, lang, clinic_tz)})"
            elif time_slot:
                date_time_note = f" ({_format_spoken_time(time_slot, lang)})"
            reply = _localized(
                lang,
                {
                    "English": f"Of course. Which doctor would you like to book{date_time_note}?",
                    "Hinglish": f"Bilkul! Aapko kis doctor se appointment chahiye{date_time_note}?",
                    "Hindi": f"बिल्कुल! किस डॉक्टर से अपॉइंटमेंट चाहिए{date_time_note}?",
                    "Marathi": f"नक्की! तुम्हाला कोणत्या डॉक्टरांची अपॉइंटमेंट हवी आहे{date_time_note}?",
                },
            )
        elif not booking_state.doctor_confirmed and not target_date and not time_slot:
            booking_state.selected_doctor_id = doctor.id
            booking_state.selected_doctor_name = doctor.name
            booking_state.workflow_step = "confirming_doctor"
            clarification_reason = "confirm_fuzzy_doctor"
            reply = _localized(
                lang,
                {
                    "English": f"Sure, you mean {doctor.name}, right?",
                    "Hinglish": f"Bilkul, aapko {doctor.name} se appointment chahiye, sahi hai?",
                    "Hindi": f"जी, आपको {doctor.name} की अपॉइंटमेंट चाहिए, सही है?",
                    "Marathi": f"हो, तुम्हाला {doctor.name} यांची अपॉइंटमेंट हवी आहे, बरोबर ना?",
                },
            )
        elif not target_date:
            # Never guess tomorrow silently; explicitly ask aaj vs kal when patient hasn't chosen a date
            booking_state.selected_doctor_id = doctor.id
            booking_state.selected_doctor_name = doctor.name
            booking_state.workflow_step = "selecting_date"
            clarification_reason = "missing_date"
            reply = _localized(
                lang,
                {
                    "English": f"Sure, with {doctor.name}. Would you like the appointment for today or tomorrow?",
                    "Hinglish": f"Theek hai! {doctor.name} ke saath appointment ke liye aapko aaj chahiye ya kal?",
                    "Hindi": f"ठीक है! {doctor.name} के साथ आपको आज की अपॉइंटमेंट चाहिए या कल की?",
                    "Marathi": f"ठीक आहे. तुम्हाला आजची अपॉइंटमेंट हवी आहे की उद्याची?",
                },
            )
        else:
            # Doctor & date resolved; validate date + slot against clinic schedule and SQLite
            booking_state.selected_doctor_id = doctor.id
            booking_state.selected_doctor_name = doctor.name
            booking_state.appointment_date = target_date
            spoken_date = _format_spoken_date(target_date, lang, clinic_tz)
            open_slots = get_available_slots_for_doctor(db, doctor.id, target_date)
            debug_available_slots = list(open_slots)
            try:
                parsed_d = date.fromisoformat(target_date)
            except ValueError:
                parsed_d = None

            if not parsed_d or parsed_d < today_local:
                booking_state.workflow_step = "selecting_date"
                booking_state.slot_available = False
                booking_state.appointment_date = None
                booking_state.appointment_time = None
                clarification_reason = "past_date"
                tomorrow_iso = (today_local + timedelta(days=1)).isoformat()
                tomorrow_slots = get_available_slots_for_doctor(db, doctor.id, tomorrow_iso)
                alt = _format_slot_list(tomorrow_slots, lang, limit=4) or "none"
                reply = _localized(
                    lang,
                    {
                        "English": f"That date is in the past. {doctor.name} has slots tomorrow: {alt}. Which time works?",
                        "Hinglish": f"Yeh date past mein hai ji. {doctor.name} ke liye kal {alt} ke slots available hain. Kaunsa time chahiye?",
                        "Hindi": f"यह तारीख बीत चुकी है। {doctor.name} के लिए कल {alt} के स्लॉट उपलब्ध हैं। कौन सा समय चाहिए?",
                        "Marathi": f"ही तारीख निघून गेली आहे. {doctor.name} यांच्यासाठी उद्या {alt} स्लॉट उपलब्ध आहेत. कोणती वेळ हवी?",
                    },
                )
            elif not is_doctor_working_on_date(doctor, parsed_d):
                booking_state.workflow_step = "selecting_date"
                booking_state.slot_available = False
                booking_state.appointment_time = None
                clarification_reason = "doctor_off_day"
                next_d = parsed_d + timedelta(days=1)
                while not is_doctor_working_on_date(doctor, next_d) and (next_d - parsed_d).days < 8:
                    next_d += timedelta(days=1)
                next_slots = get_available_slots_for_doctor(db, doctor.id, next_d.isoformat())
                next_label = _format_spoken_date(next_d.isoformat(), lang, clinic_tz)
                alt = _format_slot_list(next_slots, lang, limit=4) or "none"
                is_sunday_tomorrow = (parsed_d == today_local + timedelta(days=1) and parsed_d.weekday() == 6)
                closed_prefix_hg = (
                    "Kal Sunday hai ji, clinic band rahega."
                    if is_sunday_tomorrow
                    else f"{doctor.name} {spoken_date} ko available nahi hain."
                )
                reply = _localized(
                    lang,
                    {
                        "English": f"{doctor.name} is off {spoken_date}. On {next_label}, slots at {alt} are available. Which time would you like?",
                        "Hinglish": f"{closed_prefix_hg} {next_label} ko {alt} ke slots available hain. Aapko kaunsa time chahiye?",
                        "Hindi": f"{doctor.name} {spoken_date} को उपलब्ध नहीं हैं। {next_label} को {alt} के स्लॉट उपलब्ध हैं। आपको कौन सा समय चाहिए?",
                        "Marathi": f"{doctor.name} {spoken_date} रोजी उपलब्ध नाहीत. {next_label} रोजी {alt} स्लॉट उपलब्ध आहेत. तुम्हाला कोणती वेळ हवी?",
                    },
                )
            elif entities.incomplete_time_detected:
                booking_state.workflow_step = "selecting_time"
                clarification_reason = "incomplete_time"
                preview = _format_slot_list(open_slots, lang, limit=4)
                reply = _localized(
                    lang,
                    {
                        "English": f"I didn't catch the complete time for {spoken_date}. Could you please repeat the full time (for example, 10:30 AM)?",
                        "Hinglish": f"{spoken_date} ka poora time samajh nahi aaya ji. Kripya poora time dobara batayein (jaise 10:30 baje).",
                        "Hindi": f"{spoken_date} का पूरा समय समझ नहीं आया जी। कृपया पूरा समय दोबारा बताएं (जैसे सुबह साढ़े दस बजे या {preview})।",
                        "Marathi": f"{spoken_date} ची पूर्ण वेळ समजली नाही. कृपया पूर्ण वेळ पुन्हा सांगाल का (उदा. सकाळी साडेदहा वाजता)?",
                    },
                )
            elif booking_state.ambiguous_time_display and not time_slot:
                booking_state.workflow_step = "clarifying_time"
                disp = booking_state.ambiguous_time_display
                if entities.ambiguous_time_reason == "asr_time_fragment":
                    clarification_reason = "asr_time_fragment"
                    reply = _localized(
                        lang,
                        {
                            "English": f"I caught '{disp}' — did you mean {disp} PM for {spoken_date}?",
                            "Hinglish": f"Mujhe '{disp}' sunai diya — kya aapko {spoken_date} {disp} PM ka slot chahiye?",
                            "Hindi": f"मुझे '{disp}' सुनाई दिया — क्या आपको {spoken_date} {disp} बजे का स्लॉट चाहिए?",
                            "Marathi": f"मला '{disp}' ऐकू आले — तुम्हाला {spoken_date} {disp} वाजताचा स्लॉट हवा का?",
                        },
                    )
                elif entities.ambiguous_time_reason == "morning_twelve":
                    clarification_reason = "ambiguous_morning_twelve"
                    reply = _localized(
                        lang,
                        {
                            "English": f"12 in the morning can mean noon or midnight — did you mean 12:00 PM (noon) or 12:00 AM (midnight)?",
                            "Hinglish": f"Subah 12 baje se aapka matlab dopahar 12 baje (noon) hai ya raat 12 baje (midnight)?",
                            "Hindi": f"सुबह 12 बजे से आपका मतलब दोपहर 12 बजे (noon) है या रात 12 बजे (midnight)?",
                            "Marathi": f"सकाळी १२ वाजता म्हणजे तुम्हाला दुपारी १२ वाजता हवेत का की रात्री १२ वाजता?",
                        },
                    )
                else:
                    clarification_reason = "ambiguous_bare_twelve"
                    reply = _localized(
                        lang,
                        {
                            "English": f"Would you like {disp} in the afternoon or at night?",
                            "Hinglish": f"Aap {disp} dopahar ki appointment chahte hain ya raat ki?",
                            "Hindi": f"आप {disp} दोपहर की अपॉइंटमेंट चाहते हैं या रात की?",
                            "Marathi": f"तुम्हाला {disp} दुपारची अपॉइंटमेंट हवी आहे की रात्रीची?",
                        },
                    )
            elif time_slot and (time_slot not in STANDARD_SLOTS or time_slot not in open_slots):
                booking_state.slot_available = False
                booking_state.appointment_time = None
                spoken_req = _format_spoken_time(time_slot, lang)
                alts = _pick_nearest_alternatives(time_slot, open_slots, limit=2)
                already_booked_note = time_slot in STANDARD_SLOTS
                if alts:
                    booking_state.workflow_step = "offering_alternative"
                    booking_state.offered_alternative_slot = alts[0]
                    booking_state.offered_alternative_date = target_date
                    spoken_alt = _format_slot_list(alts, lang, limit=2)
                    en_reason = (
                        "already booked"
                        if already_booked_note
                        else "Invalid time slot (outside clinic OPD hours)"
                    )
                    if len(alts) > 1:
                        reply = _localized(
                            lang,
                            {
                                "English": f"Sorry, {spoken_req} {spoken_date} with {doctor.name} is {en_reason}. {spoken_alt} are open — which time works for you?",
                                "Hinglish": f"Maaf kijiye, {doctor.name} ka {spoken_date} {spoken_req} ka slot available nahi hai. {spoken_alt} available hain — aapko kaunsa time chahiye?",
                                "Hindi": f"माफ कीजिए, {doctor.name} के लिए {spoken_date} {spoken_req} का स्लॉट उपलब्ध नहीं है। {spoken_alt} के स्लॉट उपलब्ध हैं। आपको कौन सा समय चाहिए?",
                                "Marathi": f"माफ करा, {doctor.name} यांच्यासाठी {spoken_date} {spoken_req} चा स्लॉट उपलब्ध नाही. {spoken_alt} स्लॉट उपलब्ध आहेत. तुम्हाला कोणती वेळ हवी?",
                            },
                        )
                    else:
                        reply = _localized(
                            lang,
                            {
                                "English": f"Sorry, {spoken_req} {spoken_date} with {doctor.name} is {en_reason}. {spoken_alt} is open — should I book {spoken_alt} for you?",
                                "Hinglish": f"Maaf kijiye, {doctor.name} ka {spoken_date} {spoken_req} ka slot available nahi hai. {spoken_alt} available hai — kya main woh book kar doon?",
                                "Hindi": f"माफ कीजिए, {doctor.name} के लिए {spoken_date} {spoken_req} का स्लॉट उपलब्ध नहीं है। {spoken_alt} का स्लॉट उपलब्ध है। क्या मैं वह बुक कर दूँ?",
                                "Marathi": f"माफ करा, {doctor.name} यांच्यासाठी {spoken_date} {spoken_req} चा स्लॉट उपलब्ध नाही. {spoken_alt} चा स्लॉट रिकामा आहे. मी तो बुक करू का?",
                            },
                        )
                else:
                    booking_state.workflow_step = "selecting_date"
                    booking_state.offered_alternative_slot = None
                    next_d = parsed_d + timedelta(days=1)
                    while not get_available_slots_for_doctor(db, doctor.id, next_d.isoformat()) and (next_d - parsed_d).days < 8:
                        next_d += timedelta(days=1)
                    next_slots = get_available_slots_for_doctor(db, doctor.id, next_d.isoformat())
                    next_label = _format_spoken_date(next_d.isoformat(), lang, clinic_tz)
                    next_alt = _format_slot_list(next_slots, lang, limit=3) or "check clinic hours"
                    reply = _localized(
                        lang,
                        {
                            "English": f"Sorry, no slots are left {spoken_date} (already booked). On {next_label}, {next_alt} are open. Should we check {next_label}?",
                            "Hinglish": f"Maaf kijiye, {spoken_date} ke saare slots full hain. {next_label} ko {next_alt} available hain — kya main {next_label} check karoon?",
                            "Hindi": f"माफ कीजिए, {spoken_date} के सभी स्लॉट भर चुके हैं। {next_label} को {next_alt} उपलब्ध हैं। क्या हम {next_label} की बुकिंग देखें?",
                            "Marathi": f"माफ करा, {spoken_date} चे सर्व स्लॉट भरले आहेत. {next_label} रोजी {next_alt} उपलब्ध आहेत. आपण {next_label} पाहूया का?",
                        },
                    )
            elif not time_slot:
                booking_state.workflow_step = "selecting_time"
                lowered_tmsg = req.message.lower()
                wants_later = any(
                    w in lowered_tmsg
                    for w in ("late", "later", "evening", "shaam", "sham", "baad", "after", "dopahar", "afternoon")
                )
                display_slots = [s for s in open_slots if _slot_to_minutes(s) >= 12 * 60] if wants_later else open_slots
                if not display_slots:
                    display_slots = open_slots
                preview = _format_slot_list(display_slots, lang, limit=5) or "no slots remaining"
                reply = _localized(
                    lang,
                    {
                        "English": f"What time {spoken_date} would you like with {doctor.name}? Open times include {preview}.",
                        "Hinglish": f"Bilkul, {spoken_date} ko {preview} available hain. Aapko kitne baje ka slot chahiye?",
                        "Hindi": f"ठीक है, {spoken_date} {preview} के स्लॉट उपलब्ध हैं। आपको कितने बजे का स्लॉट चाहिए?",
                        "Marathi": f"ठीक आहे. {spoken_date} {preview} स्लॉट उपलब्ध आहेत. तुम्हाला किती वाजताचा स्लॉट हवा?",
                    },
                )
            elif not patient_name:
                booking_state.slot_available = True
                booking_state.workflow_step = "collecting_patient_name"
                spoken_time = _format_spoken_time(time_slot, lang)
                if entities.invalid_name_rejected or (
                    parsed.intent == "appointment_booking"
                    and existing_bstate
                    and existing_bstate.workflow_step == "collecting_patient_name"
                    and not entities.time_slot
                    and not entities.appointment_date
                    and not entities.doctor_name
                    and not entities.time_ambiguous
                    and not entities.incomplete_time_detected
                    and not entities.date_conflict
                    and "appointment" not in req.message.lower()
                    and "अपॉइंटमेंट" not in req.message
                ):
                    clarification_reason = "invalid_patient_name"
                    reply = _localized(
                        lang,
                        {
                            "English": "I did not catch your name clearly. Could you please say your full name?",
                            "Hinglish": "Aapka naam saaf samajh nahi aaya ji. Kripya apna poora naam dobara batayein.",
                            "Hindi": "आपका नाम साफ समझ नहीं आया जी। कृपया अपना पूरा नाम दोबारा बताएं।",
                            "Marathi": "तुमचे नाव स्पष्ट समजले नाही. कृपया तुमचे पूर्ण नाव पुन्हा सांगाल का?",
                        },
                    )
                else:
                    reply = _localized(
                        lang,
                        {
                            "English": f"Yes, {spoken_date} at {spoken_time} with {doctor.name} is available. May I have your name please?",
                            "Hinglish": f"{spoken_date} ko {spoken_time} ka slot available hai. Aapka naam bata dijiye.",
                            "Hindi": f"जी, {spoken_date} {spoken_time} का स्लॉट उपलब्ध है। कृपया अपना नाम बता दीजिए।",
                            "Marathi": f"हो, {spoken_date} {spoken_time} चा स्लॉट उपलब्ध आहे. कृपया तुमचे नाव सांगा.",
                        },
                    )
            elif not patient_phone:
                booking_state.slot_available = True
                if entities.same_number_requested and not (caller_id_verified and caller_id_masked and not context.get("caller_id_declined")):
                    booking_state.workflow_step = "collecting_contact"
                    reply = _localized(
                        lang,
                        {
                            "English": f"Browser mode cannot access your caller ID, {patient_name}. Please tell me your phone number.",
                            "Hinglish": f"Browser mode mein mujhe aapka caller number nahi dikhta, {patient_name}. Kripya apna phone number bata dijiye.",
                            "Hindi": f"ब्राउज़र मोड में मुझे आपका कॉलर नंबर दिखाई नहीं देता, {patient_name}। कृपया अपना फोन नंबर बताइए।",
                            "Marathi": f"ब्राउझर मोडमध्ये तुमचा कॉलर नंबर दिसत नाही, {patient_name}. कृपया तुमचा फोन नंबर सांगा.",
                        },
                    )
                elif (
                    caller_id_verified
                    and caller_id_masked
                    and not context.get("caller_id_declined")
                    and not context.get("phone_capture_buffer")
                ):
                    booking_state.workflow_step = "confirming_caller_id"
                    reply = _localized(
                        lang,
                        {
                            "English": f"Thank you, {patient_name}. Should I book this appointment using the number you're calling from ({caller_id_masked})?",
                            "Hinglish": f"Thanks {patient_name}, aap jis number ({caller_id_masked}) se call kar rahe hain, kya appointment isi number par rakhni hai?",
                            "Hindi": f"धन्यवाद {patient_name}, आप जिस नंबर ({caller_id_masked}) से कॉल कर रहे हैं, क्या अपॉइंटमेंट इसी नंबर पर रखनी है?",
                            "Marathi": f"धन्यवाद {patient_name}, तुम्ही ज्या नंबरवरून ({caller_id_masked}) कॉल करत आहात, अपॉइंटमेंट याच नंबरवर बुक करू का?",
                        },
                    )
                else:
                    resolved_phone, pc_reply, pc_confirming, pc_reason = _process_phone_capture(
                        context=context,
                        message=req.message,
                        lang=lang,
                        purpose="booking",
                        person_name=str(patient_name),
                        in_confirm_step=(workflow_step_before == "confirming_phone_number"),
                        same_number_requested=False,
                        idempotency_key=req.idempotency_key,
                        entered_phone_step_fresh=(workflow_step_before not in ("collecting_contact", "confirming_phone_number")),
                    )
                    if pc_reason:
                        clarification_reason = pc_reason
                    if resolved_phone:
                        patient_phone = resolved_phone
                        booking_state.patient_phone = resolved_phone
                        context["patient_phone"] = resolved_phone
                    else:
                        booking_state.workflow_step = "confirming_phone_number" if pc_confirming else "collecting_contact"
                        reply = pc_reply or ""
            if patient_phone and time_slot and patient_name and not reply:
                try:
                    prepared = validate_and_prepare_booking(
                        db,
                        doctor_id=doctor.id,
                        appointment_date=target_date,
                        time_slot=time_slot,
                        patient_name=patient_name,
                        patient_phone=patient_phone,
                        visit_type="OPD Consultation",
                        actor="voice_receptionist",
                    )
                    idem_key = f"voice:{req.session_id}:{uuid.uuid4().hex[:12]}"
                    shown_phone = (
                        mask_phone_number(prepared["patient_phone"])
                        if context.get("caller_id_accepted")
                        else format_phone_digit_groups(prepared["patient_phone"])
                    )
                    new_pending = PendingConfirmation(
                        action_type="appointment_booking",
                        summary=f"Book {doctor.name} on {target_date} at {time_slot} for {prepared['patient_name']} ({shown_phone})",
                        doctor_id=doctor.id,
                        doctor_name=doctor.name,
                        appointment_date=target_date,
                        time_slot=time_slot,
                        patient_name=prepared["patient_name"],
                        patient_phone=prepared["patient_phone"],
                        reason="OPD Consultation",
                        idempotency_key=idem_key,
                    )
                    booking_state.slot_available = True
                    booking_state.workflow_step = "awaiting_confirmation"
                    booking_state.confirmation_status = "awaiting_confirmation"
                    booking_state.pending_idempotency_key = idem_key
                    session.pending_action_json = new_pending.model_dump_json()
                    requires_confirmation = True
                    spoken_time = _format_spoken_time(time_slot, lang)
                    confirm_day = _format_spoken_date(target_date, lang, clinic_tz)
                    reply = _localized(
                        lang,
                        {
                            "English": f"Should I confirm your appointment for {prepared['patient_name']} ({shown_phone}) with {doctor.name} {confirm_day} at {spoken_time} (Fee: ₹{doctor.consultation_fee_inr})?",
                            "Hinglish": f"Aapki {confirm_day}, {spoken_time} ki appointment {doctor.name} ke saath ({prepared['patient_name']}, {shown_phone}) confirm kar doon?",
                            "Hindi": f"आपकी {confirm_day}, {spoken_time} की अपॉइंटमेंट {doctor.name} के साथ ({prepared['patient_name']}, {shown_phone}) कन्फर्म कर दूँ?",
                            "Marathi": f"तुमची {confirm_day} {spoken_time} ची अपॉइंटमेंट {doctor.name} यांच्यासोबत ({prepared['patient_name']}, {shown_phone}) कन्फर्म करू का?",
                        },
                    )
                except (AppointmentValidationError, AppointmentConflictError) as exc:
                    booking_state.slot_available = False
                    booking_state.appointment_time = None
                    booking_state.workflow_step = "booking_failed"
                    available = get_available_slots_for_doctor(db, doctor.id, target_date)
                    preview = _format_slot_list(available, lang, limit=4) or "none"
                    reply = _localized(
                        lang,
                        {
                            "English": f"{exc} Available slots for {doctor.name} {spoken_date}: {preview}.",
                            "Hinglish": f"{exc} {doctor.name} ke liye {spoken_date} yeh slots available hain: {preview}.",
                            "Hindi": f"{exc} {doctor.name} के लिए {spoken_date} उपलब्ध स्लॉट: {preview}।",
                            "Marathi": f"{exc} {doctor.name} यांच्यासाठी {spoken_date} उपलब्ध स्लॉट: {preview}.",
                        },
                    )
        context["booking_state"] = booking_state.model_dump()
        session.context_json = json.dumps(context)

    elif parsed.intent == "appointment_reschedule":
        doctor = _resolve_doctor(db, entities.doctor_name or context.get("doctor_name"))
        appt = _find_active_appointment(
            db,
            entities.patient_phone or context.get("patient_phone"),
            entities.patient_name or context.get("patient_name"),
            doctor.id if doctor else None,
            appointment_id=context.get("selected_appointment_id"),
        )
        new_slot = entities.new_time_slot or entities.time_slot
        if not appt:
            reply = _localized(
                lang,
                {
                    "English": "I could not find an active appointment to reschedule. Please share the patient name or phone number.",
                    "Hinglish": "Reschedule karne ke liye active appointment nahi mili. Kripya patient ka naam ya phone number batayein.",
                    "Hindi": "बदलने के लिए कोई सक्रिय अपॉइंटमेंट नहीं मिली। कृपया मरीज का नाम या फोन नंबर बताएं।",
                    "Marathi": "वेळ बदलण्यासाठी सक्रिय अपॉइंटमेंट सापडली नाही. कृपया रुग्णाचे नाव किंवा फोन नंबर सांगा.",
                },
            )
        elif not new_slot:
            target_date = entities.appointment_date or appt.appointment_date
            open_slots = get_available_slots_for_doctor(db, appt.doctor_id, target_date)
            reply = _localized(
                lang,
                {
                    "English": f"Found appointment #{appt.id} for {appt.patient.full_name} ({appt.time_slot} on {appt.appointment_date}). Which new time slot would you like? Open: {', '.join(open_slots[:4])}.",
                    "Hinglish": f"{appt.patient.full_name} ki appointment #{appt.id} mili ({appt.appointment_date}, {appt.time_slot}). Naya time slot batayein: {', '.join(open_slots[:4])}.",
                    "Hindi": f"{appt.patient.full_name} की अपॉइंटमेंट #{appt.id} मिली। नया समय बताएं: {', '.join(open_slots[:4])}।",
                    "Marathi": f"{appt.patient.full_name} यांची अपॉइंटमेंट #{appt.id} सापडली. नवीन वेळ सांगा: {', '.join(open_slots[:4])}.",
                },
            )
        else:
            target_date = entities.appointment_date or appt.appointment_date
            open_slots = _svc_get_available_slots(
                db, appt.doctor_id, target_date, exclude_appointment_id=appt.id
            )
            if new_slot not in open_slots:
                preview = ", ".join(open_slots[:4]) if open_slots else "none"
                reply = _localized(
                    lang,
                    {
                        "English": f"{new_slot} is unavailable for {appt.doctor.name} on {target_date}. Open slots: {preview}.",
                        "Hinglish": f"{new_slot} ({target_date}) slot available nahi hai. Open slots: {preview}.",
                        "Hindi": f"{new_slot} ({target_date}) स्लॉट उपलब्ध नहीं है। उपलब्ध स्लॉट: {preview}।",
                        "Marathi": f"{new_slot} ({target_date}) स्लॉट उपलब्ध नाही. उपलब्ध स्लॉट: {preview}.",
                    },
                )
            else:
                new_pending = PendingConfirmation(
                    action_type="appointment_reschedule",
                    summary=f"Move appointment #{appt.id} ({appt.patient.full_name}) to {target_date} at {new_slot}",
                    doctor_id=appt.doctor_id,
                    doctor_name=appt.doctor.name,
                    appointment_date=target_date,
                    time_slot=appt.time_slot,
                    new_time_slot=new_slot,
                    patient_name=appt.patient.full_name,
                    patient_phone=appt.patient.phone,
                    appointment_id=appt.id,
                )
                session.pending_action_json = new_pending.model_dump_json()
                requires_confirmation = True
                reply = _localized(
                    lang,
                    {
                        "English": f"Please confirm rescheduling {appt.patient.full_name}'s appointment with {appt.doctor.name} from {appt.time_slot} to {target_date} at {new_slot}.",
                        "Hinglish": f"Confirm karein: {appt.patient.full_name} ki appointment {appt.time_slot} se badalkar {target_date} ko {new_slot} par shift karein?",
                        "Hindi": f"कृपया पुष्टि करें: {appt.patient.full_name} की अपॉइंटमेंट {target_date} को {new_slot} बजे बदलें?",
                        "Marathi": f"कृपया खात्री करा: {appt.patient.full_name} यांची अपॉइंटमेंट {target_date} रोजी {new_slot} ला बदलू का?",
                    },
                )

    elif parsed.intent == "appointment_cancel":
        doctor = _resolve_doctor(db, entities.doctor_name or context.get("doctor_name"))
        appt = _find_active_appointment(
            db,
            entities.patient_phone or context.get("patient_phone"),
            entities.patient_name or context.get("patient_name"),
            doctor.id if doctor else None,
            appointment_id=context.get("selected_appointment_id"),
        )
        if not appt:
            reply = _localized(
                lang,
                {
                    "English": "I could not find an active appointment to cancel. Please share the patient name or phone number.",
                    "Hinglish": "Cancel karne ke liye active appointment nahi mili. Patient ka naam ya phone number batayein.",
                    "Hindi": "रद्द करने के लिए कोई सक्रिय अपॉइंटमेंट नहीं मिली। कृपया मरीज का नाम या फोन नंबर बताएं।",
                    "Marathi": "रद्द करण्यासाठी सक्रिय अपॉइंटमेंट सापडली नाही. कृपया रुग्णाचे नाव किंवा फोन नंबर सांगा.",
                },
            )
        else:
            new_pending = PendingConfirmation(
                action_type="appointment_cancel",
                summary=f"Cancel appointment #{appt.id} for {appt.patient.full_name} with {appt.doctor.name} ({appt.appointment_date} {appt.time_slot})",
                doctor_id=appt.doctor_id,
                doctor_name=appt.doctor.name,
                appointment_date=appt.appointment_date,
                time_slot=appt.time_slot,
                patient_name=appt.patient.full_name,
                patient_phone=appt.patient.phone,
                appointment_id=appt.id,
            )
            session.pending_action_json = new_pending.model_dump_json()
            requires_confirmation = True
            reply = _localized(
                lang,
                {
                    "English": f"Please confirm: cancel appointment #{appt.id} for {appt.patient.full_name} with {appt.doctor.name} on {appt.appointment_date} at {appt.time_slot}?",
                    "Hinglish": f"Confirm karein: {appt.patient.full_name} ki {appt.doctor.name} ke saath {appt.appointment_date} ({appt.time_slot}) wali appointment cancel karein?",
                    "Hindi": f"कृपया पुष्टि करें: {appt.patient.full_name} की {appt.doctor.name} के साथ अपॉइंटमेंट रद्द करें?",
                    "Marathi": f"कृपया खात्री करा: {appt.patient.full_name} यांची {appt.doctor.name} यांच्यासोबतची अपॉइंटमेंट रद्द करू का?",
                },
            )

    elif parsed.intent == "human_handoff":
        create_human_review_task(
            db=db,
            settings=runtime_settings,
            session_id=req.session_id,
            patient_name=context.get("patient_name") or "Voice/Text Caller",
            reason="Patient requested human receptionist",
            summary=f"Utterance: {req.message.strip()}",
        )
        reply = _localized(
            lang,
            {
                "English": f"I have logged a human-review escalation task for our desk team. You can also call our front desk directly at {clinic_info['phone']} during clinic hours ({clinic_info['hours_summary']}).",
                "Hinglish": f"Maine aapka request front-desk human review queue mein add kar diya hai. Aap seedha {clinic_info['phone']} par bhi call kar sakte hain.",
                "Hindi": f"मैंने आपका अनुरोध फ्रंट-डेस्क ह्यूमन रिव्यू के लिए दर्ज कर दिया है। आप सीधे {clinic_info['phone']} पर भी कॉल कर सकते हैं।",
                "Marathi": f"मी तुमची विनंती रिसेप्शन स्टाफच्या रिव्ह्यूसाठी नोंदवली आहे. तुम्ही थेट {clinic_info['phone']} वरही कॉल करू शकता.",
            },
        )

    else:  # unknown — handle explicit language switch or rotate polite prompts without generic loop spam
        if entities.explicit_language_request:
            reply = _localized(
                lang,
                {
                    "English": "Sure, I'll continue in English. How can I help you?",
                    "Hinglish": "Bilkul, ab main Hinglish mein baat karungi. Bataiye kya help chahiye?",
                    "Hindi": "जी बिल्कुल, अब मैं हिंदी में बात करूँगी। बताइए क्या मदद करूँ?",
                    "Marathi": "नक्की, आता मी मराठीत बोलेन. सांगा काय मदत करू?",
                },
            )
        else:
            unknown_count = sum(1 for item in prior_history if item.get("intent") == "unknown")
            if unknown_count % 2 == 1:
                reply = _localized(
                    lang,
                    {
                        "English": "Could you tell me if you want to book an appointment, check doctor timings, or ask about queue status?",
                        "Hinglish": "Bataiye — aapko appointment book karni hai, doctor timings poochne hain, ya queue status dekhna hai?",
                        "Hindi": "बताइए — क्या आपको अपॉइंटमेंट बुक करनी है, डॉक्टर का समय पूछना है, या टोकन स्थिति देखनी है?",
                        "Marathi": "सांगा — तुम्हाला अपॉइंटमेंट बुक करायची आहे, डॉक्टरांची वेळ विचारायची आहे, की रांग स्थिती पाहायची आहे?",
                    },
                )
            else:
                reply = _localized(
                    lang,
                    {
                        "English": "Sorry, I didn't catch that clearly. How can I help you today?",
                        "Hinglish": "Sorry, yeh saaf samajh nahi aaya. Appointment ya clinic ke baare mein kya help chahiye?",
                        "Hindi": "माफ कीजिए, यह साफ समझ नहीं आया। अपॉइंटमेंट या क्लिनिक के बारे में क्या मदद चाहिए?",
                        "Marathi": "माफ करा, हे स्पष्ट समजले नाही. अपॉइंटमेंट किंवा क्लिनिकबद्दल काय मदत हवी आहे?",
                    },
                )

    db.add(
        ConversationMessage(
            session_id=req.session_id,
            speaker="assistant",
            language=lang,
            text=reply,
            intent=parsed.intent,
        )
    )
    db.commit()

    pc_state = _build_phone_capture_state(
        context, booking_state, context.get("lookup_state") or {}, runtime_settings
    )
    in_phone_mode_turn = bool(pc_state and pc_state.active) or (
        workflow_step_before in ("collecting_contact", "confirming_phone_number")
    )

    _emit_turn_debug_log(
        session_id=req.session_id,
        raw_transcript=req.message,
        normalized_transcript=normalize_hinglish_utterance(req.message),
        detected_language=lang,
        detected_intent=parsed.intent,
        extracted_doctor=entities.doctor_name,
        extracted_date=entities.appointment_date,
        extracted_time=entities.time_slot,
        date_confidence=entities.date_confidence,
        time_confidence=entities.time_confidence,
        workflow_step_before=workflow_step_before,
        workflow_step_after=booking_state.workflow_step,
        selected_date=booking_state.appointment_date,
        selected_time=booking_state.appointment_time,
        available_slots=debug_available_slots,
        clarification_reason=clarification_reason,
        extracted_patient_name=entities.patient_name,
        phone_digits_collected=pc_state.digits_collected if pc_state else 0,
        mask_phone_fragments=in_phone_mode_turn,
    )

    return VoiceTurnResponse(
        session_id=req.session_id,
        intent=parsed.intent,
        detected_language=lang,
        speech_lang_code=LANGUAGE_TO_SPEECH_CODE[lang],  # type: ignore[arg-type]
        assistant_reply=reply,
        provider_used=provider_used,
        mode=actual_mode,  # type: ignore[arg-type]
        fallback_note=fallback_note,
        requires_confirmation=requires_confirmation,
        pending_confirmation=new_pending or pending,
        booking_state=booking_state if parsed.intent == "appointment_booking" or booking_state.selected_doctor_id or booking_state.appointment_time else None,
        source_citation=source_citation,
        caller_id_verified=caller_id_verified,
        caller_id_masked=caller_id_masked,
        appointment_reference=appointment_reference,
        conversation_ended=conversation_ended,
        phone_capture=pc_state,
        transcript=_load_transcript(db, req.session_id),
    )
