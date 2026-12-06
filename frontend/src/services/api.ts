import type { HealthResponse } from "../types/health";
import type {
  AppointmentAuditLogItem,
  AppointmentItem,
  AvailabilityOverviewResponse,
  BitsbeeStatusResponse,
  ClinicInfoResponse,
  CrustdataDiscoverResponse,
  CyberwaveStatusResponse,
  HumanReviewTaskItem,
  OlostepKnowledgeResult,
  PreparedBookingResponse,
  QueueTokenItem,
} from "../types/integrations";
import type {
  ConversationHistoryResponse,
  TelephonySystemStatus,
  VoiceTurnRequest,
  VoiceTurnResponse,
} from "../types/voice";

const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL?.replace(/\/$/, "") || "http://127.0.0.1:8000";

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: {
      Accept: "application/json",
      ...(init?.body ? { "Content-Type": "application/json" } : {}),
      ...init?.headers,
    },
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`Request failed (${response.status}): ${detail}`);
  }
  return (await response.json()) as T;
}

export function fetchHealth(): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/api/health");
}

export function fetchVoiceGreeting(languageCode: string): Promise<{
  clinic_name: string;
  language: string;
  greeting_text: string;
}> {
  const qs = new URLSearchParams({ language_code: languageCode });
  return requestJson(`/api/voice/greeting?${qs.toString()}`);
}

export interface GlobalCapabilitiesResponse {
  providers: {
    asr: { provider: string; mode: string; configured: boolean; streaming?: boolean };
    tts: { provider: string; mode: string; configured: boolean; streaming?: boolean };
  };
}

export function fetchGlobalCapabilities(): Promise<GlobalCapabilitiesResponse> {
  return requestJson<GlobalCapabilitiesResponse>("/api/global/capabilities");
}

export async function transcribeAudioViaBackend(payload: {
  audioBase64: string;
  filename?: string;
  contentType?: string;
  languageCode?: string;
  mode?: string;
  sessionId?: string;
}): Promise<{
  transcript: string;
  language_code: string;
  detected_language: string;
  bcp47: string;
  confidence: number;
  provider: string;
}> {
  return requestJson("/api/voice/asr/transcribe", {
    method: "POST",
    body: JSON.stringify({
      audio_base64: payload.audioBase64,
      filename: payload.filename ?? "recording.webm",
      content_type: payload.contentType ?? "audio/webm",
      language_code: payload.languageCode ?? "auto",
      mode: payload.mode ?? undefined,
      session_id: payload.sessionId ?? undefined,
    }),
  });
}

export async function synthesizeSpeechStreamViaBackend(payload: {
  text: string;
  language: string;
  sessionId?: string;
  ttsId?: string;
  intent?: string;
  signal?: AbortSignal;
}): Promise<{ blob: Blob; firstChunkMs: number } | null> {
  const startedAt = performance.now();
  const response = await fetch(`${API_BASE_URL}/api/voice/tts/stream`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      text: payload.text,
      language: payload.language,
      session_id: payload.sessionId,
      tts_id: payload.ttsId,
      intent: payload.intent,
    }),
    signal: payload.signal,
  });
  if (response.status === 204) {
    return null;
  }
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`TTS stream failed (${response.status}): ${detail}`);
  }
  const serverHeader = Number(response.headers.get("X-TTS-First-Chunk-Ms") || "0");
  const clientMs = Math.round(performance.now() - startedAt);
  const blob = await response.blob();
  return {
    blob,
    firstChunkMs: serverHeader > 0 ? serverHeader : clientMs,
  };
}

export async function cancelBackendTts(sessionId: string, ttsId?: string): Promise<void> {
  if (!sessionId) return;
  try {
    await fetch(`${API_BASE_URL}/api/voice/tts/cancel`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId, tts_id: ttsId }),
    });
  } catch {
    // Best-effort cancellation cleanup
  }
}

export function sendVoiceTurn(
  payload: VoiceTurnRequest,
  signal?: AbortSignal
): Promise<VoiceTurnResponse> {
  return requestJson<VoiceTurnResponse>("/api/voice/turn", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}

export function fetchVoiceSession(sessionId: string): Promise<ConversationHistoryResponse> {
  return requestJson<ConversationHistoryResponse>(
    `/api/voice/sessions/${encodeURIComponent(sessionId)}`
  );
}

export async function resetVoiceSession(sessionId: string): Promise<void> {
  await requestJson<{ status: string }>(
    `/api/voice/sessions/${encodeURIComponent(sessionId)}`,
    { method: "DELETE" }
  );
}

export function fetchClinicInfo(): Promise<ClinicInfoResponse> {
  return requestJson<ClinicInfoResponse>("/api/clinic/info");
}

export function retrieveOlostepKnowledge(payload: {
  query?: string;
  url?: string;
  force_refresh?: boolean;
}): Promise<OlostepKnowledgeResult> {
  return requestJson<OlostepKnowledgeResult>("/api/integrations/olostep/retrieve", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function discoverHealthcareBusinesses(payload: {
  query: string;
  domain?: string;
  limit?: number;
}): Promise<CrustdataDiscoverResponse> {
  return requestJson<CrustdataDiscoverResponse>("/api/integrations/crustdata/discover", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchAppointments(): Promise<{ appointments: AppointmentItem[] }> {
  return requestJson<{ appointments: AppointmentItem[] }>("/api/appointments");
}

export function fetchAppointmentAvailability(
  date?: string,
  doctorId?: number
): Promise<AvailabilityOverviewResponse> {
  const params = new URLSearchParams();
  if (date) params.set("date", date);
  if (doctorId !== undefined) params.set("doctor_id", String(doctorId));
  const qs = params.toString();
  return requestJson<AvailabilityOverviewResponse>(
    `/api/appointments/availability${qs ? `?${qs}` : ""}`
  );
}

export function prepareAppointmentBooking(payload: {
  doctor_id: number;
  appointment_date: string;
  time_slot: string;
  patient_name: string;
  patient_phone: string;
  visit_type: string;
}): Promise<PreparedBookingResponse> {
  return requestJson<PreparedBookingResponse>("/api/appointments/prepare", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function confirmAppointmentBooking(payload: {
  doctor_id: number;
  appointment_date: string;
  time_slot: string;
  patient_name: string;
  patient_phone: string;
  visit_type: string;
  confirmed_by_patient: boolean;
  idempotency_key?: string;
}): Promise<{
  id: number;
  status: string;
  doctor_name: string;
  appointment_date: string;
  time_slot: string;
  patient_name: string;
  token_number: string;
}> {
  return requestJson("/api/appointments/confirm", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function rescheduleAppointmentWithConfirm(
  appointmentId: number,
  payload: {
    new_date: string;
    new_time_slot: string;
    confirmed_by_patient: boolean;
  }
): Promise<{
  id: number;
  status: string;
  doctor_name: string;
  appointment_date: string;
  time_slot: string;
}> {
  return requestJson(`/api/appointments/${appointmentId}/reschedule`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function cancelAppointmentWithConfirm(
  appointmentId: number,
  payload: { confirmed_by_patient: boolean; reason?: string }
): Promise<{ id: number; status: string }> {
  return requestJson(`/api/appointments/${appointmentId}/cancel`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchAppointmentAuditLogs(): Promise<{
  logs: AppointmentAuditLogItem[];
}> {
  return requestJson<{ logs: AppointmentAuditLogItem[] }>("/api/appointments/audit");
}

export function updateAppointmentStatus(
  appointmentId: number,
  status: "confirmed" | "completed" | "cancelled"
): Promise<{ id: number; status: string }> {
  return requestJson<{ id: number; status: string }>(
    `/api/appointments/${appointmentId}`,
    {
      method: "PATCH",
      body: JSON.stringify({ status }),
    }
  );
}

export function fetchQueueTokens(): Promise<{
  tokens: QueueTokenItem[];
  cyberwave: CyberwaveStatusResponse;
}> {
  return requestJson<{ tokens: QueueTokenItem[]; cyberwave: CyberwaveStatusResponse }>(
    "/api/queue/tokens"
  );
}

export function updateQueueTokenStatus(
  tokenId: number,
  status: "waiting" | "in_consultation" | "completed" | "skipped"
): Promise<{ id: number; status: string; cyberwave: Record<string, unknown> }> {
  return requestJson(`/api/queue/tokens/${tokenId}`, {
    method: "PATCH",
    body: JSON.stringify({ status }),
  });
}

export function exploreCyberwaveCatalog(query: string): Promise<{
  connected: boolean;
  mode: string;
  query: string;
  catalog_items: Array<Record<string, unknown>>;
  error?: string | null;
}> {
  return requestJson("/api/integrations/cyberwave/catalog", {
    method: "POST",
    body: JSON.stringify({ query, limit: 8 }),
  });
}

export function connectCyberwaveAsset(payload: {
  asset_key?: string;
  twin_id?: string;
}): Promise<{
  connected: boolean;
  mode: string;
  asset_key: string;
  twin_uuid?: string | null;
  error?: string | null;
}> {
  return requestJson("/api/integrations/cyberwave/connect", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function emitCyberwaveTokenEvent(payload: {
  token_number: string;
  token_status: string;
  doctor_name: string;
}): Promise<{
  synced: boolean;
  status: string;
  mode: string;
  detail: string;
}> {
  return requestJson("/api/integrations/cyberwave/token-event", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchBitsbeeStatus(): Promise<BitsbeeStatusResponse> {
  return requestJson<BitsbeeStatusResponse>("/api/integrations/bitsbee/status");
}

export function createHumanReviewTask(payload: {
  patient_name: string;
  reason: string;
  summary: string;
}): Promise<HumanReviewTaskItem> {
  return requestJson<HumanReviewTaskItem>("/api/integrations/human-review/tasks", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateHumanReviewTask(
  taskId: number,
  status: "pending_review" | "approved" | "resolved"
): Promise<HumanReviewTaskItem> {
  return requestJson<HumanReviewTaskItem>(`/api/integrations/human-review/tasks/${taskId}`, {
    method: "PATCH",
    body: JSON.stringify({ status }),
  });
}

export function resetDemoData(): Promise<{
  status: string;
  counts: Record<string, number>;
}> {
  return requestJson("/api/demo/reset", {
    method: "POST",
  });
}

export function fetchTelephonyStatus(): Promise<TelephonySystemStatus> {
  return requestJson<TelephonySystemStatus>("/api/telephony/status");
}

export { API_BASE_URL };
