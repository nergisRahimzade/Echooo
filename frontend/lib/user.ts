/**
 * The signed-up user, remembered in this browser's localStorage so a refresh keeps them.
 * (Storage can be blocked in private mode, so every access is wrapped in try/catch.)
 */

import type { Language } from "@/lib/api";

export type MainLanguage = Language | "both";

export interface SavedUser {
  user_id: string;
  name: string;
  main_language: MainLanguage;
  /** The voice Echo speaks with (GET /voices); missing = the server's default. */
  voice?: string;
}

const KEY = "echo.user";
/** B1 user token (Echo v2): kept next to the user it belongs to, see saveToken(). */
const TOKEN_KEY = "echo.token";

export function loadUser(): SavedUser | null {
  try {
    const raw = window.localStorage.getItem(KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as SavedUser;
    return parsed?.user_id ? parsed : null;
  } catch {
    return null;
  }
}

export function saveUser(user: SavedUser): void {
  try {
    window.localStorage.setItem(KEY, JSON.stringify(user));
  } catch {
    /* storage blocked: the user stays signed in until the tab closes */
  }
}

export function clearUser(): void {
  try {
    window.localStorage.removeItem(KEY);
    window.localStorage.removeItem(TOKEN_KEY); // signing out (or deleting data) drops the token too
  } catch {
    /* ignore */
  }
}

// ---------- B1 user token (Echo v2, C1) ----------
// Stored with the user_id it belongs to and handed out only while that same user is signed in,
// so switching users on this browser never sends an old token.
// NOT YET WIRED: Backend has not documented how B1 hands the token to the app (e.g. in the
// POST /users reply). When it does, call saveToken() there. Until then loadToken() returns null
// and requests go out without an Authorization header, exactly as in v1.

export function saveToken(userId: string, token: string): void {
  try {
    window.localStorage.setItem(TOKEN_KEY, JSON.stringify({ user_id: userId, token }));
  } catch {
    /* storage blocked: the token is lost on reload and the user must sign in again */
  }
}

/** The token of the user signed in right now, or null. */
export function loadToken(): string | null {
  try {
    const raw = window.localStorage.getItem(TOKEN_KEY);
    if (!raw) return null;
    const stored = JSON.parse(raw) as { user_id?: string; token?: string };
    const user = loadUser();
    if (!user || !stored.token || stored.user_id !== user.user_id) return null;
    return stored.token;
  } catch {
    return null;
  }
}

export function clearToken(): void {
  try {
    window.localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* ignore */
  }
}

/** The language to use for speaking prompts: "both" falls back to Turkish first. */
export function speakingLanguage(user: Pick<SavedUser, "main_language"> | null): Language {
  return user?.main_language === "en" ? "en" : "tr";
}
