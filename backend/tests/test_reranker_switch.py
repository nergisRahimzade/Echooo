"""L6: the reranker in the live app, behind RERANKER=on|off."""
import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace as NS

import pytest
from bson import ObjectId

from app.agent import run as agent_run
from app.agent.prompt import SYSTEM_PROMPT, build_user_message
from app.agent.run import AgentError, AgentResult
from app.config import get_settings
from app.services import privacy, rerank, trace
from app.services import translate as pipeline
from app.services.asr import Transcript
from app.services.confusion import ConfusionModel, Prior
from tests.audio_utils import speech_like_webm


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def setup(fake_db, monkeypatch, tmp_path):
    """A user who has said 'not now' three times, Whisper hearing 'ot now', and a fake agent."""
    user = {"_id": ObjectId(), "name": "Ali", "main_language": "en", "threshold": 0.8}
    run(fake_db.users.insert_one(user))
    uid = str(user["_id"])
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    run(fake_db.utterances.insert_many([
        {"user_id": uid, "session_id": "old", "status": "approved", "sentence": s, "created_at": t0}
        for s in ["not now", "not now", "not now", "good morning"]
    ]))
    rel = f"{uid}/utt.webm"
    path = get_settings().uploads_dir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(speech_like_webm(0))

    state = {"candidates": ["ot now", "ot no"], "agent": AgentResult(sentence="Not now.", confidence=0.9, language="en", reason="ok"), "seen": {}}

    async def fake_candidates(wav, language, prompt, languages=None):
        return [Transcript(text=t, language="en", forced_language="en") for t in state["candidates"]]

    async def fake_interpret(ctx, candidates, matches, language_hint, **kw):
        state["seen"] = {"candidates": candidates, **kw}
        if isinstance(state["agent"], Exception):
            raise state["agent"]
        return state["agent"]

    monkeypatch.setattr(pipeline, "get_candidates", fake_candidates)
    monkeypatch.setattr(pipeline, "interpret", fake_interpret)
    # Weights as if tuning picked "how often they say it" only (independent of data/).
    weights = tmp_path / "weights.json"
    weights.write_text(json.dumps({"weights": {"channel": 0, "usage": 1, "agree": 0, "sound": 0}}), encoding="utf-8")
    monkeypatch.setattr(rerank, "DEFAULT_WEIGHTS_PATH", weights)
    return NS(db=fake_db, user=user, uid=uid, audio=rel, state=state)


def switch(monkeypatch, value):
    monkeypatch.setenv("RERANKER", value)
    get_settings.cache_clear()


def translate(s):
    return run(pipeline.translate(s.db, s.user, "s1", s.audio))


# --- the switch ---------------------------------------------------------------------------------

def test_off_by_default(setup, monkeypatch):
    assert get_settings().reranker == "off"

    async def must_not_run(*a, **k):
        raise AssertionError("reranker ran while off")

    monkeypatch.setattr(pipeline, "rerank_for_user", must_not_run)
    body = translate(setup)
    assert body["sentence"] == "Not now." and "rerank" not in body["timings"]
    assert setup.state["seen"]["ranked"] is None  # the agent gets exactly what it got before
    t = run(trace.get(setup.db, body["sentence_id"]))
    assert t["reranker"] == "off" and t["agent_choice"] == "Not now." and "top5" not in t


def test_on_gives_the_agent_the_top_five_with_scores(setup, monkeypatch):
    switch(monkeypatch, "on")
    body = translate(setup)
    ranked = setup.state["seen"]["ranked"]
    assert 1 <= len(ranked) <= 5
    assert ranked[0][0] == "not now"  # said three times before; Whisper never heard it
    assert [sc for _, sc in ranked] == sorted((sc for _, sc in ranked), reverse=True)
    assert setup.state["seen"]["candidates"] == ["ot now", "ot no"]  # Whisper's guesses still go in
    assert "rerank" in body["timings"] and body["sentence"] == "Not now."


def test_on_writes_guesses_and_scores_into_the_trace(setup, monkeypatch):
    switch(monkeypatch, "on")
    body = translate(setup)
    t = run(trace.get(setup.db, body["sentence_id"]))
    assert t["reranker"] == "on" and t["user_id"] == setup.uid and t["agent_choice"] == "Not now."
    by_text = {g["text"]: g for g in t["guesses"]}
    assert by_text["ot now"]["sources"] == ["whisper"] and by_text["ot now"]["readings"] == 1
    assert by_text["not now"]["sources"] == ["phrase_bank"] and by_text["not now"]["near"] in ("ot now", "ot no")
    assert t["top5"][0]["text"] == "not now"
    assert set(t["top5"][0]["features"]) == {"channel", "usage", "agree", "sound"}
    assert t["weights"] == {"channel": 0.0, "usage": 1.0, "agree": 0.0, "sound": 0.0}


def test_on_uses_the_users_error_counts(setup, monkeypatch):
    """The live path reads confusion_counts: the same input scores differently once counts exist."""
    switch(monkeypatch, "on")
    monkeypatch.setattr(rerank, "load_weights", lambda path=None: (1.0, 0.0, 0.0, 0.0))
    translate(setup)
    before = dict(setup.state["seen"]["ranked"])
    run(setup.db.confusion_counts.insert_one({"user_id": setup.uid, "p": "N", "q": "-", "count": 50}))
    translate(setup)
    after = dict(setup.state["seen"]["ranked"])
    assert after["not now"] > before["not now"]  # a dropped N is now this user's usual mistake


def test_reranker_failure_never_stops_the_user(setup, monkeypatch):
    switch(monkeypatch, "on")

    async def broken(*a, **k):
        raise RuntimeError("g2p exploded")

    monkeypatch.setattr(pipeline, "rerank_for_user", broken)
    body = translate(setup)
    assert body["sentence"] == "Not now." and setup.state["seen"]["ranked"] is None
    t = run(trace.get(setup.db, body["sentence_id"]))
    assert t["reranker"] == "on" and t["reranker_error"] is True


def test_agent_failure_falls_back_to_the_best_ranked_guess(setup, monkeypatch):
    switch(monkeypatch, "on")
    setup.state["agent"] = AgentError("Claude down")
    body = translate(setup)
    assert body["sentence"] == "not now" and body["action"] == "check"  # low confidence: never spoken


def test_agent_failure_with_switch_off_keeps_whispers_guess(setup):
    setup.state["agent"] = AgentError("Claude down")
    assert translate(setup)["sentence"] == "ot now"


def test_trace_write_failure_never_fails_the_translation(setup, monkeypatch):
    switch(monkeypatch, "on")

    async def broken(*a, **k):
        raise RuntimeError("db hiccup")

    monkeypatch.setattr(trace, "update", broken)
    assert translate(setup)["sentence"] == "Not now."


def test_mixed_language_user(setup, monkeypatch):
    switch(monkeypatch, "on")
    run(setup.db.users.update_one({"_id": setup.user["_id"]}, {"$set": {"main_language": "both"}}))
    setup.user["main_language"] = "both"
    run(setup.db.utterances.insert_one({"user_id": setup.uid, "status": "approved", "sentence": "çay istiyorum", "created_at": datetime(2026, 12, 1, tzinfo=UTC)}))
    setup.state["candidates"] = ["chai istiyom"]
    translate(setup)
    assert setup.state["seen"]["ranked"]  # Turkish and English sentences read in their own language


# --- the agent gets the list ------------------------------------------------------------------------

def test_user_message_lists_ranked_guesses_best_first():
    msg = build_user_message(["ot now"], [], "en", ranked=[("not now", -1.234), ("ot now", -2.5)])
    assert "Echo's ranked guesses (best first): \"not now\" (-1.23), \"ot now\" (-2.50)" in msg
    assert "ranked guesses" not in build_user_message(["ot now"], [], "en")


def test_system_prompt_explains_the_list_but_keeps_the_rules():
    assert "ranked guesses" in SYSTEM_PROMPT and "Translate, never invent" in SYSTEM_PROMPT


def test_interpret_sends_the_ranked_list_to_claude(fake_db):
    sent = {}

    async def create(**kw):
        sent.update(kw)
        text = json.dumps({"sentence": "Not now.", "confidence": 0.8, "language": "en", "reason": "ranked"})
        return NS(stop_reason="end_turn", content=[NS(type="text", text=text)])

    client = NS(beta=NS(messages=NS(create=create)))
    ctx = NS(db=fake_db, user_id="u", session_id="s")
    result = run(agent_run.interpret(ctx, ["ot now"], [], "en", client=client, ranked=[("not now", -1.0)]))
    assert result.sentence == "Not now."
    assert '"not now" (-1.00)' in sent["messages"][0]["content"]


# --- rerank_for_user and the trace store ---------------------------------------------------------------

def test_rerank_for_user_reads_bank_and_counts(fake_db, monkeypatch):
    monkeypatch.setattr("app.services.confusion.get_prior", lambda: Prior())
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    run(fake_db.utterances.insert_many([{"user_id": "u", "status": "approved", "sentence": "not now", "created_at": t0} for _ in range(2)]))
    res = run(rerank.rerank_for_user(fake_db, "u", ["ot now"], [("no", 0.4)], "en", weights=(0, 1, 0, 0)))
    assert [g.text for g in res.guesses] == ["ot now", "no", "not now"]
    assert res.best == "not now" and res.weights == (0, 1, 0, 0)
    assert res.for_agent()[0] == ("not now", res.ranked[0].score)
    assert res.trace()["guesses"][1] == {"text": "no", "sources": ["sound_match"], "readings": 0, "distance": None, "near": None, "sound": 0.4}


def test_trace_update_adds_fields_and_keeps_created_at(fake_db):
    run(trace.update(fake_db, "s1", "u", {"reranker": "on"}))
    first = run(trace.get(fake_db, "s1"))
    run(trace.update(fake_db, "s1", "u", {"agent_choice": "x"}))
    t = run(trace.get(fake_db, "s1"))
    assert t["reranker"] == "on" and t["agent_choice"] == "x" and t["created_at"] == first["created_at"]
    assert run(fake_db.traces.count_documents({})) == 1


def test_latest_trace_is_the_users_newest(fake_db):
    run(trace.update(fake_db, "s1", "u", {"n": 1}))
    run(trace.update(fake_db, "s2", "other", {"n": 2}))
    run(trace.update(fake_db, "s3", "u", {"n": 3}))
    assert run(trace.latest(fake_db, "u"))["n"] == 3
    assert run(trace.latest(fake_db, "nobody")) is None


def test_delete_my_data_removes_traces_and_error_counts(fake_db):
    user = {"_id": ObjectId()}
    uid = str(user["_id"])
    run(trace.update(fake_db, "s1", uid, {"top5": [{"text": "private sentence"}]}))
    run(fake_db.confusion_counts.insert_one({"user_id": uid, "p": "N", "q": "-", "count": 3}))
    run(trace.update(fake_db, "s2", "someone else", {"n": 1}))
    out = run(privacy.delete_everything(fake_db, user))
    assert out["deleted"]["traces"] == 1 and out["deleted"]["confusion_counts"] == 1
    assert run(fake_db.traces.count_documents({})) == 1  # other users untouched


def test_bad_switch_value_is_refused(monkeypatch):
    from app.config import MissingSettingsError

    switch(monkeypatch, "maybe")
    with pytest.raises(MissingSettingsError):
        get_settings()
