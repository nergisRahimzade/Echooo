"""P5 TORGO cache (Nergis): run Whisper once per clip, save to eval/cache/torgo/<speaker>/<clip>.json.

Feeds L2 (eval/prior_torgo.py, the 5 prior speakers) and L8 (eval/run_eval.py --torgo, the 3 test
speakers). Both read only this cache, so Whisper is called once per clip, ever: a clip that already
has a cache file is skipped, and a run that stops halfway picks up where it left off.

Which clips:
  * the index is torgo_prompts/archive_prompts.json from eval/match_torgo_prompts.py (every wav in
    archive/ with its TORGO prompt); it is built on the fly when missing;
  * only TORGO's 8 dysarthric speakers (prior + test), status "matched", prompt read aloud
    (non-verbal tasks, picture descriptions and "xxx" are skipped: the same cleaning as
    eval/torgo_labels.py, so 'tear [as in ...]' keeps the word "tear");
  * one recording per prompt: the head mic, or the array mic when the head-mic file is missing or
    unusable. Usable = a readable WAV of 0.3 to 30 seconds: shorter files are cut-off recordings
    (M05 session 2 has 30 of 9-60 ms) and longer ones are a mic left running (a 3-minute "no"), so
    Whisper's text would not be the prompt and L2 would count made-up errors.

Whisper: the guesses Echo makes for a new user (app.services.asr.get_candidates, language forced to
English, no personal hint), or one plain call with --plain (temperature 0, no hint).

Cache file, one per clip (clip = S<session>_<number>, unique per speaker, sorted in session order):
    {"speaker": "M02", "clip": "S1_0001", "prompt": "the cleaned prompt", "raw_prompt": "...",
     "kind": "word", "wav": "archive/...wav", "session": 1, "number": "0001", "mic": "headMic",
     "mode": "echo", "whisper_model": "...", "cached_at": "...",
     "candidates": [{"text": "what Whisper heard", "readings": [...], "language": "en", "avg_logprob": ...}]}
Clips Whisper failed on get no file (they are retried next run) and are listed in
eval/cache/torgo/failures.json. A clip where even ONE of Echo's guesses failed counts as failed:
the live pipeline carries on with fewer guesses, but a cache made that way would be wrong for good.

Rate limit: Groq's free tier allows about 20 calls a minute per model. Calls are paced at --rpm
(default 18, eval/echo_runner.py's Pacer; each clip = 1 large-v3 call, plus 1 turbo call in the
default mode, which has its own limit) and a rate-limited clip is retried after a pause. Run only
one eval script at a time: they share the limit. If the daily cap stops a run, run it again later.

Needs GROQ_API_KEY or OPENAI_API_KEY in backend/.env. TORGO's terms allow academic, non-profit use;
the audio is sent to the Whisper provider, nowhere else.

Usage (from the repo root):
    python eval/cache_torgo.py --dry-run                 # what would be sent, no API calls
    python eval/cache_torgo.py                           # all 8 speakers
    python eval/cache_torgo.py --speakers M02 M05 --limit 40 --concurrency 2
    python eval/cache_torgo.py --rpm 0                   # no pacing (a paid plan with a higher limit)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import wave
from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Awaitable, Callable, Iterable

EVAL_DIR = Path(__file__).resolve().parent
REPO_DIR = EVAL_DIR.parent
sys.path.insert(0, str(REPO_DIR / "backend"))
sys.path.insert(0, str(EVAL_DIR))

import prior_torgo  # noqa: E402
from torgo_labels import clean_prompt  # noqa: E402

SPEAKERS = prior_torgo.PRIOR_SPEAKERS + prior_torgo.TEST_SPEAKERS
DEFAULT_CACHE_DIR = prior_torgo.DEFAULT_CACHE_DIR
DEFAULT_INDEX = REPO_DIR / "torgo_prompts" / "archive_prompts.json"
DEFAULT_ARCHIVE = REPO_DIR / "archive"
MIC_ORDER = ("headMic", "arrayMic")
MIN_SECONDS, MAX_SECONDS = 0.3, 30.0  # outside this, the recording is not one read-aloud prompt

RETRIES, RETRY_DELAY = 3, 20.0  # rate-limited clip: try again after 20 s, 40 s, 60 s

# path to a wav -> the guesses, each {"text": ..., anything else worth keeping}
Transcriber = Callable[[Path], Awaitable[list[dict]]]


class IncompleteGuesses(RuntimeError):
    """One of Echo's Whisper guesses failed for this clip: its result must not be cached."""


def rate_limited(exc: Exception) -> bool:
    text = str(exc)
    return isinstance(exc, IncompleteGuesses) or "429" in text or "rate limit" in text.lower()


@dataclass
class Job:
    speaker: str
    clip: str
    prompt: str
    raw_prompt: str
    kind: str
    wav: str  # relative to the repo root (the archive's parent), as in archive_prompts.json
    session: int
    number: str
    mic: str


def clip_name(session: int | None, number: str) -> str:
    return f"S{session or 0}_{number}"


def cache_path(cache_dir: Path, job: Job) -> Path:
    return cache_dir / job.speaker / f"{job.clip}.json"


def seconds(wav: Path) -> float | None:
    """Length of a WAV file, or None when it is missing, empty or not a readable WAV."""
    try:
        with wave.open(str(wav)) as w:
            return w.getnframes() / w.getframerate()
    except (OSError, EOFError, wave.Error, ZeroDivisionError):
        return None


def usable(wav: Path) -> bool:
    length = seconds(wav)
    return length is not None and MIN_SECONDS <= length <= MAX_SECONDS


def select(records: Iterable[dict], root: Path, speakers: Iterable[str] = SPEAKERS, limit: int | None = None) -> list[Job]:
    """One job per (speaker, session, prompt number): verbal prompt, head mic first, usable audio."""
    wanted = set(speakers)
    best: dict[tuple[str, int, str], dict] = {}
    for r in records:
        if r.get("speaker") not in wanted or r.get("status") != "matched" or r.get("mic") not in MIC_ORDER:
            continue
        if clean_prompt(r.get("prompt") or "") is None:
            continue
        key = (r["speaker"], r.get("session") or 0, r["number"])
        if key in best and MIC_ORDER.index(best[key]["mic"]) < MIC_ORDER.index(r["mic"]):
            continue  # a usable recording from a better mic is already chosen
        if usable(root / r["wav"]):
            best[key] = r

    jobs, per_speaker = [], Counter()
    for (speaker, session, number), r in sorted(best.items()):
        if limit is not None and per_speaker[speaker] >= limit:
            continue
        per_speaker[speaker] += 1
        prompt = clean_prompt(r["prompt"])
        jobs.append(Job(
            speaker=speaker, clip=clip_name(session, number), prompt=prompt, raw_prompt=r["prompt"],
            kind="word" if len(prompt.split()) == 1 else "sentence", wav=r["wav"],
            session=session, number=number, mic=r["mic"],
        ))
    return jobs


def record_for(job: Job, candidates: list[dict], mode: str, model: str | None) -> dict:
    return {
        "speaker": job.speaker, "clip": job.clip, "prompt": job.prompt, "raw_prompt": job.raw_prompt,
        "kind": job.kind, "wav": job.wav, "session": job.session, "number": job.number, "mic": job.mic,
        "mode": mode, "whisper_model": model, "cached_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "candidates": candidates,
    }


async def fill(jobs: list[Job], cache_dir: Path, root: Path, transcribe: Transcriber, mode: str = "echo",
               model: str | None = None, concurrency: int = 4, progress: Callable[[str], None] | None = None,
               pacer=None, retries: int = RETRIES, retry_delay: float = RETRY_DELAY) -> dict:
    """Run Whisper on every job without a cache file. Returns {"called", "cached", "failed": [...]}.

    pacer: anything with `async wait(calls)` (eval/echo_runner.py Pacer), awaited before every call.
    A rate-limited or incomplete clip is retried up to `retries` times; any other error is not.
    """
    todo = [j for j in jobs if not cache_path(cache_dir, j).exists()]
    sem = asyncio.Semaphore(max(1, concurrency))
    failed: list[dict] = []
    done = 0

    async def one(job: Job) -> None:
        nonlocal done
        async with sem:
            for attempt in range(retries + 1):
                if pacer:
                    await pacer.wait(1)
                try:
                    candidates = await transcribe(root / job.wav)
                    break
                except Exception as exc:  # keep going: one bad clip must not stop a 3,000-clip run
                    if not rate_limited(exc) or attempt == retries:
                        failed.append({"speaker": job.speaker, "clip": job.clip, "wav": job.wav,
                                       "error": f"{type(exc).__name__}: {exc}"[:300]})
                        return
                    await asyncio.sleep(retry_delay * (attempt + 1))
        path = cache_path(cache_dir, job)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")  # never leave half a file that would count as cached
        tmp.write_text(json.dumps(record_for(job, candidates, mode, model), ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
        done += 1
        if progress and (done % 25 == 0 or done == len(todo)):
            progress(f"  {done}/{len(todo)} cached")

    await asyncio.gather(*(one(j) for j in todo))
    failed.sort(key=lambda f: (f["speaker"], f["clip"]))
    return {"called": len(todo), "cached": len(jobs) - len(todo), "failed": failed}


# --- Whisper ---------------------------------------------------------------------------------------

def _guess(t) -> dict:
    return {"text": t.text, "readings": list(t.readings or [t.reading]), "language": t.language,
            "avg_logprob": t.avg_logprob, "no_speech_prob": t.no_speech_prob}


# The failed-guess warnings of the clip being transcribed. get_candidates only logs a failed guess
# and goes on; this context variable ties each warning to its own clip when clips run in parallel.
_CLIP_FAILURES: ContextVar[list[str] | None] = ContextVar("clip_failures", default=None)


class _GuessFailures(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        bucket = _CLIP_FAILURES.get()
        if bucket is not None and "Whisper guess failed" in record.getMessage():
            bucket.append(record.getMessage())


_HANDLER = _GuessFailures(level=logging.WARNING)


def whisper_transcriber(plain: bool, lang: str = "en") -> tuple[Transcriber, str]:
    """The real Whisper call (API keys from backend/.env). Returns (transcriber, model name)."""
    import scripts.confusion_counts  # noqa: F401  (loads API keys from backend/.env)
    from app.services import asr

    model = asr._provider()[1]
    log = logging.getLogger("echo.asr")
    if _HANDLER not in log.handlers:
        log.addHandler(_HANDLER)

    async def transcribe(wav: Path) -> list[dict]:
        if plain:
            return [_guess(await asr.transcribe(wav, language=lang))]
        bucket: list[str] = []
        token = _CLIP_FAILURES.set(bucket)
        try:
            guesses = await asr.get_candidates(wav, lang, None)
        finally:
            _CLIP_FAILURES.reset(token)
        if bucket:
            raise IncompleteGuesses(bucket[0][:200])
        return [_guess(t) for t in guesses]

    return transcribe, model


def make_pacer(rpm: float):
    """eval/echo_runner.py's Pacer (loaded only for a real run), or None for --rpm 0."""
    if not rpm:
        return None
    from echo_runner import Pacer

    return Pacer(rpm)


# --- CLI -------------------------------------------------------------------------------------------

def load_index(index: Path, archive: Path) -> list[dict]:
    if index.exists():
        return json.loads(index.read_text(encoding="utf-8"))
    import match_torgo_prompts

    records, _ = match_torgo_prompts.match(archive, index.parent)
    return records


def summary(jobs: list[Job]) -> str:
    by = Counter((j.speaker, j.kind) for j in jobs)
    mics = Counter((j.speaker, j.mic) for j in jobs)
    lines = [f"{'speaker':8} {'role':6} {'clips':>6} {'words':>6} {'sent':>6} {'arrayMic':>9}"]
    for spk in sorted({j.speaker for j in jobs}):
        role = "prior" if spk in prior_torgo.PRIOR_SPEAKERS else "test"
        n = by[(spk, "word")] + by[(spk, "sentence")]
        lines.append(f"{spk:8} {role:6} {n:6} {by[(spk, 'word')]:6} {by[(spk, 'sentence')]:6} {mics[(spk, 'arrayMic')]:9}")
    lines.append(f"Total {len(jobs)} clips")
    return "\n".join(lines)


def main(argv: list[str] | None = None, transcriber: tuple[Transcriber, str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--index", type=Path, default=DEFAULT_INDEX, help="archive_prompts.json from match_torgo_prompts.py")
    ap.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE)
    ap.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    ap.add_argument("--speakers", nargs="+", default=list(SPEAKERS))
    ap.add_argument("--limit", type=int, help="at most this many clips per speaker (session order)")
    ap.add_argument("--concurrency", type=int, default=4, help="clips sent to Whisper at the same time")
    ap.add_argument("--plain", action="store_true", help="one plain Whisper call per clip instead of Echo's guesses")
    ap.add_argument("--rpm", type=float, default=18, help="large-v3 calls per minute (0 = no pacing)")
    ap.add_argument("--dry-run", action="store_true", help="list what would be sent; no API calls")
    args = ap.parse_args(argv)

    unknown = set(args.speakers) - set(SPEAKERS)
    if unknown:
        print(f"Not a TORGO dysarthric speaker: {', '.join(sorted(unknown))}", file=sys.stderr)
        return 2
    root = args.archive.parent
    if not args.index.exists() and not args.archive.is_dir():
        print(f"No index ({args.index}) and no archive ({args.archive}): nothing to cache.", file=sys.stderr)
        return 1
    jobs = select(load_index(args.index, args.archive), root, args.speakers, args.limit)
    if not jobs:
        print("No usable TORGO clips found for those speakers.", file=sys.stderr)
        return 1

    print(summary(jobs))
    todo = sum(not cache_path(args.cache_dir, j).exists() for j in jobs)
    print(f"Already cached: {len(jobs) - todo}; to send to Whisper: {todo}")
    if args.dry_run or todo == 0:
        return 0

    transcribe, model = transcriber or whisper_transcriber(args.plain)
    pacer = None if transcriber else make_pacer(args.rpm)
    mode = "plain" if args.plain else "echo"
    if pacer:
        print(f"Paced at {args.rpm:g} calls a minute: about {todo / args.rpm:.0f} minutes.")
    result = asyncio.run(fill(jobs, args.cache_dir, root, transcribe, mode, model, args.concurrency, print, pacer))

    failures = args.cache_dir / "failures.json"
    if result["failed"]:
        failures.parent.mkdir(parents=True, exist_ok=True)
        failures.write_text(json.dumps(result["failed"], ensure_ascii=False, indent=1), encoding="utf-8")
    elif failures.exists():
        failures.unlink()
    print(f"Whisper runs: {result['called']} (failed: {len(result['failed'])}); cache: {args.cache_dir}")
    if result["failed"]:
        print(f"Failed clips listed in {failures}; run again to retry them.")
    return 0 if not result["failed"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
