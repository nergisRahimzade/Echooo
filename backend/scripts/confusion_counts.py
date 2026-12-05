"""L3: seed a user's error counts from their setup clips, and print their top errors.

Run from the backend folder:
    python -m scripts.confusion_counts seed --user-id USER [--labels ../eval/labels.json]
                                            [--clips-dir ../eval/clips] [--lang en] [--reset]
    python -m scripts.confusion_counts top --user-id USER [-n 10]

Seeding uses only clips whose split is "setup" in eval/labels.json (held-out clips are never
touched). Each setup clip goes through Echo's own Whisper settings (personal prompt, 2-3
guesses), every guess is aligned with the clip's true text, and the pairs are added to
confusion_counts. A user who already has counts is refused unless --reset is given, so a
second run cannot double them.

labels.json: a list of {"clip": "file.webm", "text": "true text", "split": "setup" | "heldout", ...}
or an object {"file.webm": {"text": ..., "split": ...}}.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Awaitable, Callable

from app.config import REPO_DIR, read_env_values



def load_keys_into_env() -> None:
    """Copy API keys and the Mongo settings from .env into the environment. Called from main()
    only: importing this module (e.g. from tests) must not put real keys into the environment."""
    for key, value in read_env_values().items():
        if value and (key.endswith("_API_KEY") or key.startswith("MONGODB")):
            os.environ.setdefault(key, value)


from app.services import confusion  # noqa: E402

DEFAULT_LABELS = REPO_DIR / "eval" / "labels.json"
DEFAULT_CLIPS = REPO_DIR / "eval" / "clips"

Transcriber = Callable[[Path], Awaitable[list[str]]]


def setup_clips(labels: list | dict) -> list[tuple[str, str]]:
    """(clip, true text) for every setup clip in labels.json."""
    entries = labels if isinstance(labels, list) else [{"clip": k, **v} for k, v in labels.items()]
    out = []
    for e in entries:
        if str(e.get("split", "")).strip().lower() != "setup":
            continue
        clip = e.get("clip") or e.get("file")
        text = e.get("text") or e.get("true_text")
        if clip and text:
            out.append((clip, text))
    return out


async def seed(
    db, user_id: str, labels: list | dict, clips_dir: Path, lang: str, transcribe: Transcriber, reset: bool = False
) -> tuple[Counter, int]:
    """Seed the user's counts from their setup clips. Returns (pairs added, clips used)."""
    if await confusion.has_counts(db, user_id):
        if not reset:
            raise RuntimeError(f"User {user_id} already has error counts; pass --reset to replace them.")
        await confusion.clear_counts(db, user_id)
    examples = []
    for clip, text in setup_clips(labels):
        guesses = await transcribe(clips_dir / clip)
        examples.append((text, guesses))
    added = await confusion.seed_from_setup_clips(db, user_id, examples, lang)
    return added, len(examples)


def whisper_transcriber(db, user_id: str, lang: str, workdir: Path) -> Transcriber:
    """Echo's live Whisper settings: personal prompt, 2-3 guesses, hallucination filter."""
    from app.services.asr import build_prompt, get_candidates
    from app.services.audio import convert_to_wav

    async def transcribe(path: Path) -> list[str]:
        wav = await convert_to_wav(path, workdir / f"{path.stem}.wav")  # never written next to the clip
        prompt = await build_prompt(db, user_id, language=lang)
        return [c.text for c in await get_candidates(wav, lang, prompt or None)]

    return transcribe


def print_top(counts, n: int) -> None:
    errors = confusion.top_errors(counts, n)
    if not errors:
        print("No errors counted yet.")
    for p, q, c in errors:
        print(f"  {confusion.describe(p, q):<20} {c:g}")


async def main(argv: list[str] | None = None) -> int:
    load_keys_into_env()
    ap = argparse.ArgumentParser(description="Seed and show personal error counts (L3).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("seed")
    s.add_argument("--user-id", required=True)
    s.add_argument("--labels", type=Path, default=DEFAULT_LABELS)
    s.add_argument("--clips-dir", type=Path, default=DEFAULT_CLIPS)
    s.add_argument("--lang", default="en")
    s.add_argument("--reset", action="store_true")
    s.add_argument("-n", type=int, default=10)
    t = sub.add_parser("top")
    t.add_argument("--user-id", required=True)
    t.add_argument("-n", type=int, default=10)
    args = ap.parse_args(argv)

    from app import db

    values = read_env_values()
    await db.connect(values.get("MONGODB_URI"), (values.get("MONGODB_DB") or "echo").strip())
    database = db.get_db()
    try:
        if args.cmd == "seed":
            labels = json.loads(args.labels.read_text(encoding="utf-8"))
            with tempfile.TemporaryDirectory() as tmp:
                transcribe = whisper_transcriber(database, args.user_id, args.lang, Path(tmp))
                added, used = await seed(
                    database, args.user_id, labels, args.clips_dir, args.lang, transcribe, reset=args.reset
                )
            print(f"Seeded {args.user_id} from {used} setup clips ({sum(added.values()):g} aligned sounds).")
        print(f"Top errors for {args.user_id}:")
        print_top(await confusion.get_counts(database, args.user_id), args.n)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        await db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
