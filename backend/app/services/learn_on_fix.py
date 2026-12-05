"""L7 Learn on every confirm (Nergis): called from B4's confirm; updates counts and the phrase bank, returns new patterns for C3.

When the user confirms a version of a sentence (routes/sentences.py -> learning_hook.on_confirm):

1. Phrase bank: the utterance becomes "approved" with the confirmed text, exactly like a thumbs-up
   in Echo v1, so the next recording's Whisper hint, phrase-bank guesses (L4), usage clue (L5) and
   sound matching all use it. A helper's version counts as a helper correction.
2. Error counts (LEARN_ON_FIX=on): each Whisper guess for the recording is aligned with the
   confirmed text and the pairs are added to confusion_counts (L3). The next sentence's error
   model is read fresh from the database, so it uses them right away.
3. The new patterns (the mistakes this sentence taught, in plain words) go into the trace (B7)
   and back to the confirm route for the "What Echo learned" panel (C3).

Rules:
- Only a confirm teaches. A fix (by the user or a helper) teaches nothing until the user confirms
  it; a cancel never calls this.
- One sentence teaches once. What it taught is remembered on the utterance; confirming a later
  version replaces the earlier lesson (the old pairs are taken back), and confirming the same
  version again adds nothing.
"""
from __future__ import annotations

import logging
from collections import Counter
from datetime import UTC, datetime

from bson import ObjectId
from bson.errors import InvalidId

from app.services import confusion, trace
from app.services.phonetics import GAP, align, to_phonemes
from app.services.rerank import text_language
from app.text import normalize

logger = logging.getLogger("echo.learn_on_fix")

MAX_PATTERNS = 5  # plain-language lines returned per confirm


def learning_on() -> bool:
    from app.config import get_settings

    return get_settings().learn_on_fix == "on"


# --- What a sentence teaches ---------------------------------------------------------------------

def _language(utterance: dict, user_language: str | None, text: str) -> str:
    for lang in (utterance.get("language"), user_language):
        if lang in ("tr", "en"):
            return lang
    return text_language(text, None)


def lesson(meant: str, guesses: list[str], lang: str) -> Counter:
    """Aligned (p, q) pairs of every Whisper guess against the confirmed text, matches included."""
    return confusion.pairs_for_guesses(meant, [g for g in guesses if g and g.strip()], lang)


def where(meant: str, heard: str, lang: str) -> list[tuple[str, str, str]]:
    """Each mistake in one guess as (p, q, the confirmed word it happened in).

    A sound Whisper added (p = "-") is attached to the word before it (the first word at the start).
    """
    words = meant.split()
    ref: list[str] = []
    owner: list[int] = []
    for i, w in enumerate(words):
        ph = to_phonemes(w, lang)
        ref += ph
        owner += [i] * len(ph)
    found = []
    pos = 0  # index into ref of the next meant sound
    for p, q in align(ref, to_phonemes(heard, lang)):
        word_i = owner[min(pos, len(owner) - 1)] if owner else None
        if p != GAP:
            pos += 1
        elif pos > 0:
            word_i = owner[pos - 1]
        if p != q and word_i is not None:
            found.append((p, q, words[word_i].strip(".,!?;:\"'").lower()))
    return found


def plain_line(p: str, q: str, word: str | None, count: float) -> str:
    """One line for the panel, e.g. 'Learned: the "n" sound in "not" is often dropped'."""
    often = "often" if count >= 2 else "once"
    in_word = f' in "{word}"' if word else ""
    if q == GAP:
        verb = "is often dropped" if count >= 2 else "was dropped once"
        return f'Learned: the "{p.lower()}" sound{in_word} {verb}'
    if p == GAP:
        near = f' near "{word}"' if word else ""
        return f'Learned: an extra "{q.lower()}" sound is heard{near} ({often})'
    verb = "is often heard as" if count >= 2 else "was heard once as"
    return f'Learned: the "{p.lower()}" sound{in_word} {verb} "{q.lower()}"'


def _delta(new: Counter, old: Counter) -> dict[tuple[str, str], float]:
    keys = set(new) | set(old)
    return {k: new[k] - old[k] for k in keys if new[k] - old[k]}


def _to_list(pairs: Counter) -> list[list]:
    return [[p, q, n] for (p, q), n in sorted(pairs.items())]


def _from_list(items) -> Counter:
    return Counter({(p, q): n for p, q, n in items or []})


async def fixes_learned(db, user_id: str) -> dict:
    """How many confirmed sentences Echo has learned from, and how many of them were fixes."""
    base = {"user_id": user_id, "learned.version_id": {"$exists": True}}
    return {
        "confirmed": await db.utterances.count_documents(base),
        "fixes": await db.utterances.count_documents({**base, "learned.fix": True}),
    }


# --- The hook --------------------------------------------------------------------------------------

async def _utterance(db, user_id: str, sentence_id: str) -> dict | None:
    try:
        oid = ObjectId(sentence_id)
    except (InvalidId, TypeError):
        return None
    return await db.utterances.find_one({"_id": oid, "user_id": user_id})


async def add_to_phrase_bank(db, utterance: dict, version: dict) -> None:
    """The confirmed text becomes an approved example (phrase bank, Whisper hint, sound matching).

    No outside calls here (no embedding request): a confirm must stay fast, and speaking follows it.
    """
    helper = version.get("author") == "helper"
    update = {
        "status": "approved",
        "final_text": version["text"],
        "was_corrected": helper,
        "verdict": "helper" if helper else "confirm",
        "auto_approved": False,
        "confirmed_version_id": version["version_id"],
        "feedback_at": datetime.now(UTC),
    }
    await db.utterances.update_one({"_id": utterance["_id"]}, {"$set": update})


async def on_confirm(db, user_id: str, sentence_id: str, version: dict) -> dict | None:
    """Learn from one confirmed version. Returns what was learned for the panel, or None."""
    text = (version.get("text") or "").strip()
    utterance = await _utterance(db, user_id, sentence_id) if text else None
    if utterance is None:
        return None
    await add_to_phrase_bank(db, utterance, version)
    if not learning_on():
        return None

    previous = utterance.get("learned") or {}
    if previous.get("version_id") == version["version_id"]:
        return None  # confirmed twice: already learned
    user = await db.users.find_one({"_id": ObjectId(user_id)}) if ObjectId.is_valid(user_id) else None
    lang = _language(utterance, (user or {}).get("main_language"), text)
    guesses = [c.get("text") or "" for c in utterance.get("candidates") or []]

    pairs = lesson(text, guesses, lang)
    delta = _delta(pairs, _from_list(previous.get("pairs")))
    if delta:
        await confusion.add_counts(db, user_id, delta)
    fix = normalize(text) != normalize(utterance.get("sentence") or "")
    await db.utterances.update_one(
        {"_id": utterance["_id"]},
        {"$set": {"learned": {"version_id": version["version_id"], "pairs": _to_list(pairs), "fix": fix, "at": datetime.now(UTC)}}},
    )

    counts = await confusion.get_counts(db, user_id)
    seen: dict[tuple[str, str], str] = {}
    for heard in guesses:
        for p, q, word in where(text, heard, lang):
            if delta.get((p, q), 0) > 0:
                seen.setdefault((p, q), word)
    patterns = [
        {"p": p, "q": q, "word": word, "count": counts.get(p, {}).get(q, 0),
         "text": confusion.describe(p, q), "line": plain_line(p, q, word, counts.get(p, {}).get(q, 0))}
        for (p, q), word in seen.items()
    ]
    patterns.sort(key=lambda x: (-x["count"], x["p"], x["q"]))
    learned = {
        "sentence_id": sentence_id,
        "version_id": version["version_id"],
        "fix": fix,
        "patterns": patterns[:MAX_PATTERNS],
        **await fixes_learned(db, user_id),
    }
    try:
        await trace.update(db, sentence_id, user_id, {"learned": learned})
    except Exception:
        logger.exception("Could not write what was learned into the trace for %s", sentence_id)
    return learned
