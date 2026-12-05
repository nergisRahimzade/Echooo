"""NOISE_CLEANUP=isolator: ElevenLabs Voice Isolator as the noise clean-up (the H arm after Wiener).

POST https://api.elevenlabs.io/v1/audio-isolation, multipart field "audio", header xi-api-key;
the answer is the isolated speech as audio bytes (mp3). See the ElevenLabs API reference
("Audio Isolation").

Same contract as the Wiener arm: the cleaned copy is only an EXTRA guess for Whisper. Any failure
(no key, out of credits, network, non-200, empty answer) returns None and the original recording
carries on alone. Recordings are never logged.
"""

from __future__ import annotations

import logging
from pathlib import Path

import httpx

from app.config import get_settings
from app.services import elevenlabs

logger = logging.getLogger("echo.noise_isolator")

ISOLATION_URL = "https://api.elevenlabs.io/v1/audio-isolation"
TIMEOUT_SECONDS = 30


class IsolatorError(RuntimeError):
    """The Voice Isolator could not clean this recording."""


async def isolate(wav_path: Path, client: httpx.AsyncClient | None = None) -> bytes:
    """Send one recording to the Voice Isolator; return the cleaned audio bytes. Raises IsolatorError."""
    key = get_settings().elevenlabs_api_key
    if not key:
        raise IsolatorError("no_key")
    if elevenlabs.out_of_credits():
        raise IsolatorError("out_of_credits")
    own = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT_SECONDS)
    try:
        res = await client.post(
            ISOLATION_URL,
            headers={"xi-api-key": key},
            files={"audio": (wav_path.name, wav_path.read_bytes(), "audio/wav")},
        )
    except httpx.HTTPError as exc:
        raise IsolatorError(type(exc).__name__) from exc
    finally:
        if own:
            await client.aclose()
    if res.status_code != 200:
        elevenlabs.note_response(res)
        raise IsolatorError(f"http_{res.status_code}")
    if not res.content:
        raise IsolatorError("empty_audio")
    return res.content
