// C1: B1 token storage and the B5 play contract on the REAL client code (lib/user.ts, lib/api.ts,
// lib/confirm/realApi.ts). fetch is stubbed: these tests check what the app SENDS; they say nothing
// about the real backend, which has not shipped B1/B4/B5 yet.
// Run from frontend/: node --import ./tests/ts-resolve.mjs --test 'tests/*.test.mjs'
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
let reply = () => new Response(new Blob(["mp3"], { type: "audio/mpeg" }), { status: 200 });
globalThis.fetch = async (url, init = {}) => {
  calls.push({ url: String(url), init });
  return reply();
};

const { saveUser, clearUser, saveToken, loadToken, clearToken } = await import("../lib/user.ts");
const api = await import("../lib/api.ts");
const { RealConfirmApi } = await import("../lib/confirm/realApi.ts");

const signIn = (id = "u1") => saveUser({ user_id: id, name: "Deniz", main_language: "en" });
const auth = (call) => new Headers(call.init.headers).get("Authorization");

beforeEach(() => {
  store.clear();
  calls = [];
  reply = () => new Response(new Blob(["mp3"], { type: "audio/mpeg" }), { status: 200 });
});

test("token is only handed out for the user it was saved for", () => {
  signIn("u1");
  saveToken("u1", "secret-1");
  assert.equal(loadToken(), "secret-1");
  signIn("u2"); // a different user signs in on this browser
  assert.equal(loadToken(), null);
  signIn("u1");
  clearUser(); // signing out
  assert.equal(loadToken(), null);
  signIn("u1");
  clearToken();
  assert.equal(loadToken(), null);
});

test("signing out removes the stored token, not just hides it", () => {
  signIn("u1");
  saveToken("u1", "secret-1");
  clearUser();
  assert.equal(store.has("echo.token"), false);
});

test("POST /speak sends only sentence_id and version_id, with the Bearer token", async () => {
  signIn("u1");
  saveToken("u1", "secret-1");
  const blob = await api.speakApproved("s12", "v3");
  assert.equal(calls.length, 1);
  const [c] = calls;
  assert.equal(c.url, `${api.API_URL}/speak`);
  assert.equal(c.init.method, "POST");
  assert.deepEqual(JSON.parse(c.init.body), { sentence_id: "s12", version_id: "v3" });
  assert.deepEqual(Object.keys(JSON.parse(c.init.body)).sort(), ["sentence_id", "version_id"]);
  assert.equal(auth(c), "Bearer secret-1");
  assert.equal(blob.type, "audio/mpeg");
});

test("/speak refusals reach the Confirm screen as errors with their status", async () => {
  signIn("u1");
  saveToken("u1", "secret-1");
  reply = () => new Response("no", { status: 403, statusText: "Forbidden" });
  await assert.rejects(new RealConfirmApi().speak("s12", "v3"), { name: "ConfirmApiError", status: 403 });
});

test("every other user request carries the token too (JSON, form uploads, /tts)", async () => {
  signIn("u1");
  saveToken("u1", "secret-1");
  reply = () => Response.json({ ok: true });
  await api.getUser("u1");
  await api.sendFeedback({ utteranceId: "x", verdict: "up" });
  await api.translate({ userId: "u1", sessionId: "s", audio: new Blob(["a"]) });
  reply = () => new Response(new Blob(["mp3"]), { status: 200 });
  await api.tts("hello", "en");
  assert.equal(calls.length, 4);
  for (const c of calls) assert.equal(auth(c), "Bearer secret-1", c.url);
  // JSON requests keep their Content-Type next to the token
  assert.equal(new Headers(calls[1].init.headers).get("Content-Type"), "application/json");
});

test("no token yet: requests go out without an Authorization header (today's v1 behaviour)", async () => {
  signIn("u1");
  reply = () => Response.json({ ok: true });
  await api.getUser("u1");
  assert.equal(auth(calls[0]), null);
});

test("real adapter refuses the undocumented B3/B4 steps instead of guessing routes", async () => {
  const real = new RealConfirmApi();
  for (const p of [real.recognize(), real.fix(), real.confirm(), real.cancel()]) {
    await assert.rejects(p, { status: 501 });
  }
  assert.equal(calls.length, 0);
});
