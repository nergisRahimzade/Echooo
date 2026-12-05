// Signed-in screens' quiet ocean: where it shows, how big and how faint it is.
import { test } from "node:test";
import assert from "node:assert/strict";
import { ambientLevel, pingDelay, sonarAlpha, stripHeight, PING_LIFE } from "../lib/oceanAmbient.ts";

test("the welcome page keeps its own whale scene, so the quiet ocean is off there", () => {
  assert.equal(ambientLevel("/onboarding"), "off");
  assert.equal(ambientLevel("/onboarding/"), "off");
});

test("the screens where people read and speak get the quietest sea", () => {
  assert.equal(ambientLevel("/talk"), "quiet");
  assert.equal(ambientLevel("/confirm"), "quiet");
  assert.equal(ambientLevel("/settings"), "calm");
  assert.equal(ambientLevel("/words"), "calm");
  assert.equal(ambientLevel(null), "quiet");
});

test("the water stays a low strip along the bottom", () => {
  assert.equal(stripHeight(500), 65);
  assert.equal(stripHeight(300), 64); // never thinner than this
  assert.equal(stripHeight(2000), 120); // never taller than this
  for (const h of [400, 700, 900, 1400]) assert.ok(stripHeight(h) <= h * 0.17);
});

test("a sonar ping is only ever a faint hint, and fades out completely", () => {
  let peak = 0;
  for (let a = 0; a < PING_LIFE; a += 0.05) peak = Math.max(peak, sonarAlpha(a, "calm"));
  assert.ok(peak > 0.05 && peak <= 0.16);
  assert.equal(sonarAlpha(PING_LIFE, "calm"), 0);
  assert.equal(sonarAlpha(-1, "calm"), 0);
  assert.equal(sonarAlpha(1, "off"), 0);
  assert.ok(sonarAlpha(1, "quiet") < sonarAlpha(1, "calm"));
});

test("idle pings are rare, rarer still on the quiet screens", () => {
  assert.ok(pingDelay(0, "calm") >= 10);
  assert.ok(pingDelay(0, "quiet") > pingDelay(1, "calm") - 1);
  assert.ok(pingDelay(1, "calm") > pingDelay(0, "calm")); // jitter
});
