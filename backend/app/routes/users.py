from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from app.config import get_settings
from app.db import get_db
from app.auth import current_user, ensure_same_user, issue_token
from app.services import privacy, voices
from app.services.phrases import supported_languages

router = APIRouter(tags=["users"])

# "both" = the user switches between languages; the recognizer auto-detects each utterance.
MIXED_LANGUAGE = "both"


class CreateUser(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    main_language: str
    consent: bool

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("name must not be blank")
        return v

    @field_validator("main_language")
    @classmethod
    def known_language(cls, v: str) -> str:
        v = v.strip().lower()
        allowed = [*supported_languages(), MIXED_LANGUAGE]
        if v not in allowed:
            raise ValueError(f"main_language must be one of: {', '.join(allowed)}")
        return v


class ThresholdChange(BaseModel):
    at: datetime
    to: float
    reason: str


class UserOut(BaseModel):
    user_id: str
    name: str
    main_language: str
    threshold: float
    created_at: datetime
    voice: str  # the voice Echo speaks with (GET /voices)
    threshold_history: list[ThresholdChange] = []


class UpdateUser(BaseModel):
    voice: str

    @field_validator("voice")
    @classmethod
    def known_voice(cls, v: str) -> str:
        if not voices.is_available(v):
            raise ValueError(f"unknown voice: {v}")
        return v


@router.post("/users", status_code=201)
async def create_user(body: CreateUser) -> dict:
    """Sign up: save the user's name, main language and consent.

    Returns {"user_id", "token"}. The token is shown only this once (only its hash is stored);
    the app sends it as `Authorization: Bearer <token>` on every later request."""
    if not body.consent:
        raise HTTPException(
            status_code=400,
            detail="Consent is required: Echo stores voice recordings to learn how the user speaks.",
        )
    doc = {
        "name": body.name,
        "main_language": body.main_language,
        "threshold": get_settings().default_threshold,
        "consent": True,
        "consent_at": datetime.now(UTC),
        "created_at": datetime.now(UTC),
    }
    result = await get_db().users.insert_one(doc)
    token = await issue_token(get_db(), result.inserted_id)
    return {"user_id": str(result.inserted_id), "token": token}


def user_out(user: dict) -> UserOut:
    return UserOut(
        user_id=str(user["_id"]),
        name=user["name"],
        main_language=user["main_language"],
        threshold=user["threshold"],
        created_at=user["created_at"],
        voice=voices.get(user.get("voice")).id,
        threshold_history=[
            ThresholdChange(at=c["at"], to=c["to"], reason=c["reason"]) for c in user.get("threshold_history", [])[-5:]
        ],
    )


@router.get("/users/{user_id}", response_model=UserOut)
async def get_user(user_id: str, caller: dict = Depends(current_user)) -> UserOut:
    """Used by the app on start-up to check the saved user (and token) still exist."""
    ensure_same_user(user_id, caller)
    return user_out(caller)


@router.delete("/users/{user_id}/data")
async def delete_user_data(user_id: str, caller: dict = Depends(current_user)) -> dict:
    """Delete everything Echo stores about this user: every document, every recording, and the
    cached spoken audio of their sentences. Cannot be undone."""
    ensure_same_user(user_id, caller)
    return {"ok": True, **await privacy.delete_everything(get_db(), caller)}


@router.get("/demo", response_model=UserOut)
async def demo_user() -> UserOut:
    """The ready-trained demo account (loaded with scripts/seed_demo.py). 404 when there is none."""
    user = await get_db().users.find_one({"demo": True}, sort=[("created_at", -1)])
    if user is None:
        raise HTTPException(status_code=404, detail="No demo account. Run: python -m scripts.seed_demo")
    return user_out(user)


@router.patch("/users/{user_id}", response_model=UserOut)
async def update_user(user_id: str, body: UpdateUser, caller: dict = Depends(current_user)) -> UserOut:
    """Change the user's settings (for now: the voice Echo speaks with)."""
    ensure_same_user(user_id, caller)
    db, user = get_db(), caller
    await db.users.update_one({"_id": user["_id"]}, {"$set": {"voice": body.voice}})
    return user_out({**user, "voice": body.voice})


# The progress ring fills toward the next milestone, then starts on the next one.
MILESTONES = [10, 25, 50, 100, 200, 500, 1000]


@router.get("/users/{user_id}/progress")
async def progress(user_id: str, caller: dict = Depends(current_user)) -> dict:
    """How much Echo has learned about this user (for the progress ring and helpers)."""
    ensure_same_user(user_id, caller)
    db, user = get_db(), caller
    learned = await db.utterances.count_documents({"user_id": user_id, "speaker": "user", "status": "approved"})
    corrected = await db.utterances.count_documents({"user_id": user_id, "status": "approved", "was_corrected": True})
    samples = await db.enrollment_samples.count_documents({"user_id": user_id})
    words = await db.personal_words.count_documents({"user_id": user_id})
    target = next((m for m in MILESTONES if m > learned), learned + 500)
    previous = max([0, *[m for m in MILESTONES if m <= learned]])
    return {
        "learned": learned,
        "corrected": corrected,
        "enrollment_samples": samples,
        "personal_words": words,
        "threshold": user.get("threshold", get_settings().default_threshold),
        "milestone": target,
        "fraction": round((learned - previous) / (target - previous), 3),
    }
