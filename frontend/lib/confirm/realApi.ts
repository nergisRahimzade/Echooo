/**
 * REAL backend adapter for the C1 Confirm screen.
 *
 * Only what the Echo v2 documents define is implemented:
 *   - speak(): POST /speak {sentence_id, version_id} with the user's token (B5), via lib/api.ts.
 * Not implemented on purpose, because Backend has not published these yet:
 *   - recognize(): v1 POST /translate returns utterance_id, not sentence_id + version (B3).
 *   - fix() / confirm() / cancel(): B4 routes in routes/sentences.py have no documented paths.
 * Each throws a 501 ConfirmApiError that says so. Wire them up one by one as Backend ships them;
 * do not guess paths.
 */

import { ApiError, speakApproved } from "@/lib/api";
import { ConfirmApiError, type Approval, type ConfirmApi, type RecognizedSentence, type SentenceVersion } from "./types";

function notYet(what: string): never {
  throw new ConfirmApiError(501, `${what} is not connected yet: Backend has not documented this route.`);
}

export class RealConfirmApi implements ConfirmApi {
  readonly kind = "real" as const;

  async recognize(): Promise<RecognizedSentence> {
    return notYet("Recognition with sentence versions (B3)");
  }

  async fix(): Promise<SentenceVersion> {
    return notYet("Fix (B4)");
  }

  async confirm(): Promise<Approval> {
    return notYet("Confirm (B4)");
  }

  async cancel(): Promise<Approval> {
    return notYet("Cancel (B4)");
  }

  async speak(sentenceId: string, versionId: string, signal?: AbortSignal): Promise<Blob> {
    try {
      return await speakApproved(sentenceId, versionId, signal);
    } catch (err) {
      if (err instanceof ApiError) throw new ConfirmApiError(err.status, err.message);
      throw err;
    }
  }
}
