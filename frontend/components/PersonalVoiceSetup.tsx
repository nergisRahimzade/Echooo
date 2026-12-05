"use client";

import { useEffect, useReducer, useRef, useState } from "react";
import { Loader2, Play, Square, Check } from "lucide-react";
import { useI18n } from "@/lib/i18n";
import { useUser } from "@/components/UserGate";
import { designVoice, errorKey, getPersonalVoice, savePersonalVoice, type PersonalVoice } from "@/lib/personalVoice/api";
import { canGenerate, canSave, flowReducer, initialFlow } from "@/lib/personalVoice/flow";

const btn = "min-h-14 rounded-2xl px-5 text-lg font-semibold focus-visible:outline focus-visible:outline-4 focus-visible:outline-primary disabled:opacity-50";

/** C4: personal voice status + creation flow. Design previews play here only, never via /speak. */
export default function PersonalVoiceSetup() {
  const { t } = useI18n();
  const user = useUser();
  const [s, dispatch] = useReducer(flowReducer, initialFlow);
  const [status, setStatus] = useState<PersonalVoice | null | "loading" | "error">("loading");
  const [playing, setPlaying] = useState<string | null>(null);
  const audio = useRef<HTMLAudioElement | null>(null);
  const url = useRef<string | null>(null);

  const stop = () => {
    audio.current?.pause();
    audio.current = null;
    if (url.current) URL.revokeObjectURL(url.current);
    url.current = null;
    setPlaying(null);
  };

  const loadStatus = () => {
    setStatus("loading");
    getPersonalVoice().then(setStatus, () => setStatus("error"));
  };
  // Reload on user change; cancel drops any in-flight design/save for the previous user.
  useEffect(() => {
    dispatch({ type: "cancel" });
    loadStatus();
    return stop;
  }, [user.user_id]);

  const play = (id: string, b64: string, type: string) => {
    stop();
    const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
    url.current = URL.createObjectURL(new Blob([bytes], { type }));
    const a = new Audio(url.current);
    audio.current = a;
    a.onended = stop;
    setPlaying(id);
    a.play().catch(stop);
  };

  const generate = () => {
    if (!canGenerate(s)) return;
    stop();
    const req = s.req + 1;
    dispatch({ type: "generate" });
    designVoice(s.description.trim()).then(
      (r) => dispatch({ type: "designOk", req, previews: r.previews, text: r.text }),
      (e) => dispatch({ type: "designFail", req, error: errorKey(e) }),
    );
  };
  const save = () => {
    if (!canSave(s) || !s.selected) return;
    stop();
    const req = s.req + 1;
    dispatch({ type: "save" });
    savePersonalVoice({ voice_name: s.name.trim(), voice_description: s.description.trim(), generated_voice_id: s.selected }).then(
      (v) => {
        dispatch({ type: "saveOk", req, voice: v });
        setStatus(v);
      },
      (e) => dispatch({ type: "saveFail", req, error: errorKey(e) }),
    );
  };
  const close = (type: "cancel" | "rejectAll") => {
    stop();
    dispatch({ type });
  };

  return (
    <section className="flex flex-col gap-3" aria-labelledby="personal-voice-heading" data-testid="personal-voice">
      <h3 id="personal-voice-heading" className="text-lg font-semibold">{t("settings.personal.title")}</h3>
      {status === "loading" && <Loader2 aria-label={t("common.loading")} className="h-8 w-8 animate-spin text-muted" />}
      {status === "error" && (
        <p role="alert" className="text-danger">
          {t("settings.personal.statusError")}{" "}
          <button type="button" className={`${btn} border-2 border-border`} onClick={loadStatus}>{t("settings.personal.retry")}</button>
        </p>
      )}
      {status && typeof status === "object" && <p className="text-muted">{t("settings.personal.ready")}</p>}
      {status === null && s.phase === "idle" && <p className="text-muted">{t("settings.personal.none")}</p>}
      <p className="text-sm text-muted">{t("settings.personal.speakNote")}</p>

      {s.phase === "idle" && status !== "loading" && (
        <button type="button" className={`${btn} bg-primary text-on-primary`} onClick={() => dispatch({ type: "start" })}>
          {t("settings.personal.create")}
        </button>
      )}

      {s.phase !== "idle" && s.phase !== "saved" && (
        <div className="flex flex-col gap-3 rounded-2xl border-2 border-border bg-surface p-4">
          <label className="flex flex-col gap-1">
            <span className="font-semibold">{t("settings.personal.describe")}</span>
            <textarea
              className="min-h-24 rounded-xl border-2 border-border bg-background p-3 text-lg focus-visible:outline focus-visible:outline-4 focus-visible:outline-primary"
              value={s.description}
              disabled={s.phase === "generating" || s.phase === "saving"}
              placeholder={t("settings.personal.describeHint")}
              onChange={(e) => dispatch({ type: "describe", description: e.target.value })}
            />
          </label>
          <button type="button" className={`${btn} bg-primary text-on-primary`} disabled={!canGenerate(s)} onClick={generate} aria-busy={s.phase === "generating"}>
            {s.phase === "generating" ? t("settings.personal.generating") : t("settings.personal.generate")}
          </button>

          {s.error && <p role="alert" className="text-danger">{t(`settings.personal.errors.${s.error}`)}</p>}

          {s.previews.length > 0 && (
            <div role="radiogroup" aria-label={t("settings.personal.previews")} className="flex flex-col gap-2">
              {s.sampleText && <p className="text-sm text-muted">“{s.sampleText}”</p>}
              {s.previews.map((p, i) => {
                const on = s.selected === p.generated_voice_id;
                const isPlaying = playing === p.generated_voice_id;
                return (
                  <div key={p.generated_voice_id} className={`flex items-center gap-2 rounded-2xl border-4 p-2 ${on ? "border-primary bg-primary/10" : "border-border"}`}>
                    <button type="button" role="radio" aria-checked={on} className={`${btn} flex-1 text-left`} onClick={() => dispatch({ type: "select", id: p.generated_voice_id })}>
                      {on && <Check aria-hidden className="mr-2 inline h-5 w-5" />}
                      {t("settings.personal.option", { n: String(i + 1) })}
                    </button>
                    <button
                      type="button"
                      className={`${btn} border-2 border-border`}
                      aria-label={isPlaying ? t("settings.personal.stop") : t("settings.personal.play", { n: String(i + 1) })}
                      onClick={() => (isPlaying ? stop() : play(p.generated_voice_id, p.audio_base_64, p.media_type))}
                    >
                      {isPlaying ? <Square aria-hidden /> : <Play aria-hidden />}
                    </button>
                  </div>
                );
              })}
              <label className="flex flex-col gap-1">
                <span className="font-semibold">{t("settings.personal.name")}</span>
                <input
                  className="min-h-14 rounded-xl border-2 border-border bg-background px-3 text-lg focus-visible:outline focus-visible:outline-4 focus-visible:outline-primary"
                  value={s.name}
                  disabled={s.phase === "saving"}
                  onChange={(e) => dispatch({ type: "name", name: e.target.value })}
                />
              </label>
              <button type="button" className={`${btn} bg-primary text-on-primary`} disabled={!canSave(s)} onClick={save} aria-busy={s.phase === "saving"}>
                {s.phase === "saving" ? t("settings.personal.saving") : t("settings.personal.save")}
              </button>
              <button type="button" className={`${btn} border-2 border-border`} disabled={s.phase === "saving"} onClick={() => close("rejectAll")}>
                {t("settings.personal.rejectAll")}
              </button>
            </div>
          )}
          <button type="button" className={`${btn} border-2 border-border`} onClick={() => close("cancel")}>
            {t("settings.personal.cancel")}
          </button>
        </div>
      )}
      {s.phase === "saved" && <p role="status" className="font-semibold text-primary">{t("settings.personal.savedOk")}</p>}
    </section>
  );
}
