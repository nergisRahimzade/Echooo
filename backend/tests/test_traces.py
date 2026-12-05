"""B7 (E2): traces, record_trace_fields ($set, upsert) and GET /traces/latest (token, own traces only)."""

import asyncio

from app.db import ensure_schema
from app.services import learning_hook
from app.services import sentence_versions as sv
from app.services.traces import record_trace_fields
from tests.audio_utils import speech_like_webm
from tests.test_translate import fake_ai  # noqa: F401


def run(coro):
    return asyncio.run(coro)


def signup(client, name="A"):
    body = client.post("/users", json={"name": name, "main_language": "tr", "consent": True}).json()
    return body["user_id"], {"Authorization": f"Bearer {body['token']}"}


def test_record_trace_fields_sets_and_keeps_other_fields(fake_db):
    assert run(record_trace_fields("s1", user_id="u", version_id="v1", confirmed=False)) is True
    assert run(record_trace_fields("s1", confirmed=True)) is True
    t = run(fake_db.traces.find_one({"sentence_id": "s1"}))
    assert t["version_id"] == "v1" and t["confirmed"] is True and t["user_id"] == "u"
    assert t["created_at"] and t["updated_at"]
    assert run(fake_db.traces.count_documents({})) == 1  # one trace per sentence


def test_latest_requires_a_token(client):
    assert client.get("/traces/latest").status_code == 401


def test_latest_is_404_with_no_trace(client):
    _, auth = signup(client)
    res = client.get("/traces/latest", headers=auth)
    assert res.status_code == 404 and res.json()["detail"] == "no_trace"


def test_confirm_flow_updates_the_latest_trace(client, fake_db, monkeypatch):
    uid, auth = signup(client)
    v1 = run(sv.create_first_version(fake_db, "s1", uid, "Su istiyorum."))
    v2 = client.post("/sentences/s1/fix", json={"text": "Çay istiyorum."}, headers=auth).json()
    t = client.get("/traces/latest", headers=auth).json()
    assert t["sentence_id"] == "s1" and t["version_id"] == v2["version_id"] and t["confirmed"] is False

    async def learned(db, user_id, sentence_id, version):
        return {"patterns": [{"text": "çay ~ su"}], "fixes_learned_from": 1}

    monkeypatch.setattr(learning_hook, "on_confirm", learned)
    client.post("/sentences/s1/confirm", json={"version_id": v2["version_id"]}, headers=auth)
    t = client.get("/traces/latest", headers=auth).json()
    assert t["version_id"] == v2["version_id"] and t["confirmed"] is True
    assert t["learning"] == {"patterns": [{"text": "çay ~ su"}], "fixes_learned_from": 1}
    assert "text" not in t and v1["version_id"] != t["version_id"]

    client.post("/sentences/s1/cancel", json={"version_id": v2["version_id"]}, headers=auth)
    assert client.get("/traces/latest", headers=auth).json()["confirmed"] is False


def test_only_the_callers_own_traces(client, fake_db):
    a_uid, a_auth = signup(client, "A")
    _, b_auth = signup(client, "B")
    run(sv.create_first_version(fake_db, "s1", a_uid, "x"))
    client.post("/sentences/s1/fix", json={"text": "y"}, headers=a_auth)
    assert client.get("/traces/latest", headers=b_auth).status_code == 404


def test_translate_starts_the_trace(client, fake_db, fake_ai):  # noqa: F811
    uid, auth = signup(client)
    files = {"audio": ("a.webm", speech_like_webm(0), "audio/webm")}
    body = client.post("/translate", data={"session_id": "s1"}, files=files, headers=auth).json()
    t = client.get("/traces/latest", headers=auth).json()
    assert t["sentence_id"] == body["sentence_id"] and t["version_id"] == body["version"]["version_id"]
    assert t["confirmed"] is False and t["learning"] is None


def test_trace_failure_never_breaks_the_request(client, fake_db, monkeypatch):
    uid, auth = signup(client)
    run(sv.create_first_version(fake_db, "s1", uid, "x"))

    def broken(*a, **kw):
        raise RuntimeError("db down")

    monkeypatch.setattr(fake_db.traces, "update_one", broken)
    assert client.post("/sentences/s1/fix", json={"text": "y"}, headers=auth).status_code == 201


def test_traces_indexes(fake_db):
    run(ensure_schema(fake_db))

    async def names():
        return {i["name"]: i async for i in fake_db.traces.list_indexes()}

    idx = run(names())
    assert idx["sentence_id_1"].get("unique") is True and "user_id_1_updated_at_-1" in idx
