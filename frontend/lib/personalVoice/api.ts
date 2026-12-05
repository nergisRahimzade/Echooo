/**
 * C4: typed adapter for the PROPOSED personal-voice routes.
 *
 * As of Dec 5 the backend has the service (backend/app/services/voices.py create_personal_voice,
 * get_owned_voice) and POST /speak, but NO /voices/design or /voices/personal routes. Every call
 * here will 404 until those routes ship. Nothing here falls back to mock data on failure.
 */

import { API_URL } from "@/lib/api";
import { loadToken } from "@/lib/user";

export interface DesignPreview {
  generated_voice_id: string;
  audio_base_64: string;
  media_type: string;
  duration_secs: number;
}
export interface DesignResult {
  previews: DesignPreview[];
  text: string;
}
export interface PersonalVoice {
  voice_id: string;
  status: string;
}

/** Error from a personal-voice route. `code` is the server's `detail` string, e.g. "no_personal_voice". */
export class VoiceApiError extends Error {
  status: number;
  code: string;
  constructor(status: number, code: string) {
    super(code);
    this.name = "VoiceApiError";
    this.status = status;
    this.code = code;
  }
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = loadToken();
  if (!token) throw new VoiceApiError(401, "no_token");
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${token}`);
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, { ...init, headers });
  } catch {
    throw new VoiceApiError(0, "network");
  }
  if (!res.ok) {
    let code = res.statusText || String(res.status);
    try {
      const body = await res.json();
      if (typeof body.detail === "string") code = body.detail;
    } catch {
      /* not JSON */
    }
    throw new VoiceApiError(res.status, code);
  }
  return res.json() as Promise<T>;
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

/** PROPOSED POST /voices/design. Sends only the description; ElevenLabs supplies the sample text. */
export function designVoice(voice_description: string): Promise<DesignResult> {
  return call<DesignResult>("/voices/design", json({ voice_description }));
}

/** PROPOSED POST /voices/personal. Only resolves for a voice the server says is ready. */
export async function savePersonalVoice(body: {
  voice_name: string;
  voice_description: string;
  generated_voice_id: string;
}): Promise<PersonalVoice> {
  const v = await call<PersonalVoice>("/voices/personal", json(body));
  if (v.status !== "ready") throw new VoiceApiError(502, `not_ready:${v.status}`);
  return v;
}

/** PROPOSED GET /voices/personal. null = no personal voice yet (404 no_personal_voice), a normal state. */
export async function getPersonalVoice(): Promise<PersonalVoice | null> {
  try {
    return await call<PersonalVoice>("/voices/personal");
  } catch (e) {
    if (e instanceof VoiceApiError && e.status === 404) return null;
    throw e;
  }
}

/** Maps an error to a localized message key under settings.personal.errors. */
export function errorKey(e: unknown): "auth" | "service" | "unconfigured" | "missingRoute" | "network" | "generic" {
  if (!(e instanceof VoiceApiError)) return "generic";
  if (e.status === 401) return "auth";
  if (e.status === 502) return "service";
  if (e.status === 503) return "unconfigured";
  if (e.status === 404 || e.status === 405) return "missingRoute";
  if (e.status === 0) return "network";
  return "generic";
}
