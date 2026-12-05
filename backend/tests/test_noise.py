"""H3-H4: quiet clips read above 20 dB; clean() returns None in a quiet room."""
import numpy as np
import pytest

from app.services import noise
from tests.audio_utils import speech_like

SR = 16_000


def white(n: int, seed: int = 1) -> np.ndarray:
    return np.random.default_rng(seed).standard_normal(n)


def mix_at(speech: np.ndarray, snr_db: float, seed: int = 1) -> np.ndarray:
    """Add white noise to the whole clip (lead-in silence too), scaled to `snr_db` vs. the speech."""
    n = white(speech.size, seed)
    p_speech = np.mean(speech[np.abs(speech) > 0] ** 2)
    alpha = np.sqrt(p_speech / (np.mean(n**2) * 10 ** (snr_db / 10)))
    return (speech + alpha * n).astype(np.float32)


def with_lead(seconds: float, seed: int = 3) -> np.ndarray:
    """speech_like() with `seconds` of silence before the speech (speech_like has 0.3 s)."""
    s = speech_like(seed=seed, seconds=2.0)
    return np.concatenate([np.zeros(int((seconds - 0.3) * SR), np.float32), s])


def sdr(ref: np.ndarray, est: np.ndarray) -> float:
    return 10 * np.log10(np.sum(ref**2) / np.sum((est - ref) ** 2))


@pytest.mark.parametrize("seed", range(4))
def test_quiet_clip_reads_above_20_db_and_is_left_alone(seed):
    s = speech_like(seed=seed, seconds=1.5)
    quiet = s + 1e-3 * white(s.size, seed)  # faint hiss, about 40 dB below the speech
    assert noise.estimate_snr(quiet) > 20
    assert noise.clean(quiet) is None


def test_snr_drops_as_noise_is_added_and_tracks_the_true_level():
    s = with_lead(1.0)
    levels = [30, 20, 10, 5, 0]
    est = [noise.estimate_snr(mix_at(s, snr)) for snr in levels]
    assert all(a > b for a, b in zip(est, est[1:])), est
    for true, got in zip(levels[:-1], est[:-1]):  # within 2 dB down to 5 dB SNR
        assert abs(got - true) < 2, (true, got)
    assert est[-1] < 5  # 0 dB reads as very noisy, even if slightly over


def test_noise_is_measured_from_the_silence_before_speech():
    report = noise.analyze(mix_at(with_lead(1.0), 10))
    assert report.noise_method == "lead_silence"
    assert 800 <= report.lead_ms <= 1100


def test_no_lead_in_silence_falls_back_to_minimum_statistics():
    s = speech_like(seed=3, seconds=2.0)[int(0.3 * SR):]  # speech starts at sample 0
    report = noise.analyze(mix_at(s, 5))
    assert report.noise_method == "min_stats"
    assert np.isfinite(report.snr_db) and report.snr_db < 15


@pytest.mark.parametrize("snr", [10, 5, 0])
def test_noisy_clip_comes_back_cleaner_same_length_no_clipping(snr):
    s = with_lead(1.0)
    noisy = mix_at(s, snr)
    out = noise.clean(noisy)
    assert out is not None
    assert out.dtype == np.float32 and out.shape == noisy.shape
    assert np.all(np.isfinite(out)) and np.abs(out).max() <= 1.0
    assert sdr(s, out) > sdr(s, noisy) + 2  # closer to the clean speech, by a clear margin


def test_gain_floor_slides_from_1_at_20_db_to_g_min_at_0_db():
    assert noise.gain_floor(25) == 1.0
    assert noise.gain_floor(20) == 1.0
    assert noise.gain_floor(10) == pytest.approx((1 + noise.G_MIN) / 2)
    assert noise.gain_floor(0) == pytest.approx(noise.G_MIN)
    assert noise.gain_floor(-5) == pytest.approx(noise.G_MIN)


def test_cleaning_removes_noise_but_keeps_most_of_the_speech():
    s = with_lead(1.0)
    noisy = mix_at(s, 5)
    out = noise.clean(noisy)
    lead = slice(int(0.1 * SR), int(0.6 * SR))  # noise only
    speech = slice(int(1.0 * SR), int(2.5 * SR))
    noise_drop_db = 10 * np.log10(np.mean(noisy[lead] ** 2) / np.mean(out[lead] ** 2))
    speech_drop_db = 10 * np.log10(np.mean(noisy[speech] ** 2) / np.mean(out[speech] ** 2))
    assert noise_drop_db > 6
    assert speech_drop_db < 3


@pytest.mark.parametrize("bad", [np.array([]), np.zeros(100), np.full(SR, np.nan), np.zeros((2, SR))])
def test_clean_returns_none_on_bad_input(bad):
    assert noise.clean(bad) is None


def test_digital_silence_and_pure_noise_return_none():
    assert noise.clean(np.zeros(SR, np.float32)) is None  # digital zeros: nothing to clean
    report = noise.analyze(0.01 * white(SR))  # noise but no speech
    assert np.isnan(report.snr_db)
    assert noise.clean(0.01 * white(SR)) is None


def test_int16_input_is_accepted():
    pcm = (mix_at(with_lead(1.0), 5) * 32767).astype(np.int16)
    assert noise.estimate_snr(pcm) < 10
    assert noise.clean(pcm) is not None


def test_trace_record_has_the_numbers_b7_needs():
    trace = noise.analyze(mix_at(with_lead(1.0), 10)).as_trace()
    assert set(trace) == {"snr_db", "gain_floor", "noise_method", "lead_ms"}
