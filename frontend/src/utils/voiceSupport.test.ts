import assert from "node:assert/strict";
import test from "node:test";
import {
  classifyTranscriptUtterance,
  DEFAULT_VAD_CONFIG,
  FullDuplexStateMachine,
  getFullDuplexAudioConstraints,
  inspectAudioTrackProcessing,
  PhoneUtteranceAccumulator,
  VadInterruptionEngine,
} from "./fullDuplexController.ts";
import {
  buildAsrWebSocketUrl,
  downsampleFloat32ToPcm16,
  FinalTranscriptDeduplicator,
  verifyAudioPlaybackStopped,
} from "./audioStreaming.ts";
import {
  detectLikelyLanguageFromText,
  formatAppointmentIdForSpeech,
  formatBookingReferenceForSpeech,
  formatPhoneForSpeech,
  formatQueueTokenForSpeech,
  normalizeRecognizedSpeech,
  prepareSpeechChunks,
  renderSpokenText,
  resolveRecognitionLocale,
  selectTtsVoice,
} from "./voiceSupport.ts";

const ENGLISH_ONLY_VOICES = [
  { name: "Microsoft David - English (United States)", lang: "en-US" },
  { name: "Microsoft George - English (United Kingdom)", lang: "en-GB" },
];

const FULL_INDIAN_VOICES = [
  { name: "Microsoft David - English (United States)", lang: "en-US" },
  { name: "Google हिन्दी", lang: "hi-IN" },
  { name: "Google मराठी", lang: "mr-IN" },
  { name: "Google English (India)", lang: "en-IN" },
];

test("Marathi response never uses an English voice when Marathi voice is missing", () => {
  const result = selectTtsVoice(ENGLISH_ONLY_VOICES, "Marathi");
  assert.equal(result.status, "unavailable");
  assert.equal(result.voice, null);
  assert.equal(result.targetLang, "mr-IN");
  assert.match(result.reason, /Marathi.*not be spoken with an English voice/i);
});

test("Hindi response never uses an English voice when Hindi voice is missing", () => {
  const result = selectTtsVoice(ENGLISH_ONLY_VOICES, "Hindi");
  assert.equal(result.status, "unavailable");
  assert.equal(result.voice, null);
  assert.equal(result.targetLang, "hi-IN");
});

test("Selects exact language voices when browser provides Indian voices", () => {
  const mr = selectTtsVoice(FULL_INDIAN_VOICES, "Marathi");
  assert.equal(mr.status, "matched");
  assert.equal(mr.voice?.lang, "mr-IN");

  const hi = selectTtsVoice(FULL_INDIAN_VOICES, "Hindi");
  assert.equal(hi.status, "matched");
  assert.equal(hi.voice?.lang, "hi-IN");

  const en = selectTtsVoice(FULL_INDIAN_VOICES, "English");
  assert.equal(en.status, "matched");
  assert.equal(en.voice?.lang, "en-IN");
});

test("English falls back honestly to non-Indian English when en-IN is unavailable", () => {
  const en = selectTtsVoice(ENGLISH_ONLY_VOICES, "English");
  assert.equal(en.status, "fallback");
  assert.equal(en.voice?.lang, "en-US");
  assert.match(en.reason, /fallback/i);
});

test("Hinglish picks en-IN first, then hi-IN, then English fallback", () => {
  const withEnIn = selectTtsVoice(FULL_INDIAN_VOICES, "Hinglish");
  assert.equal(withEnIn.voice?.lang, "en-IN");

  const hiOnly = selectTtsVoice(
    [{ name: "Google हिन्दी", lang: "hi-IN" }],
    "Hinglish"
  );
  assert.equal(hiOnly.status, "fallback");
  assert.equal(hiOnly.voice?.lang, "hi-IN");
});

test("Recognition locale maps hi-IN, mr-IN, en-IN, and hinglish cleanly", () => {
  assert.equal(resolveRecognitionLocale("hi-IN").sttLang, "hi-IN");
  assert.equal(resolveRecognitionLocale("mr-IN").sttLang, "mr-IN");
  assert.equal(resolveRecognitionLocale("en-IN").sttLang, "en-IN");
  assert.equal(resolveRecognitionLocale("hinglish").sttLang, "hi-IN");
  assert.equal(resolveRecognitionLocale("hinglish", "en-IN").sttLang, "en-IN");
  assert.equal(resolveRecognitionLocale("hinglish").supportsMixedNatively, false);
});

test("Hinglish normalization cleans common mixed STT phrases", () => {
  assert.equal(
    normalizeRecognizedSpeech("  kya meri aavaz aa rhi h  ", "hinglish"),
    "kya meri awaaz aa rahi hai"
  );
  assert.equal(
    normalizeRecognizedSpeech("mujay aap point ment layni hai", "hinglish"),
    "mujhe appointment leni hai"
  );
  assert.equal(
    normalizeRecognizedSpeech("kl 11 bj apointment pls", "hinglish"),
    "kal 11 baje appointment please"
  );
});

test("Missing Marathi voice returns actionable install instructions without English fallback", () => {
  const mr = selectTtsVoice(ENGLISH_ONLY_VOICES, "Marathi");
  assert.equal(mr.status, "unavailable");
  assert.equal(mr.voice, null);
  assert.equal(mr.installedVoiceCount, 2);
  assert.match(mr.reason, /en-US/);
  assert.ok(mr.installInstructions);
  assert.match(mr.installInstructions, /Marathi \(India\)|Microsoft Edge/i);
});

test("Detects likely language from recognized text", () => {
  assert.equal(detectLikelyLanguageFromText("मला डॉक्टरांची वेळ पाहिजे", "mr-IN"), "Marathi");
  assert.equal(detectLikelyLanguageFromText("नमस्ते, डॉक्टर कब हैं?", "hi-IN"), "Hindi");
  assert.equal(detectLikelyLanguageFromText("Kya meri awaaz aa rahi hai?", "en-IN"), "Hinglish");
  assert.equal(detectLikelyLanguageFromText("Can you hear me?", "en-IN"), "English");
});

test("Speech chunks sanitize currency and punctuation symbols for natural TTS", () => {
  const chunks = prepareSpeechChunks("Confirmed! Fee: ₹300 — Token #12. How else can I help?");
  assert.equal(chunks.length, 3);
  assert.ok(!chunks.join(" ").includes("₹"));
  assert.ok(!chunks.join(" ").includes("#"));
  assert.match(chunks[1], /300 rupees/i);
  assert.match(chunks[1], /number 12/i);
});

test("Hindi-heavy Hinglish response selects hi-IN voice when available", () => {
  const res = selectTtsVoice(
    FULL_INDIAN_VOICES,
    "Hinglish",
    "Haan ji, aapki awaaz bilkul aa rahi hai. Bataiye, kaise madad sakti?"
  );
  assert.equal(res.status, "matched");
  assert.equal(res.voice?.lang, "hi-IN");
});

test("renderSpokenText converts abbreviations and times naturally without mutating display text", () => {
  const display = "Confirmed! Appointment (#12) with Dr. Ananya Deshmukh at 8:30 PM (Fee: ₹300).";
  const spoken = renderSpokenText(display, "English");
  assert.match(spoken, /Doctor Ananya Deshmukh/);
  assert.match(spoken, /eight thirty PM/i);
  assert.match(spoken, /300 rupees/i);
  assert.ok(!spoken.includes("Dr."));
  assert.ok(!spoken.includes("#12"));
  assert.equal(display, "Confirmed! Appointment (#12) with Dr. Ananya Deshmukh at 8:30 PM (Fee: ₹300).");

  const mrSpoken = renderSpokenText("Dr. Ananya Deshmukh — 08:30 PM", "Marathi");
  assert.match(mrSpoken, /डॉक्टर Ananya Deshmukh/);
  assert.match(mrSpoken, /रात्री साडेआठ वाजता/);
  assert.doesNotMatch(mrSpoken, /\bPM\b/);
});

test("downsampleFloat32ToPcm16 resamples 48kHz audio to 16kHz PCM16 cleanly", () => {
  const input = new Float32Array(4800).fill(0.5);
  const pcm = downsampleFloat32ToPcm16(input, 48000, 16000);
  assert.equal(pcm.length, 1600);
  assert.ok(pcm[0] > 15000 && pcm[0] <= 17000);
});

test("FinalTranscriptDeduplicator ignores partials and prevents duplicate finals", () => {
  const dedup = new FinalTranscriptDeduplicator(2500);
  assert.equal(dedup.shouldProcess("Dr Ananya", false, "seg-1", 1000), false);
  assert.equal(dedup.shouldProcess("Dr Ananya Deshmukh", true, "seg-1", 1200), true);
  assert.equal(dedup.shouldProcess("Dr Ananya Deshmukh", true, "seg-1", 1300), false);
  assert.equal(dedup.shouldProcess("dr ananya deshmukh", true, "seg-2", 1400), false);
  assert.equal(dedup.shouldProcess("Confirmed tomorrow", true, "seg-3", 1500), true);
});

test("verifyAudioPlaybackStopped requires paused audio element and WS URL maps http/https cleanly", () => {
  assert.equal(verifyAudioPlaybackStopped(null), true);
  assert.equal(verifyAudioPlaybackStopped({ paused: false, currentTime: 1.2 }), false);
  assert.equal(verifyAudioPlaybackStopped({ paused: true, currentTime: 0 }), true);

  const wsUrl = buildAsrWebSocketUrl("http://127.0.0.1:8000", {
    sessionId: "s-1",
    languageCode: "hinglish",
    mode: "codemix",
    sampleRate: 16000,
    encoding: "pcm_s16le",
  });
  assert.match(wsUrl, /^ws:\/\/127\.0\.0\.1:8000\/api\/voice\/asr\/ws\?/);
  assert.match(wsUrl, /sample_rate=16000/);
  assert.match(wsUrl, /encoding=pcm_s16le/);
});

function makeSineSpeechFrame(amplitude: number, length = 1024, freqCycles = 18): Float32Array {
  const buf = new Float32Array(length);
  for (let i = 0; i < length; i += 1) {
    buf[i] = amplitude * Math.sin((2 * Math.PI * freqCycles * i) / length);
  }
  return buf;
}

test("Full-duplex AEC constraints and hardware track inspection are honest", () => {
  const constraints = getFullDuplexAudioConstraints();
  const audioCfg = constraints.audio as MediaTrackConstraints;
  assert.equal(audioCfg.echoCancellation, true);
  assert.equal(audioCfg.noiseSuppression, true);
  assert.equal(audioCfg.autoGainControl, true);
  assert.equal(audioCfg.sampleRate, 16000);

  const info = inspectAudioTrackProcessing({
    getSettings: () => ({ echoCancellation: true, noiseSuppression: true, sampleRate: 16000 }),
  });
  assert.equal(info.echoCancellation, true);
  assert.equal(info.noiseSuppression, true);
  assert.equal(info.autoGainControl, null);
});

test("VadInterruptionEngine rejects speaker echo and transient noise spikes while confirming real barge-in", () => {
  const vad = new VadInterruptionEngine();
  const playbackStart = 1000;

  // Scenario 6: Moderate speaker echo (RMS ~0.03) during AI playback is suppressed, not barge-in
  const echoFrame = makeSineSpeechFrame(0.042);
  for (let t = 1200; t <= 1600; t += 80) {
    const res = vad.evaluate(echoFrame, t, {
      assistantSpeaking: true,
      assistantPlaybackStartedAtMs: playbackStart,
    });
    assert.equal(res.kind, "speaker_echo");
  }

  // Scenario 5: Short 80ms loud background click/noise does NOT interrupt AI
  const clickNoise = makeSineSpeechFrame(0.25);
  const resClick = vad.evaluate(clickNoise, 1700, {
    assistantSpeaking: true,
    assistantPlaybackStartedAtMs: playbackStart,
  });
  assert.equal(resClick.kind, "background_noise");

  // Drop back to silence resets duration counter
  const quiet = new Float32Array(1024).fill(0);
  vad.evaluate(quiet, 1780, { assistantSpeaking: true, assistantPlaybackStartedAtMs: playbackStart });

  // Scenario 1 & 2: Sustained loud human speech (~50ms frames, >=150ms) confirms barge-in!
  const loudSpeech = makeSineSpeechFrame(0.22);
  const f1 = vad.evaluate(loudSpeech, 1900, {
    assistantSpeaking: true,
    assistantPlaybackStartedAtMs: playbackStart,
  });
  assert.equal(f1.kind, "background_noise"); // accumulating < 150ms
  vad.evaluate(loudSpeech, 1980, {
    assistantSpeaking: true,
    assistantPlaybackStartedAtMs: playbackStart,
  });
  const f2 = vad.evaluate(loudSpeech, 2070, {
    assistantSpeaking: true,
    assistantPlaybackStartedAtMs: playbackStart,
  });
  assert.equal(f2.kind, "barge_in_confirmed");
});

test("Backchannel vs real interruption classifier ignores yes/ok/hmm and accepts Wait/questions", () => {
  assert.equal(classifyTranscriptUtterance("yes", true), "acknowledgement");
  assert.equal(classifyTranscriptUtterance("okay", true), "acknowledgement");
  assert.equal(classifyTranscriptUtterance("hmm", true), "acknowledgement");
  assert.equal(classifyTranscriptUtterance("Wait, what's your name?", true), "interruption");
  assert.equal(classifyTranscriptUtterance("Stop, I have another question", true), "interruption");
});

test("FullDuplexStateMachine enforces pause/resume, rapid interruptions, and stale TTS turn guard", () => {
  const sm = new FullDuplexStateMachine();
  assert.equal(sm.state, "idle");

  // Start hands-free conversation
  sm.startConversation();
  assert.equal(sm.state, "listening");
  assert.equal(sm.conversationActive, true);

  // User speaks Turn 1 -> Processing -> Assistant Speaking Turn 1
  const turn1 = sm.beginProcessingNewTurn();
  assert.equal(sm.state, "processing");
  assert.equal(sm.canStartTtsForTurn(turn1, "tts-1"), true);
  assert.equal(sm.state, "assistant_speaking");

  // Rapid Interruption 1: cancels tts-1, starts Turn 2, stale Turn 1 TTS blocked
  const int1 = sm.detectInterruption();
  assert.equal(int1.cancelledTtsId, "tts-1");
  assert.equal(int1.state, "interruption_detected");
  const turn2 = sm.beginProcessingNewTurn();
  assert.equal(sm.canStartTtsForTurn(turn1, "tts-1-late"), false); // stale turn blocked!
  assert.equal(sm.canStartTtsForTurn(turn2, "tts-2"), true);
  assert.equal(sm.cancelledTtsIds.has("tts-1"), true);
  assert.equal(sm.cancelledTtsIds.has("tts-2"), false);

  // Rapid Interruption 2 -> Pause Listening -> Resume Listening -> End Conversation
  sm.detectInterruption();
  assert.equal(sm.pauseListening(), "idle");
  assert.equal(sm.isPaused, true);
  assert.equal(sm.canStartTtsForTurn(turn2, "tts-2-late"), false); // blocked while paused

  assert.equal(sm.resumeListening(), "listening");
  assert.equal(sm.isPaused, false);

  const ended = sm.endConversation();
  assert.equal(ended.state, "idle");
  assert.equal(sm.conversationActive, false);
});

test("VadInterruptionEngine handles quiet vs loud patient speech, syllable hangover dips, and steady noise", () => {
  const vad = new VadInterruptionEngine();

  // Learn patient's normal quiet speech (~0.055 amp -> ~0.039 RMS) during normal turn
  const quietPatient = makeSineSpeechFrame(0.055);
  vad.evaluate(quietPatient, 500, { assistantSpeaking: false });
  vad.evaluate(quietPatient, 560, { assistantSpeaking: false });
  vad.resetTurn();

  // Quiet patient interrupts AI speaking across a brief 50ms syllable dip (hangover <= 130ms preserves onset!)
  const playStart = 1000;
  const r1 = vad.evaluate(quietPatient, 1200, { assistantSpeaking: true, assistantPlaybackStartedAtMs: playStart });
  assert.equal(r1.kind, "background_noise"); // accumulating
  const rDip = vad.evaluate(new Float32Array(1024).fill(0.002), 1245, {
    assistantSpeaking: true,
    assistantPlaybackStartedAtMs: playStart,
  });
  assert.equal(rDip.kind, "background_noise"); // hangover keeps onset alive!
  const rMid = vad.evaluate(quietPatient, 1295, { assistantSpeaking: true, assistantPlaybackStartedAtMs: playStart });
  assert.equal(rMid.kind, "background_noise");
  const r2 = vad.evaluate(quietPatient, 1365, { assistantSpeaking: true, assistantPlaybackStartedAtMs: playStart });
  assert.equal(r2.kind, "barge_in_confirmed");

  // Loud patient voice (0.35 amp) interrupts cleanly at 160ms across 45ms frames
  vad.resetTurn();
  const loudPatient = makeSineSpeechFrame(0.35);
  vad.evaluate(loudPatient, 2000, { assistantSpeaking: true, assistantPlaybackStartedAtMs: 1800 });
  vad.evaluate(loudPatient, 2080, { assistantSpeaking: true, assistantPlaybackStartedAtMs: 1800 });
  const rLoud = vad.evaluate(loudPatient, 2160, { assistantSpeaking: true, assistantPlaybackStartedAtMs: 1800 });
  assert.equal(rLoud.kind, "barge_in_confirmed");

  // Steady low-ZCR hum/music outside speech band never interrupts AI
  vad.resetTurn();
  const steadyHum = new Float32Array(1024).fill(0.18);
  const rHum1 = vad.evaluate(steadyHum, 3000, { assistantSpeaking: true, assistantPlaybackStartedAtMs: 2800 });
  const rHum2 = vad.evaluate(steadyHum, 3250, { assistantSpeaking: true, assistantPlaybackStartedAtMs: 2800 });
  assert.equal(rHum1.kind, "background_noise");
  assert.equal(rHum2.kind, "background_noise");
});

test("Marathi TTS rendering translates weekdays, months, and times naturally without English AM/PM", () => {
  const spoken = renderSpokenText("Wednesday, 9 December, 10:30 AM", "Marathi");
  assert.match(spoken, /बुधवार/);
  assert.match(spoken, /डिसेंबर/);
  assert.match(spoken, /सकाळी/);
  assert.match(spoken, /साडेदहा वाजता/);
  assert.doesNotMatch(spoken, /Wednesday|December|AM|PM/);

  assert.equal(
    detectLikelyLanguageFromText("मला डॉक्टरांची अपॉइंटमेंट हवी आहे", "hinglish"),
    "Marathi"
  );
  assert.equal(
    detectLikelyLanguageFromText("Can you tell me today's available slots?", "hinglish"),
    "English"
  );
  assert.equal(
    detectLikelyLanguageFromText("मेरी अपॉइंटमेंट बुक कर दो", "hinglish"),
    "Hinglish"
  );
});

test("Spoken formatting spells AWZ-0021, A-110, Appointment ID #21, and phones naturally while preserving UI text", () => {
  assert.equal(formatBookingReferenceForSpeech("AWZ-0021"), "A W Z, zero zero two one");
  assert.equal(formatQueueTokenForSpeech("A-110"), "A, one one zero");
  assert.equal(formatAppointmentIdForSpeech(21), "Appointment ID, twenty-one");
  assert.equal(formatPhoneForSpeech("***3210"), "ending in three two one zero");
  assert.equal(
    formatPhoneForSpeech("9876501234"),
    "nine eight seven six five, zero one two three four"
  );

  const display = "Booking Ref AWZ-0021, Token A-110, Appointment ID #21, phone ***3210.";
  const spoken = renderSpokenText(display, "Hinglish");
  assert.match(spoken, /A W Z, zero zero two one/);
  assert.match(spoken, /A, one one zero/);
  assert.match(spoken, /Appointment ID, twenty-one/);
  assert.match(spoken, /ending in three two one zero/);
  assert.doesNotMatch(spoken, /AWZ-0021|A-110|AWS/i);
  assert.equal(display, "Booking Ref AWZ-0021, Token A-110, Appointment ID #21, phone ***3210.");
});

test("Browser SpeechSynthesis playback receives spelled IDs/tokens via SpeechSynthesisUtterance queue", () => {
  const spokenTexts: string[] = [];
  class MockSpeechSynthesisUtterance {
    text: string;
    lang = "";
    rate = 1;
    pitch = 1;
    voice: unknown = null;
    constructor(text: string) {
      this.text = text;
    }
  }
  const fakeWindow = {
    SpeechSynthesisUtterance: MockSpeechSynthesisUtterance,
    speechSynthesis: {
      speak(utt: MockSpeechSynthesisUtterance) {
        spokenTexts.push(utt.text);
      },
    },
  };

  const uiMessage = "Done, aapki appointment confirm ho gayi hai! Token A-110, Ref AWZ-0021, Appointment ID #21.";
  const chunks = prepareSpeechChunks(uiMessage, "Hinglish");
  const selection = selectTtsVoice(FULL_INDIAN_VOICES, "Hinglish", uiMessage);
  for (const chunk of chunks) {
    const utt = new fakeWindow.SpeechSynthesisUtterance(chunk);
    utt.voice = selection.voice;
    utt.lang = selection.voice?.lang ?? selection.targetLang;
    fakeWindow.speechSynthesis.speak(utt);
  }

  const combined = spokenTexts.join(" ");
  assert.match(combined, /A, one one zero/);
  assert.match(combined, /A W Z, zero zero two one/);
  assert.match(combined, /Appointment ID, twenty-one/);
  assert.doesNotMatch(combined, /AWZ-0021|A-110/);
});

test("Hinglish voice lock keeps same voice across turns and rejects duplicate/noise finals", () => {
  const turn1 = selectTtsVoice(
    FULL_INDIAN_VOICES,
    "Hinglish",
    "Monday 5:30 PM ka slot available hai."
  );
  assert.ok(turn1.voice);
  // Second turn has >=45% Hindi tokens; with preferredVoiceName locked, voice stays consistent!
  const turn2 = selectTtsVoice(
    FULL_INDIAN_VOICES,
    "Hinglish",
    "Haan aapka naam kya hai aur kab aana hai?",
    turn1.voice?.name
  );
  assert.equal(turn2.voice?.name, turn1.voice?.name);

  const fallback = selectTtsVoice(ENGLISH_ONLY_VOICES, "Hinglish", "Theek hai");
  assert.equal(fallback.status, "fallback");
  assert.match(fallback.reason, /natural Hinglish voice is unavailable/i);

  const dedup = new FinalTranscriptDeduplicator();
  assert.equal(dedup.shouldProcess("Mera naam Rahul hai", true), true);
  assert.equal(dedup.shouldProcess("Mera naam Rahul hai", true), false);
});

test("VAD extends silence timeout to 2-3s during phone capture without altering gain and buffers short pauses", () => {
  const vad = new VadInterruptionEngine();
  assert.equal(vad.getActiveEndOfUtteranceSilenceMs(), DEFAULT_VAD_CONFIG.endOfUtteranceSilenceMs);

  vad.setPhoneCollectionMode(true, 2500);
  assert.equal(vad.getActiveEndOfUtteranceSilenceMs(), 2500);

  // Speak briefly, pause 1800ms (< 2500ms) -> MUST NOT trigger utterance_end prematurely
  const nSamples = 1024;
  const speechFrame = new Float32Array(nSamples);
  for (let i = 0; i < nSamples; i += 1) {
    speechFrame[i] = 0.08 * Math.sin((2 * Math.PI * 10 * i) / nSamples);
  }
  vad.evaluate(speechFrame, 1000, { assistantSpeaking: false });
  vad.evaluate(speechFrame, 1120, { assistantSpeaking: false });
  const silence1800 = vad.evaluate(new Float32Array(nSamples), 2920, { assistantSpeaking: false });
  assert.notEqual(silence1800.kind, "utterance_end");

  // Past 2500ms silence -> emits utterance_end cleanly
  const silence2600 = vad.evaluate(new Float32Array(nSamples), 3720, { assistantSpeaking: false });
  assert.equal(silence2600.kind, "utterance_end");

  // PhoneUtteranceAccumulator preserves multi-part digits across pauses & detects immediate flush on 10 digits or controls
  const acc = new PhoneUtteranceAccumulator();
  acc.appendSegment("981321", 1000);
  assert.equal(acc.shouldFlushImmediately(), false);
  assert.equal(acc.withinCollectionWindow(19000, 25000), true);
  acc.appendSegment("9876", 3000);
  assert.equal(acc.shouldFlushImmediately(), true);
  assert.equal(acc.consume(), "981321 9876");

  // Duplicate ASR final transcripts do not duplicate buffered digits
  const phoneDedup = new FinalTranscriptDeduplicator();
  assert.equal(phoneDedup.shouldProcess("981321", true), true);
  assert.equal(phoneDedup.shouldProcess("981321", true), false);
});

test("Hands-free state machine transitions through transcribing and recovers cleanly across consecutive turns", () => {
  const fsm = new FullDuplexStateMachine();
  assert.equal(fsm.state, "idle");
  assert.equal(fsm.conversationActive, false);

  // Start hands-free conversation -> listening
  assert.equal(fsm.startConversation(), "listening");
  assert.equal(fsm.conversationActive, true);
  assert.equal(fsm.isPaused, false);

  // Turn 1: user speaks -> speech ends -> transcribing -> message submitted -> processing -> TTS -> listening
  assert.equal(fsm.beginUserSpeech(), "user_speaking");
  assert.equal(fsm.beginTranscribing(), "transcribing");
  const t1 = fsm.beginProcessingNewTurn();
  assert.equal(fsm.state, "processing");
  assert.equal(fsm.canStartTtsForTurn(t1, "tts-turn-1"), true);
  assert.equal(fsm.state, "assistant_speaking");
  assert.equal(fsm.finishAssistantPlayback("tts-turn-1"), "listening");

  // Turn 2: empty transcript or ASR timeout recovers to listening instead of getting stuck in user_speaking
  assert.equal(fsm.beginUserSpeech(), "user_speaking");
  assert.equal(fsm.beginTranscribing(), "transcribing");
  assert.equal(fsm.resumeListening(), "listening");

  // Turn 3: successful second spoken message proceeds cleanly
  assert.equal(fsm.beginUserSpeech(), "user_speaking");
  assert.equal(fsm.beginTranscribing(), "transcribing");
  const t2 = fsm.beginProcessingNewTurn();
  assert.ok(t2 > t1);
  assert.equal(fsm.state, "processing");
  assert.equal(fsm.canStartTtsForTurn(t2, "tts-turn-2"), true);
  assert.equal(fsm.finishAssistantPlayback("tts-turn-2"), "listening");

  // Pause and End behavior
  assert.equal(fsm.pauseListening(), "idle");
  assert.equal(fsm.conversationActive, true);
  assert.equal(fsm.isPaused, true);
  const ended = fsm.endConversation();
  assert.equal(ended.state, "idle");
  assert.equal(fsm.conversationActive, false);
});

test("VAD detects consecutive user turns cleanly without sticking in user_speaking", () => {
  const vad = new VadInterruptionEngine();
  const nSamples = 1024;
  const speechFrame = makeSineSpeechFrame(0.09);
  const silenceFrame = new Float32Array(nSamples);

  // Turn 1 speech -> silence -> utterance_end
  vad.evaluate(speechFrame, 1000, { assistantSpeaking: false });
  const active1 = vad.evaluate(speechFrame, 1080, { assistantSpeaking: false });
  assert.equal(active1.kind, "speech_active");
  vad.evaluate(silenceFrame, 1200, { assistantSpeaking: false });
  const end1 = vad.evaluate(silenceFrame, 2100, { assistantSpeaking: false });
  assert.equal(end1.kind, "utterance_end");

  // Turn 2 speech after turn 1 -> speech_active again -> silence -> utterance_end
  vad.evaluate(speechFrame, 3000, { assistantSpeaking: false });
  const active2 = vad.evaluate(speechFrame, 3080, { assistantSpeaking: false });
  assert.equal(active2.kind, "speech_active");
  vad.evaluate(silenceFrame, 3200, { assistantSpeaking: false });
  const end2 = vad.evaluate(silenceFrame, 4100, { assistantSpeaking: false });
  assert.equal(end2.kind, "utterance_end");
});

test("Hinglish mobile-number prompt and grouped phone readback are preserved without truncation across 4 turns", () => {
  const prompt =
    "Thanks Rahul. Apna 10-digit mobile number boliye. Aap use parts mein bhi bata sakte hain.";
  const chunks = prepareSpeechChunks(prompt, "Hinglish");
  assert.equal(chunks.length, 3);
  assert.equal(chunks[0], "Thanks Rahul.");
  assert.equal(chunks[1], "Apna 10-digit mobile number boliye.");
  assert.equal(chunks[2], "Aap use parts mein bhi bata sakte hain.");
  assert.equal(renderSpokenText(prompt, "Hinglish"), prompt);

  const confirmText =
    "Aapki kal, 11 AM ki appointment Dr. Ananya Deshmukh ke saath (Rahul, 98765 43210) confirm kar doon?";
  const spokenConfirm = renderSpokenText(confirmText, "Hinglish");
  assert.match(spokenConfirm, /Doctor Ananya Deshmukh/);
  assert.match(spokenConfirm, /nine eight seven six five, four three two one zero/);

  // Simulate 4 full consecutive turns ensuring assistant_speaking finishes BEFORE listening resumes
  const fsm = new FullDuplexStateMachine();
  fsm.startConversation();
  for (let i = 1; i <= 4; i += 1) {
    assert.equal(fsm.beginUserSpeech(), "user_speaking");
    assert.equal(fsm.beginTranscribing(), "transcribing");
    const seq = fsm.beginProcessingNewTurn();
    const ttsId = `turn-${i}`;
    assert.equal(fsm.canStartTtsForTurn(seq, ttsId), true);
    assert.equal(fsm.state, "assistant_speaking");
    // Listening resumes only once finishAssistantPlayback completes for the active utterance
    assert.equal(fsm.finishAssistantPlayback(ttsId), "listening");
  }
});
