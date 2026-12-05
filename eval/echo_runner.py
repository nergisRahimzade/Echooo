"""Run raw Whisper and the real Echo pipeline on recorded clips, offline (used by P3 and H6).

One simulated user per speaker, in an in-memory database (mongomock): the user's setup clips are
enrolled exactly as POST /enroll does (16 kHz WAV + voiceprint + text), then every test clip goes
through app.services.translate.translate(), the same code as POST /translate: Echo's Whisper
variants with the personal prompt, sound matching, the switches (NOISE_CLEANUP, RERANKER), and
the agent. After each test clip its utterance, versions and trace are removed again, so every
test clip is judged with only the setup clips in memory: nothing is learned between test clips
(learning is L8's job, eval/run_eval.py).

Raw Whisper = one plain call on the original file (no prompt, temperature 0, language forced).

Every result is cached in eval/cache/runs/<config>/<clip key>.json, so a second run makes no
API calls. <config> names what produced it (raw-<whisper model> or echo-<agent model>-noise_<x>-
reranker_<x>), so numbers from different models are never mixed.

Needs the real keys in backend/.env (GROQ_API_KEY or OPENAI_API_KEY; the agent's key for
LLM_PROVIDER: ANTHROPIC_API_KEY, or GEMINI_API_KEY with LLM_PROVIDER=gemini). MongoDB is not used.
mongomock-motor comes from backend/requirements-dev.txt.
Data rule: on Gemini's FREE tier Google may use and human-review what is sent. Use a billed Gemini
project (or Claude) for TORGO and any participant data.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
REPO_DIR = EVAL_DIR.parent
sys.path.insert(0, str(REPO_DIR / "backend"))

from app.config import read_env_values  # noqa: E402

for _k, _v in read_env_values().items():
    if _v and (_k.endswith("_API_KEY") or _k in ("WHISPER_MODEL", "AGENT_MODEL", "LLM_PROVIDER", "GEMINI_MODEL")):
        os.environ.setdefault(_k, _v)
os.environ.setdefault("MONGODB_URI", "unused")  # in-memory database only
os.environ.setdefault("ANTHROPIC_API_KEY", "unused")  # raw-Whisper-only runs never call the agent

CACHE_DIR = EVAL_DIR / "cache" / "runs"
RETRY_DELAY = 20.0  # seconds before retrying a rate-limited clip (grows per attempt)


def clip_key(clip: str) -> str:
    """A cache file name that stays unique for nested paths (TORGO reuses 0001.wav per session)."""
    return clip.replace("\\", "/").strip("/").replace("/", "__")


@dataclass
class TestClip:
    clip: str  # path relative to the clips folder
    text: str
    key_info: str | None = None


@dataclass
class SimUser:
    name: str
    setup: list[TestClip]
    test: list[TestClip]
    lang: str = "en"


def users_from_labels(labels: list | dict, only: list[str] | None = None) -> list[SimUser]:
    """Group labelled clips by "speaker" (TORGO) or into one "participant"; setup vs. held-out."""
    entries = labels if isinstance(labels, list) else [{"clip": k, **v} for k, v in labels.items()]
    users: dict[str, SimUser] = {}
    for e in entries:
        clip, text = e.get("clip") or e.get("file"), e.get("text") or e.get("true_text")
        split = str(e.get("split", "")).strip().lower()
        if not clip or not text or split not in ("setup", "heldout", "held-out", "held_out", "test"):
            continue
        name = e.get("speaker") or "participant"
        if only and name not in only:
            continue
        u = users.setdefault(name, SimUser(name, [], [], e.get("language", "en")))
        tc = TestClip(clip, text, e.get("key_info") or e.get("key"))
        (u.setup if split == "setup" else u.test).append(tc)
    return list(users.values())


def _settings_reset(**env: str) -> None:
    from app.config import get_settings

    for k, v in env.items():
        os.environ[k] = v
    get_settings.cache_clear()


def config_name(kind: str) -> str:
    from app.config import get_settings

    s = get_settings()
    if kind == "raw":
        return f"raw-{s.whisper_model or 'default'}"
    agent = s.gemini_model if s.llm_provider == "gemini" else s.agent_model  # LLM_PROVIDER switch
    return f"echo-{agent}-noise_{s.noise_cleanup}-reranker_{'on' if s.reranker else 'off'}"


async def raw_whisper(path: Path, lang: str) -> dict:
    from app.services.asr import transcribe

    t = await transcribe(path, language=lang, prompt=None, temperature=0.0)
    return {"output": t.text, "candidates": [t.text]}


@dataclass
class EchoSession:
    """One simulated user in a private in-memory database and a private uploads folder."""

    user: SimUser
    clips_dir: Path
    workdir: Path = field(default_factory=lambda: Path(tempfile.mkdtemp(prefix="echo-run-")))

    async def __aenter__(self):
        from bson import ObjectId
        from mongomock_motor import AsyncMongoMockClient

        from app import db as app_db

        _settings_reset(UPLOADS_DIR=str(self.workdir / "uploads"))
        self.db = AsyncMongoMockClient(tz_aware=True)["echo_eval"]
        app_db.set_db(self.db)
        self.user_id = str(ObjectId())
        self.user_doc = {"_id": ObjectId(self.user_id), "name": self.user.name, "main_language": self.user.lang,
                         "threshold": 0.8, "consent": True}
        await self.db.users.insert_one(dict(self.user_doc))
        for i, c in enumerate(self.user.setup):
            await self._enroll(c, i)
        return self

    async def __aexit__(self, *exc):
        from app import db as app_db

        app_db.set_db(None)
        shutil.rmtree(self.workdir, ignore_errors=True)

    def _upload(self, source: Path, name: str) -> str:
        from app.services import storage

        dst = storage.uploads_root() / self.user_id / f"{name}{source.suffix.lower()}"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dst)
        return dst.relative_to(storage.uploads_root()).as_posix()

    async def _enroll(self, c: TestClip, i: int) -> None:
        from datetime import UTC, datetime

        from bson import ObjectId

        from app.services.voiceprint import fingerprint_upload

        audio_path = self._upload(self.clips_dir / c.clip, f"enroll-{i}")
        fp = await fingerprint_upload(audio_path)
        await self.db.enrollment_samples.insert_one({
            "_id": ObjectId(), "user_id": self.user_id, "phrase_id": None, "text": c.text,
            "language": self.user.lang, "audio_path": audio_path, **fp, "created_at": datetime.now(UTC),
        })

    async def echo(self, source: Path, name: str) -> dict:
        """Run one file through the real pipeline; return what Echo chose and its guesses.

        Raises WhisperIncomplete if any Whisper guess failed (e.g. 429 rate limit): the live
        pipeline carries on with fewer guesses, but a test result made that way would be wrong,
        so it is not cached and the clip is retried on the next run.
        """
        from bson import ObjectId

        from app.services.translate import translate

        audio_path = self._upload(source, f"test-{name}")
        with WhisperFailures() as failures:
            body = await translate(self.db, dict(self.user_doc), f"eval-{name}", audio_path)
        if failures.messages:
            await self._forget()
            raise WhisperIncomplete(failures.messages[0][:200])
        doc = await self.db.utterances.find_one({"_id": ObjectId(body["utterance_id"])}) or {}
        trace = await self.db.traces.find_one({"sentence_id": body["sentence_id"]}) or {}
        await self._forget()
        return {
            "output": body.get("sentence", ""),
            "candidates": [{"text": c.get("text"), "audio": c.get("audio", "original")} for c in doc.get("candidates", [])],
            "noise": trace.get("noise") or doc.get("noise"),
            "action": body.get("action"),
            "score": body.get("score"),
            "timings": body.get("timings"),
        }


    async def _forget(self) -> None:
        """Forget the last test clip: every test clip sees only the setup clips."""
        await self.db.utterances.delete_many({"user_id": self.user_id})
        await self.db.sentence_versions.delete_many({"user_id": self.user_id})
        await self.db.traces.delete_many({"user_id": self.user_id})


class WhisperIncomplete(RuntimeError):
    """A Whisper guess failed while running a test clip; the result must not be kept."""


class WhisperFailures(logging.Handler):
    """Collects 'One Whisper guess failed' warnings from echo.asr while a clip runs."""

    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        if "Whisper" in msg and ("failed" in msg or "error" in msg.lower()):
            self.messages.append(msg)

    def __enter__(self):
        logging.getLogger("echo.asr").addHandler(self)
        logging.getLogger("echo.translate").addHandler(self)
        return self

    def __exit__(self, *exc):
        logging.getLogger("echo.asr").removeHandler(self)
        logging.getLogger("echo.translate").removeHandler(self)


def is_cached(config: str, key: str) -> bool:
    return (CACHE_DIR / config / f"{key}.json").exists()


def _rate_limited(exc: Exception) -> bool:
    text = str(exc)
    return isinstance(exc, WhisperIncomplete) or "429" in text or "rate limit" in text.lower()


async def cached(config: str, key: str, make, pacer: "Pacer | None" = None, calls: int = 1,
                 retries: int = 3) -> tuple[dict, bool]:
    """(result, came_from_cache). Waits for the Whisper budget before any real call.

    A rate-limited or incomplete run is retried (after the pacer frees up); anything still failing
    is returned with "error" and NOT cached, so the next run tries that clip again.
    """
    path = CACHE_DIR / config / f"{key}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8")), True
    last = None
    for attempt in range(retries + 1):
        if pacer:
            await pacer.wait(calls)
        try:
            result = await make()
            break
        except Exception as exc:  # one failed clip never stops the run
            last = exc
            if not _rate_limited(exc) or attempt == retries:
                return {"output": "", "error": f"{type(exc).__name__}: {exc}"[:300]}, False
            await asyncio.sleep(RETRY_DELAY * (attempt + 1))
    else:  # pragma: no cover
        return {"output": "", "error": str(last)[:300]}, False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    return result, False


class Pacer:
    """Keeps Whisper under its per-minute limit, counting CALLS, not clips.

    Groq's free tier allows 20 requests per minute per model. Raw Whisper = 1 call; an Echo clip
    = 2 calls to whisper-large-v3 (+1 to turbo, which has its own limit); with the noise filter on
    in a noisy room, the cleaned copy doubles that. `rpm` is the budget of large-v3 calls per
    minute (default 18, a little under the limit). Only ONE eval script may run at a time: two
    at once share the same limit.
    """

    def __init__(self, rpm: float | None = 18):
        self.rpm = rpm
        self.times: list[float] = []

    async def wait(self, calls: int = 1) -> None:
        if not self.rpm:
            return
        for _ in range(calls):
            while True:
                now = time.monotonic()
                self.times = [t for t in self.times if now - t < 60]
                if len(self.times) < self.rpm:
                    self.times.append(now)
                    break
                await asyncio.sleep(60 - (now - self.times[0]) + 0.05)


CALLS = {"raw": 1, "echo": 2, "echo_noisy": 4}
