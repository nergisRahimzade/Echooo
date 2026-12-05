// C3 data sources. Real = GET /traces/latest through the shared authenticated client.
// MOCK = development-only fixture, chosen explicitly (never as a fallback for a failed request).
import { getLatestTrace } from "@/lib/api";
import type { LatestTrace, LearnedSource, LearnedTarget } from "./learned";

export const realLearnedSource: LearnedSource = { kind: "real", latestTrace: () => getLatestTrace() };

/** MOCK (dev only): pretends L7 learned one pattern from the confirmed sentence. Labelled in the UI. */
export function mockLearnedSource(target: () => LearnedTarget | null, fixesSoFar = 3): LearnedSource {
  let n = fixesSoFar;
  return {
    kind: "mock",
    async latestTrace(): Promise<LatestTrace> {
      const t = target();
      if (!t) throw new Error("mock: nothing confirmed");
      n += 1;
      return {
        sentence_id: t.sentenceId,
        version_id: t.versionId,
        confirmed: true,
        learning: { patterns: [{ text: "MOCK: the n in not is often dropped." }], fixes_learned_from: n },
      };
    },
  };
}
