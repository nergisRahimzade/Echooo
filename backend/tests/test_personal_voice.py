"""B2 (S2.2): personal voices made with ElevenLabs Voice Design, owned by exactly one user.

ElevenLabs is replaced by an httpx.MockTransport that records each request; the field names it
checks are the ones in the ElevenLabs API reference (text-to-voice/design, text-to-voice).
"""

import asyncio
import json

import httpx
import pytest

from app.db import ensure_schema
from app.services import voices
from app.services.voices import (
    VoiceDesignError,
    create_personal_voice,
    design_voice_previews,
    get_owned_voice,
)


def fake_elevenlabs(handler):
    calls = []

    def record(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request)

    return httpx.AsyncClient(transport=httpx.MockTransport(record)), calls


def ok_create(request):
    return httpx.Response(200, json={"voice_id": "el-voice-123", "name": "Ayşe's voice"})


def test_design_sends_voice_description_and_returns_previews():
    def handler(request):
        return httpx.Response(200, json={
            "previews": [{"audio_base_64": "AAA", "generated_voice_id": "gen-1", "media_type": "audio/mpeg",
                          "duration_secs": 2.5, "language": "en"}],
            "text": "preview text",
        })

    client, calls = fake_elevenlabs(handler)
    previews = asyncio.run(design_voice_previews("A warm, calm adult voice", client=client))
    assert previews["previews"][0]["generated_voice_id"] == "gen-1"
    req = calls[0]
    assert req.method == "POST" and req.url.path == "/v1/text-to-voice/design"
    assert req.headers["xi-api-key"] == "test-elevenlabs"
    body = json.loads(req.content)
    assert body["voice_description"] == "A warm, calm adult voice"
    assert body["auto_generate_text"] is True  # no user text is sent to ElevenLabs


def test_create_calls_text_to_voice_and_stores_a_ready_voice(fake_db):
    client, calls = fake_elevenlabs(ok_create)
    voice = asyncio.run(create_personal_voice(fake_db, "user-a", "Ayşe's voice", "A warm voice", "gen-1",
                                              client=client))
    req = calls[0]
    assert req.method == "POST" and req.url.path == "/v1/text-to-voice"
    assert json.loads(req.content) == {
        "voice_name": "Ayşe's voice", "voice_description": "A warm voice", "generated_voice_id": "gen-1",
    }
    assert voice["owner_user_id"] == "user-a"
    assert voice["elevenlabs_voice_id"] == "el-voice-123"
    assert voice["status"] == "ready"
    stored = asyncio.run(fake_db.voices.find_one({"voice_id": voice["voice_id"]}))
    assert stored["status"] == "ready" and stored["owner_user_id"] == "user-a"


def test_elevenlabs_failure_leaves_a_failed_voice_and_no_ready_one(fake_db):
    client, _ = fake_elevenlabs(lambda r: httpx.Response(422, json={"detail": "bad"}))
    with pytest.raises(VoiceDesignError):
        asyncio.run(create_personal_voice(fake_db, "user-a", "n", "d", "gen-1", client=client))
    assert asyncio.run(fake_db.voices.find_one({"owner_user_id": "user-a"}))["status"] == "failed"
    assert asyncio.run(get_owned_voice(fake_db, "user-a")) is None


def test_get_owned_voice_returns_only_this_owners_ready_voice(fake_db):
    client, _ = fake_elevenlabs(ok_create)
    mine = asyncio.run(create_personal_voice(fake_db, "user-a", "n", "d", "gen-1", client=client))
    # Another user's voice, and voices that are not ready, are never returned for user-a.
    asyncio.run(fake_db.voices.insert_many([
        {"voice_id": "v-b", "owner_user_id": "user-b", "elevenlabs_voice_id": "el-b", "status": "ready"},
        {"voice_id": "v-del", "owner_user_id": "user-c", "elevenlabs_voice_id": "el-c", "status": "deleted"},
        {"voice_id": "v-pend", "owner_user_id": "user-c", "elevenlabs_voice_id": None, "status": "pending"},
    ]))
    assert asyncio.run(get_owned_voice(fake_db, "user-a"))["voice_id"] == mine["voice_id"]
    assert asyncio.run(get_owned_voice(fake_db, "user-b"))["elevenlabs_voice_id"] == "el-b"
    assert asyncio.run(get_owned_voice(fake_db, "user-c")) is None  # deleted and pending don't count
    assert asyncio.run(get_owned_voice(fake_db, "nobody")) is None


def test_no_api_key_means_no_voice_design(monkeypatch, fake_db):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "")
    from app.config import get_settings

    get_settings.cache_clear()
    with pytest.raises(VoiceDesignError):
        asyncio.run(create_personal_voice(fake_db, "user-a", "n", "d", "gen-1"))


def test_voices_collection_and_indexes_exist(fake_db):
    asyncio.run(ensure_schema(fake_db))
    cursor = fake_db.voices.list_indexes()

    async def names():
        return {i["name"]: i async for i in cursor}

    idx = asyncio.run(names())
    assert idx["voice_id_1"].get("unique") is True
    assert "owner_user_id_1_status_1" in idx


def test_stock_voices_are_unchanged():
    assert [v.id for v in voices.ADULT_VOICES] == ["jessica", "sarah", "will", "chris"]
