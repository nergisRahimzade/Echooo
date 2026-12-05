/**
 * MOCK backend for the C1 Confirm screen. NOT the real Echo API.
 *
 * In-memory only. It copies the rules the real backend must enforce (B1, B4, B5) so the screen
 * can be built and tested before Backend is done, but passing against this mock proves nothing
 * about the real endpoints. The screen shows a "MOCK" badge whenever this adapter is in use.
 *
 * Rules mirrored from the Project Overview's play contract:
 *   - wrong or missing token -> 401
 *   - fix always makes a new version; confirm approves the latest version only (else 409)
 *   - /speak plays only if the caller owns the sentence, the version is the latest, and the
 *     caller's latest approval for that version is "confirm" (else 403)
 */

import { ConfirmApiError, type Approval, type ConfirmApi, type FixInput, type RecognizedSentence, type SentenceVersion } from "./types";

type Step = "recognize" | "fix" | "confirm" | "cancel" | "speak";

export interface MockOptions {
  /** The token this mock accepts (pretend B1). */
  token: string;
  /** Returns the token the screen currently holds, read on every call (like the real adapter). */
  getToken: () => string | null;
  /** Delay per call, so double taps and stale replies can be tried by hand. */
  latencyMs?: number;
  /** Sentences that "recognition" returns, in turn. */
  script?: string[];
}

interface MockSentence {
  sentence_id: string;
  owner: string;
  versions: SentenceVersion[];
  approvals: Approval[];
}

// 44-byte silent WAV: stands in for the real voice audio. The screen reads mock audio aloud
// with the browser voice instead, and labels it MOCK.
const SILENT_WAV = Uint8Array.from(atob("UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA="), (c) => c.charCodeAt(0));

export class MockConfirmApi implements ConfirmApi {
  readonly kind = "mock" as const;
  private sentences = new Map<string, MockSentence>();
  private seq = 0;
  private scriptIndex = 0;
  private failNext: Partial<Record<Step, string>> = {};
  private opts: Required<MockOptions>;
  /** Everything /speak agreed to play, for tests and the dev panel. */
  readonly spoken: { sentence_id: string; version_id: string; text: string }[] = [];

  constructor(opts: MockOptions) {
    this.opts = {
      latencyMs: 400,
      script: ["I do not want coffee", "Can you open the window", "I need a break"],
      ...opts,
    };
  }

  /** Make the next call of `step` fail with this message (test failed confirmation, etc.). */
  failOnce(step: Step, message = `Mock ${step} failure`): void {
    this.failNext[step] = message;
  }

  setLatency(ms: number): void {
    this.opts.latencyMs = ms;
  }

  private id(prefix: string): string {
    this.seq += 1;
    return `mock-${prefix}-${this.seq}`;
  }

  private async gate(step: Step): Promise<string> {
    if (this.opts.latencyMs > 0) await new Promise((r) => setTimeout(r, this.opts.latencyMs));
    const token = this.opts.getToken();
    if (!token || token !== this.opts.token) throw new ConfirmApiError(401, "Not signed in");
    const fail = this.failNext[step];
    if (fail) {
      delete this.failNext[step];
      throw new ConfirmApiError(500, fail);
    }
    return token; // stands in for the user the token belongs to
  }

  private owned(user: string, sentenceId: string): MockSentence {
    const s = this.sentences.get(sentenceId);
    if (!s || s.owner !== user) throw new ConfirmApiError(404, "Sentence not found");
    return s;
  }

  private newVersion(s: MockSentence, text: string, author: SentenceVersion["author"]): SentenceVersion {
    const v: SentenceVersion = {
      version_id: this.id("v"),
      sentence_id: s.sentence_id,
      text,
      author,
      created_at: new Date().toISOString(),
      language: "en",
    };
    s.versions.push(v);
    return v;
  }

  private nextScripted(): string {
    const text = this.opts.script[this.scriptIndex % this.opts.script.length];
    this.scriptIndex += 1;
    return text;
  }

  async recognize(): Promise<RecognizedSentence> {
    const user = await this.gate("recognize");
    const s: MockSentence = { sentence_id: this.id("s"), owner: user, versions: [], approvals: [] };
    this.sentences.set(s.sentence_id, s);
    const version = this.newVersion(s, this.nextScripted(), "user");
    return { sentence_id: s.sentence_id, version };
  }

  async fix(sentenceId: string, input: FixInput): Promise<SentenceVersion> {
    const user = await this.gate("fix");
    const s = this.owned(user, sentenceId);
    if (input.kind === "say") return this.newVersion(s, this.nextScripted(), "user");
    const text = input.text.trim();
    if (!text) throw new ConfirmApiError(422, "The sentence is empty");
    return this.newVersion(s, text, input.kind === "helper" ? "helper" : "user");
  }

  async confirm(sentenceId: string, versionId: string): Promise<Approval> {
    const user = await this.gate("confirm");
    const s = this.owned(user, sentenceId);
    const latest = s.versions[s.versions.length - 1];
    if (latest.version_id !== versionId) throw new ConfirmApiError(409, "Only the latest version can be confirmed");
    const a: Approval = { version_id: versionId, action: "confirm", at: new Date().toISOString() };
    s.approvals.push(a);
    return a;
  }

  async cancel(sentenceId: string, versionId: string): Promise<Approval> {
    const user = await this.gate("cancel");
    const s = this.owned(user, sentenceId);
    const a: Approval = { version_id: versionId, action: "cancel", at: new Date().toISOString() };
    s.approvals.push(a);
    return a;
  }

  async speak(sentenceId: string, versionId: string, signal?: AbortSignal): Promise<Blob> {
    const user = await this.gate("speak");
    if (signal?.aborted) throw new ConfirmApiError(0, "Aborted");
    const s = this.owned(user, sentenceId);
    const latest = s.versions[s.versions.length - 1];
    if (latest.version_id !== versionId) throw new ConfirmApiError(403, "Not the latest version");
    // Play contract step 3: the caller's latest approval FOR THIS VERSION must be "confirm"
    // (a cancel of this version after its confirm wins; approvals of other versions don't count).
    const forVersion = s.approvals.filter((a) => a.version_id === versionId);
    const last = forVersion[forVersion.length - 1];
    if (!last || last.action !== "confirm") throw new ConfirmApiError(403, "Not approved");
    this.spoken.push({ sentence_id: sentenceId, version_id: versionId, text: latest.text });
    return new Blob([SILENT_WAV], { type: "audio/wav" });
  }

  /** Mock-only: the text of a version, so the screen can read mock audio aloud. Not part of ConfirmApi. */
  textOf(sentenceId: string, versionId: string): string | null {
    return this.sentences.get(sentenceId)?.versions.find((v) => v.version_id === versionId)?.text ?? null;
  }
}
