"""H2 + H5: NOISE_CLEANUP=wiener keeps the room sound, adds cleaned-audio guesses only in noisy rooms."""
import asyncio
import io

import numpy as np
import pytest
from bson import ObjectId
from scipy.io import wavfile

from app.agent.run import AgentResult
from app.config import get_settings
from app.services import noise
from app.services import translate as pipeline
from app.services.asr import Transcript
from tests.audio_utils import speech_like

SR = 16_000


def wav_bytes(x: np.ndarray) -> bytes:
    buf = io.BytesIO()
    wavfile.write(buf, SR, (np.clip(x, -1, 1) * 32767).astype(np.int16))
    return buf.getvalue()


def recording(snr_db: float | None) -> bytes:
    """1 s of room sound, then speech; white noise at `snr_db` over the whole clip (None = quiet)."""
    s = np.concatenate([np.zeros(int(0.7 * SR), np.float32), speech_like(seed=4, seconds=2.0)])
    rng = np.random.default_rng(0)
    if snr_db is None:
        return wav_bytes(s + 1e-4 * rng.standard_normal(s.size))
    n = rng.standard_normal(s.size)
    alpha = np.sqrt(np.mean(s[np.abs(s) > 0] ** 2) / (np.mean(n**2) * 10 ** (snr_db / 10)))
    return wav_bytes(s + alpha * n)


@pytest.fixture
def whisper(monkeypatch):
    """Fake Whisper: different text for the cleaned copy; records which files it heard."""
    state = {"calls": [], "original": ["I want water.", "I want water"], "cleaned": ["I don't want water."]}

    async def fake_candidates(wav, language, prompt, languages=None):
        kind = "cleaned" if ".cleaned." in str(wav) else "original"
        state["calls"].append(kind)
        return [Transcript(text=t, language="en", forced_language=language) for t in state[kind]]

    async def fake_interpret(ctx, candidates, matches, language_hint, **kw):
        state["agent_candidates"] = candidates
        return AgentResult(sentence=candidates[0], confidence=0.9, language="en", reason="test")

    monkeypatch.setattr(pipeline, "get_candidates", fake_candidates)
    monkeypatch.setattr(pipeline, "interpret", fake_interpret)
    return state


def switch(monkeypatch, value: str):
    monkeypatch.setenv("NOISE_CLEANUP", value)
    get_settings.cache_clear()


def signup(client):
    body = client.post("/users", json={"name": "A", "main_language": "en", "consent": True}).json()
    return {"Authorization": f"Bearer {body['token']}"}


def send(client, auth, audio: bytes):
    files = {"audio": ("rec.wav", audio, "audio/wav")}
    res = client.post("/translate", data={"session_id": "s1"}, files=files, headers=auth)
    assert res.status_code == 200, res.text
    return res.json()


def utterance(fake_db, body):
    return asyncio.run(fake_db.utterances.find_one({"_id": ObjectId(body["utterance_id"])}))


def trace(fake_db, body):
    return asyncio.run(fake_db.traces.find_one({"sentence_id": body["sentence_id"]}))


def test_switch_off_is_v1_behaviour(client, fake_db, whisper, monkeypatch, uploads_dir):
    switch(monkeypatch, "off")
    body = send(client, signup(client), recording(5))
    assert whisper["calls"] == ["original"]
    doc = utterance(fake_db, body)
    assert "noise" not in doc and all(c["audio"] == "original" for c in doc["candidates"])
    assert "noise" not in trace(fake_db, body)
    assert not list(uploads_dir.rglob("*.untrimmed.wav"))  # nothing extra written


def test_quiet_room_makes_no_extra_call(client, fake_db, whisper, monkeypatch):
    switch(monkeypatch, "wiener")
    body = send(client, signup(client), recording(None))
    assert whisper["calls"] == ["original"]
    t = trace(fake_db, body)["noise"]
    assert t["snr_db"] >= noise.SNR_HI and t["cleaned"] is False and t["noise_method"] == "lead_silence"


def test_noisy_room_adds_cleaned_guesses_after_the_original(client, fake_db, whisper, monkeypatch):
    switch(monkeypatch, "wiener")
    body = send(client, signup(client), recording(5))
    assert sorted(whisper["calls"]) == ["cleaned", "original"]  # both versions went to Whisper
    doc = utterance(fake_db, body)
    sources = [(c["text"], c["audio"]) for c in doc["candidates"]]
    assert sources == [("I want water.", "original"), ("I want water", "original"),
                       ("I don't want water.", "cleaned")]
    assert whisper["agent_candidates"] == ["I want water.", "I want water", "I don't want water."]
    t = trace(fake_db, body)["noise"]
    assert t["cleaned"] is True and 0 < t["snr_db"] < 12 and t["gain_floor"] < 1
    assert "text" not in str(t)  # the trace holds numbers only, never sentence text


def test_cleaned_guess_that_repeats_the_original_is_not_counted_twice(client, fake_db, whisper, monkeypatch):
    switch(monkeypatch, "wiener")
    whisper["cleaned"] = ["i want WATER"]  # same words, different case/punctuation
    body = send(client, signup(client), recording(5))
    assert [c["audio"] for c in utterance(fake_db, body)["candidates"]] == ["original", "original"]


def test_noise_failure_keeps_the_original(client, fake_db, whisper, monkeypatch):
    switch(monkeypatch, "wiener")

    def boom(_):
        raise RuntimeError("bad")

    monkeypatch.setattr(pipeline.noise, "analyze", boom)
    body = send(client, signup(client), recording(5))
    assert whisper["calls"] == ["original"] and body["sentence"] == "I want water."
    assert trace(fake_db, body)["noise"] == {"noise_cleanup": "wiener", "error": "RuntimeError"}


def test_isolator_is_not_built_yet_and_changes_nothing(client, fake_db, whisper, monkeypatch):
    switch(monkeypatch, "isolator")
    body = send(client, signup(client), recording(5))
    assert whisper["calls"] == ["original"]
    assert trace(fake_db, body)["noise"]["error"] == "not_implemented"


def test_merge_candidates_unit():
    o = [Transcript("Tea, please.", "en"), Transcript("Tea please", "en")]
    c = [Transcript("tea please", "en"), Transcript("Tea, not coffee.", "en"), Transcript("", "en")]
    merged = pipeline.merge_candidates(o, c)
    assert [(t.text, src) for t, src in merged] == [
        ("Tea, please.", "original"), ("Tea please", "original"), ("Tea, not coffee.", "cleaned")]
