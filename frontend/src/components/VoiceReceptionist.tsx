import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Languages,
  MessageSquare,
  Mic,
  MicOff,
  Pause,
  PhoneCall,
  PhoneOff,
  Play,
  RotateCcw,
  Send,
  ShieldAlert,
  Square,
  Ticket,
  Volume2,
  VolumeX,
} from "lucide-react";
import { useVoiceEngine } from "../hooks/useVoiceEngine";
import {
  fetchTelephonyStatus,
  fetchVoiceGreeting,
  fetchVoiceSession,
  resetVoiceSession,
  sendVoiceTurn,
} from "../services/api";
import type { HealthResponse } from "../types/health";
import type {
  ExecutedActionSummary,
  HinglishSttLocale,
  LanguageOptionId,
  PendingConfirmation,
  PhoneCaptureState,
  SourceCitation,
  TelephonySystemStatus,
  TranscriptEntry,
} from "../types/voice";

const LANGUAGE_OPTIONS: Array<{
  id: LanguageOptionId;
  label: string;
  sublabel: string;
}> = [
  { id: "hi-IN", label: "हिन्दी · Hindi", sublabel: "hi-IN" },
  { id: "mr-IN", label: "मराठी · Marathi", sublabel: "mr-IN" },
  { id: "en-IN", label: "English", sublabel: "en-IN" },
  { id: "hinglish", label: "Hinglish", sublabel: "Mixed" },
];

const INTENT_LABELS: Record<string, string> = {
  greeting: "Greeting",
  small_talk: "Conversation",
  identity: "Identity",
  capabilities: "Capabilities",
  open_ended_help: "General Help",
  voice_check: "Voice Check",
  clinic_info: "Clinic Info",
  doctor_availability: "Doctors & Slots",
  appointment_booking: "Appointment",
  appointment_lookup: "Lookup",
  appointment_reschedule: "Reschedule",
  appointment_cancel: "Cancel",
  queue_status: "Queue Status",
  emergency: "Emergency",
  human_handoff: "Front Desk",
  unknown: "Clarification",
  // Legacy seed label fallback
  clinic_information: "Clinic Info",
  doctor_information: "Doctors",
  available_slots: "Available Slots",
  book_appointment: "Appointment",
};

const QUICK_PROMPTS: Array<{
  label: string;
  lang: LanguageOptionId;
  text: string;
}> = [
  {
    label: "Clinic Hours (EN)",
    lang: "en-IN",
    text: "What are the clinic timings and consultation fee?",
  },
  {
    label: "Slots (Hinglish)",
    lang: "hinglish",
    text: "Dr. Ananya ke kal ke available slots dikhao",
  },
  {
    label: "Book (HI)",
    lang: "hi-IN",
    text: "मुझे कल 11:00 AM पर Dr. Ananya के साथ अपॉइंटमेंट बुक करनी है, मेरा नाम रोहित है फोन 9000001234",
  },
  {
    label: "Doctors (MR)",
    lang: "mr-IN",
    text: "क्लिनिकमध्ये कोणते डॉक्टर उपलब्ध आहेत?",
  },
  {
    label: "Human Desk",
    lang: "en-IN",
    text: "I want to talk to a human receptionist",
  },
];

const SESSION_STORAGE_KEY = "awaazdesk_voice_session_id";

function getOrCreateSessionId(): string {
  if (typeof window === "undefined") return "session-default";
  const existing = window.localStorage.getItem(SESSION_STORAGE_KEY);
  if (existing && existing.length >= 3) return existing;
  const created = `awz-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;
  window.localStorage.setItem(SESSION_STORAGE_KEY, created);
  return created;
}

export function VoiceReceptionist({
  health,
  onDatabaseChanged,
}: {
  health: HealthResponse | null;
  onDatabaseChanged: () => void;
}) {
  const [sessionId, setSessionId] = useState<string>(() => getOrCreateSessionId());
  const [languageOption, setLanguageOption] = useState<LanguageOptionId>("en-IN");
  const [hinglishLocale, setHinglishLocale] = useState<HinglishSttLocale>("hi-IN");
  const [typedMessage, setTypedMessage] = useState("");
  const [transcript, setTranscript] = useState<TranscriptEntry[]>([]);
  const [pendingConfirmation, setPendingConfirmation] =
    useState<PendingConfirmation | null>(null);
  const [executedAction, setExecutedAction] = useState<ExecutedActionSummary | null>(
    null
  );
  const [sourceCitation, setSourceCitation] = useState<SourceCitation | null>(null);
  const [lastMeta, setLastMeta] = useState<{
    intent: string;
    detectedLanguage: string;
    providerUsed: string;
    mode: string;
    fallbackNote?: string | null;
    safetyBlocked: boolean;
    emergencyEscalated?: boolean;
    callerIdVerified?: boolean;
    callerIdMasked?: string | null;
    appointmentReference?: string | null;
  } | null>(null);
  const [loadingSession, setLoadingSession] = useState(true);
  const [sessionLoadError, setSessionLoadError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [apiError, setApiError] = useState<string | null>(null);
  const [phoneCaptureState, setPhoneCaptureState] =
    useState<PhoneCaptureState | null>(null);
  const [telephonyStatus, setTelephonyStatus] = useState<TelephonySystemStatus | null>(null);

  const loadTelephonyStatus = useCallback(() => {
    fetchTelephonyStatus()
      .then((res) => setTelephonyStatus(res))
      .catch(() => {
        // Non-blocking status display
      });
  }, []);

  useEffect(() => {
    loadTelephonyStatus();
  }, [loadTelephonyStatus]);

  const turnAbortRef = useRef<AbortController | null>(null);
  const turnSeqRef = useRef(0);
  const historyEndRef = useRef<HTMLDivElement | null>(null);

  const submitTurn = useCallback(
    async (
      message: string,
      inputMode: "voice" | "text",
      explicitAction?: "confirm" | "decline"
    ) => {
      const trimmed = message.trim();
      if (!trimmed && !explicitAction) return;

      // Supersede any stale in-flight conversation request on user interruption
      turnAbortRef.current?.abort();
      const controller = new AbortController();
      turnAbortRef.current = controller;
      turnSeqRef.current += 1;
      const mySeq = turnSeqRef.current;
      const engineTurnSeq = notifyProcessingRef.current();
      const submittedText =
        trimmed || (explicitAction === "confirm" ? "Confirm" : "Cancel");
      const optimisticId = -mySeq;

      // Immediately surface the user's message in the conversation stream before backend latency.
      const optimisticLanguage =
        languageOption === "hi-IN"
          ? "Hindi"
          : languageOption === "mr-IN"
            ? "Marathi"
            : languageOption === "hinglish"
              ? "Hinglish"
              : "English";
      setTranscript((prev) => [
        ...prev,
        {
          id: optimisticId,
          speaker: "patient",
          language: optimisticLanguage,
          text: submittedText,
          intent: "unknown",
          created_at: new Date().toISOString(),
        },
      ]);
      notifyMessageSubmittedRef.current(submittedText.length);

      setSubmitting(true);
      setApiError(null);
      try {
        const res = await sendVoiceTurn(
          {
            session_id: sessionId,
            message: submittedText,
            language_code: languageOption,
            input_mode: inputMode,
            explicit_action: explicitAction ?? null,
            idempotency_key:
              explicitAction === "confirm"
                ? pendingConfirmation?.idempotency_key ?? undefined
                : undefined,
          },
          controller.signal
        );

        if (mySeq !== turnSeqRef.current || controller.signal.aborted) {
          return;
        }

        notifyAssistantResponseRef.current(res.assistant_reply.length);
        setTranscript(res.transcript);
        setPendingConfirmation(res.pending_confirmation ?? null);
        setSourceCitation(res.source_citation ?? null);
        setPhoneCaptureState(res.phone_capture ?? null);
        if (res.executed_action) {
          setExecutedAction(res.executed_action);
          onDatabaseChanged();
          loadTelephonyStatus();
        } else if (!res.requires_confirmation) {
          setExecutedAction(null);
        }

        setLastMeta({
          intent: res.intent,
          detectedLanguage: res.detected_language,
          providerUsed: res.provider_used,
          mode: res.mode,
          fallbackNote: res.fallback_note,
          safetyBlocked: res.safety_blocked,
          emergencyEscalated: res.emergency_escalated,
          callerIdVerified: res.caller_id_verified,
          callerIdMasked: res.caller_id_masked,
          appointmentReference: res.appointment_reference,
        });

        speakRef.current(
          res.assistant_reply,
          res.detected_language,
          engineTurnSeq,
          res.intent,
          Boolean(res.conversation_ended)
        );
      } catch (err) {
        if (controller.signal.aborted || mySeq !== turnSeqRef.current) {
          return;
        }
        setTranscript((prev) => prev.filter((item) => item.id !== optimisticId));
        notifyTurnFailedRef.current();
        setApiError(
          err instanceof Error
            ? err.message
            : "Could not reach the clinic receptionist service."
        );
      } finally {
        if (mySeq === turnSeqRef.current) {
          setSubmitting(false);
        }
      }
    },
    [languageOption, loadTelephonyStatus, onDatabaseChanged, pendingConfirmation?.idempotency_key, sessionId]
  );

  const voice = useVoiceEngine({
    sessionId,
    languageOption,
    hinglishLocale,
    phoneCaptureState,
    onFinalTranscript: (captured) => {
      void submitTurn(captured, "voice");
    },
  });

  const activeTtsInfo = voice.ttsStatus ?? voice.previewTtsStatus;

  const speakRef = useRef(voice.speak);
  speakRef.current = voice.speak;

  const notifyProcessingRef = useRef(voice.notifyProcessingStart);
  notifyProcessingRef.current = voice.notifyProcessingStart;

  const notifyMessageSubmittedRef = useRef(voice.notifyMessageSubmitted);
  notifyMessageSubmittedRef.current = voice.notifyMessageSubmitted;

  const notifyAssistantResponseRef = useRef(voice.notifyAssistantResponseReceived);
  notifyAssistantResponseRef.current = voice.notifyAssistantResponseReceived;

  const notifyTurnFailedRef = useRef(voice.notifyTurnFailed);
  notifyTurnFailedRef.current = voice.notifyTurnFailed;

  useEffect(() => {
    let cancelled = false;
    setLoadingSession(true);
    setSessionLoadError(null);
    fetchVoiceSession(sessionId)
      .then((data) => {
        if (cancelled) return;
        setTranscript(data.transcript);
        setPendingConfirmation(data.pending_confirmation ?? null);
      })
      .catch((err) => {
        if (cancelled) return;
        setSessionLoadError(
          err instanceof Error
            ? err.message
            : "Previous conversation history could not be loaded."
        );
      })
      .finally(() => {
        if (!cancelled) setLoadingSession(false);
      });
    return () => {
      cancelled = true;
    };
  }, [sessionId]);

  useEffect(() => {
    historyEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [transcript]);

  const handleTypedSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!typedMessage.trim()) return;
    voice.stopSpeaking();
    const msg = typedMessage;
    setTypedMessage("");
    void submitTurn(msg, "text");
  };

  const handleResetSession = async () => {
    turnAbortRef.current?.abort();
    turnSeqRef.current += 1;
    setSubmitting(false);
    voice.endConversation();
    try {
      await resetVoiceSession(sessionId);
    } catch {
      // Rotate local session ID cleanly even if reset request fails.
    }
    const nextId = `awz-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;
    window.localStorage.setItem(SESSION_STORAGE_KEY, nextId);
    setSessionId(nextId);
    setTranscript([]);
    setPendingConfirmation(null);
    setExecutedAction(null);
    setSourceCitation(null);
    setLastMeta(null);
    setPhoneCaptureState(null);
    setApiError(null);
    setSessionLoadError(null);
    voice.clearError();
  };

  const handleStartCallWithGreeting = async () => {
    const started = await voice.startConversation();
    if (!started) return;
    if (transcript.length === 0) {
      try {
        const g = await fetchVoiceGreeting(languageOption);
        const entry: TranscriptEntry = {
          id: Date.now(),
          speaker: "assistant",
          language: g.language,
          text: g.greeting_text,
          intent: "greeting",
          created_at: new Date().toISOString(),
        };
        setTranscript((prev) => (prev.length === 0 ? [entry] : prev));
        const engineTurnSeq = notifyProcessingRef.current();
        speakRef.current(
          g.greeting_text,
          g.language as "Marathi" | "Hindi" | "Hinglish" | "English",
          engineTurnSeq,
          "greeting"
        );
      } catch {
        // Fallback silently if greeting endpoint is unreachable; user can speak immediately.
      }
    }
  };

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
      {/* Left: Prominent Microphone Console & Language Selector */}
      <div className="lg:col-span-5 space-y-4">
        <div className="rounded-2xl border border-[#E6E1D8] bg-white p-5 sm:p-6">
          <div className="flex items-center justify-between gap-2 pb-4 border-b border-[#E6E1D8]">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
              <Languages className="h-4 w-4 text-orange-600" />
              <span>Speak in your language</span>
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={() => {
                  if (!voice.speechMuted && voice.isSpeaking) {
                    voice.stopSpeaking();
                  }
                  voice.setSpeechMuted(!voice.speechMuted);
                }}
                className="inline-flex min-h-[36px] items-center gap-1.5 rounded-lg border border-[#E6E1D8] px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
                title={voice.speechMuted ? "Unmute spoken replies" : "Mute spoken replies"}
              >
                {voice.speechMuted ? (
                  <>
                    <VolumeX className="h-3.5 w-3.5 text-slate-500" />
                    Muted
                  </>
                ) : (
                  <>
                    <Volume2 className="h-3.5 w-3.5 text-orange-600" />
                    Voice On
                  </>
                )}
              </button>
              <button
                type="button"
                onClick={() => void handleResetSession()}
                className="inline-flex min-h-[36px] items-center gap-1.5 rounded-lg border border-[#E6E1D8] px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
                title="Start a new conversation"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                New Chat
              </button>
            </div>
          </div>

          {/* Language Selector (44px+ touch targets) */}
          <div className="grid grid-cols-2 gap-2 mt-4" role="group" aria-label="Language selection">
            {LANGUAGE_OPTIONS.map((opt) => {
              const active = languageOption === opt.id;
              return (
                <button
                  key={opt.id}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setLanguageOption(opt.id)}
                  className={`flex min-h-[44px] items-center justify-between rounded-xl border px-3 py-2 text-left transition-colors ${
                    active
                      ? "border-orange-600 bg-orange-50 text-slate-900 ring-1 ring-orange-200"
                      : "border-[#E6E1D8] bg-white text-slate-700 hover:bg-[#FAF8F5]"
                  }`}
                >
                  <span className="text-xs sm:text-sm font-semibold">{opt.label}</span>
                  <span
                    className={`font-mono text-[11px] rounded px-1.5 py-0.5 ${
                      active
                        ? "bg-orange-600 text-white"
                        : "bg-slate-100 text-slate-600"
                    }`}
                  >
                    {opt.sublabel}
                  </span>
                </button>
              );
            })}
          </div>

          {languageOption === "hinglish" && !voice.backendAsrActive && (
            <div className="mt-2.5 rounded-xl border border-[#E6E1D8] bg-[#FAF8F5] p-2.5 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-semibold text-slate-800">Hinglish Mic Mode:</span>
                <div className="flex gap-1.5" role="group" aria-label="Hinglish speech locale">
                  <button
                    type="button"
                    aria-pressed={hinglishLocale === "hi-IN"}
                    onClick={() => setHinglishLocale("hi-IN")}
                    className={`rounded-lg border px-2 py-1 text-[11px] font-medium ${
                      hinglishLocale === "hi-IN"
                        ? "border-orange-600 bg-orange-600 text-white"
                        : "border-[#E6E1D8] bg-white text-slate-700"
                    }`}
                  >
                    hi-IN (Hindi+English mix)
                  </button>
                  <button
                    type="button"
                    aria-pressed={hinglishLocale === "en-IN"}
                    onClick={() => setHinglishLocale("en-IN")}
                    className={`rounded-lg border px-2 py-1 text-[11px] font-medium ${
                      hinglishLocale === "en-IN"
                        ? "border-orange-600 bg-orange-600 text-white"
                        : "border-[#E6E1D8] bg-white text-slate-700"
                    }`}
                  >
                    en-IN (English-first)
                  </button>
                </div>
              </div>
              <p className="mt-1.5 text-[11px] text-slate-600 leading-relaxed">
                Browser Web Speech API uses hi-IN with normalization to capture Hindi words
                alongside common clinic terms (doctor, appointment, slot).
              </p>
            </div>
          )}

          {/* Prominent Microphone Console */}
          <div className="mt-6 mb-4 flex flex-col items-center text-center">
            <div className="relative flex items-center justify-center">
              {voice.status === "listening" && (
                <span
                  aria-hidden="true"
                  className="absolute h-28 w-28 rounded-full bg-orange-400/25 animate-ping motion-reduce:animate-none"
                />
              )}
              <button
                type="button"
                disabled={!voice.recognitionSupported}
                onClick={
                  voice.status === "listening"
                    ? voice.stopListening
                    : voice.startListening
                }
                aria-label={
                  voice.status === "listening"
                    ? "Stop microphone"
                    : "Start microphone"
                }
                className={`relative flex h-24 w-24 items-center justify-center rounded-full text-white shadow-md transition-colors ${
                  !voice.recognitionSupported
                    ? "bg-slate-300 cursor-not-allowed shadow-none"
                    : voice.status === "listening"
                      ? "bg-slate-900 hover:bg-slate-800 ring-4 ring-orange-200"
                      : "bg-orange-600 hover:bg-orange-700"
                }`}
              >
                {!voice.recognitionSupported ? (
                  <MicOff className="h-9 w-9" />
                ) : voice.status === "listening" ? (
                  <Square className="h-7 w-7 fill-current" />
                ) : (
                  <Mic className="h-9 w-9" />
                )}
              </button>
            </div>

            <p className="mt-4 text-sm font-bold text-slate-900">
              {!voice.recognitionSupported
                ? "Microphone unavailable in this browser"
                : voice.conversationState === "user_speaking"
                  ? "User Speaking — Mic audio active"
                  : voice.conversationState === "transcribing"
                    ? "Transcribing — Converting speech to text..."
                    : submitting || voice.conversationState === "processing"
                      ? "Processing — Checking clinic records..."
                      : voice.isSpeaking || voice.conversationState === "assistant_speaking"
                        ? "Speaking — Tap Stop Speaking to interrupt"
                        : voice.conversationState === "recovering"
                          ? "Reconnecting voice stream..."
                          : voice.status === "listening"
                            ? voice.conversationActive
                              ? "Listening — Hands-free ready"
                              : "Listening — Tap square to finish"
                            : voice.error?.kind === "permission-denied"
                              ? "Microphone permission denied"
                              : voice.error?.kind === "network-unavailable"
                                ? "Network/service unavailable"
                                : voice.status === "error"
                                  ? "Recognition failed — Try again"
                                  : "Idle — Tap microphone to speak"}
            </p>
            <p className="mt-1 text-xs text-slate-600">
              {voice.backendAsrActive
                ? `Listening with Sarvam Saaras live ASR (${
                    languageOption === "hinglish" ? "Hinglish code-mix" : languageOption
                  }).`
                : voice.recognitionLocale.note}
            </p>

            {/* Clear Listening / Processing / Speaking Stage Pills */}
            <div className="mt-3 flex flex-wrap items-center justify-center gap-1.5 text-[11px]" role="status" aria-live="polite">
              <span
                className={`rounded-full border px-2.5 py-0.5 font-semibold transition-colors ${
                  voice.status === "listening" &&
                  !submitting &&
                  !voice.isSpeaking &&
                  voice.conversationState !== "transcribing"
                    ? "border-emerald-500 bg-emerald-600 text-white"
                    : "border-[#E6E1D8] bg-[#FAF8F5] text-slate-500"
                }`}
              >
                Listening
              </span>
              <span
                className={`rounded-full border px-2.5 py-0.5 font-semibold transition-colors ${
                  submitting ||
                  voice.conversationState === "transcribing" ||
                  voice.conversationState === "processing"
                    ? "border-amber-500 bg-amber-500 text-white"
                    : "border-[#E6E1D8] bg-[#FAF8F5] text-slate-500"
                }`}
              >
                Processing
              </span>
              <span
                className={`rounded-full border px-2.5 py-0.5 font-semibold transition-colors ${
                  voice.isSpeaking
                    ? "border-orange-600 bg-orange-600 text-white"
                    : "border-[#E6E1D8] bg-[#FAF8F5] text-slate-500"
                }`}
              >
                Speaking
              </span>
            </div>

            {/* Hands-Free Full-Duplex Conversation Controls (Privacy & Mic Consent) */}
            <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
              {!voice.conversationActive ? (
                <button
                  type="button"
                  disabled={!voice.recognitionSupported}
                  onClick={() => void handleStartCallWithGreeting()}
                  className="inline-flex min-h-[44px] items-center gap-2 rounded-full border border-emerald-500 bg-emerald-600 px-5 py-2 text-xs font-semibold text-white shadow-sm hover:bg-emerald-700 disabled:opacity-50 transition-colors"
                >
                  <PhoneCall className="h-3.5 w-3.5" />
                  Start Voice Conversation
                </button>
              ) : (
                <>
                  {voice.isPaused ? (
                    <button
                      type="button"
                      onClick={() => void voice.resumeListening()}
                      className="inline-flex min-h-[44px] items-center gap-1.5 rounded-full border border-emerald-300 bg-emerald-50 px-3.5 py-2 text-xs font-semibold text-emerald-900 hover:bg-emerald-100 transition-colors"
                    >
                      <Play className="h-3.5 w-3.5" />
                      Resume Listening
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={voice.pauseListening}
                      className="inline-flex min-h-[44px] items-center gap-1.5 rounded-full border border-amber-300 bg-amber-50 px-3.5 py-2 text-xs font-semibold text-amber-900 hover:bg-amber-100 transition-colors"
                    >
                      <Pause className="h-3.5 w-3.5" />
                      Pause Listening
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={voice.endConversation}
                    className="inline-flex min-h-[44px] items-center gap-1.5 rounded-full border border-rose-300 bg-rose-50 px-3.5 py-2 text-xs font-semibold text-rose-900 hover:bg-rose-100 transition-colors"
                  >
                    <PhoneOff className="h-3.5 w-3.5" />
                    End Conversation
                  </button>
                </>
              )}

              {/* Interrupt Ongoing Speech Control */}
              {voice.isSpeaking && (
                <button
                  type="button"
                  onClick={voice.stopSpeaking}
                  className="inline-flex min-h-[44px] items-center gap-2 rounded-full border border-orange-300 bg-orange-50 px-4 py-2 text-xs font-semibold text-orange-900 hover:bg-orange-100 transition-colors"
                >
                  <Square className="h-3.5 w-3.5 fill-current" />
                  Stop Speaking
                </button>
              )}
            </div>

            {/* Live Full-Duplex & Mic Privacy Status Indicator */}
            <div className="mt-3 flex flex-wrap items-center justify-center gap-2 text-[11px]">
              <span
                className={`rounded-full px-2.5 py-0.5 font-mono font-semibold ${
                  voice.micStreamActive
                    ? "bg-emerald-100 text-emerald-800"
                    : "bg-slate-100 text-slate-600"
                }`}
              >
                {voice.micStreamActive
                  ? `Mic Active${
                      voice.audioProcessingInfo?.echoCancellation === true
                        ? " • AEC+NS"
                        : ""
                    }`
                  : "Mic Off"}
              </span>
              <span className="rounded-full bg-slate-100 px-2.5 py-0.5 font-mono text-slate-700">
                State: {voice.conversationState}
              </span>
              {phoneCaptureState?.active && (
                <span className="rounded-full bg-orange-100 px-2.5 py-0.5 font-mono font-semibold text-orange-900">
                  Phone Capture: {phoneCaptureState.digits_collected}/10
                  {phoneCaptureState.masked_preview
                    ? ` (${phoneCaptureState.masked_preview})`
                    : ""}
                </span>
              )}
            </div>
          </div>

          {/* Live Speech Transcript Box */}
          <div className="mt-4 rounded-xl border border-[#E6E1D8] bg-[#FAF8F5] p-3.5">
            <div className="flex items-center justify-between text-xs font-medium text-slate-600">
              <span>Recognized speech</span>
              <span className="font-mono text-[11px] font-semibold text-slate-700">
                {voice.conversationState !== "idle"
                  ? voice.conversationState
                  : voice.status === "listening"
                    ? "Listening"
                    : submitting
                      ? "Processing"
                      : voice.isSpeaking
                        ? "Speaking"
                        : voice.error?.kind === "permission-denied"
                          ? "Permission denied"
                          : voice.error?.kind === "network-unavailable" || apiError
                            ? "Service unavailable"
                            : voice.status === "error"
                              ? "Recognition failed"
                              : voice.status === "unsupported"
                                ? "Unavailable"
                                : "Idle"}
              </span>
            </div>
            <p className="mt-1.5 min-h-[2.5rem] text-sm text-slate-900">
              {voice.liveTranscript || voice.lastRecognizedText ? (
                (phoneCaptureState?.active
                  ? (voice.liveTranscript || voice.lastRecognizedText).replace(
                      /\d/g,
                      "*"
                    )
                  : voice.liveTranscript || voice.lastRecognizedText)
              ) : (
                <span className="text-slate-500">
                  {voice.status === "listening"
                    ? "Speak clearly — your words appear here live..."
                    : "Recognized speech appears here before sending."}
                </span>
              )}
            </p>
            {voice.lastRecognizedText && !voice.liveTranscript && (
              <div className="mt-2 flex flex-wrap items-center justify-between gap-2 border-t border-[#E6E1D8] pt-2 text-[11px] text-slate-600">
                <span>
                  {voice.rawRecognizedText &&
                  voice.rawRecognizedText !== voice.lastRecognizedText
                    ? `Raw STT: "${voice.rawRecognizedText}"`
                    : "Mic misheard something?"}
                </span>
                <button
                  type="button"
                  onClick={() => setTypedMessage(voice.lastRecognizedText)}
                  className="font-semibold text-orange-700 hover:underline"
                >
                  Edit in input box
                </button>
              </div>
            )}
          </div>

          {/* Explicit TTS Voice Selection Status (Honest Browser Voice Reporting) */}
          {activeTtsInfo && (
            <div
              role="status"
              className={`mt-3 rounded-xl border px-3.5 py-2.5 text-xs ${
                activeTtsInfo.status === "unavailable"
                  ? "border-amber-200 bg-amber-50 text-amber-900"
                  : "border-[#E6E1D8] bg-[#FAF8F5] text-slate-700"
              }`}
            >
              <div className="flex items-start justify-between gap-2">
                <div>
                  <span className="font-semibold">Spoken Voice: </span>
                  <span>{activeTtsInfo.reason}</span>
                </div>
                {voice.synthesisSupported && (
                  <button
                    type="button"
                    onClick={voice.refreshVoices}
                    className="shrink-0 font-semibold text-orange-700 hover:underline"
                  >
                    Refresh
                  </button>
                )}
              </div>
              {activeTtsInfo.installInstructions && (
                <p className="mt-1.5 text-[11px] leading-relaxed text-amber-900/90 border-t border-amber-200/70 pt-1.5">
                  {activeTtsInfo.installInstructions}
                </p>
              )}
              {(voice.voiceMetrics.firstPartialMs !== null ||
                voice.voiceMetrics.ttsFirstChunkMs !== null ||
                voice.voiceMetrics.interruptionLatencyMs !== null ||
                voice.voiceMetrics.vadDetectionLatencyMs !== null) && (
                <p className="mt-1.5 text-[11px] font-mono text-slate-600 border-t border-[#E6E1D8] pt-1.5">
                  {voice.voiceMetrics.vadDetectionLatencyMs !== null &&
                    `VAD: ${voice.voiceMetrics.vadDetectionLatencyMs}ms `}
                  {voice.voiceMetrics.firstPartialMs !== null &&
                    `• Partial: ${voice.voiceMetrics.firstPartialMs}ms `}
                  {voice.voiceMetrics.finalTranscriptMs !== null &&
                    `• Final: ${voice.voiceMetrics.finalTranscriptMs}ms `}
                  {voice.voiceMetrics.ttsFirstChunkMs !== null &&
                    `• TTS chunk: ${voice.voiceMetrics.ttsFirstChunkMs}ms `}
                  {voice.voiceMetrics.interruptionLatencyMs !== null &&
                    `• Barge-in: ${voice.voiceMetrics.interruptionLatencyMs}ms (${
                      voice.voiceMetrics.bargeInVerified ? "audio stopped" : "pending"
                    })`}
                  {voice.voiceMetrics.echoFramesSuppressedCount > 0 &&
                    ` • Echo suppressed: ${voice.voiceMetrics.echoFramesSuppressedCount}`}
                </p>
              )}
            </div>
          )}

          {/* Explicit Microphone / Recognition Error States with Retry */}
          {voice.error && (
            <div
              role="alert"
              className="mt-4 rounded-xl border border-rose-200 bg-rose-50 p-3.5 text-xs text-rose-900"
            >
              <div className="flex items-start gap-2.5">
                <ShieldAlert className="h-4 w-4 shrink-0 text-rose-700 mt-0.5" />
                <div className="flex-1">
                  <p className="font-semibold">
                    {voice.error.kind === "permission-denied"
                      ? "Microphone permission denied"
                      : voice.error.kind === "network-unavailable"
                        ? "Speech service network unavailable"
                        : "Recognition failed"}
                  </p>
                  <p className="mt-1 leading-relaxed text-rose-800">
                    {voice.error.message}
                  </p>
                  {voice.recognitionSupported && (
                    <div className="mt-2.5 flex items-center gap-2">
                      <button
                        type="button"
                        disabled={submitting}
                        onClick={voice.startListening}
                        className="inline-flex min-h-[34px] items-center gap-1 rounded-lg bg-rose-700 px-3 py-1 text-xs font-semibold text-white hover:bg-rose-800 disabled:opacity-50"
                      >
                        <Mic className="h-3.5 w-3.5" />
                        Retry Microphone
                      </button>
                      <button
                        type="button"
                        onClick={voice.clearError}
                        className="min-h-[34px] px-2 text-rose-800 font-semibold hover:underline"
                      >
                        Dismiss
                      </button>
                    </div>
                  )}
                </div>
              </div>
            </div>
          )}

          {apiError && (
            <div
              role="alert"
              className="mt-4 rounded-xl border border-rose-200 bg-rose-50 p-3.5 text-xs text-rose-900"
            >
              <p className="font-semibold">Request could not be completed</p>
              <p className="mt-1">{apiError}</p>
            </div>
          )}
        </div>

        {/* Collapsible Technical Diagnostics for Evaluators */}
        <details className="rounded-2xl border border-[#E6E1D8] bg-white p-4 text-xs text-slate-700">
          <summary className="cursor-pointer font-semibold text-slate-900">
            Technical session diagnostics
          </summary>
          <div className="mt-3 space-y-2 border-t border-[#E6E1D8] pt-3">
            <div className="flex items-center justify-between">
              <span className="text-slate-600">Session ID</span>
              <span className="font-mono text-slate-900">{sessionId}</span>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-slate-600">LLM Provider</span>
              <span className="font-mono text-slate-900">
                {lastMeta
                  ? `${lastMeta.providerUsed} (${lastMeta.mode})`
                  : `${health?.integrations.llm.provider ?? "demo"} (${health?.integrations.llm.mode ?? "demo"})`}
              </span>
            </div>
            {lastMeta && (
              <div className="flex items-center justify-between">
                <span className="text-slate-600">Last Intent &amp; Language</span>
                <span className="font-mono font-semibold text-orange-700">
                  {lastMeta.intent} · {lastMeta.detectedLanguage}
                </span>
              </div>
            )}
            {lastMeta?.callerIdVerified && lastMeta.callerIdMasked && (
              <div className="flex items-center justify-between">
                <span className="text-slate-600">Telephony Caller ID</span>
                <span className="font-mono text-emerald-700">{lastMeta.callerIdMasked} (verified)</span>
              </div>
            )}
            {lastMeta?.appointmentReference && (
              <div className="flex items-center justify-between">
                <span className="text-slate-600">Booking Reference</span>
                <span className="font-mono text-slate-900">{lastMeta.appointmentReference}</span>
              </div>
            )}
            {lastMeta?.fallbackNote && (
              <p className="rounded-lg bg-amber-50 border border-amber-200 p-2 text-[11px] text-amber-900">
                {lastMeta.fallbackNote}
              </p>
            )}
          </div>
        </details>

        {/* Real Telephony (Exotel) & SMS Status */}
        {telephonyStatus && (
          <details className="rounded-2xl border border-[#E6E1D8] bg-white p-4 text-xs">
            <summary className="cursor-pointer font-semibold text-slate-800 flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5">
                <PhoneCall className="h-3.5 w-3.5 text-orange-600" />
                Telephony &amp; SMS Status
              </span>
              <span
                className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                  telephonyStatus.exotel.pstn_live && telephonyStatus.speech_pipeline.ready_for_pstn_audio
                    ? "bg-teal-50 text-teal-900 border border-teal-200"
                    : "bg-amber-50 text-amber-900 border border-amber-200"
                }`}
              >
                {telephonyStatus.demo_mode ? "Demo Guard Active" : "Live Mode"}
              </span>
            </summary>

            <div className="mt-3 space-y-2 border-t border-[#E6E1D8] pt-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-600">Exotel Telephony</span>
                <span
                  className={`font-mono font-semibold ${
                    telephonyStatus.exotel.configured ? "text-teal-800" : "text-slate-700"
                  }`}
                >
                  {telephonyStatus.exotel.configured
                    ? `Configured (${telephonyStatus.exotel.exophone ?? "ExoPhone"})`
                    : "Not Configured"}
                </span>
              </div>

              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-600">Public WebSocket</span>
                <span
                  className={`font-mono ${
                    telephonyStatus.public_ws.configured ? "text-teal-800" : "text-amber-800"
                  }`}
                >
                  {telephonyStatus.public_ws.configured ? "Configured (WSS)" : "Not Reachable / Unset"}
                </span>
              </div>

              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-600">PSTN Speech Audio</span>
                <span
                  className={`font-mono ${
                    telephonyStatus.speech_pipeline.ready_for_pstn_audio
                      ? "text-teal-800"
                      : "text-amber-800"
                  }`}
                >
                  {telephonyStatus.speech_pipeline.ready_for_pstn_audio
                    ? "Sarvam Ready"
                    : "Browser-Only (Set SARVAM_API_KEY)"}
                </span>
              </div>

              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-600">SMS Provider</span>
                <span className="font-mono text-slate-900">
                  {telephonyStatus.sms.configured
                    ? `Configured (${telephonyStatus.sms.selected_provider})`
                    : "Not Configured"}
                </span>
              </div>

              {telephonyStatus.last_call && (
                <div className="rounded-lg bg-[#FAF8F5] border border-[#E6E1D8] p-2 space-y-0.5">
                  <p className="font-semibold text-slate-800">
                    Last Call: {telephonyStatus.last_call.status} ({telephonyStatus.last_call.caller_masked})
                  </p>
                  {telephonyStatus.last_call.error_detail && (
                    <p className="text-[11px] text-rose-800">
                      Error: {telephonyStatus.last_call.error_detail}
                    </p>
                  )}
                </div>
              )}

              {telephonyStatus.sms.last_sms && (
                <div className="rounded-lg bg-[#FAF8F5] border border-[#E6E1D8] p-2 space-y-0.5">
                  <p className="font-semibold text-slate-800">
                    Last SMS: {telephonyStatus.sms.last_sms.status} via{" "}
                    {telephonyStatus.sms.last_sms.provider} ({telephonyStatus.sms.last_sms.recipient_masked})
                  </p>
                  {telephonyStatus.sms.last_sms.error_detail && (
                    <p className="text-[11px] text-slate-700">
                      {telephonyStatus.sms.last_sms.error_detail}
                    </p>
                  )}
                </div>
              )}

              {telephonyStatus.demo_mode && (
                <p className="text-[11px] text-slate-600 leading-relaxed">
                  Demo Guard is active (`DEMO_MODE=true`): browser bookings will not dispatch real billable SMS.
                </p>
              )}
            </div>
          </details>
        )}
      </div>

      {/* Right: Conversation Transcript, Confirmation Slip & Typed Fallback */}
      <div className="lg:col-span-7 flex flex-col rounded-2xl border border-[#E6E1D8] bg-white overflow-hidden">
        <div className="px-5 py-4 border-b border-[#E6E1D8] flex items-center justify-between">
          <div className="flex items-center gap-2">
            <MessageSquare className="h-4 w-4 text-orange-600" />
            <h2 className="text-sm font-bold text-slate-900">Conversation</h2>
          </div>
          <span className="text-xs text-slate-600">
            {transcript.length} {transcript.length === 1 ? "message" : "messages"}
          </span>
        </div>

        {sessionLoadError && (
          <div
            role="status"
            className="mx-5 mt-3 rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-2 text-xs text-amber-900"
          >
            {sessionLoadError}
          </div>
        )}

        {/* Emergency Escalation Alert */}
        {lastMeta?.emergencyEscalated && (
          <div
            role="alert"
            className="mx-5 mt-4 rounded-xl border border-rose-300 bg-rose-50 p-4 text-xs text-rose-950"
          >
            <p className="font-bold text-sm text-rose-900">
              Medical Emergency — Call 108 or 112 Immediately
            </p>
            <p className="mt-1 leading-relaxed">
              Please call emergency services or visit the nearest hospital casualty right away. An
              urgent escalation has been logged for the clinic front desk.
            </p>
          </div>
        )}

        {/* Pending Confirmation Gate */}
        {pendingConfirmation && (
          <div className="mx-5 mt-4 rounded-xl border border-orange-300 bg-orange-50 p-4">
            <div className="flex items-start gap-3">
              <AlertTriangle className="h-5 w-5 text-orange-700 shrink-0 mt-0.5" />
              <div className="flex-1">
                <p className="text-xs font-bold text-orange-950">
                  Please confirm before saving your appointment
                </p>
                <p className="mt-1 text-sm font-medium text-slate-900">
                  {pendingConfirmation.summary}
                </p>
                <div className="mt-3 flex flex-wrap gap-2">
                  <button
                    type="button"
                    disabled={submitting}
                    onClick={() => void submitTurn("Confirm", "text", "confirm")}
                    className="min-h-[44px] rounded-lg bg-orange-600 px-4 py-2 text-xs font-semibold text-white hover:bg-orange-700 disabled:opacity-60"
                  >
                    Confirm Appointment
                  </button>
                  <button
                    type="button"
                    disabled={submitting}
                    onClick={() => void submitTurn("Cancel", "text", "decline")}
                    className="min-h-[44px] rounded-lg border border-slate-300 bg-white px-4 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-60"
                  >
                    Do Not Book
                  </button>
                </div>
              </div>
            </div>
          </div>
        )}

        {/* OPD Token Slip Confirmation Banner */}
        {executedAction && (
          <div className="mx-5 mt-4 rounded-xl border-2 border-dashed border-teal-300 bg-teal-50/70 p-4">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="flex items-start gap-2.5 text-sm text-teal-950">
                <CheckCircle2 className="h-5 w-5 text-teal-700 shrink-0 mt-0.5" />
                <div>
                  <p className="font-bold">
                    OPD Slip Verified (Ref AWZ-
                    {String(executedAction.appointment_id).padStart(4, "0")} · #
                    {executedAction.appointment_id} · {executedAction.status})
                  </p>
                  <p className="text-xs text-teal-900 mt-0.5">
                    {executedAction.patient_name} · {executedAction.doctor_name} ·{" "}
                    {executedAction.appointment_date} at {executedAction.time_slot}
                  </p>
                  {executedAction.cyberwave_status && (
                    <p className="text-[11px] font-mono text-teal-900 mt-1">
                      Twin telemetry: {executedAction.cyberwave_status}
                    </p>
                  )}
                  {executedAction.sms_status && (
                    <p className="text-[11px] font-mono text-teal-900 mt-0.5">
                      SMS confirmation: {executedAction.sms_status} ({executedAction.sms_provider})
                    </p>
                  )}
                </div>
              </div>
              {executedAction.token_number && (
                <div className="inline-flex items-center gap-1.5 rounded-lg bg-teal-800 px-3.5 py-2 font-mono text-sm font-bold text-white">
                  <Ticket className="h-4 w-4" />
                  Token {executedAction.token_number}
                </div>
              )}
            </div>
          </div>
        )}

        {/* Source-Backed Attribution */}
        {sourceCitation && (
          <div className="mx-5 mt-4 rounded-xl border border-[#E6E1D8] bg-[#FAF8F5] px-4 py-2.5 text-xs text-slate-700 flex flex-wrap items-center justify-between gap-2">
            <div className="min-w-0">
              <span className="font-semibold text-slate-900">Verified source: </span>
              <code className="font-mono text-[11px] text-orange-700 break-all">
                {sourceCitation.source_url}
              </code>
            </div>
            <span className="font-mono text-[11px] text-slate-600">
              {sourceCitation.provider} · {new Date(sourceCitation.retrieved_at).toLocaleString()}
            </span>
          </div>
        )}

        {/* Transcript Thread */}
        <div className="flex-1 p-5 space-y-3 min-h-[280px] max-h-[420px] overflow-y-auto bg-[#FAF8F5]/60">
          {loadingSession ? (
            <div className="py-10 text-center text-xs text-slate-600">
              Loading conversation history...
            </div>
          ) : transcript.length === 0 ? (
            <div className="h-full flex flex-col items-center justify-center text-center py-8">
              <p className="text-sm font-semibold text-slate-800">
                Tap the microphone or try a sample question below
              </p>
              <p className="mt-1 max-w-md text-xs text-slate-600">
                Ask about clinic timings, doctors, available slots, or book, reschedule, or
                cancel an appointment in Marathi, Hindi, Hinglish, or English.
              </p>
            </div>
          ) : (
            transcript.map((entry) => {
              const isPatient = entry.speaker === "patient";
              return (
                <div
                  key={entry.id}
                  className={`flex ${isPatient ? "justify-end" : "justify-start"}`}
                >
                  <div
                    className={`max-w-[88%] rounded-2xl px-4 py-3 text-sm ${
                      isPatient
                        ? "bg-slate-900 text-white"
                        : "bg-white border border-[#E6E1D8] text-slate-900"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-3 mb-1">
                      <span
                        className={`text-xs font-semibold ${
                          isPatient ? "text-orange-300" : "text-orange-700"
                        }`}
                      >
                        {isPatient ? "Patient" : "AwaazDesk"} · {entry.language}
                      </span>
                      <span
                        className={`text-[11px] rounded px-1.5 py-0.5 ${
                          isPatient
                            ? "bg-slate-800 text-slate-200"
                            : "bg-[#FAF8F5] text-slate-600"
                        }`}
                      >
                        {INTENT_LABELS[entry.intent] ?? entry.intent}
                      </span>
                    </div>
                    <p className="leading-relaxed whitespace-pre-wrap">{entry.text}</p>
                    {!isPatient && voice.synthesisSupported && (
                      <button
                        type="button"
                        onClick={() =>
                          voice.speak(
                            entry.text,
                            entry.language === "Marathi"
                              ? "Marathi"
                              : entry.language === "Hindi"
                                ? "Hindi"
                                : entry.language === "Hinglish"
                                  ? "Hinglish"
                                  : "English"
                          )
                        }
                        className="mt-2 inline-flex min-h-[32px] items-center gap-1 text-xs font-medium text-slate-600 hover:text-orange-700"
                      >
                        <Volume2 className="h-3.5 w-3.5" />
                        Listen again
                      </button>
                    )}
                  </div>
                </div>
              );
            })
          )}
          <div ref={historyEndRef} />
        </div>

        {/* Typed Fallback & Quick Sample Utterances */}
        <div className="border-t border-[#E6E1D8] bg-white p-4 space-y-3">
          <div className="flex flex-wrap gap-1.5">
            {QUICK_PROMPTS.map((sample) => (
              <button
                key={sample.label}
                type="button"
                disabled={submitting}
                onClick={() => {
                  voice.stopSpeaking();
                  setLanguageOption(sample.lang);
                  void submitTurn(sample.text, "text");
                }}
                className="min-h-[36px] rounded-full border border-[#E6E1D8] bg-[#FAF8F5] px-3 py-1 text-xs font-medium text-slate-700 hover:border-orange-300 hover:bg-orange-50 hover:text-orange-900 transition-colors"
              >
                {sample.label}
              </button>
            ))}
          </div>

          <form onSubmit={handleTypedSubmit} className="flex gap-2">
            <label htmlFor="typed-reception-input" className="sr-only">
              Type your message in Marathi, Hindi, Hinglish, or English
            </label>
            <input
              id="typed-reception-input"
              type="text"
              value={typedMessage}
              onChange={(e) => setTypedMessage(e.target.value)}
              placeholder="Type your message in Marathi, Hindi, Hinglish, or English..."
              className="flex-1 min-h-[44px] rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-base sm:text-sm text-slate-900 placeholder:text-slate-500"
            />
            <button
              type="submit"
              disabled={!typedMessage.trim() || submitting}
              className="inline-flex min-h-[44px] items-center gap-1.5 rounded-xl bg-orange-600 px-4 py-2 text-sm font-semibold text-white hover:bg-orange-700 disabled:opacity-50 transition-colors"
            >
              <Send className="h-4 w-4" />
              <span className="hidden sm:inline">Send</span>
            </button>
          </form>
        </div>
      </div>
    </div>
  );
}
