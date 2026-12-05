/**
 * The welcome page's ocean, turned down for the working screens: a low strip of dotted water along
 * the bottom edge and, now and then, one faint sonar arc rising from it. No whale, nothing over the
 * middle of the screen: the canvas sits behind every card, button and sentence (negative z-index),
 * is aria-hidden and never takes pointer events.
 *
 * Each page arrival sends one ping, so moving between pages feels like the same sea answering.
 * Reduced motion: one still frame of calm water and no pings, redrawn only on resize and theme change.
 *
 * Pure helpers (ambientLevel, stripHeight, sonarAlpha, pingDelay) are exported for tests;
 * startOceanAmbient needs a browser.
 */
import { hexToRgb } from "./whaleWelcome";

type RGB = [number, number, number];

/** "off": the page draws its own ocean (welcome). "quiet": a screen where the user reads or speaks. */
export type AmbientLevel = "off" | "calm" | "quiet";

/** The sign-up page has the full whale scene; the reading/speaking screens get the quietest sea. */
export function ambientLevel(pathname: string | null): AmbientLevel {
  const p = (pathname ?? "/").replace(/\/+$/, "") || "/";
  if (p === "/onboarding") return "off";
  if (p === "/talk" || p === "/confirm" || p === "/") return "quiet";
  return "calm";
}

/** Height of the water strip: about an eighth of the screen, never taller than 120 px. */
export function stripHeight(h: number): number {
  return Math.round(Math.max(64, Math.min(120, h * 0.13)));
}

/** Seconds a ping takes to fade out. */
export const PING_LIFE = 4.2;

/**
 * Opacity of a sonar arc `age` seconds after it left the water: fades in quickly, then out.
 * The quiet level is half as strong. Never above 0.16, so it stays a hint behind the content.
 */
export function sonarAlpha(age: number, level: AmbientLevel): number {
  if (level === "off" || age < 0 || age >= PING_LIFE) return 0;
  const peak = level === "quiet" ? 0.07 : 0.14;
  const rise = Math.min(1, age / 0.35);
  const fall = 1 - age / PING_LIFE;
  return peak * rise * fall * fall;
}

/** Seconds until the next idle ping (r in 0..1 adds jitter so it never feels like a metronome). */
export function pingDelay(r: number, level: AmbientLevel): number {
  const base = level === "quiet" ? 22 : 14;
  return base + r * 8;
}

export interface OceanAmbient {
  /** Send one ping now (used on page arrival). */
  ping(): void;
  setLevel(level: AmbientLevel): void;
  stop(): void;
}

const ROWS = 7;
const FAR = 0.45;

export function startOceanAmbient(canvas: HTMLCanvasElement, initial: AmbientLevel): OceanAmbient {
  const cx = canvas.getContext("2d");
  const noop: OceanAmbient = { ping() {}, setLevel() {}, stop() {} };
  if (!cx) return noop;

  let level = initial;
  const rm = window.matchMedia("(prefers-reduced-motion: reduce)");
  const darkQ = window.matchMedia("(prefers-color-scheme: dark)");
  let dot: RGB = [34, 64, 143];
  const readColours = () => {
    const dark = document.documentElement.dataset.theme
      ? document.documentElement.dataset.theme === "dark"
      : darkQ.matches;
    const css = getComputedStyle(document.documentElement).getPropertyValue("--primary");
    dot = hexToRgb(css) ?? (dark ? [143, 167, 238] : [34, 64, 143]);
  };
  readColours();

  let W = 0;
  let H = 0;
  let SH = 0;
  const resize = () => {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    W = window.innerWidth;
    H = window.innerHeight;
    SH = stripHeight(H);
    canvas.width = Math.round(W * dpr);
    canvas.height = Math.round(H * dpr);
    cx.setTransform(dpr, 0, 0, dpr, 0, 0);
  };
  resize();

  const pings: { t0: number; x: number }[] = [];
  const rips: { x: number; t0: number }[] = [];
  const now = () => performance.now() / 1000;
  let nextPing = now() + pingDelay(Math.random(), level);

  function draw(t: number, still: boolean) {
    cx!.clearRect(0, 0, W, H);
    if (level === "off") return;
    const [r, g, b] = dot;
    const top = H - SH;
    const quiet = level === "quiet";

    // Sonar arcs: rise from the water, fade long before they reach the middle of the screen.
    for (const p of pings) {
      const age = t - p.t0;
      const a = sonarAlpha(age, level);
      if (a <= 0.002) continue;
      const rad = 30 + age * (H * 0.11);
      cx!.strokeStyle = `rgba(${r},${g},${b},${a})`;
      cx!.lineWidth = 1.5;
      cx!.beginPath();
      cx!.ellipse(p.x, top + SH * 0.35, rad * 1.6, rad, 0, Math.PI * 1.08, Math.PI * 1.92);
      cx!.stroke();
    }

    // Dotted water: a few rows in perspective, slow swell, lighter when a ping or a tap passes.
    const cols = Math.min(110, Math.round(W / 14));
    const swell = quiet ? 0.6 : 1;
    for (let i = 0; i < ROWS; i++) {
      const f = i / (ROWS - 1);
      const p = FAR + f * f * (1 - FAR);
      const y0 = top + 10 + (SH - 14) * ((p - FAR) / (1 - FAR));
      for (let j = 0; j <= cols; j++) {
        const X = ((j / cols) * 2 - 1) * (W / 2 + 30) / p;
        const sxp = W / 2 + X * p;
        let hgt = still
          ? 2.5 * Math.sin(X * 0.014 + i)
          : swell * (3 * Math.sin(X * 0.012 + t * 0.45 + i * 0.9) + 1.8 * Math.sin(X * 0.007 - t * 0.3 + i * 1.7));
        let lift = 0;
        if (!still) {
          for (const q of pings) {
            const age = t - q.t0;
            if (age > 1.6) continue;
            const d = Math.abs(sxp - q.x);
            lift += 5 * Math.exp(-((d - age * W * 0.4) ** 2) / 3000) * (1 - age / 1.6);
          }
          for (const q of rips) {
            const age = t - q.t0;
            if (age > 2) continue;
            const d = Math.abs(sxp - q.x);
            lift += 6 * Math.exp(-((d - age * 160) ** 2) / 400) * (1 - age / 2);
          }
        }
        hgt += lift;
        const al = (quiet ? 0.07 : 0.1) + (quiet ? 0.18 : 0.24) * p + Math.min(0.3, lift * 0.04);
        const s = 0.8 + 1.5 * p + lift * 0.05;
        cx!.fillStyle = `rgba(${r},${g},${b},${Math.min(0.6, al)})`;
        cx!.fillRect(sxp - s / 2, y0 - hgt * p - s / 2, s, s);
      }
    }
    for (let i = pings.length - 1; i >= 0; i--) if (t - pings[i].t0 > PING_LIFE) pings.splice(i, 1);
    for (let i = rips.length - 1; i >= 0; i--) if (t - rips[i].t0 > 2) rips.splice(i, 1);
  }

  // ---------- loop: ~30 fps, paused while the tab is hidden or motion is reduced ----------
  let raf = 0;
  let last = 0;
  const frame = (ms: number) => {
    raf = requestAnimationFrame(frame);
    if (ms - last < 32) return;
    last = ms;
    const t = ms / 1000;
    if (level !== "off" && t > nextPing) {
      pings.push({ t0: t, x: W * (0.3 + Math.random() * 0.4) });
      nextPing = t + pingDelay(Math.random(), level);
    }
    draw(t, false);
  };
  const run = () => {
    cancelAnimationFrame(raf);
    raf = 0;
    if (rm.matches || document.hidden || level === "off") {
      draw(now(), true);
      return;
    }
    raf = requestAnimationFrame(frame);
  };

  const onResize = () => {
    resize();
    if (!raf) draw(now(), true);
  };
  const onTheme = () => {
    readColours();
    if (!raf) draw(now(), true);
  };
  const onDown = (e: PointerEvent) => {
    if (rm.matches || level === "off" || e.clientY < H - SH) return;
    rips.push({ x: e.clientX, t0: now() });
    if (rips.length > 6) rips.shift();
  };
  const themeObs = new MutationObserver(onTheme);
  themeObs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  window.addEventListener("resize", onResize);
  window.addEventListener("pointerdown", onDown, { passive: true });
  document.addEventListener("visibilitychange", run);
  rm.addEventListener("change", run);
  darkQ.addEventListener("change", onTheme);
  run();

  return {
    ping() {
      if (rm.matches || level === "off") return;
      pings.push({ t0: now(), x: W / 2 });
      nextPing = now() + pingDelay(Math.random(), level);
    },
    setLevel(l) {
      if (l === level) return;
      level = l;
      nextPing = now() + pingDelay(Math.random(), level);
      run();
    },
    stop() {
      cancelAnimationFrame(raf);
      themeObs.disconnect();
      window.removeEventListener("resize", onResize);
      window.removeEventListener("pointerdown", onDown);
      document.removeEventListener("visibilitychange", run);
      rm.removeEventListener("change", run);
      darkQ.removeEventListener("change", onTheme);
    },
  };
}
