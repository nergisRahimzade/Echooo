"""H6 Noise test (Hayley): does the noise filter help? NOISE_CLEANUP off vs. wiener on noisy clips.

Input: the noisy held-out mixes from eval/mix_noise.py (eval/noisy/heldout/manifest.json, room
noise 02 at 10 / 5 / 0 dB) and the labels (for each clip's speaker, true text and key info).
For every mix, the real pipeline runs twice in the same simulated user (eval/echo_runner.py):
NOISE_CLEANUP=off and NOISE_CLEANUP=wiener, everything else equal.

Judged by the fixed rule: meaning kept = key information in Echo's sentence. Reported per level:
"off x of N, on y of N", with W1's verdict (eval/metrics.w1_verdict: a gap of 3+ clips decides,
fixed before anyone looked). Also: how often the cleaned audio added the sentence Echo chose, and
the SNR Echo measured. --plot writes one before/after spectrogram for the slide.

Usage (from the repo root):
    python eval/mix_noise.py --labels L --out eval/noisy            # first
    python eval/noise_test.py --labels ~/Desktop/torgo/labels.json --clips-dir ~/Desktop/torgo
                              [--levels 10 5 0] [--limit 10] [--rpm 10] [--plot]
Writes eval/results/noise_test.json and appends to eval/results/noise_log.md.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR))

import echo_runner as runner  # noqa: E402
import metrics  # noqa: E402

RESULTS = EVAL_DIR / "results"
MODES = ("off", "wiener")


def kept(output: str, text: str, key: str | None) -> bool:
    return bool(metrics.key_info_kept(output, key or text))


async def run(args) -> dict:
    labels = json.loads(Path(args.labels).expanduser().read_text(encoding="utf-8"))
    clips_dir = Path(args.clips_dir).expanduser()
    noisy_dir = Path(args.noisy).expanduser()
    manifest = json.loads((noisy_dir / "heldout" / "manifest.json").read_text(encoding="utf-8"))
    mixes = {m["clip"]: m for m in manifest["clips"]}
    levels = [f"{float(lv):g}" for lv in args.levels]
    pacer = runner.Pacer(args.rpm)
    rows = []
    for user in runner.users_from_labels(labels, args.speakers):
        tests = [c for c in user.test if c.clip in mixes]
        tests = tests[: args.limit] if args.limit else tests
        if not tests:
            continue
        session = await runner.EchoSession(user, clips_dir).__aenter__()
        try:
            for c in tests:
                for level in levels:
                    mix = mixes[c.clip]["mixes"].get(level)
                    if not mix:
                        continue
                    src = noisy_dir / mix["file"]
                    row = {"user": user.name, "clip": c.clip, "level_db": level}
                    for mode in MODES:
                        runner._settings_reset(NOISE_CLEANUP=mode, UPLOADS_DIR=str(session.workdir / "uploads"))
                        config = runner.config_name("echo")
                        key = f"{runner.clip_key(c.clip)}__{level}dB"
                        calls = runner.CALLS["echo_noisy" if mode == "wiener" else "echo"]
                        res, _ = await runner.cached(config, key, lambda: session.echo(src, f"{key}-{mode}"),
                                                     pacer, calls)
                        row[mode] = {
                            "output": res.get("output", ""),
                            "kept": kept(res.get("output", ""), c.text, c.key_info),
                            "noise": res.get("noise"),
                            "from_cleaned": any(g.get("audio") == "cleaned" and metrics.tokens(g.get("text")) == metrics.tokens(res.get("output"))
                                                for g in res.get("candidates", [])),
                            **({"error": res["error"]} if res.get("error") else {}),
                        }
                        row.setdefault("config", {})[mode] = config
                    rows.append(row)
                    print(f"  {user.name} {c.clip} {level} dB: off {'Y' if row['off']['kept'] else 'n'}  "
                          f"on {'Y' if row['wiener']['kept'] else 'n'}")
        finally:
            await session.__aexit__(None, None, None)
    summary = {}
    for level in levels:
        at = [r for r in rows if r["level_db"] == level]
        off = sum(r["off"]["kept"] for r in at)
        on = sum(r["wiener"]["kept"] for r in at)
        snrs = [r["wiener"]["noise"]["snr_db"] for r in at if (r["wiener"].get("noise") or {}).get("snr_db") is not None]
        summary[level] = {"clips": len(at), "off": off, "on": on, "verdict": metrics.w1_verdict(on, off),
                          "on_from_cleaned_audio": sum(r["wiener"]["from_cleaned"] for r in at),
                          "measured_snr_median": sorted(snrs)[len(snrs) // 2] if snrs else None}
    total_off = sum(s["off"] for s in summary.values())
    total_on = sum(s["on"] for s in summary.values())
    summary["all"] = {"clips": len(rows), "off": total_off, "on": total_on,
                      "verdict": metrics.w1_verdict(total_on, total_off),
                      "errors": sum(bool(r["off"].get("error") or r["wiener"].get("error")) for r in rows)}
    return {"manifest_noise": manifest.get("noise"), "rows": rows, "summary": summary}


def table(report: dict) -> str:
    rows = report["rows"]
    configs = sorted({c for r in rows for c in r.get("config", {}).values()})
    lines = [f"\n## Noise test {datetime.now(UTC):%Y-%m-%d %H:%M} UTC",
             f"Noise: `{report.get('manifest_noise')}`. Runs: {', '.join(f'`{c}`' for c in configs) or '-'}. "
             "Meaning kept = key information in Echo's sentence. Preliminary, small sample.\n",
             "| level | clips | off | on (wiener) | chosen from cleaned audio | measured SNR (median) | W1 |",
             "|---|---|---|---|---|---|---|"]
    for level, s in report["summary"].items():
        n = s["clips"]
        snr = s.get("measured_snr_median")
        lines.append(f"| {level}{'' if level == 'all' else ' dB'} | {n} | {s['off']} of {n} | {s['on']} of {n} | "
                     f"{s.get('on_from_cleaned_audio', '-')} | {'-' if snr is None else f'{snr:.1f} dB'} | {s['verdict']} |")
    errors = report["summary"].get("all", {}).get("errors")
    if errors:
        lines.append(f"\n**{errors} run(s) failed (counted as not kept). Run the same command again to retry them "
                     "before using these numbers.**")
    return "\n".join(lines) + "\n"


def plot_spectrogram(report: dict, args, out: Path) -> Path | None:
    """One before/after spectrogram (noisiest level, first clip) for the slide."""
    import numpy as np
    from scipy.signal import stft

    sys.path.insert(0, str(runner.REPO_DIR / "backend"))
    from app.services import noise
    from app.services.audio import load_wav

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    noisy_dir = Path(args.noisy).expanduser()
    manifest = json.loads((noisy_dir / "heldout" / "manifest.json").read_text(encoding="utf-8"))
    level = f"{min(float(lv) for lv in args.levels):g}"
    for m in manifest["clips"]:
        mix = m["mixes"].get(level)
        if not mix:
            continue
        x = load_wav(noisy_dir / mix["file"])
        y = noise.clean(x)
        if y is None:
            continue
        fig, axes = plt.subplots(1, 2, figsize=(10, 3.2), sharey=True)
        for ax, sig, title in ((axes[0], x, f"Noisy ({level} dB)"), (axes[1], y, "After Echo's clean-up")):
            f, t, z = stft(sig, fs=noise.SAMPLE_RATE, nperseg=noise.WIN, noverlap=noise.WIN - noise.HOP, nfft=noise.NFFT)
            ax.pcolormesh(t, f / 1000, 20 * np.log10(np.abs(z) + 1e-6), shading="auto", vmin=-100, vmax=-20, cmap="magma")
            ax.set_title(title)
            ax.set_xlabel("seconds")
        axes[0].set_ylabel("kHz")
        fig.tight_layout()
        fig.savefig(out, dpi=150)
        plt.close(fig)
        return out
    return None


def run_and_restore(args) -> dict:
    """run(), then put NOISE_CLEANUP back the way it was (the switch is per process)."""
    import os

    before = os.environ.get("NOISE_CLEANUP")
    try:
        return asyncio.run(run(args))
    finally:
        if before is None:
            os.environ.pop("NOISE_CLEANUP", None)
        else:
            os.environ["NOISE_CLEANUP"] = before
        from app.config import get_settings

        get_settings.cache_clear()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="H6 noise test: NOISE_CLEANUP off vs. wiener")
    ap.add_argument("--labels", default=str(EVAL_DIR / "labels.json"))
    ap.add_argument("--clips-dir", default=str(EVAL_DIR / "clips"))
    ap.add_argument("--noisy", default=str(EVAL_DIR / "noisy"), help="mix_noise.py's --out folder")
    ap.add_argument("--levels", type=float, nargs="+", default=[10, 5, 0])
    ap.add_argument("--speakers", nargs="+")
    ap.add_argument("--limit", type=int, help="first N held-out clips per user")
    ap.add_argument("--rpm", type=float, default=18,
                    help="Whisper large-v3 calls per minute (Groq free tier: 20). Run ONE eval script at a time")
    ap.add_argument("--plot", action="store_true", help="also write eval/results/noise_spectrogram.png")
    ap.add_argument("--out", default=str(RESULTS / "noise_test.json"))
    args = ap.parse_args(argv)

    report = run_and_restore(args)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md = table(report)
    with (out.parent / "noise_log.md").open("a", encoding="utf-8") as f:
        f.write(md)
    print(md)
    if args.plot:
        try:
            png = plot_spectrogram(report, args, out.parent / "noise_spectrogram.png")
        except ImportError:
            print("No spectrogram: matplotlib is not installed (uv pip install matplotlib). The results above are saved.")
            return 0
        print(f"Spectrogram: {png}" if png else "No noisy clip needed cleaning; no spectrogram.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
