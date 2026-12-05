"""B3 Sentence versions (Echo v2, S3.1).

A sentence (one translated utterance; sentence_id = the utterance's id) has numbered versions.
Recognition writes version 1 (author "pipeline"); every fix adds the next number (S3.2). Only
the latest version can be confirmed, and only a confirmed version is ever spoken (S3.3).

Document: version_id, sentence_id, user_id (owner of the sentence), number, text,
author ("user" | "helper" | "pipeline"), created_by, created_at.

created_by is the user id of the signed-in account that made the version. There is no separate
helper account: a helper types on the user's device, so a helper version has author "helper"
and created_by = that user's id. Sentence text is never logged above debug level.
"""

from datetime import UTC, datetime

from bson import ObjectId
from pymongo import DESCENDING
from pymongo.errors import DuplicateKeyError

AUTHORS = ("user", "helper", "pipeline")


def _public(doc: dict) -> dict:
    return {k: v for k, v in doc.items() if k != "_id"}


async def latest_version(db, sentence_id: str) -> dict | None:
    doc = await db.sentence_versions.find_one({"sentence_id": sentence_id}, sort=[("number", DESCENDING)])
    return _public(doc) if doc else None


async def get_version(db, version_id: str) -> dict | None:
    doc = await db.sentence_versions.find_one({"version_id": version_id})
    return _public(doc) if doc else None


async def create_version(db, sentence_id: str, user_id: str, text: str, *, author: str, created_by: str) -> dict:
    """Add the next numbered version of a sentence and return it."""
    if author not in AUTHORS:
        raise ValueError(f"author must be one of {AUTHORS}")
    for _ in range(3):  # (sentence_id, number) is unique: on a race, take the next number
        latest = await latest_version(db, sentence_id)
        doc = {
            "version_id": str(ObjectId()),
            "sentence_id": sentence_id,
            "user_id": user_id,
            "number": (latest["number"] + 1) if latest else 1,
            "text": text,
            "author": author,
            "created_by": created_by,
            "created_at": datetime.now(UTC),
        }
        try:
            await db.sentence_versions.insert_one(doc)
            return _public(doc)
        except DuplicateKeyError:
            continue
    raise RuntimeError("Could not add a sentence version (too many simultaneous fixes)")


async def create_first_version(db, sentence_id: str, user_id: str, text: str) -> dict:
    """Version 1, written by recognition (called from services/translate.py)."""
    return await create_version(db, sentence_id, user_id, text, author="pipeline", created_by=user_id)
