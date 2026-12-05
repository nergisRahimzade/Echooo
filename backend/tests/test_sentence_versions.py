"""B3 (S3.1): every sentence keeps numbered versions; recognition writes version 1.

Helper fixes: there is no separate helper account (the helper types on the user's own device,
as in the frontend's C1 types), so a helper version has author "helper" and created_by = the
signed-in user's id. No other helper identity is invented.
"""

import asyncio

import pytest
from bson import ObjectId

from app.db import ensure_schema
from app.services import sentence_versions as sv
from tests.audio_utils import speech_like_webm
from tests.test_translate import fake_ai  # noqa: F401  (Whisper and Claude fakes)


def run(coro):
    return asyncio.run(coro)


def test_first_version_is_number_1_by_the_pipeline(fake_db):
    v = run(sv.create_first_version(fake_db, "s1", "user-a", "Su istiyorum."))
    assert v["number"] == 1 and v["author"] == "pipeline"
    assert v["sentence_id"] == "s1" and v["user_id"] == "user-a" and v["created_by"] == "user-a"
    assert v["text"] == "Su istiyorum." and v["version_id"] and v["created_at"]
    stored = run(fake_db.sentence_versions.find_one({"version_id": v["version_id"]}))
    assert stored["number"] == 1


def test_later_versions_count_up_and_latest_is_the_newest(fake_db):
    run(sv.create_first_version(fake_db, "s1", "user-a", "Su istiyorum."))
    v2 = run(sv.create_version(fake_db, "s1", "user-a", "Çay istiyorum.", author="user", created_by="user-a"))
    v3 = run(sv.create_version(fake_db, "s1", "user-a", "Kahve istiyorum.", author="helper", created_by="user-a"))
    assert (v2["number"], v3["number"]) == (2, 3)
    assert v3["author"] == "helper" and v3["created_by"] == "user-a"
    assert run(sv.latest_version(fake_db, "s1"))["version_id"] == v3["version_id"]
    assert run(sv.get_version(fake_db, v2["version_id"]))["text"] == "Çay istiyorum."
    # Versions of another sentence are separate.
    other = run(sv.create_first_version(fake_db, "s2", "user-a", "Merhaba."))
    assert other["number"] == 1


def test_unknown_author_is_refused(fake_db):
    with pytest.raises(ValueError):
        run(sv.create_version(fake_db, "s1", "user-a", "x", author="auto", created_by="user-a"))


def test_indexes(fake_db):
    run(ensure_schema(fake_db))

    async def names():
        return {i["name"]: i async for i in fake_db.sentence_versions.list_indexes()}

    idx = run(names())
    assert idx["version_id_1"].get("unique") is True
    assert idx["sentence_id_1_number_1"].get("unique") is True  # no two "version 2"s of one sentence


def test_translate_writes_version_1_and_returns_it(client, fake_db, fake_ai):  # noqa: F811
    signup = client.post("/users", json={"name": "Ayşe", "main_language": "tr", "consent": True}).json()
    files = {"audio": ("a.webm", speech_like_webm(0), "audio/webm")}
    res = client.post("/translate", data={"session_id": "s1"}, files=files,
                      headers={"Authorization": f"Bearer {signup['token']}"})
    assert res.status_code == 200, res.text
    body = res.json()
    # sentence_id is the utterance's id; the response carries version 1 for the Confirm screen.
    assert body["sentence_id"] == body["utterance_id"]
    assert body["version"]["number"] == 1 and body["version"]["author"] == "pipeline"
    assert body["version"]["text"] == body["sentence"] == "Su istiyorum."
    stored = run(fake_db.sentence_versions.find_one({"sentence_id": body["sentence_id"]}))
    assert stored["version_id"] == body["version"]["version_id"]
    assert stored["user_id"] == signup["user_id"]
    assert run(fake_db.utterances.find_one({"_id": ObjectId(body["utterance_id"])})) is not None
