"""L5 (Nergis): pick the four weights from {0, 0.5, 1, 2} on setup clips only; compare with current Echo.

Setup clips only (split "setup" in eval/labels.json); held-out clips are never read.
For each setup clip, as if Echo had been set up from the *other* setup clips:
  - error counts (L3) = the prior + counts from the other setup clips' Whisper guesses,
  - phrase bank (L4)  = the other setup clips' texts (+ --phrases), each said once,
  - guesses           = cached Whisper guesses + sound matches (if cached) + phrase-bank guesses,
then the four clues are computed once and every weight combination is tried.

Prints a small table: Whisper's first guess, current Echo (when its choice is cached), the
reranker with weights tuned on all setup clips (optimistic: the same clips pick and judge the
weights) and with leave-one-out weights (each clip judged by weights picked without it). The
reranker counts as better only by W1's fixed rule (3 or more clips ahead, leave-one-out);
otherwise RERANKER stays off.

Usage (from the repo root):
    python eval/tune_reranker.py [--labels eval/labels.json] [--cache-dir eval/cache/setup]
                                 [--phrases phrases.json] [--lang en] [--run --clips-dir eval/clips]

Cache, eval/cache/setup/<clip stem>.json (filled by --run, or by eval/phrase_bank_recall.py --run):
    {"candidates": [{"text": ..., "readings": [...]}, ...],
     "sound_matches": [{"text": ..., "score": 0.8}, ...],     optional
     "echo": "sentence current Echo chose"}                    optional
Writes the chosen weights to data/reranker_weights.json (read by rerank.load_weights).
"""
from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
REPO_DIR = EVAL_DIR.parent
sys.path.insert(0, str(REPO_DIR / "backend"))
sys.path.insert(0, str(EVAL_DIR))

import phrase_bank_recall as pbr  # noqa: E402

from app.services import confusion  # noqa: E402
from app.services.rerank import (  # noqa: E402
    DEFAULT_WEIGHTS_PATH,
    FEATURES,
    TOP_K,
    WEIGHT_GRID,
    build_guesses,
    features_for,
    order,
)
from app.text import normalize  # noqa: E402

W1_GAP = 3  # W1: on must beat off by 3 or more clips


@dataclass
class ClipData:
    clip: str
    truth: str  # normalised
    keys: list[str]  # normalised guess texts, in guess order
    feats: list[dict[str, float]]
    whisper_first: str | None
    echo: str | None


def read_record(cache_dir: Path, clip: str) -> dict | None:
    path = pbr.cache_path(cache_dir, clip)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _whisper_texts(record: dict) -> list[str]:
    return [c["text"] if isinstance(c, dict) else c for c in record.get("candidates", [])]


def _nested(counts: Counter) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for (p, q), c in counts.items():
        if c > 0:
            out.setdefault(p, {})[q] = c
    return out


def prepare(clips: list[tuple[str, str]], cache_dir: Path, prior, lang: str, extra_phrases=()) -> tuple[list[ClipData], int]:
    """The four clues for every guess of every setup clip (leave-one-out memory). Returns (data, missing)."""
    records = {clip: read_record(cache_dir, clip) for clip, _ in clips}
    pairs = {
        clip: confusion.pairs_for_guesses(truth, _whisper_texts(records[clip]), lang)
        for clip, truth in clips
        if records[clip] is not None
    }
    total = sum(pairs.values(), Counter())
    data = []
    for i, (clip, truth) in enumerate(clips):
        record = records[clip]
        if record is None:
            continue
        user = confusion.ConfusionModel(_nested(total - pairs[clip]), prior)
        bank: dict[str, float] = {}
        for j, (_, text) in enumerate(clips):
            if j != i:
                bank[text] = bank.get(text, 0.0) + 1.0
        for text in extra_phrases:
            bank.setdefault(text, 0.0)
        guesses = build_guesses(record.get("candidates", []), bank, user, lang, record.get("sound_matches", []))
        whisper = _whisper_texts(record)
        data.append(ClipData(
            clip=clip,
            truth=normalize(truth),
            keys=[g.key for g in guesses],
            feats=features_for(guesses, user, bank, lang),
            whisper_first=normalize(whisper[0]) if whisper else None,
            echo=normalize(record["echo"]) if record.get("echo") else None,
        ))
    return data, len(clips) - len(data)


def rank_of_truth(d: ClipData, weights) -> int | None:
    """1-based rank of the right sentence under these weights, or None if it is not a guess."""
    for rank, i in enumerate(order(d.feats, weights), start=1):
        if d.keys[i] == d.truth:
            return rank
    return None


def evaluate(data: list[ClipData], weights) -> dict:
    ranks = [rank_of_truth(d, weights) for d in data]
    return {
        "top1": sum(r == 1 for r in ranks),
        "top5": sum(r is not None and r <= TOP_K for r in ranks),
        "mrr": sum(1.0 / r for r in ranks if r) / len(ranks) if ranks else 0.0,
    }


def weight_grid() -> list[tuple[float, ...]]:
    """Every combination from {0, 0.5, 1, 2}, all-zero left out, smallest total first."""
    combos = [w for w in itertools.product(WEIGHT_GRID, repeat=len(FEATURES)) if any(w)]
    return sorted(combos, key=lambda w: (sum(w), w))


def choose(data: list[ClipData]) -> tuple[float, ...]:
    """Most clips with the right sentence first; ties: higher mean reciprocal rank, then smaller weights."""
    best, best_key = None, None
    for w in weight_grid():
        r = evaluate(data, w)
        key = (r["top1"], round(r["mrr"], 9))
        if best_key is None or key > best_key:
            best, best_key = w, key
    return best


def leave_one_out(data: list[ClipData]) -> int:
    """Clips whose right sentence comes first under weights chosen without that clip."""
    correct = 0
    for i, d in enumerate(data):
        w = choose(data[:i] + data[i + 1:]) if len(data) > 1 else choose(data)
        correct += rank_of_truth(d, w) == 1
    return correct


def report(data: list[ClipData], missing: int) -> dict:
    n = len(data)
    weights = choose(data) if data else tuple(1.0 for _ in FEATURES)
    tuned = evaluate(data, weights)
    echo_known = n > 0 and all(d.echo is not None for d in data)
    result = {
        "clips": n,
        "missing": missing,
        "weights": dict(zip(FEATURES, weights)),
        "whisper_first": sum(d.whisper_first == d.truth for d in data),
        "echo": sum(d.echo == d.truth for d in data) if echo_known else None,
        "reranker_tuned": tuned["top1"],
        "reranker_loo": leave_one_out(data) if data else 0,
        "top5": tuned["top5"],
        "anywhere": sum(d.truth in d.keys for d in data),
    }
    baseline_name = "current Echo" if echo_known else "Whisper's first guess"
    baseline = result["echo"] if echo_known else result["whisper_first"]
    gap = result["reranker_loo"] - baseline
    result.update(baseline=baseline_name, gap=gap, better=gap >= W1_GAP)
    return result


def print_table(r: dict) -> None:
    n = r["clips"]
    echo = f"{r['echo']} of {n}" if r["echo"] is not None else "not cached"
    rows = [
        ("Whisper's first guess", f"{r['whisper_first']} of {n}"),
        ("Current Echo", echo),
        ("Reranker, weights tuned on all setup clips (optimistic)", f"{r['reranker_tuned']} of {n}"),
        ("Reranker, leave-one-out weights", f"{r['reranker_loo']} of {n}"),
        ("Right sentence in the reranker's top 5", f"{r['top5']} of {n}"),
        ("Right sentence anywhere in the guesses", f"{r['anywhere']} of {n}"),
    ]
    print(f"Setup clips: {n} (no cached Whisper output: {r['missing']})")
    print(f"| {'System':<56} | Right sentence first |")
    print(f"|{'-' * 58}|{'-' * 22}|")
    for name, value in rows:
        print(f"| {name:<56} | {value:<20} |")
    print("Weights: " + ", ".join(f"{k}={v:g}" for k, v in r["weights"].items()))
    if r["better"]:
        print(f"Reranker is ahead of {r['baseline']} by {r['gap']} clips: may go on (W1 decides).")
    else:
        print(f"Reranker is not 3+ clips ahead of {r['baseline']} (gap {r['gap']}): RERANKER stays off.")


def save_weights(r: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"weights": r["weights"], "created_at": datetime.now(UTC).isoformat(timespec="seconds"), "setup_results": r}
    path.write_text(json.dumps(doc, indent=1), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="L5: tune reranker weights on setup clips and compare with current Echo.")
    ap.add_argument("--labels", type=Path, default=pbr.DEFAULT_LABELS)
    ap.add_argument("--cache-dir", type=Path, default=pbr.DEFAULT_CACHE)
    ap.add_argument("--clips-dir", type=Path, default=pbr.DEFAULT_CLIPS)
    ap.add_argument("--phrases", type=Path, help="JSON list of extra phrase-bank sentences")
    ap.add_argument("--prior", type=Path, default=confusion.DEFAULT_PRIOR_PATH)
    ap.add_argument("--lang", default="en")
    ap.add_argument("--out", type=Path, default=DEFAULT_WEIGHTS_PATH)
    ap.add_argument("--no-save", action="store_true")
    ap.add_argument("--run", action="store_true", help="fill missing Whisper outputs (API calls)")
    args = ap.parse_args(argv)

    clips = pbr.setup_clips(json.loads(args.labels.read_text(encoding="utf-8")))
    if args.run:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            calls = asyncio.run(pbr.fill_cache(clips, args.cache_dir, args.clips_dir, pbr.whisper_transcriber(args.lang, Path(tmp))))
        print(f"Whisper calls made: {calls}")
    extra = json.loads(args.phrases.read_text(encoding="utf-8")) if args.phrases else []
    prior = confusion.load_prior(args.prior, mode="torgo")
    data, missing = prepare(clips, args.cache_dir, prior, args.lang, extra)
    r = report(data, missing)
    print_table(r)
    if not args.no_save and data:
        save_weights(r, args.out)
        print(f"Weights saved to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
