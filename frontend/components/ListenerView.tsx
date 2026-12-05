"use client";

import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { AlertTriangle, Ban, CheckCircle2, FlipVertical2, Hourglass, Loader2, Maximize2, Volume2, X } from "lucide-react";
import type { ListenerDisplay } from "@/lib/confirm/listener";
import { useT } from "@/lib/i18n";

/**
 * "Show to listener": fills the whole screen so the other person can read the sentence.
 * Tap anywhere, the close button or Escape closes it and returns focus to the button that opened it.
 * The flip button turns it 180° for someone sitting opposite.
 *
 * C2: on the Confirm screen the content comes from C1's flow (lib/confirm/listener.ts). The view only
 * displays: opening, flipping or closing it never approves, never calls /speak and never touches
 * audio. Closing is not C1's Cancel. Before approval it shows "Not approved — can't play" and no
 * sentence text; once B4 approved the exact current version it shows that text in very large type,
 * with loading / playing / finished following the real audio events.
 */
export default function ListenerView({
  display,
  mock = false,
  labelled = false,
}: {
  display: ListenerDisplay;
  /** Show a MOCK strip: the pretend backend and browser voice are in use. */
  mock?: boolean;
  /** Show the word next to the icon on the open button (Confirm screen style). */
  labelled?: boolean;
}) {
  const t = useT();
  const [open, setOpen] = useState(false);
  const [flipped, setFlipped] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const trigger = triggerRef.current;
    closeRef.current?.focus();
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        setOpen(false);
        return;
      }
      if (e.key !== "Tab" || !dialogRef.current) return;
      // Keep keyboard focus inside the dialog.
      const items = Array.from(dialogRef.current.querySelectorAll<HTMLElement>("button:not([disabled])"));
      if (items.length === 0) return;
      const first = items[0];
      const last = items[items.length - 1];
      const active = document.activeElement;
      if (e.shiftKey && (active === first || !dialogRef.current.contains(active))) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && (active === last || !dialogRef.current.contains(active))) {
        e.preventDefault();
        first.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = overflow;
      trigger?.focus();
    };
  }, [open]);

  const text = display.kind === "approved" || display.kind === "caption" ? display.text : null;
  const textLang = display.kind === "approved" || display.kind === "caption" ? display.language : undefined;
  const state = display.kind === "approved" ? `approved-${display.phase}` : display.kind;

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        onClick={() => setOpen(true)}
        aria-label={labelled ? undefined : t("talk.showListener")}
        aria-haspopup="dialog"
        title={t("talk.showListener")}
        data-testid="show-listener"
        data-guide="show-listener"
        className={
          labelled
            ? "flex min-h-24 w-full items-center justify-center gap-3 rounded-3xl border-2 border-border bg-surface px-4 text-2xl font-bold shadow-lg transition motion-safe:active:scale-95 focus-visible:outline-4 focus-visible:outline-offset-2 focus-visible:outline-primary"
            : "flex h-16 w-16 items-center justify-center rounded-2xl border-2 border-border bg-surface transition motion-safe:active:scale-95 focus-visible:outline-4 focus-visible:outline-offset-2 focus-visible:outline-primary"
        }
      >
        <Maximize2 aria-hidden className={labelled ? "h-9 w-9" : "h-8 w-8"} />
        {labelled && t("talk.showListener")}
      </button>

      {open && (
        <div
          ref={dialogRef}
          role="dialog"
          aria-modal="true"
          aria-label={t("listener.dialog")}
          data-testid="listener-view"
          data-state={state}
          onClick={() => setOpen(false)}
          className="fixed inset-0 z-50 flex cursor-pointer flex-col bg-background text-foreground"
        >
          {mock && (
            <p role="note" className="m-3 shrink-0 rounded-xl border-2 border-dashed border-danger px-3 py-1 text-center text-base font-bold text-danger [@media(max-height:500px)]:m-2 [@media(max-height:500px)]:text-sm" data-testid="listener-mock">
              {t("listener.mock")}
            </p>
          )}

          {/* On short (landscape phone) screens the controls move to the side to leave height for the text. */}
          <div className="flex min-h-0 flex-1 flex-col [@media(max-height:500px)]:flex-row">
            {/* Scrolls rather than clips: a long sentence or large text zoom is never cut off. */}
            <div className="min-h-0 min-w-0 flex-1 overflow-y-auto">
              <div
                className="flex min-h-full flex-col items-center justify-center gap-6 px-5 py-6 motion-safe:transition-transform motion-safe:duration-300 [@media(max-height:500px)]:gap-3 [@media(max-height:500px)]:py-3"
                style={{ transform: flipped ? "rotate(180deg)" : undefined }}
              >
                <Status display={display} t={t} />
                {text !== null && (
                  <p
                    lang={textLang}
                    data-testid="listener-text"
                    className="w-full max-w-[60ch] text-center font-bold leading-tight"
                    style={sentenceStyle(text)}
                  >
                    {text}
                  </p>
                )}
              </div>
            </div>

            {/* Controls sit in their own row, never on top of the sentence. */}
            <div className="flex shrink-0 items-center justify-between gap-4 p-4 [@media(max-height:500px)]:flex-col-reverse [@media(max-height:500px)]:justify-start [@media(max-height:500px)]:p-3">
              <button
                ref={closeRef}
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  setOpen(false);
                }}
                aria-label={t("listener.close")}
                title={t("listener.close")}
                data-testid="close-listener"
                className="flex h-20 w-20 items-center justify-center rounded-2xl border-4 border-foreground bg-surface focus-visible:outline-4 focus-visible:outline-offset-2 focus-visible:outline-primary"
              >
                <X aria-hidden className="h-10 w-10" />
              </button>
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation(); // flipping must not close the view
                  setFlipped((f) => !f);
                }}
                aria-label={t("talk.flip")}
                title={t("talk.flip")}
                aria-pressed={flipped}
                data-testid="flip-listener"
                className="flex h-20 w-20 items-center justify-center rounded-2xl border-4 border-foreground bg-surface focus-visible:outline-4 focus-visible:outline-offset-2 focus-visible:outline-primary aria-pressed:border-primary aria-pressed:bg-primary aria-pressed:text-primary-foreground"
              >
                <FlipVertical2 aria-hidden className="h-10 w-10" />
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}

/**
 * Very large type that still fits: shorter sentences get bigger. The rem floor follows the user's
 * text zoom; the viewport terms keep it on screen in portrait and landscape. Never truncated:
 * words wrap (and break only if a single word is wider than the screen), and the area scrolls.
 */
function sentenceStyle(text: string): CSSProperties {
  const n = text.length;
  const fontSize =
    n <= 40
      ? "clamp(2.5rem, min(11vw, 16vh), 8rem)"
      : n <= 100
        ? "clamp(2.25rem, min(8vw, 11vh), 5.5rem)"
        : n <= 200
          ? "clamp(2rem, min(6vw, 8vh), 4rem)"
          : "clamp(1.75rem, min(4.5vw, 6vh), 3rem)";
  return { fontSize, overflowWrap: "anywhere", hyphens: "auto" };
}

function Status({ display, t }: { display: ListenerDisplay; t: (key: string) => string }) {
  if (display.kind === "caption") return null; // v1 /talk: plain caption, as before

  const big = "flex flex-wrap items-center justify-center gap-4 rounded-3xl px-6 py-4 text-center text-3xl font-bold sm:text-4xl";
  // Next to the approved sentence the status is smaller, so the sentence gets the room.
  const chip = "flex flex-wrap items-center justify-center gap-3 rounded-2xl px-5 py-2 text-center text-2xl font-bold";
  let body: ReactNode;
  let help: string | null = null;

  switch (display.kind) {
    case "empty":
      body = (
        <span className={`${big} text-muted`}>
          <Hourglass aria-hidden className="h-10 w-10 shrink-0" /> {t("listener.empty")}
        </span>
      );
      break;
    case "blocked":
      body = (
        <span className={`${big} border-4 border-danger text-danger`}>
          {display.reason === "confirming" ? (
            <Loader2 aria-hidden className="h-12 w-12 shrink-0 motion-safe:animate-spin" />
          ) : (
            <Ban aria-hidden className="h-12 w-12 shrink-0" />
          )}
          {display.reason === "confirming" ? t("listener.confirming") : t("listener.notApproved")}
        </span>
      );
      help = display.reason === "helperEdit" ? t("listener.helperEdit") : display.reason === "notApproved" ? t("listener.notApprovedHelp") : null;
      break;
    case "approved":
      body =
        display.phase === "playing" ? (
          <span className={`${chip} bg-success text-success-foreground motion-safe:animate-pulse`}>
            <Volume2 aria-hidden className="h-9 w-9 shrink-0" /> {t("listener.playing")}
          </span>
        ) : display.phase === "loading" ? (
          <span className={`${chip} border-4 border-success text-success`}>
            <Loader2 aria-hidden className="h-9 w-9 shrink-0 motion-safe:animate-spin" /> {t("listener.loading")}
          </span>
        ) : (
          <span className={`${chip} text-muted`}>
            <CheckCircle2 aria-hidden className="h-9 w-9 shrink-0" /> {t("listener.ended")}
          </span>
        );
      break;
    case "cancelled":
      body = (
        <span className={`${big} border-4 border-danger text-danger`}>
          <X aria-hidden className="h-12 w-12 shrink-0" /> {t("listener.cancelled")}
        </span>
      );
      break;
    case "failed":
      body = (
        <span className={`${big} border-4 border-danger text-danger`}>
          <AlertTriangle aria-hidden className="h-12 w-12 shrink-0" />
          {display.step === "speak" ? t("listener.failedSpeak") : t("listener.notApproved")}
        </span>
      );
      help = t("listener.failedHelp");
      break;
  }

  return (
    <div role="status" data-testid="listener-status" className="flex flex-col items-center gap-3">
      {body}
      {help && <span className="max-w-[40ch] text-center text-xl text-muted">{help}</span>}
    </div>
  );
}
