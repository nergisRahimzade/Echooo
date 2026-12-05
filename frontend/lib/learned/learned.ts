// C3 "What Echo learned" panel: data contract and pure logic (no React, testable with node --test).
//
// EXPECTED INTERFACE (B7 + L7 are not built yet: backend/app/routes/traces.py is a docstring only).
//   GET /traces/latest  (Bearer token via lib/api.ts request(); the server scopes it to the caller)
//   -> { sentence_id: string, version_id: string, confirmed: boolean,
//        learning: { patterns: { text: string }[], fixes_learned_from: number | null } | null }
// `patterns` are L7's new patterns for that sentence, shown verbatim. `fixes_learned_from` is L7's
// authoritative count; null means unknown and the panel says so instead of guessing.
// INTEGRATION POINT: once B7/L7 land, check the field names above against the real response.

export interface LearnedPattern { text: string }
export interface TraceLearning { patterns: LearnedPattern[]; fixes_learned_from: number | null }
export interface LatestTrace {
  sentence_id: string;
  version_id: string;
  confirmed: boolean;
  learning: TraceLearning | null;
}
export interface LearnedSource {
  readonly kind: "mock" | "real";
  latestTrace(): Promise<LatestTrace>;
}

/** What we asked about: one user's approved version. Set only from a user approval on Confirm. */
export interface LearnedTarget { userId: string; sentenceId: string; versionId: string }

export type LearnedView =
  | { kind: "idle" }
  | { kind: "loading"; target: LearnedTarget; req: number }
  | { kind: "empty"; target: LearnedTarget }
  | { kind: "ready"; target: LearnedTarget; lines: string[]; count: number | null }
  | { kind: "error"; target: LearnedTarget; reason: "failed" | "mismatch" | "malformed" };

export type LearnedEvent =
  | { type: "REQUEST"; target: LearnedTarget; req: number }
  | { type: "RESULT"; req: number; trace: unknown }
  | { type: "FAILED"; req: number }
  | { type: "RESET" };

const sameTarget = (a: LearnedTarget, b: LearnedTarget) =>
  a.userId === b.userId && a.sentenceId === b.sentenceId && a.versionId === b.versionId;

function parse(trace: unknown): LatestTrace | null {
  if (!trace || typeof trace !== "object") return null;
  const t = trace as Record<string, unknown>;
  if (typeof t.sentence_id !== "string" || typeof t.version_id !== "string" || typeof t.confirmed !== "boolean") return null;
  if (t.learning === null || t.learning === undefined) return { ...(t as unknown as LatestTrace), learning: null };
  const l = t.learning as Record<string, unknown>;
  if (!Array.isArray(l.patterns)) return null;
  const patterns = l.patterns.filter((p): p is LearnedPattern => !!p && typeof (p as LearnedPattern).text === "string" && (p as LearnedPattern).text.trim() !== "");
  const c = l.fixes_learned_from;
  const count = typeof c === "number" && Number.isInteger(c) && c >= 0 ? c : null;
  return { sentence_id: t.sentence_id, version_id: t.version_id, confirmed: t.confirmed, learning: { patterns, fixes_learned_from: count } };
}

export function reduceLearned(v: LearnedView, e: LearnedEvent): LearnedView {
  switch (e.type) {
    case "RESET":
      return { kind: "idle" };
    case "REQUEST":
      return { kind: "loading", target: e.target, req: e.req };
    case "FAILED":
      return v.kind === "loading" && v.req === e.req ? { kind: "error", target: v.target, reason: "failed" } : v;
    case "RESULT": {
      // Late answers for an older request (another sentence, user or version) are dropped.
      if (v.kind !== "loading" || v.req !== e.req) return v;
      const t = parse(e.trace);
      if (!t) return { kind: "error", target: v.target, reason: "malformed" };
      // The latest trace must be the sentence version the user just confirmed, and confirmed.
      if (t.sentence_id !== v.target.sentenceId || t.version_id !== v.target.versionId || !t.confirmed)
        return { kind: "error", target: v.target, reason: "mismatch" };
      if (!t.learning || t.learning.patterns.length === 0) return { kind: "empty", target: v.target };
      return { kind: "ready", target: v.target, lines: t.learning.patterns.map((p) => p.text.trim()), count: t.learning.fixes_learned_from };
    }
  }
}

/** Fetch for a target; ignores the answer if a newer request started meanwhile (reduceLearned checks req). */
export async function loadLearned(
  source: LearnedSource,
  target: LearnedTarget,
  req: number,
  dispatch: (e: LearnedEvent) => void,
): Promise<void> {
  dispatch({ type: "REQUEST", target, req });
  try {
    dispatch({ type: "RESULT", req, trace: await source.latestTrace() });
  } catch {
    dispatch({ type: "FAILED", req }); // never falls back to mock data
  }
}

export { sameTarget };
