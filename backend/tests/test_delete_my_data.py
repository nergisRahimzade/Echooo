"""B8: delete my data removes the voice, cached audio, error counts, versions, approvals and traces.

ElevenLabs (voice delete and text-to-speech) is an httpx.MockTransport; DELETE /v1/voices/{id}
answers {"status": "ok"} as in the ElevenLabs API reference.
"""

import asyncio
from datetime import UTC, datetime

import httpx
import pytest

from app.services import sentence_versions as sv
from app.services import tts
from app.services.traces import record_trace_fields


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def eleven(monkeypatch):
    """Fake ElevenLabs. state["delete_ok"] decides how voice deletes answer."""
    from app.config import get_settings

    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-eleven")
    get_settings.cache_clear()
    state = {"delete_ok": True, "deletes": []}

    def handler(request):
        if request.url.host != "api.elevenlabs.io":
            return httpx.Response(503)
        if request.method == "DELETE":
            state["deletes"].append(request.url.path)
            return httpx.Response(200, json={"status": "ok"}) if state["delete_ok"] else httpx.Response(500, text="no")
        return httpx.Response(200, content=b"ID3fake")

    real = httpx.AsyncClient
    fake = lambda **kw: real(transport=httpx.MockTransport(handler))  # noqa: E731
    monkeypatch.setattr(tts.httpx, "AsyncClient", fake)  # same httpx module for services/voices.py
    return state


def user_with_everything(client, fake_db, name="A"):
    body = client.post("/users", json={"name": name, "main_language": "tr", "consent": True}).json()
    uid, auth = body["user_id"], {"Authorization": f"Bearer {body['token']}"}
    run(fake_db.voices.insert_one({"voice_id": f"v-{name}", "owner_user_id": uid, "elevenlabs_voice_id": f"el-{name}",
                                   "status": "ready", "created_at": datetime.now(UTC)}))
    run(fake_db.confusion_counts.insert_one({"user_id": uid, "p": "AA", "q": "AH", "count": 2}))
    v1 = run(sv.create_first_version(fake_db, f"s-{name}", uid, f"Su istiyorum {name}."))
    run(fake_db.approvals.insert_one({"version_id": v1["version_id"], "user_id": uid, "action": "confirm",
                                      "at": datetime.now(UTC)}))
    run(record_trace_fields(f"s-{name}", user_id=uid, version_id=v1["version_id"], confirmed=True))
    client.post("/tts", json={"text": v1["text"], "language": "tr"})  # leaves cached stock-voice audio
    assert tts.cache_path(v1["text"], "tr", "cgSgspJ2msm6clMCkdW9").exists()
    return uid, auth, v1


def test_delete_removes_voice_audio_counts_versions_approvals_traces(client, fake_db, eleven):
    uid, auth, v1 = user_with_everything(client, fake_db, "A")
    b_uid, _, b_v1 = user_with_everything(client, fake_db, "B")

    res = client.delete(f"/users/{uid}/data", headers=auth)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["voices"] == {"deleted": 1, "delete_failed": 0}
    for name in ("confusion_counts", "sentence_versions", "approvals", "traces"):
        assert body["deleted"][name] == 1, name
        assert run(fake_db[name].count_documents({"user_id": uid})) == 0, name
    assert body["cached_audio_removed"] >= 1
    assert not tts.cache_path(v1["text"], "tr", "cgSgspJ2msm6clMCkdW9").exists()
    assert eleven["deletes"] == ["/v1/voices/el-A"]
    assert run(fake_db.voices.find_one({"voice_id": "v-A"}))["status"] == "deleted"
    # B is untouched.
    assert run(fake_db.voices.find_one({"voice_id": "v-B"}))["status"] == "ready"
    for name in ("confusion_counts", "sentence_versions", "approvals", "traces"):
        assert run(fake_db[name].count_documents({"user_id": b_uid})) == 1, name
    assert tts.cache_path(b_v1["text"], "tr", "cgSgspJ2msm6clMCkdW9").exists()


def test_elevenlabs_delete_failure_is_reported_honestly(client, fake_db, eleven):
    uid, auth, _ = user_with_everything(client, fake_db, "A")
    eleven["delete_ok"] = False
    body = client.delete(f"/users/{uid}/data", headers=auth).json()
    assert body["voices"] == {"deleted": 0, "delete_failed": 1}
    voice = run(fake_db.voices.find_one({"voice_id": "v-A"}))
    assert voice["status"] == "delete_failed"  # still at ElevenLabs; never "ready", so never played
    assert run(fake_db.sentence_versions.count_documents({"user_id": uid})) == 0  # the rest is still deleted


def test_someone_elses_token_cannot_delete(client, fake_db, eleven):
    uid, _, _ = user_with_everything(client, fake_db, "A")
    _, b_auth, _ = user_with_everything(client, fake_db, "B")
    assert client.delete(f"/users/{uid}/data", headers=b_auth).status_code == 401
    assert eleven["deletes"] == []
    assert run(fake_db.voices.find_one({"voice_id": "v-A"}))["status"] == "ready"
