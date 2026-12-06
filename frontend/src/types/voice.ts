export type LanguageOptionId = "hi-IN" | "mr-IN" | "en-IN" | "hinglish";

export type HinglishSttLocale = "hi-IN" | "en-IN";

export type ResponseLanguage = "Marathi" | "Hindi" | "Hinglish" | "English";

export type IntentType =
  | "greeting"
  | "small_talk"
  | "identity"
  | "capabilities"
  | "open_ended_help"
  | "voice_check"
  | "clinic_info"
  | "doctor_availability"
  | "appointment_booking"
  | "appointment_lookup"
  | "appointment_cancel"
  | "appointment_reschedule"
  | "queue_status"
  | "emergency"
  | "human_handoff"
  | "unknown";

export interface TranscriptEntry {
  id: number;
  speaker: "patient" | "assistant";
  language: string;
  text: string;
  intent: string;
  created_at: string;
}

export interface PendingConfirmation {
  action_type:
    | "appointment_booking"
    | "appointment_reschedule"
    | "appointment_cancel";
  summary: string;
  doctor_id: number;
  doctor_name: string;
  appointment_date: string;
  time_slot: string;
  new_time_slot?: string | null;
  patient_name: string;
  patient_phone: string;
  reason: string;
  appointment_id?: number | null;
  idempotency_key?: string | null;
}

export interface ExecutedActionSummary {
  action_type:
    | "appointment_booking"
    | "appointment_reschedule"
    | "appointment_cancel";
  appointment_id: number;
  status: string;
  doctor_name: string;
  appointment_date: string;
  time_slot: string;
  patient_name: string;
  token_number?: string | null;
  cyberwave_status?: string | null;
  cyberwave_detail?: string | null;
  sms_status?: string | null;
  sms_provider?: string | null;
  sms_message_id?: string | null;
  sms_detail?: string | null;
}

export interface TelephonySystemStatus {
  demo_mode: boolean;
  active_provider: string;
  exotel: {
    provider: string;
    configured: boolean;
    enabled: boolean;
    region: string;
    exophone: string | null;
    public_wss_url: string | null;
    pstn_live: boolean;
    note: string;
  };
  twilio: {
    provider: string;
    configured: boolean;
    enabled: boolean;
    phone_number: string | null;
    note: string;
  };
  public_ws: {
    configured: boolean;
    wss_url: string | null;
    base_url: string | null;
    reachable_note: string;
  };
  speech_pipeline: {
    asr_provider: string;
    tts_provider: string;
    asr_configured: boolean;
    tts_configured: boolean;
    ready_for_pstn_audio: boolean;
    note: string;
  };
  sms: {
    selected_provider: string;
    configured: boolean;
    demo_mode_active: boolean;
    last_sms: {
      id: number;
      appointment_id: number | null;
      provider: string;
      recipient_masked: string;
      provider_message_id: string | null;
      status: string;
      error_detail: string | null;
      created_at: string | null;
    } | null;
  };
  active_calls: number;
  last_call: {
    call_sid: string;
    provider: string;
    direction: string;
    caller_masked: string;
    status: string;
    end_reason: string | null;
    error_detail: string | null;
    started_at: string | null;
    ended_at: string | null;
  } | null;
}

export interface SourceCitation {
  source_url: string;
  retrieved_at: string;
  provider: string;
  mode: string;
  cached: boolean;
}

export interface VoiceTurnRequest {
  session_id: string;
  message: string;
  language_code: LanguageOptionId;
  input_mode: "voice" | "text";
  explicit_action?: "confirm" | "decline" | null;
  idempotency_key?: string | null;
}

export interface PhoneCaptureState {
  active: boolean;
  purpose: "booking" | "lookup";
  partial_digits?: string;
  digits_collected: number;
  remaining_digits: number;
  awaiting_confirmation: boolean;
  masked_preview?: string | null;
  chunks_received: number;
  listening_silence_timeout_ms: number;
  collection_window_ms: number;
}

export interface VoiceTurnResponse {
  session_id: string;
  intent: IntentType;
  detected_language: ResponseLanguage;
  speech_lang_code: "hi-IN" | "mr-IN" | "en-IN";
  assistant_reply: string;
  provider_used: string;
  mode: "demo" | "live";
  fallback_note?: string | null;
  requires_confirmation: boolean;
  pending_confirmation?: PendingConfirmation | null;
  executed_action?: ExecutedActionSummary | null;
  source_citation?: SourceCitation | null;
  safety_blocked: boolean;
  emergency_escalated?: boolean;
  caller_id_verified?: boolean;
  caller_id_masked?: string | null;
  appointment_reference?: string | null;
  conversation_ended?: boolean;
  phone_capture?: PhoneCaptureState | null;
  transcript: TranscriptEntry[];
}

export interface ConversationHistoryResponse {
  session_id: string;
  preferred_language: string;
  pending_confirmation?: PendingConfirmation | null;
  transcript: TranscriptEntry[];
}
