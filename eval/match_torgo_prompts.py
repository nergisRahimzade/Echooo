"""Match every TORGO wav in archive/ with its official prompt text (feeds P5 / L2 / L8).

archive/ is the audio-only TORGO repack: archive/<F_Dys|M_Dys|...>/wav_<mic>_<speaker>[S<n>]/
wav_<mic>_<speaker>[S<n>]_<NNNN>.wav. The clip numbers are TORGO's own, so each wav maps to
torgo_prompts/<speaker>/Session<n>[...]/prompts/<NNNN>.txt (extracted from the official
F.tar.bz2 / M.tar.bz2). A folder without S<n> (e.g. F01) belongs to the speaker's only session.

Writes (all local, git-ignored):
    torgo_prompts/archive_prompts.json   one record per wav (prompt is null when TORGO has none)
    torgo_prompts/archive_prompts.csv    same, for spreadsheets
    <wav path>.txt                       prompt next to each wav that has one (--no-sidecars to skip)

status per wav: matched | empty_audio (prompt found, wav is 0 bytes) | no_prompt (TORGO ships no
prompt for that number) | stray_file (not a TORGO clip name, e.g. "_0094.wavTMP.wav") |
no_prompts_downloaded (that speaker's prompts are not in torgo_prompts/, e.g. the controls).

Usage (from the repo root):
    python eval/match_torgo_prompts.py [--archive archive] [--prompts torgo_prompts] [--no-sidecars]
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent

FOLDER = re.compile(r"^wav_(?P<mic>headMic|arrayMic)_(?P<speaker>[FM]C?\d\d)(?:S(?P<session>\d+))?$")
CLIP = re.compile(r"_(?P<num>\d{4})$")
# Same rule as eval/prior_torgo.py is_verbal: bracketed instructions and image prompts are not read aloud.
NON_VERBAL = re.compile(r"[\[\]/\\]|\.(jpg|jpeg|png|bmp|gif)\b", re.IGNORECASE)


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    return " ".join(text.split())


def kind_of(prompt: str) -> str:
    if not prompt or NON_VERBAL.search(prompt) or not any(c.isalpha() for c in prompt):
        return "non_verbal"
    return "word" if len(prompt.split()) == 1 else "sentence"


def status_of(wav: Path, num: str | None, pdir: Path | None, prompt: str | None) -> str:
    """matched | stray_file (not a TORGO clip name) | no_prompts_downloaded | no_prompt (TORGO has none)."""
    if num is None:
        return "stray_file"
    if pdir is None:
        return "no_prompts_downloaded"
    if prompt is None:
        return "no_prompt"
    return "empty_audio" if wav.stat().st_size == 0 else "matched"


def session_dirs(prompts_root: Path, speaker: str) -> dict[str, Path]:
    """Map session number -> prompts dir. 'Session2_3' counts as session 2."""
    out = {}
    for d in sorted((prompts_root / speaker).glob("Session*")):
        m = re.match(r"Session(\d+)", d.name)
        if m and (d / "prompts").is_dir():
            out.setdefault(str(int(m.group(1))), d / "prompts")
    return out


def match(archive: Path, prompts_root: Path) -> tuple[list[dict], list[str]]:
    records, problems = [], []
    for folder in sorted(p for p in archive.glob("*/*") if p.is_dir()):
        m = FOLDER.match(folder.name)
        if not m:
            problems.append(f"unrecognised folder: {folder}")
            continue
        speaker, mic, session = m["speaker"], m["mic"], (str(int(m["session"])) if m["session"] else None)
        sessions = session_dirs(prompts_root, speaker)
        if session is None and len(sessions) == 1:
            session = next(iter(sessions))
        pdir = sessions.get(session) if session else None
        for wav in sorted(folder.glob("*.wav")):
            c = CLIP.search(wav.stem)
            num = c["num"] if c else None
            ptxt = pdir / f"{num}.txt" if pdir and num else None
            prompt = read_text(ptxt) if ptxt and ptxt.exists() else None
            records.append({
                "clip": wav.stem,
                "wav": wav.relative_to(archive.parent).as_posix(),
                "group": folder.parent.name,
                "speaker": speaker,
                "session": int(session) if session else None,
                "mic": mic,
                "number": num,
                "prompt_file": ptxt.relative_to(prompts_root.parent).as_posix() if prompt is not None else None,
                "prompt": prompt,
                "kind": kind_of(prompt) if prompt is not None else None,
                "status": status_of(wav, num, pdir, prompt),
            })
    return records, problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--archive", type=Path, default=REPO_DIR / "archive")
    ap.add_argument("--prompts", type=Path, default=REPO_DIR / "torgo_prompts")
    ap.add_argument("--no-sidecars", action="store_true")
    args = ap.parse_args(argv)

    records, problems = match(args.archive, args.prompts)
    out_json = args.prompts / "archive_prompts.json"
    out_json.write_text(json.dumps(records, ensure_ascii=False, indent=1), encoding="utf-8")
    with (args.prompts / "archive_prompts.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(records[0]))
        w.writeheader()
        w.writerows(records)

    if not args.no_sidecars:
        for r in records:
            if r["prompt"] is not None:
                (args.archive.parent / r["wav"]).with_suffix(".txt").write_text(r["prompt"] + "\n", encoding="utf-8")

    by_folder: dict[str, Counter] = defaultdict(Counter)
    for r in records:
        key = Path(r["wav"]).parent.as_posix()
        by_folder[key]["wavs"] += 1
        by_folder[key][r["kind"] or "missing"] += 1
    print(f"{'folder':45} {'wavs':>5} {'word':>5} {'sent':>5} {'nonv':>5} {'miss':>5}")
    for key, c in sorted(by_folder.items()):
        print(f"{key:45} {c['wavs']:5} {c['word']:5} {c['sentence']:5} {c['non_verbal']:5} {c['missing']:5}")
    print(f"\nTotal {len(records)} wavs")
    print(" by kind:  ", dict(Counter(r["kind"] or "none" for r in records)))
    print(" by status:", dict(Counter(r["status"] for r in records)))
    for p in problems:
        print("WARN", p, file=sys.stderr)
    print(f"Wrote {out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
