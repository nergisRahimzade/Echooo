// C3 "What Echo learned": pure logic tests with local fixtures (no API keys, no network).
import { test } from "node:test";
import assert from "node:assert/strict";
import { initial, reduce } from "../lib/confirm/machine.ts";
import { reduceLearned, loadLearned } from "../lib/learned/learned.ts";
import { MockConfirmApi } from "../lib/confirm/mockApi.ts";

const T = { userId: "u1", sentenceId: "s1", versionId: "v2" };
const trace = (over = {}) => ({ sentence_id: "s1", version_id: "v2", confirmed: true,
  learning: { patterns: [{ text: "the n in not is often dropped." }], fixes_learned_from: 7 }, ...over });
const run = (events) => events.reduce(reduceLearned, { kind: "idle" });
const src = (fn) => ({ kind: "real", latestTrace: fn });

test("shows returned patterns verbatim and the authoritative count", () => {
  const v = run([{ type: "REQUEST", target: T, req: 1 }, { type: "RESULT", req: 1, trace: trace() }]);
  assert.deepEqual(v, { kind: "ready", target: T, lines: ["the n in not is often dropped."], count: 7 });
});

test("missing count is shown as unknown, not guessed", () => {
  const v = run([{ type: "REQUEST", target: T, req: 1 },
    { type: "RESULT", req: 1, trace: trace({ learning: { patterns: [{ text: "x" }] } }) }]);
  assert.equal(v.kind, "ready"); assert.equal(v.count, null);
});

test("loading, then empty when L7 returned no new pattern", () => {
  let v = run([{ type: "REQUEST", target: T, req: 1 }]);
  assert.equal(v.kind, "loading");
  v = reduceLearned(v, { type: "RESULT", req: 1, trace: trace({ learning: { patterns: [], fixes_learned_from: 7 } }) });
  assert.equal(v.kind, "empty");
  v = run([{ type: "REQUEST", target: T, req: 1 }, { type: "RESULT", req: 1, trace: trace({ learning: null }) }]);
  assert.equal(v.kind, "empty");
});

test("request failure is an error state, never mock data", async () => {
  const seen = [];
  let v = { kind: "idle" };
  await loadLearned(src(async () => { throw new Error("500"); }), T, 1, (e) => { seen.push(e); v = reduceLearned(v, e); });
  assert.deepEqual(v, { kind: "error", target: T, reason: "failed" });
  assert.ok(!seen.some((e) => e.type === "RESULT"));
});

test("a completed request without a confirmed matching trace is not learning success", () => {
  for (const bad of [trace({ confirmed: false }), trace({ sentence_id: "other" }), trace({ version_id: "v1" })]) {
    const v = run([{ type: "REQUEST", target: T, req: 1 }, { type: "RESULT", req: 1, trace: bad }]);
    assert.deepEqual(v, { kind: "error", target: T, reason: "mismatch" });
  }
  const m = run([{ type: "REQUEST", target: T, req: 1 }, { type: "RESULT", req: 1, trace: { ok: true } }]);
  assert.equal(m.reason, "malformed");
});

test("stale response from an older sentence or user is dropped", () => {
  const T2 = { userId: "u2", sentenceId: "s9", versionId: "v1" };
  const v = run([
    { type: "REQUEST", target: T, req: 1 },
    { type: "REQUEST", target: T2, req: 2 },
    { type: "RESULT", req: 1, trace: trace() },
  ]);
  assert.deepEqual(v, { kind: "loading", target: T2, req: 2 });
  assert.equal(reduceLearned(v, { type: "FAILED", req: 1 }).kind, "loading");
});

test("refresh after a new confirmed learning event replaces the old lines", () => {
  const T3 = { ...T, sentenceId: "s2", versionId: "v1" };
  const v = run([
    { type: "REQUEST", target: T, req: 1 }, { type: "RESULT", req: 1, trace: trace() },
    { type: "REQUEST", target: T3, req: 2 },
    { type: "RESULT", req: 2, trace: trace({ sentence_id: "s2", version_id: "v1", learning: { patterns: [{ text: "r becomes l." }], fixes_learned_from: 8 } }) },
  ]);
  assert.deepEqual(v.lines, ["r becomes l."]); assert.equal(v.count, 8);
});

test("C1 machine: helper fix and cancel never produce an approval (no learned target)", async () => {
  const api = new MockConfirmApi({ token: "t", getToken: () => "t", latencyMs: 0 });
  let m = initial; const send = (e) => (m = reduce(m, e));
  send({ type: "RECORDED", op: 1 });
  send({ type: "RECOGNIZED", op: 1, sentence: await api.recognize(new Blob(["x"]), "sess") });
  send({ type: "FIX_OPEN", mode: "helper" });
  const fixed = await api.fix(m.state.cur.sentenceId, { kind: "helper", text: "I am not hungry" });
  send({ type: "FIX_DONE", op: 2, version: fixed });
  assert.equal(m.state.cur?.approval ?? null, null, "helper fix alone is not confirmed");
  send({ type: "CANCEL" });
  assert.equal(m.state.cur?.approval ?? null, null, "cancel is not confirmed");
});
