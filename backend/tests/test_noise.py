"""H3-H4: quiet clips read above 20 dB; clean() returns None in a quiet room.

Synthetic 16 kHz clips: 0.5 s of room sound, then 1 s of a speech-like voiced sound (harmonics of
a 150 Hz pitch with a syllable-rate envelope), then 0.3 s of room sound. Noise is white noise
added at a chosen level, so the true SNR is known.
"""

import numpy as np
import pytest

from app.services import noise

SR = 16_000


def speech_like(seconds=1.0, amp=0.3, seed=0):
    t = np.arange(int(seconds * SR)) / SR
    voiced = sum(np.sin(2 * np.pi * 150 * k * t) / k for k in range(1, 12))
    envelope = 0.55 + 0.45 * np.sin(2 * np.pi * 4 * t)  # ~4 syllables a second
    sig = voiced * envelope
    return (amp * sig / np.max(np.abs(sig))).astype(np.float64)


def clip(noise_rms=1e-4, seed=0):
    rng = np.random.default_rng(seed)
    speech = speech_like()
    audio = np.concatenate([np.zeros(int(0.5 * SR)), speech, np.zeros(int(0.3 * SR))])
    return audio + rng.normal(0, noise_rms, audio.size), speech


def test_quiet_clip_reads_above_20_db():
    audio, _ = clip(noise_rms=1e-4)
    assert noise.estimate_snr(audio) > 20


def test_snr_drops_as_noise_is_added():
    snrs = [noise.estimate_snr(clip(noise_rms=r)[0]) for r in (1e-4, 0.003, 0.01, 0.03, 0.08)]
    assert all(s is not None for s in snrs)
    assert snrs == sorted(snrs, reverse=True), snrs
    assert snrs[0] > 20 and snrs[-1] < 10


def test_snr_cannot_be_measured_without_room_sound_before_speech():
    speech = speech_like() + np.random.default_rng(1).normal(0, 0.01, SR)
    assert noise.estimate_snr(speech) is None  # speech from the first sample: never guess


def test_digital_silence_before_speech_is_very_quiet_not_infinite():
    audio = np.concatenate([np.zeros(int(0.5 * SR)), speech_like()])
    assert noise.estimate_snr(audio) == noise.MAX_SNR_DB


@pytest.mark.parametrize("bad", [np.array([]), np.zeros(100), np.full(SR, np.nan), np.zeros((2, SR))])
def test_bad_input_gives_none(bad):
    assert noise.estimate_snr(bad) is None
    assert noise.clean(bad) is None


def test_gain_floor_slides_from_1_at_20_db_to_0_1_at_0_db():
    assert noise.gain_floor(25) == 1.0 and noise.gain_floor(20) == 1.0
    assert noise.gain_floor(0) == pytest.approx(0.1) and noise.gain_floor(-5) == pytest.approx(0.1)
    assert noise.gain_floor(10) == pytest.approx(0.55)


def test_quiet_room_returns_none():
    audio, _ = clip(noise_rms=1e-4)
    assert noise.clean(audio) is None


def test_noisy_clip_gets_cleaner_same_length_no_crackle():
    audio, speech = clip(noise_rms=0.03, seed=3)
    out = noise.clean(audio)
    assert out is not None and out.shape == audio.shape and out.dtype == np.float32
    assert np.all(np.abs(out) <= 1.0)
    lead = slice(0, int(0.45 * SR))  # room sound only
    # Noise turned down only as much as the noise calls for: to about the floor for this SNR.
    ratio = np.std(out[lead]) / np.std(audio[lead])
    assert ratio < 0.9 and ratio <= noise.gain_floor(noise.estimate_snr(audio)) * 1.1
    body = slice(int(0.5 * SR), int(1.5 * SR))
    # Closer to the clean speech than the noisy input was.
    err_in = np.mean((audio[body] - speech) ** 2)
    err_out = np.mean((out[body] - speech) ** 2)
    assert err_out < err_in
    # No crackle: no sample-to-sample jumps bigger than the noisy input had.
    assert np.max(np.abs(np.diff(out))) <= np.max(np.abs(np.diff(audio)))


def test_reduction_never_exceeds_the_floor_for_the_snr():
    audio, _ = clip(noise_rms=0.03, seed=4)
    snr = noise.estimate_snr(audio)
    out = noise.clean(audio)
    lead = slice(int(0.05 * SR), int(0.45 * SR))
    # Pure noise region: attenuated, but not below the floor's amplitude (minus some slack).
    ratio = np.std(out[lead]) / np.std(audio[lead])
    assert ratio >= noise.gain_floor(snr) * 0.8
