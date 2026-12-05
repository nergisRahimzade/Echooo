"""P5: Whisper once per TORGO clip, cached in the format L2 (prior_torgo) and L8 (run_eval --torgo) read."""
import asyncio
import importlib.util
import json
import sys
import wave
from pathlib import Path

import pytest

EVAL = Path(__file__).resolve().parents[2] / "eval"


def load(name):
    spec = importlib.util.spec_from_file_location(name, EVAL / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


ct = load("cache_torgo")
prior_torgo = sys.modules["prior_torgo"]
run_eval = load("run_eval")


def rec(speaker, number, prompt, mic="headMic", session=1, status="matched", secs=1.0):
    """secs=0: a 0-byte file (TORGO's empty audio)."""
    folder = f"wav_{mic}_{speaker}S{session}"
    return {"speaker": speaker, "session": session, "mic": mic, "number": number, "prompt": prompt,
            "status": status, "wav": f"archive/X/{folder}/{folder}_{number}.wav", "_secs": secs}


def write_wav(path, secs, rate=100):
    with wave.open(str(path), "wb") as w:  # a tiny rate keeps a 40-second test file small
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(bytes(2) * round(secs * rate))


def make(tmp_path, records):
    """Write the wavs and the index; return (index path, archive path)."""
    for r in records:
        wav = tmp_path / r["wav"]
        wav.parent.mkdir(parents=True, exist_ok=True)
        secs = r.pop("_secs")
        if secs:
            write_wav(wav, secs)
        else:
            wav.write_bytes(b"")
    index = tmp_path / "torgo_prompts" / "archive_prompts.json"
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_text(json.dumps(records), encoding="utf-8")
    return index, tmp_path / "archive"


class FakeWhisper:
    def __init__(self, fail=()):
        self.calls, self.fail, self.running, self.peak = [], set(fail), 0, 0

    async def __call__(self, wav):
        self.calls.append(wav.name)
        self.running += 1
        self.peak = max(self.peak, self.running)
        await asyncio.sleep(0)
        self.running -= 1
        if any(f in wav.name for f in self.fail):
            raise RuntimeError("Whisper error 500")
        return [{"text": f"heard {wav.stem[-4:]}", "readings": ["en"]}]


# --- which clips -------------------------------------------------------------------------------------

def test_select_keeps_one_verbal_recording_per_prompt(tmp_path):
    records = [
        rec("M02", "0001", "Yes"),
        rec("M02", "0001", "Yes", mic="arrayMic"),  # same prompt: head mic wins
        rec("M02", "0002", "The quick brown fox", secs=0),  # head-mic file empty ...
        rec("M02", "0002", "The quick brown fox", mic="arrayMic"),  # ... so the array mic is used
        rec("M02", "0003", "[say Ah-P-Eee repeatedly]"),  # non-verbal
        rec("M02", "0004", "input/images/sink.jpg"),  # picture description
        rec("M02", "0005", "xxx"),  # unusable
        rec("M02", "0006", 'tear [as in "tear in my eye"]'),  # keeps the word
        rec("M02", "0001", "No", session=2),  # sessions reuse numbers
        rec("M02", "0007", None, status="no_prompt"),
        rec("FC01", "0001", "Yes"),  # control speaker
    ]
    index, archive = make(tmp_path, records)
    jobs = ct.select(json.loads(index.read_text()), tmp_path)
    assert [(j.clip, j.prompt, j.mic, j.kind) for j in jobs] == [
        ("S1_0001", "Yes", "headMic", "word"),
        ("S1_0002", "The quick brown fox", "arrayMic", "sentence"),
        ("S1_0006", "tear", "headMic", "word"),
        ("S2_0001", "No", "headMic", "word"),
    ]
    assert jobs[2].raw_prompt.startswith("tear [as in")


def test_select_skips_cut_off_and_runaway_recordings(tmp_path):
    records = [
        rec("M05", "0001", "walk", secs=0.01),  # cut off, no other copy: dropped
        rec("M05", "0002", "dice", secs=0.05),  # cut off on the head mic ...
        rec("M05", "0002", "dice", mic="arrayMic", secs=1.2),  # ... the array mic has it
        rec("F03", "0118", "no", secs=194),  # mic left running ...
        rec("F03", "0118", "no", mic="arrayMic", secs=1.5),  # ... the array copy is fine
        rec("M01", "0180", "hill", secs=180),  # no other copy: dropped
        rec("M02", "0001", "Yes", mic="arrayMic"),  # array listed first, head mic still wins
        rec("M02", "0001", "Yes"),
    ]
    index, _ = make(tmp_path, records)
    (tmp_path / records[-1]["wav"]).with_name("not_a_wav.wav").write_bytes(b"RIFF junk")
    jobs = ct.select(json.loads(index.read_text()), tmp_path)
    assert [(j.speaker, j.clip, j.mic) for j in jobs] == [("F03", "S1_0118", "arrayMic"), ("M02", "S1_0001", "headMic"), ("M05", "S1_0002", "arrayMic")]
    assert ct.seconds(tmp_path / records[-1]["wav"]) == 1.0
    junk = (tmp_path / records[-1]["wav"]).with_name("not_a_wav.wav")
    assert ct.seconds(junk) is None and ct.seconds(tmp_path / "missing.wav") is None and not ct.usable(junk)


def test_select_filters_speakers_and_limits_per_speaker(tmp_path):
    records = [rec(s, f"{i:04d}", f"word{i}") for s in ("F01", "M02") for i in range(5)]
    index, _ = make(tmp_path, records)
    jobs = ct.select(json.loads(index.read_text()), tmp_path, speakers=("M02",), limit=3)
    assert [(j.speaker, j.clip) for j in jobs] == [("M02", "S1_0000"), ("M02", "S1_0001"), ("M02", "S1_0002")]


# --- the cache ---------------------------------------------------------------------------------------

def test_fill_writes_the_format_l2_reads_and_never_calls_twice(tmp_path):
    index, _ = make(tmp_path, [rec("F01", "0001", "Yes"), rec("F01", "0002", "Open the door")])
    jobs = ct.select(json.loads(index.read_text()), tmp_path)
    cache, whisper = tmp_path / "cache", FakeWhisper()
    first = asyncio.run(ct.fill(jobs, cache, tmp_path, whisper, model="whisper-large-v3"))
    assert first == {"called": 2, "cached": 0, "failed": []}
    doc = json.loads((cache / "F01" / "S1_0001.json").read_text(encoding="utf-8"))
    assert doc["prompt"] == "Yes" and doc["candidates"] == [{"text": "heard 0001", "readings": ["en"]}]
    assert doc["speaker"] == "F01" and doc["whisper_model"] == "whisper-large-v3" and doc["mode"] == "echo"
    assert list(prior_torgo.iter_cache(cache, ["F01"])) == [
        ("F01", "S1_0001", "Yes", ["heard 0001"]),
        ("F01", "S1_0002", "Open the door", ["heard 0002"]),
    ]
    second = asyncio.run(ct.fill(jobs, cache, tmp_path, whisper))
    assert second == {"called": 0, "cached": 2, "failed": []} and len(whisper.calls) == 2


def test_failed_clips_get_no_file_and_are_retried(tmp_path):
    index, _ = make(tmp_path, [rec("M05", "0001", "Yes"), rec("M05", "0002", "No")])
    jobs = ct.select(json.loads(index.read_text()), tmp_path)
    cache = tmp_path / "cache"
    out = asyncio.run(ct.fill(jobs, cache, tmp_path, FakeWhisper(fail=["0002"])))
    assert [f["clip"] for f in out["failed"]] == ["S1_0002"] and "500" in out["failed"][0]["error"]
    assert not (cache / "M05" / "S1_0002.json").exists() and not list(cache.rglob("*.tmp"))
    retry = FakeWhisper()
    assert asyncio.run(ct.fill(jobs, cache, tmp_path, retry))["failed"] == []
    assert retry.calls == ["wav_headMic_M05S1_0002.wav"]


def test_concurrency_is_capped(tmp_path):
    index, _ = make(tmp_path, [rec("M03", f"{i:04d}", f"w{i}") for i in range(10)])
    jobs = ct.select(json.loads(index.read_text()), tmp_path)
    whisper = FakeWhisper()
    asyncio.run(ct.fill(jobs, tmp_path / "cache", tmp_path, whisper, concurrency=3))
    assert len(whisper.calls) == 10 and 1 < whisper.peak <= 3


# --- the command -------------------------------------------------------------------------------------

def args(tmp_path, index, archive, *extra):
    return ["--index", str(index), "--archive", str(archive), "--cache-dir", str(tmp_path / "cache"), *extra]


def test_main_feeds_the_l8_torgo_users(tmp_path, capsys):
    records = [rec("M02", f"{i:04d}", f"word {i}") for i in range(23)]
    index, archive = make(tmp_path, records)
    whisper = FakeWhisper()
    assert ct.main(args(tmp_path, index, archive), transcriber=(whisper, "fake")) == 0
    assert len(whisper.calls) == 23 and "Total 23 clips" in capsys.readouterr().out
    users = run_eval.torgo_users(tmp_path / "cache", speakers=("M02",))
    assert len(users[0].setup) == 20 and len(users[0].test) == 3
    assert ct.main(args(tmp_path, index, archive), transcriber=(whisper, "fake")) == 0
    assert len(whisper.calls) == 23  # everything cached: no second Whisper run


def test_dry_run_makes_no_calls(tmp_path, capsys):
    index, archive = make(tmp_path, [rec("F03", "0001", "Yes")])
    whisper = FakeWhisper()
    assert ct.main(args(tmp_path, index, archive, "--dry-run"), transcriber=(whisper, "fake")) == 0
    assert whisper.calls == [] and "to send to Whisper: 1" in capsys.readouterr().out


def test_main_writes_failures_and_clears_them_once_fixed(tmp_path):
    index, archive = make(tmp_path, [rec("F04", "0001", "Yes")])
    failures = tmp_path / "cache" / "failures.json"
    assert ct.main(args(tmp_path, index, archive), transcriber=(FakeWhisper(fail=["0001"]), "fake")) == 3
    assert json.loads(failures.read_text(encoding="utf-8"))[0]["clip"] == "S1_0001"
    assert ct.main(args(tmp_path, index, archive), transcriber=(FakeWhisper(), "fake")) == 0
    assert not failures.exists()


def test_main_refuses_unknown_speakers_and_missing_data(tmp_path):
    assert ct.main(["--speakers", "FC01", "--index", str(tmp_path / "x.json")]) == 2
    assert ct.main(["--index", str(tmp_path / "none.json"), "--archive", str(tmp_path / "none")]) == 1


# --- the real Whisper wrapper (network replaced) -------------------------------------------------------

def test_whisper_transcriber_keeps_echos_guesses(monkeypatch):
    from app.services import asr

    guesses = [asr.Transcript("not now", "en", -0.2, readings=["en"]), asr.Transcript("ot now", "en", -0.9, temperature=0.4, forced_language="en")]
    seen = {}

    async def fake_candidates(wav, language, prompt, languages=None):
        seen.update(language=language, prompt=prompt)
        return guesses

    async def fake_transcribe(wav, language=None, **kw):
        seen["plain"] = (language, kw)
        return guesses[0]

    monkeypatch.setattr(asr, "get_candidates", fake_candidates)
    monkeypatch.setattr(asr, "transcribe", fake_transcribe)
    monkeypatch.setattr(asr, "_provider", lambda: ("url", "whisper-large-v3", "key"))

    echo, model = ct.whisper_transcriber(plain=False)
    out = asyncio.run(echo(Path("a.wav")))
    assert model == "whisper-large-v3" and seen == {"language": "en", "prompt": None}  # no personal hint
    assert [g["text"] for g in out] == ["not now", "ot now"] and out[1]["readings"] == ["en"]
    plain, _ = ct.whisper_transcriber(plain=True)
    assert [g["text"] for g in asyncio.run(plain(Path("a.wav")))] == ["not now"] and seen["plain"] == ("en", {})


@pytest.mark.parametrize("session, number, name", [(1, "0001", "S1_0001"), (None, "0042", "S0_0042")])
def test_clip_names(session, number, name):
    assert ct.clip_name(session, number) == name


# --- rate limit and half-finished guesses -------------------------------------------------------------

class FlakyWhisper:
    """Fails each clip `times` times with `error`, then answers."""

    def __init__(self, error, times=1):
        self.error, self.times, self.left, self.calls = error, times, {}, []

    async def __call__(self, wav):
        self.calls.append(wav.name)
        n = self.left.setdefault(wav.name, self.times)
        if n:
            self.left[wav.name] = n - 1
            raise self.error
        return [{"text": "yes"}]


class CountingPacer:
    def __init__(self):
        self.waits = 0

    async def wait(self, calls=1):
        self.waits += calls


def one_clip(tmp_path):
    index, _ = make(tmp_path, [rec("M02", "0001", "Yes")])
    return ct.select(json.loads(index.read_text()), tmp_path)


@pytest.mark.parametrize("error", [RuntimeError("Whisper error 429: Rate limit reached"), ct.IncompleteGuesses("One Whisper guess failed")])
def test_rate_limited_clip_is_retried_and_paced(tmp_path, error):
    jobs, whisper, pacer = one_clip(tmp_path), FlakyWhisper(error, times=2), CountingPacer()
    out = asyncio.run(ct.fill(jobs, tmp_path / "cache", tmp_path, whisper, pacer=pacer, retry_delay=0))
    assert out["failed"] == [] and len(whisper.calls) == 3 and pacer.waits == 3  # paced before every call
    assert (tmp_path / "cache" / "M02" / "S1_0001.json").exists()


def test_rate_limit_gives_up_after_the_retries(tmp_path):
    jobs, whisper = one_clip(tmp_path), FlakyWhisper(RuntimeError("Whisper error 429"), times=99)
    out = asyncio.run(ct.fill(jobs, tmp_path / "cache", tmp_path, whisper, retries=2, retry_delay=0))
    assert len(whisper.calls) == 3 and "429" in out["failed"][0]["error"]
    assert not (tmp_path / "cache" / "M02" / "S1_0001.json").exists()


def test_other_errors_are_not_retried(tmp_path):
    jobs, whisper = one_clip(tmp_path), FlakyWhisper(RuntimeError("Whisper error 400: bad audio"))
    out = asyncio.run(ct.fill(jobs, tmp_path / "cache", tmp_path, whisper, retry_delay=0))
    assert len(whisper.calls) == 1 and out["failed"][0]["error"].startswith("RuntimeError: Whisper error 400")


def test_a_failed_guess_marks_only_its_own_clip(monkeypatch):
    """get_candidates logs a failed guess and carries on; that clip must not be cached as complete,
    even while other clips run at the same time."""
    from app.services import asr

    async def fake_candidates(wav, language, prompt, languages=None):
        await asyncio.sleep(0)  # let the other clip run in between
        if wav.name == "bad.wav":
            asr.logger.warning("One Whisper guess failed: %s", "Whisper error 429")
        await asyncio.sleep(0)
        return [asr.Transcript("yes", "en")]

    monkeypatch.setattr(asr, "get_candidates", fake_candidates)
    monkeypatch.setattr(asr, "_provider", lambda: ("url", "whisper-large-v3", "key"))
    echo, _ = ct.whisper_transcriber(plain=False)

    async def both():
        return await asyncio.gather(echo(Path("bad.wav")), echo(Path("good.wav")), return_exceptions=True)

    bad, good = asyncio.run(both())
    assert isinstance(bad, ct.IncompleteGuesses) and "429" in str(bad)
    assert good == [{"text": "yes", "readings": ["auto:en"], "language": "en", "avg_logprob": None, "no_speech_prob": None}]
    assert ct.rate_limited(bad)


def test_make_pacer():
    assert ct.make_pacer(0) is None
    pacer = ct.make_pacer(18)
    assert pacer.rpm == 18 and type(pacer).__name__ == "Pacer"
