// C1 Confirm screen: safety tests for the flow state machine and the MOCK backend.
// Run from frontend/: node --import ./tests/ts-resolve.mjs --test 'tests/*.test.mjs'
import { test } from "node:test";
import assert from "node:assert/strict";
import { initial, reduce, speakTarget, previewStillValid, provenance } from "../lib/confirm/machine.ts";
import { MockConfirmApi } from "../lib/confirm/mockApi.ts";

const TOKEN = "mock-token";
function mockApi(token = TOKEN) {
  return new MockConfirmApi({ token: TOKEN, getToken: () => token, latencyMs: 0 });
}
const audio = new Blob(["x"]);

/** Drive the machine and the mock together, the way the screen controller will. */
function harness() {
  const api = mockApi();
  let m = initial;
  let op = 0;
  const send = (e) => (m = reduce(m, e));
  return {
    api,
    get m() { return m; },
    send,
    nextOp: () => ++op,
    async record() {
      const o = ++op;
      send({ type: "RECORDED", op: o });
      send({ type: "RECOGNIZED", op: o, sentence: await api.recognize(audio, "sess") });
    },
    async fix(mode, input) {
      send({ type: "FIX_OPEN", mode });
      const o = ++op;
      send({ type: "FIX_SUBMIT", op: o, author: mode === "helper" ? "helper" : "user" });
      send({ type: "FIX_DONE", op: o, version: await api.fix(m.state.cur.sentenceId, input) });
    },
    /** Confirm then play, exactly as the screen must: /speak only via speakTarget. */
    async confirmAndPlay() {
      const o = ++op;
      send({ type: "CONFIRM", op: o });
      const cur = m.state.cur;
      try {
        send({ type: "CONFIRMED", op: o, approval: await api.confirm(cur.sentenceId, cur.version.version_id) });
      } catch (err) {
        send({ type: "FAILED", op: o, step: "confirm", message: err.message });
        return null;
      }
      const target = speakTarget(m, o);
      if (!target) return null;
      await api.speak(target.sentenceId, target.versionId);
      send({ type: "PLAY_STARTED", op: o });
      send({ type: "PLAY_ENDED", op: o });
      return target;
    },
  };
}

test("normal flow: speak -> confirm -> play plays version 1", async () => {
  const h = harness();
  await h.record();
  assert.equal(h.m.state.kind, "review");
  assert.equal(provenance(h.m.state.cur).approvedBy, null);
  const played = await h.confirmAndPlay();
  assert.equal(h.m.state.kind, "played");
  assert.equal(played.versionId, h.m.state.cur.history[0].version_id);
  assert.deepEqual(h.api.spoken.map((s) => s.text), ["I do not want coffee"]);
  assert.equal(provenance(h.m.state.cur).approvedBy, "user");
});

test("helper fix makes a new version that is not approved until the user confirms", async () => {
  const h = harness();
  await h.record();
  await h.fix("helper", { kind: "helper", text: "I do NOT want coffee" });
  const cur = h.m.state.cur;
  assert.equal(h.m.state.kind, "review");
  assert.equal(cur.history.length, 2);
  assert.deepEqual(provenance(cur), { editedBy: "helper", approvedBy: null, versionNumber: 2 });
  assert.equal(speakTarget(h.m, 999), null);
  await h.confirmAndPlay();
  assert.deepEqual(h.api.spoken.map((s) => s.text), ["I do NOT want coffee"]);
  assert.deepEqual(provenance(h.m.state.cur), { editedBy: "helper", approvedBy: "user", versionNumber: 2 });
});

test("every fix clears approval: say-again and edit each need a fresh confirm", async () => {
  const h = harness();
  await h.record();
  await h.fix("say", { kind: "say", audio });
  await h.fix("edit", { kind: "edit", text: "Open the window please" });
  assert.equal(h.m.state.cur.history.length, 3);
  assert.equal(h.m.state.cur.approval, null);
  await h.confirmAndPlay();
  assert.equal(h.api.spoken.length, 1);
  assert.equal(h.api.spoken[0].version_id, h.m.state.cur.history[2].version_id);
});

test("repeated Confirm taps: only the first starts a request", () => {
  let m = reduce(initial, { type: "RECORDED", op: 1 });
  m = reduce(m, { type: "RECOGNIZED", op: 1, sentence: { sentence_id: "s", version: v("v1") } });
  m = reduce(m, { type: "CONFIRM", op: 2 });
  const after = reduce(m, { type: "CONFIRM", op: 3 });
  assert.equal(after, m, "second tap ignored");
  assert.equal(after.state.op, 2);
});

test("Cancel while Confirm is pending: the late Confirm reply cannot start playback", () => {
  let m = reviewing();
  m = reduce(m, { type: "CONFIRM", op: 2 });
  m = reduce(m, { type: "CANCEL", op: 3 });
  m = reduce(m, { type: "CONFIRMED", op: 2, approval: { version_id: "v1", action: "confirm", at: "t" } });
  assert.equal(m.state.kind, "cancelling");
  assert.equal(speakTarget(m, 2), null);
  m = reduce(m, { type: "CANCELLED", op: 3 });
  assert.equal(m.state.kind, "cancelled");
});

test("Cancel during playback stops the flow; a late PLAY_ENDED is ignored", () => {
  let m = reviewing();
  m = reduce(m, { type: "CONFIRM", op: 2 });
  m = reduce(m, { type: "CONFIRMED", op: 2, approval: { version_id: "v1", action: "confirm", at: "t" } });
  m = reduce(m, { type: "PLAY_STARTED", op: 2 });
  m = reduce(m, { type: "CANCEL", op: 3 });
  m = reduce(m, { type: "PLAY_ENDED", op: 2 });
  assert.equal(m.state.kind, "cancelling");
});

test("server approving a different version is treated as a failure, nothing plays", () => {
  let m = reviewing();
  m = reduce(m, { type: "CONFIRM", op: 2 });
  m = reduce(m, { type: "CONFIRMED", op: 2, approval: { version_id: "OLD", action: "confirm", at: "t" } });
  assert.equal(m.state.kind, "error");
  assert.equal(speakTarget(m, 2), null);
});

test("failed confirmation: error shown, no approval, no playback; retry needs Confirm again", async () => {
  const h = harness();
  await h.record();
  h.api.failOnce("confirm");
  assert.equal(await h.confirmAndPlay(), null);
  assert.equal(h.m.state.kind, "error");
  assert.equal(h.m.state.step, "confirm");
  assert.equal(h.m.state.cur.approval, null);
  assert.equal(h.api.spoken.length, 0);
  h.send({ type: "DISMISS_ERROR" });
  assert.equal(h.m.state.kind, "review");
  await h.confirmAndPlay();
  assert.equal(h.api.spoken.length, 1);
});

test("failed playback drops the approval on screen", () => {
  let m = reviewing();
  m = reduce(m, { type: "CONFIRM", op: 2 });
  m = reduce(m, { type: "CONFIRMED", op: 2, approval: { version_id: "v1", action: "confirm", at: "t" } });
  m = reduce(m, { type: "FAILED", op: 2, step: "speak", message: "403" });
  assert.equal(m.state.kind, "error");
  assert.equal(m.state.cur.approval, null);
});

test("stale replies are ignored: late recognition after reset, late fix after cancel", () => {
  let m = reduce(initial, { type: "RECORDED", op: 1 });
  m = reduce(m, { type: "RESET" });
  m = reduce(m, { type: "RECOGNIZED", op: 1, sentence: { sentence_id: "s", version: v("v1") } });
  assert.equal(m.state.kind, "idle");

  m = reviewing();
  m = reduce(m, { type: "FIX_OPEN", mode: "edit" });
  m = reduce(m, { type: "FIX_SUBMIT", op: 2, author: "user" });
  m = reduce(m, { type: "CANCEL", op: 3 });
  m = reduce(m, { type: "FIX_DONE", op: 2, version: v("v2") });
  assert.equal(m.state.kind, "cancelling");
});

test("private preview of an old version may not start once the sentence changed", () => {
  let m = reviewing();
  m = reduce(m, { type: "PREVIEW_START", op: 5 });
  assert.equal(previewStillValid(m, 5), true);
  m = reduce(m, { type: "FIX_OPEN", mode: "edit" });
  m = reduce(m, { type: "FIX_SUBMIT", op: 6, author: "user" });
  m = reduce(m, { type: "FIX_DONE", op: 6, version: v("v2") });
  assert.equal(previewStillValid(m, 5), false);
});

test("switching to helper mode inside the Fix panel records the helper as author", async () => {
  const h = harness();
  await h.record();
  h.send({ type: "FIX_OPEN", mode: "edit" });
  h.send({ type: "FIX_OPEN", mode: "helper" });
  assert.equal(h.m.state.kind, "fixing");
  assert.equal(h.m.state.mode, "helper");
});

test("Fix pressed while Confirm is pending: the late Confirm reply cannot start playback", () => {
  let m = reviewing();
  m = reduce(m, { type: "CONFIRM", op: 2 });
  m = reduce(m, { type: "FIX_OPEN", mode: "edit" });
  assert.equal(m.state.kind, "fixing");
  m = reduce(m, { type: "CONFIRMED", op: 2, approval: { version_id: "v1", action: "confirm", at: "t" } });
  assert.equal(m.state.kind, "fixing");
  assert.equal(m.state.cur.approval, null);
  assert.equal(speakTarget(m, 2), null);
});

// ---------- the MOCK backend mirrors the B5 rules ----------

test("mock /speak refuses: not approved, old version, cancelled after confirm, other token", async () => {
  const api = mockApi();
  const { sentence_id, version } = await api.recognize(audio, "s");
  await assert.rejects(api.speak(sentence_id, version.version_id), { status: 403 });
  await api.confirm(sentence_id, version.version_id);
  const v2 = await api.fix(sentence_id, { kind: "helper", text: "changed" });
  await assert.rejects(api.speak(sentence_id, version.version_id), { status: 403 }, "old version");
  await assert.rejects(api.confirm(sentence_id, version.version_id), { status: 409 }, "confirm old version");
  await assert.rejects(api.speak(sentence_id, v2.version_id), { status: 403 }, "helper fix not confirmed");
  await api.confirm(sentence_id, v2.version_id);
  await api.cancel(sentence_id, v2.version_id);
  await assert.rejects(api.speak(sentence_id, v2.version_id), { status: 403 }, "cancel wins");
  const stranger = new MockConfirmApi({ token: TOKEN, getToken: () => "someone-else", latencyMs: 0 });
  await assert.rejects(stranger.speak(sentence_id, v2.version_id), { status: 401 });
  assert.equal(api.spoken.length, 0);
});

test("mock /speak checks the latest approval of the requested version, not of the whole sentence", async () => {
  const api = mockApi();
  const { sentence_id, version: v1 } = await api.recognize(audio, "s");
  const v2 = await api.fix(sentence_id, { kind: "edit", text: "second" });
  await api.confirm(sentence_id, v2.version_id);
  await api.cancel(sentence_id, v1.version_id);
  await api.speak(sentence_id, v2.version_id);
  assert.deepEqual(api.spoken.map((s) => s.version_id), [v2.version_id]);
});

function v(id, author = "user") {
  return { version_id: id, sentence_id: "s", text: id, author, created_at: "t", language: "en" };
}
function reviewing() {
  let m = reduce(initial, { type: "RECORDED", op: 1 });
  return reduce(m, { type: "RECOGNIZED", op: 1, sentence: { sentence_id: "s", version: v("v1") } });
}
