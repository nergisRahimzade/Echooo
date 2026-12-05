"""B1 (S1.1): no token, a bad token, or someone else's token gets 401.

Checks app/auth.py (current_user, ensure_same_user) through real routes; the database is the
in-memory fake from conftest, nothing about authorization is mocked.
"""

import asyncio
from datetime import UTC, datetime

import pytest
from bson import ObjectId

from app.auth import hash_token


def signup(client, name="Ayşe"):
    res = client.post("/users", json={"name": name, "main_language": "tr", "consent": True})
    assert res.status_code == 201
    return res.json()


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_signup_returns_token_once_and_stores_only_its_hash(client, fake_db):
    body = signup(client)
    assert set(body) == {"user_id", "token"}
    assert len(body["token"]) >= 43  # 32 random bytes, URL-safe
    user = asyncio.run(fake_db.users.find_one({"_id": ObjectId(body["user_id"])}))
    assert user["token_hash"] == hash_token(body["token"])
    assert body["token"] not in str(user)  # the raw token is never stored


def test_correct_token_is_accepted(client):
    a = signup(client)
    res = client.get(f"/users/{a['user_id']}", headers=bearer(a["token"]))
    assert res.status_code == 200
    assert res.json()["user_id"] == a["user_id"]


@pytest.mark.parametrize(
    "headers, reason",
    [
        ({}, "missing_token"),
        ({"Authorization": "Basic abc"}, "malformed_token"),
        ({"Authorization": "Bearer"}, "malformed_token"),
        ({"Authorization": "Bearer not-a-real-token"}, "invalid_token"),
    ],
)
@pytest.mark.parametrize(
    "method, path",
    [
        ("get", "/users/{uid}"),
        ("get", "/users/{uid}/progress"),
        ("get", "/words"),
        ("get", "/utterances"),
        ("get", "/enroll"),
        ("get", "/turns?session_id=s1"),
        ("post", "/feedback"),
    ],
)
def test_missing_or_bad_token_gets_401(client, method, path, headers, reason):
    a = signup(client)
    kwargs = {"json": {"utterance_id": "0" * 24, "verdict": "up"}} if method == "post" else {}
    res = getattr(client, method)(path.format(uid=a["user_id"]), headers=headers, **kwargs)
    assert res.status_code == 401
    assert res.json()["detail"] == reason
    assert res.headers["www-authenticate"] == "Bearer"


def test_someone_elses_token_gets_401_on_a_user_path(client):
    a, b = signup(client, "A"), signup(client, "B")
    # B's valid token, A's user id in the path.
    for method, path in [("get", "/users/{uid}"), ("get", "/users/{uid}/progress"), ("delete", "/users/{uid}/data")]:
        res = getattr(client, method)(path.format(uid=a["user_id"]), headers=bearer(b["token"]))
        assert res.status_code == 401, path
        assert res.json()["detail"] == "token_user_mismatch"
    # A's data is untouched.
    assert client.get(f"/users/{a['user_id']}", headers=bearer(a["token"])).status_code == 200


def test_user_id_in_body_or_query_is_never_trusted(client):
    a, b = signup(client, "A"), signup(client, "B")
    # B's token claiming to be A: refused, not silently acted on as A.
    res = client.post("/words", json={"user_id": a["user_id"], "words": [{"word": "Zeynep", "kind": "person"}]},
                      headers=bearer(b["token"]))
    assert res.status_code == 401
    res = client.get(f"/words?user_id={a['user_id']}", headers=bearer(b["token"]))
    assert res.status_code == 401
    # Without a user_id at all, the token alone decides whose words these are.
    res = client.post("/words", json={"words": [{"word": "Zeynep", "kind": "person"}]}, headers=bearer(b["token"]))
    assert res.status_code == 200
    assert client.get("/words", headers=bearer(b["token"])).json() == [{"word": "Zeynep", "kind": "person"}]
    assert client.get("/words", headers=bearer(a["token"])).json() == []


def test_feedback_on_someone_elses_sentence_is_refused(client, fake_db):
    a, b = signup(client, "A"), signup(client, "B")
    utt = asyncio.run(fake_db.utterances.insert_one({
        "user_id": a["user_id"], "session_id": "s", "speaker": "user", "sentence": "hello",
        "status": "pending", "action": "check", "created_at": datetime.now(UTC),
    }))
    res = client.post("/feedback", json={"utterance_id": str(utt.inserted_id), "verdict": "up"},
                      headers=bearer(b["token"]))
    assert res.status_code == 404
    doc = asyncio.run(fake_db.utterances.find_one({"_id": utt.inserted_id}))
    assert doc["status"] == "pending"  # B could not approve A's sentence
