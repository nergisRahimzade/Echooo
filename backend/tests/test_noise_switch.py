"""H2 + H5: untrimmed audio for noise measurement; NOISE_CLEANUP=wiener adds cleaned-audio guesses.

Done when: noisy rooms show guesses from both versions; quiet rooms make no extra calls.
Whisper and the agent are fakes that record which WAV each Whisper call read. The untrimmed
recording is replaced with synthetic clips of known noise (see test_noise.py) where a test needs a
noisy or quiet room; one test decodes a real recording.
"""

import asyncio
import wave
from pathlib import Path

import numpy as np
import pytest

from app.agent.run import AgentResult
from app.config import get_settings
from app.services import audio as audio_io
from app.services import translate as pipeline
from app.services.asr import Transcript
from tests.audio_utils import speech_like_webm
from tests.test_noise import clip


@pytest.fixture
def fake_whisper(monkeypatch):
    """Whisper hears different words in the original and the cleaned WAV."""
    state = {"paths": [], "answers": {"original": ["Su istiyorum.", "Su is tiyorum"], "cleaned": ["Su istiyorum.", "Çay istiyorum."]}}

    async def fake_candidates(wav, language, prompt, languages=None):
        wav = Path(wav)
        state["paths"].append(wav)
        kind = "cleaned" if wav.name.endswith(".cleaned.wav") else "original"
        return [Transcript(text=t, language="tr", forced_language="tr") for t in state["answers"][kind]]

    async def fake_interpret(ctx, candidates, matches, language_hint, **kw):
        state["agent_candidates"] = list(candidates)
        return AgentResult(sentence="Su istiyorum.", confidence=0.9, language="tr", reason="agree")

    monkeypatch.setattr(pipeline, "get_candidates", fake_candidates)
    monkeypatch.setattr(pipeline, "interpret", fake_interpret)
    return state


def room(monkeypatch, noise_rms):
    """The untrimmed recording, as the noise step sees it: a synthetic clip with this much noise."""
    samples = clip(noise_rms=noise_rms, seed=7)[0].astype(np.float32)

    async def fake_untrimmed(src):
        return samples

    monkeypatch.setattr(audio_io, "load_untrimmed", fake_untrimmed)


def switch(monkeypatch, mode):
    monkeypatch.setenv("NOISE_CLEANUP", mode)
    get_settings.cache_clear()


def translate(client, fake_db):
    body = client.post("/users", json={"name": "A", "main_language": "tr", "consent": True}).json()
    files = {"audio": ("a.webm", speech_like_webm(0), "audio/webm")}
    res = client.post("/translate", data={"session_id": "s1"}, files=files,
                      headers={"Authorization": f"Bearer {body['token']}"})
    assert res.status_code == 200, res.text
    out = res.json()
    utt = asyncio.run(fake_db.utterances.find_one({"sentence": out["sentence"], "user_id": body["user_id"]}))
    trace = asyncio.run(fake_db.traces.find_one({"sentence_id": out["sentence_id"]}))
    return out, utt, trace


def test_switch_off_is_v1_one_whisper_pass_no_noise_work(client, fake_db, fake_whisper, monkeypatch):
    switch(monkeypatch, "off")

    async def must_not_run(src):
        raise AssertionError("noise measurement must not run with the switch off")

    monkeypatch.setattr(audio_io, "load_untrimmed", must_not_run)
    _, utt, trace = translate(client, fake_db)
    assert len(fake_whisper["paths"]) == 1
    assert all(c["audio"] == "original" for c in utt["candidates"])
    assert "snr_db" not in trace


def test_noisy_room_adds_cleaned_guesses_after_the_original_ones(client, fake_db, fake_whisper, monkeypatch):
    switch(monkeypatch, "wiener")
    room(monkeypatch, noise_rms=0.03)
    _, utt, trace = translate(client, fake_db)
    names = [p.name for p in fake_whisper["paths"]]
    assert len(names) == 2 and sum(n.endswith(".cleaned.wav") for n in names) == 1
    cleaned_wav = next(p for p in fake_whisper["paths"] if p.name.endswith(".cleaned.wav"))
    assert cleaned_wav.exists()
    # Original guesses first; the same words from both audios are one guess tagged "both".
    assert [(c["text"], c["audio"]) for c in utt["candidates"]] == [
        ("Su istiyorum.", "both"), ("Su is tiyorum", "original"), ("Çay istiyorum.", "cleaned"),
    ]
    assert trace["noise_cleanup"] == "wiener" and trace["cleaned_audio"] is True
    assert trace["snr_db"] is not None and trace["snr_db"] < 20
    assert trace["guess_audio"] == ["both", "original", "cleaned"]


def test_quiet_room_makes_no_extra_whisper_call(client, fake_db, fake_whisper, monkeypatch):
    switch(monkeypatch, "wiener")
    room(monkeypatch, noise_rms=1e-4)
    _, utt, trace = translate(client, fake_db)
    assert len(fake_whisper["paths"]) == 1 and not fake_whisper["paths"][0].name.endswith(".cleaned.wav")
    assert trace["snr_db"] > 20 and trace["cleaned_audio"] is False
    assert all(c["audio"] == "original" for c in utt["candidates"])


def test_noise_step_failure_still_uses_the_original(client, fake_db, fake_whisper, monkeypatch):
    switch(monkeypatch, "wiener")

    async def broken(src):
        raise audio_io.AudioError("cannot decode")

    monkeypatch.setattr(audio_io, "load_untrimmed", broken)
    out, _, trace = translate(client, fake_db)
    assert out["sentence"] == "Su istiyorum." and len(fake_whisper["paths"]) == 1
    assert trace["snr_db"] is None and trace["cleaned_audio"] is False


def test_merge_keeps_original_order_and_tags_sources():
    o = [Transcript("A", "tr", forced_language="tr", readings=["tr"]), Transcript("B", "tr", forced_language="tr", readings=["tr"])]
    c = [Transcript("b", "tr", forced_language="tr", readings=["tr"]), Transcript("C", "tr", forced_language="tr", readings=["tr"])]
    merged = pipeline.merge_audio_guesses(o, c)
    assert [(m.text, m.audio) for m in merged] == [("A", "original"), ("B", "both"), ("C", "cleaned")]
    assert merged[1].readings == ["tr", "cleaned:tr"] and merged[2].readings == ["cleaned:tr"]


def test_untrimmed_audio_keeps_the_room_sound(tmp_path):
    src = tmp_path / "a.webm"
    src.write_bytes(speech_like_webm(0))
    trimmed, untrimmed = audio_io.prepare_sync(src)
    assert untrimmed.dtype == np.float32 and untrimmed.ndim == 1 and untrimmed.size > 0
    # Untrimmed is the whole recording decoded once: no padding added (the trimmed WAV is padded).
    with wave.open(str(trimmed), "rb") as w:
        assert w.getframerate() == audio_io.SAMPLE_RATE
    assert abs(untrimmed.size / audio_io.SAMPLE_RATE - audio_io.wav_duration(
        audio_io.convert_to_wav_sync(src, tmp_path / "full.wav", trim=False))) < 0.05


def test_write_wav_round_trip(tmp_path):
    samples = np.linspace(-0.5, 0.5, 1600, dtype=np.float32)
    path = audio_io.write_wav(tmp_path / "x.wav", samples)
    back = audio_io.load_wav(path)
    assert back.size == samples.size and np.max(np.abs(back - samples)) < 1e-3
