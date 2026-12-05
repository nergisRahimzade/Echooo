"""Personal-voice routes for the C4 voice picker: POST /voices/design, POST/GET /voices/personal.

Shapes follow frontend/lib/personalVoice/api.ts. ElevenLabs is an httpx.MockTransport.
"""

import json

import httpx
import pytest

from tests.test_approval_rules import new_user

from app.services import voices

DESC = "A warm, calm adult voice with a soft tone"
PREVIEW = {"generated_voice_id": "gen-1", "audio_base_64": "AAAA", "media_type": "audio/mpeg",
           "duration_secs": 2.5, "language": "en"}


@pytest.fixture
def el(monkeypatch):
    """Fake ElevenLabs Voice Design. Set el.reply to change the answer; el.calls records requests."""
    from app.config import get_settings

    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-eleven")
    get_settings.cache_clear()

    class Fake:
        calls: list = []
        reply = None

    fake = Fake()
    fake.calls = []

    def handler(request):
        fake.calls.append(request)
        if fake.reply is not None:
            return fake.reply(request)
        if request.url.path == "/v1/text-to-voice/design":
            return httpx.Response(200, json={"previews": [PREVIEW], "text": "Sample text."})
        if request.url.path == "/v1/text-to-voice":
            return httpx.Response(200, json={"voice_id": "el-secret-id"})
        return httpx.Response(404)

    real = httpx.AsyncClient
    monkeypatch.setattr(voices.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler)))
    return fake


def save(client, auth, **over):
    body = {"voice_name": "Ayse's voice", "voice_description": DESC, "generated_voice_id": "gen-1", **over}
    return client.post("/voices/personal", json=body, headers=auth)


def test_design_returns_previews_and_sends_only_the_description(client, fake_db, el):
    _, auth = new_user(client, fake_db, "Ayse")
    res = client.post("/voices/design", json={"voice_description": DESC}, headers=auth)
    assert res.status_code == 200
    assert res.headers["cache-control"] == "no-store"
    assert res.json() == {"previews": [{k: PREVIEW[k] for k in ("generated_voice_id", "audio_base_64",
                                                                 "media_type", "duration_secs")}],
                          "text": "Sample text."}
    assert json.loads(el.calls[0].content) == {"voice_description": DESC, "auto_generate_text": True}


def test_description_length_is_20_to_1000(client, fake_db, el):
    _, auth = new_user(client, fake_db, "Ayse")
    for bad in ("too short", "x" * 1001, " " * 25):
        assert client.post("/voices/design", json={"voice_description": bad}, headers=auth).status_code == 422
    assert save(client, auth, voice_description="short").status_code == 422
    assert el.calls == []


def test_user_id_in_body_is_rejected(client, fake_db, el):
    _, auth = new_user(client, fake_db, "Ayse")
    assert client.post("/voices/design", json={"voice_description": DESC, "user_id": "x"},
                       headers=auth).status_code == 422
    assert save(client, auth, owner_user_id="someone-else").status_code == 422
    assert el.calls == []


def test_no_token_is_401_on_every_route(client, el):
    assert client.post("/voices/design", json={"voice_description": DESC}).status_code == 401
    assert save(client, {}).status_code == 401
    assert client.get("/voices/personal").status_code == 401
    assert el.calls == []


def test_save_then_get_returns_the_callers_ready_voice_without_the_elevenlabs_id(client, fake_db, el):
    uid, auth = new_user(client, fake_db, "Ayse")
    res = save(client, auth)
    assert res.status_code == 200 and res.json()["status"] == "ready"
    assert res.headers["cache-control"] == "no-store"
    assert "el-secret-id" not in res.text
    got = client.get("/voices/personal", headers=auth)
    assert got.status_code == 200 and got.json() == res.json()
    assert "el-secret-id" not in got.text
    assert json.loads(el.calls[0].content) == {"voice_name": "Ayse's voice", "voice_description": DESC,
                                               "generated_voice_id": "gen-1"}


def test_no_voice_yet_is_404_and_another_users_voice_is_never_returned(client, fake_db, el):
    _, auth_a = new_user(client, fake_db, "Ayse")
    _, auth_b = new_user(client, fake_db, "Bora")
    assert save(client, auth_a).status_code == 200
    res = client.get("/voices/personal", headers=auth_b)
    assert res.status_code == 404 and res.json()["detail"] == "no_personal_voice"


def test_elevenlabs_failure_is_502_and_nothing_ready_is_stored(client, fake_db, el):
    _, auth = new_user(client, fake_db, "Ayse")
    el.reply = lambda r: httpx.Response(500, text="boom")
    res = client.post("/voices/design", json={"voice_description": DESC}, headers=auth)
    assert res.status_code == 502 and res.json()["detail"] == "voice_service_failed"
    res = save(client, auth)
    assert res.status_code == 502 and res.json()["detail"] == "voice_service_failed"
    assert client.get("/voices/personal", headers=auth).status_code == 404


def test_malformed_design_answer_is_502(client, fake_db, el):
    _, auth = new_user(client, fake_db, "Ayse")
    el.reply = lambda r: httpx.Response(200, json={"previews": [{"audio_base_64": "AAAA"}]})
    res = client.post("/voices/design", json={"voice_description": DESC}, headers=auth)
    assert res.status_code == 502 and res.json()["detail"] == "voice_service_failed"


def test_no_elevenlabs_key_is_503_without_calling_out(client, fake_db, el, monkeypatch):
    from app.config import get_settings

    _, auth = new_user(client, fake_db, "Ayse")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "")
    get_settings.cache_clear()
    res = client.post("/voices/design", json={"voice_description": DESC}, headers=auth)
    assert res.status_code == 503 and res.json()["detail"] == "voice_service_unconfigured"
    assert save(client, auth).status_code == 503
    assert el.calls == []
