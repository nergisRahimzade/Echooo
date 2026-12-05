/**
 * C1 Confirm screen: the data the screen works with, and the one interface every backend
 * adapter (mock or real) must implement.
 *
 * Source of each shape (Project Overview > System design, Build Tasks B1-B5):
 *   - sentence_versions: version_id, sentence_id, user_id, text, author (user | helper), created_at
 *   - approvals:         version_id, user_id, action (confirm | cancel), at
 *   - POST /speak {sentence_id, version_id} with Authorization: Bearer <token>
 *
 * Anything marked UNCONFIRMED is not in the documents yet and must be checked with Backend
 * before the real adapter is wired up. The mock follows these guesses; the real adapter
 * must not invent them.
 */

export type Language = "tr" | "en";

/** Who wrote a version. A helper's version still needs the user's own Confirm. */
export type Author = "user" | "helper";

export interface SentenceVersion {
  version_id: string;
  sentence_id: string;
  text: string;
  author: Author;
  created_at: string;
  /** UNCONFIRMED: the docs list no language on a version; v1's /translate returns one. */
  language: Language;
}

export interface Approval {
  version_id: string;
  action: "confirm" | "cancel";
  at: string;
}

/** What recognition hands the Confirm screen: one sentence, version 1 (B3). */
export interface RecognizedSentence {
  sentence_id: string;
  version: SentenceVersion;
}

/** The three ways to fix (C1). "say" = say it again; "edit" = the user types; "helper" = a helper types. */
export type FixInput =
  | { kind: "say"; audio: Blob }
  | { kind: "edit"; text: string }
  | { kind: "helper"; text: string };

/** Error from an adapter. `status` is the HTTP status (0 = could not reach the server). */
export class ConfirmApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "ConfirmApiError";
    this.status = status;
  }
}

/**
 * Every call is made with the user's token (B1); the adapter adds it, callers never pass user ids.
 * The backend, not this interface, enforces ownership, latest-version approval and voice ownership.
 */
export interface ConfirmApi {
  /** "mock" or "real": shown on screen so a mock demo can never pass for the real thing. */
  readonly kind: "mock" | "real";

  /** Turn a recording into one candidate sentence (version 1). UNCONFIRMED: v1 /translate must return sentence_id + version. */
  recognize(audio: Blob, sessionId: string): Promise<RecognizedSentence>;

  /** B4 fix: always creates a NEW version of the same sentence. UNCONFIRMED route. */
  fix(sentenceId: string, input: FixInput): Promise<SentenceVersion>;

  /** B4 confirm: approves this version (backend rejects it unless it is the latest). UNCONFIRMED route. */
  confirm(sentenceId: string, versionId: string): Promise<Approval>;

  /** B4 cancel: records a cancel so nothing from this sentence can play. UNCONFIRMED route. */
  cancel(sentenceId: string, versionId: string): Promise<Approval>;

  /**
   * B5 POST /speak {sentence_id, version_id}: audio of the approved version in the user's voice.
   * Never sends text or a voice id. UNCONFIRMED: response format (assumed audio/mpeg).
   */
  speak(sentenceId: string, versionId: string, signal?: AbortSignal): Promise<Blob>;
}
