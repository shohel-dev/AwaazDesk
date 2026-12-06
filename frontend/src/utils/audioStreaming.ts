export function downsampleFloat32ToPcm16(
  input: Float32Array,
  inputSampleRate: number,
  targetSampleRate = 16000
): Int16Array {
  if (input.length === 0) {
    return new Int16Array(0);
  }
  if (inputSampleRate <= 0 || targetSampleRate <= 0) {
    throw new Error("Sample rates must be positive integers.");
  }

  let resampled: Float32Array;
  if (inputSampleRate === targetSampleRate) {
    resampled = input;
  } else {
    const ratio = inputSampleRate / targetSampleRate;
    const newLength = Math.max(1, Math.round(input.length / ratio));
    resampled = new Float32Array(newLength);
    for (let i = 0; i < newLength; i += 1) {
      const srcPos = i * ratio;
      const idx = Math.floor(srcPos);
      const frac = srcPos - idx;
      const s0 = input[Math.min(idx, input.length - 1)] ?? 0;
      const s1 = input[Math.min(idx + 1, input.length - 1)] ?? s0;
      resampled[i] = s0 + (s1 - s0) * frac;
    }
  }

  const pcm16 = new Int16Array(resampled.length);
  for (let i = 0; i < resampled.length; i += 1) {
    const clamped = Math.max(-1, Math.min(1, resampled[i]));
    pcm16[i] = clamped < 0 ? Math.round(clamped * 0x8000) : Math.round(clamped * 0x7fff);
  }
  return pcm16;
}

export class FinalTranscriptDeduplicator {
  private seenKeys = new Set<string>();
  private lastNormalized = "";
  private lastAcceptedAt = 0;
  private readonly windowMs: number;

  constructor(windowMs = 2500) {
    this.windowMs = windowMs;
  }

  shouldProcess(
    transcript: string,
    isFinal: boolean,
    dedupKey?: string | null,
    nowMs = Date.now()
  ): boolean {
    if (!isFinal) {
      return false;
    }
    const normalized = transcript.trim().replace(/\s+/g, " ").toLowerCase();
    if (!normalized) {
      return false;
    }
    if (dedupKey && this.seenKeys.has(dedupKey)) {
      return false;
    }
    if (normalized === this.lastNormalized && nowMs - this.lastAcceptedAt < this.windowMs) {
      return false;
    }
    if (dedupKey) {
      this.seenKeys.add(dedupKey);
    }
    this.lastNormalized = normalized;
    this.lastAcceptedAt = nowMs;
    return true;
  }

  reset(): void {
    this.seenKeys.clear();
    this.lastNormalized = "";
    this.lastAcceptedAt = 0;
  }
}

export interface AudioPlaybackLike {
  paused: boolean;
  currentTime: number;
}

export function verifyAudioPlaybackStopped(audioEl: AudioPlaybackLike | null): boolean {
  if (!audioEl) {
    return true;
  }
  return audioEl.paused === true;
}

export function buildAsrWebSocketUrl(
  apiBaseUrl: string,
  params: {
    sessionId?: string;
    languageCode: string;
    mode?: string;
    sampleRate?: number;
    encoding?: string;
  }
): string {
  const normalizedBase = apiBaseUrl.replace(/\/$/, "");
  const wsBase = normalizedBase.startsWith("https://")
    ? `wss://${normalizedBase.slice("https://".length)}`
    : normalizedBase.startsWith("http://")
      ? `ws://${normalizedBase.slice("http://".length)}`
      : normalizedBase;

  const qs = new URLSearchParams();
  if (params.sessionId) qs.set("session_id", params.sessionId);
  qs.set("language_code", params.languageCode || "auto");
  if (params.mode) qs.set("mode", params.mode);
  qs.set("sample_rate", String(params.sampleRate ?? 16000));
  qs.set("encoding", params.encoding ?? "pcm_s16le");
  return `${wsBase}/api/voice/asr/ws?${qs.toString()}`;
}
