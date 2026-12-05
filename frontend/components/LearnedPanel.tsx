"use client";
// C3 What Echo learned panel (Coby): one plain line per new pattern from L7, plus the fix count.
// Refreshes only when the user's Confirm is approved (C1 machine), never on cancel or an unconfirmed fix.
import { useEffect, useReducer, useRef } from "react";
import { loadLearned, reduceLearned, type LearnedSource, type LearnedTarget } from "@/lib/learned/learned";

type Tr = (key: string, vars?: Record<string, string | number>) => string;

export default function LearnedPanel({ source, target, tr }: { source: LearnedSource; target: LearnedTarget | null; tr: Tr }) {
  const [view, dispatch] = useReducer(reduceLearned, { kind: "idle" });
  const req = useRef(0);
  const key = target ? `${target.userId}|${target.sentenceId}|${target.versionId}` : "";
  useEffect(() => {
    if (!target) return;
    void loadLearned(source, target, ++req.current, dispatch);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, source]);

  if (view.kind === "idle") return null;
  return (
    <section aria-live="polite" aria-labelledby="learned-title" data-testid="learned-panel"
      className="rounded-2xl border border-border bg-surface p-4 text-sm">
      <h2 id="learned-title" className="font-semibold">
        {tr("learned.title")}
        {source.kind === "mock" && <span className="ml-2 rounded-full bg-warning/20 px-2 text-xs" data-testid="learned-mock">{tr("learned.mock")}</span>}
      </h2>
      {view.kind === "loading" && <p className="text-muted">{tr("learned.loading")}</p>}
      {view.kind === "empty" && <p className="text-muted">{tr("learned.empty")}</p>}
      {view.kind === "error" && <p className="text-danger">{tr("learned.error")}</p>}
      {view.kind === "ready" && (
        <>
          <ul className="mt-1 list-none space-y-1">
            {view.lines.map((l, i) => <li key={i}>{tr("learned.line", { pattern: l })}</li>)}
          </ul>
          <p className="mt-2 text-muted" data-testid="learned-count">
            {view.count === null ? tr("learned.countUnknown") : tr("learned.count", { n: view.count })}
          </p>
        </>
      )}
    </section>
  );
}
