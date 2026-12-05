"""B7 Trace record (Echo v2, E2): one `traces` document per sentence, filled in as it moves along.

record_trace_fields(sentence_id, **fields) $sets fields on that sentence's trace (creating it the
first time). Recognition, fix, confirm and cancel each add what they know: user_id, version_id,
confirmed, learning (L7's result). A trace never holds sentence text or audio.

Tracing must never break the request it describes: a failure is logged and swallowed.
"""

import logging
from datetime import UTC, datetime

from app.db import get_db

logger = logging.getLogger("echo.traces")


async def record_trace_fields(sentence_id: str, **fields) -> bool:
    """$set these fields on the sentence's trace (upsert). Returns False if it could not be saved."""
    now = datetime.now(UTC)
    try:
        await get_db().traces.update_one(
            {"sentence_id": sentence_id},
            {"$set": {**fields, "updated_at": now}, "$setOnInsert": {"sentence_id": sentence_id, "created_at": now}},
            upsert=True,
        )
        return True
    except Exception as exc:
        logger.warning("Could not record trace for sentence %s: %s", sentence_id, type(exc).__name__)
        return False


async def latest_trace(db, user_id: str) -> dict | None:
    """The caller's most recently updated trace."""
    return await db.traces.find_one({"user_id": user_id}, {"_id": 0}, sort=[("updated_at", -1)])
