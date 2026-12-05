"""H3-H4 Measure the noise and filter it: estimate_snr(audio), clean(audio) -> audio or None.

Works on the UNTRIMMED 16 kHz recording (services/audio.load_untrimmed): the silence before
speech is where the room is heard, so it must not be cut off or replaced with padded zeros.

STFT: 25 ms Hann windows (400 samples), 10 ms hop (160), 512-point FFT.
  Noise level per frequency = average power over the quiet frames before speech starts.
  SNR (dB) = 10 log10((speech power - noise power) / noise power), speech frames only.

clean(): a Wiener gain per time-frequency cell, never below a floor that slides with the SNR:
  floor = 1 at 20 dB or more (quiet room: nothing to do, clean returns None),
  floor = 0.1 at 0 dB or less, linear in between.
The gains are smoothed over neighbouring cells (no "musical noise" crackle), and the audio is
rebuilt at the same length. Any error, or a room too quiet to need it, returns None.
The original recording always goes to Whisper; the cleaned one is only an extra guess (H5).
"""

import logging

import numpy as np
from scipy.ndimage import uniform_filter
from scipy.signal import istft, stft

logger = logging.getLogger("echo.noise")

SAMPLE_RATE = 16_000
WIN = 400  # 25 ms
HOP = 160  # 10 ms
NFFT = 512
QUIET_SNR_DB = 20.0  # at or above: the room is quiet, do nothing
LOUD_SNR_DB = 0.0  # at or below: strongest allowed reduction
MIN_FLOOR = 0.1
MIN_NOISE_FRAMES = 5  # need at least 50 ms of room sound before speech to measure it
MAX_SNR_DB = 99.0  # digital silence before speech: report "very quiet", not infinity
_EPS = 1e-12


def _spectrum(audio: np.ndarray, sr: int = SAMPLE_RATE):
    _, _, X = stft(audio, fs=sr, window="hann", nperseg=WIN, noverlap=WIN - HOP, nfft=NFFT,
                   boundary="zeros", padded=True)
    return X  # (freq bins, frames)


def _speech_start(frame_db: np.ndarray) -> tuple[int, np.ndarray] | None:
    """(index of the first speech frame, mask of speech frames), or None if no speech stands out."""
    lo, hi = np.percentile(frame_db, 10), np.percentile(frame_db, 95)
    if hi - lo < 3.0:  # nothing rises above the room: no speech to measure against
        return None
    threshold = lo + 0.3 * (hi - lo)
    speech = frame_db > threshold
    start = int(np.argmax(speech))
    return start, speech


def _noise_profile(X: np.ndarray):
    """(noise power per frequency, speech frame mask, frame energies) or None."""
    power = np.abs(X) ** 2
    energy = power.sum(axis=0)
    found = _speech_start(10 * np.log10(energy + _EPS))
    if found is None:
        return None
    start, speech = found
    if start < MIN_NOISE_FRAMES:
        return None  # no room sound before speech: cannot measure (never guess from padding)
    noise_psd = power[:, :start].mean(axis=1)
    return noise_psd, speech, energy


def estimate_snr(audio: np.ndarray, sr: int = SAMPLE_RATE) -> float | None:
    """Signal-to-noise ratio in dB from the room sound before speech, or None if it cannot be
    measured (too short, no quiet lead-in, no speech, or bad input)."""
    try:
        audio = np.asarray(audio, dtype=np.float64)
        if audio.ndim != 1 or audio.size < WIN * (MIN_NOISE_FRAMES + 2) or not np.all(np.isfinite(audio)):
            return None
        profile = _noise_profile(_spectrum(audio, sr))
        if profile is None:
            return None
        noise_psd, speech, energy = profile
        noise_power = float(noise_psd.sum())
        speech_power = float(energy[speech].mean())
        if noise_power <= _EPS:
            return MAX_SNR_DB
        clean_power = max(speech_power - noise_power, _EPS)
        return float(min(MAX_SNR_DB, 10 * np.log10(clean_power / noise_power)))
    except Exception as exc:  # never let measuring break a request
        logger.warning("SNR estimate failed: %s", type(exc).__name__)
        return None


def gain_floor(snr_db: float) -> float:
    """1 at 20 dB or more, 0.1 at 0 dB or less, linear in between."""
    if snr_db >= QUIET_SNR_DB:
        return 1.0
    if snr_db <= LOUD_SNR_DB:
        return MIN_FLOOR
    return MIN_FLOOR + (1.0 - MIN_FLOOR) * (snr_db - LOUD_SNR_DB) / (QUIET_SNR_DB - LOUD_SNR_DB)


def clean(audio: np.ndarray, sr: int = SAMPLE_RATE, snr_db: float | None = None) -> np.ndarray | None:
    """Noise-reduced copy of `audio` (same length, float32 in [-1, 1]), or None when the room is
    quiet (SNR >= 20 dB), the noise cannot be measured, or anything goes wrong."""
    try:
        audio = np.asarray(audio, dtype=np.float64)
        snr = estimate_snr(audio, sr) if snr_db is None else snr_db
        if snr is None or snr >= QUIET_SNR_DB:
            return None
        X = _spectrum(audio, sr)
        profile = _noise_profile(X)
        if profile is None:
            return None
        noise_psd = profile[0][:, None]
        # Wiener gain from the a-posteriori SNR: xi = max(|X|^2 / N - 1, 0), G = xi / (1 + xi).
        xi = np.maximum(np.abs(X) ** 2 / (noise_psd + _EPS) - 1.0, 0.0)
        gain = xi / (1.0 + xi)
        gain = uniform_filter(gain, size=(3, 5), mode="nearest")  # smooth over 3 bins x 50 ms
        gain = np.maximum(gain, gain_floor(snr))
        _, out = istft(X * gain, fs=sr, window="hann", nperseg=WIN, noverlap=WIN - HOP, nfft=NFFT,
                       boundary=True)
        out = out[: audio.size]
        if out.size < audio.size:
            out = np.pad(out, (0, audio.size - out.size))
        if not np.all(np.isfinite(out)):
            return None
        return np.clip(out, -1.0, 1.0).astype(np.float32)
    except Exception as exc:  # any failure: no cleaned guess, the original still goes to Whisper
        logger.warning("Noise clean-up failed: %s", type(exc).__name__)
        return None
