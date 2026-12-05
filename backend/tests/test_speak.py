"""B5 (S3.3): the POST /speak contract, /tts limited to built-in voices, /feedback v1 parity."""

import httpx

from tests.test_approval_rules import act, ayse, eleven, new_sentence, new_user, speak  # noqa: F401

from app.services import tts


def test_speak_uses_the_owners_voice_and_stored_text(client, eleven, ayse):  # noqa: F811
    uid, auth, sid, v1 = ayse
    act(client, auth, sid, "confirm", v1["version_id"])
    res = speak(client, auth, sid, v1["version_id"])
    assert res.status_code == 200 and res.headers["content-type"] == "audio/mpeg"
    assert res.headers["cache-control"] == "no-store"
    assert eleven[0].url.path.endswith("/text-to-speech/el-ayse")


def test_text_or_voice_in_body_is_400(client, eleven, ayse):  # noqa: F811
    uid, auth, sid, v1 = ayse
    act(client, auth, sid, "confirm", v1["version_id"])
    for extra in ({"text": "something else"}, {"voice": "jessica"}, {"voice_id": "el-other"}):
        body = {"sentence_id": sid, "version_id": v1["version_id"], **extra}
        assert client.post("/speak", json=body, headers=auth).status_code == 400, extra
    assert client.post("/speak", json={"sentence_id": sid}, headers=auth).status_code == 400
    assert eleven == []


def test_no_token_is_401(client, ayse):  # noqa: F811
    uid, auth, sid, v1 = ayse
    assert client.post("/speak", json={"sentence_id": sid, "version_id": v1["version_id"]}).status_code == 401


def test_version_of_another_sentence_is_403(client, fake_db, eleven, ayse):  # noqa: F811
    uid, auth, sid, v1 = ayse
    other_sid, other_v1 = new_sentence(fake_db, uid, "Merhaba.")
    act(client, auth, other_sid, "confirm", other_v1["version_id"])
    res = speak(client, auth, sid, other_v1["version_id"])
    assert res.status_code == 403 and res.json()["detail"] == "version_not_found"


def test_elevenlabs_failure_is_502_without_stock_fallback(client, monkeypatch, ayse):  # noqa: F811
    from app.config import get_settings

    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-eleven")
    get_settings.cache_clear()
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(500, text="boom")

    real = httpx.AsyncClient
    monkeypatch.setattr(tts.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler)))
    uid, auth, sid, v1 = ayse
    act(client, auth, sid, "confirm", v1["version_id"])
    res = speak(client, auth, sid, v1["version_id"])
    assert res.status_code == 502 and res.json()["detail"] == "voice_service_failed"
    assert len(calls) == 1 and calls[0].url.path.endswith("/el-ayse")  # no retry with a stock voice


def test_personal_audio_is_never_cached_on_the_server(client, eleven, ayse):  # noqa: F811
    uid, auth, sid, v1 = ayse
    act(client, auth, sid, "confirm", v1["version_id"])
    speak(client, auth, sid, v1["version_id"])
    speak(client, auth, sid, v1["version_id"])
    assert len(eleven) == 2  # each play goes to ElevenLabs; no copy kept in uploads/tts-cache
    assert not tts.cache_path("Su istiyorum.", "tr", "el-ayse").exists()


def test_tts_refuses_a_personal_voice(client, eleven, ayse):  # noqa: F811
    for voice in ("v-Ayse", "el-ayse"):
        assert client.post("/tts", json={"text": "Hi", "language": "en", "voice": voice}).status_code == 422
    assert eleven == []


def test_feedback_without_a_personal_voice_keeps_v1_behaviour(client, fake_db):
    uid, auth = new_user(client, fake_db, "NoVoice")
    sid, _ = new_sentence(fake_db, uid)
    res = client.post("/feedback", json={"utterance_id": sid, "verdict": "up", "final_text": "Su."}, headers=auth)
    assert res.json()["next_action"] == "speak"
