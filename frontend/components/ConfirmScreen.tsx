"use client";

/**
 * C1 Confirm screen (Coby): record -> one sentence in large text -> Hear it privately ->
 * Confirm / Fix / Cancel. Nothing plays out loud until Confirm succeeds (B4) and the backend
 * agrees to play that exact version (B5).
 *
 * Built from Echo v1's pieces and conventions: HoldToRecord, ThinkingAnimation, the spoken
 * prompts in lib/prompts.ts, the browser voice in lib/speech.ts, the theme colours, and the
 * app language from lib/i18n.tsx (words under "confirm" in locales/en.json and locales/tr.json).
 *
 * Accessibility (Echo v1 docs/ACCESSIBILITY.md): every button is at least 96 px tall with an icon
 * and a word, one choice at a time, high-contrast theme colours. No step depends on reading: each
 * new version is spoken privately as soon as it appears, and "Say it again" plays v1's spoken prompt.
 *
 * Replaces, for v2, Echo v1's TalkScreen behaviours that the current rules forbid: auto-speaking
 * above a score, the 5-second auto-approval, a helper fix that speaks without the user's Confirm,
 * and the private check through /tts in the chosen voice.
 *
 * C2: "Show to listener" opens components/ListenerView with lib/confirm/listener.ts's view of this
 * flow: "Not approved — can't play" until B4 approves the current version, then that exact text.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, ArrowLeft, Check, Headphones, Loader2, Mic, Pencil, Send, UserRound, Users, Volume2, X } from "lucide-react";
import HoldToRecord from "@/components/HoldToRecord";
import ListenerView from "@/components/ListenerView";
import ThinkingAnimation from "@/components/ThinkingAnimation";
import { createConfirmApi, type ConfirmApiMode } from "@/lib/confirm/adapter";
import { listenerDisplay } from "@/lib/confirm/listener";
import { provenance, type Current, type FixMode } from "@/lib/confirm/machine";
import { useConfirmFlow } from "@/lib/confirm/useConfirmFlow";
import LearnedPanel from "@/components/LearnedPanel";
import { mockLearnedSource, realLearnedSource } from "@/lib/learned/sources";
import type { LearnedTarget } from "@/lib/learned/learned";
import { loadUser } from "@/lib/user";
import type { FixInput } from "@/lib/confirm/types";
import { useI18n } from "@/lib/i18n";
import { playPrompt } from "@/lib/prompts";
import { currentSessionId } from "@/lib/session";

const BIG =
  "flex min-h-24 w-full items-center justify-center gap-3 rounded-3xl px-4 text-2xl font-bold shadow-lg transition motion-safe:active:scale-95 disabled:cursor-not-allowed disabled:opacity-60 focus-visible:outline-4 focus-visible:outline-offset-2 focus-visible:outline-primary";

/** Translate a key under "confirm" in locales/*.json. */
type Tr = (key: string, vars?: Record<string, string | number>) => string;

export default function ConfirmScreen({ mode }: { mode?: ConfirmApiMode }) {
  const { t, lang: uiLang } = useI18n();
  const tr: Tr = (key, vars) => t(`confirm.${key}`, vars);
  const api = useMemo(() => createConfirmApi(mode), [mode]);
  const [sessionId, setSessionId] = useState("");
  // eslint-disable-next-line react-hooks/set-state-in-effect -- sessionStorage is only readable after mount
  useEffect(() => setSessionId(currentSessionId()), []);
  const flow = useConfirmFlow(api, sessionId);
  const s = flow.machine.state;
  const versionId = "cur" in s && s.cur ? s.cur.version.version_id : null;

  // C3: only a user approval from Confirm (C1 machine) is a learning target; cancel/unconfirmed fixes never are.
  const cur = "cur" in s ? s.cur : null;
  const approved = cur?.approval ? { sentenceId: cur.sentenceId, versionId: cur.approval.versionId } : null;
  const learnedTarget: LearnedTarget | null = useMemo(
    () => (approved ? { userId: loadUser()?.user_id ?? "", ...approved } : null),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [approved?.sentenceId, approved?.versionId],
  );
  const targetRef = useRef<LearnedTarget | null>(null);
  targetRef.current = learnedTarget;
  // MOCK only when the confirm API itself is the mock (dev boundary); real mode uses GET /traces/latest.
  const learnedSource = useMemo(() => (api.kind === "mock" ? mockLearnedSource(() => targetRef.current) : realLearnedSource), [api]);

  // Say each new version privately as soon as it appears, so the user hears the whole sentence.
  const { preview } = flow;
  useEffect(() => {
    if (versionId && s.kind === "review") void preview();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only when a new version arrives
  }, [versionId]);

  const openFix = (m: FixMode) => {
    flow.openFix(m);
    if (m === "say") void playPrompt("sayAgain", uiLang); // spoken, quietly, for the user
  };

  const busy = s.kind === "submittingFix" || s.kind === "confirming" || s.kind === "cancelling";
  const canRecordNew = s.kind === "idle" || s.kind === "played" || s.kind === "cancelled" || (s.kind === "error" && !s.cur);

  return (
    <div className="mx-auto flex w-full max-w-xl flex-1 flex-col gap-6 px-4 py-6">
      <h1 className="sr-only">{tr("heading")}</h1>

      {api.kind === "mock" && (
        <p role="note" className="rounded-xl border-2 border-dashed border-danger px-3 py-2 text-center font-bold text-danger" data-testid="mock-badge">
          {tr("mock")}
        </p>
      )}

      <section className="flex min-h-48 flex-1 flex-col items-center justify-center gap-6" aria-live="polite">
        {s.kind === "recognizing" && <ThinkingAnimation />}

        {"cur" in s && s.cur && s.kind !== "cancelling" && <Sentence cur={s.cur} tr={tr} />}

        {(s.kind === "review" || s.kind === "submittingFix" || s.kind === "confirming") && (
          <ReviewButtons
            tr={tr}
            busy={busy}
            waiting={s.kind === "confirming" ? "confirm" : s.kind === "submittingFix" ? "fix" : null}
            onPreview={flow.preview}
            onConfirm={flow.confirm}
            onFix={() => openFix("edit")}
            onCancel={flow.cancel}
          />
        )}

        {s.kind === "fixing" && (
          <FixPanel key={s.cur.version.version_id} tr={tr} mode={s.mode} onMode={openFix} onBack={flow.closeFix} onSubmit={flow.submitFix} />
        )}

        {(s.kind === "approved" || s.kind === "playing") && (
          <div className="flex w-full flex-col items-center gap-4">
            <div
              role="status"
              data-testid="playing-marker"
              className={`flex w-full items-center justify-center gap-4 rounded-3xl bg-success p-6 text-3xl font-bold text-success-foreground ${s.kind === "playing" ? "motion-safe:animate-pulse" : ""}`}
            >
              {s.kind === "playing" ? <Volume2 aria-hidden className="h-12 w-12" /> : <Loader2 aria-hidden className="h-12 w-12 motion-safe:animate-spin" />}
              {s.kind === "playing" ? tr("playing") : tr("approvedLoading")}
              {api.kind === "mock" && <span className="text-base font-semibold">{tr("mockVoice")}</span>}
            </div>
            <div className="grid w-full grid-cols-2 gap-4">
              <button type="button" onClick={() => openFix("edit")} className={`${BIG} bg-primary text-primary-foreground`} data-testid="fix-while-playing">
                <Pencil aria-hidden className="h-9 w-9" /> {tr("fix")}
              </button>
              <button type="button" onClick={flow.cancel} className={`${BIG} border-2 border-danger bg-surface text-danger`} data-testid="stop">
                <X aria-hidden className="h-9 w-9" /> {tr("stop")}
              </button>
            </div>
          </div>
        )}

        {s.kind === "cancelling" && <p className="text-2xl font-semibold">{tr("cancelling")}</p>}
        {s.kind === "cancelled" && (
          <p className="text-2xl font-semibold" data-testid="cancelled">
            {tr("cancelled")}
          </p>
        )}
        {s.kind === "played" && <p className="text-xl text-muted">{tr("played")}</p>}

        {s.kind === "error" && (
          <div role="alert" className="flex w-full flex-col items-center gap-4 text-center">
            <AlertTriangle aria-hidden className="h-16 w-16 text-danger" />
            <p className="text-2xl font-semibold" data-testid="error-message">
              {tr(s.message)}
            </p>
            <button type="button" onClick={s.cur ? flow.dismissError : flow.reset} className={`${BIG} border-2 border-border bg-surface`}>
              <ArrowLeft aria-hidden className="h-9 w-9" /> {s.cur ? tr("backToSentence") : tr("tryAgain")}
            </button>
          </div>
        )}
      </section>

      {/* C3: what Echo learned from the confirmed fix (compact, below the controls). */}
      <LearnedPanel source={learnedSource} target={learnedTarget} tr={(k, v) => t(`confirm.${k}`, v)} />

      {/* C2: the listener view shows this same flow; opening it never approves or plays anything. */}
      {s.kind !== "idle" && (
        <section className="flex flex-col">
          <ListenerView display={listenerDisplay(flow.machine)} mock={api.kind === "mock"} labelled />
        </section>
      )}

      {canRecordNew && sessionId && (
        <section className="flex flex-col items-center gap-4">
          <HoldToRecord onRecorded={(rec) => void flow.record(rec.blob)} />
        </section>
      )}
    </div>
  );
}

/** The one candidate sentence, large, with who edited it and whether the user approved it. */
function Sentence({ cur, tr }: { cur: Current; tr: Tr }) {
  const p = provenance(cur);
  return (
    <div className="flex w-full flex-col items-center gap-3 text-center">
      <p className="text-4xl font-bold leading-tight [overflow-wrap:anywhere] sm:text-5xl" lang={cur.version.language} data-testid="candidate-sentence">
        {cur.version.text}
      </p>
      <p className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1 text-lg" data-testid="provenance">
        <span>{tr("version", { n: p.versionNumber })}</span>
        <span className="flex items-center gap-1">
          {p.editedBy === "helper" ? <Users aria-hidden className="h-5 w-5" /> : <UserRound aria-hidden className="h-5 w-5" />}
          {p.editedBy === "helper" ? tr("editedByHelper") : tr("fromYou")}
        </span>
        <span className={`flex items-center gap-1 font-semibold ${p.approvedBy ? "text-success" : "text-danger"}`}>
          {p.approvedBy ? <Check aria-hidden className="h-5 w-5" /> : <X aria-hidden className="h-5 w-5" />}
          {p.approvedBy ? tr("approvedByYou") : tr("notApproved")}
        </span>
      </p>
    </div>
  );
}

function ReviewButtons(props: {
  tr: Tr;
  busy: boolean;
  waiting: "confirm" | "fix" | null;
  onPreview: () => void;
  onConfirm: () => void;
  onFix: () => void;
  onCancel: () => void;
}) {
  const { tr } = props;
  return (
    <div className="flex w-full flex-col gap-4">
      {/* Keyboard / switch users land on "hear it", never straight on Confirm (as in v1's CheckPanel). */}
      <button type="button" onClick={props.onPreview} disabled={props.busy} autoFocus className={`${BIG} border-4 border-primary bg-surface text-primary`} data-testid="hear-privately" aria-describedby="hear-help">
        <Headphones aria-hidden className="h-9 w-9" /> {tr("hearPrivately")}
      </button>
      <p id="hear-help" className="-mt-2 text-center text-muted">
        {tr("hearHelp")}
      </p>
      <button type="button" onClick={props.onConfirm} disabled={props.busy} className={`${BIG} bg-success text-success-foreground`} data-testid="confirm">
        {props.waiting === "confirm" ? <Loader2 aria-hidden className="h-10 w-10 motion-safe:animate-spin" /> : <Check aria-hidden className="h-10 w-10" />}
        {props.waiting === "confirm" ? tr("confirming") : tr("confirm")}
      </button>
      <div className="grid grid-cols-2 gap-4">
        {/* Fix and Cancel stay available while Confirm is pending: the late Confirm reply is then ignored. */}
        <button type="button" onClick={props.onFix} disabled={props.waiting === "fix"} className={`${BIG} bg-primary text-primary-foreground`} data-testid="fix">
          {props.waiting === "fix" ? <Loader2 aria-hidden className="h-9 w-9 motion-safe:animate-spin" /> : <Pencil aria-hidden className="h-9 w-9" />}
          {props.waiting === "fix" ? tr("saving") : tr("fix")}
        </button>
        <button type="button" onClick={props.onCancel} className={`${BIG} bg-danger text-danger-foreground`} data-testid="cancel">
          <X aria-hidden className="h-9 w-9" /> {tr("cancel")}
        </button>
      </div>
    </div>
  );
}

const MODES: { mode: FixMode; key: string; Icon: typeof Mic }[] = [
  { mode: "say", key: "sayAgain", Icon: Mic },
  { mode: "edit", key: "typeIt", Icon: Pencil },
  { mode: "helper", key: "helperTypes", Icon: Users },
];

function FixPanel({
  tr,
  mode,
  onMode,
  onBack,
  onSubmit,
}: {
  tr: Tr;
  mode: FixMode;
  onMode: (m: FixMode) => void;
  onBack: () => void;
  onSubmit: (input: FixInput) => void;
}) {
  const [text, setText] = useState("");
  return (
    <div className="flex w-full flex-col gap-4" data-testid="fix-panel">
      <div className="grid grid-cols-3 gap-3" role="radiogroup" aria-label={tr("howToFix")}>
        {MODES.map(({ mode: m, key, Icon }) => (
          <button
            key={m}
            type="button"
            role="radio"
            aria-checked={mode === m}
            onClick={() => onMode(m)}
            className={`flex min-h-24 flex-col items-center justify-center gap-1 rounded-2xl border-4 p-2 text-lg font-semibold transition motion-safe:active:scale-95 focus-visible:outline-4 focus-visible:outline-offset-2 focus-visible:outline-primary ${mode === m ? "border-primary bg-primary text-primary-foreground" : "border-border bg-surface"}`}
          >
            <Icon aria-hidden className="h-8 w-8" /> {tr(key)}
          </button>
        ))}
      </div>

      {mode === "say" ? (
        <div className="flex flex-col items-center gap-2">
          <HoldToRecord onRecorded={(rec) => onSubmit({ kind: "say", audio: rec.blob })} />
        </div>
      ) : (
        <form
          className="flex flex-col gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (text.trim()) onSubmit({ kind: mode, text: text.trim() });
          }}
        >
          <label className="flex flex-col gap-2">
            <span className="flex items-center gap-2 text-lg font-semibold">
              {mode === "helper" ? <Users aria-hidden className="h-6 w-6" /> : <Pencil aria-hidden className="h-6 w-6" />}
              {mode === "helper" ? tr("helperQuestion") : tr("typeQuestion")}
            </span>
            <textarea
              autoFocus
              value={text}
              onChange={(e) => setText(e.target.value)}
              rows={3}
              maxLength={500}
              className="rounded-2xl border-2 border-border bg-surface p-4 text-2xl outline-none focus:border-primary focus-visible:outline-4 focus-visible:outline-offset-2 focus-visible:outline-primary"
              data-testid="fix-text"
            />
          </label>
          <button type="submit" disabled={!text.trim()} className={`${BIG} bg-primary text-primary-foreground`} data-testid="fix-submit">
            <Send aria-hidden className="h-9 w-9" /> {tr("saveVersion")}
          </button>
        </form>
      )}

      <button type="button" onClick={onBack} className={`${BIG} border-2 border-border bg-surface`} data-testid="fix-back">
        <ArrowLeft aria-hidden className="h-9 w-9" /> {tr("back")}
      </button>
    </div>
  );
}
