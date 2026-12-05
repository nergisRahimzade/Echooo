// Welcome page whale backdrop: the pure helpers behind the dot sea, tail flex and colours.
import { test } from "node:test";
import assert from "node:assert/strict";
import { hexToRgb, seaPoint, tailBend, whalePalette, SEA_FAR } from "../lib/whaleWelcome.ts";

test("the sea only covers the bottom third of the screen", () => {
  assert.equal(seaPoint(500, 0, 1000, 900), null);
  assert.equal(seaPoint(500, 599, 1000, 900), null);
  assert.ok(seaPoint(500, 600, 1000, 900));
});

test("sea depth runs from the far waterline to the nearest row at the bottom", () => {
  const far = seaPoint(500, 600, 1000, 900);
  const near = seaPoint(500, 900, 1000, 900);
  assert.ok(Math.abs(far.D - 1 / SEA_FAR) < 1e-9);
  assert.ok(Math.abs(near.D - 1) < 1e-9);
  assert.equal(near.X, 0); // centre of the screen is the centre of the sea
  // The same screen offset is a wider stretch of water far away than up close.
  assert.ok(Math.abs(seaPoint(600, 600, 1000, 900).X) > Math.abs(seaPoint(600, 900, 1000, 900).X));
});

test("only the tail half of the whale flexes", () => {
  for (const t of [0, 0.7, 2.1]) {
    assert.equal(tailBend(2, t, 0.18), 0);
    assert.equal(tailBend(0, t, 0.18), 0);
  }
  assert.notEqual(tailBend(-1.6, 0.7, 0.18), 0);
  assert.equal(tailBend(-1.6, 0.7, 0), 0); // amplitude 0 = still
});

test("theme colours are read from CSS tokens", () => {
  assert.deepEqual(hexToRgb("#22408f"), [34, 64, 143]);
  assert.deepEqual(hexToRgb(" #8FA7EE "), [143, 167, 238]);
  assert.deepEqual(hexToRgb("#28f"), [34, 136, 255]);
  assert.deepEqual(hexToRgb("rgb(1 2 3)"), [1, 2, 3]);
  assert.equal(hexToRgb("blue"), null);
});

test("the dark theme uses a lighter whale so it reads on navy", () => {
  assert.ok(whalePalette(true).back > whalePalette(false).back);
});
