"""B4 (S3.2): fix / confirm / cancel on routes/sentences.py, approvals, and the L7 hook."""

import asyncio

import pytest

from app.db import ensure_schema
from app.services import learning_hook
from app.services import sentence_versions as sv


def run(coro):
    return asyncio.run(coro)


def signup(client, name="A"):
    body = client.post("/users", json={"name": name, "main_language": "tr", "consent": True}).json()
    return body["user_id"], {"Authorization": f"Bearer {body['token']}"}


@pytest.fixture
def sentence(client, fake_db):
    """User A, and A's sentence s1 at version 1 (as /translate leaves it)."""
    uid, auth = signup(client)
    v1 = run(sv.create_first_version(fake_db, "s1", uid, "Su istiyorum."))
    return uid, auth, v1


def test_fix_adds_a_new_version_by_user_or_helper(client, fake_db, sentence):
    uid, auth, v1 = sentence
    res = client.post("/sentences/s1/fix", json={"text": "Çay istiyorum."}, headers=auth)
    assert res.status_code == 201, res.text
    v2 = res.json()
    assert v2["number"] == 2 and v2["author"] == "user" and v2["created_by"] == uid
    v3 = client.post("/sentences/s1/fix", json={"text": "Kahve.", "author": "helper"}, headers=auth).json()
    assert v3["number"] == 3 and v3["author"] == "helper" and v3["created_by"] == uid
    # The pipeline author is only for recognition, never through this route.
    assert client.post("/sentences/s1/fix", json={"text": "x", "author": "pipeline"}, headers=auth).status_code == 422


def test_confirm_latest_records_approval_and_calls_learning_hook(client, fake_db, sentence, monkeypatch):
    uid, auth, v1 = sentence
    seen = []

    async def spy(db, user_id, sentence_id, version):
        seen.append((user_id, sentence_id, version["version_id"]))

    monkeypatch.setattr(learning_hook, "on_confirm", spy)
    res = client.post("/sentences/s1/confirm", json={"version_id": v1["version_id"]}, headers=auth)
    assert res.status_code == 200, res.text
    assert res.json()["action"] == "confirm" and res.json()["version_id"] == v1["version_id"]
    a = run(fake_db.approvals.find_one({"version_id": v1["version_id"]}))
    assert a["user_id"] == uid and a["action"] == "confirm" and a["at"]
    assert seen == [(uid, "s1", v1["version_id"])]


def test_confirm_an_older_version_is_409(client, fake_db, sentence):
    uid, auth, v1 = sentence
    client.post("/sentences/s1/fix", json={"text": "Çay istiyorum."}, headers=auth)
    res = client.post("/sentences/s1/confirm", json={"version_id": v1["version_id"]}, headers=auth)
    assert res.status_code == 409
    assert res.json()["detail"] == "not_latest_version"
    assert run(fake_db.approvals.count_documents({})) == 0


def test_learning_hook_failure_does_not_break_confirm(client, fake_db, sentence, monkeypatch):
    uid, auth, v1 = sentence

    async def boom(*a, **kw):
        raise RuntimeError("learning broke")

    monkeypatch.setattr(learning_hook, "on_confirm", boom)
    res = client.post("/sentences/s1/confirm", json={"version_id": v1["version_id"]}, headers=auth)
    assert res.status_code == 200
    assert run(fake_db.approvals.count_documents({"action": "confirm"})) == 1


def test_cancel_records_a_cancel(client, fake_db, sentence):
    uid, auth, v1 = sentence
    res = client.post("/sentences/s1/cancel", json={"version_id": v1["version_id"]}, headers=auth)
    assert res.status_code == 200 and res.json()["action"] == "cancel"
    assert run(fake_db.approvals.find_one({"version_id": v1["version_id"]}))["action"] == "cancel"


def test_someone_elses_sentence_is_404_and_untouched(client, fake_db, sentence):
    uid, auth, v1 = sentence
    _, b_auth = signup(client, "B")
    for path, body in [("fix", {"text": "hacked"}), ("confirm", {"version_id": v1["version_id"]}),
                       ("cancel", {"version_id": v1["version_id"]})]:
        assert client.post(f"/sentences/s1/{path}", json=body, headers=b_auth).status_code == 404, path
    assert run(fake_db.approvals.count_documents({})) == 0
    assert run(sv.latest_version(fake_db, "s1"))["number"] == 1


def test_version_of_another_sentence_or_unknown_is_404(client, fake_db, sentence):
    uid, auth, v1 = sentence
    other = run(sv.create_first_version(fake_db, "s2", uid, "Merhaba."))
    assert client.post("/sentences/s1/confirm", json={"version_id": other["version_id"]}, headers=auth).status_code == 404
    assert client.post("/sentences/nope/fix", json={"text": "x"}, headers=auth).status_code == 404


def test_no_token_is_401(client, sentence):
    assert client.post("/sentences/s1/fix", json={"text": "x"}).status_code == 401


def test_approvals_index(fake_db):
    run(ensure_schema(fake_db))

    async def names():
        return {i["name"] async for i in fake_db.approvals.list_indexes()}

    assert "version_id_1_user_id_1_at_1" in run(names())


def test_default_learning_hook_is_a_no_op(fake_db):
    assert run(learning_hook.on_confirm(fake_db, "u", "s1", {"version_id": "v"})) is None
