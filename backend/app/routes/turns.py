"""Conversation turns: what the other person said (typed by a helper), so the agent knows the topic."""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, field_validator

from app.agent.tools import ToolContext, get_recent_turns
from app.db import get_db
from app.auth import current_user, ensure_same_user

router = APIRouter(tags=["conversation"])


class TurnIn(BaseModel):
    user_id: str | None = None  # ignored: the token decides
    session_id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=500)

    @field_validator("text")
    @classmethod
    def tidy(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("text must not be blank")
        return v


@router.post("/turns", status_code=201)
async def add_turn(body: TurnIn, caller: dict = Depends(current_user)) -> dict:
    """Save something the other person said in this conversation."""
    db = get_db()
    ensure_same_user(body.user_id, caller)
    result = await db.utterances.insert_one(
        {
            "user_id": str(caller["_id"]),
            "session_id": body.session_id,
            "speaker": "other",
            "sentence": body.text,
            "status": "turn",
            "created_at": datetime.now(UTC),
        }
    )
    return {"turn_id": str(result.inserted_id)}


@router.get("/turns")
async def list_turns(
    user_id: str | None = Query(None),
    session_id: str = Query(...),
    n: int = Query(10, ge=1, le=50),
    caller: dict = Depends(current_user),
) -> list[dict]:
    """The last confirmed turns of a conversation (both speakers), oldest first."""
    db = get_db()
    ensure_same_user(user_id, caller)
    user_id = str(caller["_id"])
    return await get_recent_turns(ToolContext(db=db, user_id=user_id, session_id=session_id), n=n)
