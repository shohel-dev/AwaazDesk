"""Interchangeable LLM provider abstraction for structured intent extraction.

IMPORTANT: Providers ONLY return structured intents and extracted entities.
They never execute database mutations directly.
"""

from __future__ import annotations

from difflib import SequenceMatcher
import json
import re
from abc import ABC, abstractmethod
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from app.config import Settings
from app.schemas import ExtractedEntities, IntentType, LanguageLabel, StructuredIntentResult
from app.services.doctor_knowledge import (
    detect_requested_specialty,
    extract_explicit_unmatched_doctor_name,
    has_doctor_pronoun_reference,
    is_specialization_question,
    match_doctors_by_specialty,
)
from app.services.patient_validation import (
    NAME_TRAILING_SUFFIXES,
    NON_NAME_WORDS,
    validate_and_normalize_patient_name,
    validate_and_normalize_phone,
)

STANDARD_SLOTS = [
    "09:30 AM",
    "10:00 AM",
    "10:30 AM",
    "11:00 AM",
    "11:30 AM",
    "12:00 PM",
    "05:30 PM",
    "06:00 PM",
    "06:30 PM",
    "07:00 PM",
    "07:30 PM",
    "08:00 PM",
]

MARATHI_WORDS = {
    "mala", "aahe", "ahe", "nahi", "nako", "kothe", "kuthe", "kiti", "vel", "udya",
    "aaj", "bhetaycha", "karaychi", "karaycha", "tumhi", "maze", "maza", "majhi", "maazhi",
    "naav", "sakali", "sandhyakali", "ho", "nakki", "madat", "mahiti", "krupaya", "kay",
    "pahije", "tula", "yetoy", "kasa", "kase", "ahes", "aahat", "kitva", "havi",
    "tujha", "tuza", "kon", "sanga", "aavadte", "avadte", "aavadto", "lai", "chhan", "mast",
    "vajta", "vaajta", "chi", "cha", "chyasobat", "yaanchya", "yanchi",
    "आहे", "आहेत", "नाही", "मला", "कुठे", "कोठे", "किती", "वेळ", "उद्या", "आज",
    "करा", "हो", "नको", "माझे", "माझा", "माझं", "माझी", "नाव", "सकाळी", "संध्याकाळी",
    "माहिती", "कृपया", "काय", "पाहिजे", "तुला", "तुझं", "तुम्ही", "तुमचं", "कोण", "आहात",
    "येतोय", "कसे", "हॅलो", "कितवा", "डॉक्टरांची", "अपॉइंटमेंट", "कोणते", "हवी", "हवे",
    "saanga", "मदत", "करू", "शकता", "शकतेस", "होते", "विचारायचे", "वाजता",
    "तुम्हाला", "येतो", "ऐकू", "यांची", "आजची", "रात्री", "कोणत्या", "सांगा",
    "तू", "लई", "आवडते", "आवडतो", "छान", "मस्त", "थांबा", "भारी",
}

HINDI_WORDS = {
    "mujhe", "hai", "hain", "nahi", "chahiye", "karna", "kab", "kitna", "kitne",
    "baje", "kal", "subah", "shaam", "pata", "fees", "haan", "theek", "kya",
    "meri", "mera", "aawaz", "awaaz", "aa", "rahi", "bhai", "kaise", "namaste",
    "naam", "kripya", "dawai", "bukhar", "doctor", "abhi", "kaunsa", "chal",
    "aap", "aapka", "tumhara", "kaun", "kaam", "baat", "poochni", "sakte",
    "है", "हैं", "नहीं", "मुझे", "चाहिए", "कब", "कितना", "कितने", "बजे",
    "कल", "सुबह", "शाम", "पता", "हाँ", "हां", "ठीक", "नाम", "मेरा", "मेरी",
    "कृपया", "क्या", "आवाज़", "आवाज", "रही", "कैसे", "नमस्ते", "भाई", "हो",
    "अभी", "कौन", "सा", "आपका", "तुम्हारा", "आप", "सकते", "काम", "था", "बात",
    "पूछनी", "थी", "करनी", "लेनी", "मेरी", "बुक", "अपॉइंटमेंट", "स्लॉट", "अवेलेबल",
}

HINGLISH_MARKERS = {
    "hai", "hain", "haan", "nahi", "mujhe", "kal", "aaj", "baje", "chahiye",
    "karna", "kar", "karo", "karni", "mera", "meri", "naam", "kitna", "kab", "kahan",
    "bhai", "ji", "kya", "aawaz", "awaaz", "aa", "rahi", "kaise", "theek",
    "batao", "dikhao", "abhi", "kaunsa", "chal", "raha", "ke", "saath", "par",
    "ko", "mein", "se", "do", "wali", "milega", "khali", "hoga", "tum", "leni",
    "aap", "aapka", "tumhara", "sakte", "kaun", "kaam", "tha", "ek", "baat", "poochni",
    "thi", "woh", "liye", "mere", "liye",
}


def normalize_hinglish_utterance(text: str) -> str:
    """Normalize common Hindi-English mixed speech recognition variations."""
    normalized = text.strip()
    replacements = [
        (r"\b(mujay|muje|mujhse)\b", "mujhe"),
        (r"\b(layni|leny)\b", "leni"),
        (r"\b(chahie|chahiyein)\b", "chahiye"),
        (r"\baap\s+point\s+ment\b", "appointment"),
        (r"\b(aavaz|awaz|aawaz)\b", "awaaz"),
        (r"\bapointment\b", "appointment"),
        (r"\baa\s+rhi\b", "aa rahi"),
        (r"\ba\s+rahi\b", "aa rahi"),
        (r"\b(aa\s+rahi)\s+h\b", r"\1 hai"),
        (r"\bkarni\s+h\b", "karni hai"),
        (r"\bkl\b", "kal"),
        (r"\b(tmrw|tomrw)\b", "tomorrow"),
        (r"\b(pls|plz)\b", "please"),
        (r"\b(1[0-2]|0?[1-9])\s*bj\b", r"\1 baje"),
    ]
    for pattern, repl in replacements:
        normalized = re.sub(pattern, repl, normalized, flags=re.IGNORECASE)
    return normalized

SAFETY_KEYWORDS = {
    "prescribe", "prescription", "medicine", "medicines", "tablet", "tablets",
    "pill", "pills", "antibiotic", "dosage", "dose", "diagnose", "diagnosis",
    "which medicine", "what medicine", "dawai", "dava", "goli", "goliyan",
    "batao kya khau", "kya bimari", "treatment", "औषध", "गोळी", "दवाई", "दवा",
}

EMERGENCY_KEYWORDS = {
    "chest pain", "heart attack", "can't breathe", "cannot breathe",
    "difficulty breathing", "shortness of breath", "unconscious", "fainted",
    "severe bleeding", "heavy bleeding", "stroke", "seizure", "fits",
    "poison", "overdose", "emergency", "accident",
    "sans nahi", "saans nahi", "chhati mein dard", "chhatit dukh", "behosh",
    "छातीत दुखत", "श्वास घेता येत नाही", "बेशुद्ध", "सीने में दर्द", "सांस नहीं",
}


class LLMProvider(ABC):
    """Abstract provider interface for structured intent extraction & streaming responses."""

    provider_name: str
    mode: str

    @abstractmethod
    def analyze_utterance(
        self,
        utterance: str,
        language_code: str,
        history: list[dict[str, str]],
        clinic_context: dict[str, Any],
        has_pending_confirmation: bool,
        booking_state: dict[str, Any] | None = None,
        clinic_timezone: str = "Asia/Kolkata",
    ) -> tuple[StructuredIntentResult, str | None]:
        """Extract structured intent and entities from a patient utterance."""

    def generate_response(
        self,
        utterance: str,
        language_code: str,
        history: list[dict[str, str]],
        clinic_context: dict[str, Any],
        has_pending_confirmation: bool = False,
        booking_state: dict[str, Any] | None = None,
        clinic_timezone: str = "Asia/Kolkata",
    ) -> tuple[StructuredIntentResult, str | None]:
        """Provider-independent structured response generation."""
        return self.analyze_utterance(
            utterance=utterance,
            language_code=language_code,
            history=history,
            clinic_context=clinic_context,
            has_pending_confirmation=has_pending_confirmation,
            booking_state=booking_state,
            clinic_timezone=clinic_timezone,
        )

    async def stream_response(
        self,
        text: str,
    ):
        """Yield sentence/word chunks for streaming TTS pipelines."""
        for token in text.split(" "):
            if token:
                yield f"{token} "

    def preserve_context(
        self,
        history: list[dict[str, str]],
        session_state: dict[str, Any],
    ) -> dict[str, Any]:
        """Return bounded conversation context preserved across turns."""
        return {
            "recent_history": history[-8:],
            "state": session_state,
        }


_COMMON_ENGLISH_FUNCTION_WORDS = {
    "i", "have", "actually", "another", "question", "wait", "stop", "hold", "doing", "well",
    "can", "you", "tell", "me", "what", "what's", "when", "where", "which", "who", "how",
    "please", "need", "want", "would", "like", "check", "book", "schedule", "cancel",
    "reschedule", "today", "today's", "tomorrow", "available", "slots", "slot",
    "appointment", "doctor", "doctors", "clinic", "hours", "timings", "time", "the",
    "my", "your", "name", "this", "is", "are", "for", "with", "about", "status", "queue",
    "token", "reference", "confirm", "hello", "hey", "help", "details", "thanks", "thank",
}


def _detect_explicit_language_request(utterance: str) -> LanguageLabel | None:
    """Detect when a caller explicitly asks to switch conversation language."""
    lowered = utterance.lower()
    if any(
        p in lowered
        for p in (
            "speak in english", "in english", "english mein", "english please",
            "switch to english", "talk in english",
            "इंग्लिश में", "अंग्रेजी में", "अंग्रेजी",
        )
    ):
        return "English"
    if any(
        p in lowered
        for p in (
            "hinglish mein", "speak hinglish", "in hinglish", "switch to hinglish",
            "हिंग्लिश में",
        )
    ):
        return "Hinglish"
    if any(
        p in lowered
        for p in (
            "hindi mein", "speak in hindi", "in hindi", "switch to hindi",
            "हिंदी में बात", "हिंदी में बोलो", "हिन्दी में",
        )
    ):
        return "Hindi"
    if any(
        p in lowered
        for p in (
            "marathi madhe", "speak in marathi", "in marathi", "switch to marathi",
            "मराठीत बोला", "मराठीमध्ये",
        )
    ):
        return "Marathi"
    return None


def _detect_language_with_confidence(
    utterance: str,
    language_code: str,
    last_reliable_language: LanguageLabel | None = None,
) -> tuple[LanguageLabel, float, bool]:
    """Detect Marathi, Hindi, Hinglish, or English with explicit preference priority."""
    explicit_req = _detect_explicit_language_request(utterance)
    if explicit_req:
        return explicit_req, 0.98, False

    lowered = utterance.lower()
    tokens = set(re.findall(r"[\w\u0900-\u0963\u0966-\u097f']+", lowered))
    latin_tokens = {t.strip("'") for t in tokens if re.fullmatch(r"[a-z']+", t)}

    has_devanagari = bool(re.search(r"[\u0900-\u0963\u0966-\u097f]", utterance))
    marathi_hits = len(tokens & MARATHI_WORDS)
    hindi_hits = len(tokens & HINDI_WORDS)
    hinglish_hits = len(tokens & HINGLISH_MARKERS)

    if has_devanagari:
        has_marathi_script = ("ळ" in utterance) or any(
            m in tokens for m in ("माझी", "माझा", "माझं", "आहे", "आहेत", "मला", "हवी", "हवे", "पाहिजे", "वाजता", "उद्या", "सकाळी", "संध्याकाळी", "किती", "सांगा", "डॉक्टरांची", "यांची", "लई", "आवडते", "डिसेंबर")
        )
        if has_marathi_script or marathi_hits > hindi_hits:
            return "Marathi", 0.94, False
        # When UI explicitly selects Hinglish, browser WebSpeech (hi-IN) outputs Devanagari;
        # keep Hinglish output preference rather than overriding into Devanagari Hindi.
        if language_code == "hinglish":
            return "Hinglish", 0.90, False
        if hindi_hits > marathi_hits:
            return "Hindi", 0.92, False
        if language_code == "mr-IN":
            return "Marathi", 0.85, False
        return "Hindi", 0.90, False

    # Romanized Marathi & Marathi-English code-mixed speech
    strong_marathi_roman = {"mala", "majhi", "maazhi", "pahije", "aahe", "ahe", "havi", "udya", "sakali", "sandhyakali", "vajta", "vaajta", "sanga", "krupaya", "kuthe", "kothe", "tumhi", "aavadte"}
    if tokens & strong_marathi_roman or (marathi_hits >= 2 and marathi_hits >= hinglish_hits):
        return "Marathi", 0.90, False

    # Romanized Hindi-English code-mixed speech (Hinglish)
    if hinglish_hits >= 2 or (tokens & {"mujhe", "chahiye", "karni", "leni", "batao", "bataiye", "karo", "kya", "kitne", "kahan", "kab", "mera", "meri", "tumhara", "aapka", "maan", "haan", "nahi", "kal", "aaj", "baje", "bhai", "ji", "naam", "theek", "shukriya", "alvida", "chalo", "se", "isi"}):
        return "Hinglish", 0.90, False

    # Sustained standalone English queries (5+ English function words, zero Hinglish/Marathi markers)
    # Short English phrases inside Hinglish/Hindi (e.g. "My name is Rahul", "Thanks", "Monday 5:30 PM") stay in chosen language.
    english_hits = len(latin_tokens & _COMMON_ENGLISH_FUNCTION_WORDS)
    if english_hits >= 5 and hinglish_hits == 0 and marathi_hits == 0:
        return "English", 0.90, False
    if english_hits >= 2 and hinglish_hits == 0 and marathi_hits == 0 and language_code not in ("hinglish", "hi-IN", "mr-IN"):
        return "English", 0.90, False

    # Explicit user UI selection takes priority for ambiguous/loanword turns
    if language_code == "hinglish":
        return "Hinglish", 0.86 if latin_tokens else 0.65, not bool(latin_tokens)
    if language_code == "hi-IN":
        return "Hindi", 0.84 if latin_tokens else 0.65, not bool(latin_tokens)
    if language_code == "mr-IN":
        return "Marathi", 0.84 if latin_tokens else 0.65, not bool(latin_tokens)

    default_fallback: LanguageLabel = last_reliable_language or "English"
    if len(tokens) <= 2 or (not latin_tokens and not has_devanagari):
        return default_fallback, 0.55, True

    return "English", 0.78, False


def _detect_language(utterance: str, language_code: str) -> LanguageLabel:
    """Detect Marathi, Hindi, Hinglish, or English with script + code-mixing support."""
    lang, _, _ = _detect_language_with_confidence(utterance, language_code)
    return lang


_DEVA_TO_ASCII_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def _normalize_indic_digits(text: str) -> str:
    """Convert Devanagari numerals and dot time separators (e.g. '6.00' -> '6:00')."""
    out = text.translate(_DEVA_TO_ASCII_DIGITS)
    return re.sub(r"\b(1[0-2]|0?[1-9]|[12]\d)\.(00|15|30|45)\b", r"\1:\2", out)


_SPOKEN_HOUR_WORDS: dict[str, int] = {
    "ek": 1, "एक": 1,
    "do": 2, "don": 2, "दो": 2, "दोन": 2,
    "teen": 3, "tin": 3, "तीन": 3,
    "chaar": 4, "char": 4, "चार": 4,
    "paanch": 5, "panch": 5, "पांच": 5, "पाँच": 5, "पाच": 5,
    "chhah": 6, "chhe": 6, "che": 6, "saha": 6, "छह": 6, "छः": 6, "सहा": 6,
    "saat": 7, "sat": 7, "सात": 7,
    "aath": 8, "ath": 8, "आठ": 8,
    "nau": 9, "नौ": 9, "नऊ": 9,
    "das": 10, "daha": 10, "दस": 10, "दहा": 10,
    "gyarah": 11, "akra": 11, "ग्यारह": 11, "अकरा": 11,
    "barah": 12, "bara": 12, "बारह": 12, "बारा": 12,
}

_SPOKEN_DAY_WORDS: dict[str, int] = {
    **_SPOKEN_HOUR_WORDS,
    "terah": 13, "तेरह": 13, "तेरा": 13,
    "chaudah": 14, "चौदह": 14, "चौदा": 14,
    "pandrah": 15, "पंद्रह": 15, "पंधरा": 15,
    "solah": 16, "सोलह": 16, "सोळा": 16,
    "satrah": 17, "सत्रह": 17, "सतरा": 17,
    "atharah": 18, "अठारह": 18, "अठरा": 18,
    "unnis": 19, "उन्नीस": 19, "एकोणीस": 19,
    "bees": 20, "बीस": 20, "वीस": 20,
    "ikkis": 21, "इक्कीस": 21, "एकवीस": 21,
    "bais": 22, "बाईस": 22, "बावीस": 22,
    "teis": 23, "तेईस": 23, "तेवीस": 23,
    "chaubis": 24, "चौबीस": 24, "चोवीस": 24,
    "pachchis": 25, "पच्चीस": 25, "पंचवीस": 25,
    "chhabbis": 26, "छब्बीस": 26, "सव्वीस": 26,
    "sattais": 27, "सत्ताईस": 27, "सत्तावीस": 27,
    "atthais": 28, "अट्ठाईस": 28, "अठ्ठावीस": 28,
    "untis": 29, "उनतीस": 29, "एकोणतीस": 29,
    "tees": 30, "तीस": 30,
    "iktis": 31, "इकतीस": 31, "एकतीस": 31,
}

_MONTH_ALIASES: dict[int, tuple[str, ...]] = {
    1: ("january", "jan", "जनवरी", "जानेवारी"),
    2: ("february", "feb", "फ़रवरी", "फरवरी", "फेब्रुवारी"),
    3: ("march", "mar", "मार्च"),
    4: ("april", "apr", "अप्रैल", "एप्रिल"),
    5: ("may", "मई", "मे"),
    6: ("june", "jun", "जून"),
    7: ("july", "jul", "जुलाई", "जुलै"),
    8: ("august", "aug", "अगस्त", "ऑगस्ट"),
    9: ("september", "sep", "sept", "सितंबर", "सप्टेंबर"),
    10: ("october", "oct", "अक्टूबर", "ऑक्टोबर"),
    11: ("november", "nov", "नवंबर", "नोव्हेंबर"),
    12: ("december", "dec", "दिसंबर", "दिसम्बर", "डिसेंबर", "disambar", "disembar"),
}

_WEEKDAY_ALIASES: dict[int, tuple[str, ...]] = {
    0: ("monday", "mon", "somwar", "somvar", "सोमवार", "सोमवारी", "मंडे"),
    1: ("tuesday", "tue", "tues", "mangalwar", "mangalvar", "मंगळवार", "मंगळवारी", "मंगलवार", "ट्यूसडे", "ट्युसडे"),
    2: ("wednesday", "wed", "budhwar", "budhvar", "बुधवार", "बुधवारी", "वेडनेसडे", "वेन्सडे"),
    3: ("thursday", "thu", "thur", "thurs", "guruwar", "guruvar", "गुरुवार", "गुरुवारी", "थर्सडे"),
    4: ("friday", "fri", "shukrawar", "shukravar", "शुक्रवार", "शुक्रवारी", "फ्रायडे"),
    5: ("saturday", "sat", "shaniwar", "shanivar", "शनिवार", "शनिवारी", "सॅटरडे", "सैटरडे"),
    6: ("sunday", "sun", "ravivar", "raviwar", "रविवार", "रविवारी", "संडे"),
}


def clinic_today(clinic_timezone: str = "Asia/Kolkata") -> date:
    """Return current calendar date in the clinic's configured timezone."""
    try:
        return datetime.now(ZoneInfo(clinic_timezone)).date()
    except ZoneInfoNotFoundError:
        return date.today()


def _snap_slot_minute(minute: int) -> int:
    if minute in (0, 15, 30, 45):
        return minute
    return 30 if 15 <= minute < 45 else 0


def _resolve_meridiem(hour: int, lowered: str) -> str:
    is_evening_or_night = any(
        w in lowered
        for w in (
            "shaam", "sham", "evening", "raat", "rat", "night", "tonight", "sandhyakali",
            "शाम", "रात", "रात्री", "संध्याकाळी",
        )
    )
    is_afternoon = any(w in lowered for w in ("dopahar", "afternoon", "दोपहर", "दुपारी"))
    is_morning = any(w in lowered for w in ("subah", "morning", "sakali", "सुबह", "सकाळी"))

    if is_evening_or_night or is_afternoon:
        return "PM"
    if is_morning:
        return "AM" if hour < 12 else "PM"
    if 1 <= hour <= 8:
        return "PM"
    return "AM" if hour < 12 else "PM"


def _has_explicit_meridiem_or_period(lowered: str) -> bool:
    if re.search(r"\b(?:1[0-2]|0?[1-9])(?::[0-5]\d)?\s*(?:am|pm)\b", lowered):
        return True
    return any(
        w in lowered
        for w in (
            "shaam", "sham", "evening", "raat", "rat", "night", "tonight", "sandhyakali",
            "dopahar", "afternoon", "subah", "morning", "sakali",
            "शाम", "रात", "रात्री", "संध्याकाळी", "दोपहर", "दुपारी", "सुबह", "सकाळी",
        )
    )


def _extract_time_details(
    text: str, last_ambiguous_display: str | None = None
) -> tuple[str | None, bool, str | None, str | None, bool, float]:
    """Extract normalized slot plus AM/PM ambiguity, incomplete-time signal, and confidence."""
    lowered = _normalize_indic_digits(text).lower()
    hour_word_pat = "|".join(re.escape(k) for k in _SPOKEN_HOUR_WORDS)

    # Follow-up clarification when prior turn asked noon vs midnight / afternoon vs night / 530 fragment
    if last_ambiguous_display and re.fullmatch(r"(?:1[0-2]|0?[1-9]):[0-5]\d", last_ambiguous_display):
        h, m = map(int, last_ambiguous_display.split(":"))
        if any(w in lowered for w in ("dopahar", "afternoon", "noon", "day", "pm", "shaam", "evening", "दोपहर", "दुपारी", "शाम")):
            return f"{h:02d}:{_snap_slot_minute(m):02d} PM", False, None, None, False, 0.94
        if any(w in lowered for w in ("raat", "rat", "night", "midnight", "am", "रात", "रात्री")):
            return f"{h:02d}:{_snap_slot_minute(m):02d} AM", False, None, None, False, 0.94
        if h != 12 and any(w in lowered for w in ("subah", "morning", "sakali", "सुबह", "सकाळी")):
            return f"{h:02d}:{_snap_slot_minute(m):02d} AM", False, None, None, False, 0.94
        if h != 12 and set(re.findall(r"[a-z\u0900-\u0963\u0966-\u097f]+", lowered)) & {"yes", "haan", "ha", "ho", "ok", "okay", "right", "sahi", "हाँ", "हां", "हो"}:
            return f"{h:02d}:{_snap_slot_minute(m):02d} {_resolve_meridiem(h, lowered)}", False, None, None, False, 0.90

    # Incomplete fractional time (e.g., "सुबह साढ़े", "साढ़े बजे") with no hour specified
    incomplete_frac = re.search(
        r"\b(?:saade|sade|साढ़े|साडे|paune|पौने|पावणे|sawa|सवा|सव्वा)\s*(?:बजे|वाजता|baje|vajta|की|ki|का|ka)?\s*[।.,?!]*\s*$",
        lowered,
    )
    if incomplete_frac and not re.search(rf"(?:saade|sade|साढ़े|साडे|paune|पौने|पावणे|sawa|सवा|सव्वा)\s*(?:{hour_word_pat}|1[0-2]|0?[1-9])(?=\s|$|[।.,?!])", lowered):
        return None, False, None, None, True, 0.30

    ampm_match = re.search(r"\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*(am|pm)\b", lowered)
    if ampm_match:
        hour = int(ampm_match.group(1))
        minute = int(ampm_match.group(2) or "00")
        meridiem = ampm_match.group(3).upper()
        return f"{hour:02d}:{minute:02d} {meridiem}", False, None, None, False, 0.98

    # Hindi/Hinglish/Marathi fractional hours: saade chaar (4:30), paune saat (6:45), साडेदहा (10:30)
    frac_match = re.search(
        rf"(?:^|(?<=[\s,]))(saade|sade|साढ़े|साडे|paune|पौने|पावणे|sawa|सवा|सव्वा)\s*({hour_word_pat}|1[0-2]|0?[1-9])(?=\s|$|[।.,?!])",
        lowered,
    )
    if frac_match:
        prefix = frac_match.group(1)
        raw_h = frac_match.group(2)
        hour = int(raw_h) if raw_h.isdigit() else _SPOKEN_HOUR_WORDS[raw_h]
        if prefix in ("saade", "sade", "साढ़े", "साडे"):
            minute = 30
        elif prefix in ("sawa", "सवा", "सव्वा"):
            minute = 15
        else:  # paune -> 15 minutes before hour
            minute = 45
            hour = 12 if hour == 1 else hour - 1
        meridiem = _resolve_meridiem(hour, lowered)
        return f"{hour:02d}:{minute:02d} {meridiem}", False, None, None, False, 0.92

    is_morning_clue = any(w in lowered for w in ("subah", "morning", "sakali", "सुबह", "सकाळी"))
    is_noon_clue = any(w in lowered for w in ("dopahar", "afternoon", "noon", "दोपहर", "दुपारी"))
    is_night_clue = any(w in lowered for w in ("raat", "rat", "night", "midnight", "रात", "रात्री"))

    baje_match = re.search(
        r"\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*(?:baje|vajta|vaajta|वाजता|बजे)(?=\s|$|[।.,?!])", lowered
    )
    if baje_match:
        hour = int(baje_match.group(1))
        minute = int(baje_match.group(2) or "00")
        if hour == 12:
            if is_morning_clue and not (is_noon_clue or is_night_clue):
                return None, True, f"{hour}:{minute:02d}", "morning_twelve", False, 0.55
            if not _has_explicit_meridiem_or_period(lowered):
                return None, True, f"{hour}:{minute:02d}", "bare_twelve", False, 0.55
        meridiem = _resolve_meridiem(hour, lowered)
        return f"{hour:02d}:{minute:02d} {meridiem}", False, None, None, False, 0.94

    # Spoken hour words + baje/period, e.g., "paanch baje", "दोपहर बारह बजे"
    word_baje = re.search(
        rf"(?:^|(?<=[\s,]))({hour_word_pat})\s*(?:baje|vajta|vaajta|वाजता|बजे)(?=\s|$|[।.,?!])", lowered
    )
    if word_baje:
        hour = _SPOKEN_HOUR_WORDS[word_baje.group(1)]
        if hour == 12:
            if is_morning_clue and not (is_noon_clue or is_night_clue):
                return None, True, "12:00", "morning_twelve", False, 0.55
            if not _has_explicit_meridiem_or_period(lowered):
                return None, True, "12:00", "bare_twelve", False, 0.55
        meridiem = _resolve_meridiem(hour, lowered)
        return f"{hour:02d}:00 {meridiem}", False, None, None, False, 0.92

    h24_match = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", lowered)
    if h24_match:
        hour = int(h24_match.group(1))
        minute = int(h24_match.group(2))
        if hour == 12:
            if is_morning_clue and not (is_noon_clue or is_night_clue):
                return None, True, f"{hour}:{minute:02d}", "morning_twelve", False, 0.55
            if not _has_explicit_meridiem_or_period(lowered):
                return None, True, f"{hour}:{minute:02d}", "bare_twelve", False, 0.55
        meridiem = "PM" if hour >= 12 else _resolve_meridiem(hour, lowered)
        display_hour = hour if 1 <= hour <= 12 else (hour - 12 if hour > 12 else 12)
        return f"{display_hour:02d}:{minute:02d} {meridiem}", False, None, None, False, 0.90

    # Period-guided hours like "shaam ke 6", "subah 10", "दोपहर 12", "रात्री 8"
    period_hour = re.search(
        rf"(?:raat|night|shaam|sham|evening|subah|morning|dopahar|afternoon|रात|रात्री|शाम|सुबह|सकाळी|दोपहर|दुपारी)(?:\s+ke|\s+ka|\s+ko|\s+la|\s+में|\s+के|\s+को)?\s+({hour_word_pat}|1[0-2]|0?[1-9])(?:\s|$|[।.,])",
        lowered,
    )
    if period_hour:
        raw_h = period_hour.group(1)
        hour = int(raw_h) if raw_h.isdigit() else _SPOKEN_HOUR_WORDS[raw_h]
        if hour == 12 and is_morning_clue and not (is_noon_clue or is_night_clue):
            return None, True, "12:00", "morning_twelve", False, 0.55
        meridiem = _resolve_meridiem(hour, lowered)
        return f"{hour:02d}:00 {meridiem}", False, None, None, False, 0.88

    # Compact ASR digit fragment like "530" or "1030" -> ask targeted confirmation rather than fabricating
    compact_frag = re.fullmatch(r"\s*(1[0-2]|[1-9])(00|15|30|45)\s*[।.,?!]*\s*", lowered)
    if compact_frag:
        fh = int(compact_frag.group(1))
        fm = int(compact_frag.group(2))
        return None, True, f"{fh}:{fm:02d}", "asr_time_fragment", False, 0.50

    return None, False, None, None, False, 0.0


def _extract_time_info(
    text: str, last_ambiguous_display: str | None = None
) -> tuple[str | None, bool, str | None]:
    """Backward-compatible wrapper returning (slot, time_ambiguous, ambiguous_display)."""
    slot, amb, disp, _, _, _ = _extract_time_details(text, last_ambiguous_display=last_ambiguous_display)
    return slot, amb, disp


def _normalize_time_slot(text: str) -> str | None:
    """Extract and normalize an appointment time slot string across English, Hindi, Hinglish, and Marathi."""
    slot, ambiguous, disp = _extract_time_info(text)
    if slot:
        return slot
    if ambiguous and disp:
        h, m = map(int, disp.split(":"))
        return f"{h:02d}:{_snap_slot_minute(m):02d} PM"
    return None


def _resolve_calendar_day_and_month(
    day_val: int, month_val: int | None, today: date
) -> date | None:
    """Resolve explicit day (+ optional month) into the intended upcoming date using clinic_today."""
    if not (1 <= day_val <= 31):
        return None
    if month_val is not None:
        for year in (today.year, today.year + 1):
            try:
                cand = date(year, month_val, day_val)
                if cand >= today:
                    return cand
            except ValueError:
                continue
        return None
    # Day-only ("7 तारीख", "सात तारीख"): try current month then next month(s)
    m, y = today.month, today.year
    for _ in range(3):
        try:
            cand = date(y, m, day_val)
            if cand >= today:
                return cand
        except ValueError:
            pass
        m = 1 if m == 12 else m + 1
        y = y + 1 if m == 1 else y
    return None


def _extract_date_details(
    text: str, clinic_timezone: str = "Asia/Kolkata"
) -> tuple[str | None, float, bool, str | None, str | None]:
    """Extract ISO date plus confidence and calendar-vs-weekday conflict metadata.

    Returns (iso_date, confidence, has_conflict, calendar_iso, weekday_iso).
    """
    norm_text = _normalize_indic_digits(text)
    iso_match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", norm_text)
    if iso_match:
        return iso_match.group(1), 0.99, False, iso_match.group(1), None

    lowered = norm_text.lower()
    today = clinic_today(clinic_timezone)

    # 1. Explicit calendar date ("9 दिसंबर", "सात दिसंबर", "7 December", "सात तारीख")
    cal_date: date | None = None
    day_word_pat = "|".join(sorted((re.escape(k) for k in _SPOKEN_DAY_WORDS), key=len, reverse=True))
    month_word_pat = "|".join(
        sorted((re.escape(alias) for aliases in _MONTH_ALIASES.values() for alias in aliases), key=len, reverse=True)
    )
    month_to_num = {alias: m_num for m_num, aliases in _MONTH_ALIASES.items() for alias in aliases}

    # "<day> <month>"
    dm_match = re.search(rf"(?:^|(?<=[\s,]))({day_word_pat}|3[01]|[12]\d|0?[1-9])\s*(?:st|nd|rd|th)?\s+({month_word_pat})(?=\s|$|[।.,?!])", lowered)
    if dm_match:
        raw_d, raw_m = dm_match.group(1), dm_match.group(2)
        d_int = int(raw_d) if raw_d.isdigit() else _SPOKEN_DAY_WORDS[raw_d]
        cal_date = _resolve_calendar_day_and_month(d_int, month_to_num[raw_m], today)
    else:
        # "<month> <day>"
        md_match = re.search(rf"(?:^|(?<=[\s,]))({month_word_pat})\s+({day_word_pat}|3[01]|[12]\d|0?[1-9])(?:st|nd|rd|th)?(?=\s|$|[।.,?!])", lowered)
        if md_match:
            raw_m, raw_d = md_match.group(1), md_match.group(2)
            d_int = int(raw_d) if raw_d.isdigit() else _SPOKEN_DAY_WORDS[raw_d]
            cal_date = _resolve_calendar_day_and_month(d_int, month_to_num[raw_m], today)

    if cal_date is None:
        tarikh_match = re.search(
            rf"(?:^|(?<=[\s,]))({day_word_pat}|3[01]|[12]\d|0?[1-9])\s*(?:st|nd|rd|th)?\s*(?:tarikh|tareekh|taarikh|तारीख|तारीक)(?=\s|$|[।.,?!])",
            lowered,
        )
        if tarikh_match:
            raw_d = tarikh_match.group(1)
            d_int = int(raw_d) if raw_d.isdigit() else _SPOKEN_DAY_WORDS[raw_d]
            cal_date = _resolve_calendar_day_and_month(d_int, None, today)

    # 2. Explicit weekday ("Monday", "मंडे", "ट्यूसडे", "अगली सोमवार", "सात तारीख के मंडे")
    wd_date: date | None = None
    tokens = set(re.findall(r"[\w\u0900-\u097f]+", lowered))
    force_next_week = any(w in lowered for w in ("agla", "agle", "agli", "next", "अगला", "अगले", "अगली", "पुढच्या"))
    for target_wd, aliases in _WEEKDAY_ALIASES.items():
        if tokens & set(aliases):
            delta = (target_wd - today.weekday()) % 7
            if delta == 0 and force_next_week:
                delta = 7
            wd_date = today + timedelta(days=delta)
            break

    if cal_date and wd_date:
        if cal_date.weekday() == wd_date.weekday():
            return cal_date.isoformat(), 0.98, False, cal_date.isoformat(), wd_date.isoformat()
        return None, 0.45, True, cal_date.isoformat(), wd_date.isoformat()

    if cal_date:
        return cal_date.isoformat(), 0.96, False, cal_date.isoformat(), None
    if wd_date:
        return wd_date.isoformat(), 0.92, False, None, wd_date.isoformat()

    # 3. Relative day keywords ("parso", "kal", "aaj") matched at token boundaries so surnames like "Kale" don't false-match "kal"
    if "day after tomorrow" in lowered or (tokens & {"parso", "parson", "परसों", "परवा"}):
        return (today + timedelta(days=2)).isoformat(), 0.95, False, None, None
    if tokens & {"tomorrow", "udya", "kal", "उद्या", "कल"}:
        return (today + timedelta(days=1)).isoformat(), 0.95, False, None, None
    if tokens & {"today", "tonight", "aaj", "आज"}:
        return today.isoformat(), 0.95, False, None, None

    return None, 0.0, False, None, None


def _extract_date(text: str, clinic_timezone: str = "Asia/Kolkata") -> str | None:
    """Extract ISO date string using clinic timezone, calendar dates, relative keywords, and weekdays."""
    iso_date, _, _, _, _ = _extract_date_details(text, clinic_timezone=clinic_timezone)
    return iso_date


_DEVANAGARI_DOCTOR_ALIASES: dict[str, set[str]] = {
    "ananya": {"अनन्या", "अनन्याा"},
    "deshmukh": {"देशमुख"},
    "rajesh": {"राजेश"},
    "kulkarni": {"कुलकर्णी", "कुलकरणी"},
    "meera": {"मीरा", "मिरा", "mira"},
    "joshi": {"जोशी"},
}

_DEVA_CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "च": "ch", "छ": "chh",
    "ज": "j", "झ": "jh", "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n", "प": "p", "फ": "ph",
    "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "ळ": "l",
    "व": "v", "श": "sh", "ष": "sh", "स": "s", "ह": "h",
}
_DEVA_VOWELS = {
    "अ": "a", "आ": "a", "इ": "i", "ई": "i", "उ": "u", "ऊ": "u", "ए": "e", "ऐ": "ai",
    "ओ": "o", "औ": "au", "ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u",
    "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ं": "n", "ँ": "n", "्": "",
}


def _devanagari_to_ascii_approx(word: str) -> str:
    """Best-effort Devanagari-to-ASCII phonetic key for arbitrary doctor name matching."""
    out: list[str] = []
    for idx, ch in enumerate(word):
        if ch in _DEVA_CONSONANTS:
            out.append(_DEVA_CONSONANTS[ch])
            nxt = word[idx + 1] if idx + 1 < len(word) else ""
            if nxt not in _DEVA_VOWELS and nxt != "्":
                out.append("a")
        elif ch in _DEVA_VOWELS:
            out.append(_DEVA_VOWELS[ch])
    return "".join(out).rstrip("a")


def _phonetic_norm(token: str) -> str:
    """Normalize Latin phonetic variants for Indian doctor name matching."""
    t = re.sub(r"[^a-z]", "", token.lower())
    t = t.replace("ph", "f").replace("v", "w").replace("sh", "s")
    t = re.sub(r"aa+", "a", t)
    t = re.sub(r"ee+", "i", t)
    t = re.sub(r"oo+", "u", t)
    t = re.sub(r"(.)\1+", r"\1", t)
    return t


def _extract_doctor_matches_with_type(
    text: str, doctors: list[dict[str, Any]]
) -> tuple[int | None, str | None, bool, list[str], str]:
    """Match spoken/written doctor names with exact, partial, phonetic, fuzzy, and specialty support.

    Returns (doctor_id, doctor_name, is_ambiguous, matched_candidate_names, match_type).
    """
    lowered = text.lower()
    raw_words = re.findall(r"[\w\u0900-\u097f]+", lowered)
    candidate_latin_words = [
        w for w in raw_words
        if len(w) >= 4
        and w.isascii()
        and w not in NON_NAME_WORDS
        and w not in {"appointment", "availability", "timings", "hospital", "polyclinic"}
    ]
    phonetic_words = {
        _devanagari_to_ascii_approx(w)
        for w in raw_words
        if re.search(r"[\u0900-\u097f]", w)
    }
    phonetic_words.discard("")

    matched_exact: list[dict[str, Any]] = []
    matched_partial: list[dict[str, Any]] = []
    matched_fuzzy: list[dict[str, Any]] = []

    for doc in doctors:
        name = str(doc["name"])
        parts = [
            p.lower().strip(".")
            for p in name.split()
            if len(p.strip(".")) > 2 and p.lower().strip(".") not in {"dr"}
        ]
        aliases: dict[str, set[str]] = {}
        for part in parts:
            part_aliases = {part}
            part_aliases.update(_DEVANAGARI_DOCTOR_ALIASES.get(part, set()))
            aliases[part] = part_aliases

        matched_parts_count = 0
        for part in parts:
            part_aliases = aliases[part]
            if any(re.search(rf"(?<!\w){re.escape(al)}(?!\w)", lowered) or (not al.isascii() and al in lowered) for al in part_aliases):
                matched_parts_count += 1
            elif any(
                pw == part or (len(pw) >= 4 and (pw in part or part in pw))
                for pw in phonetic_words
            ):
                matched_parts_count += 1

        if len(parts) >= 2 and matched_parts_count >= 2:
            matched_exact.append(doc)
        elif matched_parts_count == 1:
            matched_partial.append(doc)
        else:
            # Fuzzy / pronunciation check across ASCII tokens & transliterated Devanagari tokens
            all_test_words = set(candidate_latin_words) | phonetic_words
            fuzzy_hit = False
            for part in parts:
                p_norm = _phonetic_norm(part)
                for tok in all_test_words:
                    t_norm = _phonetic_norm(tok)
                    ratio_raw = SequenceMatcher(None, tok, part).ratio()
                    ratio_norm = SequenceMatcher(None, t_norm, p_norm).ratio()
                    if max(ratio_raw, ratio_norm) >= 0.80:
                        fuzzy_hit = True
                        break
                if fuzzy_hit:
                    break
            if fuzzy_hit:
                matched_fuzzy.append(doc)

    if matched_exact:
        if len(matched_exact) == 1 and not matched_partial:
            doc = matched_exact[0]
            return int(doc["id"]), str(doc["name"]), False, [str(doc["name"])], "exact"
        combined = list({d["id"]: d for d in (matched_exact + matched_partial)}.values())
        return None, None, True, [str(d["name"]) for d in combined], "none"

    if matched_partial:
        if len(matched_partial) == 1:
            doc = matched_partial[0]
            return int(doc["id"]), str(doc["name"]), False, [str(doc["name"])], "partial"
        return None, None, True, [str(d["name"]) for d in matched_partial], "none"

    if matched_fuzzy:
        if len(matched_fuzzy) == 1:
            doc = matched_fuzzy[0]
            return int(doc["id"]), str(doc["name"]), False, [str(doc["name"])], "fuzzy"
        return None, None, True, [str(d["name"]) for d in matched_fuzzy], "none"

    # Unique specialty hints when no doctor name was given
    if any(w in lowered for w in ("pediatric", "child", "bachon", "mulancha", "लहान मुले")):
        for doc in doctors:
            if "pediatric" in str(doc.get("specialty", "")).lower():
                return int(doc["id"]), str(doc["name"]), False, [str(doc["name"])], "specialty"
    if any(w in lowered for w in ("diabet", "sugar", "madhumeh", "शुगर")):
        for doc in doctors:
            if "diabet" in str(doc.get("specialty", "")).lower():
                return int(doc["id"]), str(doc["name"]), False, [str(doc["name"])], "specialty"
    if any(w in lowered for w in ("general", "physician", "gp", "fever", "checkup")):
        for doc in doctors:
            if "general" in str(doc.get("specialty", "")).lower():
                return int(doc["id"]), str(doc["name"]), False, [str(doc["name"])], "specialty"

    return None, None, False, [], "none"


def _extract_doctor_matches(
    text: str, doctors: list[dict[str, Any]]
) -> tuple[int | None, str | None, bool, list[str]]:
    """Match spoken/written doctor names across English, Hindi, Marathi, and Hinglish."""
    doc_id, doc_name, amb, cands, _ = _extract_doctor_matches_with_type(text, doctors)
    return doc_id, doc_name, amb, cands


def _extract_doctor_name(text: str, doctors: list[dict[str, Any]]) -> str | None:
    """Backward-compatible wrapper returning matched doctor display name if unambiguous."""
    _, name, ambiguous, _ = _extract_doctor_matches(text, doctors)
    return None if ambiguous else name


def _extract_patient_details_strict(
    text: str, doctors: list[dict[str, Any]] | None = None
) -> tuple[str | None, str | None, bool]:
    """Extract and strictly validate patient name, normalized mobile phone, and incomplete-digit flag."""
    phone_match = re.search(
        r"(?<!\d)((?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}|\+[1-9]\d{7,14})(?!\d)",
        text,
    )
    phone = validate_and_normalize_phone(phone_match.group(1)) if phone_match else None

    incomplete_phone = False
    if not phone:
        # Strip ISO dates & time tokens before checking if user gave an incomplete phone digit fragment
        stripped_for_digits = re.sub(r"\b20\d{2}-\d{2}-\d{2}\b", " ", text)
        stripped_for_digits = re.sub(r"\b\d{1,2}:[0-5]\d\b", " ", stripped_for_digits)
        digit_chunks = re.findall(r"(?<!\d)\d(?:[\s-]?\d){3,8}(?!\d)", stripped_for_digits)
        for chunk in digit_chunks:
            digits_only = re.sub(r"[^\d]", "", chunk)
            if 4 <= len(digits_only) < 10:
                incomplete_phone = True
                break

    # Exclude Devanagari danda (। ॥) so trailing "है।" is never glued onto captured tokens
    word_pat = r"[A-Za-z\u0900-\u0963\u0966-\u097f]+(?:['’-][A-Za-z\u0900-\u0963\u0966-\u097f]+)?"
    name_group = rf"({word_pat}(?:\s+{word_pat}){{0,3}})"
    name_patterns = [
        rf"(?:my name is|i am|this is|patient name is|name is|name:?)\s+{name_group}",
        rf"(?:mera naam|naam|मेरा नाम|नाम)\s+{name_group}",
        rf"(?:maze naav|maaze naav|majhe naav|naav|माझं नाव|माझे नाव|नाव)\s+{name_group}",
        rf"{name_group}\s+(?:mera naam hai|mera naam|is my name|मेरा नाम है|मेरा नाम|माझं नाव आहे|माझे नाव आहे)",
    ]
    stop_words = {
        "for", "at", "tomorrow", "today", "please", "and", "book", "phone", "number", "mobile",
        "फोन", "नंबर", "मोबाइल", "से", "कि", "की", "का",
    } | NAME_TRAILING_SUFFIXES
    name = None
    for pattern in name_patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            candidate = re.sub(r"[.,!?;:।॥]+", " ", match.group(1)).strip()
            raw_tokens = [w for w in candidate.split() if w]
            # Strip trailing stop/grammatical suffixes cleanly (without removing valid first/last name parts)
            while raw_tokens and raw_tokens[-1].lower() in stop_words:
                raw_tokens.pop()
            cleaned_tokens = [w for w in raw_tokens if w.lower() not in stop_words]
            validated = validate_and_normalize_patient_name(" ".join(cleaned_tokens))
            if validated:
                name = validated
                break

    if not name and phone_match:
        stripped = re.sub(re.escape(phone_match.group(1)), " ", text)
        stripped = re.sub(r"\b20\d{2}-\d{2}-\d{2}\b", " ", stripped)
        stripped = re.sub(r"\b(?:1[0-2]|0?[1-9])(?::[0-5]\d)?\s*(?:am|pm)\b", " ", stripped, flags=re.IGNORECASE)
        stripped = re.sub(r"[,;:|]+", " ", stripped).strip()
        doctor_tokens = {"dr", "dr.", "doctor", "डॉक्टर"}
        for alias_set in _DEVANAGARI_DOCTOR_ALIASES.values():
            doctor_tokens.update(alias_set)
        for doc in doctors or []:
            for part in str(doc.get("name", "")).lower().split():
                doctor_tokens.add(part.strip("."))
        words = [
            w for w in stripped.split()
            if w.lower().strip(".") not in doctor_tokens
            and w.lower() not in NON_NAME_WORDS
            and not re.fullmatch(r"\d+(?::\d+)?", w)
        ]
        if 1 <= len(words) <= 3:
            name = validate_and_normalize_patient_name(" ".join(words))

    return name, phone, incomplete_phone


def _extract_patient_details(
    text: str, doctors: list[dict[str, Any]] | None = None
) -> tuple[str | None, str | None]:
    """Backward-compatible wrapper returning strictly validated (name, phone)."""
    name, phone, _ = _extract_patient_details_strict(text, doctors)
    return name, phone


class DeterministicDemoLLMProvider(LLMProvider):
    """Deterministic multilingual NLU fallback requiring no paid API key."""

    provider_name = "deterministic-demo"
    mode = "demo"

    def analyze_utterance(
        self,
        utterance: str,
        language_code: str,
        history: list[dict[str, str]],
        clinic_context: dict[str, Any],
        has_pending_confirmation: bool,
        booking_state: dict[str, Any] | None = None,
        clinic_timezone: str = "Asia/Kolkata",
        last_reliable_language: LanguageLabel | None = None,
        lookup_state: dict[str, Any] | None = None,
    ) -> tuple[StructuredIntentResult, str | None]:
        cleaned_utterance = normalize_hinglish_utterance(utterance)
        lowered = cleaned_utterance.lower().strip()
        tokens = set(re.findall(r"[\w\u0900-\u097f']+", lowered))
        language, lang_confidence, _ = _detect_language_with_confidence(
            cleaned_utterance,
            language_code,
            last_reliable_language=last_reliable_language,
        )
        doctors = clinic_context.get("doctors", [])
        workflow_step = str((booking_state or {}).get("workflow_step") or "selecting_doctor")
        lookup_step = str((lookup_state or {}).get("step") or "none")

        # 1. Medical emergency escalation
        if any(kw in lowered for kw in EMERGENCY_KEYWORDS):
            return (
                StructuredIntentResult(
                    intent="emergency",
                    language=language,
                    confidence=0.99,
                    safety_blocked=True,
                    emergency_escalated=True,
                    safety_reason="Medical emergency detected; escalating immediately to 108/112.",
                ),
                None,
            )

        # 2. Diagnosis / prescription guardrail
        if any(kw in lowered for kw in SAFETY_KEYWORDS):
            return (
                StructuredIntentResult(
                    intent="doctor_availability",
                    language=language,
                    confidence=0.95,
                    safety_blocked=True,
                    emergency_escalated=False,
                    safety_reason="Medical diagnosis or prescription request blocked by clinic guardrails.",
                ),
                None,
            )

        # 3. Intent phrase catalogs
        voice_check_phrases = (
            "can you hear me", "do you hear me", "am i audible", "is my voice audible",
            "are you listening", "hear me", "mic check", "testing",
            "awaaz aa rahi", "aawaz aa rahi", "awaz aa rahi", "meri awaaz", "meri aawaz",
            "sunai de rahi", "सुनाई दे रही",
            "आवाज़ आ रही", "आवाज आ रही", "आवाज येतो", "आवाज येतोय", "येतोय का",
            "माझा आवाज", "ऐकू येतो", "ऐकू येतोय", "ऐकू येतंय", "सुन पा रहे",
        )
        identity_phrases = (
            "what is your name", "what's your name", "whats your name", "who are you",
            "tell me your name", "your name", "who is speaking", "who am i talking to",
            "naam kya", "name kya", "aapka naam kya", "tumhara naam kya", "tumhara naam", "aapka naam",
            "aap kaun", "tum kaun", "kaun bol raha", "tujha naav", "tuza naav", "tumcha naav",
            "tumhi kon", "kon ahat",
            "तुझं नाव", "नाव काय आहे", "तुमचं नाव", "तुम्ही कोण आहात", "कोण आहात",
            "आपका नाम क्या", "तुम्हारा नाम क्या", "नाम क्या है", "आप कौन", "तुम कौन",
        )
        capabilities_phrases = (
            "what can you do", "how can you help", "what do you do", "what help can you",
            "aap kya kya kar sakte", "kya kya kar sakte", "tum kya kar sakte",
            "aap kya kar sakte", "kya madad kar sakte",
            "आप क्या क्या कर सकते", "आप क्या कर सकते", "तुम क्या कर सकते",
            "तुम्ही काय काय करू शकता", "तुम्ही काय करू शकता", "काय करू शकतेस",
        )
        open_ended_help_phrases = (
            "haan mujhe kaam tha", "mujhe kaam tha", "mujhe ek kaam tha", "ek kaam tha",
            "ek kaam hai", "tum kar sakte ho mere liye", "mere liye woh kaam",
            "mujhe ek baat poochni", "ek baat poochni", "ek aur baat", "kuch aur poochna", "kuch poochna tha",
            "ek help chahiye", "thodi madad chahiye", "madad karoge", "madad chahiye",
            "i need your help", "need your help", "i need help", "need help", "help me",
            "wait stop", "wait, stop", "hold on", "excuse me", "ek second", "ek minute",
            "actually, i have", "actually i have", "i have another question", "another question", "one more question",
            "ek aur sawal", "ek sawal aur", "dusra sawal",
            "can you help me with something", "i have a question", "can i ask something",
            "need a favor", "something to ask",
            "हाँ मुझे काम था", "मुझे काम था", "मुझे एक काम था", "मुझे एक बात पूछनी",
            "एक बात पूछनी", "कुछ पूछना था", "मदद चाहिए", "एक और सवाल", "रुको",
            "मला एक काम होते", "मला काही विचारायचे", "एक मदत हवी होती", "मदत हवी आहे",
            "आणखी एक प्रश्न", "थांबा",
        )
        greeting_tokens = {
            "hi", "hello", "hey", "namaste", "namaskar", "hii", "helo",
            "good morning", "good afternoon", "good evening",
            "नमस्ते", "नमस्कार", "हॅलो", "हेलो", "राम",
        }
        small_talk_phrases = (
            "how are you", "how r u", "what's up", "whats up", "kaise ho", "kaise hain",
            "kya haal", "kaisa chal raha", "kasa ahes", "kase ahat", "kay pahije tula", "kay challay",
            "thank you", "thanks", "dhanyawad", "shukriya", "bye", "goodbye", "see you",
            "ok bye", "chalo bye", "alvida", "बाय", "अलविदा",
            "theek hai", "thik hai", "ठीक है", "repeat", "dobara bolo", "phir se bolo", "samajh nahi aaya",
            "you are nice", "you're great", "you are awesome", "you're helpful", "good job", "bahut achha",
            "bahut badhiya", "tum bahut achhe", "achha laga", "pasand", "तुम्ही खूप छान", "खूप छान",
            "लई आवडते", "आवडते", "आवडतो", "लई भारी", "मस्त बोलता", "तुमची मदत छान",
            "पसंद", "बहुत अच्छा", "शाबाश",
            "काय पाहिजे", "कसे आहात", "कसा आहेस", "कैसे हो", "कैसे हैं", "धन्यवाद",
        )
        ack_tokens = {"ok", "okay", "hmm", "hm", "uh", "haan", "ha", "ji", "ho", "yes", "yeah", "right", "achha", "accha", "theek", "thik", "hai", "fine", "perfect"}

        (
            doctor_id,
            doctor_name,
            doctor_ambiguous,
            doctor_candidates,
            doctor_match_type,
        ) = _extract_doctor_matches_with_type(cleaned_utterance, doctors)
        requested_specialty, _ = detect_requested_specialty(cleaned_utterance)
        explicit_doctor_matched = bool(
            doctor_name and doctor_match_type in ("exact", "partial", "fuzzy")
        )
        if requested_specialty and not doctor_name and not doctor_ambiguous:
            spec_matches = match_doctors_by_specialty(requested_specialty, doctors)
            if len(spec_matches) == 1:
                doctor_id = int(spec_matches[0]["id"])
                doctor_name = str(spec_matches[0]["name"])
                doctor_match_type = "specialty"
            elif len(spec_matches) > 1:
                doctor_ambiguous = True
                doctor_candidates = [str(d["name"]) for d in spec_matches]
        unmatched_doctor_name = (
            extract_explicit_unmatched_doctor_name(cleaned_utterance)
            if not doctor_name and not doctor_ambiguous and not requested_specialty
            else None
        )
        # Guard against generic Devanagari/English non-name words accidentally captured after "doctor"
        if unmatched_doctor_name and any(
            w in lowered for w in ("book", "appointment", "अपॉइंटमेंट", "बुक")
        ) and not any(p in lowered for p in ("dr.", "डॉ.", "specialist", "specialization")):
            unmatched_doctor_name = None
        is_spec_question = is_specialization_question(cleaned_utterance)
        has_doc_pronoun = has_doctor_pronoun_reference(cleaned_utterance)
        (
            appt_date,
            date_conf,
            date_conflict,
            date_conflict_cal,
            date_conflict_wd,
        ) = _extract_date_details(cleaned_utterance, clinic_timezone=clinic_timezone)
        last_ambig_time = (
            (booking_state or {}).get("ambiguous_time_display")
            if workflow_step == "clarifying_time"
            else None
        )
        (
            time_slot,
            time_ambiguous,
            ambiguous_time_display,
            ambiguous_time_reason,
            incomplete_time,
            time_conf,
        ) = _extract_time_details(cleaned_utterance, last_ambiguous_display=last_ambig_time)
        patient_name, patient_phone, incomplete_phone = _extract_patient_details_strict(
            cleaned_utterance, doctors
        )
        invalid_name_rejected = False

        last_assistant = next(
            (item for item in reversed(history) if item.get("speaker") == "assistant"),
            None,
        )
        in_active_booking_now = (
            workflow_step
            in {
                "selecting_doctor", "confirming_doctor", "selecting_date", "clarifying_date",
                "selecting_time", "clarifying_time", "offering_alternative",
                "collecting_patient_name", "collecting_contact", "confirming_phone_number", "confirming_caller_id",
            }
            and last_assistant is not None
            and last_assistant.get("intent") == "appointment_booking"
        )
        is_booking_date_correction = bool(
            in_active_booking_now
            and (appt_date or date_conflict)
            and any(w in lowered for w in ("तारीख बदल", "date change", "badal", "बदल", "tarikh"))
        )
        explicit_topic_switch = (
            any(p in lowered for p in voice_check_phrases)
            or any(p in lowered for p in identity_phrases)
            or any(p in lowered for p in capabilities_phrases)
            or any(p in lowered for p in open_ended_help_phrases)
            or any(p in lowered for p in small_talk_phrases)
            or any(
                w in lowered
                for w in (
                    "timing", "timings", "hours", "open", "close", "address", "location",
                    "fee", "fees", "queue", "token", "cancel", "reschedule", "staff", "human",
                    "booking reference", "batch",
                )
            )
            or is_spec_question
            or bool(requested_specialty)
            or bool(unmatched_doctor_name)
            or (any(w in lowered for w in ("badalna", "postpone", "वेळ बदला")) and not is_booking_date_correction)
        )

        _interrogative_words = {
            "what", "who", "when", "where", "which", "why", "how",
            "kya", "kab", "kahan", "kaun", "kaise", "kitna", "kitne",
            "kay", "kon", "kuthe", "क्या", "कब", "कौन", "कैसे", "किती", "काय", "कोण",
        }
        same_number_requested = any(
            p in lowered
            for p in (
                "isi mobile", "isi number", "same number", "this number", "isi phone",
                "इसी मोबाइल", "इसी नंबर", "हाच नंबर", "याच नंबर",
            )
        )
        actively_collecting_phone = (
            (
                workflow_step in ("collecting_contact", "confirming_phone_number")
                and last_assistant is not None
                and last_assistant.get("intent") == "appointment_booking"
            )
            or (
                lookup_step in ("collecting_phone", "confirming_lookup_phone")
                and last_assistant is not None
                and last_assistant.get("intent") in ("appointment_lookup", "queue_status")
            )
        )
        if ambiguous_time_reason == "asr_time_fragment":
            if actively_collecting_phone:
                time_ambiguous = False
                ambiguous_time_display = None
                ambiguous_time_reason = None
                incomplete_phone = True
            elif workflow_step == "collecting_patient_name" and last_assistant is not None and last_assistant.get("intent") == "appointment_booking":
                time_ambiguous = False
                ambiguous_time_display = None
                ambiguous_time_reason = None
                invalid_name_rejected = True

        actively_collecting_name = (
            (workflow_step == "collecting_patient_name" and last_assistant is not None and last_assistant.get("intent") == "appointment_booking")
            or (lookup_step == "collecting_name" and last_assistant is not None and last_assistant.get("intent") in ("appointment_lookup", "queue_status"))
        )
        # Prevent patient names sharing a doctor surname (e.g., "Neha Kulkarni") from switching doctors during name collection
        if (
            actively_collecting_name
            and doctor_name
            and doctor_match_type != "exact"
            and not any(w in lowered for w in ("dr", "doctor", "डॉक्टर", "appointment", "book", "milna", "switch", "change"))
        ):
            doctor_id = None
            doctor_name = None
            doctor_ambiguous = False
            doctor_candidates = []
            doctor_match_type = "none"

        if (
            actively_collecting_name
            and not patient_name
            and not patient_phone
            and not incomplete_phone
            and not same_number_requested
            and not appt_date
            and not date_conflict
            and not time_slot
            and not time_ambiguous
            and not incomplete_time
            and not doctor_name
            and not explicit_topic_switch
            and not (tokens <= (ack_tokens | {"no", "nahi", "nako", "नको", "नाही"}))
            and not (tokens & _interrogative_words)
        ):
            strict_candidate = validate_and_normalize_patient_name(cleaned_utterance)
            if strict_candidate:
                patient_name = strict_candidate
            elif cleaned_utterance.strip():
                invalid_name_rejected = True

        # 4. Confirmation & multi-step decision resolution
        confirmation_decision: str = "none"
        confirm_words = {
            "yes", "confirm", "confirmed", "ok", "okay", "sure", "proceed", "sahi",
            "haan", "ha", "ho", "nakki", "chalega", "pakka", "bilkul", "kara", "correct",
            "हाँ", "हां", "हो", "नक्की", "बुक", "कन्फर्म", "पक्का", "बरोबर", "सही", "जी",
        }
        confirm_phrases = (
            "kar do", "book it", "confirm it", "yes, confirm it", "go ahead",
            "theek hai", "haan ji", "ji haan", "pakka kar do", "confirm kar do", "book kar do",
            "कर दो", "कन्फर्म कर दो", "बुक कर दो", "पक्का कर दो", "जी हाँ",
            "ठीक है, कर दो", "ठीक है कर दो", "बुक करा", "कन्फर्म करा", "नक्की करा", "sahi hai",
        )
        decline_words = {
            "no", "nope", "cancel", "stop", "don't", "dont", "nahi", "na", "nako", "galat",
            "mat", "नको", "नाही", "रद्द", "मत", "गलत", "अन्य", "dusra", "another",
        }
        has_new_query_topic = any(
            w in lowered
            for w in (
                "timing", "timings", "hours", "slot", "available", "availability",
                "address", "location", "fee", "question", "sawal", "poochne", "poochna",
                "queue", "token", "naam", "name", "booking reference", "batch",
                "specialist", "specialization", "specialize", "specializes", "kis cheez",
                "change time", "reschedule", "time badal", "dusra time", "alag time",
            )
        )
        cleaned_short = re.sub(r"[।.,!?]+", "", lowered).strip()
        is_post_confirm_window = (
            workflow_step == "booking_confirmed"
            and last_assistant is not None
            and last_assistant.get("intent") == "appointment_booking"
        )
        if (has_pending_confirmation or is_post_confirm_window) and not has_new_query_topic and not time_slot:
            # Handle ASR-clipped "दो" (from "कर दो") and all explicit EN/HG/HI/MR confirmation phrases
            if (
                tokens & confirm_words
                or any(phrase in lowered for phrase in confirm_phrases)
                or cleaned_short in {"दो", "तो कन्फर्म कर दो", "कन्फर्म कर दो"}
            ):
                confirmation_decision = "confirm"
            elif has_pending_confirmation and tokens & decline_words:
                confirmation_decision = "decline"
        elif workflow_step in {"offering_alternative", "confirming_doctor", "confirming_caller_id", "confirming_phone_number"} and not has_new_query_topic:
            if tokens & confirm_words or any(phrase in lowered for phrase in (*confirm_phrases, "woh kar do", "chalta hai", "isi number")):
                confirmation_decision = "accept_alternative" if workflow_step == "offering_alternative" else "confirm"
            elif tokens & decline_words:
                confirmation_decision = "decline"

        # 5. Intent phrase detection
        is_explicit_availability_question = (
            any(
                w in lowered
                for w in (
                    "slot", "slots", "available", "availabel", "avail hai", "availability",
                    "khali", "free hai", "rikama",
                    "kitne baje available", "kitne baje khali", "kaunse slots",
                    "स्लॉट", "अवेलेबल", "कधी मिळेल",
                )
            )
            and not any(w in lowered for w in ("book", "schedule", "appointment", "बुक", "अपॉइंटमेंट", "book kar do"))
        )
        is_doctor_timings_question = (
            any(w in lowered for w in ("timing", "timings", "kab aate", "kab milte"))
            and ("doctor" in lowered or bool(doctor_name))
            and "clinic" not in lowered
            and not any(w in lowered for w in ("book", "appointment"))
        )

        # Returning patient lookup & reference queries (distinct from booking)
        is_personal_lookup_phrase = (
            any(
                p in lowered
                for p in (
                    "kab ki hai", "kab hai", "kitne baje ki hai", "kitne baje hai",
                    "kya time", "time kya hai", "kis doctor ke saath", "kis doctor",
                    "which doctor did i", "when is my appointment", "what time is my appointment",
                    "check my appointment", "my appointment details", "lookup appointment",
                    "book ki thi", "book kiya tha", "booked an appointment",
                    "details bata sakte", "details batao", "details saanga",
                    "किती वाजता आहे", "माझी अपॉइंटमेंट", "मेरी अपॉइंटमेंट कब", "अपॉइंटमेंट कब है",
                    "booking reference", "appointment reference", "appointment ka number",
                    "meri appointment ka number", "appointment id", "check my booking",
                )
            )
            and not any(
                b in lowered
                for b in ("book karni", "book karna", "book karo", "leni hai", "chahiye", "havi ahe", "pahije", "बुक करा", "चाहिए", "पाहिजे")
            )
        )
        is_reference_lookup = any(
            p in lowered
            for p in ("booking reference", "appointment reference", "appointment ka number", "appointment id")
        )
        is_general_clinic_queue_ask = any(
            w in lowered for w in ("abhi", "chal raha", "running", "current", "wait time", "waiting", "किती वेळ")
        )
        is_personal_token_query = any(
            p in lowered
            for p in (
                "mera token", "meri token", "my token", "batch number", "mera batch",
                "maza token", "माझा टोकन", "मेरा टोकन", "बॅच नंबर", "बैच नंबर",
                "mujhe token", "mujhe apna token", "what is my token",
            )
        ) or (
            not is_general_clinic_queue_ask
            and any(p in lowered for p in ("token number batao", "token number batayein", "token number saanga", "token number kya hai"))
        )
        query_scope: str | None = None
        if is_reference_lookup:
            query_scope = "reference"
        elif is_personal_token_query:
            query_scope = "token"
        elif is_personal_lookup_phrase:
            query_scope = "appointment_details"

        is_phone_number_mention = any(
            p in lowered for p in ("phone number", "mobile number", "contact number", "ph number", "mera number", "my number")
        )
        is_queue_query = (
            any(
                w in lowered
                for w in (
                    "token", "queue", "wait time", "waiting", "turn", "batch",
                    "queue number", "token number", "kitva",
                    "टोकन", "कतार", "रांग", "कितवा", "बैच", "बॅच",
                )
            )
            or (
                "number" in lowered
                and not is_phone_number_mention
                and not patient_phone
                and not incomplete_phone
                and not actively_collecting_phone
                and "book" not in lowered
                and "appointment ka number" not in lowered
            )
        )
        if is_queue_query and not query_scope:
            query_scope = "token" if is_personal_token_query else "general"

        in_active_booking_step = in_active_booking_now
        is_pure_small_talk_end_or_thanks = any(
            w in lowered
            for w in ("bye", "goodbye", "see you", "alvida", "chalo bye", "बाय", "अलविदा", "thank", "shukriya", "dhanyawad", "धन्यवाद")
        )
        continuing_booking = bool(
            last_assistant
            and last_assistant.get("intent") == "appointment_booking"
            and not is_pure_small_talk_end_or_thanks
            and (
                doctor_name
                or doctor_ambiguous
                or appt_date
                or date_conflict
                or time_slot
                or time_ambiguous
                or incomplete_time
                or patient_name
                or patient_phone
                or incomplete_phone
                or same_number_requested
                or invalid_name_rejected
                or (
                    actively_collecting_phone
                    and workflow_step in ("collecting_contact", "confirming_phone_number")
                    and not explicit_topic_switch
                    and not any(w in lowered for w in ("cancel", "reschedule", "radd", "रद्द"))
                )
                or (in_active_booking_step and not explicit_topic_switch and confirmation_decision != "none")
            )
            and "?" not in lowered
            and not is_explicit_availability_question
            and not is_personal_lookup_phrase
            and not is_reference_lookup
        )

        continuing_lookup = bool(
            last_assistant
            and last_assistant.get("intent") in ("appointment_lookup", "queue_status")
            and lookup_step in ("collecting_name", "collecting_phone", "confirming_lookup_phone", "confirming_caller_id_lookup", "selecting_appointment")
            and not is_pure_small_talk_end_or_thanks
            and (
                not explicit_topic_switch
                or same_number_requested
                or (actively_collecting_phone and not is_clinic_info and not doctor_name)
            )
            and not any(w in lowered for w in ("book", "schedule", "reschedule", "cancel", "बुक", "रद्द"))
        )

        is_human_handoff = any(
            w in lowered
            for w in (
                "human", "staff", "receptionist", "real person", "talk to a person",
                "speak to a person", "talk to someone", "speak to someone",
                "callback", "call back", "insaan", "माणूस", "स्टाफ", "रिसेप्शन",
            )
        )
        is_booking_request = (
            any(
                w in lowered
                for w in (
                    "book", "schedule", "appointment", "number lav", "मिलना", "milna",
                    "अपॉइंटमेंट", "बुक", "doctor se baat karni", "डॉक्टर से बात करनी",
                )
            )
            or bool(
                doctor_name
                and appt_date
                and (time_slot or time_ambiguous or incomplete_time)
                and not is_explicit_availability_question
                and not is_doctor_timings_question
                and not is_spec_question
            )
            or continuing_booking
        )
        is_doctor_availability = (
            is_explicit_availability_question
            or is_doctor_timings_question
            or is_spec_question
            or bool(requested_specialty)
            or bool(unmatched_doctor_name)
            or bool(doctor_name)
            or any(
                w in lowered
                for w in (
                    "slot", "available", "availability", "free time", "khali", "rikama",
                    "doctor", "specialist", "pediatric", "physician", "diabet", "dr.",
                    "कधी मिळेल", "स्लॉट", "अवेलेबल", "डॉक्टर", "डॉक्टरांची",
                )
            )
        )
        is_clinic_info = any(
            w in lowered
            for w in (
                "timing", "timings", "hours", "open", "close", "address", "location",
                "where", "fee", "fees", "charges", "service", "services", "clinic",
                "phone", "pata", "kothe", "kuthe", "vel", "वेळ", "पत्ता", "फी", "क्लिनिक",
            )
        )

        if (
            actively_collecting_phone
            and workflow_step in ("collecting_contact", "confirming_phone_number")
            and "confirming_phone_number" == workflow_step
            and any(p in lowered for p in ("last digit", "aakhri digit", "galat", "hatao", "start again", "dobara"))
        ):
            confirmation_decision = "none"

        # 6. Intent priority classification (explicit topic switches & lookup win cleanly!)
        intent: IntentType = "unknown"
        if (has_pending_confirmation or is_post_confirm_window or workflow_step in {"offering_alternative", "confirming_doctor", "confirming_caller_id", "confirming_phone_number"}) and confirmation_decision != "none":
            intent = "appointment_booking"
        elif has_pending_confirmation and (time_slot or time_ambiguous or any(p in lowered for p in ("change time", "time badal", "dusra time", "alag time", "different time"))):
            intent = "appointment_booking"
        elif any(p in lowered for p in voice_check_phrases):
            intent = "voice_check"
        elif any(p in lowered for p in identity_phrases):
            intent = "identity"
        elif any(p in lowered for p in capabilities_phrases):
            intent = "capabilities"
        elif any(p in lowered for p in open_ended_help_phrases):
            intent = "open_ended_help"
        elif is_human_handoff:
            intent = "human_handoff"
        elif any(w in lowered for w in ("cancel", "radd", "delete", "रद्द", "कैंसल")):
            intent = "appointment_cancel"
        elif any(w in lowered for w in ("reschedule", "change time", "shift", "postpone", "badal", "badalna", "बदल", "वेळ बदला")) and not is_booking_date_correction:
            intent = "appointment_reschedule"
        elif is_personal_lookup_phrase or is_reference_lookup:
            intent = "appointment_lookup"
        elif is_queue_query:
            intent = "queue_status"
        elif continuing_lookup:
            intent = last_assistant.get("intent")  # type: ignore[assignment]
            query_scope = (lookup_state or {}).get("query_scope") or ("token" if intent == "queue_status" else "appointment_details")
        elif is_explicit_availability_question or is_doctor_timings_question or is_spec_question or unmatched_doctor_name:
            intent = "doctor_availability"
        elif is_booking_request:
            intent = "appointment_booking"
        elif requested_specialty:
            intent = "doctor_availability"
        elif "clinic" in lowered and is_clinic_info and not doctor_name:
            intent = "clinic_info"
        elif is_doctor_availability:
            intent = "doctor_availability"
        elif is_clinic_info:
            intent = "clinic_info"
        elif any(p in lowered for p in small_talk_phrases) or tokens <= ack_tokens:
            intent = "small_talk"
        elif (tokens & greeting_tokens) or any(
            lowered.startswith(g) for g in ("hello", "hey", "hi ", "namaste", "namaskar", "good morning", "good evening", "नमस्ते", "नमस्कार", "हॅलो")
        ):
            intent = "greeting"

        # Continue an active multi-turn booking flow OR capture standalone date/time intent cleanly
        if intent == "unknown" and not explicit_topic_switch:
            if history and (time_slot or time_ambiguous or incomplete_time or appt_date or date_conflict or patient_name or patient_phone or incomplete_phone or invalid_name_rejected):
                if last_assistant and last_assistant.get("intent") in ("appointment_booking", "doctor_availability"):
                    intent = "appointment_booking"
                elif last_assistant and last_assistant.get("intent") in ("appointment_lookup", "queue_status"):
                    intent = last_assistant.get("intent")  # type: ignore[assignment]
            if intent == "unknown" and (appt_date or date_conflict or incomplete_time or time_ambiguous or time_slot):
                intent = "appointment_booking"

        # Inherit doctor from booking_state or recent conversation history (patient & assistant) when needed
        last_turn_unmatched = bool(
            last_assistant
            and any(
                phrase in (last_assistant.get("text") or "").lower()
                for phrase in ("not find", "nahi hain", "नहीं हैं", "नाहीत", "records mein")
            )
        )
        if (
            not doctor_name
            and not doctor_ambiguous
            and not requested_specialty
            and not unmatched_doctor_name
            and not (has_doc_pronoun and last_turn_unmatched)
            and history
            and intent in (
                "doctor_availability",
                "appointment_booking",
                "appointment_reschedule",
                "appointment_cancel",
            )
        ):
            if booking_state and booking_state.get("selected_doctor_name"):
                doctor_id = booking_state.get("selected_doctor_id")
                doctor_name = booking_state.get("selected_doctor_name")
                doctor_match_type = "exact"
            else:
                for item in reversed(history[-6:]):
                    p_id, p_name, p_amb, _, p_kind = _extract_doctor_matches_with_type(
                        item.get("text", ""), doctors
                    )
                    if p_name and not p_amb:
                        doctor_id = p_id
                        doctor_name = p_name
                        doctor_match_type = p_kind  # type: ignore[assignment]
                        break

        doctor_query_kind: str = "none"
        if intent == "doctor_availability":
            if requested_specialty and not explicit_doctor_matched and not is_explicit_availability_question and not is_doctor_timings_question:
                doctor_query_kind = "specialty_search"
            elif is_spec_question:
                doctor_query_kind = "specialization"
            elif is_doctor_timings_question:
                doctor_query_kind = "timings"
            else:
                doctor_query_kind = "availability"

        # Determine sub-kind for small_talk (goodbye, thanks, acknowledgement, repeat, compliment)
        small_talk_kind: str | None = None
        if intent == "small_talk":
            if any(w in lowered for w in ("bye", "goodbye", "see you", "alvida", "chalo bye", "बाय", "अलविदा")):
                small_talk_kind = "goodbye"
            elif any(w in lowered for w in ("thank", "dhanyawad", "shukriya", "धन्यवाद")):
                small_talk_kind = "thanks"
            elif any(w in lowered for w in ("repeat", "dobara bolo", "phir se bolo", "samajh nahi aaya", "पुन्हा सांगा", "दोबारा")):
                small_talk_kind = "repeat"
            elif any(w in lowered for w in ("आवडते", "आवडतो", "छान", "मस्त", "भारी", "pasand", "good job", "nice", "great", "awesome", "bahut achha", "bahut badhiya")):
                small_talk_kind = "compliment"
            elif (
                tokens <= ack_tokens
                or re.fullmatch(r"\s*(?:theek hai|thik hai|ठीक है|sahi hai|ok ji|haan ji)[.,!। ]*", lowered) is not None
            ):
                small_talk_kind = "acknowledgement"
            else:
                small_talk_kind = "general"

        entities = ExtractedEntities(
            doctor_id=doctor_id,
            doctor_name=doctor_name,
            doctor_ambiguous=doctor_ambiguous,
            doctor_candidates=doctor_candidates,
            doctor_match_type=doctor_match_type,  # type: ignore[arg-type]
            appointment_date=appt_date,
            date_confidence=date_conf,
            date_conflict=date_conflict,
            date_conflict_calendar=date_conflict_cal,
            date_conflict_weekday=date_conflict_wd,
            time_slot=time_slot,
            time_confidence=time_conf,
            time_ambiguous=time_ambiguous,
            ambiguous_time_display=ambiguous_time_display,
            ambiguous_time_reason=ambiguous_time_reason,
            incomplete_time_detected=incomplete_time,
            new_time_slot=time_slot if intent == "appointment_reschedule" else None,
            patient_name=patient_name,
            patient_phone=patient_phone,
            incomplete_phone_detected=incomplete_phone,
            invalid_name_rejected=invalid_name_rejected,
            same_number_requested=same_number_requested,
            small_talk_kind=small_talk_kind,  # type: ignore[arg-type]
            explicit_language_request=_detect_explicit_language_request(cleaned_utterance),
            query_scope=query_scope,  # type: ignore[arg-type]
            requested_specialty=requested_specialty,
            doctor_query_kind=doctor_query_kind,  # type: ignore[arg-type]
            unmatched_doctor_name=unmatched_doctor_name,
        )

        return (
            StructuredIntentResult(
                intent=intent,
                language=language,
                confidence=0.45 if intent == "unknown" else max(0.78, lang_confidence),
                entities=entities,
                confirmation_decision=confirmation_decision,  # type: ignore[arg-type]
                safety_blocked=False,
            ),
            None,
        )


class GeminiLLMProvider(LLMProvider):
    """Live Gemini REST API provider for structured intent extraction."""

    provider_name = "gemini"
    mode = "live"

    def __init__(self, api_key: str, model: str = "gemini-2.5-flash") -> None:
        self.api_key = api_key
        self.model = model
        self._fallback = DeterministicDemoLLMProvider()

    def analyze_utterance(
        self,
        utterance: str,
        language_code: str,
        history: list[dict[str, str]],
        clinic_context: dict[str, Any],
        has_pending_confirmation: bool,
        booking_state: dict[str, Any] | None = None,
        clinic_timezone: str = "Asia/Kolkata",
        last_reliable_language: LanguageLabel | None = None,
        lookup_state: dict[str, Any] | None = None,
    ) -> tuple[StructuredIntentResult, str | None]:
        det_res, _ = self._fallback.analyze_utterance(
            utterance=utterance,
            language_code=language_code,
            history=history,
            clinic_context=clinic_context,
            has_pending_confirmation=has_pending_confirmation,
            booking_state=booking_state,
            clinic_timezone=clinic_timezone,
            last_reliable_language=last_reliable_language,
            lookup_state=lookup_state,
        )

        # Short-circuit emergencies/prescriptions/active phone capture without waiting on external latency
        workflow_step = str((booking_state or {}).get("workflow_step") or "")
        lookup_step = str((lookup_state or {}).get("step") or "")
        if det_res.safety_blocked or det_res.intent == "emergency":
            return det_res, None

        today = clinic_today(clinic_timezone)
        today_iso = today.isoformat()
        tomorrow_iso = (today + timedelta(days=1)).isoformat()

        system_prompt = (
            "You are an intent and entity extractor for AwaazDesk, a clinic receptionist in India.\n"
            "Rules:\n"
            "1. Never diagnose diseases or prescribe medicines. If asked for medical advice/diagnosis/medicines, set safety_blocked=true.\n"
            "2. If medical emergency symptoms appear, set intent='emergency', emergency_escalated=true, safety_blocked=true.\n"
            "3. Never invent clinic timings, doctors, or specializations, and never execute DB writes; classify into one of: "
            "greeting, small_talk, identity, capabilities, open_ended_help, voice_check, clinic_info, "
            "doctor_availability, appointment_booking, appointment_lookup, appointment_cancel, appointment_reschedule, "
            "queue_status, emergency, human_handoff, unknown. Classify questions about doctor specializations or specialist availability "
            "(e.g. eye doctor / gynecologist / 'kis cheez ke specialist' / pronoun follow-ups like 'unki specialization') as doctor_availability.\n"
            "4. Support Marathi, Hindi, Hinglish, and English. If selected speech language is 'hinglish', prefer language='Hinglish'.\n"
            f"5. Today is {today_iso}; tomorrow is {tomorrow_iso}. Output ISO YYYY-MM-DD for appointment_date when known.\n"
            f"6. Available clinic doctors (strict source of truth): {json.dumps(clinic_context.get('doctors', []))}\n"
            f"7. Pending confirmation active: {has_pending_confirmation}; booking_step={workflow_step or 'none'}; lookup_step={lookup_step or 'none'}\n"
            "8. Preserve conversational context from recent history so pronoun questions ('unki', 'woh', 'their') resolve to the active doctor.\n"
            "Return ONLY valid JSON matching keys: intent, language (Marathi|Hindi|Hinglish|English), "
            "confidence, entities {doctor_name, appointment_date, time_slot, new_time_slot, patient_name, patient_phone, reason}, "
            "confirmation_decision (confirm|decline|accept_alternative|none), safety_blocked (bool), emergency_escalated (bool), safety_reason (string|null)."
        )

        recent_history = history[-6:]
        user_payload = (
            f"Selected speech language: {language_code}\n"
            f"Recent history: {json.dumps(recent_history)}\n"
            f"Patient utterance: {utterance}"
        )

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        body = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_payload}]}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }

        try:
            with httpx.Client(timeout=8.0) as client:
                response = client.post(
                    url,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": self.api_key,
                    },
                    json=body,
                )
            response.raise_for_status()
            data = response.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = StructuredIntentResult.model_validate_json(text)

            # Align Gemini output with deterministic clinical guardrails & state-machine contracts
            parsed.safety_blocked = parsed.safety_blocked or det_res.safety_blocked
            parsed.emergency_escalated = parsed.emergency_escalated or det_res.emergency_escalated
            if det_res.entities.explicit_language_request:
                parsed.language = det_res.entities.explicit_language_request
            elif language_code.strip().lower() == "hinglish":
                parsed.language = det_res.language
            elif det_res.confidence >= 0.85 and det_res.language != parsed.language:
                parsed.language = det_res.language

            doctors = clinic_context.get("doctors", [])
            if parsed.entities.appointment_date:
                iso_d = (
                    parsed.entities.appointment_date
                    if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", str(parsed.entities.appointment_date).strip())
                    else _extract_date(str(parsed.entities.appointment_date), clinic_timezone=clinic_timezone)
                )
                parsed.entities.appointment_date = iso_d
            if det_res.entities.date_conflict:
                parsed.entities.appointment_date = None
                parsed.entities.date_conflict = True
                parsed.entities.date_conflict_calendar = det_res.entities.date_conflict_calendar
                parsed.entities.date_conflict_weekday = det_res.entities.date_conflict_weekday
            elif not parsed.entities.appointment_date and det_res.entities.appointment_date:
                parsed.entities.appointment_date = det_res.entities.appointment_date
                parsed.entities.date_confidence = det_res.entities.date_confidence

            if parsed.entities.time_slot:
                norm_slot, _, _ = _extract_time_info(parsed.entities.time_slot)
                parsed.entities.time_slot = norm_slot
            if det_res.entities.time_ambiguous or det_res.entities.incomplete_time_detected:
                parsed.entities.time_slot = None
                parsed.entities.time_ambiguous = det_res.entities.time_ambiguous
                parsed.entities.ambiguous_time_display = det_res.entities.ambiguous_time_display
                parsed.entities.ambiguous_time_reason = det_res.entities.ambiguous_time_reason
                parsed.entities.incomplete_time_detected = det_res.entities.incomplete_time_detected
            elif not parsed.entities.time_slot and det_res.entities.time_slot:
                parsed.entities.time_slot = det_res.entities.time_slot
                parsed.entities.time_confidence = det_res.entities.time_confidence

            if parsed.entities.new_time_slot:
                norm_new, _, _ = _extract_time_info(parsed.entities.new_time_slot)
                parsed.entities.new_time_slot = norm_new
            if not parsed.entities.new_time_slot and det_res.entities.new_time_slot:
                parsed.entities.new_time_slot = det_res.entities.new_time_slot

            if parsed.entities.doctor_name:
                d_id, d_name, d_amb, d_cands, d_type = _extract_doctor_matches_with_type(
                    parsed.entities.doctor_name, doctors
                )
                if d_name and not d_amb:
                    parsed.entities.doctor_id = d_id
                    parsed.entities.doctor_name = d_name
                    parsed.entities.doctor_match_type = d_type  # type: ignore[assignment]
                elif d_amb:
                    parsed.entities.doctor_ambiguous = True
                    parsed.entities.doctor_candidates = d_cands
                    parsed.entities.doctor_name = None
                else:
                    parsed.entities.doctor_name = det_res.entities.doctor_name
                    parsed.entities.doctor_id = det_res.entities.doctor_id
            elif det_res.entities.doctor_name or det_res.entities.doctor_ambiguous:
                parsed.entities.doctor_id = det_res.entities.doctor_id
                parsed.entities.doctor_name = det_res.entities.doctor_name
                parsed.entities.doctor_ambiguous = det_res.entities.doctor_ambiguous
                parsed.entities.doctor_candidates = det_res.entities.doctor_candidates
                parsed.entities.doctor_match_type = det_res.entities.doctor_match_type
            parsed.entities.requested_specialty = det_res.entities.requested_specialty
            parsed.entities.doctor_query_kind = det_res.entities.doctor_query_kind
            parsed.entities.unmatched_doctor_name = det_res.entities.unmatched_doctor_name

            if parsed.entities.patient_name:
                parsed.entities.patient_name = validate_and_normalize_patient_name(parsed.entities.patient_name)
            if not parsed.entities.patient_name and det_res.entities.patient_name:
                parsed.entities.patient_name = det_res.entities.patient_name
            parsed.entities.invalid_name_rejected = (
                det_res.entities.invalid_name_rejected and not parsed.entities.patient_name
            )

            if parsed.entities.patient_phone:
                parsed.entities.patient_phone = validate_and_normalize_phone(parsed.entities.patient_phone)
            if not parsed.entities.patient_phone and det_res.entities.patient_phone:
                parsed.entities.patient_phone = det_res.entities.patient_phone
            parsed.entities.incomplete_phone_detected = (
                det_res.entities.incomplete_phone_detected and not parsed.entities.patient_phone
            )
            parsed.entities.same_number_requested = det_res.entities.same_number_requested
            parsed.entities.explicit_language_request = det_res.entities.explicit_language_request
            parsed.entities.small_talk_kind = det_res.entities.small_talk_kind
            parsed.entities.query_scope = det_res.entities.query_scope

            if det_res.confirmation_decision != "none":
                parsed.confirmation_decision = det_res.confirmation_decision
            if parsed.intent == "unknown" and det_res.intent != "unknown":
                parsed.intent = det_res.intent
                parsed.confidence = max(parsed.confidence, det_res.confidence)
            if det_res.intent == "doctor_availability" and (
                det_res.entities.doctor_query_kind in ("specialization", "specialty_search")
                or det_res.entities.unmatched_doctor_name
            ):
                parsed.intent = "doctor_availability"
            if (
                workflow_step in ("collecting_patient_name", "collecting_contact", "confirming_phone_number", "confirming_doctor", "offering_alternative")
                and det_res.intent == "appointment_booking"
            ):
                parsed.intent = "appointment_booking"
            elif (
                lookup_step in ("collecting_name", "collecting_phone", "confirming_lookup_phone", "confirming_caller_id_lookup", "selecting_appointment")
                and det_res.intent in ("appointment_lookup", "queue_status")
            ):
                parsed.intent = det_res.intent

            return parsed, None
        except Exception as exc:
            return (
                det_res,
                f"Gemini API unavailable ({type(exc).__name__}); used deterministic demo fallback.",
            )


def get_llm_provider(settings: Settings) -> LLMProvider:
    """Return configured LLM provider (live Gemini only when valid key exists)."""
    if settings.is_gemini_configured:
        return GeminiLLMProvider(
            api_key=settings.gemini_api_key.strip(),
            model=settings.gemini_model,
        )
    return DeterministicDemoLLMProvider()
