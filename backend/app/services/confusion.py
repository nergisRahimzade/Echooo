"""L3 Personal error counts (Nergis): confusion_counts, add_counts, prob (kappa = 20), cost = -log(prob).

Each user has counts C_u(p -> q): how often the sound p they meant came out of Whisper as q
(q = "-" when it was dropped, p = "-" when Whisper added a sound). The counts are mixed with
the TORGO starting counts (L2) so a new user still gets sensible numbers, and the more fixes a
user makes, the more their own counts win:

    P_u(q | p) = (C_u(p -> q) + kappa * P_pop(q | p)) / (sum_q' C_u(p -> q') + kappa),  kappa = 20
    cost(p, q) = -log P_u(q | p)

MongoDB collection confusion_counts: one document per (user_id, p, q) with a running count.
"""
from __future__ import annotations

import json
import logging
import math
from collections import Counter
from dataclasses import dataclass, field
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Iterable, Mapping

from pymongo import ASCENDING

from app.services.phonetics import ARPABET, GAP, TURKISH_PHONEMES, align, to_phonemes

logger = logging.getLogger("echo.confusion")

COLLECTION = "confusion_counts"
KAPPA = 20.0
DEFAULT_PRIOR_PATH = Path(__file__).resolve().parents[3] / "data" / "prior_torgo.json"
# Share of P_pop spread evenly over every symbol, so sounds the prior never saw (e.g. Turkish
# sounds, since TORGO is English) still have a finite cost.
UNIFORM_SHARE = 0.01
# Equal starting counts for every *mistake*, but a sound is usually heard as itself. Without
# this, P(N | N) would equal P(M | N): every alignment step would cost the same and distances
# would only reward short sentences. Used for sounds the prior has no row for (no prior, or
# Turkish sounds against the English TORGO prior).
FALLBACK_MATCH = 0.7

Pair = tuple[str, str]
Counts = dict[str, dict[str, float]]


# --- Starting counts (P_pop) ------------------------------------------------------

@dataclass(frozen=True)
class Prior:
    """P_pop(q | p): the TORGO starting counts, or equal counts when there is no prior."""

    rows: Mapping[str, Mapping[str, float]] = field(default_factory=dict)
    source: str = "uniform"  # "torgo", "uniform" or "none"

    # Computed once per prior: p_pop runs inside the reranker's distance loops.
    @cached_property
    def symbols(self) -> frozenset[str]:
        seen = {s for p, row in self.rows.items() for s in (p, *row)}
        return frozenset(set(ARPABET) | set(TURKISH_PHONEMES) | seen | {GAP})

    @cached_property
    def _insert_columns(self) -> frozenset[str]:
        return self.symbols - {GAP}

    def columns(self, p: str) -> frozenset[str]:
        """Every q that p can turn into (GAP -> GAP is not an edit)."""
        return self._insert_columns if p == GAP else self.symbols

    def p_pop(self, p: str, q: str) -> float:
        cols = self.columns(p)
        if q not in cols:
            return 0.0
        uniform = 1.0 / len(cols)
        row = self.rows.get(p)
        if row:
            return (1 - UNIFORM_SHARE) * row.get(q, 0.0) + UNIFORM_SHARE * uniform
        return self._fallback(p, q, cols)

    @staticmethod
    def _fallback(p: str, q: str, cols: frozenset[str]) -> float:
        """No data for p: heard as itself with FALLBACK_MATCH, every mistake equally likely."""
        if p == GAP or p not in cols:
            return 1.0 / len(cols)  # insertions (or an unknown sound): nothing to favour
        if q == p:
            return FALLBACK_MATCH
        return (1 - FALLBACK_MATCH) / (len(cols) - 1)


def load_prior(path: Path | str | None = None, mode: str | None = None) -> Prior:
    """Load data/prior_torgo.json (L2).

    mode "none" (setting PRIOR=none) gives equal starting counts; so does a missing file or
    L2's own fallback file. "Equal" means every mistake equally likely (see FALLBACK_MATCH).
    """
    if mode is None:
        from app.config import get_settings

        mode = get_settings().prior
    if mode == "none":
        return Prior(source="none")
    path = Path(path or DEFAULT_PRIOR_PATH)
    if not path.exists():
        logger.warning("No TORGO prior at %s; using equal starting counts.", path)
        return Prior(source="uniform")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc.get("source") == "uniform":  # L2's fallback file: no TORGO data in it
        return Prior(source="uniform")
    rows = doc.get("prob") or {}
    for p, row in rows.items():
        if not math.isclose(sum(row.values()), 1.0, abs_tol=1e-6):
            raise ValueError(f"Prior row {p!r} in {path} does not add up to 1")
    return Prior(rows=rows, source=doc.get("source", "torgo"))


@lru_cache(maxsize=4)
def _cached_prior(path: str, mode: str) -> Prior:
    return load_prior(path, mode)


def get_prior() -> Prior:
    """The prior the live app uses (loaded once per PRIOR setting)."""
    from app.config import get_settings

    return _cached_prior(str(DEFAULT_PRIOR_PATH), get_settings().prior)


# --- prob and cost ----------------------------------------------------------------

def prob(p: str, q: str, counts: Mapping[str, Mapping[str, float]], prior: Prior, kappa: float = KAPPA) -> float:
    """P_u(q | p), the user's counts smoothed toward the prior with strength kappa."""
    row = counts.get(p) or {}
    total = sum(row.values())
    return (row.get(q, 0.0) + kappa * prior.p_pop(p, q)) / (total + kappa)


def cost(p: str, q: str, counts: Mapping[str, Mapping[str, float]], prior: Prior, kappa: float = KAPPA) -> float:
    """-log P_u(q | p): cheap for the mistakes this user's speech usually causes."""
    pr = prob(p, q, counts, prior, kappa)
    return math.inf if pr <= 0 else -math.log(pr)


@dataclass
class ConfusionModel:
    """One user's error model: their counts plus the prior."""

    counts: Counts
    prior: Prior
    kappa: float = KAPPA
    # A snapshot: costs are remembered, so load a new model after the counts change.
    _costs: dict[Pair, float] = field(default_factory=dict, repr=False, compare=False)

    def prob(self, p: str, q: str) -> float:
        return prob(p, q, self.counts, self.prior, self.kappa)

    def cost(self, p: str, q: str) -> float:
        c = self._costs.get((p, q))
        if c is None:
            c = self._costs[(p, q)] = cost(p, q, self.counts, self.prior, self.kappa)
        return c


# --- Turning sentences into counts -----------------------------------------------------

def pairs_for(meant: str, heard: str, lang: str = "en") -> Counter:
    """Aligned (p, q) pairs between what was meant and what Whisper heard, matches included."""
    return Counter(align(to_phonemes(meant, lang), to_phonemes(heard, lang)))


def pairs_for_guesses(meant: str, guesses: Iterable[str], lang: str = "en") -> Counter:
    """Pairs for every Whisper guess against the one right sentence."""
    total: Counter = Counter()
    for heard in guesses:
        total.update(pairs_for(meant, heard, lang))
    return total


def top_errors(counts: Mapping[str, Mapping[str, float]], n: int = 10) -> list[tuple[str, str, float]]:
    """The user's most frequent mistakes (matches left out), most frequent first."""
    errors = [(p, q, c) for p, row in counts.items() for q, c in row.items() if p != q and c > 0]
    return sorted(errors, key=lambda e: (-e[2], e[0], e[1]))[:n]


def describe(p: str, q: str) -> str:
    """One plain phrase for a mistake, e.g. 'N dropped' or 'T heard as D'."""
    if q == GAP:
        return f"{p} dropped"
    if p == GAP:
        return f"{q} added"
    return f"{p} heard as {q}"


# --- MongoDB ------------------------------------------------------------------

async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index(
        [("user_id", ASCENDING), ("p", ASCENDING), ("q", ASCENDING)], unique=True
    )


async def add_counts(db, user_id: str, pairs: Iterable[Pair] | Mapping[Pair, float], weight: float = 1.0) -> Counter:
    """Add aligned pairs to the user's counts (one upsert per distinct pair). Returns what was added."""
    added = Counter()
    items = pairs.items() if isinstance(pairs, Mapping) else Counter(pairs).items()
    for (p, q), n in items:
        if n * weight:
            added[(p, q)] += n * weight
    # One upsert per distinct pair (a sentence gives a few dozen). Plain update_one, as in the rest
    # of Echo, so it behaves the same on MongoDB Atlas and on the in-memory test database.
    for (p, q), c in added.items():
        await db[COLLECTION].update_one(
            {"user_id": user_id, "p": p, "q": q}, {"$inc": {"count": c}}, upsert=True
        )
    return added


async def get_counts(db, user_id: str) -> Counts:
    counts: Counts = {}
    async for doc in db[COLLECTION].find({"user_id": user_id}, {"_id": 0, "p": 1, "q": 1, "count": 1}):
        if doc.get("count", 0) > 0:
            counts.setdefault(doc["p"], {})[doc["q"]] = doc["count"]
    return counts


async def load_model(db, user_id: str, prior: Prior | None = None) -> ConfusionModel:
    return ConfusionModel(await get_counts(db, user_id), prior or get_prior())


async def has_counts(db, user_id: str) -> bool:
    return await db[COLLECTION].find_one({"user_id": user_id}) is not None


async def clear_counts(db, user_id: str) -> int:
    return (await db[COLLECTION].delete_many({"user_id": user_id})).deleted_count


async def seed_from_setup_clips(db, user_id: str, clips: Iterable[tuple[str, Iterable[str]]], lang: str = "en") -> Counter:
    """Seed a user from their setup clips: (true text, Whisper guesses) per clip."""
    total: Counter = Counter()
    for meant, guesses in clips:
        total.update(pairs_for_guesses(meant, guesses, lang))
    return await add_counts(db, user_id, total)
