// C2 Listener view: what the listener may see, derived from C1's machine (lib/confirm/listener.ts).
// Uses the MOCK backend; proves frontend display rules only, not real B4/B5 enforcement.
import { test } from "node:test";
import assert from "node:assert/strict";
import { initial, reduce, speakTarget } from "../lib/confirm/machine.ts";
import { listenerDisplay } from "../lib/confirm/listener.ts";
import { MockConfirmApi } from "../lib/confirm/mockApi.ts";

const TOKEN = "mock-token";
const audio = new Blob(["x"]);

function harness(script) {
  const api = new MockConfirmApi({ token: TOKEN, getToken: () => TOKEN, latencyMs: 0, ...(script ? { script } : {}) });
  let m = initial;
  let op = 0;
  const send = (e) => (m = reduce(m, e));
  const view = () => listenerDisplay(m);
  return {
    api,
    send,
    view,
    get m() { return m; },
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
    /** Confirm and get B4's reply; returns the op so the test drives the audio events itself. */
    async confirm() {
      const o = ++op;
      send({ type: "CONFIRM", op: o });
      const cur = m.state.cur;
      send({ type: "CONFIRMED", op: o, approval: await api.confirm(cur.sentenceId, cur.version.version_id) });
      return o;
    },
  };
}

const hasNoText = (v) => assert.ok(!("text" in v), `listener must not show text in ${JSON.stringify(v)}`);

test("nothing recorded: empty, no text", () => {
  const v = listenerDisplay(initial);
  assert.deepEqual(v, { kind: "empty" });
});

test("unapproved candidate is blocked and its text is not shown", async () => {
  const h = harness();
  await h.record();
  assert.deepEqual(h.view(), { kind: "blocked", reason: "notApproved" });
  hasNoText(h.view());
});

test("helper edit stays blocked until the user's own confirm", async () => {
  const h = harness();
  await h.record();
  await h.fix("helper", { kind: "helper", text: "I do NOT want coffee" });
  assert.deepEqual(h.view(), { kind: "blocked", reason: "helperEdit" });
  hasNoText(h.view());
  const o = h.nextOp();
  h.send({ type: "CONFIRM", op: o });
  assert.deepEqual(h.view(), { kind: "blocked", reason: "confirming" });
  hasNoText(h.view());
});

test("loading, playing and ended follow the audio events, with the exact approved text", async () => {
  const h = harness();
  await h.record();
  const o = await h.confirm();
  // B4 said yes; audio not started: approved + loading, NOT playing.
  assert.deepEqual(h.view(), { kind: "approved", phase: "loading", text: "I do not want coffee", language: "en" });
  const target = speakTarget(h.m, o);
  await h.api.speak(target.sentenceId, target.versionId);
  assert.equal(h.view().phase, "loading", "the /speak reply alone is not playback");
  h.send({ type: "PLAY_STARTED", op: o });
  assert.equal(h.view().phase, "playing");
  h.send({ type: "PLAY_ENDED", op: o });
  assert.deepEqual(h.view(), { kind: "approved", phase: "ended", text: "I do not want coffee", language: "en" });
});

test("approved version 2 shows version 2's text, never version 1's", async () => {
  const h = harness();
  await h.record();
  await h.fix("edit", { kind: "edit", text: "I don't want any coffee" });
  await h.confirm();
  assert.equal(h.view().text, "I don't want any coffee");
});

test("fix while playing removes the approved text; late audio events change nothing", async () => {
  const h = harness();
  await h.record();
  const o = await h.confirm();
  h.send({ type: "PLAY_STARTED", op: o });
  h.send({ type: "FIX_OPEN", mode: "edit" });
  assert.deepEqual(h.view(), { kind: "blocked", reason: "notApproved" });
  h.send({ type: "PLAY_STARTED", op: o });
  h.send({ type: "PLAY_ENDED", op: o });
  assert.deepEqual(h.view(), { kind: "blocked", reason: "notApproved" });
});

test("a late confirm reply after a fix does not bring back approved output", async () => {
  const h = harness();
  await h.record();
  const o = h.nextOp();
  h.send({ type: "CONFIRM", op: o });
  const old = h.m.state.cur;
  // User fixes while confirm is pending.
  h.send({ type: "FIX_OPEN", mode: "edit" });
  const late = await h.api.confirm(old.sentenceId, old.version.version_id);
  h.send({ type: "CONFIRMED", op: o, approval: late });
  h.send({ type: "PLAY_STARTED", op: o });
  assert.deepEqual(h.view(), { kind: "blocked", reason: "notApproved" });
});

test("cancel mid-play clears the text; late events after cancel are ignored", async () => {
  const h = harness();
  await h.record();
  const o = await h.confirm();
  h.send({ type: "PLAY_STARTED", op: o });
  const c = h.nextOp();
  h.send({ type: "CANCEL", op: c });
  assert.deepEqual(h.view(), { kind: "cancelled" });
  h.send({ type: "PLAY_ENDED", op: o });
  h.send({ type: "CANCELLED", op: c });
  assert.deepEqual(h.view(), { kind: "cancelled" });
});

test("playback failure shows an error with no text", async () => {
  const h = harness();
  await h.record();
  const o = await h.confirm();
  h.send({ type: "FAILED", op: o, step: "speak", message: "err.speak" });
  assert.deepEqual(h.view(), { kind: "failed", step: "speak" });
  hasNoText(h.view());
});

test("a new sentence replaces the old approved output", async () => {
  const h = harness();
  await h.record();
  const o = await h.confirm();
  h.send({ type: "PLAY_STARTED", op: o });
  h.send({ type: "PLAY_ENDED", op: o });
  const r = h.nextOp();
  h.send({ type: "RECORDED", op: r });
  assert.deepEqual(h.view(), { kind: "empty" });
  h.send({ type: "RECOGNIZED", op: r, sentence: await h.api.recognize(audio, "sess") });
  assert.deepEqual(h.view(), { kind: "blocked", reason: "notApproved" });
});

test("approval for another version never shows text (defensive check)", async () => {
  const h = harness();
  await h.record();
  await h.confirm();
  const s = h.m.state;
  const tampered = { state: { ...s, cur: { ...s.cur, approval: { ...s.cur.approval, versionId: "other" } } }, preview: null };
  assert.equal(listenerDisplay(tampered).kind, "blocked");
});

test("Turkish text and language pass through unchanged", async () => {
  const h = harness(["Kahve istemiyorum, teşekkür ederim; çay içeceğim."]);
  await h.record();
  await h.confirm();
  const v = h.view();
  assert.equal(v.text, "Kahve istemiyorum, teşekkür ederim; çay içeceğim.");
});
