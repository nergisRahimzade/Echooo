/**
 * C2 Listener view: what the person listening may see, derived only from C1's flow (machine.ts).
 *
 * This file decides nothing and starts nothing. It reads the same Machine the Confirm screen
 * runs, so the listener view can never get ahead of C1:
 *   - The sentence text is shown only when B4 approved this exact current version (approval
 *     versionId === version.version_id, by the user) and the flow reached approved / playing /
 *     played. Every other state shows a status with NO sentence text, so an unconfirmed
 *     candidate or a helper's edit is never presented as the listener's message.
 *   - "playing" comes from the machine's PLAY_STARTED, which the controller sends on the audio's
 *     own start event (not on the B4 reply or the B5 reply).
 *   - A fix, cancel, new recording or failure moves the machine out of those states (and clears
 *     the approval), so stale text disappears on the next render.
 */

import type { FailedStep, Machine } from "./machine";
import type { Language } from "./types";

export type ListenerDisplay =
  /** Nothing to show yet: no sentence, or a recording is being recognised. */
  | { kind: "empty" }
  /** A candidate exists but is not approved: playback is blocked. The text is deliberately absent. */
  | { kind: "blocked"; reason: "notApproved" | "helperEdit" | "confirming" }
  /** The approved current version. `phase` follows the real audio lifecycle. */
  | { kind: "approved"; phase: "loading" | "playing" | "ended"; text: string; language: Language }
  | { kind: "cancelled" }
  /** A step failed; the machine has already dropped the approval. */
  | { kind: "failed"; step: FailedStep }
  /**
   * Echo v1's /talk only (TalkScreen): a caption of what v1 already said aloud. It carries no
   * approval or playback claim and is never produced from the C1 machine.
   */
  | { kind: "caption"; text: string; language: string };

export function listenerDisplay(m: Machine): ListenerDisplay {
  const s = m.state;
  switch (s.kind) {
    case "idle":
    case "recognizing":
      return { kind: "empty" };
    case "review":
    case "fixing":
    case "submittingFix":
      return { kind: "blocked", reason: s.cur.version.author === "helper" ? "helperEdit" : "notApproved" };
    case "confirming":
      return { kind: "blocked", reason: "confirming" };
    case "approved":
    case "playing":
    case "played": {
      const { version, approval } = s.cur;
      // Belt and braces: the machine already guarantees this, but the listener must never show
      // text that is not the exact approved version.
      if (!approval || approval.by !== "user" || approval.versionId !== version.version_id) {
        return { kind: "blocked", reason: version.author === "helper" ? "helperEdit" : "notApproved" };
      }
      const phase = s.kind === "approved" ? "loading" : s.kind === "playing" ? "playing" : "ended";
      return { kind: "approved", phase, text: version.text, language: version.language };
    }
    case "cancelling":
    case "cancelled":
      return { kind: "cancelled" };
    case "error":
      return { kind: "failed", step: s.step };
  }
}
