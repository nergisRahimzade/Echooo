// C4: personal-voice adapter (lib/personalVoice/api.ts) and flow reducer (flow.ts).
// fetch is stubbed with MOCK responses: these tests check what the app sends and how it reacts.
// The /voices/design and /voices/personal routes are PROPOSED and do not exist on the backend yet.
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";

const store = new Map();
globalThis.window = {
  localStorage: {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  },
};
let calls = [];
let reply = () => new Response("{}", { status: 200 });
globalThis.fetch = async (url, init = {}) => {
  calls.push({ url: String(url), init });
  return reply();
};
const jsonRes = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const { saveToken, saveUser } = await import("../lib/user.ts");
const api = await import("../lib/personalVoice/api.ts");
const { flowReducer, initialFlow } = await import("../lib/personalVoice/flow.ts");

const preview = (id) => ({ generated_voice_id: id, audio_base_64: "AAAA", media_type: "audio/mpeg", duration_secs: 2.5 });

beforeEach(() => {
  calls = [];
  store.clear();
  saveUser({ user_id: "u1", name: "A", language: "en" });
  saveToken("u1", "tok-1");
});

test("design sends only voice_description with the Bearer token", async () => {
  reply = () => jsonRes({ previews: [preview("g1")], text: "sample" });
  const r = await api.designVoice("A warm, calm adult voice");
  assert.equal(r.previews[0].generated_voice_id, "g1");
  assert.match(calls[0].url, /\/voices\/design$/);
  assert.equal(calls[0].init.method, "POST");
  assert.deepEqual(JSON.parse(calls[0].init.body), { voice_description: "A warm, calm adult voice" });
  assert.equal(new Headers(calls[0].init.headers).get("Authorization"), "Bearer tok-1");
});

test("save sends name, description and generated_voice_id, no user id", async () => {
  reply = () => jsonRes({ voice_id: "v-perm", status: "ready" });
  const v = await api.savePersonalVoice({ voice_name: "Ayşe's voice", voice_description: "d", generated_voice_id: "g1" });
  assert.equal(v.voice_id, "v-perm");
  const body = JSON.parse(calls[0].init.body);
  assert.deepEqual(body, { voice_name: "Ayşe's voice", voice_description: "d", generated_voice_id: "g1" });
  assert.ok(!("user_id" in body));
});

test("save that is not ready is not treated as saved", async () => {
  reply = () => jsonRes({ voice_id: "v", status: "pending" });
  await assert.rejects(api.savePersonalVoice({ voice_name: "n", voice_description: "d", generated_voice_id: "g" }));
});

test("no token: no request is sent", async () => {
  store.clear();
  await assert.rejects(api.designVoice("x"), (e) => e.status === 401);
  assert.equal(calls.length, 0);
});

test("404 no_personal_voice is a normal 'none' state; other errors map to keys", async () => {
  reply = () => jsonRes({ detail: "no_personal_voice" }, 404);
  assert.equal(await api.getPersonalVoice(), null);
  reply = () => jsonRes({ voice_id: "v", status: "ready" });
  assert.deepEqual(await api.getPersonalVoice(), { voice_id: "v", status: "ready" });
  for (const [status, key] of [[401, "auth"], [502, "service"], [503, "unconfigured"]]) {
    reply = () => jsonRes({ detail: "x" }, status);
    await assert.rejects(api.designVoice("x"), (e) => api.errorKey(e) === key);
  }
});

const reduce = (s, ...actions) => actions.reduce(flowReducer, s);

test("preview selection and explicit save", () => {
  let s = reduce(initialFlow, { type: "start" }, { type: "describe", description: "calm" }, { type: "generate" });
  assert.equal(s.phase, "generating");
  s = flowReducer(s, { type: "designOk", req: s.req, previews: [preview("g1"), preview("g2")], text: "t" });
  assert.equal(s.phase, "choosing");
  assert.equal(s.selected, null, "nothing is selected automatically");
  s = reduce(s, { type: "save" });
  assert.equal(s.phase, "choosing", "cannot save without a selection and a name");
  s = reduce(s, { type: "select", id: "g2" }, { type: "select", id: "bogus" }, { type: "name", name: "Mine" }, { type: "save" });
  assert.equal(s.selected, "g2");
  assert.equal(s.phase, "saving");
  const dup = flowReducer(s, { type: "save" });
  assert.equal(dup, s, "second save tap is ignored");
  s = flowReducer(s, { type: "saveOk", req: s.req, voice: { voice_id: "v", status: "ready" } });
  assert.equal(s.phase, "saved");
});

test("reject all and cancel save nothing and drop late responses", () => {
  let s = reduce(initialFlow, { type: "start" }, { type: "describe", description: "calm" }, { type: "generate" });
  const oldReq = s.req;
  s = flowReducer(s, { type: "designOk", req: oldReq, previews: [preview("g1")], text: "t" });
  s = flowReducer(s, { type: "rejectAll" });
  assert.equal(s.phase, "describing");
  assert.deepEqual(s.previews, []);
  assert.equal(s.description, "calm", "description kept for revising");
  s = flowReducer(s, { type: "cancel" });
  assert.equal(s.phase, "idle");
  assert.equal(s.saved, null);
});

test("duplicate generate is blocked and stale design responses are ignored", () => {
  let s = reduce(initialFlow, { type: "start" }, { type: "describe", description: "old" }, { type: "generate" });
  const staleReq = s.req;
  assert.equal(flowReducer(s, { type: "generate" }), s, "second generate while generating is ignored");
  s = flowReducer(s, { type: "designFail", req: staleReq, error: "service" });
  s = reduce(s, { type: "describe", description: "new" }, { type: "generate" });
  const late = flowReducer(s, { type: "designOk", req: staleReq, previews: [preview("old")], text: "t" });
  assert.equal(late, s, "reply for the older description is dropped");
  const afterCancel = flowReducer(flowReducer(s, { type: "cancel" }), { type: "designOk", req: s.req, previews: [preview("x")], text: "t" });
  assert.deepEqual(afterCancel.previews, []);
});

test("empty preview list and 502 return to describing with an error, nothing saved", () => {
  let s = reduce(initialFlow, { type: "start" }, { type: "describe", description: "d" }, { type: "generate" });
  const e = flowReducer(s, { type: "designOk", req: s.req, previews: [], text: "" });
  assert.equal(e.phase, "describing");
  assert.equal(e.error, "empty");
  s = reduce(s, { type: "designOk", req: s.req, previews: [preview("g")], text: "t" }, { type: "select", id: "g" }, { type: "name", name: "n" }, { type: "save" });
  s = flowReducer(s, { type: "saveFail", req: s.req, error: "service" });
  assert.equal(s.phase, "choosing");
  assert.equal(s.saved, null);
});
