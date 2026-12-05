"""P3 (Hayley): raw Whisper vs. current Echo on the held-out clips.

The "before" numbers for everything else. For every held-out clip of every simulated user
(eval/echo_runner.py: setup clips enrolled, each test clip judged on its own):
  raw Whisper   one plain Whisper call on the original recording
  current Echo  the real pipeline (POST /translate's code) with the switches as set in .env
                (run it with NOISE_CLEANUP=off and RERANKER=off for the true baseline)

Judged by the fixed rule (eval/metrics.py): meaning kept = the key information is in the output.
Cancelled and failed attempts stay in the denominator. Reported per user and in total:
  meaning kept      raw x/N, Echo y/N
  fixed / broke     "fixed x of y wrong sentences, broke z of w right ones" (Echo vs. raw Whisper)
  WER               mean word error rate (backup slide only)
Every table names the Whisper and agent models that produced it.

Usage (from the repo root):
    python eval/baseline.py --labels ~/Desktop/torgo/labels.json --clips-dir ~/Desktop/torgo
                            [--speakers M02] [--limit 10] [--rpm 10] [--raw-only]
Writes eval/results/baseline.json and appends a table to eval/results/baseline.md.
Results are cached (eval/cache/runs/), so reruns are free; failed clips are retried.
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

import echo_runner as runner  # noqa: E402  (sets up keys and paths)
import metrics  # noqa: E402

RESULTS = EVAL_DIR / "results"


def judge(text: str, key: str | None, output: str) -> dict:
    return {"kept": bool(metrics.key_info_kept(output, key or text)), "wer": round(metrics.wer(text, output), 4)}


def summarise(rows: list[dict]) -> dict:
    n = len(rows)
    raw_kept = [r["raw"]["kept"] for r in rows]
    echo_kept = [r["echo"]["kept"] for r in rows if "echo" in r]
    out = {"clips": n, "raw_kept": sum(raw_kept),
           "errors": sum(bool(r.get("raw_error") or r.get("echo_error")) for r in rows),
           "raw_wer": round(sum(r["raw"]["wer"] for r in rows) / n, 4) if n else None}
    if len(echo_kept) == n and n:
        out.update({
            "echo_kept": sum(echo_kept),
            "echo_wer": round(sum(r["echo"]["wer"] for r in rows) / n, 4),
            "raw_wrong": sum(not r["raw"]["kept"] for r in rows),
            "fixed": sum(not r["raw"]["kept"] and r["echo"]["kept"] for r in rows),
            "raw_right": sum(r["raw"]["kept"] for r in rows),
            "broke": sum(r["raw"]["kept"] and not r["echo"]["kept"] for r in rows),
        })
    return out


def table(summaries: dict[str, dict], models: dict) -> str:
    lines = [f"\n## Baseline {datetime.now(UTC):%Y-%m-%d %H:%M} UTC",
             f"raw = `{models['raw']}`; Echo = `{models.get('echo', 'not run')}`. Meaning kept = key information "
             "in the output; failed/cancelled count as not kept. Preliminary, small sample.\n",
             "| user | clips | raw kept | Echo kept | fixed | broke | raw WER | Echo WER |",
             "|---|---|---|---|---|---|---|---|"]
    for name, s in summaries.items():
        n = s["clips"]
        if "echo_kept" in s:
            lines.append(f"| {name} | {n} | {s['raw_kept']}/{n} | {s['echo_kept']}/{n} | {s['fixed']} of {s['raw_wrong']} "
                         f"| {s['broke']} of {s['raw_right']} | {s['raw_wer']:.2f} | {s['echo_wer']:.2f} |")
        else:
            lines.append(f"| {name} | {n} | {s['raw_kept']}/{n} | - | - | - | {s['raw_wer']:.2f} | - |")
    t = summaries.get("total", {})
    if t.get("errors"):
        lines.append(f"\n**{t['errors']} clip(s) failed (counted as not kept). Run the same command again to retry "
                     "them before using these numbers.**")
    if "echo_kept" in t:
        lines.append(f"\nSlide line: fixed {t['fixed']} of {t['raw_wrong']} wrong sentences, broke {t['broke']} "
                     f"of {t['raw_right']} right ones (Echo vs. raw Whisper, {t['clips']} held-out clips).")
    return "\n".join(lines) + "\n"


async def run(args) -> dict:
    labels = json.loads(Path(args.labels).expanduser().read_text(encoding="utf-8"))
    clips_dir = Path(args.clips_dir).expanduser()
    users = runner.users_from_labels(labels, args.speakers)
    if not users:
        raise SystemExit("no users with setup and held-out clips in the labels")
    pacer = runner.Pacer(args.rpm)
    models = {"raw": runner.config_name("raw")}
    if not args.raw_only:
        models["echo"] = runner.config_name("echo")
    report = {"models": models, "users": {}, "summary": {}}
    all_rows = []
    for user in users:
        tests = user.test[: args.limit] if args.limit else user.test
        rows = []
        session = None
        try:
            if not args.raw_only:
                session = await runner.EchoSession(user, clips_dir).__aenter__()
            for c in tests:
                src, key = clips_dir / c.clip, runner.clip_key(c.clip)
                raw, _ = await runner.cached(models["raw"], key, lambda: runner.raw_whisper(src, user.lang),
                                             pacer, runner.CALLS["raw"])
                row = {"clip": c.clip, "text": c.text, "raw_output": raw.get("output", ""),
                       "raw": judge(c.text, c.key_info, raw.get("output", ""))}
                if raw.get("error"):
                    row["raw_error"] = raw["error"]
                if session:
                    echo, _ = await runner.cached(models["echo"], key, lambda: session.echo(src, key),
                                                  pacer, runner.CALLS["echo"])
                    row.update({"echo_output": echo.get("output", ""), "echo": judge(c.text, c.key_info, echo.get("output", ""))})
                    if echo.get("error"):
                        row["echo_error"] = echo["error"]
                rows.append(row)
                print(f"  {user.name} {c.clip}: raw {'Y' if row['raw']['kept'] else 'n'}"
                      + (f"  echo {'Y' if row['echo']['kept'] else 'n'}" if 'echo' in row else ""))
        finally:
            if session:
                await session.__aexit__(None, None, None)
        report["users"][user.name] = rows
        report["summary"][user.name] = summarise(rows)
        all_rows += rows
    report["summary"]["total"] = summarise(all_rows)
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="P3 baseline: raw Whisper vs. current Echo on held-out clips")
    ap.add_argument("--labels", default=str(EVAL_DIR / "labels.json"))
    ap.add_argument("--clips-dir", default=str(EVAL_DIR / "clips"))
    ap.add_argument("--speakers", nargs="+", help="only these users (TORGO speaker codes)")
    ap.add_argument("--limit", type=int, help="first N held-out clips per user (a cheap first run)")
    ap.add_argument("--rpm", type=float, default=18,
                    help="Whisper large-v3 calls per minute (Groq free tier: 20). Run ONE eval script at a time")
    ap.add_argument("--raw-only", action="store_true", help="raw Whisper only (no agent, no Echo)")
    ap.add_argument("--out", default=str(RESULTS / "baseline.json"))
    args = ap.parse_args(argv)

    report = asyncio.run(run(args))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md = table(report["summary"], report["models"])
    with (out.parent / "baseline.md").open("a", encoding="utf-8") as f:
        f.write(md)
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
