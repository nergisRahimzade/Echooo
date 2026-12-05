/**
 * Typed client for the Echo backend. One function per endpoint in the API contract
 * (docs/Echo-Build-Tasks.md). Every screen talks to the server only through this file.
 *
 * Echo v2 (C1, Coby): two additions to v1's client:
 *  - B1: every request carries `Authorization: Bearer <token>` once the user has a token (lib/user.ts).
 *  - B5: speakApproved() calls POST /speak with only {sentence_id, version_id}: never text, never a voice id.
 */

import { loadToken } from "@/lib/user";

export const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").replace(/\/$/, "");

// ---------- Shared types ----------

export type Language = "tr" | "en";
/** What the frontend should do with a translation result. */
export type TranslateAction = "speak" | "check";
/** What to show after feedback: speak it, ask to repeat, call a helper, or nothing. */
export type NextAction = "speak" | "repeat" | "helper" | "done";
export type Verdict = "up" | "down";

export interface Health {
  status: "ok";
  db: "connected" | "disconnected" | "not configured";
  features?: { tts: "elevenlabs" | "browser"; embeddings: "voyage" | "spelling" };
}

export interface Phrase {
  id: string;
  text: string;
  category: "greetings" | "needs" | "feelings" | "questions" | "yes_no";
  icon: string;
}

export type WordKind = "person" | "place" | "pet" | "other";

export interface PersonalWord {
  word: string;
  kind: WordKind;
}

export interface TranslateResult {
  utterance_id: string;
  sentence: string;
  score: number;
  action: TranslateAction;
  language: Language;
  attempt: number;
  reason: string;
  score_parts: { score: number; agent_confidence: number; candidate_agreement: number; sound_match: number };
  timings: Record<string, number>;
}

export interface FeedbackResult {
  ok: boolean;
  next_action: NextAction;
}

// ---------- Low-level helpers ----------

export class ApiError extends Error {
  status: number;
  // Field written out (not a `public status` parameter property) so Node can run this file in tests.
  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

/** Adds the signed-in user's token (B1) to a request's headers. No token yet: headers unchanged. */
function withAuth(init: RequestInit = {}): RequestInit {
  const token = loadToken();
  if (!token) return init;
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${token}`);
  return { ...init, headers };
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, withAuth(init));
  } catch {
    throw new ApiError(0, "Cannot reach the Echo server.");
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* body was not JSON */
    }
    throw new ApiError(res.status, detail);
  }
  return res.json() as Promise<T>;
}

function postJson<T>(path: string, body: unknown): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

/** File name with an extension that matches the recording's real format. */
function audioFileName(audio: Blob): string {
  if (audio.type.includes("mp4")) return "audio.mp4";
  if (audio.type.includes("ogg")) return "audio.ogg";
  if (audio.type.includes("wav")) return "audio.wav";
  return "audio.webm";
}

// ---------- Endpoints ----------

export function getHealth(): Promise<Health> {
  return request<Health>("/health");
}

export interface User {
  user_id: string;
  name: string;
  main_language: Language | "both";
  threshold: number;
  created_at: string;
  /** The voice Echo speaks with (an id from GET /voices). */
  voice: string;
}

export type VoiceKind = "woman" | "man" | "girl" | "boy";

export interface VoiceOption {
  id: string;
  name: string;
  kind: VoiceKind;
  /** Short description key: settings.voiceStyles.<style> */
  style: string;
}

export interface VoiceList {
  /** false = the server has no ElevenLabs key; the browser's own voice is used. */
  enabled: boolean;
  default: string;
  voices: VoiceOption[];
  /** Voice kinds the server has not set up yet (child voices). */
  missing: VoiceKind[];
}

/** Sign up. `mainLanguage` "both" = the user mixes Turkish and English.
 * The reply carries the user's B1 token, returned only this once: save it with saveToken(). */
export function createUser(
  name: string,
  mainLanguage: Language | "both",
  consent: boolean,
): Promise<{ user_id: string; token: string }> {
  return postJson("/users", { name, main_language: mainLanguage, consent });
}

export function getUser(userId: string): Promise<User> {
  return request<User>(`/users/${encodeURIComponent(userId)}`);
}

/** Change the user's settings (the voice Echo speaks with). */
export function updateUser(userId: string, changes: { voice: string }): Promise<User> {
  return request<User>(`/users/${encodeURIComponent(userId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(changes),
  });
}

/** The ready-trained demo account (404 when none was loaded with scripts/seed_demo.py). */
export function getDemoUser(): Promise<User> {
  return request<User>("/demo");
}

export function getVoices(): Promise<VoiceList> {
  return request<VoiceList>("/voices");
}

export function getPhrases(lang: Language): Promise<Phrase[]> {
  return request<Phrase[]>(`/phrases?lang=${lang}`);
}

export function enroll(params: {
  userId: string;
  phraseText: string;
  phraseId?: string;
  language?: Language;
  audio: Blob;
}): Promise<{ sample_id: string }> {
  const form = new FormData();
  form.append("user_id", params.userId);
  form.append("phrase_text", params.phraseText);
  if (params.phraseId) form.append("phrase_id", params.phraseId);
  if (params.language) form.append("language", params.language);
  form.append("audio", params.audio, audioFileName(params.audio));
  return request("/enroll", { method: "POST", body: form });
}

export interface EnrollmentSample {
  sample_id: string;
  phrase_id: string | null;
  text: string;
  language: Language;
  created_at: string;
}

export function getSamples(userId: string): Promise<EnrollmentSample[]> {
  return request<EnrollmentSample[]>(`/enroll?user_id=${encodeURIComponent(userId)}`);
}

export function addWords(userId: string, words: PersonalWord[]): Promise<{ ok: boolean }> {
  return postJson("/words", { user_id: userId, words });
}

export function getWords(userId: string): Promise<PersonalWord[]> {
  return request<PersonalWord[]>(`/words?user_id=${encodeURIComponent(userId)}`);
}

export function deleteWord(userId: string, word: string): Promise<{ ok: boolean }> {
  return request(`/words?user_id=${encodeURIComponent(userId)}&word=${encodeURIComponent(word)}`, {
    method: "DELETE",
  });
}

export function translate(params: {
  userId: string;
  sessionId: string;
  audio: Blob;
}): Promise<TranslateResult> {
  const form = new FormData();
  form.append("user_id", params.userId);
  form.append("session_id", params.sessionId);
  form.append("audio", params.audio, audioFileName(params.audio));
  return request("/translate", { method: "POST", body: form });
}

export interface Turn {
  speaker: "user" | "other person";
  text: string;
}

/** Save what the other person said (typed by a helper) so the agent knows the topic. */
export function addTurn(userId: string, sessionId: string, text: string): Promise<{ turn_id: string }> {
  return postJson("/turns", { user_id: userId, session_id: sessionId, text });
}

export function getTurns(userId: string, sessionId: string, n = 10): Promise<Turn[]> {
  return request<Turn[]>(
    `/turns?user_id=${encodeURIComponent(userId)}&session_id=${encodeURIComponent(sessionId)}&n=${n}`,
  );
}

export function sendFeedback(params: {
  utteranceId: string;
  verdict: Verdict;
  finalText?: string;
  /** true when a spoken sentence simply got no thumbs-down within 5 seconds */
  auto?: boolean;
}): Promise<FeedbackResult> {
  return postJson("/feedback", {
    utterance_id: params.utteranceId,
    verdict: params.verdict,
    final_text: params.finalText,
    auto: params.auto ?? false,
  });
}

/** Returns mp3 audio for the sentence, in the chosen voice (server default when omitted). */
export async function tts(text: string, language: Language, voice?: string): Promise<Blob> {
  let res: Response;
  try {
    res = await fetch(
      `${API_URL}/tts`,
      withAuth({
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, language, voice }),
      }),
    );
  } catch {
    throw new ApiError(0, "Cannot reach the Echo server.");
  }
  if (!res.ok) throw new ApiError(res.status, res.statusText);
  return res.blob();
}

export interface Progress {
  learned: number;
  corrected: number;
  enrollment_samples: number;
  personal_words: number;
  threshold: number;
  milestone: number;
  fraction: number;
}

export function getProgress(userId: string): Promise<Progress> {
  return request<Progress>(`/users/${encodeURIComponent(userId)}/progress`);
}

/** Delete everything Echo stores about the user (documents, recordings, cached audio). */
export function deleteUserData(userId: string): Promise<{ ok: boolean }> {
  return request(`/users/${encodeURIComponent(userId)}/data`, { method: "DELETE" });
}

/**
 * B5 play contract: "play sentence S, version V". The backend looks up the text and the user's voice
 * and refuses (403) unless the caller owns the sentence, V is its latest version, the caller's
 * latest approval of V is "confirm", and the caller owns the voice.
 * Sends ONLY {sentence_id, version_id} plus the token. Never add text or a voice id here.
 * UNCONFIRMED with Backend: the reply is assumed to be the audio itself (audio/mpeg).
 */
export async function speakApproved(sentenceId: string, versionId: string, signal?: AbortSignal): Promise<Blob> {
  let res: Response;
  try {
    res = await fetch(
      `${API_URL}/speak`,
      withAuth({
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sentence_id: sentenceId, version_id: versionId }),
        signal,
      }),
    );
  } catch {
    throw new ApiError(0, signal?.aborted ? "Stopped." : "Cannot reach the Echo server.");
  }
  if (!res.ok) throw new ApiError(res.status, res.statusText);
  return res.blob();
}

/** C3: the caller's latest sentence trace (B7) with L7's learning result. Shape: lib/learned/learned.ts. */
export function getLatestTrace(): Promise<import("./learned/learned").LatestTrace> {
  return request("/traces/latest");
}
