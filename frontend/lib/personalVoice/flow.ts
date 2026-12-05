/**
 * C4: personal-voice creation flow as a pure reducer, so it is unit-testable without React.
 * `req` is a request counter: a design/save response is applied only if it carries the current one,
 * so a late reply for an older description (or after cancel / user change) is dropped.
 */

import type { DesignPreview, PersonalVoice } from "./api";

export type Phase = "idle" | "describing" | "generating" | "choosing" | "saving" | "saved";

export interface FlowState {
  phase: Phase;
  description: string;
  previews: DesignPreview[];
  sampleText: string;
  selected: string | null; // generated_voice_id
  name: string;
  req: number;
  error: string | null;
  saved: PersonalVoice | null;
}

export const initialFlow: FlowState = {
  phase: "idle",
  description: "",
  previews: [],
  sampleText: "",
  selected: null,
  name: "",
  req: 0,
  error: null,
  saved: null,
};

export type FlowAction =
  | { type: "start" }
  | { type: "describe"; description: string }
  | { type: "generate" }
  | { type: "designOk"; req: number; previews: DesignPreview[]; text: string }
  | { type: "designFail"; req: number; error: string }
  | { type: "select"; id: string }
  | { type: "name"; name: string }
  | { type: "save" }
  | { type: "saveOk"; req: number; voice: PersonalVoice }
  | { type: "saveFail"; req: number; error: string }
  | { type: "rejectAll" }
  | { type: "cancel" };

export const MIN_DESCRIPTION = 1; // real limits are not agreed with the backend yet

export function canGenerate(s: FlowState): boolean {
  return (s.phase === "describing" || s.phase === "choosing") && s.description.trim().length >= MIN_DESCRIPTION;
}
export function canSave(s: FlowState): boolean {
  return s.phase === "choosing" && s.selected !== null && s.name.trim().length > 0;
}

export function flowReducer(s: FlowState, a: FlowAction): FlowState {
  switch (a.type) {
    case "start":
      return { ...initialFlow, phase: "describing", req: s.req + 1 };
    case "describe":
      if (s.phase !== "describing" && s.phase !== "choosing") return s;
      return { ...s, description: a.description };
    case "generate":
      if (!canGenerate(s)) return s; // also blocks a second tap while generating
      return { ...s, phase: "generating", previews: [], selected: null, error: null, req: s.req + 1 };
    case "designOk":
      if (a.req !== s.req || s.phase !== "generating") return s;
      return {
        ...s,
        phase: a.previews.length ? "choosing" : "describing",
        previews: a.previews,
        sampleText: a.text,
        error: a.previews.length ? null : "empty",
      };
    case "designFail":
      if (a.req !== s.req || s.phase !== "generating") return s;
      return { ...s, phase: "describing", error: a.error };
    case "select":
      if (s.phase !== "choosing" || !s.previews.some((p) => p.generated_voice_id === a.id)) return s;
      return { ...s, selected: a.id };
    case "name":
      return { ...s, name: a.name };
    case "save":
      if (!canSave(s)) return s; // blocks duplicate save
      return { ...s, phase: "saving", error: null, req: s.req + 1 };
    case "saveOk":
      if (a.req !== s.req || s.phase !== "saving") return s;
      return { ...s, phase: "saved", saved: a.voice, previews: [] };
    case "saveFail":
      if (a.req !== s.req || s.phase !== "saving") return s;
      return { ...s, phase: "choosing", error: a.error };
    case "rejectAll":
      if (s.phase !== "choosing") return s;
      return { ...s, phase: "describing", previews: [], selected: null, error: null, req: s.req + 1 };
    case "cancel":
      return { ...initialFlow, req: s.req + 1 };
  }
}
