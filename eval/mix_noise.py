"""H6 Noise test (Hayley): mix room noise into held-out clips at 10, 5 and 0 dB.

    y = s + alpha * n,   alpha = sqrt(P_s / (P_n * 10^(SNR/10)))

P_s is the power of the clip's active speech (10 ms frames within 30 dB of the loudest
frame), so a long lead-in silence doesn't make the speech look quieter than it is. P_n is
the power of the noise segment used. Noise is added to the whole clip, lead-in included,
so the noise check (H3) hears it the way it would in a real room.

Rules from the plan:
  * held-out clips get room_noise_02 only; setup clips (for tuning) get room_noise_01 only,
    so the noise test never hears noise the filter was tuned on.
  * clips are decoded untrimmed (no zero padding): the lead-in is part of the test.
  * each clip gets its own random but repeatable noise offset (fixed seed).

Usage (from the repo root):
    python eval/mix_noise.py                                  # held-out x room_noise_02, 10/5/0 dB
    python eval/mix_noise.py --split setup                    # setup x room_noise_01 (tuning)
    python eval/mix_noise.py --levels 20 10 5 0 --noise eval/noise/cafe.m4a

Writes eval/noisy/<split>/<level>dB/<clip>.wav and eval/noisy/<split>/manifest.json.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

REPO_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_DIR / "backend"))

from app.services.audio import SAMPLE_RATE, convert_to_wav_sync, load_wav  # noqa: E402

EVAL_DIR = REPO_DIR / "eval"
DEFAULT_NOISE = {"heldout": "room_noise_02", "setup": "room_noise_01"}
SEED = 20261205
FRAME = SAMPLE_RATE // 100  # 10 ms
ACTIVE_DB = 30.0


def active_power(x: np.ndarray) -> float:
    """Mean power of the frames within ACTIVE_DB of the loudest frame (the speech)."""
    n = len(x) // FRAME
    if n == 0:
        return float(np.mean(x**2))
    frames = x[: n * FRAME].reshape(n, FRAME)
    p = np.mean(frames**2, axis=1)
    if p.max() <= 0:
        return 0.0
    keep = p >= p.max() * 10 ** (-ACTIVE_DB / 10)
    return float(p[keep].mean())


def noise_segment(noise: np.ndarray, length: int, rng: np.random.Generator) -> np.ndarray:
    """A `length`-sample stretch of the noise from a random offset, looped if too short."""
    if noise.size >= length:
        start = int(rng.integers(0, noise.size - length + 1))
        return noise[start : start + length]
    reps = int(np.ceil(length / noise.size)) + 1
    start = int(rng.integers(0, noise.size))
    return np.tile(noise, reps)[start : start + length]


def mix(speech: np.ndarray, noise: np.ndarray, snr_db: float) -> tuple[np.ndarray, float]:
    """speech + alpha * noise at `snr_db`. Returns (mix clipped to [-1, 1], alpha)."""
    p_s, p_n = active_power(speech), float(np.mean(noise**2))
    if p_s <= 0 or p_n <= 0:
        raise ValueError("speech or noise is silent; cannot set an SNR")
    alpha = float(np.sqrt(p_s / (p_n * 10 ** (snr_db / 10))))
    y = speech + alpha * noise
    return np.clip(y, -1.0, 1.0).astype(np.float32), alpha


def read_audio(path: Path, workdir: Path) -> np.ndarray:
    """Any audio file -> untrimmed 16 kHz mono float32."""
    wav = convert_to_wav_sync(path, workdir / f"{path.stem}.{abs(hash(str(path)))}.wav", trim=False)
    return load_wav(wav)


def write_wav(path: Path, x: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())


def find_noise(name_or_path: str) -> Path:
    p = Path(name_or_path)
    if p.is_file():
        return p
    hits = sorted((EVAL_DIR / "noise").glob(f"{name_or_path}.*"))
    if not hits:
        raise SystemExit(f"noise file not found: {name_or_path} (looked in eval/noise/)")
    return hits[0]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--labels", type=Path, default=EVAL_DIR / "labels.json")
    ap.add_argument("--split", choices=["heldout", "setup"], default="heldout")
    ap.add_argument("--noise", help="noise file or name in eval/noise/ (default by split)")
    ap.add_argument("--levels", type=float, nargs="+", default=[10, 5, 0])
    ap.add_argument("--out", type=Path, default=EVAL_DIR / "noisy")
    a = ap.parse_args(argv)

    labels = json.loads(a.labels.read_text())
    rows = [r for r in labels if r.get("split") == a.split]
    if not rows:
        raise SystemExit(f"no {a.split} clips in {a.labels}")
    noise_path = find_noise(a.noise or DEFAULT_NOISE[a.split])
    other = DEFAULT_NOISE["setup" if a.split == "heldout" else "heldout"]
    if noise_path.stem == other:
        raise SystemExit(f"{a.split} clips must not use {other}: tuning and test noise stay separate")

    out_dir = a.out / a.split
    manifest = {"split": a.split, "noise": str(noise_path.relative_to(REPO_DIR) if noise_path.is_relative_to(REPO_DIR) else noise_path),
                "levels_db": a.levels, "seed": SEED, "clips": []}
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        noise = read_audio(noise_path, work)
        for i, r in enumerate(rows):
            src = a.labels.parent / r["clip"]
            speech = read_audio(src, work)
            seg = noise_segment(noise, speech.size, np.random.default_rng(SEED + i))
            entry = {"clip": r["clip"], "text": r.get("text", r.get("true_text")), "mixes": {}}
            for level in a.levels:
                y, alpha = mix(speech, seg, level)
                dst = out_dir / f"{level:g}dB" / f"{Path(r['clip']).stem}.wav"
                write_wav(dst, y)
                entry["mixes"][f"{level:g}"] = {"file": str(dst.relative_to(a.out)), "alpha": round(alpha, 6)}
            manifest["clips"].append(entry)
            print(f"  {r['clip']}: {', '.join(f'{lv:g} dB' for lv in a.levels)}")
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    print(f"Mixed {len(rows)} {a.split} clips with {noise_path.name} -> {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
