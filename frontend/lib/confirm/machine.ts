/**
 * C1 Confirm screen: the flow as a pure state machine (no React, no network).
 *
 * speak -> one sentence -> (hear privately) -> Fix* -> Confirm -> B4 ok -> B5 /speak -> playing
 *
 * Safety rules this file enforces on the frontend side (the backend enforces the real ones):
 *  1. Every request carries an `op` number. A reply whose op is not the one the screen is
 *     waiting for is dropped. Fix and Cancel may be pressed while Confirm is pending or while
 *     the approved version plays; a slow Confirm reply that lands after them, or a preview
 *     that lands after a new version, changes nothing.
 *  2. Playback (/speak) may start only from the "approved" state, only for the version the
 *     backend said it approved, and only if that is still the current version.
 *  3. A fix always produces a new current version with no approval; Confirm must be pressed again.
 *  4. Only Confirm pressed on this screen records an approval, and it is the user's.
 *     A helper's edit shows "edited by helper, not approved yet".
 */

import type { Approval, Author, RecognizedSentence, SentenceVersion } from "./types";

export interface Current {
  sentenceId: string;
  /** The latest version: the only one that can be confirmed or played. */
  version: SentenceVersion;
  /** Every version of this sentence, oldest first, for the "who edited" history. */
  history: SentenceVersion[];
  /** Set only by a successful B4 confirm of `version`. Cleared by every fix. */
  approval: { versionId: string; by: "user"; at: string } | null;
}

export type FixMode = "say" | "edit" | "helper";

/** The step that failed, so the screen can offer the right retry. */
export type FailedStep = "recognize" | "fix" | "confirm" | "cancel" | "speak";

export type State =
  | { kind: "idle" }
  | { kind: "recognizing"; op: number }
  | { kind: "review"; cur: Current }
  | { kind: "fixing"; cur: Current; mode: FixMode }
  | { kind: "submittingFix"; cur: Current; op: number; author: Author }
  | { kind: "confirming"; cur: Current; op: number }
  /** B4 confirmed this exact version; /speak is about to be called. */
  | { kind: "approved"; cur: Current; op: number }
  /** Audio of the approved version is playing out loud. */
  | { kind: "playing"; cur: Current; op: number }
  | { kind: "played"; cur: Current }
  | { kind: "cancelling"; cur: Current; op: number }
  | { kind: "cancelled" }
  /** `message` is a key under "confirm" in locales/*.json (e.g. "err.confirm"); the screen shows it in the app language. */
  | { kind: "error"; step: FailedStep; message: string; cur: Current | null };

export interface Machine {
  state: State;
  /** Private preview in flight: may play only if it is still for the current version. */
  preview: { op: number; versionId: string } | null;
}

export type Event =
  | { type: "RECORDED"; op: number }
  | { type: "RECOGNIZED"; op: number; sentence: RecognizedSentence }
  | { type: "FIX_OPEN"; mode: FixMode }
  | { type: "FIX_CLOSE" }
  | { type: "FIX_SUBMIT"; op: number; author: Author }
  | { type: "FIX_DONE"; op: number; version: SentenceVersion }
  | { type: "CONFIRM"; op: number }
  | { type: "CONFIRMED"; op: number; approval: Approval }
  | { type: "PLAY_STARTED"; op: number }
  | { type: "PLAY_ENDED"; op: number }
  | { type: "CANCEL"; op: number }
  | { type: "CANCELLED"; op: number }
  | { type: "FAILED"; op: number; step: FailedStep; message: string }
  | { type: "PREVIEW_START"; op: number }
  | { type: "PREVIEW_END"; op: number }
  | { type: "DISMISS_ERROR" }
  | { type: "RESET" };

export const initial: Machine = { state: { kind: "idle" }, preview: null };

function opOf(s: State): number | null {
  return "op" in s ? s.op : null;
}

function curOf(s: State): Current | null {
  return "cur" in s ? s.cur : null;
}

/** States where the user can start a new action on the current sentence. */
function isSettled(s: State): s is Extract<State, { kind: "review" }> {
  return s.kind === "review";
}

export function reduce(m: Machine, e: Event): Machine {
  const s = m.state;
  const set = (state: State, preview = m.preview): Machine => ({ state, preview });

  switch (e.type) {
    case "RECORDED": {
      // A new recording replaces whatever was on screen (a new sentence), except mid-request.
      // Recording again as a Fix goes through FIX_SUBMIT instead.
      if (s.kind === "idle" || s.kind === "played" || s.kind === "cancelled" || (s.kind === "error" && s.cur === null))
        return set({ kind: "recognizing", op: e.op }, null);
      return m;
    }
    case "RECOGNIZED": {
      if (s.kind !== "recognizing" || s.op !== e.op) return m;
      const v = e.sentence.version;
      return set({ kind: "review", cur: { sentenceId: e.sentence.sentence_id, version: v, history: [v], approval: null } });
    }

    case "FIX_OPEN":
      // From review; to switch between say / edit / helper inside the Fix panel; or to change
      // the sentence while Confirm is pending or the approved version is loading / playing.
      // Leaving those states drops their op, so a late CONFIRMED or PLAY_* reply is ignored,
      // and the approval on screen is cleared: Confirm has to be pressed again.
      if (isSettled(s) || s.kind === "fixing") return set({ kind: "fixing", cur: s.cur, mode: e.mode });
      if (s.kind === "confirming" || s.kind === "approved" || s.kind === "playing")
        return set({ kind: "fixing", cur: { ...s.cur, approval: null }, mode: e.mode }, null);
      return m;
    case "FIX_CLOSE":
      return s.kind === "fixing" ? set({ kind: "review", cur: s.cur }) : m;
    case "FIX_SUBMIT":
      return s.kind === "fixing" ? set({ kind: "submittingFix", cur: s.cur, op: e.op, author: e.author }, null) : m;
    case "FIX_DONE": {
      if (s.kind !== "submittingFix" || s.op !== e.op) return m;
      if (e.version.sentence_id !== s.cur.sentenceId) {
        return set({ kind: "error", step: "fix", message: "err.wrongSentence", cur: s.cur });
      }
      // New version, no approval: Confirm has to be pressed again.
      const cur: Current = { ...s.cur, version: e.version, history: [...s.cur.history, e.version], approval: null };
      return set({ kind: "review", cur });
    }

    case "CONFIRM":
      // Only from review: double taps while confirming, and taps during fix, are ignored.
      return isSettled(s) ? set({ kind: "confirming", cur: s.cur, op: e.op }, null) : m;
    case "CONFIRMED": {
      if (s.kind !== "confirming" || s.op !== e.op) return m;
      if (e.approval.action !== "confirm" || e.approval.version_id !== s.cur.version.version_id) {
        return set({ kind: "error", step: "confirm", message: "err.wrongVersion", cur: { ...s.cur, approval: null } });
      }
      const cur: Current = { ...s.cur, approval: { versionId: e.approval.version_id, by: "user", at: e.approval.at } };
      return set({ kind: "approved", cur, op: e.op });
    }
    case "PLAY_STARTED":
      if (s.kind !== "approved" || s.op !== e.op) return m;
      return set({ kind: "playing", cur: s.cur, op: e.op });
    case "PLAY_ENDED":
      if ((s.kind !== "playing" && s.kind !== "approved") || s.op !== e.op) return m;
      return set({ kind: "played", cur: s.cur });

    case "CANCEL": {
      // Cancel is allowed at any point that has a sentence, including mid-confirm or mid-play:
      // the new op makes every older reply stale, so nothing more can start playing.
      const cur = curOf(s);
      if (!cur || s.kind === "cancelling") return m;
      return set({ kind: "cancelling", cur: { ...cur, approval: null }, op: e.op }, null);
    }
    case "CANCELLED":
      if (s.kind !== "cancelling" || s.op !== e.op) return m;
      return set({ kind: "cancelled" }, null);

    case "FAILED": {
      if (opOf(s) !== e.op) return m;
      const cur = curOf(s);
      // Any failure drops the approval on screen: to try again the user presses Confirm again,
      // and the backend decides afresh. Nothing is ever replayed from a remembered approval.
      return set({ kind: "error", step: e.step, message: e.message, cur: cur ? { ...cur, approval: null } : null }, null);
    }
    case "DISMISS_ERROR":
      if (s.kind !== "error") return m;
      return set(s.cur ? { kind: "review", cur: s.cur } : { kind: "idle" });

    case "PREVIEW_START": {
      const cur = curOf(s);
      if (!cur || (s.kind !== "review" && s.kind !== "fixing")) return m;
      return set(s, { op: e.op, versionId: cur.version.version_id });
    }
    case "PREVIEW_END":
      return m.preview?.op === e.op ? set(s, null) : m;

    case "RESET":
      return initial;
  }
}

// ---------- Questions the controller asks before doing anything with side effects ----------

/** May /speak be called right now, for this op? Returns the exact ids to send, or null. */
export function speakTarget(m: Machine, op: number): { sentenceId: string; versionId: string } | null {
  const s = m.state;
  if (s.kind !== "approved" || s.op !== op) return null;
  const a = s.cur.approval;
  if (!a || a.versionId !== s.cur.version.version_id) return null;
  return { sentenceId: s.cur.sentenceId, versionId: a.versionId };
}

/** May preview audio that finished loading for `op` start playing? Only if still the current version. */
export function previewStillValid(m: Machine, op: number): boolean {
  const cur = curOf(m.state);
  return !!m.preview && m.preview.op === op && !!cur && cur.version.version_id === m.preview.versionId;
}

/** Plain-language label for who wrote and who approved the current version. */
export function provenance(cur: Current): { editedBy: Author; approvedBy: "user" | null; versionNumber: number } {
  return {
    editedBy: cur.version.author,
    approvedBy: cur.approval?.versionId === cur.version.version_id ? "user" : null,
    versionNumber: cur.history.length,
  };
}
