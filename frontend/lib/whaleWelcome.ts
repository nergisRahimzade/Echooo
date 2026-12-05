/**
 * Welcome page backdrop: a low-poly whale circles the "Welcome to Echo" heading and sends out
 * sonar pings; as a ping's arc passes a letter, that letter lights up. The bottom third of the
 * screen is a dotted sea that ripples under the pointer and on tap.
 *
 * Ported from the whale-welcome design preview (Dec 5). Everything here is decorative: the canvases
 * are aria-hidden and never take pointer events, so the form stays fully usable on top.
 * Reduced motion: one still frame (whale resting by the heading, a short still sonar arc, calm sea),
 * redrawn only on resize, scroll and theme changes.
 *
 * Pure helpers (palette, seaPoint, tailBend, hexToRgb) are exported for tests; startWhaleWelcome
 * needs a browser and the three.js module, which the component loads lazily.
 */
import type * as ThreeNS from "three";

type Three = typeof ThreeNS;
type RGB = [number, number, number];

export interface WhalePalette {
  back: number;
  belly: number;
  fin: number;
  eye: number;
  sky: number;
  gnd: number;
}

/** Whale colours: Echo navy + periwinkle, lighter body on the dark theme so it reads on navy. */
export function whalePalette(dark: boolean): WhalePalette {
  return dark
    ? { back: 0x7483d0, belly: 0xe2e7ff, fin: 0x6371bd, eye: 0x0d1020, sky: 0xaab6ff, gnd: 0x1b2040 }
    : { back: 0x3f4c92, belly: 0xe4e8fb, fin: 0x36427f, eye: 0x0d1020, sky: 0xffffff, gnd: 0x9aa3cf };
}

/** "#22408f" / "#28f" / "rgb(34 64 143)" -> [34, 64, 143]; null when it can't be read. */
export function hexToRgb(css: string): RGB | null {
  const s = css.trim();
  let m = /^#([0-9a-f]{6})$/i.exec(s);
  if (m) {
    const n = parseInt(m[1], 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }
  m = /^#([0-9a-f]{3})$/i.exec(s);
  if (m) return [...m[1]].map((c) => parseInt(c + c, 16)) as RGB;
  m = /^rgba?\(\s*(\d+)[\s,]+(\d+)[\s,]+(\d+)/i.exec(s);
  if (m) return [Number(m[1]), Number(m[2]), Number(m[3])];
  return null;
}

/** The sea fills the bottom third. Perspective of its far edge (1 = nearest row). */
export const SEA_FAR = 0.22;
export const SEA_ROWS = 24;

/**
 * Screen point -> sea coordinates (X across, D depth), or null above the waterline.
 * The far edge (waterline, y = 2/3 H) has depth 1/SEA_FAR; the bottom of the screen has depth 1.
 */
export function seaPoint(x: number, y: number, w: number, h: number): { X: number; D: number } | null {
  const top = (h * 2) / 3;
  if (y < top) return null;
  const p = SEA_FAR + ((y - top) / (h - top)) * (1 - SEA_FAR);
  return { X: (x - w / 2) / p, D: 1 / p };
}

/** Sideways tail flex for a body point at model x (head at +2, tail at -1.7); 0 at the head half. */
export function tailBend(x: number, t: number, amp: number): number {
  const u = Math.max(0, -x / 2);
  return amp * u * u * Math.sin(t * 3.2 - u * 2.2);
}

const FOV = 35;
const CAM_Z = 10;
const PING_EVERY = 3.6;

export interface WhaleWelcomeEls {
  heading: HTMLElement;
  sea: HTMLCanvasElement;
  gl: HTMLCanvasElement;
  sonar: HTMLCanvasElement;
}

/** Starts the backdrop. THREE may be null (failed to load): sea and sonar still run. Returns stop(). */
export function startWhaleWelcome(els: WhaleWelcomeEls, THREE: Three | null): () => void {
  const { heading, sea, gl, sonar } = els;
  const sx = sea.getContext("2d");
  const so = sonar.getContext("2d");
  if (!sx || !so) return () => {};

  const rm = window.matchMedia("(prefers-reduced-motion: reduce)");
  const darkQ = window.matchMedia("(prefers-color-scheme: dark)");
  const isDark = () => {
    const t = document.documentElement.dataset.theme;
    return t ? t === "dark" : darkQ.matches;
  };
  const cssVar = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(name);

  let dark = isDark();
  let pal = whalePalette(dark);
  let dot: RGB = [34, 64, 143];
  let bg = "#ecebe6";
  const readColours = () => {
    dark = isDark();
    pal = whalePalette(dark);
    dot = hexToRgb(cssVar("--primary")) ?? (dark ? [143, 167, 238] : [34, 64, 143]);
    bg = cssVar("--background").trim() || (dark ? "#141a2e" : "#ecebe6");
  };
  readColours();

  let W = window.innerWidth;
  let H = window.innerHeight;
  let DPR = Math.min(window.devicePixelRatio || 1, 2);

  // ---------- whale (three.js, low-poly) ----------
  let R: ThreeNS.WebGLRenderer | null = null;
  let scene: ThreeNS.Scene;
  let cam: ThreeNS.PerspectiveCamera;
  let whale: ThreeNS.Group;
  let body: ThreeNS.Mesh;
  let basePos: Float32Array;
  let flukes: ThreeNS.Mesh;
  let finL: ThreeNS.Mesh;
  let finR: ThreeNS.Mesh;
  let fin: ThreeNS.MeshStandardMaterial;
  let hemi: ThreeNS.HemisphereLight;
  let paintBody = () => {};
  const disposables: { dispose(): void }[] = [];

  if (THREE) {
    try {
      const T = THREE;
      R = new T.WebGLRenderer({ canvas: gl, alpha: true, antialias: true });
      scene = new T.Scene();
      scene.fog = new T.Fog(new T.Color(bg), 9.5, 15);
      cam = new T.PerspectiveCamera(FOV, W / H, 0.1, 100);
      cam.position.z = CAM_Z;
      cam.updateMatrixWorld();
      hemi = new T.HemisphereLight(pal.sky, pal.gnd, 1.5);
      scene.add(hemi);
      const key = new T.DirectionalLight(0xffffff, 1.6);
      key.position.set(-3, 5, 6);
      scene.add(key);
      const rim = new T.DirectionalLight(0x9fb0ff, 1.2);
      rim.position.set(4, 2, -5);
      scene.add(rim);
      whale = new T.Group();
      whale.rotation.order = "YZX";
      scene.add(whale);

      // Body: a lathe profile, head at +x, tail at -x; back/belly colour per face.
      const prof = [
        [0, 0], [0.3, 0.06], [0.54, 0.28], [0.68, 0.65], [0.72, 1.05], [0.68, 1.5],
        [0.57, 2], [0.42, 2.5], [0.28, 2.95], [0.18, 3.3], [0.12, 3.55], [0, 3.7],
      ].map(([r, y]) => new T.Vector2(r, y));
      let g: ThreeNS.BufferGeometry = new T.LatheGeometry(prof, 10);
      g.rotateZ(Math.PI / 2);
      g.scale(1, 0.82, 1);
      g.translate(2, 0, 0);
      g = g.toNonIndexed();
      const pos = g.attributes.position as ThreeNS.BufferAttribute;
      const col = new Float32Array(pos.count * 3);
      g.setAttribute("color", new T.BufferAttribute(col, 3));
      const cb = new T.Color();
      const cl = new T.Color();
      paintBody = () => {
        cb.setHex(pal.back);
        cl.setHex(pal.belly);
        for (let i = 0; i < pos.count; i += 3) {
          const y = (pos.getY(i) + pos.getY(i + 1) + pos.getY(i + 2)) / 3;
          const k = Math.min(1, Math.max(0, (-y - 0.05) / 0.3));
          const c = cb.clone().lerp(cl, k);
          for (let j = 0; j < 3; j++) col.set([c.r, c.g, c.b], (i + j) * 3);
        }
        g.attributes.color.needsUpdate = true;
      };
      paintBody();
      const bm = new T.MeshStandardMaterial({ vertexColors: true, flatShading: true, roughness: 0.7, emissive: 0x1c2250 });
      body = new T.Mesh(g, bm);
      whale.add(body);
      basePos = (pos.array as Float32Array).slice();
      fin = new T.MeshStandardMaterial({ color: pal.fin, flatShading: true, roughness: 0.8 });

      const fs = new T.Shape(
        [
          [0.15, 0], [-0.05, 0.3], [-0.35, 0.8], [-0.75, 1.12], [-0.68, 0.7], [-0.55, 0.3],
          [-0.62, 0], [-0.55, -0.3], [-0.68, -0.7], [-0.75, -1.12], [-0.35, -0.8], [-0.05, -0.3],
        ].map(([x, y]) => new T.Vector2(x, y)),
      );
      const fg = new T.ExtrudeGeometry(fs, { depth: 0.07, bevelEnabled: false });
      fg.translate(0, 0, -0.035);
      fg.rotateX(Math.PI / 2);
      flukes = new T.Mesh(fg, fin);
      whale.add(flukes);

      const pf = new T.Shape([[0, 0], [0.35, -0.05], [0.1, 0.85], [-0.1, 0.7]].map(([x, y]) => new T.Vector2(x, y)));
      const pg = new T.ExtrudeGeometry(pf, { depth: 0.05, bevelEnabled: false });
      pg.rotateX(Math.PI / 2);
      pg.scale(0.8, 0.8, 0.8);
      finL = new T.Mesh(pg, fin);
      finL.position.set(1.05, -0.3, 0.42);
      whale.add(finL);
      finR = new T.Mesh(pg, fin);
      finR.position.set(1.05, -0.3, -0.42);
      finR.scale.z = -1;
      whale.add(finR);
      const dg = new T.ConeGeometry(0.12, 0.32, 4);
      const dorsal = new T.Mesh(dg, fin);
      dorsal.position.set(-0.85, 0.38, 0);
      dorsal.rotation.z = 0.6;
      whale.add(dorsal);
      const em = new T.MeshStandardMaterial({ color: pal.eye, roughness: 0.3 });
      const eg = new T.IcosahedronGeometry(0.055, 0);
      for (const z of [0.43, -0.43]) {
        const e = new T.Mesh(eg, em);
        e.position.set(1.5, -0.08, z);
        whale.add(e);
      }
      disposables.push(g, bm, fg, fin, pg, dg, em, eg);
    } catch {
      R = null; // no WebGL: sea and sonar still run, pings start beside the heading
    }
  }

  const size = () => {
    W = window.innerWidth;
    H = window.innerHeight;
    DPR = Math.min(window.devicePixelRatio || 1, 2);
    for (const c of [sea, sonar]) {
      c.width = Math.round(W * DPR);
      c.height = Math.round(H * DPR);
    }
    sx.setTransform(DPR, 0, 0, DPR, 0, 0);
    so.setTransform(DPR, 0, 0, DPR, 0, 0);
    if (R) {
      R.setPixelRatio(DPR);
      R.setSize(W, H, false);
      cam.aspect = W / H;
      cam.updateProjectionMatrix();
      cam.updateMatrixWorld();
    }
  };

  const repaint = () => {
    readColours();
    if (R) {
      (scene.fog as ThreeNS.Fog).color.set(bg);
      fin.color.setHex(pal.fin);
      hemi.color.setHex(pal.sky);
      hemi.groundColor.setHex(pal.gnd);
      paintBody();
    }
    if (rm.matches) frame(performance.now());
  };

  const pxPerUnit = () => H / (2 * CAM_Z * Math.tan((FOV * Math.PI) / 360));
  const toWorld = (x: number, y: number): [number, number] => {
    const k = pxPerUnit();
    return [(x - W / 2) / k, -(y - H / 2) / k];
  };
  const toScreen = (v: ThreeNS.Vector3): [number, number] => {
    const p = v.clone().project(cam);
    return [((p.x + 1) / 2) * W, ((1 - p.y) / 2) * H];
  };

  const letters = () => Array.from(heading.querySelectorAll<HTMLElement>("[data-letter]"));
  const glow = new WeakMap<HTMLElement, number>();
  /** Centre and box of the heading's text (not the full-width block). */
  const headingBox = () => {
    const r = heading.getBoundingClientRect();
    let right = r.left;
    for (const l of letters()) right = Math.max(right, l.getBoundingClientRect().right);
    const tw = Math.max(1, right - r.left);
    return { r, tw, x: r.left + tw / 2, y: r.top + r.height / 2 };
  };

  const head = { x: 0, y: 0, dx: 1, dy: 0 };

  function placeWhale(t: number, still: boolean) {
    const h = headingBox();
    const narrow = W < 600;
    if (!R || !THREE) {
      // No whale: ping from just above-left of the heading, toward it.
      head.x = h.r.left + (narrow ? 20 : -40);
      head.y = h.y - (narrow ? 70 : 60);
      head.dx = 0.8;
      head.dy = 0.6;
      return;
    }
    const T = THREE;
    const k = pxPerUnit();
    const lenPx = narrow ? 110 : Math.min(190, W * 0.15);
    whale.scale.setScalar(lenPx / (4 * k));
    const Rx = (narrow ? W * 0.36 : Math.max(h.tw / 2 + 150, Math.min(W * 0.3, 380))) / k;
    const Rz = 2.6;
    const th = still ? 2.6 : t * 0.16;
    const [wx, wy] = toWorld(h.x, h.y - (narrow ? 78 : 92));
    const orbit = (a: number) =>
      new T.Vector3(wx + Rx * Math.cos(a), wy - 0.28 * Math.sin(a) * (90 / k) + 0.12 * Math.sin(a * 3.1), Rz * Math.sin(a));
    let p = orbit(th);
    let v = orbit(th + 0.01).sub(p);
    if (still) {
      const [sx0, sy0] = toWorld(h.r.left + (narrow ? 60 : -170), h.y - (narrow ? 95 : 70));
      p = new T.Vector3(sx0, sy0, 0.6);
      v = new T.Vector3(1, -0.05, 0);
    }
    whale.position.copy(p);
    whale.rotation.y = Math.atan2(-v.z, v.x);
    whale.rotation.z = Math.atan2(v.y, Math.hypot(v.x, v.z)) * 0.8 + (still ? 0 : 0.06 * Math.sin(t * 1.6));
    whale.rotation.x = -0.42 * Math.cos(whale.rotation.y);
    // Tail flex
    const amp = still ? 0.04 : 0.18;
    const attr = body.geometry.attributes.position as ThreeNS.BufferAttribute;
    const arr = attr.array as Float32Array;
    for (let i = 0; i < arr.length; i += 3) arr[i + 1] = basePos[i + 1] + tailBend(basePos[i], t, amp);
    attr.needsUpdate = true;
    const fy = tailBend(-1.62, t, amp);
    const fy2 = tailBend(-1.67, t, amp);
    flukes.position.set(-1.62, fy, 0);
    flukes.rotation.z = Math.atan2(fy - fy2, 0.05) + (still ? 0 : 0.15 * Math.sin(t * 3.2 - 2.6));
    const fl = still ? 0 : 0.25 * Math.sin(t * 1.7);
    finL.rotation.set(0.3 + fl, -0.7, 0);
    finR.rotation.set(-0.3 - fl, 0.7, 0);
    whale.updateMatrixWorld();
    const hp = toScreen(whale.localToWorld(new T.Vector3(2.05, 0, 0)));
    const fp = toScreen(whale.localToWorld(new T.Vector3(3, 0, 0)));
    const d = Math.hypot(fp[0] - hp[0], fp[1] - hp[1]) || 1;
    head.x = hp[0];
    head.y = hp[1];
    head.dx = (fp[0] - hp[0]) / d;
    head.dy = (fp[1] - hp[1]) / d;
    R.render(scene, cam);
  }

  // ---------- sonar ----------
  type Pulse = { t0: number; x: number; y: number; dx: number; dy: number; echo: boolean; hit: boolean };
  const pulses: Pulse[] = [];
  let nextPing = 1.2;
  const ping = (t: number, x: number, y: number, dx: number, dy: number, echo: boolean) => {
    if (!echo) {
      // Aim mostly at the heading, a little along the whale's heading.
      const h = headingBox();
      const d = Math.hypot(h.x - x, h.y - y) || 1;
      dx = dx * 0.35 + ((h.x - x) / d) * 0.65;
      dy = dy * 0.35 + ((h.y - y) / d) * 0.65;
      const n = Math.hypot(dx, dy) || 1;
      dx /= n;
      dy /= n;
    }
    pulses.push({ t0: t, x, y, dx, dy, echo, hit: false });
  };

  function drawSonar(t: number) {
    so!.clearRect(0, 0, W, H);
    const [r, g, b] = dot;
    const h = headingBox();
    const ls = letters();
    for (let i = pulses.length - 1; i >= 0; i--) {
      const p = pulses[i];
      const age = t - p.t0;
      const speed = p.echo ? 150 : 230;
      const maxA = p.echo ? 1.8 : 2.8;
      if (age > maxA) {
        pulses.splice(i, 1);
        continue;
      }
      for (let k = 0; k < 3; k++) {
        const ak = age - k * 0.12;
        if (ak <= 0) continue;
        const rad = ak * speed + 8;
        const fade = (1 - ak / maxA) ** 1.5 * (p.echo ? 0.55 : 1) * (1 - k * 0.22);
        const n = Math.max(24, Math.floor(rad * 0.45));
        for (let j = 0; j < n; j++) {
          const an = (j / n) * Math.PI * 2;
          const cx = Math.cos(an);
          const cy = Math.sin(an);
          const cone = p.echo ? 0.6 : Math.max(0, cx * p.dx + cy * p.dy);
          const al = fade * (p.echo ? 0.6 : 0.12 + 0.88 * cone ** 3);
          if (al < 0.02) continue;
          so!.fillStyle = `rgba(${r},${g},${b},${al})`;
          const s = 1.3 + cone * 1.9;
          so!.fillRect(p.x + cx * rad - s / 2, p.y + cy * rad - s / 2, s, s);
        }
      }
      if (!p.echo) {
        const rad = age * 230 + 8;
        for (const l of ls) {
          const q = l.getBoundingClientRect();
          const d = Math.hypot(q.left + q.width / 2 - p.x, q.top + q.height / 2 - p.y);
          if (Math.abs(d - rad) < 14) glow.set(l, 1);
        }
        if (!p.hit && rad > Math.hypot(h.x - p.x, h.y - p.y)) {
          p.hit = true;
          ping(t, h.x, h.y, 0, 0, true); // the heading answers back
        }
      }
    }
    for (const l of ls) {
      const g0 = (glow.get(l) ?? 0) * 0.94;
      glow.set(l, g0);
      l.style.setProperty("--g", g0 < 0.01 ? "0" : g0.toFixed(3));
    }
  }

  function drawSonarStill() {
    so!.clearRect(0, 0, W, H);
    const [r, g, b] = dot;
    const base = Math.atan2(head.dy, head.dx);
    for (let k = 1; k <= 3; k++) {
      const rad = k * 38;
      so!.fillStyle = `rgba(${r},${g},${b},${0.7 - k * 0.17})`;
      for (let j = -14; j <= 14; j++) {
        const an = base + j * 0.06;
        so!.fillRect(head.x + Math.cos(an) * rad - 1, head.y + Math.sin(an) * rad - 1, 2, 2);
      }
    }
    for (const l of letters()) l.style.setProperty("--g", "0");
  }

  // ---------- sea (dot grid, bottom third) ----------
  const ptr = { x: -1e4, y: -1e4, lastRip: 0, lx: 0, ly: 0 };
  const rips: { X: number; D: number; t0: number; s: number }[] = [];
  const addRip = (x: number, y: number, s: number) => {
    const w = seaPoint(x, y, W, H);
    if (!w) return;
    rips.push({ ...w, t0: performance.now() / 1000, s });
    if (rips.length > 8) rips.shift();
  };
  const onMove = (e: PointerEvent) => {
    ptr.x = e.clientX;
    ptr.y = e.clientY;
    const now = performance.now() / 1000;
    if (!rm.matches && e.clientY > (H * 2) / 3 && now - ptr.lastRip > 0.22 && Math.hypot(e.clientX - ptr.lx, e.clientY - ptr.ly) > 40) {
      addRip(e.clientX, e.clientY, 0.45);
      ptr.lastRip = now;
      ptr.lx = e.clientX;
      ptr.ly = e.clientY;
    }
  };
  const onDown = (e: PointerEvent) => {
    if (!rm.matches) addRip(e.clientX, e.clientY, 1);
  };
  const onLeave = () => {
    ptr.x = ptr.y = -1e4;
  };

  function drawSea(t: number, still: boolean) {
    sx!.clearRect(0, 0, W, H);
    const top = (H * 2) / 3;
    const bh = H - top;
    const [r, g, b] = dot;
    const cols = Math.min(150, Math.round(W / 11));
    const pw = seaPoint(ptr.x, ptr.y, W, H);
    for (let i = 0; i < SEA_ROWS; i++) {
      const f = i / (SEA_ROWS - 1);
      const p = SEA_FAR + f * f * (1 - SEA_FAR);
      const D = 1 / p;
      const y0 = top + (bh * (p - SEA_FAR)) / (1 - SEA_FAR);
      for (let j = 0; j <= cols; j++) {
        const X = (((j / cols) * 2 - 1) * (W / 2 + 40)) / p;
        let hgt = still
          ? 5 * Math.sin(X * 0.012 + D * 1.3)
          : 6 * Math.sin(X * 0.011 + t * 0.8 + D * 1.4) + 3.5 * Math.sin(X * 0.006 - t * 0.55 + D * 2.3);
        let lift = 0;
        if (pw && !still) {
          const d2 = ((X - pw.X) * p) ** 2 + ((D - pw.D) * 95) ** 2;
          lift += 16 * Math.exp(-d2 / 7000);
        }
        for (const q of rips) {
          const a = t - q.t0;
          if (a > 2.6) continue;
          const d = Math.hypot((X - q.X) * p, (D - q.D) * 95);
          const rr = a * 140;
          lift += q.s * 13 * Math.exp(-((d - rr) ** 2) / 500) * (1 - a / 2.6);
        }
        hgt += lift;
        const sxp = W / 2 + X * p;
        const syp = y0 - hgt * p;
        if (sxp < -4 || sxp > W + 4) continue;
        const al = (0.1 + 0.38 * p) * (0.75 + hgt * 0.02) + Math.min(0.5, lift * 0.03);
        const s = 0.9 + 1.9 * p + lift * 0.05;
        sx!.fillStyle = `rgba(${r},${g},${b},${Math.max(0.04, Math.min(0.9, al))})`;
        sx!.fillRect(sxp - s / 2, syp - s / 2, s, s);
      }
    }
    for (let i = rips.length - 1; i >= 0; i--) if (t - rips[i].t0 > 2.6) rips.splice(i, 1);
  }

  // ---------- loop ----------
  let raf = 0;
  function frame(now: number) {
    const t = now / 1000;
    const still = rm.matches;
    placeWhale(t, still);
    drawSea(t, still);
    if (still) {
      pulses.length = 0;
      drawSonarStill();
      return;
    }
    if (t > nextPing) {
      ping(t, head.x, head.y, head.dx, head.dy, false);
      nextPing = t + PING_EVERY;
    }
    drawSonar(t);
    raf = requestAnimationFrame(frame);
  }
  const start = () => {
    cancelAnimationFrame(raf);
    raf = requestAnimationFrame(frame);
  };
  const onResize = () => {
    size();
    if (rm.matches) frame(performance.now());
  };
  const onScroll = () => {
    if (rm.matches) frame(performance.now());
  };

  size();
  const mo = new MutationObserver(repaint);
  mo.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "class"] });
  darkQ.addEventListener("change", repaint);
  rm.addEventListener("change", start);
  window.addEventListener("resize", onResize);
  window.addEventListener("scroll", onScroll, { passive: true });
  window.addEventListener("pointermove", onMove, { passive: true });
  window.addEventListener("pointerdown", onDown, { passive: true });
  document.addEventListener("pointerleave", onLeave);
  // Heading text changes (language switch) move the letters: redraw a still frame.
  const ro = new ResizeObserver(onScroll);
  ro.observe(heading);
  start();

  return () => {
    cancelAnimationFrame(raf);
    mo.disconnect();
    ro.disconnect();
    darkQ.removeEventListener("change", repaint);
    rm.removeEventListener("change", start);
    window.removeEventListener("resize", onResize);
    window.removeEventListener("scroll", onScroll);
    window.removeEventListener("pointermove", onMove);
    window.removeEventListener("pointerdown", onDown);
    document.removeEventListener("pointerleave", onLeave);
    for (const d of disposables) d.dispose();
    R?.dispose();
  };
}
