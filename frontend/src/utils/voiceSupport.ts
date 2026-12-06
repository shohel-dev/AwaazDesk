import type {
  HinglishSttLocale,
  LanguageOptionId,
  ResponseLanguage,
} from "../types/voice.ts";

export interface SpeechVoiceLike {
  name: string;
  lang: string;
  localService?: boolean;
  default?: boolean;
}

export interface TtsVoiceSelection {
  status: "matched" | "fallback" | "unavailable";
  voice: SpeechVoiceLike | null;
  targetLang: "mr-IN" | "hi-IN" | "en-IN";
  reason: string;
  installInstructions?: string;
  installedVoiceCount: number;
  installedLangsSummary: string;
}

export function resolveRecognitionLocale(
  option: LanguageOptionId,
  hinglishLocale: HinglishSttLocale = "hi-IN"
): {
  sttLang: "hi-IN" | "mr-IN" | "en-IN";
  note: string;
  supportsMixedNatively: boolean;
} {
  if (option === "hinglish") {
    if (hinglishLocale === "en-IN") {
      return {
        sttLang: "en-IN",
        supportsMixedNatively: false,
        note: "Browser Web Speech API has no native Hinglish locale. Using en-IN (best for English-heavy Hinglish; Hindi words may require hi-IN or typed edit).",
      };
    }
    return {
      sttLang: "hi-IN",
      supportsMixedNatively: false,
      note: "Browser Web Speech API has no native Hinglish locale. Using hi-IN (recognizes Hindi phrases + common clinic English words) with mixed-phrase normalization.",
    };
  }
  return {
    sttLang: option,
    supportsMixedNatively: false,
    note: `Listening with browser locale ${option} (uses browser/network speech service).`,
  };
}

export function normalizeRecognizedSpeech(
  rawText: string,
  languageOption: LanguageOptionId
): string {
  let cleaned = rawText.replace(/\s+/g, " ").trim();
  if (!cleaned) return "";
  if (languageOption === "hinglish" || languageOption === "en-IN") {
    const rules: Array<[RegExp, string]> = [
      [/\b(mujay|muje|mujhse)\b/gi, "mujhe"],
      [/\b(layni|leny)\b/gi, "leni"],
      [/\b(chahie|chahiye|chahiyein)\b/gi, "chahiye"],
      [/\baap\s+point\s+ment\b/gi, "appointment"],
      [/\bapointment\b/gi, "appointment"],
      [/\b(aavaz|awaz|aawaz)\b/gi, "awaaz"],
      [/\baa\s+rhi\b/gi, "aa rahi"],
      [/\ba\s+rahi\b/gi, "aa rahi"],
      [/\b(aa\s+rahi)\s+h\b/gi, "$1 hai"],
      [/\bkarni\s+h\b/gi, "karni hai"],
      [/\bkl\b/gi, "kal"],
      [/\b(tmrw|tomrw)\b/gi, "tomorrow"],
      [/\b(pls|plz)\b/gi, "please"],
      [/\b(1[0-2]|0?[1-9])\s*bj\b/gi, "$1 baje"],
    ];
    for (const [pattern, replacement] of rules) {
      cleaned = cleaned.replace(pattern, replacement);
    }
  }
  return cleaned.trim();
}

export function detectLikelyLanguageFromText(
  text: string,
  preferred: LanguageOptionId
): ResponseLanguage {
  const hasDevanagari = /[\u0900-\u097f]/.test(text);
  const lowered = text.toLowerCase();
  if (hasDevanagari) {
    if (
      text.includes("ळ") ||
      /(मला|आहे|आहेत|नाही|तुम्हाला|डॉक्टरांची|वेळ|पाहिजे|तुला|काय|माझी|माझा|हवी|हवे|वाजता|बुधवारी)/.test(
        text
      )
    ) {
      return "Marathi";
    }
    return preferred === "mr-IN" ? "Marathi" : preferred === "hinglish" ? "Hinglish" : "Hindi";
  }
  if (
    /\b(mala|majhi|maazhi|pahije|havi|aahe|kothe|kuthe|udya|sakali|tula|yetoy|kasa|ahes|vajta)\b/.test(
      lowered
    )
  ) {
    return "Marathi";
  }
  if (
    /\b(kya|meri|mera|awaaz|aa|rahi|hai|mujhe|chahiye|kaise|ho|kal|baje|bhai|naam|haan|nahi|karo|karni|batao)\b/.test(
      lowered
    )
  ) {
    return "Hinglish";
  }
  if (
    /\b(can|you|tell|what|when|where|which|please|today|tomorrow|available|slots|appointment|booking|reference)\b/.test(
      lowered
    )
  ) {
    return "English";
  }
  if (preferred === "mr-IN") return "Marathi";
  if (preferred === "hi-IN") return "Hindi";
  if (preferred === "hinglish") return "Hinglish";
  return "English";
}

const HOUR_WORDS: Record<number, string> = {
  1: "one",
  2: "two",
  3: "three",
  4: "four",
  5: "five",
  6: "six",
  7: "seven",
  8: "eight",
  9: "nine",
  10: "ten",
  11: "eleven",
  12: "twelve",
};

function formatMinuteWords(min: number): string {
  if (min === 0) return "";
  if (min < 10) return `oh ${HOUR_WORDS[min] ?? String(min)}`;
  const teens: Record<number, string> = {
    10: "ten",
    11: "eleven",
    12: "twelve",
    13: "thirteen",
    14: "fourteen",
    15: "fifteen",
    16: "sixteen",
    17: "seventeen",
    18: "eighteen",
    19: "nineteen",
  };
  if (min < 20) return teens[min];
  const tensMap: Record<number, string> = {
    2: "twenty",
    3: "thirty",
    4: "forty",
    5: "fifty",
  };
  const tens = tensMap[Math.floor(min / 10)] ?? "";
  const ones = min % 10 === 0 ? "" : ` ${HOUR_WORDS[min % 10] ?? String(min % 10)}`;
  return `${tens}${ones}`.trim();
}

const MR_WEEKDAYS: Record<string, string> = {
  monday: "सोमवार",
  tuesday: "मंगळवार",
  wednesday: "बुधवार",
  thursday: "गुरुवार",
  friday: "शुक्रवार",
  saturday: "शनिवार",
  sunday: "रविवार",
};

const MR_MONTHS: Record<string, string> = {
  january: "जानेवारी",
  february: "फेब्रुवारी",
  march: "मार्च",
  april: "एप्रिल",
  may: "मे",
  june: "जून",
  july: "जुलै",
  august: "ऑगस्ट",
  september: "सप्टेंबर",
  october: "ऑक्टोबर",
  november: "नोव्हेंबर",
  december: "डिसेंबर",
};

const HI_WEEKDAYS: Record<string, string> = {
  monday: "सोमवार",
  tuesday: "मंगलवार",
  wednesday: "बुधवार",
  thursday: "गुरुवार",
  friday: "शुक्रवार",
  saturday: "शनिवार",
  sunday: "रविवार",
};

const HI_MONTHS: Record<string, string> = {
  january: "जनवरी",
  february: "फ़रवरी",
  march: "मार्च",
  april: "अप्रैल",
  may: "मई",
  june: "जून",
  july: "जुलाई",
  august: "अगस्त",
  september: "सितंबर",
  october: "अक्टूबर",
  november: "नवंबर",
  december: "दिसंबर",
};

const MR_HOURS: Record<number, string> = {
  1: "एक", 2: "दोन", 3: "तीन", 4: "चार", 5: "पाच", 6: "सहा",
  7: "सात", 8: "आठ", 9: "नऊ", 10: "दहा", 11: "अकरा", 12: "बारा",
};

const HI_HOURS: Record<number, string> = {
  1: "एक", 2: "दो", 3: "तीन", 4: "चार", 5: "पाँच", 6: "छह",
  7: "सात", 8: "आठ", 9: "नौ", 10: "दस", 11: "ग्यारह", 12: "बारह",
};

const DIGIT_WORDS: Record<string, string> = {
  "0": "zero",
  "1": "one",
  "2": "two",
  "3": "three",
  "4": "four",
  "5": "five",
  "6": "six",
  "7": "seven",
  "8": "eight",
  "9": "nine",
};

const ONES_WORDS: Record<number, string> = {
  0: "zero", 1: "one", 2: "two", 3: "three", 4: "four",
  5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine",
  10: "ten", 11: "eleven", 12: "twelve", 13: "thirteen", 14: "fourteen",
  15: "fifteen", 16: "sixteen", 17: "seventeen", 18: "eighteen", 19: "nineteen",
};

const TENS_WORDS: Record<number, string> = {
  2: "twenty", 3: "thirty", 4: "forty", 5: "fifty",
  6: "sixty", 7: "seventy", 8: "eighty", 9: "ninety",
};

function intToEnglishWords(n: number): string {
  if (n < 20) return ONES_WORDS[n] ?? String(n);
  if (n < 100) {
    const tens = Math.floor(n / 10);
    const rem = n % 10;
    return rem === 0 ? TENS_WORDS[tens] : `${TENS_WORDS[tens]}-${ONES_WORDS[rem]}`;
  }
  if (n < 1000) {
    const hundreds = Math.floor(n / 100);
    const rem = n % 100;
    const prefix = `${ONES_WORDS[hundreds]} hundred`;
    return rem === 0 ? prefix : `${prefix} ${intToEnglishWords(rem)}`;
  }
  return Array.from(String(n))
    .map((d) => DIGIT_WORDS[d] ?? d)
    .join(" ");
}

export function formatBookingReferenceForSpeech(ref: string): string {
  const m = ref.trim().match(/^([A-Za-z]{2,5})-(\d{2,6})$/);
  if (!m) return ref;
  const letters = Array.from(m[1].toUpperCase()).join(" ");
  const digits = Array.from(m[2])
    .map((d) => DIGIT_WORDS[d] ?? d)
    .join(" ");
  return `${letters}, ${digits}`;
}

export function formatQueueTokenForSpeech(token: string): string {
  const m = token.trim().match(/^([A-Za-z])-(\d{1,4})$/);
  if (!m) return token;
  const digits = Array.from(m[2])
    .map((d) => DIGIT_WORDS[d] ?? d)
    .join(" ");
  return `${m[1].toUpperCase()}, ${digits}`;
}

export function formatAppointmentIdForSpeech(idValue: string | number): string {
  const digits = String(idValue).replace(/[^\d]/g, "");
  if (!digits) return String(idValue);
  return `Appointment ID, ${intToEnglishWords(parseInt(digits, 10))}`;
}

export function formatPhoneForSpeech(phone: string): string {
  const raw = phone.trim();
  if (raw.startsWith("***")) {
    const tail = Array.from(raw.slice(3))
      .map((d) => DIGIT_WORDS[d] ?? "")
      .filter(Boolean)
      .join(" ");
    return tail ? `ending in ${tail}` : raw;
  }
  const digits = raw.replace(/[^\d]/g, "");
  if (digits.length === 12 && digits.startsWith("91")) {
    const p1 = Array.from(digits.slice(2, 7)).map((d) => DIGIT_WORDS[d]).join(" ");
    const p2 = Array.from(digits.slice(7)).map((d) => DIGIT_WORDS[d]).join(" ");
    return `plus nine one, ${p1}, ${p2}`;
  }
  if (digits.length === 10) {
    const p1 = Array.from(digits.slice(0, 5)).map((d) => DIGIT_WORDS[d]).join(" ");
    const p2 = Array.from(digits.slice(5)).map((d) => DIGIT_WORDS[d]).join(" ");
    return `${p1}, ${p2}`;
  }
  return raw;
}

export function renderSpokenText(
  displayText: string,
  responseLanguage: ResponseLanguage = "English"
): string {
  const hasDevanagari =
    /[\u0900-\u097f]/.test(displayText) ||
    responseLanguage === "Hindi" ||
    responseLanguage === "Marathi";

  let spoken = displayText
    // Strip UI-only tags and database record IDs
    .replace(/\s*\(Demo\)/gi, "")
    .replace(/\s*\(#\d+\)/g, "")
    // Pronounce booking references (AWZ-0021), queue tokens (A-110), IDs, and phones naturally
    .replace(/\b([A-Za-z]{2,5})-(\d{2,6})\b/g, (full) => formatBookingReferenceForSpeech(full))
    .replace(/\b([A-Za-z])-(\d{1,4})\b/g, (full) => formatQueueTokenForSpeech(full))
    .replace(/\bAppointment\s+ID\s*#?(\d+)\b/gi, (_m, idDigits: string) =>
      formatAppointmentIdForSpeech(idDigits)
    )
    .replace(/\*\*\*(\d{4})\b/g, (_m, last4: string) => formatPhoneForSpeech(`***${last4}`))
    .replace(/(?<!\d)(?:\+91[\s-]?)?([6-9]\d{4}[\s-]?\d{5})(?!\d)/g, (full) =>
      formatPhoneForSpeech(full)
    );

  if (responseLanguage === "Marathi") {
    for (const [enW, mrW] of Object.entries(MR_WEEKDAYS)) {
      spoken = spoken.replace(new RegExp(`\\b${enW}\\b`, "gi"), mrW);
    }
    for (const [enM, mrM] of Object.entries(MR_MONTHS)) {
      spoken = spoken.replace(new RegExp(`\\b${enM}\\b`, "gi"), mrM);
    }
  } else if (responseLanguage === "Hindi") {
    for (const [enW, hiW] of Object.entries(HI_WEEKDAYS)) {
      spoken = spoken.replace(new RegExp(`\\b${enW}\\b`, "gi"), hiW);
    }
    for (const [enM, hiM] of Object.entries(HI_MONTHS)) {
      spoken = spoken.replace(new RegExp(`\\b${enM}\\b`, "gi"), hiM);
    }
  }

  spoken = spoken
    // Expand medical/clinic abbreviations without modifying original display data
    .replace(/\bDr\.?\s+/g, hasDevanagari ? "डॉक्टर " : "Doctor ")
    .replace(/\bAwaazDesk\b/g, "Awaaz Desk")
    .replace(/\bOPD\b/g, hasDevanagari ? "ओपीडी" : "O P D")
    .replace(/\bENT\b/g, hasDevanagari ? "ई एन टी" : "E N T")
    .replace(/\bECG\b/g, hasDevanagari ? "ई सी जी" : "E C G")
    .replace(/\bMBBS\b/g, hasDevanagari ? "एम बी बी एस" : "M B B S")
    .replace(/\bMon[–-]Sat\b/g, "Monday to Saturday")
    .replace(/\bTue,\s*Thu,\s*Sat,\s*Sun\b/g, "Tuesday, Thursday, Saturday, and Sunday")
    // Convert time slots into natural speech
    .replace(
      /\b(1[0-2]|0?[1-9]):([0-5]\d)\s*(AM|PM)\b/gi,
      (_match, hStr: string, mStr: string, mer: string) => {
        const hour = parseInt(hStr, 10);
        const minute = parseInt(mStr, 10);
        const period = mer.toUpperCase();
        const h24 =
          period === "AM"
            ? hour === 12
              ? 0
              : hour
            : hour === 12
              ? 12
              : hour + 12;

        if (responseLanguage === "Marathi") {
          const mrPeriod =
            h24 < 12 ? "सकाळी" : h24 < 16 ? "दुपारी" : h24 < 20 ? "संध्याकाळी" : "रात्री";
          const hWord = MR_HOURS[hour] ?? String(hour);
          const nextWord = MR_HOURS[hour === 12 ? 1 : hour + 1] ?? String(hour + 1);
          if (minute === 0) return `${mrPeriod} ${hWord} वाजता`;
          if (minute === 15) return `${mrPeriod} सव्वा ${hWord} वाजता`;
          if (minute === 30) return `${mrPeriod} साडे${hWord} वाजता`;
          if (minute === 45) return `${mrPeriod} पावणे ${nextWord} वाजता`;
          return `${mrPeriod} ${hour} वाजून ${minute} मिनिटांनी`;
        }
        if (responseLanguage === "Hindi") {
          const hiPeriod =
            h24 < 12 ? "सुबह" : h24 < 16 ? "दोपहर" : h24 < 20 ? "शाम" : "रात";
          const hWord = HI_HOURS[hour] ?? String(hour);
          const nextWord = HI_HOURS[hour === 12 ? 1 : hour + 1] ?? String(hour + 1);
          if (minute === 0) return `${hiPeriod} ${hWord} बजे`;
          if (minute === 15) return `${hiPeriod} सवा ${hWord} बजे`;
          if (minute === 30) return `${hiPeriod} साढ़े ${hWord} बजे`;
          if (minute === 45) return `${hiPeriod} पौने ${nextWord} बजे`;
          return `${hiPeriod} ${hour} बजकर ${minute} मिनट`;
        }
        const hWord = HOUR_WORDS[hour] ?? String(hour);
        const mWord = formatMinuteWords(minute);
        return mWord ? `${hWord} ${mWord} ${period}` : `${hWord} ${period}`;
      }
    )
    .replace(/₹\s*(\d[\d,]*)/g, hasDevanagari ? "$1 रुपये" : "$1 rupees")
    .replace(/#(\d+)/g, hasDevanagari ? "क्रमांक $1" : "number $1")
    .replace(/[—–·|*_`[\]]+/g, ", ")
    .replace(/\s*\(\s*Fee:\s*/gi, ", fee ")
    .replace(/[()]/g, ", ")
    .replace(/,\s*,+/g, ", ")
    .replace(/\.{2,}/g, ".")
    .replace(/\s+/g, " ")
    .trim();

  return spoken;
}

export function prepareSpeechChunks(
  rawText: string,
  responseLanguage: ResponseLanguage = "English"
): string[] {
  const sanitized = renderSpokenText(rawText, responseLanguage);
  if (!sanitized) return [];
  const parts = sanitized
    .split(/(?<=[.!?।])\s+/)
    .map((part) => part.replace(/^,\s*/, "").trim())
    .filter(Boolean);
  return parts.length > 0 ? parts : [sanitized];
}

export function getSpeechSynthesisTuning(
  langTag: string,
  text = "",
  intent?: string
): {
  rate: number;
  pitch: number;
  pauseAfterMs: number;
} {
  const norm = langTag.trim().toLowerCase();
  const baseRate = norm.startsWith("hi") || norm.startsWith("mr") ? 0.95 : 0.98;
  const lowered = text.toLowerCase();

  if (intent === "greeting" || intent === "small_talk") {
    return { rate: baseRate, pitch: 1.04, pauseAfterMs: 160 };
  }
  if (lowered.includes("sorry") || lowered.includes("माफ करा") || lowered.includes("क्षमा")) {
    return { rate: Math.max(0.88, baseRate - 0.05), pitch: 0.96, pauseAfterMs: 220 };
  }
  if (text.includes("?")) {
    return { rate: baseRate, pitch: 1.03, pauseAfterMs: 180 };
  }
  return { rate: baseRate, pitch: 1.0, pauseAfterMs: 170 };
}

function normLang(lang: string): string {
  return lang.trim().replace(/_/g, "-").toLowerCase();
}

export function summarizeInstalledVoiceLangs(voices: SpeechVoiceLike[]): string {
  if (voices.length === 0) return "none loaded";
  const uniqueLangs = Array.from(new Set(voices.map((v) => v.lang.trim()).filter(Boolean)));
  const preview = uniqueLangs.slice(0, 6).join(", ");
  return uniqueLangs.length > 6 ? `${preview} (+${uniqueLangs.length - 6} more)` : preview;
}

export function selectTtsVoice(
  voices: SpeechVoiceLike[],
  responseLanguage: ResponseLanguage,
  responseText?: string,
  preferredVoiceName?: string
): TtsVoiceSelection {
  const installedVoiceCount = voices.length;
  const installedLangsSummary = summarizeInstalledVoiceLangs(voices);

  if (responseLanguage === "Marathi") {
    const exactMr = voices.find((v) => normLang(v.lang) === "mr-in");
    const anyMr = exactMr ?? voices.find((v) => normLang(v.lang).startsWith("mr"));
    if (!anyMr) {
      return {
        status: "unavailable",
        voice: null,
        targetLang: "mr-IN",
        installedVoiceCount,
        installedLangsSummary,
        reason: `No Marathi (mr-IN) speech voice is available in this browser (detected ${installedVoiceCount} voices: ${installedLangsSummary}). Marathi text will not be spoken with an English voice.`,
        installInstructions:
          "How to enable Marathi speech: On Windows 10/11 open Settings -> Time & language -> Speech -> Manage voices -> Add voices -> Marathi (India), then click Refresh Voices or restart Chrome. Alternatively, Microsoft Edge includes built-in Marathi Natural voices (Microsoft Aarohi / Manohar mr-IN).",
      };
    }
    return {
      status: normLang(anyMr.lang) === "mr-in" ? "matched" : "fallback",
      voice: anyMr,
      targetLang: "mr-IN",
      installedVoiceCount,
      installedLangsSummary,
      reason: `Using Marathi voice: ${anyMr.name} (${anyMr.lang}).`,
    };
  }

  if (responseLanguage === "Hindi") {
    const exactHi = voices.find((v) => normLang(v.lang) === "hi-in");
    const anyHi = exactHi ?? voices.find((v) => normLang(v.lang).startsWith("hi"));
    if (!anyHi) {
      return {
        status: "unavailable",
        voice: null,
        targetLang: "hi-IN",
        installedVoiceCount,
        installedLangsSummary,
        reason: `No Hindi (hi-IN) speech voice is available in this browser (detected ${installedVoiceCount} voices: ${installedLangsSummary}). Hindi text will not be spoken with an English voice.`,
        installInstructions:
          "How to enable Hindi speech: On Windows 10/11 open Settings -> Time & language -> Speech -> Add voices -> Hindi (India), or open AwaazDesk in Microsoft Edge for built-in Hindi voices.",
      };
    }
    return {
      status: normLang(anyHi.lang) === "hi-in" ? "matched" : "fallback",
      voice: anyHi,
      targetLang: "hi-IN",
      installedVoiceCount,
      installedLangsSummary,
      reason: `Using Hindi voice: ${anyHi.name} (${anyHi.lang}).`,
    };
  }

  if (responseLanguage === "Hinglish") {
    const hiIn = voices.find((v) => normLang(v.lang).startsWith("hi"));
    const enIn = voices.find((v) => normLang(v.lang) === "en-in");

    // Keep voice locked across turns within the same Hinglish conversation so it never flips back and forth
    if (preferredVoiceName) {
      const locked = voices.find((v) => v.name === preferredVoiceName);
      if (locked && (normLang(locked.lang).startsWith("en") || normLang(locked.lang).startsWith("hi"))) {
        const isIndian = normLang(locked.lang) === "en-in" || normLang(locked.lang).startsWith("hi");
        return {
          status: isIndian ? "matched" : "fallback",
          voice: locked,
          targetLang: normLang(locked.lang).startsWith("hi") ? "hi-IN" : "en-IN",
          installedVoiceCount,
          installedLangsSummary,
          reason: isIndian
            ? `Consistent Hinglish voice locked: ${locked.name} (${locked.lang}).`
            : `Consistent fallback English voice (${locked.name}, ${locked.lang}). Natural Hinglish pronunciation is not available without an en-IN or hi-IN voice.`,
        };
      }
    }

    const sample = responseText ?? "";
    const hasDevanagari = /[\u0900-\u097f]/.test(sample);
    const words = sample.toLowerCase().match(/\b[a-z]+\b/g) ?? [];
    const hindiTokenSet = new Set([
      "hai", "hain", "haan", "nahi", "kya", "aap", "aapka", "aapki", "aapko",
      "mujhe", "bataiye", "madad", "sakti", "sakta", "chahiye", "kaunsa",
      "khali", "kal", "aaj", "baje", "awaaz", "rahi", "kaise", "theek",
    ]);
    const hindiHits = words.filter((w) => hindiTokenSet.has(w)).length;
    const preferHindiFirst =
      hasDevanagari || (words.length > 0 && hindiHits / words.length >= 0.45);

    if (preferHindiFirst && hiIn) {
      return {
        status: "matched",
        voice: hiIn,
        targetLang: "hi-IN",
        installedVoiceCount,
        installedLangsSummary,
        reason: `Using Hindi voice for Hinglish reply: ${hiIn.name} (${hiIn.lang}).`,
      };
    }
    if (enIn) {
      return {
        status: "matched",
        voice: enIn,
        targetLang: "en-IN",
        installedVoiceCount,
        installedLangsSummary,
        reason: `Using Indian English voice for Hinglish: ${enIn.name} (${enIn.lang}).`,
      };
    }
    if (hiIn) {
      return {
        status: "fallback",
        voice: hiIn,
        targetLang: "hi-IN",
        installedVoiceCount,
        installedLangsSummary,
        reason: `No en-IN voice found; using compatible Hindi voice for Hinglish: ${hiIn.name} (${hiIn.lang}).`,
      };
    }
    const anyEn = voices.find((v) => normLang(v.lang).startsWith("en"));
    if (anyEn) {
      return {
        status: "fallback",
        voice: anyEn,
        targetLang: "en-IN",
        installedVoiceCount,
        installedLangsSummary,
        reason: `No en-IN/hi-IN voice found; using fallback English voice for Hinglish: ${anyEn.name} (${anyEn.lang}). Hindi words may sound Anglicized and natural Hinglish voice is unavailable.`,
      };
    }
    return {
      status: "unavailable",
      voice: null,
      targetLang: "en-IN",
      installedVoiceCount,
      installedLangsSummary,
      reason: "No compatible browser voice is available for Hinglish speech output.",
    };
  }

  // English
  const enIn = voices.find((v) => normLang(v.lang) === "en-in");
  if (enIn) {
    return {
      status: "matched",
      voice: enIn,
      targetLang: "en-IN",
      installedVoiceCount,
      installedLangsSummary,
      reason: `Using Indian English voice: ${enIn.name} (${enIn.lang}).`,
    };
  }
  const anyEn = voices.find((v) => normLang(v.lang).startsWith("en"));
  if (anyEn) {
    return {
      status: "fallback",
      voice: anyEn,
      targetLang: "en-IN",
      installedVoiceCount,
      installedLangsSummary,
      reason: `Indian English (en-IN) voice unavailable; using fallback voice: ${anyEn.name} (${anyEn.lang}).`,
    };
  }
  return {
    status: "unavailable",
    voice: null,
    targetLang: "en-IN",
    installedVoiceCount,
    installedLangsSummary,
    reason: "No English speech voice is available in this browser.",
  };
}
