"""The voices a user can pick for Echo to speak with (all American English accents).

Adults are ElevenLabs default voices, which every plan can use through the API.
The girl and boy voices are the account's own voices (ElevenLabs Voice Design), configured with
ELEVENLABS_VOICE_GIRL / ELEVENLABS_VOICE_BOY; until then they are simply not offered.
"""

from dataclasses import dataclass
from typing import Literal

from app.config import get_settings

Kind = Literal["woman", "man", "girl", "boy"]


@dataclass(frozen=True)
class Voice:
    id: str  # Echo's own name for the voice (stored on the user)
    name: str
    kind: Kind
    style: str  # short description key, translated by the frontend (settings.voiceStyles.*)
    elevenlabs_id: str | None


ADULT_VOICES = [
    Voice("jessica", "Jessica", "woman", "bright", "cgSgspJ2msm6clMCkdW9"),
    Voice("sarah", "Sarah", "woman", "calm", "EXAVITQu4vr4xnSDxMaL"),
    Voice("will", "Will", "man", "friendly", "bIHbv24MWmeRgasZH58o"),
    Voice("chris", "Chris", "man", "relaxed", "iP95p4xoKVk53GoZ742B"),
]


def all_voices() -> list[Voice]:
    """Every voice Echo knows, including child voices that are not set up yet."""
    s = get_settings()
    return [
        *ADULT_VOICES,
        Voice("girl", "Lily", "girl", "cheerful", s.elevenlabs_voice_girl or None),
        Voice("boy", "Max", "boy", "cheerful", s.elevenlabs_voice_boy or None),
    ]


def available() -> list[Voice]:
    return [v for v in all_voices() if v.elevenlabs_id]


def get(voice_id: str | None) -> Voice:
    """The chosen voice, or the default when none was chosen / it is no longer available."""
    voices = {v.id: v for v in available()}
    return voices.get(voice_id or "") or voices.get(get_settings().default_voice) or ADULT_VOICES[0]


def is_available(voice_id: str) -> bool:
    return any(v.id == voice_id for v in available())


# --- Personal voices (Echo v2, B2 / S2.2) -------------------------------------------------
# A user's own voice, made with ElevenLabs Voice Design. Two steps, per the ElevenLabs API reference:
#   1. POST /v1/text-to-voice/design  {voice_description, ...} -> previews[].generated_voice_id
#   2. POST /v1/text-to-voice         {voice_name, voice_description, generated_voice_id} -> voice_id
# Each personal voice is a `voices` document: voice_id (Echo's id), owner_user_id,
# elevenlabs_voice_id, status ("pending" -> "ready" | "failed"; later "deleted" / "delete_failed").
# Only get_owned_voice() hands one out, and only to its owner, only when ready.

import logging
from datetime import UTC, datetime

import httpx
from bson import ObjectId

from app.services import elevenlabs

logger = logging.getLogger("echo.voices")

ELEVENLABS_API = "https://api.elevenlabs.io/v1"
READY = "ready"


class VoiceDesignError(RuntimeError):
    """ElevenLabs could not design or create the voice (or no API key is set)."""


async def _post(path: str, body: dict, client: httpx.AsyncClient | None) -> dict:
    key = get_settings().elevenlabs_api_key
    if not key:
        raise VoiceDesignError("ELEVENLABS_API_KEY is not set")
    own = client is None
    client = client or httpx.AsyncClient(timeout=60)
    try:
        res = await client.post(f"{ELEVENLABS_API}{path}", headers={"xi-api-key": key}, json=body)
    except httpx.HTTPError as exc:
        raise VoiceDesignError(f"ElevenLabs request failed: {type(exc).__name__}") from exc
    finally:
        if own:
            await client.aclose()
    if res.status_code != 200:
        elevenlabs.note_response(res)
        raise VoiceDesignError(f"ElevenLabs error {res.status_code}")
    return res.json()


async def design_voice_previews(voice_description: str, client: httpx.AsyncClient | None = None) -> dict:
    """Step 1: preview voices for a description. ElevenLabs writes the preview text itself
    (auto_generate_text), so no participant sentence is sent. Returns {"previews": [...], "text"}."""
    return await _post(
        "/text-to-voice/design", {"voice_description": voice_description, "auto_generate_text": True}, client
    )


async def create_personal_voice(
    db,
    owner_user_id: str,
    voice_name: str,
    voice_description: str,
    generated_voice_id: str,
    client: httpx.AsyncClient | None = None,
) -> dict:
    """Step 2: turn a chosen preview into a permanent voice owned by `owner_user_id`.

    The voices document is written as "pending" first, so a failure is recorded ("failed")
    rather than lost. Raises VoiceDesignError on failure.
    """
    now = datetime.now(UTC)
    doc = {
        "voice_id": str(ObjectId()),
        "owner_user_id": owner_user_id,
        "elevenlabs_voice_id": None,
        "status": "pending",
        "created_at": now,
        "updated_at": now,
    }
    await db.voices.insert_one(doc)
    try:
        created = await _post(
            "/text-to-voice",
            {"voice_name": voice_name, "voice_description": voice_description, "generated_voice_id": generated_voice_id},
            client,
        )
        elevenlabs_voice_id = created["voice_id"]
    except (VoiceDesignError, KeyError, ValueError) as exc:
        await db.voices.update_one(
            {"voice_id": doc["voice_id"]}, {"$set": {"status": "failed", "updated_at": datetime.now(UTC)}}
        )
        logger.warning("Personal voice %s could not be created: %s", doc["voice_id"], exc)
        raise exc if isinstance(exc, VoiceDesignError) else VoiceDesignError("Unexpected ElevenLabs response")
    update = {"elevenlabs_voice_id": elevenlabs_voice_id, "status": READY, "updated_at": datetime.now(UTC)}
    await db.voices.update_one({"voice_id": doc["voice_id"]}, {"$set": update})
    doc.update(update)
    doc.pop("_id", None)
    return doc


async def get_owned_voice(db, user_id: str) -> dict | None:
    """The user's own ready voice (newest), or None. Never another user's, never a non-ready one."""
    return await db.voices.find_one(
        {"owner_user_id": user_id, "status": READY}, {"_id": 0}, sort=[("created_at", -1)]
    )


async def delete_elevenlabs_voice(elevenlabs_voice_id: str, client: httpx.AsyncClient | None = None) -> bool:
    """DELETE /v1/voices/{voice_id} (ElevenLabs API reference): 200 {"status": "ok"} on success.
    Returns False on any failure (no key, network error, non-200, or a status other than "ok")."""
    key = get_settings().elevenlabs_api_key
    if not key:
        return False
    own = client is None
    client = client or httpx.AsyncClient(timeout=30)
    try:
        res = await client.delete(f"{ELEVENLABS_API}/voices/{elevenlabs_voice_id}", headers={"xi-api-key": key})
    except httpx.HTTPError as exc:
        logger.warning("ElevenLabs voice delete failed: %s", type(exc).__name__)
        return False
    finally:
        if own:
            await client.aclose()
    try:
        ok = res.status_code == 200 and res.json().get("status") == "ok"
    except ValueError:
        ok = False
    if not ok:
        elevenlabs.note_response(res)
        logger.warning("ElevenLabs voice delete failed with HTTP %d", res.status_code)
    return ok
