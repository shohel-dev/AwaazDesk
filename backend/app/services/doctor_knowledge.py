"""Medical specialization mappings, simple explanations, and unmatched-doctor helpers.

Strictly grounded in actual clinic database doctor records — never fabricates doctors
or specializations.
"""

from __future__ import annotations

import re
from typing import Any

# Canonical specialty key -> patient query synonyms / everyday phrases across EN/Hinglish/HI/MR.
SPECIALTY_QUERY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "ophthalmology": (
        "ophthalmologist",
        "ophthalmology",
        "eye doctor",
        "eye specialist",
        "aankh",
        "aankhon",
        "ankh",
        "ankhon",
        "netra",
        "chashma",
        "vision",
        "आंख",
        "आँख",
        "आंखों",
        "आँखों",
        "नेत्र",
        "डोळे",
        "डोळ्यांचे",
        "डोळ्यांचा",
    ),
    "gynecology": (
        "gynecologist",
        "gynaecologist",
        "gynecology",
        "gynaecology",
        "obstetrician",
        "gyno",
        "gynae",
        "mahila doctor",
        "ladies doctor",
        "lady doctor",
        "women doctor",
        "womens health",
        "women's health",
        "pregnancy",
        "stri rog",
        "गायनेक",
        "गायनेकोलॉजिस्ट",
        "महिला डॉक्टर",
        "स्त्री रोग",
        "स्त्रीरोग",
        "प्रसूती",
    ),
    "cardiology": (
        "cardiologist",
        "cardiology",
        "heart doctor",
        "heart specialist",
        "dil ka doctor",
        "hriday",
        "हार्ट",
        "दिल का डॉक्टर",
        "हृदय",
    ),
    "dermatology": (
        "dermatologist",
        "dermatology",
        "skin doctor",
        "skin specialist",
        "chamdi",
        "twacha",
        "स्किन",
        "त्वचा",
        "चमड़ी",
    ),
    "pediatrics": (
        "pediatrician",
        "paediatrician",
        "pediatrics",
        "paediatrics",
        "pediatric",
        "child specialist",
        "child doctor",
        "kids doctor",
        "baby doctor",
        "bachon",
        "bacchon",
        "shishu",
        "mulancha",
        "बालरोग",
        "लहान मुले",
        "बच्चों",
        "शिशु",
    ),
    "orthopedics": (
        "orthopedic",
        "orthopaedic",
        "orthopedics",
        "orthopaedics",
        "bone doctor",
        "bone specialist",
        "haddi",
        "haddiyon",
        "joint doctor",
        "हड्डी",
        "अस्थी",
        "हाडे",
        "हाडांचे",
    ),
    "dentistry": (
        "dentist",
        "dental",
        "dental specialist",
        "tooth doctor",
        "teeth doctor",
        "dant",
        "daant",
        "दांत",
        "दंत",
        "दातांचे",
    ),
    "neurology": (
        "neurologist",
        "neurology",
        "brain doctor",
        "nerve doctor",
        "brain and nerve",
        "dimag",
        "naso",
        "मस्तिष्क",
        "मेंदू",
        "दिमाग",
        "नस",
    ),
    "diabetology": (
        "diabetologist",
        "diabetology",
        "diabetes specialist",
        "diabetes doctor",
        "sugar doctor",
        "sugar specialist",
        "madhumeh",
        "diabetes",
        "शुगर",
        "मधुमेह",
        "डायबिटीज",
    ),
    "general_medicine": (
        "general physician",
        "general medicine",
        "family doctor",
        "family physician",
        "general doctor",
        "physician",
        "gp",
        "fever doctor",
        "normal doctor",
        "सामान्य",
        "जनरल",
    ),
    "ent": (
        "ent",
        "ent specialist",
        "ear nose throat",
        "kaan naak gala",
        "कान नाक गला",
    ),
}

# Canonical specialty key -> substrings checked against Doctor.specialty from the database.
SPECIALTY_DB_KEYWORDS: dict[str, tuple[str, ...]] = {
    "ophthalmology": ("ophthalm", "eye", "netra"),
    "gynecology": ("gynec", "gynaec", "obstet", "women"),
    "cardiology": ("cardio", "heart"),
    "dermatology": ("dermat", "skin"),
    "pediatrics": ("pediat", "paediat", "child"),
    "orthopedics": ("orthop", "bone"),
    "dentistry": ("dent",),
    "neurology": ("neuro",),
    "diabetology": ("diabet", "sugar"),
    "general_medicine": ("general", "physician", "medicine", "family"),
    "ent": ("ent", "ear nose throat", "otolaryng"),
}

SPECIALTY_LABELS: dict[str, dict[str, str]] = {
    "ophthalmology": {
        "English": "Ophthalmology (eye care)",
        "Hinglish": "Ophthalmology (eye specialist)",
        "Hindi": "नेत्र रोग (आँखों के विशेषज्ञ)",
        "Marathi": "नेत्ररोग (डोळ्यांचे तज्ज्ञ)",
    },
    "gynecology": {
        "English": "Gynecology",
        "Hinglish": "Gynecology",
        "Hindi": "स्त्री रोग (गायनेकोलॉजी)",
        "Marathi": "स्त्रीरोग (गायनेकोलॉजी)",
    },
    "cardiology": {
        "English": "Cardiology (heart care)",
        "Hinglish": "Cardiology (heart specialist)",
        "Hindi": "हृदय रोग (कार्डियोलॉजी)",
        "Marathi": "हृदयरोग (कार्डिओलॉजी)",
    },
    "dermatology": {
        "English": "Dermatology (skin care)",
        "Hinglish": "Dermatology (skin specialist)",
        "Hindi": "त्वचा रोग (डर्मेटोलॉजी)",
        "Marathi": "त्वचारोग (डर्मॅटोलॉजी)",
    },
    "pediatrics": {
        "English": "Pediatrics (child care)",
        "Hinglish": "Pediatrician (child specialist)",
        "Hindi": "बाल रोग (बच्चों के डॉक्टर)",
        "Marathi": "बालरोग (लहान मुलांचे तज्ज्ञ)",
    },
    "orthopedics": {
        "English": "Orthopedics (bone & joint care)",
        "Hinglish": "Orthopedic (bone specialist)",
        "Hindi": "हड्डी रोग (ऑर्थोपेडिक्स)",
        "Marathi": "अस्थिरोग (हाडांचे तज्ज्ञ)",
    },
    "dentistry": {
        "English": "Dentistry (dental care)",
        "Hinglish": "Dental specialist",
        "Hindi": "दंत चिकित्सा (डेंटिस्ट)",
        "Marathi": "दंतरोग (दात तज्ज्ञ)",
    },
    "neurology": {
        "English": "Neurology (brain & nerve care)",
        "Hinglish": "Neurology (brain & nerve specialist)",
        "Hindi": "न्यूरोलॉजी (दिमाग और नसों के विशेषज्ञ)",
        "Marathi": "न्यूरोलॉजी (मेंदू आणि नसांचे तज्ज्ञ)",
    },
    "diabetology": {
        "English": "Diabetology",
        "Hinglish": "Diabetologist",
        "Hindi": "मधुमेह रोग (डायबिटोलॉजी)",
        "Marathi": "मधुमेह (डायबेटोलॉजी)",
    },
    "general_medicine": {
        "English": "General Medicine",
        "Hinglish": "General Physician",
        "Hindi": "सामान्य चिकित्सा (जनरल फिजिशियन)",
        "Marathi": "सामान्य वैद्यकीय (जनरल फिजिशियन)",
    },
    "ent": {
        "English": "ENT (ear, nose & throat)",
        "Hinglish": "ENT specialist",
        "Hindi": "ईएनटी (कान, नाक, गला विशेषज्ञ)",
        "Marathi": "ईएनटी (कान, नाक, घसा तज्ज्ञ)",
    },
}

_SIMPLE_EXPLANATIONS: dict[str, dict[str, str]] = {
    "ophthalmology": {
        "English": "They look after eye and vision-related problems.",
        "Hinglish": "Woh aankhon se related problems dekhte hain.",
        "Hindi": "वे आँखों से जुड़ी समस्याएं देखते हैं।",
        "Marathi": "ते डोळ्यांशी संबंधित समस्या पाहतात.",
    },
    "gynecology": {
        "English": "They look after women's reproductive health.",
        "Hinglish": "Woh mahilaon ki reproductive health se related problems dekhte hain.",
        "Hindi": "वे महिलाओं के प्रजनन स्वास्थ्य से जुड़ी समस्याएं देखती हैं।",
        "Marathi": "त्या महिलांच्या प्रजनन आरोग्याशी संबंधित समस्या पाहतात.",
    },
    "cardiology": {
        "English": "They take care of heart and cardiovascular health.",
        "Hinglish": "Woh dil aur heart se related problems dekhte hain.",
        "Hindi": "वे हृदय से जुड़ी समस्याएं देखते हैं।",
        "Marathi": "ते हृदयाशी संबंधित समस्या पाहतात.",
    },
    "dermatology": {
        "English": "They treat skin, hair, and nail conditions.",
        "Hinglish": "Woh skin aur twacha se related problems dekhte hain.",
        "Hindi": "वे त्वचा और बालों से जुड़ी समस्याएं देखते हैं।",
        "Marathi": "ते त्वचा आणि केसांशी संबंधित समस्या पाहतात.",
    },
    "pediatrics": {
        "English": "They look after children's health, growth, and routine checkups.",
        "Hinglish": "Woh bachon ki health aur routine checkups dekhte hain.",
        "Hindi": "वे बच्चों के स्वास्थ्य और नियमित जांच देखते हैं।",
        "Marathi": "ते लहान मुलांच्या आरोग्याची आणि तपासणीची काळजी घेतात.",
    },
    "orthopedics": {
        "English": "They take care of bone, joint, and muscle problems.",
        "Hinglish": "Woh haddiyon aur jodon se related problems dekhte hain.",
        "Hindi": "वे हड्डियों और जोड़ों से जुड़ी समस्याएं देखते हैं।",
        "Marathi": "ते हाडे आणि सांध्यांच्या समस्या पाहतात.",
    },
    "dentistry": {
        "English": "They take care of teeth and oral health.",
        "Hinglish": "Woh daanton aur oral health se related problems dekhte hain.",
        "Hindi": "वे दांतों और मुंह के स्वास्थ्य से जुड़ी समस्याएं देखते हैं।",
        "Marathi": "ते दात आणि तोंडाच्या आरोग्याशी संबंधित समस्या पाहतात.",
    },
    "neurology": {
        "English": "They handle brain, spine, and nerve-related issues.",
        "Hinglish": "Woh dimag aur naso se related problems dekhte hain.",
        "Hindi": "वे दिमाग और नसों से जुड़ी समस्याएं देखते हैं।",
        "Marathi": "ते मेंदू आणि नसांशी संबंधित समस्या पाहतात.",
    },
    "diabetology": {
        "English": "They manage diabetes (blood sugar) and routine family healthcare.",
        "Hinglish": "Woh diabetes aur general family care dekhte hain.",
        "Hindi": "वे शुगर (डायबिटीज) और पारिवारिक स्वास्थ्य देखभाल देखती हैं।",
        "Marathi": "त्या मधुमेह नियंत्रण आणि कौटुंबिक आरोग्य सेवा पाहतात.",
    },
    "general_medicine": {
        "English": "They handle everyday illnesses like fever, cold, and general health checkups.",
        "Hinglish": "Woh bukhar, sardi-khansi aur general health checkups dekhte hain.",
        "Hindi": "वे सामान्य बुखार, सर्दी-खांसी और प्राथमिक स्वास्थ्य जांच देखते हैं।",
        "Marathi": "त्या ताप, सर्दी-खोकला आणि नियमित आरोग्य तपासणी करतात.",
    },
    "ent": {
        "English": "They handle ear, nose, and throat problems.",
        "Hinglish": "Woh kaan, naak aur gale se related problems dekhte hain.",
        "Hindi": "वे कान, नाक और गले से जुड़ी समस्याएं देखते हैं।",
        "Marathi": "ते कान, नाक आणि घशाच्या समस्या पाहतात.",
    },
}

_NON_DOCTOR_SURNAMES = {
    "chahiye",
    "available",
    "hai",
    "hain",
    "ki",
    "ka",
    "ke",
    "ko",
    "kya",
    "kis",
    "kaun",
    "kaunsa",
    "kaunsi",
    "milega",
    "milenge",
    "se",
    "par",
    "pe",
    "mein",
    "me",
    "timings",
    "timing",
    "specialist",
    "specialization",
    "specialize",
    "specializes",
    "eye",
    "gyno",
    "gynae",
    "gynecologist",
    "heart",
    "skin",
    "child",
    "bone",
    "dental",
    "brain",
    "nerve",
    "general",
    "physician",
    "for",
    "with",
    "and",
    "please",
    "aaj",
    "kal",
    "today",
    "tomorrow",
    "there",
    "here",
    "work",
    "working",
    "sit",
    "sitting",
    "come",
    "coming",
    "still",
    "currently",
    "now",
    "has",
    "have",
    "had",
    "does",
    "did",
    "about",
    "from",
    "who",
    "what",
    "which",
    "when",
    "where",
    "se",
    "ki",
    "ka",
    "ke",
    "ko",
    "doctor",
    "से",
    "की",
    "का",
    "के",
    "को",
    "में",
    "पर",
    "ने",
    "है",
    "हैं",
    "हो",
    "था",
    "थी",
    "थे",
    "चाहिए",
    "पाहिजे",
    "आहे",
    "आहेत",
    "नाही",
    "नाहीत",
    "बात",
    "करनी",
    "करना",
    "मिलना",
    "अवेलेबल",
    "उपलब्ध",
    "कौन",
    "क्या",
    "किस",
    "कैसे",
    "कब",
    "कितने",
    "रात",
    "सुबह",
    "शाम",
    "दोपहर",
    "आज",
    "कल",
    "अभी",
    "नंबर",
    "बजे",
    "स्लॉट",
    "स्पेशलिस्ट",
    "डॉक्टर",
    "dr",
    "doctor?",
    "available?",
    "hai?",
    "hain?",
}


def _phrase_in_text(phrase: str, lowered: str) -> bool:
    if phrase.isascii():
        return bool(re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", lowered))
    return phrase in lowered


def classify_specialty_string(raw_specialty: str | None) -> str | None:
    """Map an arbitrary clinic DB specialty string to a canonical specialty key if recognized."""
    lowered = (raw_specialty or "").strip().lower()
    if not lowered:
        return None
    for spec_key, keywords in SPECIALTY_DB_KEYWORDS.items():
        if any(kw in lowered for kw in keywords):
            return spec_key
    return None


def detect_requested_specialty(text: str) -> tuple[str | None, str | None]:
    """Extract canonical specialty key + display label from a patient query across 4 languages."""
    lowered = (text or "").strip().lower()
    if not lowered:
        return None, None
    for spec_key, synonyms in SPECIALTY_QUERY_SYNONYMS.items():
        for syn in synonyms:
            if _phrase_in_text(syn, lowered):
                return spec_key, SPECIALTY_LABELS[spec_key]["English"]
    return None, None


def match_doctors_by_specialty(
    specialty_key: str, doctors: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Return ONLY actual database doctors whose specialty matches the requested specialty key."""
    keywords = SPECIALTY_DB_KEYWORDS.get(specialty_key, ())
    if not keywords:
        return []
    matches: list[dict[str, Any]] = []
    for doc in doctors:
        spec = str(doc.get("specialty") or "").strip().lower()
        if spec and any(kw in spec for kw in keywords):
            matches.append(doc)
    return matches


def is_specialization_question(text: str) -> bool:
    """Return True when the utterance asks about a doctor's specialty or area of practice."""
    lowered = (text or "").strip().lower()
    return any(
        _phrase_in_text(p, lowered) if p.isascii() and " " not in p else p in lowered
        for p in (
            "specialization",
            "specialisation",
            "specialize",
            "specializes",
            "specialist",
            "specialty",
            "speciality",
            "kis cheez",
            "kis bimari",
            "kya dekhte",
            "kya ilaaj",
            "what do they treat",
            "what does",
            "what kind of doctor",
            "which specialist",
            "kaunse specialist",
            "kaunsa specialist",
            "विशेषज्ञ",
            "स्पेशलिस्ट",
            "स्पेशलायझेशन",
            "स्पेशलाइजेशन",
            "किस चीज़",
            "किस चीज",
            "कशाचे तज्ज्ञ",
            "कोणत्या रोगाचे",
            "काय पाहतात",
        )
    )


def has_doctor_pronoun_reference(text: str) -> bool:
    """Return True when the patient refers to a previously discussed doctor via pronoun."""
    lowered = (text or "").strip().lower()
    return any(
        _phrase_in_text(p, lowered)
        for p in (
            "unki",
            "unka",
            "unke",
            "woh",
            "wo",
            "yeh",
            "ye",
            "his",
            "her",
            "their",
            "they",
            "he",
            "she",
            "this doctor",
            "that doctor",
            "is doctor",
            "tyanchi",
            "tyancha",
            "tyanche",
            "त्यांची",
            "त्यांचे",
            "ते",
            "त्या",
            "उनकी",
            "उनका",
            "उनके",
            "वह",
            "वे",
        )
    )


def extract_explicit_unmatched_doctor_name(text: str) -> str | None:
    """Extract an explicitly named doctor (e.g. 'Dr. Verma') when no DB doctor matched."""
    raw = (text or "").strip()
    if not raw:
        return None
    patterns = (
        r"\b(?:dr\.?|doctor)\s+([A-Za-z]{3,20})(?:\s+([A-Za-z]{3,20}))?",
        r"(?:डॉ\.?|डॉक्टर)\s+([\u0900-\u097f]{2,20})(?:\s+([\u0900-\u097f]{2,20}))?",
    )
    for pat in patterns:
        m = re.search(pat, raw, flags=re.IGNORECASE)
        if not m:
            continue
        p1 = m.group(1).strip(".,?!।")
        if p1.lower() in _NON_DOCTOR_SURNAMES:
            continue
        p2 = m.group(2).strip(".,?!।") if m.group(2) else None
        if p2 and p2.lower() not in _NON_DOCTOR_SURNAMES:
            return f"Dr. {p1} {p2}" if p1.isascii() else f"Dr. {p1} {p2}"
        return f"Dr. {p1}"
    return None


def _pick(lang: str, mapping: dict[str, str]) -> str:
    return mapping.get(lang, mapping["English"])


def build_specialization_missing_reply(lang: str) -> str:
    """Return exact honest fallback when a clinic doctor's specialization field is empty/unavailable."""
    return _pick(
        lang,
        {
            "English": "I don't have specialization information for this doctor right now.",
            "Hinglish": "Is doctor ki specialization ki information abhi mere paas available nahi hai.",
            "Hindi": "इस डॉक्टर की स्पेशलाइजेशन की जानकारी अभी मेरे पास उपलब्ध नहीं है।",
            "Marathi": "या डॉक्टरांच्या स्पेशलायझेशनची माहिती सध्या माझ्याकडे उपलब्ध नाही.",
        },
    )


def build_doctor_specialization_reply(doctor: dict[str, Any], lang: str) -> str:
    """Describe a verified clinic doctor's actual database specialization in simple language."""
    doc_name = str(doctor.get("name") or "").strip()
    raw_spec = str(doctor.get("specialty") or "").strip()
    if not raw_spec:
        return build_specialization_missing_reply(lang)

    spec_key = classify_specialty_string(raw_spec)
    simple_desc = (
        _pick(lang, _SIMPLE_EXPLANATIONS[spec_key])
        if spec_key and spec_key in _SIMPLE_EXPLANATIONS
        else ""
    )

    if spec_key == "ophthalmology":
        headline = _pick(
            lang,
            {
                "English": f"{doc_name} is an eye specialist ({raw_spec}).",
                "Hinglish": f"{doc_name} eye specialist hain ({raw_spec}).",
                "Hindi": f"{doc_name} नेत्र विशेषज्ञ ({raw_spec}) हैं।",
                "Marathi": f"{doc_name} नेत्रतज्ज्ञ ({raw_spec}) आहेत.",
            },
        )
    else:
        headline = _pick(
            lang,
            {
                "English": f"{doc_name} specializes in {raw_spec}.",
                "Hinglish": f"{doc_name} {raw_spec} specialist hain.",
                "Hindi": f"{doc_name} {raw_spec} विशेषज्ञ हैं।",
                "Marathi": f"{doc_name} {raw_spec} तज्ज्ञ आहेत.",
            },
        )

    return f"{headline} {simple_desc}".strip() if simple_desc else headline


def build_specialty_match_reply(
    specialty_key: str,
    matched_docs: list[dict[str, Any]],
    all_docs: list[dict[str, Any]],
    lang: str,
) -> str:
    """Reply to a specialty search using strictly real database doctor records."""
    if len(matched_docs) == 1:
        doc = matched_docs[0]
        doc_name = str(doc.get("name") or "")
        raw_spec = str(doc.get("specialty") or "").strip()
        if not raw_spec:
            return build_specialization_missing_reply(lang)
        return _pick(
            lang,
            {
                "English": f"Yes, we have {doc_name} at our clinic. They are a {raw_spec} specialist.",
                "Hinglish": f"Ji haan, hamare clinic mein {doc_name} hain. Woh {raw_spec} specialist hain.",
                "Hindi": f"जी हाँ, हमारे क्लिनिक में {doc_name} हैं। वे {raw_spec} विशेषज्ञ हैं।",
                "Marathi": f"हो, आमच्या क्लिनिकमध्ये {doc_name} आहेत. ते {raw_spec} तज्ज्ञ आहेत.",
            },
        )

    if len(matched_docs) > 1:
        options = ", ".join(
            f"{d['name']} ({d['specialty']})" if d.get("specialty") else str(d["name"])
            for d in matched_docs
        )
        return _pick(
            lang,
            {
                "English": f"Yes, we have multiple matching specialists at our clinic: {options}. Would you like details or slots for any of them?",
                "Hinglish": f"Ji haan, hamare clinic mein yeh specialists available hain: {options}. Aapko kis doctor ki jaankari ya slot chahiye?",
                "Hindi": f"जी हाँ, हमारे क्लिनिक में ये विशेषज्ञ उपलब्ध हैं: {options}। आपको किस डॉक्टर की जानकारी या स्लॉट चाहिए?",
                "Marathi": f"हो, आमच्या क्लिनिकमध्ये हे तज्ज्ञ उपलब्ध आहेत: {options}. तुम्हाला कोणत्या डॉक्टरांची माहिती किंवा स्लॉट हवा?",
            },
        )

    requested_label = SPECIALTY_LABELS.get(specialty_key, {}).get(
        lang,
        SPECIALTY_LABELS.get(specialty_key, {}).get("English", specialty_key.replace("_", " ").title()),
    )
    active_list = ", ".join(
        f"{d['name']} ({d['specialty']})" if d.get("specialty") else str(d["name"])
        for d in all_docs
    )
    return _pick(
        lang,
        {
            "English": f"Currently we do not have a {requested_label} specialist in our clinic records. Our available doctors are: {active_list}.",
            "Hinglish": f"Abhi hamare clinic records mein {requested_label} specialist available nahi hain. Hamare available doctors hain: {active_list}.",
            "Hindi": f"अभी हमारे क्लिनिक रिकॉर्ड में {requested_label} विशेषज्ञ उपलब्ध नहीं हैं। हमारे उपलब्ध डॉक्टर हैं: {active_list}।",
            "Marathi": f"सध्या आमच्या क्लिनिकच्या नोंदीनुसार {requested_label} तज्ज्ञ उपलब्ध नाहीत. आमचे उपलब्ध डॉक्टर आहेत: {active_list}.",
        },
    )
