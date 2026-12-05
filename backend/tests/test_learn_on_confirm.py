"""L7: every confirmed sentence teaches Echo; the next sentence uses it."""
import asyncio
from datetime import UTC, datetime

import pytest
from bson import ObjectId

from app.config import get_settings
from app.services import confusion, learn_on_fix
from app.services import sentence_versions as sv
from app.services.confusion import Prior
from app.services.phonetics import GAP
from app.services.rerank import load_phrase_bank, rerank_for_user


def run(coro):
    return asyncio.run(coro)


def switch(monkeypatch, value="on"):
    monkeypatch.setenv("LEARN_ON_FIX", value)
    get_settings.cache_clear()


def signup(client):
    body = client.post("/users", json={"name": "A", "main_language": "en", "consent": True}).json()
    return body["user_id"], {"Authorization": f"Bearer {body['token']}"}


def utterance(db, uid, sentence="ot now", guesses=("ot now", "ot no")):
    """What /translate leaves behind: the utterance (sentence_id = its id) and version 1."""
    oid = ObjectId()
    run(db.utterances.insert_one({
        "_id": oid, "user_id": uid, "session_id": "s", "status": "pending", "sentence": sentence, "language": "en",
        "candidates": [{"text": g} for g in guesses], "created_at": datetime.now(UTC),
    }))
    sid = str(oid)
    return sid, run(sv.create_first_version(db, sid, uid, sentence))


def confirm(client, auth, sid, version):
    res = client.post(f"/sentences/{sid}/confirm", json={"version_id": version["version_id"]}, headers=auth)
    assert res.status_code == 200, res.text
    return res.json()


def fix(client, auth, sid, text, author="user"):
    res = client.post(f"/sentences/{sid}/fix", json={"text": text, "author": author}, headers=auth)
    assert res.status_code == 201
    return res.json()


def counts(db, uid):
    return run(confusion.get_counts(db, uid))


# --- one fix changes the counts and the panel shows it --------------------------------------------

def test_one_fix_changes_the_counts_and_returns_a_pattern(client, fake_db, monkeypatch):
    switch(monkeypatch)
    uid, auth = signup(client)
    sid, v1 = utterance(fake_db, uid)
    v2 = fix(client, auth, sid, "not now")
    body = confirm(client, auth, sid, v2)
    assert counts(fake_db, uid)["N"][GAP] >= 2  # 'not' heard as 'ot' in both Whisper guesses
    learned = body["learning"]
    assert learned["fix"] is True and learned["confirmed"] == 1 and learned["fixes_learned_from"] == 1
    n_dropped = next(p for p in learned["patterns"] if (p["p"], p["q"]) == ("N", GAP))
    assert n_dropped["word"] == "not" and n_dropped["short"] == "N dropped"
    assert n_dropped["text"] == 'Learned: the "n" sound in "not" is often dropped'  # shown verbatim by C3
    latest = client.get("/traces/latest", headers=auth).json()  # C3 reads it from the trace
    assert latest["sentence_id"] == sid and latest["confirmed"] is True and latest["learning"] == learned


def test_the_next_sentence_uses_it(client, fake_db, monkeypatch):
    switch(monkeypatch)
    monkeypatch.setattr("app.services.confusion.get_prior", lambda: Prior())
    uid, auth = signup(client)
    sid, _ = utterance(fake_db, uid)
    before = run(rerank_for_user(fake_db, uid, ["ot now"], weights=(1, 0, 0, 0)))
    assert "not now" not in [g.text for g in before.guesses]
    confirm(client, auth, sid, fix(client, auth, sid, "not now"))
    after = run(rerank_for_user(fake_db, uid, ["ot now"], weights=(1, 0, 0, 0)))
    assert "not now" in [g.text for g in after.guesses]  # now in the phrase bank
    assert run(load_phrase_bank(fake_db, uid, "en"))["not now"] == 1


def test_helper_fix_counts_only_after_the_user_confirms(client, fake_db, monkeypatch):
    switch(monkeypatch)
    uid, auth = signup(client)
    sid, _ = utterance(fake_db, uid)
    v2 = fix(client, auth, sid, "not now", author="helper")
    assert counts(fake_db, uid) == {}  # a fix alone teaches nothing
    assert run(load_phrase_bank(fake_db, uid, "en")) == {}
    confirm(client, auth, sid, v2)
    assert counts(fake_db, uid)["N"][GAP] >= 2
    utt = run(fake_db.utterances.find_one({"_id": ObjectId(sid)}))
    assert utt["was_corrected"] is True and utt["verdict"] == "helper"
    assert run(load_phrase_bank(fake_db, uid, "en"))["not now"] == 2  # helper correction counts extra


def test_cancel_adds_nothing(client, fake_db, monkeypatch):
    switch(monkeypatch)
    uid, auth = signup(client)
    sid, _ = utterance(fake_db, uid)
    v2 = fix(client, auth, sid, "not now")
    assert client.post(f"/sentences/{sid}/cancel", json={"version_id": v2["version_id"]}, headers=auth).status_code == 200
    assert counts(fake_db, uid) == {}
    assert run(fake_db.utterances.find_one({"_id": ObjectId(sid)}))["status"] == "pending"


def test_confirming_twice_learns_once(client, fake_db, monkeypatch):
    switch(monkeypatch)
    uid, auth = signup(client)
    sid, _ = utterance(fake_db, uid)
    v2 = fix(client, auth, sid, "not now")
    confirm(client, auth, sid, v2)
    first = counts(fake_db, uid)
    assert "learning" not in confirm(client, auth, sid, v2)
    assert counts(fake_db, uid) == first


def test_a_later_version_replaces_the_earlier_lesson(client, fake_db, monkeypatch):
    switch(monkeypatch)
    uid, auth = signup(client)
    sid, _ = utterance(fake_db, uid)
    confirm(client, auth, sid, fix(client, auth, sid, "hot now"))
    confirm(client, auth, sid, fix(client, auth, sid, "not now"))
    expected = learn_on_fix.lesson("not now", ["ot now", "ot no"], "en")
    assert counts(fake_db, uid) == confusion_nested(expected)  # nothing left over from 'hot now'
    assert run(learn_on_fix.fixes_learned(fake_db, uid)) == {"confirmed": 1, "fixes": 1}


def confusion_nested(pairs):
    out = {}
    for (p, q), n in pairs.items():
        out.setdefault(p, {})[q] = n
    return out


def test_confirming_echos_own_sentence_still_teaches_but_is_not_a_fix(client, fake_db, monkeypatch):
    switch(monkeypatch)
    uid, auth = signup(client)
    sid, v1 = utterance(fake_db, uid, sentence="not now", guesses=("ot now",))
    body = confirm(client, auth, sid, v1)
    assert body["learning"]["fix"] is False and body["learning"]["fixes_learned_from"] == 0 and body["learning"]["confirmed"] == 1
    assert counts(fake_db, uid)["N"][GAP] == 1


def test_switch_off_adds_to_the_phrase_bank_but_not_the_counts(client, fake_db):
    assert get_settings().learn_on_fix is False
    uid, auth = signup(client)
    sid, _ = utterance(fake_db, uid)
    body = confirm(client, auth, sid, fix(client, auth, sid, "not now"))
    assert "learning" not in body and counts(fake_db, uid) == {}
    assert run(load_phrase_bank(fake_db, uid, "en"))["not now"] == 1  # like a v1 thumbs-up


def test_other_users_sentence_is_never_learned(fake_db, monkeypatch):
    switch(monkeypatch)
    sid, v1 = utterance(fake_db, "owner")
    assert run(learn_on_fix.on_confirm(fake_db, "intruder", sid, {**v1, "text": "not now"})) is None
    assert run(confusion.has_counts(fake_db, "intruder")) is False


# --- plain words for the panel ------------------------------------------------------------------------

def test_where_finds_the_word():
    assert ("N", GAP, "not") in learn_on_fix.where("Not now.", "ot now", "en")
    assert learn_on_fix.where("not now", "not now", "en") == []


@pytest.mark.parametrize("p, q, count, line", [
    ("N", GAP, 3, 'Learned: the "n" sound in "not" is often dropped'),
    ("N", GAP, 1, 'Learned: the "n" sound in "not" was dropped once'),
    ("T", "D", 2, 'Learned: the "t" sound in "not" is often heard as "d"'),
    (GAP, "S", 1, 'Learned: an extra "s" sound is heard near "not" (once)'),
])
def test_plain_lines(p, q, count, line):
    assert learn_on_fix.plain_line(p, q, "not", count) == line


def test_turkish_sentence(client, fake_db, monkeypatch):
    switch(monkeypatch)
    uid, auth = signup(client)
    oid = ObjectId()
    run(fake_db.utterances.insert_one({"_id": oid, "user_id": uid, "sentence": "su istiym", "language": "tr", "candidates": [{"text": "su istiym"}], "created_at": datetime.now(UTC)}))
    sid = str(oid)
    run(sv.create_first_version(fake_db, sid, uid, "su istiym"))
    learned = confirm(client, auth, sid, fix(client, auth, sid, "su istiyorum"))["learning"]
    assert learned["patterns"] and all(p["word"] == "istiyorum" for p in learned["patterns"])
