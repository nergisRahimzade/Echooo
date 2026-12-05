"""H1 attempt log, P3 baseline and H6 noise test: offline, with fake Whisper and a fake agent."""
import asyncio
import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from scipy.io import wavfile

from app.agent.run import AgentResult
from app.services import translate as pipeline
from app.services.asr import Transcript
from tests.audio_utils import speech_like
from tests.test_approval_rules import act, ayse, eleven, new_sentence, new_user, speak  # noqa: F401

EVAL = Path(__file__).resolve().parents[2] / "eval"
sys.path.insert(0, str(EVAL))
SR = 16_000


def load(name):
    spec = importlib.util.spec_from_file_location(name, EVAL / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


attempts_log = load("attempts_log")
runner = load("echo_runner")
baseline = load("baseline")
noise_test = load("noise_test")
mix_noise = load("mix_noise")


def run(coro):
    return asyncio.run(coro)


# --- H1 -------------------------------------------------------------------------------------------

def test_speak_marks_the_trace_played(client, fake_db, eleven, ayse):  # noqa: F811
    uid, auth, sid, v1 = ayse
    act(client, auth, sid, "confirm", v1["version_id"])
    assert speak(client, auth, sid, v1["version_id"]).status_code == 200
    t = run(fake_db.traces.find_one({"sentence_id": sid}))
    assert t["played"] is True and t["played_at"]


def test_attempt_log_keeps_every_attempt(fake_db):
    t0 = datetime(2026, 12, 5, 13, 0, tzinfo=UTC)
    u = "user1"

    async def seed():
        # 1: Echo dropped "not"; helper fixed, user confirmed, played
        await fake_db.utterances.insert_one({"_id": "s1", "user_id": u, "speaker": "user", "created_at": t0,
                                             "candidates": [{"text": "I want the window open"}], "sentence": "I want the window open."})
        await fake_db.sentence_versions.insert_many([
            {"version_id": "v1", "sentence_id": "s1", "number": 1, "text": "I want the window open.", "author": "user"},
            {"version_id": "v2", "sentence_id": "s1", "number": 2, "text": "I don't want the window open.", "author": "helper"}])
        await fake_db.approvals.insert_one({"version_id": "v2", "user_id": u, "action": "confirm", "at": t0 + timedelta(seconds=14)})
        await fake_db.traces.insert_one({"sentence_id": "s1", "played": True, "noise": {"snr_db": 12.5}})
        # 2: cancelled
        await fake_db.utterances.insert_one({"_id": "s2", "user_id": u, "speaker": "user", "created_at": t0 + timedelta(minutes=1),
                                             "candidates": [{"text": "tea"}], "sentence": "Tea."})
        await fake_db.sentence_versions.insert_one({"version_id": "v3", "sentence_id": "s2", "number": 1, "text": "Tea.", "author": "user"})
        await fake_db.approvals.insert_one({"version_id": "v3", "user_id": u, "action": "cancel", "at": t0 + timedelta(minutes=1, seconds=5)})
        # 3: nothing heard, never answered
        await fake_db.utterances.insert_one({"_id": "s3", "user_id": u, "speaker": "user", "created_at": t0 + timedelta(minutes=2),
                                             "candidates": [], "sentence": ""})
        # someone else's attempt and a listener's turn are not in this user's log
        await fake_db.utterances.insert_one({"_id": "x", "user_id": "other", "speaker": "user", "created_at": t0})
        await fake_db.utterances.insert_one({"_id": "y", "user_id": u, "speaker": "other", "created_at": t0})

    run(seed())
    rows = run(attempts_log.build_rows(fake_db, u, truths=["I don't want the window open.", "Tea, please.", "Hello."]))
    assert [r["outcome"] for r in rows] == ["played", "cancelled", "unfinished"]
    first = rows[0]
    assert first["whisper_text"] == "I want the window open" and first["echo_sentence"] == "I want the window open."
    assert first["final_text"] == "I don't want the window open." and first["number_of_fixes"] == 1
    assert first["who_edited"] == "helper" and first["who_approved"] == "user"
    assert first["seconds_to_playable"] == 14.0 and first["noise_snr_db"] == 12.5
    assert first["key_info_right_before_fix"] == "n" and first["key_info_right_after_fix"] == "y"
    assert rows[1]["who_approved"] == "none" and rows[1]["key_info_right_after_fix"] == "n"  # cancelled
    assert rows[2]["echo_sentence"] == "" and rows[2]["seconds_to_playable"] == ""


def test_attempt_log_csv_has_the_plan_columns(tmp_path, fake_db):
    out = tmp_path / "attempts.csv"
    attempts_log.write_csv([], out)
    assert out.read_text().strip().split(",") == attempts_log.COLUMNS


# --- P3 / H6 runner -----------------------------------------------------------------------------

def write_clip(path: Path, seed: int, lead_s: float = 0.7):
    path.parent.mkdir(parents=True, exist_ok=True)
    s = np.concatenate([np.zeros(int(lead_s * SR), np.float32), speech_like(seed=seed, seconds=1.5)])
    wavfile.write(path, SR, (s * 32767).astype(np.int16))


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    """Two TORGO-like speakers, 2 setup + 2 held-out clips each, and isolated cache/results."""
    root = tmp_path / "torgo"
    rows = []
    for spk in ("M02", "M03"):
        for i in range(4):
            clip = f"{spk}/Session1/wav_headMic/{i:04}.wav"  # same file names for both speakers
            write_clip(root / clip, seed=i + (10 if spk == "M03" else 0))
            rows.append({"clip": clip, "text": f"please open window {i}", "key_info": f"open window {i}",
                         "split": "setup" if i < 2 else "heldout", "speaker": spk})
    (root / "labels.json").write_text(json.dumps(rows))
    monkeypatch.setattr(runner, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(runner, "RETRY_DELAY", 0)
    return root


@pytest.fixture
def fake_ai(monkeypatch):
    """Raw Whisper always drops 'open'; Echo's Whisper gets it right for clip 0002 only."""
    calls = {"raw": 0, "echo": 0, "agent": 0}

    async def fake_transcribe(path, language=None, prompt=None, temperature=0.0, **kw):
        calls["raw"] += 1
        return Transcript(text=f"please window {Path(path).stem.split('-')[-1][-1]}", language="en")

    async def fake_candidates(wav, language, prompt, languages=None):
        calls["echo"] += 1
        name = Path(wav).name
        idx = "2" if "0002" in name else "3"
        good = "0002" in name or ".cleaned." in name
        text = f"please open window {idx}" if good else f"please window {idx}"
        return [Transcript(text=text, language="en", forced_language=language)]

    async def fake_interpret(ctx, candidates, matches, language_hint, **kw):
        calls["agent"] += 1
        best = next((c for c in candidates if "open" in c), candidates[0] if candidates else "")  # the plausible one
        return AgentResult(sentence=best, confidence=0.9, language="en", reason="t")

    import app.services.asr as asr

    monkeypatch.setattr(asr, "transcribe", fake_transcribe)
    monkeypatch.setattr(pipeline, "get_candidates", fake_candidates)
    monkeypatch.setattr(pipeline, "interpret", fake_interpret)
    return calls


def test_clip_keys_stay_unique_for_nested_paths():
    assert runner.clip_key("M02/Session1/wav_headMic/0001.wav") != runner.clip_key("M03/Session1/wav_headMic/0001.wav")


def test_config_name_follows_the_llm_provider_switch(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini")
    get_settings.cache_clear()
    assert runner.config_name("echo").startswith(f"echo-{get_settings().gemini_model}-")
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    get_settings.cache_clear()
    assert runner.config_name("echo").startswith(f"echo-{get_settings().agent_model}-")
    get_settings.cache_clear()


def test_users_come_from_the_speaker_field(corpus):
    users = runner.users_from_labels(json.loads((corpus / "labels.json").read_text()))
    assert [(u.name, len(u.setup), len(u.test)) for u in users] == [("M02", 2, 2), ("M03", 2, 2)]


def test_baseline_counts_fixed_and_broke_and_caches(corpus, fake_ai, tmp_path):
    out = tmp_path / "results" / "baseline.json"
    args = ["--labels", str(corpus / "labels.json"), "--clips-dir", str(corpus), "--out", str(out), "--rpm", "0"]
    assert baseline.main(args) == 0
    report = json.loads(out.read_text())
    total = report["summary"]["total"]
    assert total["clips"] == 4 and total["raw_kept"] == 0  # raw always drops "open"
    assert total["echo_kept"] == 2 and total["fixed"] == 2 and total["broke"] == 0  # clip 0002 per speaker
    assert report["models"]["echo"].startswith("echo-") and "noise_off" in report["models"]["echo"]
    md = (out.parent / "baseline.md").read_text()
    assert "fixed 2 of 4 wrong sentences, broke 0 of 0 right ones" in md
    before = dict(fake_ai)
    assert baseline.main(args) == 0  # second run: everything from the cache
    assert fake_ai == before


def test_noise_test_compares_off_and_on_with_the_w1_rule(corpus, fake_ai, tmp_path, monkeypatch):
    import os

    monkeypatch.delenv("NOISE_CLEANUP", raising=False)
    noise_dir = tmp_path / "noise"
    noise_dir.mkdir()
    room = (np.random.default_rng(3).standard_normal(4 * SR) * 0.05 * 32767).astype(np.int16)
    wavfile.write(noise_dir / "room_noise_02.wav", SR, room)
    noisy = tmp_path / "noisy"
    assert mix_noise.main(["--labels", str(corpus / "labels.json"), "--noise", str(noise_dir / "room_noise_02.wav"),
                           "--levels", "5", "0", "--out", str(noisy)]) == 0
    out = tmp_path / "results" / "noise_test.json"
    assert noise_test.main(["--labels", str(corpus / "labels.json"), "--clips-dir", str(corpus), "--noisy", str(noisy),
                            "--levels", "5", "0", "--out", str(out), "--plot", "--rpm", "0"]) == 0
    s = json.loads(out.read_text())["summary"]
    # off: only clip 0002 is heard right; on: the cleaned copy adds the right sentence for 0003 too
    assert s["5"]["off"] == 2 and s["5"]["on"] == 4 and s["5"]["clips"] == 4
    assert s["all"]["on"] - s["all"]["off"] == 4 and s["all"]["verdict"].startswith("ON higher")
    assert s["5"]["on_from_cleaned_audio"] == 2  # the two extra right answers came from the cleaned copy
    assert s["5"]["measured_snr_median"] < 12
    assert (out.parent / "noise_spectrogram.png").stat().st_size > 10_000
    assert "| 5 dB | 4 | 2 of 4 | 4 of 4 |" in (out.parent / "noise_log.md").read_text()
    assert "NOISE_CLEANUP" not in os.environ  # the switch is put back afterwards


# --- rate limits ------------------------------------------------------------------------------------

def test_a_clip_with_a_failed_whisper_guess_is_retried_not_cached(corpus, fake_ai, monkeypatch, tmp_path):
    """A 429 on one guess must not leave a wrong result in the cache."""
    import logging

    real = pipeline.get_candidates
    failures = {"left": 2}

    async def flaky(wav, language, prompt, languages=None):
        if failures["left"]:
            failures["left"] -= 1
            logging.getLogger("echo.asr").warning("One Whisper guess failed: Whisper error 429: rate limit")
        return await real(wav, language, prompt, languages)

    monkeypatch.setattr(pipeline, "get_candidates", flaky)
    out = tmp_path / "results" / "baseline.json"
    args = ["--labels", str(corpus / "labels.json"), "--clips-dir", str(corpus), "--out", str(out), "--rpm", "0"]
    assert baseline.main(args) == 0
    total = json.loads(out.read_text())["summary"]["total"]
    assert total["errors"] == 0 and total["echo_kept"] == 2  # retried, then the real answer
    cached = list((tmp_path / "cache").rglob("*.json"))
    assert all("error" not in json.loads(p.read_text()) for p in cached)


def test_a_clip_that_keeps_failing_is_flagged_and_not_cached(corpus, fake_ai, monkeypatch, tmp_path):
    import logging

    async def always_429(wav, language, prompt, languages=None):
        logging.getLogger("echo.asr").warning("One Whisper guess failed: Whisper error 429")
        return []

    monkeypatch.setattr(pipeline, "get_candidates", always_429)
    out = tmp_path / "results" / "baseline.json"
    assert baseline.main(["--labels", str(corpus / "labels.json"), "--clips-dir", str(corpus), "--out", str(out),
                          "--rpm", "0", "--speakers", "M02"]) == 0
    assert json.loads(out.read_text())["summary"]["total"]["errors"] == 2
    assert "Run the same command again" in (out.parent / "baseline.md").read_text()
    assert not list((tmp_path / "cache").glob("echo-*/*.json"))  # nothing wrong was kept


def test_pacer_counts_calls_not_clips():
    pacer = runner.Pacer(rpm=4)
    run(pacer.wait(3))
    assert len(pacer.times) == 3
    start = __import__("time").monotonic()
    run(pacer.wait(1))  # 4th call still fits in the minute
    assert __import__("time").monotonic() - start < 1
    assert len(pacer.times) == 4
