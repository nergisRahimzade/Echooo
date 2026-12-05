"""B4 Fix / Confirm / Cancel on a sentence's versions (Echo v2, S3.2).

All routes need the caller's token (B1), and the caller must own the sentence; someone else's
sentence answers 404, exactly like a missing one.

  POST /sentences/{sentence_id}/fix      {text, author?: "user" | "helper"}  -> 201 the new version
  POST /sentences/{sentence_id}/confirm  {version_id}  -> 200 the approval; 409 not_latest_version
  POST /sentences/{sentence_id}/cancel   {version_id}  -> 200 the approval

Every confirm/cancel is a new `approvals` document (version_id, user_id, action, at); nothing is
overwritten, so the history stays. After a confirm, learning_hook.on_confirm runs; any error
from it is logged and swallowed. B5 POST /speak (S3.3) will live here too.
"""

import logging
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from app.auth import current_user_id
from app.db import get_db
from app.services import learning_hook
from app.services import sentence_versions as sv

logger = logging.getLogger("echo.sentences")

router = APIRouter(tags=["sentences"])


class FixIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    author: Literal["user", "helper"] = "user"

    @field_validator("text")
    @classmethod
    def tidy(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("text must not be blank")
        return v


class VersionRef(BaseModel):
    version_id: str = Field(min_length=1, max_length=64)


async def owned_latest(db, sentence_id: str, caller_id: str) -> dict:
    """The sentence's latest version, or 404 if there is none or it is not the caller's."""
    latest = await sv.latest_version(db, sentence_id)
    if latest is None or latest["user_id"] != caller_id:
        raise HTTPException(status_code=404, detail="sentence_not_found")
    return latest


async def owned_version(db, sentence_id: str, version_id: str, caller_id: str) -> tuple[dict, dict]:
    """(the requested version, the latest version); 404 unless both belong to this caller's sentence."""
    latest = await owned_latest(db, sentence_id, caller_id)
    version = await sv.get_version(db, version_id)
    if version is None or version["sentence_id"] != sentence_id:
        raise HTTPException(status_code=404, detail="version_not_found")
    return version, latest


async def record(db, version: dict, caller_id: str, action: str) -> dict:
    approval = {"version_id": version["version_id"], "user_id": caller_id, "action": action, "at": datetime.now(UTC)}
    await db.approvals.insert_one(dict(approval))
    return {**approval, "sentence_id": version["sentence_id"]}


@router.post("/sentences/{sentence_id}/fix", status_code=201)
async def fix(sentence_id: str, body: FixIn, caller_id: str = Depends(current_user_id)) -> dict:
    """Any fix (the user's own edit, or a helper typing on the user's device) is a NEW version.
    It needs the user's own confirm before it can ever be spoken."""
    db = get_db()
    await owned_latest(db, sentence_id, caller_id)
    return await sv.create_version(db, sentence_id, caller_id, body.text, author=body.author, created_by=caller_id)


@router.post("/sentences/{sentence_id}/confirm")
async def confirm(sentence_id: str, body: VersionRef, caller_id: str = Depends(current_user_id)) -> dict:
    db = get_db()
    version, latest = await owned_version(db, sentence_id, body.version_id, caller_id)
    if version["version_id"] != latest["version_id"]:
        raise HTTPException(status_code=409, detail="not_latest_version")
    approval = await record(db, version, caller_id, "confirm")
    try:
        await learning_hook.on_confirm(db, caller_id, sentence_id, version)
    except Exception:  # learning must never block or undo a confirm
        logger.exception("learning_hook.on_confirm failed for version %s", version["version_id"])
    return approval


@router.post("/sentences/{sentence_id}/cancel")
async def cancel(sentence_id: str, body: VersionRef, caller_id: str = Depends(current_user_id)) -> dict:
    db = get_db()
    version, _ = await owned_version(db, sentence_id, body.version_id, caller_id)
    return await record(db, version, caller_id, "cancel")
