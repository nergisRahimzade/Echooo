"""B4 Fix / Confirm / Cancel on a sentence's versions (Echo v2, S3.2).

All routes need the caller's token (B1), and the caller must own the sentence; someone else's
sentence answers 404, exactly like a missing one.

  POST /sentences/{sentence_id}/fix      {text, author?: "user" | "helper"}  -> 201 the new version
  POST /sentences/{sentence_id}/confirm  {version_id}  -> 200 the approval; 409 not_latest_version
  POST /sentences/{sentence_id}/cancel   {version_id}  -> 200 the approval

Every confirm/cancel is a new `approvals` document (version_id, user_id, action, at); nothing is
overwritten, so the history stays. After a confirm, learning_hook.on_confirm runs; any error
from it is logged and swallowed.

  POST /speak  {sentence_id, version_id}  -> audio/mpeg in the caller's own voice (B5, S3.3)

/speak takes ONLY those two ids (any other field, such as text or a voice id, is 400). It speaks the
stored text of that version, never text from the request, and refuses with 403 and a
machine-readable reason (detail) at the FIRST failing check, in this order:
  1. not_owner           the caller owns the sentence (a missing sentence looks the same)
  2. version_not_found   the version belongs to this sentence
  3. not_latest_version  it is the sentence's latest version (an edit needs a new confirm)
  4. not_confirmed       the caller's latest approval of this version is "confirm"
                         (no approval, or a later cancel, fails)
  5. no_owned_voice      the caller owns a ready personal voice
ElevenLabs failure is 502, with no fallback to a stock voice. The audio is never cached
(Cache-Control: no-store, and no server-side copy).
"""

import logging
from datetime import UTC, datetime
from typing import Literal

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator

from app.auth import current_user, current_user_id
from app.db import get_db
from app.services import learning_hook, tts, voices
from app.services import sentence_versions as sv
from app.services.traces import record_trace_fields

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
    version = await sv.create_version(db, sentence_id, caller_id, body.text, author=body.author, created_by=caller_id)
    await record_trace_fields(sentence_id, user_id=caller_id, version_id=version["version_id"], confirmed=False, learning=None)
    return version


@router.post("/sentences/{sentence_id}/confirm")
async def confirm(sentence_id: str, body: VersionRef, caller_id: str = Depends(current_user_id)) -> dict:
    db = get_db()
    version, latest = await owned_version(db, sentence_id, body.version_id, caller_id)
    if version["version_id"] != latest["version_id"]:
        raise HTTPException(status_code=409, detail="not_latest_version")
    approval = await record(db, version, caller_id, "confirm")
    learning = None
    try:
        learning = await learning_hook.on_confirm(db, caller_id, sentence_id, version)
    except Exception:  # learning must never block or undo a confirm
        logger.exception("learning_hook.on_confirm failed for version %s", version["version_id"])
    await record_trace_fields(sentence_id, user_id=caller_id, version_id=version["version_id"], confirmed=True,
                              learning=learning if isinstance(learning, dict) else None)
    if isinstance(learning, dict):  # L7: what Echo learned, for the panel (C3)
        approval["learning"] = learning
    return approval


@router.post("/sentences/{sentence_id}/cancel")
async def cancel(sentence_id: str, body: VersionRef, caller_id: str = Depends(current_user_id)) -> dict:
    db = get_db()
    version, _ = await owned_version(db, sentence_id, body.version_id, caller_id)
    approval = await record(db, version, caller_id, "cancel")
    await record_trace_fields(sentence_id, user_id=caller_id, version_id=version["version_id"], confirmed=False)
    return approval


SPEAK_FIELDS = {"sentence_id", "version_id"}


def refuse(reason: str) -> HTTPException:
    return HTTPException(status_code=403, detail=reason)


async def latest_approval(db, version_id: str, user_id: str) -> dict | None:
    return await db.approvals.find_one({"version_id": version_id, "user_id": user_id}, sort=[("at", -1)])


async def sentence_language(db, sentence_id: str, caller: dict) -> str:
    """The language the sentence was recognised in (tr / en), else the user's main language."""
    try:
        utt = await db.utterances.find_one({"_id": ObjectId(sentence_id)}, {"language": 1})
    except (InvalidId, TypeError):
        utt = None
    language = (utt or {}).get("language") or caller.get("main_language")
    return language if language in ("tr", "en") else "en"


@router.post("/speak", response_class=Response, responses={200: {"content": {"audio/mpeg": {}}}, 400: {}, 403: {}, 502: {}})
async def speak(body: dict = Body(...), caller: dict = Depends(current_user)) -> Response:
    if set(body) != SPEAK_FIELDS or not all(isinstance(body[k], str) and body[k] for k in SPEAK_FIELDS):
        raise HTTPException(status_code=400, detail="only_sentence_id_and_version_id")
    db, caller_id = get_db(), str(caller["_id"])
    sentence_id, version_id = body["sentence_id"], body["version_id"]

    latest = await sv.latest_version(db, sentence_id)
    if latest is None or latest["user_id"] != caller_id:  # check 1
        raise refuse("not_owner")
    version = await sv.get_version(db, version_id)
    if version is None or version["sentence_id"] != sentence_id:  # check 2
        raise refuse("version_not_found")
    if version["version_id"] != latest["version_id"]:  # check 3
        raise refuse("not_latest_version")
    approval = await latest_approval(db, version_id, caller_id)
    if approval is None or approval["action"] != "confirm":  # check 4
        raise refuse("not_confirmed")
    voice = await voices.get_owned_voice(db, caller_id)
    if voice is None:  # check 5
        raise refuse("no_owned_voice")

    language = await sentence_language(db, sentence_id, caller)
    try:
        audio, _ = await tts.synthesize_with_elevenlabs_id(
            version["text"], language, voice["elevenlabs_voice_id"], cache=False
        )
    except tts.TTSUnavailable:
        logger.warning("speak: ElevenLabs failed for version %s", version_id)
        raise HTTPException(status_code=502, detail="voice_service_failed") from None
    # H1: the attempt log needs to know a sentence was actually played (no text in the trace).
    await record_trace_fields(sentence_id, played=True, played_at=datetime.now(UTC))
    return Response(content=audio, media_type="audio/mpeg", headers={"Cache-Control": "no-store"})
