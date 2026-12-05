"""Shared metrics: meaning kept, repeat-error rate, rank of the right sentence, WER.

Words are compared after app.text.normalize (case, punctuation and spacing ignored), aligned with
the same Levenshtein alignment as the phoneme code (phonetics.align, on word lists).
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Iterable, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.services.phonetics import GAP, align  # noqa: E402
from app.text import normalize  # noqa: E402

W1_GAP = 3  # W1: a flag goes on only when ON beats OFF by 3 or more clips


def tokens(text: str | None) -> list[str]:
    return normalize(text or "").split()


def wrong_positions(truth: str, output: str) -> set[int]:
    """Indices of the true sentence's words that the output got wrong (swapped or missing)."""
    ref, hyp = tokens(truth), tokens(output)
    wrong, i = set(), 0
    for r, h in align(ref, hyp):
        if r == GAP:
            continue  # an extra word in the output: no true word to blame
        if r != h:
            wrong.add(i)
        i += 1
    return wrong


def wer(ref: str, hyp: str) -> float:
    """Word error rate (S + D + I) / N; 0 for two empty sentences, 1 per word when ref is empty."""
    r, h = tokens(ref), tokens(hyp)
    if not r:
        return float(len(h) > 0)
    errors = sum(1 for a, b in align(r, h) if a != b)
    return errors / len(r)


def key_info_kept(output: str, key: str | Sequence[str] | None) -> bool | None:
    """Meaning kept for one attempt: every key word appears in the output (None if no key info)."""
    if not key:
        return None
    wanted = tokens(key) if isinstance(key, str) else [t for k in key for t in tokens(k)]
    have = set(tokens(output))
    return all(w in have for w in wanted)


def meaning_kept(kept: Iterable[bool | None], attempts: int) -> float | None:
    """Sentences with the key information right / ALL attempts (cancelled and unfinished count)."""
    right = sum(1 for k in kept if k)
    return right / attempts if attempts else None


def rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def rank_summary(ranks: Sequence[int | None], k: int = 5) -> dict:
    """Where the right sentence ranks: first, in the top k, missing, mean rank when found, MRR."""
    found = [r for r in ranks if r is not None]
    return {
        "clips": len(ranks),
        "first": sum(r == 1 for r in found),
        f"top{k}": sum(r <= k for r in found),
        "missing": len(ranks) - len(found),
        "mean_rank": round(sum(found) / len(found), 3) if found else None,
        "mrr": round(sum(1 / r for r in found) / len(ranks), 4) if ranks else None,
    }


def w1_verdict(on: int, off: int) -> str:
    """W1's fixed rule on a gap in clips."""
    gap = on - off
    if abs(gap) < W1_GAP:
        return f"too close to call (gap {gap:+d}): flag stays off"
    if gap > 0:
        return f"ON higher by {gap} clips: flag on (only what we observed on this small set)"
    return f"OFF higher by {-gap} clips: flag off (report as a finding)"
