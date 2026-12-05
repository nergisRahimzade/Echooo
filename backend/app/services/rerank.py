"""L4-L5 Phrase-bank guesses and reranker (Nergis): weighted_distance(h, b, user), rerank(candidates, user) -> top 5.

L4 (this file so far): when a Whisper guess sounds like something the user said before, add
that sentence as a guess.

  weighted_distance(h, b, user)  noisy-channel distance between a Whisper guess h and a
                                 sentence b: the cheapest way to turn b's phonemes into h's,
                                 where each step costs cost(p, q) = -log P_u(q | p) from the
                                 user's error model (L3). Matches cost -log P_u(p | p), so the
                                 result is -log P_ch(h | b) along the best alignment and can be
                                 used directly as the channel score in L5.
  closest_phrases(...)           the k phrase-bank sentences nearest to one Whisper guess.
  build_guesses(...)             Whisper guesses + sound-match guesses + the 3 closest
                                 phrase-bank sentences per Whisper guess, duplicates removed,
                                 each remembering where it came from.
  gather_guesses(db, ...)        the same, with the phrase bank and error model read from MongoDB.

The phrase bank is what v1 already learns: the user's approved sentences (weighted by how
often they were approved) and their enrollment phrases.
"""
from __future__ import annotations

import heapq
import math
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Iterable, Mapping, Protocol, Sequence

from app.services.phonetics import GAP, to_phonemes
from app.text import normalize

K_PHRASES = 3  # phrase-bank sentences added per Whisper guess

_TURKISH_LETTERS = re.compile(r"[çğıöşüâîûÇĞİÖŞÜ]")


class ErrorModel(Protocol):
    def cost(self, p: str, q: str) -> float: ...


# --- Phonemes ------------------------------------------------------------------

def text_language(text: str, lang: str | None) -> str:
    """The language to read a text in: the user's language, or a guess for mixed users."""
    if lang in ("en", "tr"):
        return lang
    return "tr" if _TURKISH_LETTERS.search(text) else "en"


@lru_cache(maxsize=4096)
def _phonemes(text: str, lang: str) -> tuple[str, ...]:
    return tuple(to_phonemes(text, lang))


def phonemes_of(text: str | Sequence[str], lang: str | None = "en") -> tuple[str, ...]:
    """Phonemes of a text (cached, since phrase-bank sentences repeat), or a phoneme list as-is."""
    if isinstance(text, str):
        return _phonemes(text, text_language(text, lang))
    return tuple(text)


# --- L4: weighted distance ---------------------------------------------------------

def weighted_distance(
    h: str | Sequence[str],
    b: str | Sequence[str],
    user: ErrorModel,
    lang: str | None = "en",
    limit: float = math.inf,
) -> float:
    """-log P_ch(h | b): the cheapest alignment turning sentence b into Whisper guess h.

    b's phonemes are what the user meant (p), h's are what Whisper heard (q):
    substitution/match cost(p, q), deletion cost(p, "-"), insertion cost("-", q).
    Stops early and returns inf once every path costs more than `limit` (costs are never
    negative, so a row's minimum only grows).
    """
    hs, bs = phonemes_of(h, lang), phonemes_of(b, lang)
    cost = user.cost
    prev = [0.0] * (len(hs) + 1)
    for j in range(1, len(hs) + 1):
        prev[j] = prev[j - 1] + cost(GAP, hs[j - 1])
    for p in bs:
        cur = [prev[0] + cost(p, GAP)] + [0.0] * len(hs)
        drop = cost(p, GAP)
        for j, q in enumerate(hs, start=1):
            cur[j] = min(
                prev[j - 1] + cost(p, q),  # p heard as q (or matched)
                prev[j] + drop,  # p dropped
                cur[j - 1] + cost(GAP, q),  # q added
            )
        if min(cur) > limit:
            return math.inf
        prev = cur
    return prev[-1] if prev[-1] <= limit else math.inf


def closest_phrases(
    h: str, bank: Iterable[str], user: ErrorModel, lang: str | None = "en", k: int = K_PHRASES
) -> list[tuple[str, float]]:
    """The k phrase-bank sentences nearest to Whisper guess h, nearest first."""
    best: list[tuple[float, int, str]] = []  # max-heap by distance (negated), i keeps it stable
    for i, b in enumerate(bank):
        limit = -best[0][0] if len(best) == k else math.inf
        d = weighted_distance(h, b, user, lang, limit=limit)
        if math.isinf(d):
            continue
        item = (-d, -i, b)
        if len(best) < k:
            heapq.heappush(best, item)
        elif d < -best[0][0]:
            heapq.heapreplace(best, item)
    return [(b, -nd) for nd, _, b in sorted(best, key=lambda t: (-t[0], -t[1]))]


# --- L4: guesses with where they came from ------------------------------------------------

@dataclass
class Guess:
    text: str
    sources: list[str] = field(default_factory=list)  # "whisper", "sound_match", "phrase_bank"
    readings: list[str] = field(default_factory=list)  # Whisper readings that produced it
    distance: float | None = None  # phrase bank: weighted distance to the nearest Whisper guess
    near: str | None = None  # phrase bank: the Whisper guess it sounds like

    @property
    def key(self) -> str:
        return normalize(self.text)

    def add_source(self, source: str) -> None:
        if source not in self.sources:
            self.sources.append(source)


def _text_and_readings(w) -> tuple[str, list[str]]:
    if isinstance(w, str):
        return w, ["whisper"]
    readings = list(getattr(w, "readings", None) or []) or [getattr(w, "reading", "whisper")]
    return w.text, readings


def build_guesses(
    whisper: Sequence,
    bank: Iterable[str],
    user: ErrorModel,
    lang: str | None = "en",
    sound_matches: Iterable[str] = (),
    k: int = K_PHRASES,
) -> list[Guess]:
    """All guesses for one recording, duplicates removed, each with where it came from.

    whisper: Whisper guesses (strings or asr.Transcript). Order kept: Whisper first, then
    sound match, then phrase-bank sentences by distance.
    """
    guesses: dict[str, Guess] = {}

    def get(text: str) -> Guess | None:
        key = normalize(text)
        if not key:
            return None
        if key not in guesses:
            guesses[key] = Guess(text=text.strip())
        return guesses[key]

    whisper_texts = []
    for w in whisper:
        text, readings = _text_and_readings(w)
        g = get(text)
        if g is None:
            continue
        g.add_source("whisper")
        g.readings.extend(readings)
        whisper_texts.append(g.text)

    for text in sound_matches:
        g = get(text)
        if g is not None:
            g.add_source("sound_match")

    bank = list(dict.fromkeys(b for b in bank if normalize(b)))
    found: list[tuple[float, str, str]] = []
    for h in dict.fromkeys(whisper_texts):
        for b, d in closest_phrases(h, bank, user, lang, k):
            found.append((d, b, h))
    for d, b, h in sorted(found, key=lambda t: t[0]):
        g = get(b)
        g.add_source("phrase_bank")
        if g.distance is None or d < g.distance:
            g.distance, g.near = d, h
    return list(guesses.values())


def contains(guesses: Iterable[Guess | str], truth: str) -> bool:
    """Is the right sentence anywhere in the list (normalised text)?"""
    key = normalize(truth)
    return any(normalize(g if isinstance(g, str) else g.text) == key for g in guesses)


# --- MongoDB ------------------------------------------------------------------

async def load_phrase_bank(db, user_id: str, language: str | None = None) -> dict[str, float]:
    """The user's phrase bank: approved sentence -> usage weight, then enrollment phrases (weight 0)."""
    from app.services.asr import _approved_counts, _enrolled_phrases

    bank = dict(await _approved_counts(db, user_id))
    for text in await _enrolled_phrases(db, user_id, language):
        bank.setdefault(text, 0.0)
    return bank


async def gather_guesses(
    db,
    user_id: str,
    whisper: Sequence,
    lang: str | None = "en",
    sound_matches: Iterable[str] = (),
    user: ErrorModel | None = None,
    bank: Mapping[str, float] | None = None,
    k: int = K_PHRASES,
) -> list[Guess]:
    """build_guesses with the user's phrase bank and error model loaded from MongoDB."""
    from app.services import confusion

    if user is None:
        user = await confusion.load_model(db, user_id)
    if bank is None:
        bank = await load_phrase_bank(db, user_id, lang)
    return build_guesses(whisper, bank, user, lang, sound_matches, k)
