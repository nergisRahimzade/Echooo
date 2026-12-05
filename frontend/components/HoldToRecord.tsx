"use client";

import { useEffect, useRef, useState } from "react";
import { Hand, Loader2, MicOff } from "lucide-react";
import { drawRing, newRingState, sampleRing } from "@/lib/micRing";
import { useRecorder, type Recording } from "@/lib/useRecorder";
import { useT } from "@/lib/i18n";
import { unlockAudio } from "@/lib/voice";

function formatTime(ms: number): string {
  const s = Math.floor(ms / 1000);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/**
 * The big round record button: tap once to start, tap again to stop.
 * Keyboard / switch access: Space or Enter works the same way.
 *
 * Dec 5 redesign (mic-visualizer live demo): a round mic with an audio-reactive ring of short
 * bars around it, no glow, a red dot while recording. The ring is drawn on a canvas straight from
 * the mic analyser every frame (lib/micRing.ts); under reduced motion it is one steady ring.
 */
export default function HoldToRecord({
  onRecorded,
  disabled = false,
}: {
  onRecorded: (rec: Recording) => void;
  disabled?: boolean;
}) {
  const t = useT();
  const [tooShort, setTooShort] = useState(false);
  const { status, elapsedMs, start, stop, getAnalyser, isRecording } = useRecorder({
    onRecorded,
    onTooShort: () => setTooShort(true),
  });
  // The "speak longer" hint disappears after a few seconds or when a new recording starts.
  useEffect(() => {
    if (!tooShort) return;
    const t = setTimeout(() => setTooShort(false), 3000);
    return () => clearTimeout(t);
  }, [tooShort]);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- reset hint when recording starts
    if (isRecording) setTooShort(false);
  }, [isRecording]);

  const busy = status === "starting";
  const blocked = disabled || status === "denied" || status === "unsupported";

  const toggle = () => {
    unlockAudio(); // lets Echo's answer play by itself later (phones block sound not started by a tap)
    if (blocked) return;
    if (isRecording || busy) stop();
    else start();
  };

  // Space and Enter already click a button; handled here so a held key doesn't start and stop over and over.
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key !== " " && e.key !== "Enter") return;
    e.preventDefault();
    if (!e.repeat) toggle();
  };
  // Space clicks on key-up in some browsers: cancel it so one press is one toggle.
  const onKeyUp = (e: React.KeyboardEvent) => {
    if (e.key === " " || e.key === "Enter") e.preventDefault();
  };

  const label =
    status === "denied"
      ? t("recorder.micBlocked")
      : status === "unsupported"
        ? t("recorder.unsupported")
        : isRecording
          ? t("recorder.recordingTap")
          : t("recorder.tapToTalk");

  const showBlocked = blocked && !disabled;

  return (
    <div className="flex w-full max-w-md flex-col items-center gap-2">
      <MicRing recording={isRecording} getAnalyser={getAnalyser}>
        <button
          type="button"
          aria-label={label}
          aria-pressed={isRecording}
          data-testid="record-button"
          data-recording={isRecording}
          data-guide="record"
          disabled={blocked}
          onClick={toggle}
          onKeyDown={onKeyDown}
          onKeyUp={onKeyUp}
          onContextMenu={(e) => e.preventDefault()}
          className={`relative grid h-full w-full place-items-center rounded-full text-primary-foreground focus-visible:outline-4 focus-visible:outline-offset-[6px] focus-visible:outline-primary disabled:opacity-50 motion-safe:active:scale-95 ${tooShort ? "animate-shake" : ""}`}
        >
          {/* The disc pulses with loud speech; the button (the tap target) itself stays still. */}
          <span
            aria-hidden
            className="absolute inset-0 rounded-full bg-primary shadow-md transition-transform duration-75"
            style={{ transform: "scale(var(--mic-scale, 1))" }}
          />
          {showBlocked ? (
            <MicOff aria-hidden className="relative h-1/2 w-1/2" strokeWidth={2.5} />
          ) : busy ? (
            <Loader2 aria-hidden className="relative h-1/2 w-1/2 animate-spin" strokeWidth={2.5} />
          ) : (
            <svg viewBox="28 26 44 44" aria-hidden className="relative h-[48%] w-[48%]">
              <path
                fill="currentColor"
                d="M42,34 A8,8 0 0,1 58,34 L58,48 A8,8 0 0,1 42,48 Z M66.9,46.7 A17.1,17.1 0 0,1 33.1,46.7 A2.1,2.1 0 0,1 37.3,46.0 A12.9,12.9 0 0,0 62.7,46.0 A2.1,2.1 0 0,1 66.9,46.7 Z M47.9,59 L52.1,59 L52.1,68 A2.1,2.1 0 0,1 47.9,68 Z"
              />
            </svg>
          )}
          {isRecording && (
            <span aria-hidden className="absolute right-[9%] top-[9%] h-[16%] w-[16%] rounded-full border-[3px] border-background bg-danger" />
          )}
        </button>
      </MicRing>

      <span className="text-center text-2xl font-semibold" aria-hidden>
        {label}
      </span>
      <span className={`font-mono text-xl tabular-nums text-muted ${isRecording ? "" : "invisible"}`} role="timer" aria-live="off" aria-hidden={!isRecording}>
        {formatTime(elapsedMs)}
      </span>

      {tooShort && (
        <p role="status" className="flex items-center gap-2 text-lg font-semibold text-danger" data-testid="too-short">
          <Hand aria-hidden className="h-7 w-7" />
          {t("recorder.speakLonger")}
        </p>
      )}
    </div>
  );
}

/** Button fraction of the ring's square (the button is 42% wide, 143 px on a 340 px stage). */
const BUTTON = 0.42;

/** The square stage: canvas ring behind, round button centred on top. */
function MicRing({
  recording,
  getAnalyser,
  children,
}: {
  recording: boolean;
  getAnalyser: () => AnalyserNode | null;
  children: React.ReactNode;
}) {
  const stageRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const stage = stageRef.current;
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (!stage || !canvas || !ctx) return;
    const reducedMq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const st = newRingState(performance.now());
    let raf = 0;

    const fit = () => {
      const r = canvas.getBoundingClientRect();
      const d = window.devicePixelRatio || 1;
      canvas.width = Math.round(r.width * d);
      canvas.height = Math.round(r.height * d);
      ctx.setTransform(d, 0, 0, d, 0, 0);
    };
    const frame = (now: number) => {
      const w = canvas.clientWidth;
      const h = canvas.clientHeight;
      const color = getComputedStyle(stage).getPropertyValue("--primary").trim() || "#22408f";
      const mode = !recording ? "idle" : reducedMq.matches ? "reduced" : "live";
      if (recording) sampleRing(st, getAnalyser(), now);
      const scale = drawRing(ctx, w, h, (w * BUTTON) / 2, color, mode, st, now);
      stage.style.setProperty("--mic-scale", String(scale));
      if (recording) raf = requestAnimationFrame(frame);
    };
    const redraw = () => {
      fit();
      if (!recording) frame(performance.now());
    };

    redraw();
    if (recording) raf = requestAnimationFrame(frame);
    // Idle ring: redraw only when the size or the theme colours change.
    const ro = new ResizeObserver(redraw);
    ro.observe(canvas);
    const mo = new MutationObserver(redraw);
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "class"] });
    const dark = window.matchMedia("(prefers-color-scheme: dark)");
    dark.addEventListener("change", redraw);
    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
      mo.disconnect();
      dark.removeEventListener("change", redraw);
      stage.style.setProperty("--mic-scale", "1");
    };
  }, [recording, getAnalyser]);

  return (
    <div ref={stageRef} className="relative aspect-square w-[min(80vw,340px)]">
      <canvas ref={canvasRef} aria-hidden data-testid="mic-ring" className="pointer-events-none absolute inset-0 h-full w-full" />
      <div className="absolute left-1/2 top-1/2 aspect-square w-[42%] -translate-x-1/2 -translate-y-1/2">{children}</div>
    </div>
  );
}
