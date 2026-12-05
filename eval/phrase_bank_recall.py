"""L4 check: does the right sentence appear in the guess list more often with phrase-bank guesses?

Setup clips only (split "setup" in eval/labels.json); held-out clips are never read.
For each setup clip:
  - Whisper only:          is the true text among the cached Whisper guesses?
  - Whisper + phrase bank: is it among the Whisper guesses plus the 3 closest phrase-bank
                           sentences per guess (L4 build_guesses)?
The phrase bank for a clip is the other setup clips' texts (leave-one-out: a clip's own text
only counts if the user also recorded it in another clip) plus any --phrases given.
The error model is the prior alone (data/prior_torgo.json, or equal counts), so the clips
being tested never feed their own costs.

Usage (from the repo root):
    python eval/phrase_bank_recall.py [--labels eval/labels.json] [--cache-dir eval/cache/setup]
                                      [--phrases phrases.json] [--lang en] [--run --clips-dir eval/clips]

Whisper cache: eval/cache/setup/<clip stem>.json = {"candidates": [{"text": ...}, ...]}.
--run fills missing cache files with Whisper (no personal prompt), so a second run makes no calls.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Awaitable, Callable

REPO_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_DIR / "backend"))

from app.services import confusion  # noqa: E402
from app.services.rerank import build_guesses, contains  # noqa: E402
from app.text import normalize  # noqa: E402

DEFAULT_LABELS = REPO_DIR / "eval" / "labels.json"
DEFAULT_CACHE = REPO_DIR / "eval" / "cache" / "setup"
DEFAULT_CLIPS = REPO_DIR / "eval" / "clips"

Transcriber = Callable[[Path], Awaitable[list]]  # Whisper guesses: texts or {"text", "readings"}


def setup_clips(labels: list | dict) -> list[tuple[str, str]]:
    from scripts.confusion_counts import setup_clips as parse

    return parse(labels)


def cache_path(cache_dir: Path, clip: str) -> Path:
    return cache_dir / f"{Path(clip).stem}.json"


def read_cached(cache_dir: Path, clip: str) -> list[str] | None:
    path = cache_path(cache_dir, clip)
    if not path.exists():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    return [c["text"] if isinstance(c, dict) else c for c in record.get("candidates", [])]


async def fill_cache(clips: list[tuple[str, str]], cache_dir: Path, clips_dir: Path, transcribe: Transcriber) -> int:
    """Run Whisper on clips that have no cached output yet. Returns how many calls were made."""
    calls = 0
    for clip, _ in clips:
        path = cache_path(cache_dir, clip)
        if path.exists():
            continue
        texts = await transcribe(clips_dir / clip)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"clip": clip, "candidates": [t if isinstance(t, dict) else {"text": t} for t in texts]}, ensure_ascii=False), encoding="utf-8")
        calls += 1
    return calls


def evaluate(clips: list[tuple[str, str]], cache_dir: Path, user, lang: str, extra_phrases=()) -> dict:
    """Count how often the true text is in the list, Whisper only vs. Whisper + phrase bank."""
    rows = []
    for i, (clip, truth) in enumerate(clips):
        whisper = read_cached(cache_dir, clip)
        if whisper is None:
            rows.append({"clip": clip, "missing": True})
            continue
        bank = [t for j, (_, t) in enumerate(clips) if j != i] + list(extra_phrases)
        guesses = build_guesses(whisper, bank, user, lang)
        rows.append({
            "clip": clip,
            "missing": False,
            "whisper": contains(whisper, truth),
            "with_bank": contains(guesses, truth),
            "seen_before": any(normalize(t) == normalize(truth) for t in bank),
        })
    used = [r for r in rows if not r["missing"]]
    return {
        "clips": len(used),
        "missing": len(rows) - len(used),
        "whisper": sum(r["whisper"] for r in used),
        "with_bank": sum(r["with_bank"] for r in used),
        "seen_before": sum(r["seen_before"] for r in used),
        "rows": rows,
    }


def whisper_transcriber(lang: str, workdir: Path) -> Transcriber:
    import scripts.confusion_counts  # noqa: F401  (loads API keys from .env)
    from app.services.asr import get_candidates
    from app.services.audio import convert_to_wav

    async def transcribe(path: Path) -> list[str]:
        wav = await convert_to_wav(path, workdir / f"{path.stem}.wav")
        return [{"text": c.text, "readings": c.readings} for c in await get_candidates(wav, lang, None)]

    return transcribe


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="L4: right sentence in the list, Whisper vs. Whisper + phrase bank.")
    ap.add_argument("--labels", type=Path, default=DEFAULT_LABELS)
    ap.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE)
    ap.add_argument("--clips-dir", type=Path, default=DEFAULT_CLIPS)
    ap.add_argument("--phrases", type=Path, help="JSON list of extra phrase-bank sentences")
    ap.add_argument("--prior", type=Path, default=confusion.DEFAULT_PRIOR_PATH)
    ap.add_argument("--lang", default="en")
    ap.add_argument("--run", action="store_true", help="fill missing Whisper outputs (API calls)")
    args = ap.parse_args(argv)

    clips = setup_clips(json.loads(args.labels.read_text(encoding="utf-8")))
    if args.run:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            calls = asyncio.run(fill_cache(clips, args.cache_dir, args.clips_dir, whisper_transcriber(args.lang, Path(tmp))))
        print(f"Whisper calls made: {calls}")
    extra = json.loads(args.phrases.read_text(encoding="utf-8")) if args.phrases else []
    user = confusion.ConfusionModel({}, confusion.load_prior(args.prior, mode="torgo"))
    r = evaluate(clips, args.cache_dir, user, args.lang, extra)

    print(f"Setup clips: {r['clips']} (no cached Whisper output: {r['missing']})")
    print(f"Right sentence in the list, Whisper only:          {r['whisper']} of {r['clips']}")
    print(f"Right sentence in the list, Whisper + phrase bank: {r['with_bank']} of {r['clips']}")
    print(f"(Clips whose text the user also said in another setup clip: {r['seen_before']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
