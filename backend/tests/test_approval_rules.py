"""B6 Six tests: the backend plays only the exact version its owner approved, in a voice that owner owns.

Line numbers refer to app/routes/sentences.py (POST /speak) and app/routes/feedback.py:
  sentences.py:142  /speak takes only {sentence_id, version_id}
  sentences.py:148  check 1 not_owner           (caller owns the sentence)
  sentences.py:151  check 2 version_not_found   (version belongs to the sentence)
  sentences.py:153  check 3 not_latest_version  (only the latest version)
  sentences.py:156  check 4 not_confirmed       (caller's latest approval is "confirm")
  sentences.py:159  check 5 no_owned_voice      (caller owns a ready voice)
  sentences.py:170  audio in the caller's own voice, Cache-Control: no-store
  feedback.py:75    /feedback never answers "speak" for helper final_text / auto with a personal voice
ElevenLabs is a recording fake: every test also checks whether any audio was generated at all.
"""

import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest
from bson import ObjectId

from app.services import sentence_versions as sv
from app.services import tts


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def eleven(monkeypatch):
    """Fake ElevenLabs text-to-speech: records every request, answers with fake mp3 bytes."""
    from app.config import get_settings

    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-eleven")
    get_settings.cache_clear()
    calls = []

    def handler(request):
        if request.url.host != "api.elevenlabs.io":  # other services (e.g. embeddings) are not recorded
            return httpx.Response(503)
        calls.append(request)
        return httpx.Response(200, content=b"ID3personal")

    real = httpx.AsyncClient
    monkeypatch.setattr(tts.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler)))
    return calls


def new_user(client, fake_db, name, voice_el_id=None):
    body = client.post("/users", json={"name": name, "main_language": "tr", "consent": True}).json()
    if voice_el_id:
        run(fake_db.voices.insert_one({"voice_id": f"v-{name}", "owner_user_id": body["user_id"],
                                       "elevenlabs_voice_id": voice_el_id, "status": "ready",
                                       "created_at": datetime.now(UTC)}))
    return body["user_id"], {"Authorization": f"Bearer {body['token']}"}


def new_sentence(fake_db, user_id, text="Su istiyorum.", action="check"):
    """A recognised sentence as /translate leaves it: an utterance plus version 1."""
    oid = ObjectId()
    run(fake_db.utterances.insert_one({"_id": oid, "user_id": user_id, "session_id": "s", "speaker": "user",
                                       "sentence": text, "language": "tr", "status": "pending",
                                       "action": action, "attempt": 1, "created_at": datetime.now(UTC)}))
    return str(oid), run(sv.create_first_version(fake_db, str(oid), user_id, text))


def speak(client, auth, sentence_id, version_id):
    return client.post("/speak", json={"sentence_id": sentence_id, "version_id": version_id}, headers=auth)


def act(client, auth, sentence_id, action, version_id):
    res = client.post(f"/sentences/{sentence_id}/{action}", json={"version_id": version_id}, headers=auth)
    assert res.status_code == 200, res.text


@pytest.fixture
def ayse(client, fake_db):
    uid, auth = new_user(client, fake_db, "Ayse", voice_el_id="el-ayse")
    sid, v1 = new_sentence(fake_db, uid)
    return uid, auth, sid, v1


def test_unapproved_version_gets_no_audio(client, eleven, ayse):
    # sentences.py:156 (check 4): a version nobody confirmed is refused; nothing is synthesised.
    uid, auth, sid, v1 = ayse
    res = speak(client, auth, sid, v1["version_id"])
    assert res.status_code == 403 and res.json()["detail"] == "not_confirmed"
    assert eleven == []


def test_rejected_or_cancelled_gets_no_audio(client, eleven, ayse):
    # sentences.py:156 (check 4): the LATEST approval counts, so cancel (the rejection) wins,
    # whether it is the only approval or comes after a confirm.
    uid, auth, sid, v1 = ayse
    act(client, auth, sid, "cancel", v1["version_id"])
    assert speak(client, auth, sid, v1["version_id"]).json()["detail"] == "not_confirmed"
    act(client, auth, sid, "confirm", v1["version_id"])
    act(client, auth, sid, "cancel", v1["version_id"])
    res = speak(client, auth, sid, v1["version_id"])
    assert res.status_code == 403 and res.json()["detail"] == "not_confirmed"
    assert eleven == []


def test_edit_after_approval_must_be_reapproved(client, eleven, ayse):
    # sentences.py:153 (check 3) and :156 (check 4): confirming v1 plays v1 (:170); after an edit,
    # v1 is no longer the latest and the new v2 is not confirmed, until the user confirms v2.
    uid, auth, sid, v1 = ayse
    act(client, auth, sid, "confirm", v1["version_id"])
    ok = speak(client, auth, sid, v1["version_id"])
    assert ok.status_code == 200 and ok.content == b"ID3personal"
    assert ok.headers["cache-control"] == "no-store"
    v2 = client.post(f"/sentences/{sid}/fix", json={"text": "Çay istiyorum."}, headers=auth).json()
    assert speak(client, auth, sid, v1["version_id"]).json()["detail"] == "not_latest_version"
    assert speak(client, auth, sid, v2["version_id"]).json()["detail"] == "not_confirmed"
    assert len(eleven) == 1  # only the one approved play reached ElevenLabs
    act(client, auth, sid, "confirm", v2["version_id"])
    assert speak(client, auth, sid, v2["version_id"]).status_code == 200
    assert json.loads(eleven[-1].content)["text"] == "Çay istiyorum."  # stored text of v2, not v1


def test_another_user_cannot_use_this_voice(client, fake_db, eleven, ayse):
    # sentences.py:148 (check 1): B cannot play Ayşe's sentence (and so not her voice);
    # sentences.py:159 (check 5): B's own confirmed sentence gets no_owned_voice, never Ayşe's voice.
    uid, auth, sid, v1 = ayse
    act(client, auth, sid, "confirm", v1["version_id"])
    b_uid, b_auth = new_user(client, fake_db, "B")
    res = speak(client, b_auth, sid, v1["version_id"])
    assert res.status_code == 403 and res.json()["detail"] == "not_owner"
    b_sid, b_v1 = new_sentence(fake_db, b_uid, "Merhaba.")
    act(client, b_auth, b_sid, "confirm", b_v1["version_id"])
    res = speak(client, b_auth, b_sid, b_v1["version_id"])
    assert res.status_code == 403 and res.json()["detail"] == "no_owned_voice"
    assert eleven == []  # el-ayse was never used for B


def test_unconfirmed_helper_fix_gets_no_personal_audio(client, eleven, ayse):
    # sentences.py:153 (check 3) and :156 (check 4): a helper's fix is a new version; until the user
    # confirms it, neither the helper's text nor the older confirmed version can play.
    uid, auth, sid, v1 = ayse
    act(client, auth, sid, "confirm", v1["version_id"])
    helper_v = client.post(f"/sentences/{sid}/fix", json={"text": "Kahve istiyorum.", "author": "helper"},
                           headers=auth).json()
    assert helper_v["author"] == "helper"
    assert speak(client, auth, sid, helper_v["version_id"]).json()["detail"] == "not_confirmed"
    assert speak(client, auth, sid, v1["version_id"]).json()["detail"] == "not_latest_version"
    assert eleven == []


def test_auto_or_helper_final_text_gets_no_personal_audio(client, fake_db, eleven, ayse):
    # feedback.py:75: with a personal voice, helper final_text and auto-approval never answer "speak";
    # sentences.py:156 (check 4): and /feedback approval is not a confirm, so /speak still refuses.
    uid, auth, sid, v1 = ayse
    res = client.post("/feedback", json={"utterance_id": sid, "verdict": "up", "final_text": "Kahve istiyorum."},
                      headers=auth)
    assert res.status_code == 200 and res.json()["next_action"] != "speak"
    auto_sid, auto_v1 = new_sentence(fake_db, uid, "Su.")
    res = client.post("/feedback", json={"utterance_id": auto_sid, "verdict": "up", "auto": True}, headers=auth)
    assert res.status_code == 200 and res.json()["next_action"] != "speak"
    assert speak(client, auth, sid, v1["version_id"]).json()["detail"] == "not_confirmed"
    assert speak(client, auth, auto_sid, auto_v1["version_id"]).json()["detail"] == "not_confirmed"
    assert eleven == []
