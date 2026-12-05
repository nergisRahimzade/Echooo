"""H3-H4 Measure the noise and filter it (Hayley): estimate_snr(audio), clean(audio) -> audio or None.

Runs on the UNTRIMMED 16 kHz mono recording (convert_to_wav_sync(..., trim=False)): the
silence before speech is where we hear the room. Never pad with zeros before measuring,
because digital zeros hold no noise and make every room look quiet.

Plan (System design, Stage 2):
  * STFT: 25 ms Hann windows, 10 ms hop, 512-point FFT at 16 kHz.
  * Noise level per frequency = average power over the non-speech frames before speech
    starts (at least 200 ms). With less lead-in silence, fall back to minimum statistics:
    the lowest smoothed power per bin over a sliding 1.5 s window.
  * SNR = 10 log10((P_speech - P_noise) / P_noise), from speech frames vs. the noise level.
  * Wiener gain G = max(xi / (1 + xi), G_floor), xi = max(|Y|^2 / N - 1, 0), with a floor
    that slides from 1 at SNR_HI (do nothing) to G_MIN at SNR_LO (full strength).
  * Gains are smoothed over neighbouring frames and bins (no musical-noise crackle), and
    the inverse STFT keeps the same length and sample rate.

clean() returns None when the room is quiet (SNR >= SNR_HI), when no speech is found, or on
any error: the original audio always goes to Whisper, and a cleaned copy is only an extra
guess (H5). analyze() returns the numbers for the trace (B7).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.ndimage import minimum_filter1d, uniform_filter, uniform_filter1d
from scipy.signal import istft, stft

SAMPLE_RATE = 16_000
WIN = 400  # 25 ms
HOP = 160  # 10 ms
NFFT = 512

SNR_HI = 20.0  # dB: at or above, skip clean-up entirely
SNR_LO = 0.0  # dB: at or below, clean-up at full strength
G_MIN = 0.1  # strongest allowed gain (-20 dB)

MIN_LEAD_FRAMES = 20  # 200 ms of silence before speech, else minimum statistics
MINSTAT_FRAMES = 150  # 1.5 s sliding window for the minimum-statistics fallback
MINSTAT_SMOOTH = 5  # frames of power smoothing before taking the minimum
MINSTAT_BIAS = 1.5  # the minimum of a noisy power under-reads its mean; correct for it
ONSET_DB = 3.0  # speech starts where the smoothed level first rises this far above the quietest part
SPEECH_DB = 2.0  # a frame counts as speech when it is this far above the noise level
SNR_CAP = 100.0  # digital silence: report a very quiet room instead of infinity
EPS = 1e-12


@dataclass
class NoiseReport:
    snr_db: float
    gain_floor: float
    noise_method: str  # "lead_silence" | "min_stats" | "none"
    lead_ms: int  # silence found before speech
    speech_frames: int

    def as_trace(self) -> dict:
        return {"snr_db": round(self.snr_db, 2), "gain_floor": round(self.gain_floor, 3),
                "noise_method": self.noise_method, "lead_ms": self.lead_ms}


def _as_float(audio) -> np.ndarray:
    x = np.asarray(audio)
    if x.ndim != 1:
        raise ValueError("expected mono audio (1-D array)")
    if np.issubdtype(x.dtype, np.integer):
        x = x.astype(np.float32) / 32768.0
    x = x.astype(np.float64)
    if x.size < WIN * 3:
        raise ValueError("audio too short to measure (need at least 75 ms)")
    if not np.all(np.isfinite(x)):
        raise ValueError("audio contains NaN or infinity")
    return x


def _stft(x: np.ndarray) -> np.ndarray:
    _, _, Y = stft(x, fs=SAMPLE_RATE, window="hann", nperseg=WIN, noverlap=WIN - HOP, nfft=NFFT,
                   boundary="zeros", padded=True)
    return Y  # (bins, frames)


def _first_speech_frame(frame_db: np.ndarray) -> int:
    """First frame where the smoothed level rises clearly above the quietest part of the clip."""
    smooth = uniform_filter1d(frame_db, size=5, mode="nearest")
    floor = np.percentile(smooth, 10)
    hits = np.flatnonzero(smooth > floor + ONSET_DB)
    return max(0, int(hits[0]) - 2) if hits.size else frame_db.size


def _noise_psd(P: np.ndarray) -> tuple[np.ndarray, str, int]:
    """Noise power per bin, how it was found, and how much lead-in silence there was (frames)."""
    frame_db = 10 * np.log10(P.sum(axis=0) + EPS)
    onset = _first_speech_frame(frame_db)
    lead = max(0, onset - 2)  # keep a small margin before the onset
    if lead >= P.shape[1] - 1:  # no rise at all: no lead-in to trust, use minimum statistics
        lead = 0
    if lead >= MIN_LEAD_FRAMES:
        return P[:, 1:lead].mean(axis=1), "lead_silence", lead  # frame 0 is half window padding
    smooth = uniform_filter1d(P, size=MINSTAT_SMOOTH, axis=1, mode="nearest")
    window = min(MINSTAT_FRAMES, P.shape[1])
    minimum = minimum_filter1d(smooth, size=window, axis=1, mode="nearest")
    return MINSTAT_BIAS * np.median(minimum, axis=1), "min_stats", lead


def gain_floor(snr_db: float) -> float:
    t = np.clip((snr_db - SNR_LO) / (SNR_HI - SNR_LO), 0.0, 1.0)
    return float(G_MIN + (1.0 - G_MIN) * t)


def _measure(x: np.ndarray):
    Y = _stft(x)
    P = np.abs(Y) ** 2
    N, method, lead = _noise_psd(P)
    noise_frame_power = float(N.sum())
    frame_power = P.sum(axis=0)
    speech = frame_power > noise_frame_power * 10 ** (SPEECH_DB / 10)
    if noise_frame_power <= EPS:  # digital silence: any sound at all is speech
        speech = frame_power > EPS
    if not speech.any():
        report = NoiseReport(float("nan"), 1.0, "none", lead * HOP * 1000 // SAMPLE_RATE, 0)
        return Y, N, report
    p_speech = float(frame_power[speech].mean())
    if noise_frame_power <= EPS:
        snr = SNR_CAP
    else:
        snr = 10 * np.log10(max(p_speech - noise_frame_power, EPS) / noise_frame_power)
        snr = float(min(snr, SNR_CAP))
    report = NoiseReport(snr, gain_floor(snr), method, lead * HOP * 1000 // SAMPLE_RATE, int(speech.sum()))
    return Y, N, report


def analyze(audio) -> NoiseReport:
    """SNR, gain floor and how the noise was measured. Raises ValueError on unusable audio."""
    return _measure(_as_float(audio))[2]


def estimate_snr(audio) -> float:
    """Utterance SNR in dB (nan if no speech was found). Raises ValueError on unusable audio."""
    return analyze(audio).snr_db


def clean(audio) -> np.ndarray | None:
    """Wiener-cleaned copy (float32, same length), or None if quiet, no speech, or any error."""
    try:
        x = _as_float(audio)
        Y, N, report = _measure(x)
        if not np.isfinite(report.snr_db) or report.snr_db >= SNR_HI:
            return None
        P = np.abs(Y) ** 2
        xi = np.maximum(P / (N[:, None] + EPS) - 1.0, 0.0)
        G = np.maximum(xi / (1.0 + xi), report.gain_floor)
        G = uniform_filter(G, size=(3, 3), mode="nearest")  # smooth over bins and frames
        G = np.clip(G, report.gain_floor, 1.0)
        _, y = istft(G * Y, fs=SAMPLE_RATE, window="hann", nperseg=WIN, noverlap=WIN - HOP, nfft=NFFT,
                     boundary=True)
        y = y[: x.size]
        if y.size < x.size:
            y = np.pad(y, (0, x.size - y.size))
        if not np.all(np.isfinite(y)):
            return None
        return np.clip(y, -1.0, 1.0).astype(np.float32)
    except Exception:
        return None
