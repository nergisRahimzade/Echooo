"""H6 Noise test (Hayley): mix room noise into held-out clips at 10, 5 and 0 dB.

Does the noise filter (H4, NOISE_CLEANUP=wiener) help? For every held-out clip in labels.json
that has key information, and every level:

  mixed   the clip + the recorded room noise, scaled so speech-to-noise is exactly that level
  OFF     Whisper on the mixed audio (as the live app does with the switch off)
  ON      the same, plus Whisper on noise.clean(mixed) as extra guesses (H5: the original always
          goes to Whisper; a quiet result from clean() adds nothing)

Echo's pick: with --agent, the agent (LLM_PROVIDER, no memory tools: an empty in-memory
database) picks from the guesses; without it, the top guess. Also reported: key information
right in ANY guess (what the agent had to choose from).
Report per level: "off x of N, on y of N" and the W1 verdict (eval/metrics.w1_verdict).
Optional --spectrogram writes one before/after PNG for the slide.

Whisper output is cached in eval/cache/noise/<level>/ (git-ignored), so a rerun makes no calls.
Only held-out clips are used; nothing here is tuned. Recordings stay local (see .gitignore).

Usage (from the repo root):
    python eval/mix_noise.py --clips eval/clips --noise eval/noise/room.wav [--labels eval/labels.json]
                             [--levels 10 5 0] [--lang tr] [--agent] [--spectrogram eval/results/noise.png]
Writes eval/results/noise_test.json and appends the table to eval/results/noise_log.md.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import struct
import sys
import zlib
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

EVAL_DIR = Path(__file__).resolve().parent
REPO_DIR = EVAL_DIR.parent
sys.path.insert(0, str(REPO_DIR / "backend"))
sys.path.insert(0, str(EVAL_DIR))

import metrics  # noqa: E402

SR = 16_000
LEVELS = (10, 5, 0)
HELDOUT_SPLITS = {"heldout", "held-out", "held_out", "test"}
DEFAULT_LABELS = EVAL_DIR / "labels.json"
CACHE_DIR = EVAL_DIR / "cache" / "noise"
RESULTS_DIR = EVAL_DIR / "results"


# ---------- mixing ----------

def power(x: np.ndarray) -> float:
    return float(np.mean(np.asarray(x, dtype=np.float64) ** 2))


def fit_noise(noise: np.ndarray, length: int, offset: int = 0) -> np.ndarray:
    """The room noise looped (from `offset`) to exactly `length` samples."""
    if noise.size == 0:
        raise ValueError("empty noise recording")
    reps = int(np.ceil((length + offset) / noise.size)) + 1
    return np.tile(noise, reps)[offset: offset + length]


def mix_at_snr(clean: np.ndarray, noise: np.ndarray, snr_db: float, offset: int = 0) -> np.ndarray:
    """clean + noise scaled so that 10 log10(P_clean / P_noise) = snr_db (whole-clip power)."""
    n = fit_noise(np.asarray(noise, dtype=np.float64), clean.size, offset)
    scale = np.sqrt(power(clean) / (power(n) * 10 ** (snr_db / 10)))
    mixed = np.asarray(clean, dtype=np.float64) + scale * n
    peak = np.max(np.abs(mixed))
    return (mixed / peak * 0.99 if peak > 1.0 else mixed).astype(np.float32)


# ---------- labels ----------

def heldout_clips(labels: list | dict) -> list[dict]:
    """Held-out entries with key information: {clip, text, key}. Same label format as run_eval."""
    entries = labels if isinstance(labels, list) else [{"clip": k, **v} for k, v in labels.items()]
    out = []
    for e in entries:
        split = str(e.get("split", "")).strip().lower()
        clip, text = e.get("clip") or e.get("file"), e.get("text") or e.get("true_text")
        key = e.get("key") or e.get("key_info")
        if clip and text and key and split in HELDOUT_SPLITS:
            out.append({"clip": clip, "text": text, "key": key})
    return out


# ---------- report ----------

def summarize(rows: list[dict], levels=LEVELS) -> dict:
    """Per level: N, off/on counts (Echo's pick and any guess), and the W1 verdict."""
    report = {}
    for level in levels:
        r = [x for x in rows if x["level"] == level]
        off = sum(1 for x in r if x["off_pick_right"])
        on = sum(1 for x in r if x["on_pick_right"])
        report[str(level)] = {
            "n": len(r),
            "off": off,
            "on": on,
            "off_any": sum(1 for x in r if x["off_any_right"]),
            "on_any": sum(1 for x in r if x["on_any_right"]),
            "cleaned_used": sum(1 for x in r if x["cleaned_used"]),
            "verdict": metrics.w1_verdict(on, off),
        }
    return report


def table(report: dict, pick: str) -> str:
    lines = [f"| Level | Key info right ({pick}) | In any guess | Cleaned audio used | W1 |", "|---|---|---|---|---|"]
    for level, s in report.items():
        lines.append(f"| {level} dB | off {s['off']} of {s['n']}, on {s['on']} of {s['n']} | "
                     f"off {s['off_any']}, on {s['on_any']} | {s['cleaned_used']} of {s['n']} | {s['verdict']} |")
    return "\n".join(lines)


# ---------- spectrogram PNG (no plotting library needed) ----------

def _png(gray: np.ndarray) -> bytes:
    h, w = gray.shape
    raw = b"".join(b"\x00" + gray[i].tobytes() for i in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def spectrogram_png(before: np.ndarray, after: np.ndarray, path: Path) -> Path:
    """Before (top) and after (bottom) log spectrograms on one shared scale, low frequencies at the bottom."""
    from app.services.noise import _spectrum

    specs = [10 * np.log10(np.abs(_spectrum(np.asarray(x, dtype=np.float64))) ** 2 + 1e-12) for x in (before, after)]
    hi = max(s.max() for s in specs)
    lo = hi - 80.0
    rows = [np.flipud(np.clip((s - lo) / (hi - lo), 0, 1) * 255).astype(np.uint8) for s in specs]
    gap = np.full((4, rows[0].shape[1]), 255, np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_png(np.vstack([rows[0], gap, rows[1]])))
    return path


# ---------- running Echo (Whisper + optional agent), cached ----------

async def _whisper(samples: np.ndarray, cache: Path, lang: str | None, tmp: Path) -> list[dict]:
    if cache.exists():
        return json.loads(cache.read_text())
    from app.services.asr import get_candidates
    from app.services.audio import write_wav

    wav = write_wav(tmp, samples)
    out = [{"text": c.text, "language": c.language, "readings": c.readings} for c in await get_candidates(wav, lang, None)]
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out, ensure_ascii=False))
    return out


async def _pick(texts: list[str], lang: str | None, use_agent: bool) -> str:
    if not texts:
        return ""
    if not use_agent:
        return texts[0]
    from mongomock_motor import AsyncMongoMockClient

    from app.agent.run import AgentError, interpret
    from app.agent.tools import ToolContext

    ctx = ToolContext(db=AsyncMongoMockClient()["noise_eval"], user_id="eval", session_id="eval")
    try:
        return (await interpret(ctx, texts, [], lang)).sentence
    except AgentError:
        return texts[0]  # as the live app: the best guess when the agent fails


async def run(args) -> dict:
    from app.services import noise
    from app.services.audio import load_untrimmed_sync

    clips = heldout_clips(json.loads(Path(args.labels).read_text()))
    room = load_untrimmed_sync(Path(args.noise))
    rows, tmp = [], CACHE_DIR / "_tmp.wav"
    for i, c in enumerate(clips):
        clean = load_untrimmed_sync(Path(args.clips) / c["clip"])
        for level in args.levels:
            mixed = mix_at_snr(clean, room, level, offset=(i * 7919) % max(room.size, 1))
            stem = Path(c["clip"]).stem
            off = await _whisper(mixed, CACHE_DIR / str(level) / f"{stem}.json", args.lang, tmp)
            cleaned = noise.clean(mixed)
            extra = await _whisper(cleaned, CACHE_DIR / str(level) / f"{stem}.cleaned.json", args.lang, tmp) if cleaned is not None else []
            off_texts = [g["text"] for g in off]
            on_texts = off_texts + [g["text"] for g in extra if metrics.tokens(g["text"]) not in [metrics.tokens(t) for t in off_texts]]
            off_pick, on_pick = await _pick(off_texts, args.lang, args.agent), await _pick(on_texts, args.lang, args.agent)
            rows.append({
                "clip": c["clip"], "level": level, "snr_measured": noise.estimate_snr(mixed),
                "cleaned_used": cleaned is not None,
                "off_pick": off_pick, "on_pick": on_pick,
                "off_pick_right": bool(metrics.key_info_kept(off_pick, c["key"])),
                "on_pick_right": bool(metrics.key_info_kept(on_pick, c["key"])),
                "off_any_right": any(metrics.key_info_kept(t, c["key"]) for t in off_texts),
                "on_any_right": any(metrics.key_info_kept(t, c["key"]) for t in on_texts),
            })
            if args.spectrogram and i == 0 and level == min(args.levels) and cleaned is not None:
                spectrogram_png(mixed, cleaned, Path(args.spectrogram))
    tmp.unlink(missing_ok=True)
    return {"rows": rows, "summary": summarize(rows, args.levels)}


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--labels", default=str(DEFAULT_LABELS))
    p.add_argument("--clips", required=True, help="folder with the held-out recordings named as in labels.json")
    p.add_argument("--noise", required=True, help="the recorded room noise (any audio format)")
    p.add_argument("--levels", type=int, nargs="+", default=list(LEVELS))
    p.add_argument("--lang", default=None, help="Whisper language (tr / en); default auto-detect")
    p.add_argument("--agent", action="store_true", help="let the agent pick (calls the LLM); default: top guess")
    p.add_argument("--spectrogram", default=None, help="write a before/after PNG here")
    args = p.parse_args(argv)

    result = asyncio.run(run(args))
    pick = "agent's pick" if args.agent else "top guess"
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "noise_test.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    text = table(result["summary"], pick)
    with (RESULTS_DIR / "noise_log.md").open("a") as log:
        log.write(f"\n## Noise test {datetime.now(UTC):%Y-%m-%d %H:%M} UTC ({len(result['rows'])} clip-levels, {pick})\n\n{text}\n")
    print(text)


if __name__ == "__main__":
    main()
