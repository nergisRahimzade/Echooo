"""NOISE_CLEANUP=isolator: ElevenLabs Voice Isolator cleans noisy recordings as an extra Whisper guess.

ElevenLabs is an httpx.MockTransport; the route and field follow the ElevenLabs API reference
(POST /v1/audio-isolation, multipart "audio", header xi-api-key).
"""
import asyncio

import httpx
import pytest

from app.agent.run import AgentResult
from app.config import get_settings
from app.services import noise_isolator
from app.services import translate as pipeline
from app.services.asr import Transcript
from tests.test_noise_pipeline import recording, send, signup, switch, trace


@pytest.fixture
def heard(monkeypatch):
    """Fake Whisper and agent: records which copy Whisper heard (original or isolated)."""
    state = {"calls": []}

    async def fake_candidates(wav, language, prompt, languages=None):
        kind = "isolated" if ".isolated." in str(wav) else "original"
        state["calls"].append(kind)
        text = "I don't want water." if kind == "isolated" else "I want water."
        return [Transcript(text=text, language="en", forced_language=language)]

    async def fake_interpret(ctx, candidates, matches, language_hint, **kw):
        state["agent_candidates"] = candidates
        return AgentResult(sentence=candidates[0], confidence=0.9, language="en", reason="test")

    monkeypatch.setattr(pipeline, "get_candidates", fake_candidates)
    monkeypatch.setattr(pipeline, "interpret", fake_interpret)
    return state


@pytest.fixture
def eleven(monkeypatch):
    """Fake Voice Isolator: answers with clean audio unless `reply` is replaced."""
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-eleven")
    get_settings.cache_clear()
    state = {"calls": [], "reply": lambda r: httpx.Response(200, content=recording(None))}

    def handler(request):
        state["calls"].append(request)
        return state["reply"](request)

    real = httpx.AsyncClient
    monkeypatch.setattr(noise_isolator.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler)))
    return state


def test_noisy_room_sends_the_recording_to_the_isolator_and_adds_its_guess(client, fake_db, heard, eleven, monkeypatch):
    switch(monkeypatch, "isolator")
    body = send(client, signup(client), recording(0))
    req = eleven["calls"][0]
    assert req.method == "POST" and str(req.url) == "https://api.elevenlabs.io/v1/audio-isolation"
    assert req.headers["xi-api-key"] == "test-eleven"
    assert b'name="audio"' in req.content
    assert sorted(heard["calls"]) == ["isolated", "original"]
    assert "I don't want water." in heard["agent_candidates"]
    t = trace(fake_db, body)["noise"]
    assert t["noise_cleanup"] == "isolator" and t["cleaned"] is True and t["snr_db"] < 20


def test_quiet_room_spends_no_credits(client, fake_db, heard, eleven, monkeypatch):
    switch(monkeypatch, "isolator")
    body = send(client, signup(client), recording(None))
    assert eleven["calls"] == [] and heard["calls"] == ["original"]
    t = trace(fake_db, body)["noise"]
    assert t["noise_cleanup"] == "isolator" and t["cleaned"] is False and "error" not in t


def test_isolator_failure_keeps_the_original(client, fake_db, heard, eleven, monkeypatch):
    switch(monkeypatch, "isolator")
    eleven["reply"] = lambda r: httpx.Response(500, text="boom")
    body = send(client, signup(client), recording(0))
    assert len(eleven["calls"]) == 1 and heard["calls"] == ["original"]
    assert body["sentence"] == "I want water."
    assert trace(fake_db, body)["noise"]["error"] == "http_500"


def test_no_key_makes_no_call_and_keeps_the_original(client, fake_db, heard, eleven, monkeypatch):
    switch(monkeypatch, "isolator")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "")
    get_settings.cache_clear()
    body = send(client, signup(client), recording(0))
    assert eleven["calls"] == [] and heard["calls"] == ["original"]
    assert trace(fake_db, body)["noise"]["error"] == "no_key"


def test_empty_answer_is_an_error(eleven, tmp_path):
    eleven["reply"] = lambda r: httpx.Response(200, content=b"")
    wav = tmp_path / "a.wav"
    wav.write_bytes(recording(0))
    with pytest.raises(noise_isolator.IsolatorError, match="empty_audio"):
        asyncio.run(noise_isolator.isolate(wav))
