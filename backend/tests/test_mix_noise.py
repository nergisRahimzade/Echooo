"""H6 prep: eval/mix_noise.py mixes room noise into clips at an exact SNR, and keeps tuning and test noise apart."""
import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest
from scipy.io import wavfile

from app.services import noise as noise_service
from app.services.audio import load_wav
from tests.audio_utils import speech_like

_PATH = Path(__file__).resolve().parents[2] / "eval" / "mix_noise.py"
_spec = importlib.util.spec_from_file_location("mix_noise", _PATH)
mix_noise = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mix_noise)

SR = 16_000


@pytest.mark.parametrize("snr", [10, 5, 0])
def test_mix_hits_the_requested_snr_on_active_speech(snr):
    s = speech_like(seed=2, seconds=2.0) * 0.5
    n = np.random.default_rng(0).standard_normal(s.size) * 0.1
    y, alpha = mix_noise.mix(s, n, snr)
    got = 10 * np.log10(mix_noise.active_power(s) / np.mean((alpha * n) ** 2))
    assert got == pytest.approx(snr, abs=0.01)
    assert y.shape == s.shape and np.abs(y).max() <= 1.0


def test_lead_in_silence_does_not_change_the_speech_level():
    s = speech_like(seed=2, seconds=2.0)
    longer = np.concatenate([np.zeros(SR, np.float32), s])
    assert mix_noise.active_power(longer) == pytest.approx(mix_noise.active_power(s), rel=0.05)


def test_noise_segment_is_repeatable_and_loops_short_noise():
    noise = np.arange(1000, dtype=np.float32)
    a = mix_noise.noise_segment(noise, 300, np.random.default_rng(7))
    b = mix_noise.noise_segment(noise, 300, np.random.default_rng(7))
    assert np.array_equal(a, b) and a.size == 300
    assert mix_noise.noise_segment(noise, 2500, np.random.default_rng(1)).size == 2500


def test_silent_input_is_refused():
    with pytest.raises(ValueError):
        mix_noise.mix(np.zeros(SR), np.ones(SR), 5)


def _setup_repo(tmp_path):
    (tmp_path / "clips").mkdir()
    (tmp_path / "noise").mkdir()
    rows = []
    for i, split in enumerate(["heldout", "heldout", "setup"]):
        clip = np.concatenate([np.zeros(int(0.7 * SR), np.float32), speech_like(seed=i, seconds=1.5)])
        wavfile.write(tmp_path / "clips" / f"c{i}.wav", SR, (clip * 32767).astype(np.int16))
        rows.append({"clip": f"clips/c{i}.wav", "text": f"sentence {i}", "split": split})
    (tmp_path / "labels.json").write_text(json.dumps(rows))
    room = (np.random.default_rng(3).standard_normal(4 * SR) * 0.05 * 32767).astype(np.int16)
    for name in ("room_noise_01", "room_noise_02"):
        wavfile.write(tmp_path / "noise" / f"{name}.wav", SR, room)
    return tmp_path


def test_end_to_end_heldout_mix_reads_back_at_falling_snr(tmp_path, monkeypatch):
    root = _setup_repo(tmp_path)
    monkeypatch.setattr(mix_noise, "EVAL_DIR", root)
    out = root / "noisy"
    assert mix_noise.main(["--labels", str(root / "labels.json"), "--out", str(out)]) == 0
    manifest = json.loads((out / "heldout" / "manifest.json").read_text())
    assert manifest["noise"].endswith("room_noise_02.wav")
    assert [c["clip"] for c in manifest["clips"]] == ["clips/c0.wav", "clips/c1.wav"]  # held-out only
    for clip in ("c0", "c1"):
        est = [noise_service.estimate_snr(load_wav(out / "heldout" / f"{lv}dB" / f"{clip}.wav")) for lv in ("10", "5", "0")]
        assert est[0] > est[1] > est[2], est
        assert abs(est[0] - 10) < 3


def test_heldout_refuses_the_tuning_noise(tmp_path, monkeypatch):
    root = _setup_repo(tmp_path)
    monkeypatch.setattr(mix_noise, "EVAL_DIR", root)
    with pytest.raises(SystemExit, match="must not use room_noise_01"):
        mix_noise.main(["--labels", str(root / "labels.json"), "--noise", "room_noise_01", "--out", str(root / "o")])
