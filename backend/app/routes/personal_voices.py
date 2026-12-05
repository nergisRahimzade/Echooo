"""Personal-voice routes for the voice picker (C4), on top of the B2 service (services/voices.py).

The request and response shapes match the frontend adapter, frontend/lib/personalVoice/api.ts:
  POST /voices/design    {voice_description}                                -> {previews, text}
  POST /voices/personal  {voice_name, voice_description, generated_voice_id} -> {voice_id, status}
  GET  /voices/personal                                                     -> {voice_id, status}

The caller always comes from the Bearer token (B1), never from the body. The ElevenLabs voice id
is never returned. Errors (in "detail"): 503 voice_service_unconfigured (no ElevenLabs key),
502 voice_service_failed (ElevenLabs failed), 404 no_personal_voice (a normal state).
"""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.auth import current_user_id
from app.config import get_settings
from app.db import get_db
from app.services import voices

router = APIRouter(tags=["voice"])

NO_STORE = {"Cache-Control": "no-store"}


def _stripped(v: str) -> str:
    v = v.strip()
    if not v:
        raise ValueError("must not be blank")
    return v


class DesignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # ElevenLabs Voice Design accepts a 20-1000 character description.
    voice_description: str = Field(min_length=20, max_length=1000)

    @field_validator("voice_description")
    @classmethod
    def tidy(cls, v: str) -> str:
        return _stripped(v)


class PreviewOut(BaseModel):
    generated_voice_id: str
    audio_base_64: str
    media_type: str
    duration_secs: float


class DesignOut(BaseModel):
    previews: list[PreviewOut]
    text: str


class PersonalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    voice_name: str = Field(min_length=1, max_length=100)
    voice_description: str = Field(min_length=20, max_length=1000)
    generated_voice_id: str = Field(min_length=1, max_length=200)

    @field_validator("voice_name", "voice_description", "generated_voice_id")
    @classmethod
    def tidy(cls, v: str) -> str:
        return _stripped(v)


class PersonalOut(BaseModel):
    voice_id: str
    status: str


def _require_key() -> None:
    if not get_settings().elevenlabs_api_key:
        raise HTTPException(status_code=503, detail="voice_service_unconfigured")


@router.post("/voices/design", response_model=DesignOut)
async def design_voice(body: DesignIn, _caller: str = Depends(current_user_id)):
    """Preview voices for a description. ElevenLabs writes the sample sentence itself."""
    _require_key()
    try:
        result = await voices.design_voice_previews(body.voice_description)
        out = DesignOut(
            previews=[
                PreviewOut(
                    generated_voice_id=p["generated_voice_id"],
                    audio_base_64=p["audio_base_64"],
                    media_type=p.get("media_type", "audio/mpeg"),
                    duration_secs=p.get("duration_secs", 0.0),
                )
                for p in result.get("previews", [])
            ],
            text=result.get("text", ""),
        )
    except (voices.VoiceDesignError, KeyError, TypeError, ValueError):
        raise HTTPException(status_code=502, detail="voice_service_failed") from None
    return _no_store(out)


@router.post("/voices/personal", response_model=PersonalOut)
async def save_personal_voice(body: PersonalIn, caller_id: str = Depends(current_user_id)):
    """Turn the chosen preview into the caller's own voice. 200 only when it is ready."""
    _require_key()
    try:
        voice = await voices.create_personal_voice(
            get_db(), caller_id, body.voice_name, body.voice_description, body.generated_voice_id
        )
    except voices.VoiceDesignError:
        raise HTTPException(status_code=502, detail="voice_service_failed") from None
    return _no_store(PersonalOut(voice_id=voice["voice_id"], status=voice["status"]))


@router.get("/voices/personal", response_model=PersonalOut)
async def get_personal_voice(caller_id: str = Depends(current_user_id)):
    """The caller's own ready voice, or 404 no_personal_voice."""
    voice = await voices.get_owned_voice(get_db(), caller_id)
    if voice is None:
        raise HTTPException(status_code=404, detail="no_personal_voice", headers=NO_STORE)
    return _no_store(PersonalOut(voice_id=voice["voice_id"], status=voice["status"]))


def _no_store(model: BaseModel) -> JSONResponse:
    return JSONResponse(model.model_dump(), headers=NO_STORE)
