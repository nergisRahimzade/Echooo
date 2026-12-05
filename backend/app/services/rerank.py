"""L4-L5 Phrase-bank guesses and reranker (Nergis): weighted_distance(h, b, user), rerank(candidates, user) -> top 5.

L4: when a Whisper guess sounds like something the user said before, add that sentence as a guess.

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

L5: score every guess from four clues and keep the best 5.

  features_for(guesses, user, bank)  channel (-mean weighted distance to the Whisper guesses),
                                     usage (add-one log share of the phrase bank), agree (how
                                     many Whisper runs produced it), sound (sound-match score).
  rerank(candidates, user, bank)     s(b) = w1*channel + w2*usage + w3*agree + w4*sound, top 5.
  load_weights()                     weights chosen on setup clips by eval/tune_reranker.py
                                     (data/reranker_weights.json), else all 1.

L6: rerank_for_user(db, user_id, whisper, sound_matches)  L4 + L5 with the user's data from
MongoDB; services/translate.py calls it when RERANKER=on.
"""
from __future__ import annotations

import asyncio
import heapq
import json
import math
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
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
    sound: float | None = None  # sound match: 0-1 similarity to the user's recordings of it

    @property
    def key(self) -> str:
        return normalize(self.text)

    def add_source(self, source: str) -> None:
        if source not in self.sources:
            self.sources.append(source)


def _text_and_readings(w) -> tuple[str, list[str]]:
    """A Whisper guess as (text, readings): a string, a cached dict, or an asr.Transcript."""
    if isinstance(w, str):
        return w, ["whisper"]
    if isinstance(w, Mapping):
        return w.get("text") or "", list(w.get("readings") or []) or ["whisper"]
    readings = list(getattr(w, "readings", None) or []) or [getattr(w, "reading", "whisper")]
    return w.text, readings


def _text_and_score(m) -> tuple[str, float | None]:
    """A sound match as (text, score): a string, a (text, score) pair, a dict or a SoundMatch."""
    if isinstance(m, str):
        return m, None
    if isinstance(m, Mapping):
        return m.get("text") or "", m.get("score")
    if isinstance(m, tuple):
        return m[0], m[1]
    return m.text, getattr(m, "score", None)


def build_guesses(
    whisper: Sequence,
    bank: Iterable[str],
    user: ErrorModel,
    lang: str | None = "en",
    sound_matches: Iterable = (),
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

    for m in sound_matches:
        text, score = _text_and_score(m)
        g = get(text)
        if g is not None:
            g.add_source("sound_match")
            if score is not None and (g.sound is None or score > g.sound):
                g.sound = float(score)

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
    sound_matches: Iterable = (),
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


# --- L5: reranker -------------------------------------------------------------------
#
#   s(b) = w1 * log P_ch(H | b) + w2 * log P_usage(b) + w3 * n_agree(b) + w4 * sound(b)
#
#   log P_ch(H | b) = -(1/|H|) * sum over Whisper guesses h of weighted_distance(h, b)
#   log P_usage(b)  = log((usage(b) + 1) / (total usage + bank size + 1))   (add-one; unseen > 0)
#   n_agree(b)      = how many Whisper runs produced b
#   sound(b)        = the existing sound-match similarity (0-1), 0 when not matched

FEATURES = ("channel", "usage", "agree", "sound")
WEIGHT_GRID = (0.0, 0.5, 1.0, 2.0)
DEFAULT_WEIGHTS = (1.0, 1.0, 1.0, 1.0)  # until eval/tune_reranker.py writes data/reranker_weights.json
TOP_K = 5
DEFAULT_WEIGHTS_PATH = Path(__file__).resolve().parents[3] / "data" / "reranker_weights.json"


@dataclass
class Ranked:
    guess: Guess
    score: float
    features: dict[str, float]

    @property
    def text(self) -> str:
        return self.guess.text

    def as_dict(self) -> dict:
        """For the trace (B7) and the agent prompt (L6)."""
        return {
            "text": self.guess.text,
            "score": round(self.score, 4),
            "features": {k: round(v, 4) for k, v in self.features.items()},
            "sources": list(self.guess.sources),
        }


def _usage_table(bank: Mapping[str, float] | None) -> tuple[dict[str, float], float, int]:
    table: dict[str, float] = {}
    for text, weight in (bank or {}).items():
        key = normalize(text)
        if key:
            table[key] = table.get(key, 0.0) + max(float(weight), 0.0)
    return table, sum(table.values()), len(table)


def features_for(
    guesses: Sequence[Guess], user: ErrorModel, bank: Mapping[str, float] | None = None, lang: str | None = "en"
) -> list[dict[str, float]]:
    """The four clues for every guess (same order as `guesses`)."""
    heard = [g.text for g in guesses if "whisper" in g.sources]
    usage, total, size = _usage_table(bank)
    out = []
    for g in guesses:
        channel = -sum(weighted_distance(h, g.text, user, lang) for h in heard) / len(heard) if heard else 0.0
        out.append({
            "channel": channel,
            "usage": math.log((usage.get(g.key, 0.0) + 1.0) / (total + size + 1.0)),
            "agree": float(len(g.readings)) if "whisper" in g.sources else 0.0,
            "sound": float(g.sound or 0.0),
        })
    return out


def score(features: Mapping[str, float], weights: Sequence[float]) -> float:
    return sum(w * features[name] for w, name in zip(weights, FEATURES))


def order(feats: Sequence[Mapping[str, float]], weights: Sequence[float]) -> list[int]:
    """Indices from best to worst score; ties keep the original order."""
    scores = [score(f, weights) for f in feats]
    return sorted(range(len(feats)), key=lambda i: (-scores[i], i))


def rerank(
    candidates: Sequence[Guess],
    user: ErrorModel,
    bank: Mapping[str, float] | None = None,
    weights: Sequence[float] | None = None,
    lang: str | None = "en",
    k: int = TOP_K,
) -> list[Ranked]:
    """Score every guess from the four clues and keep the best k (5), best first."""
    weights = tuple(weights or load_weights())
    feats = features_for(candidates, user, bank, lang)
    return [Ranked(candidates[i], score(feats[i], weights), feats[i]) for i in order(feats, weights)[:k]]


def guess_dict(g: Guess) -> dict:
    """A guess and where it came from, for the trace (B7)."""
    return {
        "text": g.text,
        "sources": list(g.sources),
        "readings": len(g.readings),
        "distance": None if g.distance is None else round(g.distance, 4),
        "near": g.near,
        "sound": g.sound,
    }


# --- L6: the live app ------------------------------------------------------------------------

@dataclass
class RerankResult:
    guesses: list[Guess]
    ranked: list[Ranked]
    weights: tuple[float, ...]

    @property
    def best(self) -> str | None:
        return self.ranked[0].text if self.ranked else None

    def for_agent(self) -> list[tuple[str, float]]:
        return [(r.text, r.score) for r in self.ranked]

    def trace(self) -> dict:
        return {
            "guesses": [guess_dict(g) for g in self.guesses],
            "top5": [r.as_dict() for r in self.ranked],
            "weights": dict(zip(FEATURES, self.weights)),
        }


async def rerank_for_user(
    db,
    user_id: str,
    whisper: Sequence,
    sound_matches: Iterable = (),
    lang: str | None = "en",
    weights: Sequence[float] | None = None,
    k: int = TOP_K,
) -> RerankResult:
    """L4 + L5 for one recording: the user's error model and phrase bank from MongoDB, extra
    guesses from the phrase bank, then the top k by score.

    lang: "tr", "en", or anything else (a "both" user) to read each sentence in its own language.
    """
    from app.services import confusion

    user = await confusion.load_model(db, user_id)
    bank = await load_phrase_bank(db, user_id, lang)
    weights = tuple(weights or load_weights())
    sound_matches = list(sound_matches)

    def work() -> tuple[list[Guess], list[Ranked]]:
        guesses = build_guesses(whisper, bank, user, lang, sound_matches)
        return guesses, rerank(guesses, user, bank, weights, lang, k)

    # Phoneme conversion and the distance loops are CPU work: keep them off the event loop.
    guesses, ranked = await asyncio.to_thread(work)
    return RerankResult(guesses, ranked, weights)


def load_weights(path: Path | str | None = None) -> tuple[float, ...]:
    """Weights chosen by eval/tune_reranker.py, or DEFAULT_WEIGHTS before it has run."""
    path = Path(path or DEFAULT_WEIGHTS_PATH)
    if not path.exists():
        return DEFAULT_WEIGHTS
    weights = json.loads(path.read_text(encoding="utf-8"))["weights"]
    return tuple(float(weights[name]) for name in FEATURES)
