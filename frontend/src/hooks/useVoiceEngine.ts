import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  API_BASE_URL,
  cancelBackendTts,
  fetchGlobalCapabilities,
  synthesizeSpeechStreamViaBackend,
  transcribeAudioViaBackend,
} from "../services/api";
import {
  buildAsrWebSocketUrl,
  downsampleFloat32ToPcm16,
  FinalTranscriptDeduplicator,
  verifyAudioPlaybackStopped,
} from "../utils/audioStreaming";
import {
  type AudioProcessingInfo,
  classifyTranscriptUtterance,
  FullDuplexStateMachine,
  getFullDuplexAudioConstraints,
  inspectAudioTrackProcessing,
  PhoneUtteranceAccumulator,
  VadInterruptionEngine,
  type VoiceConversationState,
} from "../utils/fullDuplexController";
import type {
  HinglishSttLocale,
  LanguageOptionId,
  PhoneCaptureState,
  ResponseLanguage,
} from "../types/voice";
import {
  getSpeechSynthesisTuning,
  normalizeRecognizedSpeech,
  prepareSpeechChunks,
  resolveRecognitionLocale,
  selectTtsVoice,
  type SpeechVoiceLike,
  type TtsVoiceSelection,
} from "../utils/voiceSupport";

interface SpeechRecognitionAlternativeLike {
  transcript: string;
  confidence: number;
}

interface SpeechRecognitionResultLike {
  isFinal: boolean;
  length: number;
  [index: number]: SpeechRecognitionAlternativeLike;
}

interface SpeechRecognitionEventLike extends Event {
  resultIndex: number;
  results: {
    length: number;
    [index: number]: SpeechRecognitionResultLike;
  };
}

interface SpeechRecognitionErrorEventLike extends Event {
  error: string;
  message?: string;
}

interface SpeechRecognitionLike extends EventTarget {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  maxAlternatives: number;
  onstart: (() => void) | null;
  onresult: ((event: SpeechRecognitionEventLike) => void) | null;
  onerror: ((event: SpeechRecognitionErrorEventLike) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
}

type SpeechRecognitionCtor = new () => SpeechRecognitionLike;

declare global {
  interface Window {
    SpeechRecognition?: SpeechRecognitionCtor;
    webkitSpeechRecognition?: SpeechRecognitionCtor;
  }
}

export type RecognitionStatus = "idle" | "listening" | "error" | "unsupported";

export type VoiceErrorKind =
  | "permission-denied"
  | "network-unavailable"
  | "recognition-failed"
  | "unsupported";

export interface VoiceErrorState {
  code: string;
  kind: VoiceErrorKind;
  message: string;
  isPermissionError: boolean;
}

function getRecognitionCtor(): SpeechRecognitionCtor | null {
  if (typeof window === "undefined") return null;
  return window.SpeechRecognition ?? window.webkitSpeechRecognition ?? null;
}

function mapSpeechError(errorCode: string): VoiceErrorState {
  switch (errorCode) {
    case "not-allowed":
    case "service-not-allowed":
      return {
        code: errorCode,
        kind: "permission-denied",
        isPermissionError: true,
        message:
          "Microphone permission was denied. Allow microphone access in your browser settings, tap Retry, or use the typed input below.",
      };
    case "audio-capture":
      return {
        code: errorCode,
        kind: "recognition-failed",
        isPermissionError: false,
        message:
          "No microphone was detected on this device. Connect a microphone or type your message below.",
      };
    case "no-speech":
      return {
        code: errorCode,
        kind: "recognition-failed",
        isPermissionError: false,
        message:
          "No speech was heard before timeout. Tap Retry Microphone and speak clearly, or type below.",
      };
    case "network":
      return {
        code: errorCode,
        kind: "network-unavailable",
        isPermissionError: false,
        message:
          "Browser speech-to-text network service is unavailable right now. Please tap Retry or use typed input below.",
      };
    default:
      return {
        code: errorCode,
        kind: "recognition-failed",
        isPermissionError: false,
        message: `Speech recognition failed (${errorCode}). Tap Retry or use typed input.`,
      };
  }
}

export function useVoiceEngine({
  sessionId,
  languageOption,
  hinglishLocale = "hi-IN",
  phoneCaptureState = null,
  onFinalTranscript,
}: {
  sessionId?: string;
  languageOption: LanguageOptionId;
  hinglishLocale?: HinglishSttLocale;
  phoneCaptureState?: PhoneCaptureState | null;
  onFinalTranscript: (transcript: string, rawTranscript: string) => void;
}) {
  const [backendAsrActive, setBackendAsrActive] = useState(false);
  const [backendTtsActive, setBackendTtsActive] = useState(false);

  const mediaRecorderSupported =
    typeof navigator !== "undefined" &&
    Boolean(navigator.mediaDevices?.getUserMedia) &&
    typeof MediaRecorder !== "undefined";
  const webSpeechSupported = Boolean(getRecognitionCtor());
  const recognitionSupported =
    webSpeechSupported || (backendAsrActive && mediaRecorderSupported);
  const synthesisSupported =
    (typeof window !== "undefined" && "speechSynthesis" in window) ||
    backendTtsActive;

  const [status, setStatus] = useState<RecognitionStatus>(
    webSpeechSupported ? "idle" : "unsupported"
  );
  const [liveTranscript, setLiveTranscript] = useState("");
  const [lastRecognizedText, setLastRecognizedText] = useState("");
  const [rawRecognizedText, setRawRecognizedText] = useState("");
  const [error, setError] = useState<VoiceErrorState | null>(null);
  const [isSpeaking, setIsSpeaking] = useState(false);
  const [speechMuted, setSpeechMuted] = useState(false);
  const [voices, setVoices] = useState<SpeechSynthesisVoice[]>(() =>
    typeof window !== "undefined" && "speechSynthesis" in window
      ? window.speechSynthesis.getVoices()
      : []
  );
  const [ttsStatus, setTtsStatus] = useState<TtsVoiceSelection | null>(null);
  const [conversationState, setConversationState] =
    useState<VoiceConversationState>("idle");
  const [conversationActive, setConversationActive] = useState(false);
  const [isPaused, setIsPaused] = useState(false);
  const [micStreamActive, setMicStreamActive] = useState(false);
  const [audioProcessingInfo, setAudioProcessingInfo] =
    useState<AudioProcessingInfo | null>(null);
  const [voiceMetrics, setVoiceMetrics] = useState<{
    firstPartialMs: number | null;
    finalTranscriptMs: number | null;
    ttsFirstChunkMs: number | null;
    interruptionLatencyMs: number | null;
    vadDetectionLatencyMs: number | null;
    falseInterruptionRejectedCount: number;
    echoFramesSuppressedCount: number;
    reconnectCount: number;
    bargeInVerified: boolean;
  }>({
    firstPartialMs: null,
    finalTranscriptMs: null,
    ttsFirstChunkMs: null,
    interruptionLatencyMs: null,
    vadDetectionLatencyMs: null,
    falseInterruptionRejectedCount: 0,
    echoFramesSuppressedCount: 0,
    reconnectCount: 0,
    bargeInVerified: false,
  });

  const stateMachineRef = useRef(new FullDuplexStateMachine());
  const vadEngineRef = useRef(new VadInterruptionEngine());
  const handsFreeActiveRef = useRef(false);
  const assistantPlaybackStartedAtRef = useRef<number | null>(null);
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const scriptNodeRef = useRef<ScriptProcessorNode | null>(null);
  const dedupRef = useRef(new FinalTranscriptDeduplicator());
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const mediaChunksRef = useRef<BlobPart[]>([]);
  const ttsAbortRef = useRef<AbortController | null>(null);
  const audioElRef = useRef<HTMLAudioElement | null>(null);
  const audioUrlRef = useRef<string | null>(null);
  const activeUtteranceRef = useRef<SpeechSynthesisUtterance | null>(null);
  const activeTtsIdRef = useRef<string | undefined>(undefined);
  const isSpeakingRef = useRef(false);
  const finalBufferRef = useRef("");
  const hadFatalErrorRef = useRef(false);
  const manualStopRef = useRef(false);
  const speechRunIdRef = useRef(0);
  const lockedHinglishVoiceRef = useRef<string | undefined>(undefined);
  const endAfterPlaybackRef = useRef(false);
  const phoneCaptureActiveRef = useRef(false);
  const phoneCaptureConfirmingRef = useRef(false);
  const phoneSilenceMsRef = useRef(2500);
  const phoneWindowMsRef = useRef(25000);
  const phoneAccRef = useRef(new PhoneUtteranceAccumulator());
  const phoneFlushTimerRef = useRef<number | null>(null);
  const asrTimeoutTimerRef = useRef<number | null>(null);
  const reconnectTimerRef = useRef<number | null>(null);
  const latestPartialRef = useRef("");
  const [voicePipelineEvents, setVoicePipelineEvents] = useState<string[]>([]);
  const onFinalRef = useRef(onFinalTranscript);
  onFinalRef.current = onFinalTranscript;
  const startBrowserRecognitionRef = useRef<() => void>(() => {});
  const openSarvamSocketRef = useRef<() => void>(() => {});
  const releaseAudioHardwareRef = useRef<(sendTurnEnd?: boolean) => void>(() => {});

  const emitVoiceEvent = useCallback((eventName: string, detail?: string) => {
    const entry = detail ? `${eventName}: ${detail}` : eventName;
    if (typeof console !== "undefined" && typeof console.debug === "function") {
      console.debug("[AwaazDesk Voice]", entry);
    }
    setVoicePipelineEvents((prev) => [...prev.slice(-14), entry]);
  }, []);

  const clearAsrWatchdogs = useCallback(() => {
    if (asrTimeoutTimerRef.current !== null && typeof window !== "undefined") {
      window.clearTimeout(asrTimeoutTimerRef.current);
      asrTimeoutTimerRef.current = null;
    }
    if (reconnectTimerRef.current !== null && typeof window !== "undefined") {
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
  }, []);

  const syncMachineState = useCallback(() => {
    const m = stateMachineRef.current;
    setConversationState(m.state);
    setConversationActive(m.conversationActive);
    setIsPaused(m.isPaused);
    handsFreeActiveRef.current = m.conversationActive && !m.isPaused;
  }, []);

  const clearPhoneFlushTimer = useCallback(() => {
    if (phoneFlushTimerRef.current !== null && typeof window !== "undefined") {
      window.clearTimeout(phoneFlushTimerRef.current);
      phoneFlushTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    const activeCollecting = Boolean(
      phoneCaptureState?.active && !phoneCaptureState.awaiting_confirmation
    );
    const activeConfirming = Boolean(
      phoneCaptureState?.active && phoneCaptureState.awaiting_confirmation
    );
    phoneCaptureActiveRef.current = activeCollecting;
    phoneCaptureConfirmingRef.current = activeConfirming;
    phoneSilenceMsRef.current =
      phoneCaptureState?.listening_silence_timeout_ms ?? 2500;
    phoneWindowMsRef.current = phoneCaptureState?.collection_window_ms ?? 25000;
    vadEngineRef.current.setPhoneCollectionMode(
      activeCollecting,
      phoneSilenceMsRef.current
    );
    if (!phoneCaptureState?.active) {
      clearPhoneFlushTimer();
      phoneAccRef.current.resetWindow();
    } else if (activeCollecting) {
      phoneAccRef.current.startWindow(performance.now());
    }
  }, [clearPhoneFlushTimer, phoneCaptureState]);

  useEffect(() => {
    let cancelled = false;
    fetchGlobalCapabilities()
      .then((caps) => {
        if (cancelled) return;
        const asrOn =
          caps.providers.asr.provider === "sarvam-saaras" &&
          Boolean(caps.providers.asr.configured);
        const ttsOn =
          caps.providers.tts.provider === "sarvam-bulbul-v4-flash" &&
          Boolean(caps.providers.tts.configured);
        setBackendAsrActive(asrOn);
        setBackendTtsActive(ttsOn);
        if (asrOn && mediaRecorderSupported) {
          setStatus((prev) => (prev === "unsupported" ? "idle" : prev));
        }
      })
      .catch(() => {
        // Ignore; stay cleanly in browser Web Speech mode
      });
    return () => {
      cancelled = true;
    };
  }, [mediaRecorderSupported]);

  const refreshVoices = useCallback(() => {
    if (typeof window === "undefined" || !("speechSynthesis" in window)) return;
    setVoices(window.speechSynthesis.getVoices());
  }, []);

  // Subscribe to async browser SpeechSynthesis voice list updates
  useEffect(() => {
    if (typeof window === "undefined" || !("speechSynthesis" in window)) return;
    refreshVoices();
    window.speechSynthesis.addEventListener?.("voiceschanged", refreshVoices);
    return () => {
      window.speechSynthesis.removeEventListener?.("voiceschanged", refreshVoices);
    };
  }, [refreshVoices]);

  const previewTtsStatus = useMemo(() => {
    const mappedLang: ResponseLanguage =
      languageOption === "mr-IN"
        ? "Marathi"
        : languageOption === "hi-IN"
          ? "Hindi"
          : languageOption === "hinglish"
            ? "Hinglish"
            : "English";
    if (backendTtsActive) {
      const targetLang = languageOption === "hinglish" ? "hi-IN" : languageOption;
      return {
        status: "matched" as const,
        voice: {
          name: "Sarvam Bulbul v4 Flash (Backend Audio)",
          lang: targetLang,
          localService: false,
        },
        targetLang,
        reason: "Backend Sarvam Bulbul streaming audio active.",
        installedVoiceCount: voices.length,
        installedLangsSummary: "Sarvam Bulbul v4 Flash (11 langs via backend)",
      };
    }
    return selectTtsVoice(
      voices,
      mappedLang,
      undefined,
      mappedLang === "Hinglish" ? lockedHinglishVoiceRef.current : undefined
    );
  }, [backendTtsActive, languageOption, voices]);

  isSpeakingRef.current = isSpeaking;

  const cleanupBackendAudio = useCallback((): boolean => {
    if (ttsAbortRef.current) {
      ttsAbortRef.current.abort();
      ttsAbortRef.current = null;
    }
    let playbackVerifiedStopped = true;
    if (audioElRef.current) {
      // Detach handlers before clearing src so Chrome does not emit spurious onerror after onended.
      audioElRef.current.onplay = null;
      audioElRef.current.onended = null;
      audioElRef.current.onerror = null;
      audioElRef.current.pause();
      playbackVerifiedStopped = verifyAudioPlaybackStopped(audioElRef.current);
      audioElRef.current.currentTime = 0;
      audioElRef.current.src = "";
      audioElRef.current = null;
    }
    if (audioUrlRef.current) {
      URL.revokeObjectURL(audioUrlRef.current);
      audioUrlRef.current = null;
    }
    return playbackVerifiedStopped;
  }, []);

  const stopSpeaking = useCallback(() => {
    const interruptStart = performance.now();
    const wasSpeaking =
      isSpeakingRef.current || Boolean(audioElRef.current) || Boolean(ttsAbortRef.current);
    const { cancelledTtsId } = stateMachineRef.current.detectInterruption();
    const interruptedTtsId = cancelledTtsId ?? activeTtsIdRef.current;
    speechRunIdRef.current += 1;
    activeTtsIdRef.current = undefined;
    activeUtteranceRef.current = null;
    assistantPlaybackStartedAtRef.current = null;
    const playbackStopped = cleanupBackendAudio();
    if (backendTtsActive && sessionId) {
      void cancelBackendTts(sessionId, interruptedTtsId);
    }
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }
    isSpeakingRef.current = false;
    setIsSpeaking(false);
    if (handsFreeActiveRef.current) {
      stateMachineRef.current.beginUserSpeech();
    }
    syncMachineState();
    if (wasSpeaking) {
      const elapsed = Math.round((performance.now() - interruptStart) * 10) / 10;
      setVoiceMetrics((prev) => ({
        ...prev,
        interruptionLatencyMs: elapsed,
        bargeInVerified: playbackStopped,
      }));
    }
  }, [backendTtsActive, cleanupBackendAudio, sessionId, syncMachineState]);

  const speakWithBrowserFallback = useCallback(
    (
      text: string,
      responseLanguage: ResponseLanguage,
      runId: number,
      ttsId: string,
      intent?: string
    ) => {
      const resetTurnAfterBrowserExit = (completed: boolean) => {
        if (runId !== speechRunIdRef.current) return;
        activeUtteranceRef.current = null;
        isSpeakingRef.current = false;
        assistantPlaybackStartedAtRef.current = null;
        setIsSpeaking(false);
        if (completed) {
          emitVoiceEvent("tts_playback_completed", "browser");
        }
        stateMachineRef.current.finishAssistantPlayback(ttsId);
        if (endAfterPlaybackRef.current) {
          endAfterPlaybackRef.current = false;
          stateMachineRef.current.endConversation();
          syncMachineState();
          releaseAudioHardwareRef.current(false);
          setStatus("idle");
          return;
        }
        syncMachineState();
        if (handsFreeActiveRef.current) {
          emitVoiceEvent("listening_restarted", "after_tts");
        }
      };

      if (typeof window === "undefined" || !("speechSynthesis" in window)) {
        emitVoiceEvent("tts_playback_error", "browser_speech_unavailable");
        resetTurnAfterBrowserExit(false);
        return;
      }
      window.speechSynthesis.cancel();

      const liveVoices = window.speechSynthesis.getVoices();
      const pool: SpeechVoiceLike[] = liveVoices.length > 0 ? liveVoices : voices;
      const selection = selectTtsVoice(
        pool,
        responseLanguage,
        text,
        responseLanguage === "Hinglish" ? lockedHinglishVoiceRef.current : undefined
      );
      if (responseLanguage === "Hinglish" && selection.voice && !lockedHinglishVoiceRef.current) {
        lockedHinglishVoiceRef.current = selection.voice.name;
      }
      setTtsStatus(selection);

      // Never speak Marathi or Hindi responses with an English voice when missing
      if (selection.status === "unavailable" || !selection.voice) {
        emitVoiceEvent("tts_playback_error", `voice_unavailable:${responseLanguage}`);
        resetTurnAfterBrowserExit(false);
        return;
      }

      const chunks = prepareSpeechChunks(text, responseLanguage);
      if (chunks.length === 0) {
        resetTurnAfterBrowserExit(false);
        return;
      }

      const matchedVoice = liveVoices.find(
        (v) => v.name === selection.voice?.name && v.lang === selection.voice?.lang
      );
      const langTag = matchedVoice ? matchedVoice.lang : selection.targetLang;
      const tuning = getSpeechSynthesisTuning(langTag, text, intent);

      // Pause Web SpeechRecognition during browser TTS output to avoid self-echo STT collisions;
      // the concurrent AEC + VAD PCM loop remains active for hands-free barge-in.
      if (recognitionRef.current && handsFreeActiveRef.current) {
        manualStopRef.current = true;
        recognitionRef.current.abort();
        recognitionRef.current = null;
      }

      let finishedTurn = false;
      const finishTurnPlayback = (completed = true) => {
        if (finishedTurn || runId !== speechRunIdRef.current) return;
        finishedTurn = true;
        resetTurnAfterBrowserExit(completed);
        const keepPhoneMicOpen =
          (phoneCaptureActiveRef.current || phoneCaptureConfirmingRef.current) &&
          phoneAccRef.current.withinCollectionWindow(
            performance.now(),
            phoneWindowMsRef.current
          );
        if ((handsFreeActiveRef.current || keepPhoneMicOpen) && !isSpeakingRef.current && !backendAsrActive) {
          window.setTimeout(() => {
            if (
              (handsFreeActiveRef.current ||
                phoneCaptureActiveRef.current ||
                phoneCaptureConfirmingRef.current) &&
              !isSpeakingRef.current
            ) {
              startBrowserRecognitionRef.current();
            }
          }, 120);
        }
      };

      const speakChunkAt = (index: number) => {
        if (runId !== speechRunIdRef.current) return;
        if (index >= chunks.length) {
          finishTurnPlayback(true);
          return;
        }
        const utterance = new SpeechSynthesisUtterance(chunks[index]);
        // Retain reference across async callbacks so Chromium does not GC long utterances mid-speech.
        activeUtteranceRef.current = utterance;
        if (matchedVoice) {
          utterance.voice = matchedVoice;
          utterance.lang = matchedVoice.lang;
        } else {
          utterance.lang = selection.targetLang;
        }
        utterance.rate = tuning.rate;
        utterance.pitch = tuning.pitch;

        utterance.onstart = () => {
          if (runId === speechRunIdRef.current) {
            if (assistantPlaybackStartedAtRef.current === null) {
              assistantPlaybackStartedAtRef.current = performance.now();
              emitVoiceEvent("tts_playback_started", "browser");
            }
            isSpeakingRef.current = true;
            setIsSpeaking(true);
          }
        };
        utterance.onend = () => {
          if (runId !== speechRunIdRef.current) return;
          if (index + 1 < chunks.length) {
            window.setTimeout(() => speakChunkAt(index + 1), tuning.pauseAfterMs);
          } else {
            finishTurnPlayback(true);
          }
        };
        utterance.onerror = () => {
          if (runId === speechRunIdRef.current) {
            emitVoiceEvent("tts_playback_error", "browser_utterance_error");
            finishTurnPlayback(false);
          }
        };

        window.speechSynthesis.speak(utterance);
      };

      speakChunkAt(0);
    },
    [backendAsrActive, emitVoiceEvent, syncMachineState, voices]
  );

  const notifyProcessingStart = useCallback((): number => {
    const seq = stateMachineRef.current.beginProcessingNewTurn();
    syncMachineState();
    return seq;
  }, [syncMachineState]);

  const speak = useCallback(
    (
      text: string,
      responseLanguage: ResponseLanguage,
      turnSeq?: number,
      intent?: string,
      endAfterPlayback = false
    ) => {
      speechRunIdRef.current += 1;
      const runId = speechRunIdRef.current;
      const ttsId = `${sessionId || "awz"}-tts-${runId}`;
      const effectiveTurnSeq = turnSeq ?? stateMachineRef.current.userTurnSeq;
      endAfterPlaybackRef.current = endAfterPlayback;

      cleanupBackendAudio();
      activeUtteranceRef.current = null;
      if (typeof window !== "undefined" && "speechSynthesis" in window) {
        window.speechSynthesis.cancel();
      }

      if (speechMuted || !text.trim()) {
        stateMachineRef.current.finishAssistantPlayback(ttsId);
        if (handsFreeActiveRef.current) {
          stateMachineRef.current.resumeListening();
          emitVoiceEvent("listening_restarted", "muted");
        }
        syncMachineState();
        setIsSpeaking(false);
        return;
      }

      if (!stateMachineRef.current.canStartTtsForTurn(effectiveTurnSeq, ttsId)) {
        return;
      }
      syncMachineState();

      if (!backendTtsActive) {
        speakWithBrowserFallback(text, responseLanguage, runId, ttsId, intent);
        return;
      }

      const controller = new AbortController();
      activeTtsIdRef.current = ttsId;
      ttsAbortRef.current = controller;
      // Only start timing playback onset once audio.onplay actually begins outputting sound.
      assistantPlaybackStartedAtRef.current = null;
      isSpeakingRef.current = true;
      setIsSpeaking(true);

      const bcp47 =
        responseLanguage === "Marathi"
          ? "mr-IN"
          : responseLanguage === "Hindi" || responseLanguage === "Hinglish"
            ? "hi-IN"
            : "en-IN";

      setTtsStatus({
        status: "matched",
        voice: {
          name: "Sarvam Bulbul v4 Flash",
          lang: bcp47,
          localService: false,
        },
        targetLang: bcp47,
        reason: `Streaming Sarvam Bulbul TTS (${bcp47}).`,
        installedVoiceCount: voices.length,
        installedLangsSummary: "Sarvam Bulbul v4 Flash",
      });

      let backendPlaybackSettled = false;
      const finishBackendPlayback = (completedNormally = true) => {
        if (backendPlaybackSettled || runId !== speechRunIdRef.current) return;
        backendPlaybackSettled = true;
        cleanupBackendAudio();
        activeTtsIdRef.current = undefined;
        assistantPlaybackStartedAtRef.current = null;
        isSpeakingRef.current = false;
        setIsSpeaking(false);
        if (completedNormally) {
          emitVoiceEvent("tts_playback_completed", bcp47);
        }
        stateMachineRef.current.finishAssistantPlayback(ttsId);
        if (endAfterPlaybackRef.current) {
          endAfterPlaybackRef.current = false;
          stateMachineRef.current.endConversation();
          syncMachineState();
          releaseAudioHardwareRef.current(false);
          setStatus("idle");
          return;
        }
        syncMachineState();
        if (handsFreeActiveRef.current) {
          emitVoiceEvent("listening_restarted", "after_tts");
          if (backendAsrActive && (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN)) {
            openSarvamSocketRef.current();
          }
        }
      };

      const handlePlaybackFailure = (reason: string) => {
        if (backendPlaybackSettled || runId !== speechRunIdRef.current) return;
        backendPlaybackSettled = true;
        emitVoiceEvent("tts_playback_error", reason);
        cleanupBackendAudio();
        console.warn(`Sarvam TTS playback issue (${reason}); attempting browser speech fallback.`);
        speakWithBrowserFallback(text, responseLanguage, runId, ttsId, intent);
      };

      void synthesizeSpeechStreamViaBackend({
        text,
        language: bcp47,
        sessionId,
        ttsId,
        intent,
        signal: controller.signal,
      })
        .then((res) => {
          if (runId !== speechRunIdRef.current) {
            return;
          }
          if (!res || res.blob.size === 0) {
            handlePlaybackFailure("empty_audio_stream");
            return;
          }
          setVoiceMetrics((prev) => ({
            ...prev,
            ttsFirstChunkMs: res.firstChunkMs,
          }));
          const objectUrl = URL.createObjectURL(res.blob);
          audioUrlRef.current = objectUrl;
          const audio = new Audio(objectUrl);
          audioElRef.current = audio;
          audio.onplay = () => {
            if (runId !== speechRunIdRef.current) return;
            assistantPlaybackStartedAtRef.current = performance.now();
            emitVoiceEvent("tts_playback_started", bcp47);
          };
          audio.onended = () => finishBackendPlayback(true);
          audio.onerror = () => handlePlaybackFailure("media_element_error");
          void audio.play().catch((playErr) => {
            const msg = playErr instanceof Error ? playErr.message : "play_rejected";
            handlePlaybackFailure(msg);
          });
        })
        .catch((err) => {
          if (controller.signal.aborted || runId !== speechRunIdRef.current) {
            return;
          }
          const detail = err instanceof Error ? err.message : "stream_request_failed";
          emitVoiceEvent("tts_playback_error", detail);
          console.warn("Sarvam TTS stream failed, falling back:", err);
          speakWithBrowserFallback(text, responseLanguage, runId, ttsId, intent);
        });
    },
    [
      backendAsrActive,
      backendTtsActive,
      cleanupBackendAudio,
      emitVoiceEvent,
      sessionId,
      speakWithBrowserFallback,
      speechMuted,
      syncMachineState,
      voices.length,
    ]
  );

  const releaseAudioHardware = useCallback((sendTurnEnd = false) => {
    clearAsrWatchdogs();
    latestPartialRef.current = "";
    if (scriptNodeRef.current) {
      scriptNodeRef.current.disconnect();
      scriptNodeRef.current.onaudioprocess = null;
      scriptNodeRef.current = null;
    }
    if (audioCtxRef.current) {
      void audioCtxRef.current.close().catch(() => {});
      audioCtxRef.current = null;
    }
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
      try {
        mediaRecorderRef.current.stop();
      } catch {
        // Ignore stop errors during cleanup
      }
      mediaRecorderRef.current = null;
    }
    mediaStreamRef.current?.getTracks().forEach((t) => t.stop());
    mediaStreamRef.current = null;
    setMicStreamActive(false);
    setAudioProcessingInfo(null);

    if (wsRef.current) {
      if (sendTurnEnd && wsRef.current.readyState === WebSocket.OPEN) {
        try {
          wsRef.current.send(JSON.stringify({ type: "end" }));
        } catch {
          // Ignore send failure during shutdown
        }
      }
      if (!sendTurnEnd) {
        wsRef.current.close();
        wsRef.current = null;
      }
    }
    if (recognitionRef.current) {
      manualStopRef.current = true;
      recognitionRef.current.abort();
      recognitionRef.current = null;
    }
  }, []);

  releaseAudioHardwareRef.current = releaseAudioHardware;

  const stopRealtimeStreaming = useCallback(
    (sendTurnEnd = true) => {
      if (sendTurnEnd && handsFreeActiveRef.current) {
        // Keep both mic hardware and the persistent Sarvam WS alive in hands-free mode
        // (sending {"type": "end"} triggers session.end on Sarvam).
        return;
      }
      releaseAudioHardware(sendTurnEnd);
    },
    [releaseAudioHardware]
  );

  const stopListening = useCallback(() => {
    manualStopRef.current = true;
    if (wsRef.current) {
      if (!handsFreeActiveRef.current && wsRef.current.readyState === WebSocket.OPEN) {
        try {
          // Send short silence pad so Sarvam server-side VAD flushes final immediately on manual stop
          const silencePad = new Int16Array(8000);
          wsRef.current.send(silencePad.buffer);
        } catch {
          // Ignore send errors on shutdown
        }
      }
      stopRealtimeStreaming(true);
    }
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
      mediaRecorderRef.current.stop();
    }
    recognitionRef.current?.stop();
  }, [stopRealtimeStreaming]);

  const startMediaRecorderListening = useCallback(async () => {
    stopSpeaking();
    setError(null);
    setLiveTranscript("Listening via Sarvam Saaras mic capture...");
    setLastRecognizedText("");
    setRawRecognizedText("");
    mediaChunksRef.current = [];
    manualStopRef.current = false;

    try {
      const stream = await navigator.mediaDevices.getUserMedia(
        getFullDuplexAudioConstraints()
      );
      mediaStreamRef.current = stream;
      setMicStreamActive(true);
      setAudioProcessingInfo(inspectAudioTrackProcessing(stream.getAudioTracks()[0]));
      const recorder = new MediaRecorder(stream);
      mediaRecorderRef.current = recorder;

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) {
          mediaChunksRef.current.push(ev.data);
        }
      };

      recorder.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        mediaStreamRef.current = null;
        setMicStreamActive(false);
        mediaRecorderRef.current = null;
        const mime = recorder.mimeType || "audio/webm";
        const audioBlob = new Blob(mediaChunksRef.current, { type: mime });
        mediaChunksRef.current = [];

        if (audioBlob.size === 0) {
          setStatus("idle");
          setLiveTranscript("");
          return;
        }

        setLiveTranscript("Transcribing with Sarvam Saaras ASR...");
        const reader = new FileReader();
        reader.onloadend = () => {
          const dataUrl = typeof reader.result === "string" ? reader.result : "";
          const base64 = dataUrl.includes(",") ? dataUrl.split(",")[1] : dataUrl;
          void transcribeAudioViaBackend({
            audioBase64: base64,
            filename: mime.includes("wav") ? "recording.wav" : "recording.webm",
            contentType: mime,
            languageCode: languageOption,
            mode: languageOption === "hinglish" ? "codemix" : undefined,
            sessionId,
          })
            .then((res) => {
              const captured = res.transcript.trim();
              setStatus("idle");
              setLiveTranscript("");
              if (!captured) {
                setError({
                  code: "empty-transcript",
                  kind: "recognition-failed",
                  isPermissionError: false,
                  message:
                    "No speech transcript returned by Sarvam ASR. Please speak again or use typed input.",
                });
                return;
              }
              const normalized = normalizeRecognizedSpeech(captured, languageOption);
              setRawRecognizedText(captured);
              setLastRecognizedText(normalized || captured);
              onFinalRef.current(normalized || captured, captured);
            })
            .catch((err) => {
              setStatus("error");
              setLiveTranscript("");
              stateMachineRef.current.enterError();
              syncMachineState();
              setError({
                code: "sarvam-asr-error",
                kind: "network-unavailable",
                isPermissionError: false,
                message:
                  err instanceof Error
                    ? err.message
                    : "Sarvam ASR transcription failed. You can type below instead.",
              });
            });
        };
        reader.readAsDataURL(audioBlob);
      };

      recorder.start();
      setStatus("listening");
    } catch (err) {
      setStatus("error");
      setLiveTranscript("");
      setMicStreamActive(false);
      stateMachineRef.current.enterError();
      syncMachineState();
      setError({
        code: "mic-error",
        kind: "permission-denied",
        isPermissionError: true,
        message:
          err instanceof Error
            ? `Microphone access failed: ${err.message}`
            : "Microphone permission was denied.",
      });
    }
  }, [languageOption, sessionId, stopSpeaking, syncMachineState]);

  const attachContinuousVadMonitor = useCallback(
    (stream: MediaStream, _activeWs?: WebSocket | null) => {
      void _activeWs;
      const AudioCtx =
        window.AudioContext ||
        (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
      if (!AudioCtx) return;
      if (audioCtxRef.current) {
        void audioCtxRef.current.close().catch(() => {});
        audioCtxRef.current = null;
      }
      if (scriptNodeRef.current) {
        scriptNodeRef.current.disconnect();
        scriptNodeRef.current.onaudioprocess = null;
        scriptNodeRef.current = null;
      }

      const ctx = new AudioCtx();
      audioCtxRef.current = ctx;
      const source = ctx.createMediaStreamSource(stream);
      const processor = ctx.createScriptProcessor(2048, 1, 1);
      const silentSink = ctx.createGain();
      silentSink.gain.value = 0;
      scriptNodeRef.current = processor;
      vadEngineRef.current.resetTurn();

      processor.onaudioprocess = (ev) => {
        const samples = ev.inputBuffer.getChannelData(0);
        const evalRes = vadEngineRef.current.evaluate(samples, performance.now(), {
          assistantSpeaking: isSpeakingRef.current,
          assistantPlaybackStartedAtMs: assistantPlaybackStartedAtRef.current,
        });

        if (evalRes.kind === "speaker_echo" && isSpeakingRef.current) {
          setVoiceMetrics((prev) => ({
            ...prev,
            echoFramesSuppressedCount: prev.echoFramesSuppressedCount + 1,
          }));
        } else if (evalRes.kind === "background_noise" && isSpeakingRef.current) {
          setVoiceMetrics((prev) => ({
            ...prev,
            falseInterruptionRejectedCount: prev.falseInterruptionRejectedCount + 1,
          }));
        } else if (evalRes.kind === "barge_in_confirmed" && isSpeakingRef.current) {
          const playbackAgeMs =
            assistantPlaybackStartedAtRef.current !== null
              ? performance.now() - assistantPlaybackStartedAtRef.current
              : -1;
          const isAudioOutputActive =
            playbackAgeMs >= 450 &&
            (!backendTtsActive || Boolean(audioElRef.current && !audioElRef.current.paused));
          if (isAudioOutputActive) {
            setVoiceMetrics((prev) => ({
              ...prev,
              vadDetectionLatencyMs: Math.round(evalRes.speechDurationMs),
            }));
            stopSpeaking();
            if (!backendAsrActive && handsFreeActiveRef.current) {
              startBrowserRecognitionRef.current();
            }
          } else {
            setVoiceMetrics((prev) => ({
              ...prev,
              falseInterruptionRejectedCount: prev.falseInterruptionRejectedCount + 1,
            }));
          }
        } else if (
          evalRes.kind === "speech_active" &&
          !isSpeakingRef.current &&
          stateMachineRef.current.state === "listening"
        ) {
          latestPartialRef.current = "";
          clearAsrWatchdogs();
          stateMachineRef.current.beginUserSpeech();
          syncMachineState();
          emitVoiceEvent("speech_detected");
        } else if (evalRes.kind === "utterance_end") {
          emitVoiceEvent("speech_ended");
          if (backendAsrActive && !handsFreeActiveRef.current) {
            const sock = wsRef.current;
            if (sock && sock.readyState === WebSocket.OPEN) {
              try {
                sock.send(JSON.stringify({ type: "end" }));
              } catch {
                // Ignore flush errors
              }
            }
          }
          if (
            handsFreeActiveRef.current &&
            !isSpeakingRef.current &&
            stateMachineRef.current.state === "user_speaking"
          ) {
            stateMachineRef.current.beginTranscribing();
            syncMachineState();
            emitVoiceEvent("transcription_started");
            clearAsrWatchdogs();
            asrTimeoutTimerRef.current = window.setTimeout(() => {
              asrTimeoutTimerRef.current = null;
              const fallbackPartial = latestPartialRef.current.trim();
              latestPartialRef.current = "";
              if (fallbackPartial && !phoneCaptureActiveRef.current) {
                const dedupKey = `partial-timeout-${Date.now()}`;
                if (dedupRef.current.shouldProcess(fallbackPartial, true, dedupKey)) {
                  const normalized = normalizeRecognizedSpeech(fallbackPartial, languageOption);
                  const textToSend = normalized || fallbackPartial;
                  setRawRecognizedText(textToSend);
                  setLastRecognizedText(textToSend);
                  setLiveTranscript("");
                  emitVoiceEvent(
                    "transcription_received",
                    `${textToSend.length} chars (partial fallback)`
                  );
                  stateMachineRef.current.beginProcessingNewTurn();
                  syncMachineState();
                  onFinalRef.current(textToSend, fallbackPartial);
                  return;
                }
              }
              if (
                stateMachineRef.current.state === "transcribing" ||
                stateMachineRef.current.state === "user_speaking"
              ) {
                stateMachineRef.current.resumeListening();
                syncMachineState();
                setLiveTranscript("Didn't catch that clearly — please speak again.");
                emitVoiceEvent("listening_restarted", "asr_timeout_recovery");
              }
            }, 4500);
          }
        }

        const sock = wsRef.current;
        if (sock && sock.readyState === WebSocket.OPEN) {
          if (!isSpeakingRef.current) {
            const pcm16 = downsampleFloat32ToPcm16(samples, ctx.sampleRate, 16000);
            if (pcm16.length > 0) {
              sock.send(pcm16.buffer);
            }
          } else if (handsFreeActiveRef.current) {
            // Stream digital silence while assistant TTS plays so Sarvam WS stays clocked with zero echo
            const targetLen = Math.max(1, Math.round((samples.length * 16000) / ctx.sampleRate));
            sock.send(new Int16Array(targetLen).buffer);
          }
        }
      };

      source.connect(processor);
      processor.connect(silentSink);
      silentSink.connect(ctx.destination);
    },
    [
      backendAsrActive,
      backendTtsActive,
      clearAsrWatchdogs,
      emitVoiceEvent,
      languageOption,
      stopSpeaking,
      syncMachineState,
    ]
  );

  const openSarvamSocket = useCallback(
    (stream: MediaStream) => {
      if (
        wsRef.current &&
        (wsRef.current.readyState === WebSocket.OPEN ||
          wsRef.current.readyState === WebSocket.CONNECTING)
      ) {
        return;
      }
      const wsUrl = buildAsrWebSocketUrl(API_BASE_URL, {
        sessionId,
        languageCode: languageOption,
        mode: languageOption === "hinglish" ? "codemix" : undefined,
        sampleRate: 16000,
        encoding: "linear16",
      });
      const ws = new WebSocket(wsUrl);
      ws.binaryType = "arraybuffer";
      wsRef.current = ws;

      ws.onmessage = (event) => {
        if (typeof event.data !== "string") return;
        let msg: Record<string, unknown>;
        try {
          msg = JSON.parse(event.data) as Record<string, unknown>;
        } catch {
          return;
        }
        const msgType = String(msg.type || "");
        if (msgType === "ready") {
          setLiveTranscript("Listening via Sarvam Saaras live audio...");
        } else if (msgType === "vad") {
          const onsetAgeMs =
            assistantPlaybackStartedAtRef.current !== null
              ? performance.now() - assistantPlaybackStartedAtRef.current
              : -1;
          const canBargeInNow =
            isSpeakingRef.current &&
            onsetAgeMs >= 450 &&
            (!backendTtsActive || Boolean(audioElRef.current && !audioElRef.current.paused));
          if (msg.signal === "START_SPEECH" && canBargeInNow) {
            stopSpeaking();
          } else if (
            msg.signal === "END_SPEECH" &&
            handsFreeActiveRef.current &&
            !isSpeakingRef.current &&
            stateMachineRef.current.state === "user_speaking"
          ) {
            emitVoiceEvent("speech_ended", "sarvam_vad");
            stateMachineRef.current.beginTranscribing();
            syncMachineState();
            emitVoiceEvent("transcription_started", "sarvam_vad");
          }
        } else if (msgType === "partial") {
          const partial = String(msg.transcript || "").trim();
          if (partial) {
            latestPartialRef.current = partial;
            setLiveTranscript(partial);
            const partialOnsetAgeMs =
              assistantPlaybackStartedAtRef.current !== null
                ? performance.now() - assistantPlaybackStartedAtRef.current
                : -1;
            const partialCanInterrupt =
              isSpeakingRef.current &&
              partialOnsetAgeMs >= 450 &&
              (!backendTtsActive || Boolean(audioElRef.current && !audioElRef.current.paused));
            if (
              partialCanInterrupt &&
              classifyTranscriptUtterance(partial, true) === "interruption"
            ) {
              stopSpeaking();
            }
          }
          if (typeof msg.latency_ms === "number") {
            setVoiceMetrics((prev) => ({
              ...prev,
              firstPartialMs: prev.firstPartialMs ?? (msg.latency_ms as number),
            }));
          }
        } else if (msgType === "final") {
          clearAsrWatchdogs();
          latestPartialRef.current = "";
          const captured = String(msg.transcript || "").trim();
          if (!captured) {
            if (
              handsFreeActiveRef.current &&
              !isSpeakingRef.current &&
              (stateMachineRef.current.state === "user_speaking" ||
                stateMachineRef.current.state === "transcribing")
            ) {
              stateMachineRef.current.resumeListening();
              syncMachineState();
              setLiveTranscript("Didn't catch speech — listening again...");
              emitVoiceEvent("listening_restarted", "empty_transcript");
            }
            return;
          }
          const dedupKey = typeof msg.dedup_key === "string" ? msg.dedup_key : null;
          if (!dedupRef.current.shouldProcess(captured, true, dedupKey)) {
            if (
              handsFreeActiveRef.current &&
              !isSpeakingRef.current &&
              (stateMachineRef.current.state === "user_speaking" ||
                stateMachineRef.current.state === "transcribing")
            ) {
              stateMachineRef.current.resumeListening();
              syncMachineState();
              emitVoiceEvent("listening_restarted", "dedup_skip");
            }
            return;
          }
          const uttClass = classifyTranscriptUtterance(captured, isSpeakingRef.current);
          if (uttClass === "acknowledgement") {
            setVoiceMetrics((prev) => ({
              ...prev,
              falseInterruptionRejectedCount: prev.falseInterruptionRejectedCount + 1,
            }));
            if (
              handsFreeActiveRef.current &&
              !isSpeakingRef.current &&
              (stateMachineRef.current.state === "user_speaking" ||
                stateMachineRef.current.state === "transcribing")
            ) {
              stateMachineRef.current.resumeListening();
              syncMachineState();
            }
            return;
          }
          const normalized = normalizeRecognizedSpeech(captured, languageOption);
          const safeForUi =
            phoneCaptureActiveRef.current || phoneCaptureConfirmingRef.current
              ? (normalized || captured).replace(/\d/g, "*")
              : normalized || captured;
          setRawRecognizedText(safeForUi);
          setLastRecognizedText(safeForUi);
          setVoiceMetrics((prev) => ({
            ...prev,
            finalTranscriptMs:
              typeof msg.latency_ms === "number" ? (msg.latency_ms as number) : prev.finalTranscriptMs,
            firstPartialMs:
              typeof msg.first_partial_ms === "number"
                ? (msg.first_partial_ms as number)
                : prev.firstPartialMs,
            reconnectCount:
              typeof msg.reconnect_count === "number"
                ? (msg.reconnect_count as number)
                : prev.reconnectCount,
          }));

          if (phoneCaptureActiveRef.current) {
            const now = performance.now();
            phoneAccRef.current.appendSegment(normalized || captured, now);
            clearPhoneFlushTimer();
            if (phoneAccRef.current.shouldFlushImmediately()) {
              const combined = phoneAccRef.current.consume();
              setLiveTranscript("");
              if (!handsFreeActiveRef.current) {
                setStatus("idle");
                releaseAudioHardware(false);
              }
              emitVoiceEvent("transcription_received", "phone_digits");
              stateMachineRef.current.beginProcessingNewTurn();
              syncMachineState();
              onFinalRef.current(combined, combined);
              return;
            }
            setLiveTranscript(phoneAccRef.current.getCombinedText().replace(/\d/g, "*"));
            phoneFlushTimerRef.current = window.setTimeout(() => {
              phoneFlushTimerRef.current = null;
              const flushed = phoneAccRef.current.consume();
              if (!flushed) return;
              setLiveTranscript("");
              if (!handsFreeActiveRef.current) {
                setStatus("idle");
                releaseAudioHardware(false);
              }
              emitVoiceEvent("transcription_received", "phone_digits_flush");
              stateMachineRef.current.beginProcessingNewTurn();
              syncMachineState();
              onFinalRef.current(flushed, flushed);
            }, phoneSilenceMsRef.current);
            return;
          }

          const finalText = normalized || captured;
          setLiveTranscript("");
          if (!handsFreeActiveRef.current) {
            setStatus("idle");
            releaseAudioHardware(false);
          }
          emitVoiceEvent("transcription_received", `${finalText.length} chars`);
          stateMachineRef.current.beginProcessingNewTurn();
          syncMachineState();
          onFinalRef.current(finalText, captured);
        } else if (msgType === "session_end") {
          clearAsrWatchdogs();
          if (wsRef.current === ws) {
            wsRef.current = null;
          }
          if (handsFreeActiveRef.current && mediaStreamRef.current) {
            if (
              stateMachineRef.current.state === "user_speaking" ||
              stateMachineRef.current.state === "transcribing"
            ) {
              stateMachineRef.current.resumeListening();
              syncMachineState();
            }
            if (!reconnectTimerRef.current) {
              reconnectTimerRef.current = window.setTimeout(() => {
                reconnectTimerRef.current = null;
                if (handsFreeActiveRef.current && mediaStreamRef.current) {
                  openSarvamSocketRef.current();
                }
              }, 150);
            }
          }
        } else if (msgType === "error") {
          clearAsrWatchdogs();
          releaseAudioHardware(false);
          setStatus("error");
          setLiveTranscript("");
          stateMachineRef.current.enterError();
          syncMachineState();
          setError({
            code: String(msg.code || "sarvam-ws-error"),
            kind: "network-unavailable",
            isPermissionError: false,
            message: String(msg.detail || "Realtime ASR connection error."),
          });
        }
      };

      ws.onerror = () => {
        clearAsrWatchdogs();
        if (wsRef.current === ws) {
          wsRef.current = null;
        }
        if (!handsFreeActiveRef.current && mediaRecorderSupported) {
          releaseAudioHardware(false);
          void startMediaRecorderListening();
        } else if (handsFreeActiveRef.current && mediaStreamRef.current) {
          if (
            stateMachineRef.current.state === "user_speaking" ||
            stateMachineRef.current.state === "transcribing" ||
            stateMachineRef.current.state === "listening"
          ) {
            stateMachineRef.current.enterRecovering();
            syncMachineState();
          }
          setLiveTranscript("Realtime voice connection interrupted — reconnecting...");
          if (!reconnectTimerRef.current) {
            reconnectTimerRef.current = window.setTimeout(() => {
              reconnectTimerRef.current = null;
              if (handsFreeActiveRef.current && mediaStreamRef.current) {
                openSarvamSocketRef.current();
              }
            }, 400);
          }
        }
      };

      ws.onclose = () => {
        clearAsrWatchdogs();
        if (wsRef.current === ws) {
          wsRef.current = null;
        }
        if (!handsFreeActiveRef.current) {
          setStatus((prev) => (prev === "listening" ? "idle" : prev));
        } else if (mediaStreamRef.current) {
          if (
            stateMachineRef.current.state === "user_speaking" ||
            stateMachineRef.current.state === "transcribing"
          ) {
            stateMachineRef.current.resumeListening();
            syncMachineState();
          }
          if (!reconnectTimerRef.current) {
            reconnectTimerRef.current = window.setTimeout(() => {
              reconnectTimerRef.current = null;
              if (handsFreeActiveRef.current && mediaStreamRef.current) {
                openSarvamSocketRef.current();
              }
            }, 300);
          }
        }
        setLiveTranscript((prev) =>
          prev.startsWith("Connecting") || prev.startsWith("Hands-free") ? "" : prev
        );
      };

      ws.onopen = () => {
        if (!scriptNodeRef.current) {
          attachContinuousVadMonitor(stream, ws);
        }
        setStatus("listening");
        if (
          handsFreeActiveRef.current &&
          (stateMachineRef.current.state === "idle" ||
            stateMachineRef.current.state === "recovering" ||
            stateMachineRef.current.state === "transcribing" ||
            stateMachineRef.current.state === "user_speaking")
        ) {
          stateMachineRef.current.resumeListening();
          syncMachineState();
          emitVoiceEvent("listening_restarted", "ws_open");
        }
      };
    },
    [
      attachContinuousVadMonitor,
      backendTtsActive,
      clearAsrWatchdogs,
      emitVoiceEvent,
      languageOption,
      mediaRecorderSupported,
      releaseAudioHardware,
      sessionId,
      startMediaRecorderListening,
      stopSpeaking,
      syncMachineState,
    ]
  );

  openSarvamSocketRef.current = () => {
    if (mediaStreamRef.current) {
      openSarvamSocket(mediaStreamRef.current);
    }
  };

  const startRealtimeWsListening = useCallback(async () => {
    stopSpeaking();
    releaseAudioHardware(false);
    dedupRef.current.reset();
    setError(null);
    setLiveTranscript("Connecting Sarvam Saaras Realtime WS...");
    setLastRecognizedText("");
    setRawRecognizedText("");
    manualStopRef.current = false;

    try {
      const stream = await navigator.mediaDevices.getUserMedia(
        getFullDuplexAudioConstraints()
      );
      mediaStreamRef.current = stream;
      setMicStreamActive(true);
      setAudioProcessingInfo(inspectAudioTrackProcessing(stream.getAudioTracks()[0]));
      openSarvamSocket(stream);
    } catch (err) {
      setStatus("error");
      setLiveTranscript("");
      setMicStreamActive(false);
      stateMachineRef.current.enterError();
      syncMachineState();
      setError({
        code: "mic-error",
        kind: "permission-denied",
        isPermissionError: true,
        message:
          err instanceof Error
            ? `Microphone access failed: ${err.message}`
            : "Microphone permission was denied.",
      });
    }
  }, [openSarvamSocket, releaseAudioHardware, stopSpeaking, syncMachineState]);

  const startBrowserRecognitionOnce = useCallback(() => {
    const Ctor = getRecognitionCtor();
    if (!Ctor) {
      setStatus("unsupported");
      stateMachineRef.current.enterError();
      syncMachineState();
      setError({
        code: "unsupported",
        kind: "unsupported",
        isPermissionError: false,
        message:
          "Browser SpeechRecognition is unavailable here. Use Chrome/Edge for mic input or use the typed fallback.",
      });
      return;
    }

    if (recognitionRef.current) {
      manualStopRef.current = true;
      recognitionRef.current.abort();
      recognitionRef.current = null;
    }

    setError(null);
    setLiveTranscript("");
    finalBufferRef.current = "";
    hadFatalErrorRef.current = false;
    manualStopRef.current = false;

    const recognition = new Ctor();
    recognition.lang = resolveRecognitionLocale(languageOption, hinglishLocale).sttLang;
    recognition.continuous = false;
    recognition.interimResults = true;
    recognition.maxAlternatives = 1;

    recognition.onstart = () => {
      setStatus("listening");
    };

    recognition.onresult = (event: SpeechRecognitionEventLike) => {
      let interim = "";
      let finals = "";

      for (let i = 0; i < event.results.length; i += 1) {
        const result = event.results[i];
        const text = result[0]?.transcript ?? "";
        if (result.isFinal) {
          finals += `${text} `;
        } else {
          interim += `${text} `;
        }
      }

      if (finals.trim()) {
        finalBufferRef.current = finals.trim();
      }
      const liveText = `${finalBufferRef.current} ${interim}`.trim();
      if (liveText && stateMachineRef.current.state === "listening") {
        stateMachineRef.current.beginUserSpeech();
        syncMachineState();
      }
      setLiveTranscript(liveText);
    };

    recognition.onerror = (event: SpeechRecognitionErrorEventLike) => {
      if (event.error === "aborted" && manualStopRef.current) {
        return;
      }
      if (
        (handsFreeActiveRef.current || phoneCaptureActiveRef.current) &&
        (event.error === "no-speech" || event.error === "network")
      ) {
        if (
          phoneCaptureActiveRef.current &&
          event.error === "no-speech" &&
          phoneAccRef.current.withinCollectionWindow(
            performance.now(),
            phoneWindowMsRef.current
          )
        ) {
          // Within the extended 20-30s phone collection window, keep listening across short pauses
          return;
        }
        stateMachineRef.current.enterRecovering();
        syncMachineState();
        return;
      }
      hadFatalErrorRef.current = true;
      setStatus("error");
      stateMachineRef.current.enterError();
      syncMachineState();
      setError(mapSpeechError(event.error));
    };

    recognition.onend = () => {
      recognitionRef.current = null;
      const captured = finalBufferRef.current.trim();

      if (hadFatalErrorRef.current) {
        return;
      }

      const hasAlphanumeric = /[A-Za-z0-9\u0900-\u097f]/.test(captured);
      if (!captured || !hasAlphanumeric) {
        if (manualStopRef.current) {
          if (!handsFreeActiveRef.current) setStatus("idle");
          setLiveTranscript("");
          return;
        }
        const withinPhoneWin =
          phoneCaptureActiveRef.current &&
          phoneAccRef.current.withinCollectionWindow(
            performance.now(),
            phoneWindowMsRef.current
          );
        if ((handsFreeActiveRef.current || withinPhoneWin) && !isSpeakingRef.current) {
          stateMachineRef.current.resumeListening();
          syncMachineState();
          setLiveTranscript("");
          window.setTimeout(() => {
            if ((handsFreeActiveRef.current || phoneCaptureActiveRef.current) && !isSpeakingRef.current) {
              startBrowserRecognitionRef.current();
            }
          }, 150);
          return;
        }
        setStatus("error");
        stateMachineRef.current.enterError();
        syncMachineState();
        setError({
          code: "empty-transcript",
          kind: "recognition-failed",
          isPermissionError: false,
          message:
            "No final speech transcript was captured. Tap Retry Microphone and speak clearly, or use typed input.",
        });
        return;
      }

      if (!dedupRef.current.shouldProcess(captured, true)) {
        if (!handsFreeActiveRef.current && !phoneCaptureActiveRef.current) {
          setStatus("idle");
        }
        setLiveTranscript("");
        return;
      }

      const normalized = normalizeRecognizedSpeech(captured, languageOption);
      const safeForUi =
        phoneCaptureActiveRef.current || phoneCaptureConfirmingRef.current
          ? (normalized || captured).replace(/\d/g, "*")
          : normalized || captured;
      setRawRecognizedText(safeForUi);
      setLastRecognizedText(safeForUi);

      if (phoneCaptureActiveRef.current) {
        const now = performance.now();
        phoneAccRef.current.appendSegment(normalized || captured, now);
        clearPhoneFlushTimer();

        if (phoneAccRef.current.shouldFlushImmediately()) {
          const combined = phoneAccRef.current.consume();
          setLiveTranscript("");
          if (!handsFreeActiveRef.current) {
            setStatus("idle");
          }
          stateMachineRef.current.beginProcessingNewTurn();
          syncMachineState();
          onFinalRef.current(combined, combined);
          return;
        }

        // Extend utterance silence timeout (2-3s) across short pauses so multi-part digits stay unified
        setLiveTranscript(phoneAccRef.current.getCombinedText().replace(/\d/g, "*"));
        phoneFlushTimerRef.current = window.setTimeout(() => {
          phoneFlushTimerRef.current = null;
          const flushed = phoneAccRef.current.consume();
          if (!flushed) return;
          setLiveTranscript("");
          if (!handsFreeActiveRef.current) {
            setStatus("idle");
          }
          stateMachineRef.current.beginProcessingNewTurn();
          syncMachineState();
          onFinalRef.current(flushed, flushed);
        }, phoneSilenceMsRef.current);

        if (
          phoneAccRef.current.withinCollectionWindow(now, phoneWindowMsRef.current) &&
          !isSpeakingRef.current
        ) {
          window.setTimeout(() => {
            if (phoneCaptureActiveRef.current && !isSpeakingRef.current && !recognitionRef.current) {
              startBrowserRecognitionRef.current();
            }
          }, 90);
        }
        return;
      }

      if (!handsFreeActiveRef.current) {
        setStatus("idle");
      }
      clearAsrWatchdogs();
      setLiveTranscript("");
      emitVoiceEvent("transcription_received", `${(normalized || captured).length} chars`);
      stateMachineRef.current.beginProcessingNewTurn();
      syncMachineState();
      onFinalRef.current(normalized || captured, captured);
    };

    recognitionRef.current = recognition;
    try {
      recognition.start();
    } catch (err) {
      hadFatalErrorRef.current = true;
      setStatus("error");
      stateMachineRef.current.enterError();
      syncMachineState();
      setError({
        code: "start-failed",
        kind: "recognition-failed",
        isPermissionError: false,
        message:
          err instanceof Error
            ? `Could not start microphone: ${err.message}`
            : "Could not start microphone.",
      });
    }
  }, [hinglishLocale, languageOption, syncMachineState]);

  startBrowserRecognitionRef.current = startBrowserRecognitionOnce;

  const startConversation = useCallback(async (): Promise<boolean> => {
    stopSpeaking();
    releaseAudioHardware(false);
    setError(null);
    dedupRef.current.reset();

    if (
      typeof navigator === "undefined" ||
      !navigator.mediaDevices?.getUserMedia
    ) {
      if (!webSpeechSupported) {
        setStatus("unsupported");
        stateMachineRef.current.enterError();
        syncMachineState();
        setError({
          code: "unsupported",
          kind: "unsupported",
          isPermissionError: false,
          message:
            "Microphone capture is unavailable in this browser. Use Chrome/Edge or type your message below.",
        });
        return false;
      }
      stateMachineRef.current.startConversation();
      syncMachineState();
      emitVoiceEvent("microphone_started", "browser_asr");
      startBrowserRecognitionOnce();
      return true;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia(
        getFullDuplexAudioConstraints()
      );
      mediaStreamRef.current = stream;
      setMicStreamActive(true);
      setAudioProcessingInfo(inspectAudioTrackProcessing(stream.getAudioTracks()[0]));
      stateMachineRef.current.startConversation();
      syncMachineState();
      emitVoiceEvent("microphone_started", backendAsrActive ? "sarvam_ws" : "browser_asr");

      if (backendAsrActive && typeof WebSocket !== "undefined") {
        openSarvamSocket(stream);
      } else {
        attachContinuousVadMonitor(stream, null);
        startBrowserRecognitionOnce();
      }
      return true;
    } catch (err) {
      setMicStreamActive(false);
      stateMachineRef.current.enterError();
      syncMachineState();
      setStatus("error");
      setError({
        code: "mic-error",
        kind: "permission-denied",
        isPermissionError: true,
        message:
          err instanceof Error
            ? `Microphone access failed: ${err.message}`
            : "Microphone permission was denied. Allow mic access or use typed input.",
      });
      return false;
    }
  }, [
    attachContinuousVadMonitor,
    backendAsrActive,
    emitVoiceEvent,
    openSarvamSocket,
    releaseAudioHardware,
    startBrowserRecognitionOnce,
    stopSpeaking,
    syncMachineState,
    webSpeechSupported,
  ]);

  const pauseListening = useCallback(() => {
    clearAsrWatchdogs();
    stateMachineRef.current.pauseListening();
    syncMachineState();
    cleanupBackendAudio();
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }
    isSpeakingRef.current = false;
    setIsSpeaking(false);
    releaseAudioHardware(false);
    setStatus("idle");
    setLiveTranscript("");
  }, [cleanupBackendAudio, clearAsrWatchdogs, releaseAudioHardware, syncMachineState]);

  const resumeListening = useCallback(async () => {
    await startConversation();
  }, [startConversation]);

  const endConversation = useCallback(() => {
    clearAsrWatchdogs();
    clearPhoneFlushTimer();
    phoneAccRef.current.resetWindow();
    endAfterPlaybackRef.current = false;
    lockedHinglishVoiceRef.current = undefined;
    const { cancelledTtsId } = stateMachineRef.current.endConversation();
    syncMachineState();
    if (backendTtsActive && sessionId && cancelledTtsId) {
      void cancelBackendTts(sessionId, cancelledTtsId);
    }
    cleanupBackendAudio();
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }
    isSpeakingRef.current = false;
    setIsSpeaking(false);
    releaseAudioHardware(false);
    setStatus("idle");
    setLiveTranscript("");
  }, [backendTtsActive, cleanupBackendAudio, clearAsrWatchdogs, releaseAudioHardware, sessionId, syncMachineState]);

  const startListening = useCallback(() => {
    if (backendAsrActive && typeof WebSocket !== "undefined") {
      void startRealtimeWsListening();
      return;
    }
    if (backendAsrActive && mediaRecorderSupported) {
      void startMediaRecorderListening();
      return;
    }
    stopSpeaking();
    setLastRecognizedText("");
    setRawRecognizedText("");
    startBrowserRecognitionOnce();
  }, [
    backendAsrActive,
    mediaRecorderSupported,
    startBrowserRecognitionOnce,
    startMediaRecorderListening,
    startRealtimeWsListening,
    stopSpeaking,
  ]);

  useEffect(() => {
    lockedHinglishVoiceRef.current = undefined;
    if (handsFreeActiveRef.current && backendAsrActive && wsRef.current && mediaStreamRef.current) {
      wsRef.current.close();
      wsRef.current = null;
      openSarvamSocket(mediaStreamRef.current);
      return;
    }
    if (status === "listening" && !handsFreeActiveRef.current) {
      manualStopRef.current = true;
      releaseAudioHardware(false);
      setStatus("idle");
      setLiveTranscript("");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hinglishLocale, languageOption, sessionId]);

  useEffect(() => {
    return () => {
      releaseAudioHardware(false);
      cleanupBackendAudio();
      if (typeof window !== "undefined" && "speechSynthesis" in window) {
        window.speechSynthesis.cancel();
      }
    };
  }, [cleanupBackendAudio, releaseAudioHardware]);

  const notifyMessageSubmitted = useCallback(
    (charCount?: number) => {
      emitVoiceEvent("message_submitted", charCount ? `${charCount} chars` : undefined);
    },
    [emitVoiceEvent]
  );

  const notifyAssistantResponseReceived = useCallback(
    (charCount?: number) => {
      emitVoiceEvent(
        "assistant_response_received",
        charCount ? `${charCount} chars` : undefined
      );
    },
    [emitVoiceEvent]
  );

  const notifyTurnFailed = useCallback(() => {
    clearAsrWatchdogs();
    if (handsFreeActiveRef.current) {
      stateMachineRef.current.resumeListening();
      syncMachineState();
      emitVoiceEvent("listening_restarted", "turn_error_recovery");
    } else {
      stateMachineRef.current.endConversation();
      syncMachineState();
    }
  }, [clearAsrWatchdogs, emitVoiceEvent, syncMachineState]);

  return {
    backendAsrActive,
    backendTtsActive,
    recognitionSupported,
    synthesisSupported,
    recognitionLocale: resolveRecognitionLocale(languageOption, hinglishLocale),
    availableVoicesCount: voices.length,
    ttsStatus,
    previewTtsStatus,
    conversationState,
    conversationActive,
    isPaused,
    micStreamActive,
    audioProcessingInfo,
    voiceMetrics,
    voicePipelineEvents,
    refreshVoices,
    status,
    liveTranscript,
    lastRecognizedText,
    rawRecognizedText,
    error,
    isSpeaking,
    speechMuted,
    setSpeechMuted,
    clearError: () => {
      setError(null);
      if (status === "error") {
        setStatus("idle");
      }
      if (stateMachineRef.current.state === "error") {
        stateMachineRef.current.endConversation();
        syncMachineState();
      }
    },
    startConversation,
    pauseListening,
    resumeListening,
    endConversation,
    notifyProcessingStart,
    notifyMessageSubmitted,
    notifyAssistantResponseReceived,
    notifyTurnFailed,
    startListening,
    stopListening,
    speak,
    stopSpeaking,
  };
}
