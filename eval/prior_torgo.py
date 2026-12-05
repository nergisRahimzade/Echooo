"""L2 TORGO starting counts (Nergis): align cached outputs with prompts, write data/prior_torgo.json.

Counts which sounds Whisper usually gets wrong for TORGO's dysarthric speakers, so a new user's
error model (L3) does not start from zero.

For every cached Whisper output of the 5 prior speakers:
  1. turn the prompt text and the Whisper text into phonemes (L1 to_phonemes, English),
  2. align them (L1 align): ref = what was meant (prompt), hyp = what Whisper heard,
  3. count every pair (p -> q), matches included, so P(q | p) rows can be normalised.
Then pool the counts over all speakers, add 1 to every pair, and turn each row into
probabilities. Fallback (TORGO terms don't allow it, or no cache yet): equal starting counts.

Usage (from the repo root):
    python eval/prior_torgo.py                       # reads eval/cache/torgo, writes data/prior_torgo.json
    python eval/prior_torgo.py --uniform             # fallback: equal starting counts

Cache format (written by P5, eval/cache_torgo.py), one file per clip at
eval/cache/torgo/<speaker>/<clip>.json:
    {"speaker": "F01", "clip": "...", "prompt": "the prompt text",
     "candidates": [{"text": "what Whisper heard", ...}, ...]}
"candidates" may also be plain strings, or a single top-level "text" may be given instead.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Iterator

REPO_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_DIR / "backend"))

from app.services.phonetics import ARPABET, GAP, align, to_phonemes  # noqa: E402

DEFAULT_CACHE_DIR = REPO_DIR / "eval" / "cache" / "torgo"
DEFAULT_OUT = REPO_DIR / "data" / "prior_torgo.json"

# TORGO's 8 dysarthric speakers, split by severity (as commonly reported for TORGO; recheck
# against the dataset documentation). The prior covers every severity band; the 3 backup-test
# speakers (L8) are never used to build the prior.
PRIOR_SPEAKERS = ("F01", "M01", "M04", "F03", "F04")  # severe, severe, severe, moderate, mild
TEST_SPEAKERS = ("M02", "M05", "M03")  # severe, moderate-to-severe, mild

# Prompts that are not words to read: bracketed instructions ("[say Ah-P-Eee repeatedly]"),
# picture-description prompts given as image paths, or text without letters.
_NON_VERBAL = re.compile(r"[\[\]/\\]|\.(jpg|jpeg|png|bmp|gif)\b", re.IGNORECASE)


def is_verbal(prompt: str) -> bool:
    """True when the prompt is text a speaker reads aloud (skip TORGO's non-verbal tasks)."""
    return bool(prompt) and not _NON_VERBAL.search(prompt) and any(c.isalpha() for c in prompt)


def _texts(record: dict) -> list[str]:
    cands = record.get("candidates")
    if cands is None:
        text = record.get("text")
        return [text] if isinstance(text, str) else []
    out = []
    for c in cands:
        text = c.get("text") if isinstance(c, dict) else c
        if isinstance(text, str):
            out.append(text)
    return out


def iter_cache(cache_dir: Path, speakers: Iterable[str]) -> Iterator[tuple[str, str, str, list[str]]]:
    """Yield (speaker, clip, prompt, whisper_texts) for every usable cached clip."""
    for speaker in speakers:
        folder = cache_dir / speaker
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            record = json.loads(path.read_text(encoding="utf-8"))
            prompt = record.get("prompt") or ""
            texts = _texts(record)
            if is_verbal(prompt) and texts:
                yield speaker, path.stem, prompt, texts


@lru_cache(maxsize=None)
def _phonemes(text: str) -> tuple[str, ...]:
    return tuple(to_phonemes(text, "en"))


def count_pairs(examples: Iterable[tuple[str, list[str]]]) -> tuple[Counter, int]:
    """Count aligned (p, q) pairs over (prompt, whisper_texts) examples.

    Returns the pooled counts and the number of alignments made.
    """
    counts: Counter = Counter()
    n = 0
    for prompt, texts in examples:
        ref = _phonemes(prompt)
        if not ref:
            continue
        for text in texts:
            counts.update(align(ref, _phonemes(text)))
            n += 1
    return counts, n


def symbols_for(counts: Counter, base: Iterable[str] = ARPABET) -> list[str]:
    """The phoneme inventory: the base set plus anything seen in the counts (GAP excluded)."""
    seen = {s for pair in counts for s in pair}
    return sorted((set(base) | seen) - {GAP})


def build_prior(counts: Counter, symbols: Iterable[str]) -> dict[str, dict[str, float]]:
    """Add 1 to every pair and normalise each row into P(q | p).

    Rows: every phoneme plus GAP (insertions). Columns: every phoneme plus GAP (deletions);
    the meaningless GAP -> GAP cell is left out. With no counts every row is uniform
    (the "equal starting counts" fallback).
    """
    syms = list(symbols)
    prob: dict[str, dict[str, float]] = {}
    for p in syms + [GAP]:
        cols = syms if p == GAP else syms + [GAP]
        row = {q: counts.get((p, q), 0) + 1 for q in cols}
        total = sum(row.values())
        prob[p] = {q: c / total for q, c in row.items()}
    return prob


def make_prior_doc(counts: Counter, speakers: list[str], clips: int, alignments: int, source: str) -> dict:
    syms = symbols_for(counts)
    raw: dict[str, dict[str, int]] = {}
    for (p, q), c in sorted(counts.items()):
        raw.setdefault(p, {})[q] = c
    return {
        "source": source,  # "torgo" or "uniform"
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "speakers": speakers,
        "clips": clips,
        "alignments": alignments,
        "gap": GAP,
        "symbols": syms,
        "counts": raw,
        "prob": build_prior(counts, syms),
    }


def run(cache_dir: Path, out: Path, speakers: list[str], uniform: bool = False) -> dict:
    leaked = sorted(set(speakers) & set(TEST_SPEAKERS))
    if leaked:
        raise ValueError(f"Backup-test speakers must not build the prior: {leaked}")

    counts: Counter = Counter()
    clips = alignments = 0
    if not uniform:
        examples = []
        for _speaker, _clip, prompt, texts in iter_cache(cache_dir, speakers):
            examples.append((prompt, texts))
        clips = len(examples)
        counts, alignments = count_pairs(examples)

    source = "torgo" if alignments else "uniform"
    if source == "uniform" and not uniform:
        print(f"No usable cached clips in {cache_dir}; writing equal starting counts.", file=sys.stderr)
    doc = make_prior_doc(counts, speakers if source == "torgo" else [], clips, alignments, source)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return doc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--speakers", nargs="+", default=list(PRIOR_SPEAKERS))
    ap.add_argument("--uniform", action="store_true", help="fallback: equal starting counts")
    args = ap.parse_args(argv)

    doc = run(args.cache_dir, args.out, args.speakers, uniform=args.uniform)
    errors = sorted(
        ((c, p, q) for p, row in doc["counts"].items() for q, c in row.items() if p != q),
        reverse=True,
    )[:10]
    print(f"Wrote {args.out} ({doc['source']}): {doc['clips']} clips, {doc['alignments']} alignments.")
    for c, p, q in errors:
        print(f"  {p} -> {q}: {c}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
