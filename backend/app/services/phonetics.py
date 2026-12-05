"""L1 Words to sounds (Nergis): to_phonemes(text, lang) and align(ref, hyp).

to_phonemes turns text into a flat list of phonemes:
  - English: g2p_en (ARPAbet), stress digits removed (AA1 -> AA) so that
    confusion counts are not split by stress.
  - Turkish: a small letter-to-sound table (Turkish spelling is close to phonemic).

align lines up two phoneme sequences with Levenshtein alignment and returns one
pair per aligned position: matches ("T", "T"), substitutions ("T", "D"),
deletions ("N", "-") and insertions ("-", "N"). Matches are kept so that
P(q | p) rows can be normalised later (L2, L3).
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Sequence, Union

GAP = "-"

# Turkish letter-to-sound table (IPA-style symbols).
_TR_TABLE = {
    "a": ["a"], "â": ["a"], "b": ["b"], "c": ["dʒ"], "ç": ["tʃ"], "d": ["d"],
    "e": ["e"], "f": ["f"], "g": ["g"], "ğ": ["ː"], "h": ["h"], "ı": ["ɯ"],
    "i": ["i"], "î": ["i"], "j": ["ʒ"], "k": ["k"], "l": ["l"], "m": ["m"],
    "n": ["n"], "o": ["o"], "ö": ["ø"], "p": ["p"], "r": ["ɾ"], "s": ["s"],
    "ş": ["ʃ"], "t": ["t"], "u": ["u"], "û": ["u"], "ü": ["y"], "v": ["v"],
    "y": ["j"], "z": ["z"],
    # Letters found only in loanwords / foreign names.
    "q": ["k"], "w": ["v"], "x": ["k", "s"],
}

# The 39 ARPAbet phonemes g2p_en produces (stress removed).
ARPABET = (
    "AA", "AE", "AH", "AO", "AW", "AY", "B", "CH", "D", "DH", "EH", "ER", "EY",
    "F", "G", "HH", "IH", "IY", "JH", "K", "L", "M", "N", "NG", "OW", "OY", "P",
    "R", "S", "SH", "T", "TH", "UH", "UW", "V", "W", "Y", "Z", "ZH",
)
# Every symbol the Turkish table can produce.
TURKISH_PHONEMES = tuple(sorted({p for phones in _TR_TABLE.values() for p in phones}))

_STRESS = re.compile(r"\d")


@lru_cache(maxsize=1)
def _g2p():
    """Load g2p_en once (it loads a model and NLTK data)."""
    import nltk

    # g2p_en uses nltk.pos_tag; newer NLTK versions need the *_eng tagger.
    for path, name in (
        ("taggers/averaged_perceptron_tagger_eng", "averaged_perceptron_tagger_eng"),
        ("corpora/cmudict", "cmudict"),
    ):
        try:
            nltk.data.find(path)
        except LookupError:
            nltk.download(name, quiet=True)

    from g2p_en import G2p

    return G2p()


def _turkish_lower(text: str) -> str:
    # Python's lower() maps "I" -> "i" and "İ" -> "i̇"; Turkish needs I -> ı, İ -> i.
    return text.replace("I", "ı").replace("İ", "i").lower()


def _to_phonemes_en(text: str) -> list[str]:
    out = []
    for token in _g2p()(text):
        token = _STRESS.sub("", token.strip())
        if token and token.isalpha():  # drops word spaces and punctuation
            out.append(token)
    return out


def _to_phonemes_tr(text: str) -> list[str]:
    out: list[str] = []
    for ch in _turkish_lower(text):
        out.extend(_TR_TABLE.get(ch, []))  # spaces, digits, punctuation are skipped
    return out


def to_phonemes(text: str, lang: str = "en") -> list[str]:
    """Convert text to a flat list of phonemes. lang is "en" or "tr" (region suffix allowed)."""
    code = (lang or "").lower().replace("_", "-").split("-")[0]
    if not text or not text.strip():
        return []
    if code == "en":
        return _to_phonemes_en(text)
    if code == "tr":
        return _to_phonemes_tr(text)
    raise ValueError(f"Unsupported language: {lang!r} (expected 'en' or 'tr')")


Phonemes = Union[Sequence[str], str]


def _as_list(seq: Phonemes) -> list[str]:
    return seq.split() if isinstance(seq, str) else list(seq)


def align(ref: Phonemes, hyp: Phonemes) -> list[tuple[str, str]]:
    """Levenshtein-align two phoneme sequences.

    Returns (ref_phoneme, hyp_phoneme) pairs, with GAP ("-") marking a deletion
    (p, "-") or an insertion ("-", q). A string input is split on whitespace.
    Ties prefer match/substitution, then deletion, then insertion.
    """
    r, h = _as_list(ref), _as_list(hyp)
    n, m = len(r), len(h)

    d = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        d[i][0] = i
    for j in range(1, m + 1):
        d[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            sub = d[i - 1][j - 1] + (r[i - 1] != h[j - 1])
            d[i][j] = min(sub, d[i - 1][j] + 1, d[i][j - 1] + 1)

    pairs: list[tuple[str, str]] = []
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and d[i][j] == d[i - 1][j - 1] + (r[i - 1] != h[j - 1]):
            pairs.append((r[i - 1], h[j - 1]))
            i, j = i - 1, j - 1
        elif i > 0 and d[i][j] == d[i - 1][j] + 1:
            pairs.append((r[i - 1], GAP))
            i -= 1
        else:
            pairs.append((GAP, h[j - 1]))
            j -= 1
    pairs.reverse()
    return pairs
