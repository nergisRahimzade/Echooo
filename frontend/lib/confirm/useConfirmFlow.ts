"use client";

/**
 * C1: runs the Confirm-screen flow (machine.ts) against a ConfirmApi and the device's audio.
 *
 * All side effects live here; every one checks the machine first:
 *   - /speak is called only with speakTarget(), i.e. the version the backend just approved.
 *   - After every await, the reply is passed back through the machine, which drops it if the
 *     user has moved on (fix, cancel, new recording).
 *   - Fix, Confirm and Cancel stop any preview or playback that is running.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { speak, stopSpeaking } from "@/lib/speech";
import { SPEECH_RATE, stopVoice } from "@/lib/voice";
import { initial, previewStillValid, reduce, speakTarget, type Event, type FixMode, type Machine } from "./machine";
import { ConfirmApiError, type ConfirmApi, type FixInput, type Language } from "./types";

/** A locales key (under "confirm") for what went wrong (the screen shows it in the app language). */
function message(err: unknown, fallback: string): string {
  if (err instanceof ConfirmApiError) {
    if (err.status === 0) return "err.unreachable";
    if (err.status === 401) return "err.signedOut";
    if (err.status === 403) return "err.refused";
    if (err.status === 409) return "err.changed";
    if (err.status === 501) return "err.notConnected";
  }
  return fallback;
}

/** Mock adapters can say what text a version holds, so mock "audio" is read aloud by the browser. */
function mockText(api: ConfirmApi, sentenceId: string, versionId: string): string | null {
  const maybe = api as ConfirmApi & { textOf?: (s: string, v: string) => string | null };
  return api.kind === "mock" && typeof maybe.textOf === "function" ? maybe.textOf(sentenceId, versionId) : null;
}

export function useConfirmFlow(api: ConfirmApi, sessionId: string) {
  const ref = useRef<Machine>(initial);
  const [machine, setMachine] = useState<Machine>(initial);
  const opRef = useRef(0);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  /** Settles the playback promise when playback is stopped early (pause fires no "ended"). */
  const endPlaybackRef = useRef<(() => void) | null>(null);

  const send = useCallback((e: Event) => {
    ref.current = reduce(ref.current, e);
    setMachine(ref.current);
  }, []);
  const nextOp = () => ++opRef.current;

  /** Stop every sound and in-flight /speak request. */
  const stopAll = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    const a = audioRef.current;
    if (a) {
      a.pause();
      a.onplaying = a.onended = a.onerror = null;
      audioRef.current = null;
    }
    endPlaybackRef.current?.();
    endPlaybackRef.current = null;
    stopSpeaking();
    stopVoice(); // also any spoken prompt from lib/prompts.ts
  }, []);

  useEffect(() => stopAll, [stopAll]);

  const record = useCallback(
    async (audio: Blob) => {
      const op = nextOp();
      send({ type: "RECORDED", op });
      if (ref.current.state.kind !== "recognizing") return;
      try {
        send({ type: "RECOGNIZED", op, sentence: await api.recognize(audio, sessionId) });
      } catch (err) {
        send({ type: "FAILED", op, step: "recognize", message: message(err, "err.recognize") });
      }
    },
    [api, sessionId, send],
  );

  /** Also allowed while Confirm is pending or the approved version plays: stops audio and any /speak in flight. */
  const openFix = useCallback(
    (mode: FixMode) => {
      const k = ref.current.state.kind;
      if (k === "confirming" || k === "approved" || k === "playing") stopAll();
      send({ type: "FIX_OPEN", mode });
    },
    [send, stopAll],
  );
  const closeFix = useCallback(() => send({ type: "FIX_CLOSE" }), [send]);

  const submitFix = useCallback(
    async (input: FixInput) => {
      const s = ref.current.state;
      if (s.kind !== "fixing") return;
      stopAll();
      const op = nextOp();
      send({ type: "FIX_SUBMIT", op, author: input.kind === "helper" ? "helper" : "user" });
      try {
        send({ type: "FIX_DONE", op, version: await api.fix(s.cur.sentenceId, input) });
      } catch (err) {
        send({ type: "FAILED", op, step: "fix", message: message(err, "err.fix") });
      }
    },
    [api, send, stopAll],
  );

  const playBlob = useCallback(
    (blob: Blob, sentenceId: string, versionId: string, language: Language, onStarted: () => void): Promise<void> => {
      const text = mockText(api, sentenceId, versionId);
      if (text !== null) {
        // MOCK: the browser voice stands in. "Playing" starts on the utterance's own start event.
        let failed = false;
        return speak(text, language, { rate: SPEECH_RATE, volume: 1, onStart: onStarted, onError: () => (failed = true) }).then(() => {
          if (failed) throw new Error("playback failed");
        });
      }
      return new Promise<void>((resolve, reject) => {
        const url = URL.createObjectURL(blob);
        const a = new Audio(url);
        audioRef.current = a;
        const done = (ok: boolean) => {
          URL.revokeObjectURL(url);
          if (audioRef.current === a) audioRef.current = null;
          if (endPlaybackRef.current === stopEarly) endPlaybackRef.current = null;
          if (ok) resolve();
          else reject(new Error("playback failed"));
        };
        const stopEarly = () => done(true); // the caller's op check ignores the PLAY_ENDED that follows
        endPlaybackRef.current = stopEarly;
        a.onplaying = () => onStarted(); // the audio is actually coming out (not just loaded)
        a.onended = () => done(true);
        a.onerror = () => done(false);
        a.play().catch(() => done(false));
      });
    },
    [api],
  );

  const confirm = useCallback(async () => {
    const s = ref.current.state;
    if (s.kind !== "review") return; // double taps and taps mid-request do nothing
    stopAll();
    const op = nextOp();
    send({ type: "CONFIRM", op });
    const { sentenceId, version } = s.cur;
    try {
      send({ type: "CONFIRMED", op, approval: await api.confirm(sentenceId, version.version_id) });
    } catch (err) {
      send({ type: "FAILED", op, step: "confirm", message: message(err, "err.confirm") });
      return;
    }
    const target = speakTarget(ref.current, op);
    if (!target) return; // cancelled, or the server approved something else
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      const blob = await api.speak(target.sentenceId, target.versionId, controller.signal);
      if (!speakTarget(ref.current, op)) return; // cancelled while the audio was loading
      // PLAY_STARTED comes from the audio's own start event; the machine ignores it if the user moved on.
      await playBlob(blob, target.sentenceId, target.versionId, version.language, () => send({ type: "PLAY_STARTED", op }));
      send({ type: "PLAY_ENDED", op });
    } catch (err) {
      if (controller.signal.aborted) return;
      send({ type: "FAILED", op, step: "speak", message: message(err, "err.speak") });
    } finally {
      if (abortRef.current === controller) abortRef.current = null;
    }
  }, [api, send, stopAll, playBlob]);

  const cancel = useCallback(async () => {
    const s = ref.current.state;
    if (!("cur" in s) || !s.cur || s.kind === "cancelling") return;
    stopAll();
    const op = nextOp();
    send({ type: "CANCEL", op });
    try {
      await api.cancel(s.cur.sentenceId, s.cur.version.version_id);
      send({ type: "CANCELLED", op });
    } catch (err) {
      send({ type: "FAILED", op, step: "cancel", message: message(err, "err.cancel") });
    }
  }, [api, send, stopAll]);

  /** "Hear it privately": the browser's on-device voice, no server call, never the personal voice. */
  const preview = useCallback(async () => {
    const s = ref.current.state;
    if (s.kind !== "review" && s.kind !== "fixing") return;
    const op = nextOp();
    send({ type: "PREVIEW_START", op });
    if (!previewStillValid(ref.current, op)) return;
    await speak(s.cur.version.text, s.cur.version.language, { rate: SPEECH_RATE, volume: 1 });
    send({ type: "PREVIEW_END", op });
  }, [send]);

  const dismissError = useCallback(() => send({ type: "DISMISS_ERROR" }), [send]);
  const reset = useCallback(() => {
    stopAll();
    nextOp();
    send({ type: "RESET" });
  }, [send, stopAll]);

  return { machine, record, openFix, closeFix, submitFix, confirm, cancel, preview, dismissError, reset };
}
