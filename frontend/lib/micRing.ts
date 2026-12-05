/**
 * The audio-reactive ring around the "Tap to talk" mic (Dec 5 redesign, from the
 * mic-visualizer live demo): 72 short mirrored bars in a slowly turning ring, plus faint echo
 * rings on loud peaks. No glow. Idle: a quiet ring of dots. Reduced motion: one steady ring
 * whose thickness and opacity follow loudness; nothing spins or ripples.
 *
 * Pure drawing code: React owns nothing per frame (components/HoldToRecord.tsx runs the loop).
 */

const N = 72;
const HALF = N / 2;
const GAIN = 1.8; // the demo's default sensitivity
const ECHO_MS = 1400;

export interface RingState {
  level: number;
  bars: Float32Array;
  echoes: { born: number; amp: number }[];
  lastEcho: number;
  t0: number;
  freq: Uint8Array<ArrayBuffer> | null;
  wave: Float32Array<ArrayBuffer> | null;
}

export function newRingState(now: number): RingState {
  return { level: 0, bars: new Float32Array(HALF), echoes: [], lastEcho: 0, t0: now, freq: null, wave: null };
}

/** Read the analyser into level (0-1) and HALF bar heights, with fast attack and slow release. */
export function sampleRing(st: RingState, analyser: AnalyserNode | null, now: number): void {
  let target = 0;
  const next = new Float32Array(HALF);
  if (analyser) {
    if (!st.wave || st.wave.length !== analyser.fftSize) st.wave = new Float32Array(analyser.fftSize);
    if (!st.freq || st.freq.length !== analyser.frequencyBinCount) st.freq = new Uint8Array(analyser.frequencyBinCount);
    analyser.getFloatTimeDomainData(st.wave);
    let sum = 0;
    for (const v of st.wave) sum += v * v;
    const rms = Math.sqrt(sum / st.wave.length);
    target = Math.min(1, Math.max(0, (20 * Math.log10(rms + 1e-6) + 55) / 45) * GAIN * 0.6);
    analyser.getByteFrequencyData(st.freq);
    // Voice is mostly ~80 Hz-5 kHz: spread the bars over that range on a log scale.
    const nyq = analyser.context.sampleRate / 2;
    const lo = 80;
    const hi = 5000;
    const f = st.freq;
    for (let i = 0; i < HALF; i++) {
      const f0 = lo * (hi / lo) ** (i / HALF);
      const f1 = lo * (hi / lo) ** ((i + 1) / HALF);
      const b0 = Math.floor((f0 / nyq) * f.length);
      const b1 = Math.max(b0 + 1, Math.ceil((f1 / nyq) * f.length));
      let m = 0;
      for (let b = b0; b < b1 && b < f.length; b++) m = Math.max(m, f[b]);
      next[i] = Math.min(1, (m / 255) ** 1.6 * GAIN * 0.9);
    }
  }
  st.level += (target - st.level) * (target > st.level ? 0.5 : 0.12);
  for (let i = 0; i < HALF; i++) st.bars[i] += (next[i] - st.bars[i]) * (next[i] > st.bars[i] ? 0.6 : 0.15);
  if (st.level > 0.5 && now - st.lastEcho > 280) {
    st.echoes.push({ born: now, amp: st.level });
    st.lastEcho = now;
  }
  st.echoes = st.echoes.filter((e) => now - e.born < ECHO_MS);
}

/**
 * Draw one frame. `r` is the mic button's radius in CSS px; the ring is centred on the canvas.
 * Returns the mic scale (1 to ~1.03) so the button can pulse with loud speech.
 */
export function drawRing(
  ctx: CanvasRenderingContext2D,
  w: number,
  h: number,
  r: number,
  color: string,
  mode: "idle" | "live" | "reduced",
  st: RingState,
  now: number,
): number {
  const cx = w / 2;
  const cy = h / 2;
  const K = r / 74; // the demo was designed around a 74 px radius
  ctx.clearRect(0, 0, w, h);
  ctx.strokeStyle = color;
  ctx.lineCap = "round";

  if (mode === "idle") {
    ctx.globalAlpha = 0.35;
    ctx.lineWidth = 3 * K;
    const r0 = r + 14 * K;
    for (let k = 0; k < N; k++) {
      const a = (k / N) * Math.PI * 2;
      ctx.beginPath();
      ctx.moveTo(cx + Math.cos(a) * r0, cy + Math.sin(a) * r0);
      ctx.lineTo(cx + Math.cos(a) * (r0 + 5 * K), cy + Math.sin(a) * (r0 + 5 * K));
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
    return 1;
  }

  if (mode === "reduced") {
    ctx.beginPath();
    ctx.arc(cx, cy, r + 18 * K, 0, Math.PI * 2);
    ctx.globalAlpha = 0.35 + 0.55 * st.level;
    ctx.lineWidth = (4 + 14 * st.level) * K;
    ctx.stroke();
    ctx.globalAlpha = 1;
    return 1;
  }

  const bass = st.level * 0.85;
  const t = (now - st.t0) / 1000;
  for (const e of st.echoes) {
    const p = (now - e.born) / ECHO_MS;
    ctx.beginPath();
    ctx.arc(cx, cy, r + (30 + p * 150) * K, 0, Math.PI * 2);
    ctx.globalAlpha = (1 - p) * 0.55 * e.amp;
    ctx.lineWidth = (2 + 3 * (1 - p) * e.amp) * K;
    ctx.stroke();
  }
  const rot = t * 0.25;
  ctx.lineWidth = 3 * K;
  ctx.globalAlpha = 0.65;
  for (let k = 0; k < N; k++) {
    const i = k < HALF ? k : N - 1 - k;
    const len = (2 + 6 * st.level + st.bars[i] * 38) * K; // short, understated bars
    const a = rot + (k / N) * Math.PI * 2 - Math.PI / 2;
    const r0 = r + (12 + bass * 4) * K;
    const ca = Math.cos(a);
    const sa = Math.sin(a);
    ctx.beginPath();
    ctx.moveTo(cx + ca * r0, cy + sa * r0);
    ctx.lineTo(cx + ca * (r0 + len), cy + sa * (r0 + len));
    ctx.stroke();
  }
  ctx.beginPath();
  ctx.arc(cx, cy, r + 6 * K, 0, Math.PI * 2);
  ctx.lineWidth = 2 * K;
  ctx.globalAlpha = 0.5;
  ctx.stroke();
  ctx.globalAlpha = 1;
  return 1 + bass * 0.03;
}
