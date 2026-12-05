"""Trace records (B7): one document per sentence that the panel (C3), the numbers (L8) and debugging read.

Collection traces, keyed by sentence_id (= the utterance id). Each part of the pipeline adds its
own fields with `update`, so B7 can extend the record without touching the writers:
  L6: reranker ("on" | "off"), guesses (where each came from), top5 (scores and the four clues),
      weights, agent_choice.
Sentence text lives here, so delete-my-data removes it (privacy.USER_COLLECTIONS).
"""
from __future__ import annotations

from datetime import UTC, datetime

from pymongo import ASCENDING, DESCENDING

COLLECTION = "traces"


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index([("sentence_id", ASCENDING)], unique=True)
    await db[COLLECTION].create_index([("user_id", ASCENDING), ("created_at", DESCENDING)])


async def update(db, sentence_id: str, user_id: str, fields: dict) -> None:
    """Add or replace fields on a sentence's trace (created on first write)."""
    now = datetime.now(UTC)
    await db[COLLECTION].update_one(
        {"sentence_id": sentence_id},
        {"$set": {**fields, "user_id": user_id, "updated_at": now}, "$setOnInsert": {"created_at": now}},
        upsert=True,
    )


async def get(db, sentence_id: str) -> dict | None:
    return await db[COLLECTION].find_one({"sentence_id": sentence_id}, {"_id": 0})


async def latest(db, user_id: str) -> dict | None:
    return await db[COLLECTION].find_one({"user_id": user_id}, {"_id": 0}, sort=[("created_at", DESCENDING)])
