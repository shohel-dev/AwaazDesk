"""Strict patient name and phone validation shared across NLU and database layers.

Prevents invalid ASR fragments (e.g., '.', 'Take .', fillers, generic commands)
from entering confirmation or database appointment records.
"""

from __future__ import annotations

import re

INDIAN_MOBILE_REGEX = re.compile(r"^[6-9]\d{9}$")
E164_INTL_REGEX = re.compile(r"^\+[1-9]\d{7,14}$")

# Single-word ASR artifacts, confirmations, verbs, and clinic nouns that must never be accepted as patient names
NON_NAME_WORDS: set[str] = {
    "a", "an", "the", "this", "that", "these", "those", "it", "i", "me", "my", "you", "your",
    "we", "us", "they", "he", "she",
    "ok", "okay", "yes", "yeah", "yep", "no", "nope", "nah", "sure", "fine", "right",
    "haan", "ha", "han", "haanji", "ji", "nahi", "na", "nako", "ho", "nakki", "theek", "thik",
    "achha", "accha", "chalta", "chalega", "chalo", "hmm", "hm", "uh", "um", "er", "ah",
    "hello", "hi", "hey", "namaste", "namaskar", "bye", "goodbye", "alvida", "thanks", "thank",
    "shukriya", "dhanyawad", "please", "sorry", "excuse", "pardon", "wait", "stop", "hold", "cancel", "confirm",
    "confirmed", "decline", "take", "took", "taken", "give", "get", "got", "make", "made",
    "put", "say", "said", "tell", "told", "check", "look", "see", "hear", "listen",
    "speak", "talk", "call", "calling", "book", "booked", "booking", "schedule",
    "reschedule", "appointment", "appointments", "doctor", "doctors", "dr", "clinic",
    "slot", "slots", "time", "times", "date", "today", "tomorrow", "yesterday",
    "kal", "aaj", "udya", "parso", "subah", "shaam", "dopahar", "raat", "baje",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "mande", "december",
    "token", "queue", "batch", "reference", "ref", "number", "mobile", "phone", "contact",
    "caller", "id", "details", "status", "name", "naam", "naav", "mera", "meri", "mere", "maze",
    "maza", "humara", "aapka", "tumhara", "hai", "hain", "hoon", "hu", "hun", "is", "am",
    "ahe", "aahe", "tha", "thi", "se", "isi", "same",
    "kya", "kab", "kahan", "kaun", "kaise", "kitna", "kitne", "chahiye", "pahije",
    "leni", "karni", "karna", "kar", "karo", "batao", "bataiye", "sanga", "test", "testing",
    "mic", "voice", "audio", "unknown", "none", "null", "undefined", "na", "anonymous",
    "withheld", "private", "patient", "walk", "walkin", "sir", "madam", "maam", "bhaiya",
    "bhai", "didi",
    # Devanagari equivalents
    "हाँ", "हां", "नहीं", "नाही", "नको", "हो", "ठीक", "अच्छा", "नमस्ते", "नमस्कार", "बाय", "अलविदा", "धन्यवाद",
    "कृपया", "माफ", "माफ़", "रुको", "थांबा", "बुक", "रद्द", "कन्फर्म", "अपॉइंटमेंट",
    "डॉक्टर", "वेळ", "तारीख", "आज", "कल", "उद्या", "परसों", "मंडे", "ट्यूसडे", "वेडनेसडे",
    "टोकन", "नंबर", "मोबाइल", "फोन", "नाम", "नाव", "मेरा", "मेरी", "मेरे", "माझं", "माझे", "काय", "कधी", "कुठे", "कोण",
    "किती", "कसे", "आहे", "आहेत", "है", "हैं", "हूँ", "हूं", "से", "इसी", "जी",
    "चाहिए", "पाहिजे", "हवी", "हवे", "सांगा", "बताओ", "बताइए",
}

INVALID_NAME_PHRASES: set[str] = {
    "take a", "take it", "take care", "check it", "book it", "cancel it", "hold on",
    "wait a minute", "wait a second", "ek minute", "ek second", "thank you", "don't know",
    "dont know", "i don't know", "not sure", "no idea", "same number", "this number",
    "that number", "my number", "isi number se", "isi mobile number se", "call back",
    "human desk", "front desk", "chalo bye", "ok bye", "thank you bye", "theek hai",
}

# Trailing grammatical/conversational suffixes only removed at exact whole-token boundaries
NAME_TRAILING_SUFFIXES: set[str] = {
    "hai", "hain", "hoon", "hu", "hun", "ahe", "aahe", "is", "am", "ji",
    "है", "हूँ", "हूं", "हैं", "आहे",
}

# Exclude Devanagari danda (। U+0964) and double-danda (॥ U+0965) from name word characters
_NAME_TOKEN_RE = re.compile(r"^[A-Za-z\u0900-\u0963\u0966-\u097F]+(?:['’-][A-Za-z\u0900-\u0963\u0966-\u097F]+)*$")
_MULTIWORD_ALPHA_OR_DIGIT_TOKEN_RE = re.compile(r"^[A-Za-z0-9\u0900-\u0963\u0966-\u097F]+(?:['’-][A-Za-z0-9\u0900-\u0963\u0966-\u097F]+)*$")


def validate_and_normalize_patient_name(raw: str | None) -> str | None:
    """Validate and normalize a human patient name in English, Hindi, or Marathi.

    Returns the normalized name when valid, or None when rejected.
    """
    if not raw or not isinstance(raw, str):
        return None

    text = raw.strip()
    if not text:
        return None

    # Remove benign leading polite prefixes / trailing punctuation only when an actual name remains
    text = re.sub(r"^(?:mr|mrs|ms|shri|smt)\.?\s+", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"[.,!?;:।॥]+$", "", text).strip()
    text = re.sub(r"\s+", " ", text)

    if not text or len(text) < 2:
        return None
    if re.fullmatch(r"[\d\W_]+", text):
        return None

    words = [w.strip(".,!?;:।॥\"'()[]{}") for w in text.split()]
    words = [w for w in words if w]
    while len(words) > 1 and words[-1].lower() in NAME_TRAILING_SUFFIXES:
        words.pop()
    if not words:
        return None

    lowered = " ".join(words).lower()
    if lowered in INVALID_NAME_PHRASES:
        return None

    if len(words) > 5:
        return None

    valid_words: list[str] = []
    for clean_w in words:
        token_re = _NAME_TOKEN_RE if len(words) == 1 else _MULTIWORD_ALPHA_OR_DIGIT_TOKEN_RE
        if not token_re.match(clean_w):
            return None
        valid_words.append(clean_w)

    # Reject single-word fillers/commands/digits cleanly; for multi-word strings block ASR junk
    # while still permitting synthetic multi-word clinic test identifiers (e.g. "Test Patient 0").
    meaningful = [w for w in valid_words if w.lower() not in NON_NAME_WORDS]
    if len(valid_words) == 1:
        if not meaningful or re.search(r"\d", valid_words[0]) or len(re.sub(r"[^A-Za-z\u0900-\u0963\u0966-\u097F]", "", meaningful[0])) < 2:
            return None
    else:
        alpha_chars = sum(len(re.sub(r"[^A-Za-z\u0900-\u0963\u0966-\u097F]", "", w)) for w in valid_words)
        if alpha_chars < 2:
            return None
        if any(
            w.lower() in {"take", "hold", "wait", "stop", "please", "sorry", "hello", "hey", "ok", "okay", "yes", "no", "mande", "mere"}
            for w in valid_words
        ):
            return None

    normalized = " ".join(valid_words)
    return normalized.title() if normalized.isascii() else normalized


def validate_and_normalize_phone(raw: str | None) -> str | None:
    """Validate and normalize Indian 10-digit or explicit E.164 phone numbers.

    Rejects incomplete digit fragments (< 10 digits for local Indian numbers).
    """
    if not raw or not isinstance(raw, str):
        return None

    cleaned = raw.strip()
    if not cleaned:
        return None

    has_plus = cleaned.startswith("+")
    digits = re.sub(r"[^\d]", "", cleaned)
    if not digits:
        return None

    # Normalize Indian country codes: +91XXXXXXXXXX, 91XXXXXXXXXX, 0XXXXXXXXXX
    if len(digits) == 12 and digits.startswith("91") and INDIAN_MOBILE_REGEX.match(digits[2:]):
        return digits[2:]
    if len(digits) == 11 and digits.startswith("0") and INDIAN_MOBILE_REGEX.match(digits[1:]):
        return digits[1:]
    if len(digits) == 10 and INDIAN_MOBILE_REGEX.match(digits):
        return digits

    if has_plus and not digits.startswith("91") and E164_INTL_REGEX.match(f"+{digits}"):
        return f"+{digits}"

    return None


def mask_phone_number(phone: str | None) -> str:
    """Return privacy-masked representation like ***3210."""
    if not phone:
        return "***"
    digits = re.sub(r"\s+", "", phone)
    return f"***{digits[-4:]}" if len(digits) >= 4 else "***"


def mask_partial_phone_preview(digits: str | None) -> str | None:
    """Return privacy-safe preview for UI/logs (e.g. '******9876' or '**** (4 digits)')."""
    if not digits:
        return None
    clean = re.sub(r"[^\d]", "", digits)
    if not clean:
        return None
    if len(clean) >= 7:
        return f"{'*' * (len(clean) - 4)}{clean[-4:]}"
    return f"{'*' * len(clean)} ({len(clean)} digits)"


def format_phone_digit_groups(phone: str) -> str:
    """Format canonical 10-digit mobile number in readable groups (e.g. '98132 19876')."""
    digits = re.sub(r"[^\d]", "", phone or "")
    if len(digits) == 10:
        return f"{digits[:5]} {digits[5:]}"
    if len(digits) == 12 and digits.startswith("91"):
        return f"+91 {digits[2:7]} {digits[7:]}"
    return phone


_DEVA_DIGITS_MAP = str.maketrans("०१२३४५६७८९", "0123456789")

_SPOKEN_DIGIT_WORDS: dict[str, str] = {
    # English (use "oh" for zero rather than standalone "o" so casual English interjections don't become digits)
    "zero": "0", "oh": "0",
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9",
    # Hindi / Hinglish / Marathi Romanized
    "shunya": "0", "shoonya": "0", "sifar": "0", "siffer": "0",
    "ek": "1", "do": "2", "don": "2", "teen": "3", "tin": "3",
    "chaar": "4", "char": "4", "paanch": "5", "panch": "5", "paach": "5", "pach": "5",
    "chhe": "6", "chhah": "6", "che": "6", "saha": "6",
    "saat": "7", "sat": "7", "aath": "8", "ath": "8", "nau": "9",
    # Devanagari Hindi / Marathi
    "शून्य": "0", "सिफ़र": "0", "एक": "1", "दो": "2", "दोन": "2", "तीन": "3",
    "चार": "4", "पांच": "5", "पाँच": "5", "पाच": "5", "छह": "6", "छः": "6", "सहा": "6",
    "सात": "7", "आठ": "8", "नौ": "9", "नऊ": "9",
}

_PHONE_FILLER_TOKENS = {
    "my", "mobile", "phone", "number", "is", "are", "and", "then", "plus", "dash",
    "mera", "meri", "hai", "hain", "ahe", "aahe", "haan", "ha", "ho", "ji", "ok", "okay",
    "theek", "aur", "phir", "fir", "aage", "baki", "baaki", "digits", "digit", "ank",
    "मेरा", "मोबाइल", "फोन", "नंबर", "है", "हैं", "और", "फिर", "आगे", "अंक", "आहे",
    "माझा", "मोबाईल", "से", "par", "pe", "ko", "ki", "ka", "for", "please",
}

_PHONE_RESTART_PHRASES = (
    "galat ho gaya", "galat hai", "pehle wale digits hatao", "pehle wale hatao",
    "number dobara suno", "dobara suno", "start again", "reset number", "clear number",
    "clear digits", "phir se", "again from start", "new number", "wrong number",
    "गलत हो गया", "पहले वाले हटाओ", "नंबर दोबारा सुनो", "फिर से", "दोबारा शुरू", "पुन्हा सुरू",
)

_PHONE_BACKSPACE_PHRASES = (
    "last digit hatao", "aakhri digit hatao", "akhri digit hatao", "remove last",
    "delete last", "backspace", "ek digit hatao", "आखिरी अंक हटाओ", "शेवटचा अंक काढा",
)


def _token_to_digit(tok: str) -> str | None:
    norm = tok.translate(_DEVA_DIGITS_MAP).lower().strip(".,!?;:।॥\"'()")
    if not norm:
        return None
    if re.fullmatch(r"\d", norm):
        return norm
    return _SPOKEN_DIGIT_WORDS.get(norm)


def parse_phone_capture_input(text: str) -> dict[str, object]:
    """Parse multi-part numeric/Devanagari/Hindi/English spoken digits and phone correction commands.

    Should ONLY be invoked when conversation state is actively collecting or confirming a phone number.
    """
    raw = (text or "").strip()
    norm = raw.translate(_DEVA_DIGITS_MAP)
    lowered = norm.lower()

    # 1. Explicit restart / clear commands
    if any(p in lowered for p in _PHONE_RESTART_PHRASES):
        return {
            "action": "restart",
            "digits": "",
            "replacement_digit": None,
            "uncertain": False,
            "has_plus_91": False,
        }

    # 2. Explicit last-digit replacement ("Last digit 5 nahi 6 hai", "5 nahi 6", "last digit is 6")
    word_or_digit = r"[0-9a-z\u0900-\u0963\u0966-\u097f]+"
    rep_match = re.search(
        rf"(?:last|aakhri|akhri|final|पिछला|आखिरी|शेवटचा)\s*(?:digit|ank|number|अंक)?\s*({word_or_digit})?\s*(?:nahi|nhi|na|not|instead of|नहीं|नाही)\s*({word_or_digit})",
        lowered,
    ) or re.search(
        rf"\b({word_or_digit})\s+(?:nahi|nhi|not|नहीं|नाही)\s+({word_or_digit})(?:\s+(?:hai|karo|hona|chahiye|है|करा))?",
        lowered,
    )
    if rep_match:
        new_d = _token_to_digit(rep_match.group(2))
        old_d = _token_to_digit(rep_match.group(1) or "")
        if new_d:
            return {
                "action": "replace_last",
                "digits": new_d,
                "old_digit": old_d,
                "replacement_digit": new_d,
                "uncertain": False,
                "has_plus_91": False,
            }

    # Explicit "last digit should be 6" / "last digit 6 hai"
    rep_direct = re.search(
        rf"(?:last|aakhri|akhri|आखिरी|शेवटचा)\s*(?:digit|ank|अंक)\s*(?:should be|is|ko|fix|करो|है)?\s*({word_or_digit})\b",
        lowered,
    )
    if rep_direct and not any(p in lowered for p in ("hatao", "remove", "delete", "हटाओ")):
        new_d = _token_to_digit(rep_direct.group(1))
        if new_d:
            return {
                "action": "replace_last",
                "digits": new_d,
                "old_digit": None,
                "replacement_digit": new_d,
                "uncertain": False,
                "has_plus_91": False,
            }

    # 3. Backspace command
    if any(p in lowered for p in _PHONE_BACKSPACE_PHRASES):
        return {
            "action": "backspace",
            "digits": "",
            "replacement_digit": None,
            "uncertain": False,
            "has_plus_91": False,
        }

    # 4. Uncertain / conflicting digit clarification ("5 ya 6", "5 or 6", "shayed 5", "maybe 6")
    if re.search(
        rf"\b({word_or_digit})\s+(?:ya|or|या|किंवा)\s+({word_or_digit})\b",
        lowered,
    ) or any(u in lowered for u in ("shayed", "shayad", "maybe", "not sure", "confused", "पता नहीं", "माहित नाही")):
        cand_a = None
        cand_b = None
        m_or = re.search(rf"\b({word_or_digit})\s+(?:ya|or|या|किंवा)\s+({word_or_digit})\b", lowered)
        if m_or:
            cand_a = _token_to_digit(m_or.group(1))
            cand_b = _token_to_digit(m_or.group(2))
        if (cand_a and cand_b) or any(ch.isdigit() for ch in norm) or any(_token_to_digit(t) for t in lowered.split()):
            return {
                "action": "uncertain",
                "digits": "",
                "options": [d for d in (cand_a, cand_b) if d],
                "replacement_digit": None,
                "uncertain": True,
                "has_plus_91": False,
            }

    # 5. Extract digits strictly from numeric runs + spoken digit words (never invent from unrelated chatter)
    has_plus_91 = bool(re.match(r"^\s*\+?\s*91(?:\s|$|-|[6-9])", norm))
    tokens = re.findall(r"[0-9]+|[A-Za-z\u0900-\u0963\u0966-\u097f]+", norm)
    extracted_parts: list[str] = []
    non_digit_non_filler = 0
    for tok in tokens:
        if tok.isdigit():
            extracted_parts.append(tok)
        else:
            spoken_d = _SPOKEN_DIGIT_WORDS.get(tok.lower())
            if spoken_d is not None:
                extracted_parts.append(spoken_d)
            elif tok.lower() not in _PHONE_FILLER_TOKENS:
                non_digit_non_filler += 1

    digits = "".join(extracted_parts)

    # Guard against background chatter accidentally slipping English auxiliary words like "do" / "oh" into digits
    english_chatter = {"what", "how", "why", "where", "who", "you", "can", "will", "should", "would", "could", "i", "we", "they"}
    if not digits:
        return {
            "action": "unrelated",
            "digits": "",
            "replacement_digit": None,
            "uncertain": False,
            "has_plus_91": False,
            "replace_buffer": False,
        }
    tok_lower_set = {t.lower() for t in tokens}
    if not re.search(r"\d", norm) and (tok_lower_set & english_chatter) and non_digit_non_filler >= 2 and len(digits) <= 2:
        return {
            "action": "unrelated",
            "digits": "",
            "replacement_digit": None,
            "uncertain": False,
            "has_plus_91": False,
            "replace_buffer": False,
        }
    if non_digit_non_filler >= 4 and len(digits) <= 2 and not re.search(r"\d", norm):
        return {
            "action": "unrelated",
            "digits": "",
            "replacement_digit": None,
            "uncertain": False,
            "has_plus_91": False,
            "replace_buffer": False,
        }

    replace_markers = ("nahi", "nhi", "wrong", "galat", "actually", "change", "replace", "badal", "नहीं", "नाही", "गलत")
    replace_buffer = bool(
        (tok_lower_set & set(replace_markers))
        or re.search(r"\b(?:mera|my)\s+(?:number|mobile|phone)\b", lowered)
    )

    return {
        "action": "append",
        "digits": digits,
        "replacement_digit": None,
        "uncertain": False,
        "has_plus_91": has_plus_91,
        "replace_buffer": replace_buffer,
    }
