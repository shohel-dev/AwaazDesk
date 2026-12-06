export type VoiceConversationState =
  | "idle"
  | "listening"
  | "user_speaking"
  | "transcribing"
  | "processing"
  | "assistant_speaking"
  | "interruption_detected"
  | "recovering"
  | "error";

export interface VadConfig {
  baseSpeechRms: number;
  doubleTalkMultiplier: number;
  noiseFloorMultiplier: number;
  speakerOnsetGuardMs: number;
  minBargeInDurationMs: number;
  minNormalSpeechDurationMs: number;
  syllableHangoverMs: number;
  endOfUtteranceSilenceMs: number;
  phoneEndOfUtteranceSilenceMs: number;
  phoneCollectionWindowMs: number;
}

export const DEFAULT_VAD_CONFIG: VadConfig = {
  baseSpeechRms: 0.014,
  doubleTalkMultiplier: 2.0,
  noiseFloorMultiplier: 3.2,
  speakerOnsetGuardMs: 120,
  minBargeInDurationMs: 150,
  minNormalSpeechDurationMs: 70,
  syllableHangoverMs: 130,
  endOfUtteranceSilenceMs: 750,
  phoneEndOfUtteranceSilenceMs: 2500,
  phoneCollectionWindowMs: 25000,
};

export interface AudioProcessingInfo {
  echoCancellation: boolean | null;
  noiseSuppression: boolean | null;
  autoGainControl: boolean | null;
  sampleRate: number | null;
}

export function getFullDuplexAudioConstraints(): MediaStreamConstraints {
  return {
    audio: {
      channelCount: 1,
      sampleRate: 16000,
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    },
  };
}

export function inspectAudioTrackProcessing(
  track: { getSettings?: () => MediaTrackSettings } | null | undefined
): AudioProcessingInfo {
  if (!track || typeof track.getSettings !== "function") {
    return {
      echoCancellation: null,
      noiseSuppression: null,
      autoGainControl: null,
      sampleRate: null,
    };
  }
  const s = track.getSettings() as MediaTrackSettings & {
    echoCancellation?: boolean;
    noiseSuppression?: boolean;
    autoGainControl?: boolean;
    sampleRate?: number;
  };
  return {
    echoCancellation: typeof s.echoCancellation === "boolean" ? s.echoCancellation : null,
    noiseSuppression: typeof s.noiseSuppression === "boolean" ? s.noiseSuppression : null,
    autoGainControl: typeof s.autoGainControl === "boolean" ? s.autoGainControl : null,
    sampleRate: typeof s.sampleRate === "number" ? s.sampleRate : null,
  };
}

export type VadDecisionKind =
  | "silence"
  | "background_noise"
  | "speaker_echo"
  | "speech_active"
  | "barge_in_confirmed"
  | "utterance_end";

export interface VadFrameEvaluation {
  kind: VadDecisionKind;
  rms: number;
  zcr: number;
  threshold: number;
  noiseFloor: number;
  speechDurationMs: number;
}

export function computeFrameStats(samples: Float32Array): { rms: number; zcr: number } {
  if (samples.length === 0) {
    return { rms: 0, zcr: 0 };
  }
  let sumSq = 0;
  let crossings = 0;
  let prev = samples[0] ?? 0;
  for (let i = 0; i < samples.length; i += 1) {
    const x = samples[i] ?? 0;
    sumSq += x * x;
    if (i > 0 && ((x >= 0 && prev < 0) || (x < 0 && prev >= 0))) {
      crossings += 1;
    }
    prev = x;
  }
  const rms = Math.sqrt(sumSq / samples.length);
  const zcr = samples.length > 1 ? crossings / (samples.length - 1) : 0;
  return { rms, zcr };
}

const BACKCHANNEL_TOKENS = new Set([
  "yes", "yeah", "yep", "ok", "okay", "hmm", "hm", "uh", "uh-huh", "mm",
  "right", "sure", "haan", "ha", "ji", "ho", "achha", "theek",
]);

export function classifyTranscriptUtterance(
  transcript: string,
  assistantSpeaking: boolean
): "acknowledgement" | "interruption" | "normal" {
  const cleaned = transcript.trim().toLowerCase();
  if (!cleaned) return "normal";
  if (!assistantSpeaking) return "normal";

  const words = cleaned.replace(/[.,!?।]/g, "").split(/\s+/).filter(Boolean);
  const explicitStopWords = new Set([
    "wait", "stop", "hold", "no", "nope", "actually", "sorry", "excuse",
    "ruk", "ruko", "sun", "suno", "थांबा", "नको", "नाही", "ऐका",
  ]);

  if (words.some((w) => explicitStopWords.has(w)) || cleaned.includes("?")) {
    return "interruption";
  }
  if (words.length === 1 && BACKCHANNEL_TOKENS.has(words[0])) {
    return "acknowledgement";
  }
  if (words.length <= 2 && words.every((w) => BACKCHANNEL_TOKENS.has(w))) {
    return "acknowledgement";
  }
  return "interruption";
}

export class VadInterruptionEngine {
  private readonly cfg: VadConfig;
  private noiseFloor: number;
  private observedPatientRms = 0;
  private speechStartMs: number | null = null;
  private lastSpeechMs: number | null = null;
  private utteranceStarted = false;
  private phoneCollectionMode = false;
  private phoneSilenceOverrideMs: number | null = null;

  constructor(config: Partial<VadConfig> = {}) {
    this.cfg = { ...DEFAULT_VAD_CONFIG, ...config };
    this.noiseFloor = 0.005;
  }

  setPhoneCollectionMode(enabled: boolean, silenceTimeoutMs?: number): void {
    this.phoneCollectionMode = enabled;
    this.phoneSilenceOverrideMs =
      enabled && typeof silenceTimeoutMs === "number" && silenceTimeoutMs > 0
        ? silenceTimeoutMs
        : null;
  }

  getActiveEndOfUtteranceSilenceMs(): number {
    if (!this.phoneCollectionMode) {
      return this.cfg.endOfUtteranceSilenceMs;
    }
    return this.phoneSilenceOverrideMs ?? this.cfg.phoneEndOfUtteranceSilenceMs;
  }

  resetTurn(): void {
    this.speechStartMs = null;
    this.lastSpeechMs = null;
    this.utteranceStarted = false;
  }

  evaluate(
    samples: Float32Array,
    nowMs: number,
    options: {
      assistantSpeaking: boolean;
      assistantPlaybackStartedAtMs?: number | null;
    }
  ): VadFrameEvaluation {
    const { rms, zcr } = computeFrameStats(samples);
    const adaptiveFloorThreshold = this.noiseFloor * this.cfg.noiseFloorMultiplier;
    const baseThresh = Math.max(this.cfg.baseSpeechRms, adaptiveFloorThreshold);
    const learnedDoubleTalk =
      this.observedPatientRms > 0
        ? Math.min(0.055, Math.max(baseThresh * this.cfg.doubleTalkMultiplier, this.observedPatientRms * 0.42))
        : baseThresh * this.cfg.doubleTalkMultiplier;
    const activeThresh = options.assistantSpeaking
      ? Math.max(learnedDoubleTalk, this.noiseFloor * 4.0)
      : baseThresh;

    const speechBandOk = zcr >= 0.015 && zcr <= 0.5;
    const isAboveBase = rms >= baseThresh;
    const isAboveActive = rms >= activeThresh;

    // Update ambient noise floor slowly during low non-speech frames
    if (!isAboveBase && !options.assistantSpeaking) {
      this.noiseFloor = Math.min(0.03, Math.max(0.002, this.noiseFloor * 0.92 + rms * 0.08));
    } else if (isAboveBase && speechBandOk && !options.assistantSpeaking) {
      this.observedPatientRms =
        this.observedPatientRms === 0 ? rms : this.observedPatientRms * 0.85 + rms * 0.15;
    }

    if (options.assistantSpeaking) {
      const onsetElapsed =
        options.assistantPlaybackStartedAtMs != null
          ? nowMs - options.assistantPlaybackStartedAtMs
          : this.cfg.speakerOnsetGuardMs;
      if (onsetElapsed < this.cfg.speakerOnsetGuardMs) {
        this.speechStartMs = null;
        return {
          kind: isAboveBase ? "speaker_echo" : "silence",
          rms,
          zcr,
          threshold: activeThresh,
          noiseFloor: this.noiseFloor,
          speechDurationMs: 0,
        };
      }

      if (!isAboveActive) {
        // Allow short inter-syllable dips inside hangover window without resetting onset timer
        if (
          this.speechStartMs !== null &&
          this.lastSpeechMs !== null &&
          nowMs - this.lastSpeechMs <= this.cfg.syllableHangoverMs
        ) {
          return {
            kind: "background_noise",
            rms,
            zcr,
            threshold: activeThresh,
            noiseFloor: this.noiseFloor,
            speechDurationMs: this.lastSpeechMs - this.speechStartMs,
          };
        }
        this.speechStartMs = null;
        this.lastSpeechMs = null;
        return {
          kind: isAboveBase ? "speaker_echo" : "silence",
          rms,
          zcr,
          threshold: activeThresh,
          noiseFloor: this.noiseFloor,
          speechDurationMs: 0,
        };
      }

      if (!speechBandOk) {
        this.speechStartMs = null;
        this.lastSpeechMs = null;
        return {
          kind: "background_noise",
          rms,
          zcr,
          threshold: activeThresh,
          noiseFloor: this.noiseFloor,
          speechDurationMs: 0,
        };
      }

      if (this.lastSpeechMs !== null && nowMs - this.lastSpeechMs > this.cfg.syllableHangoverMs) {
        this.speechStartMs = null;
      }
      if (this.speechStartMs === null) {
        this.speechStartMs = nowMs;
      }
      const duration = nowMs - this.speechStartMs;
      this.lastSpeechMs = nowMs;

      if (duration >= this.cfg.minBargeInDurationMs) {
        this.utteranceStarted = true;
        return {
          kind: "barge_in_confirmed",
          rms,
          zcr,
          threshold: activeThresh,
          noiseFloor: this.noiseFloor,
          speechDurationMs: duration,
        };
      }

      return {
        kind: "background_noise",
        rms,
        zcr,
        threshold: activeThresh,
        noiseFloor: this.noiseFloor,
        speechDurationMs: duration,
      };
    }

    // Normal listening / user_speaking path
    if (isAboveActive && speechBandOk) {
      if (this.lastSpeechMs !== null && nowMs - this.lastSpeechMs > this.cfg.syllableHangoverMs) {
        this.speechStartMs = null;
      }
      if (this.speechStartMs === null) {
        this.speechStartMs = nowMs;
      }
      this.lastSpeechMs = nowMs;
      const duration = nowMs - this.speechStartMs;
      if (duration >= this.cfg.minNormalSpeechDurationMs) {
        this.utteranceStarted = true;
        return {
          kind: "speech_active",
          rms,
          zcr,
          threshold: activeThresh,
          noiseFloor: this.noiseFloor,
          speechDurationMs: duration,
        };
      }
      return {
        kind: "background_noise",
        rms,
        zcr,
        threshold: activeThresh,
        noiseFloor: this.noiseFloor,
        speechDurationMs: duration,
      };
    }

    // Check end-of-utterance silence gap (extended to 2-3s during active phone collection without altering VAD gain)
    if (
      this.utteranceStarted &&
      this.lastSpeechMs !== null &&
      nowMs - this.lastSpeechMs >= this.getActiveEndOfUtteranceSilenceMs()
    ) {
      const duration = this.speechStartMs !== null ? this.lastSpeechMs - this.speechStartMs : 0;
      this.resetTurn();
      return {
        kind: "utterance_end",
        rms,
        zcr,
        threshold: activeThresh,
        noiseFloor: this.noiseFloor,
        speechDurationMs: duration,
      };
    }

    if (!this.utteranceStarted) {
      this.speechStartMs = null;
    }

    return {
      kind: isAboveActive ? "background_noise" : "silence",
      rms,
      zcr,
      threshold: activeThresh,
      noiseFloor: this.noiseFloor,
      speechDurationMs: 0,
    };
  }
}

export class FullDuplexStateMachine {
  state: VoiceConversationState = "idle";
  isPaused = false;
  conversationActive = false;
  userTurnSeq = 0;
  activeTtsId: string | null = null;
  cancelledTtsIds = new Set<string>();

  startConversation(): VoiceConversationState {
    this.conversationActive = true;
    this.isPaused = false;
    this.state = "listening";
    return this.state;
  }

  pauseListening(): VoiceConversationState {
    this.isPaused = true;
    if (this.activeTtsId) {
      this.cancelledTtsIds.add(this.activeTtsId);
      this.activeTtsId = null;
    }
    this.state = "idle";
    return this.state;
  }

  resumeListening(): VoiceConversationState {
    if (!this.conversationActive) {
      this.conversationActive = true;
    }
    this.isPaused = false;
    this.state = "listening";
    return this.state;
  }

  endConversation(): { cancelledTtsId: string | null; state: VoiceConversationState } {
    const cancelled = this.activeTtsId;
    if (cancelled) {
      this.cancelledTtsIds.add(cancelled);
    }
    this.activeTtsId = null;
    this.conversationActive = false;
    this.isPaused = false;
    this.state = "idle";
    return { cancelledTtsId: cancelled, state: this.state };
  }

  beginUserSpeech(): VoiceConversationState {
    if (this.isPaused) return this.state;
    this.state = "user_speaking";
    return this.state;
  }

  beginTranscribing(): VoiceConversationState {
    if (this.isPaused) return this.state;
    if (this.state === "user_speaking" || this.state === "listening") {
      this.state = "transcribing";
    }
    return this.state;
  }

  beginProcessingNewTurn(): number {
    this.userTurnSeq += 1;
    if (this.activeTtsId) {
      this.cancelledTtsIds.add(this.activeTtsId);
      this.activeTtsId = null;
    }
    this.state = "processing";
    return this.userTurnSeq;
  }

  canStartTtsForTurn(turnSeq: number, ttsId: string): boolean {
    if (this.isPaused) {
      return false;
    }
    if (turnSeq !== this.userTurnSeq) {
      return false;
    }
    if (this.cancelledTtsIds.has(ttsId)) {
      return false;
    }
    this.activeTtsId = ttsId;
    this.state = "assistant_speaking";
    return true;
  }

  detectInterruption(): { cancelledTtsId: string | null; state: VoiceConversationState } {
    if (this.state !== "assistant_speaking" && !this.activeTtsId) {
      return { cancelledTtsId: null, state: this.state };
    }
    const cancelled = this.activeTtsId;
    if (cancelled) {
      this.cancelledTtsIds.add(cancelled);
    }
    this.activeTtsId = null;
    this.state = "interruption_detected";
    return { cancelledTtsId: cancelled, state: this.state };
  }

  finishAssistantPlayback(ttsId: string): VoiceConversationState {
    if (this.activeTtsId === ttsId) {
      this.activeTtsId = null;
    }
    if (this.state === "assistant_speaking") {
      this.state = this.conversationActive && !this.isPaused ? "listening" : "idle";
    }
    return this.state;
  }

  enterRecovering(): VoiceConversationState {
    this.state = "recovering";
    return this.state;
  }

  enterError(): VoiceConversationState {
    if (this.activeTtsId) {
      this.cancelledTtsIds.add(this.activeTtsId);
      this.activeTtsId = null;
    }
    this.state = "error";
    return this.state;
  }
}

const PHONE_CONTROL_RE =
  /(galat|hatao|start again|reset|dobara|replace|last digit|aakhri|cancel|bye|haan|yes|nahi|no|isi number|same number)/i;

export class PhoneUtteranceAccumulator {
  private segments: string[] = [];
  private windowStartMs: number | null = null;

  startWindow(nowMs: number): void {
    if (this.windowStartMs === null) {
      this.windowStartMs = nowMs;
    }
  }

  resetWindow(): void {
    this.segments = [];
    this.windowStartMs = null;
  }

  clearBuffer(): void {
    this.segments = [];
  }

  appendSegment(text: string, nowMs: number): void {
    const cleaned = text.trim();
    if (!cleaned) return;
    this.startWindow(nowMs);
    this.segments.push(cleaned);
  }

  getCombinedText(): string {
    return this.segments.join(" ").trim();
  }

  shouldFlushImmediately(): boolean {
    const combined = this.getCombinedText();
    if (!combined) return false;
    if (PHONE_CONTROL_RE.test(combined)) return true;
    const rawDigits = combined.replace(/[^\d०-९]/g, "");
    return rawDigits.length >= 10;
  }

  withinCollectionWindow(
    nowMs: number,
    windowMs = DEFAULT_VAD_CONFIG.phoneCollectionWindowMs
  ): boolean {
    if (this.windowStartMs === null) return true;
    return nowMs - this.windowStartMs <= windowMs;
  }

  consume(): string {
    const combined = this.getCombinedText();
    this.segments = [];
    return combined;
  }
}
