"""The full translate pipeline: one recording in, one clear sentence + a decision out.

audio clean-up -> (Whisper candidates || sound matching || memory look-ups)
-> [RERANKER=on: phrase-bank guesses (L4) + reranker top 5 (L5)] -> agent -> score
-> action "speak" (score >= the user's threshold) or "check" (ask the user first).
The trace (B7) records the guesses, their scores and the agent's choice.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from bson import ObjectId

from app.agent.run import AgentError, AgentResult, interpret
from app.agent.tools import ToolContext, get_personal_words, get_recent_turns
from app.config import get_settings
from app.services import audio as audio_io
from app.services import noise, sentence_versions, storage
from app.services.traces import record_trace_fields
from app.services.learning import approve_unanswered_spoken
from app.services.rerank import RerankResult, rerank_for_user
from app.services.asr import ASRError, Transcript, build_prompt, get_candidates
from app.services.scoring import combined_score
from app.services.sound_match import SoundMatch, match_sound, not_this
from app.text import normalize
from app.services.voiceprint import Voiceprint, fingerprint_upload

logger = logging.getLogger("echo.translate")

# A "both" user's languages, and how they are named to the agent.
MIXED_LANGUAGES = ["tr", "en"]
LANGUAGE_NAMES = {"tr": "Turkish", "en": "English"}


def describe_readings(c: Transcript) -> str:
    """e.g. '[read as Turkish, read as English, auto-detected English; certainty high]'."""
    parts = []
    for r in c.readings or [c.reading]:
        if r.startswith("auto:"):
            parts.append(f"auto-detected {LANGUAGE_NAMES.get(r[5:], r[5:])}")
        else:
            parts.append(f"read as {LANGUAGE_NAMES.get(r, r)}")
    return f"[{', '.join(parts)}; certainty {c.certainty}]"

# Guesses the user rejected this recently in the same conversation are shown as "not this".
REJECTED_WINDOW = timedelta(minutes=3)


@dataclass
class Timer:
    marks: dict[str, float] = field(default_factory=dict)
    _t0: float = field(default_factory=time.perf_counter)
    _last: float = field(default_factory=time.perf_counter)

    def mark(self, step: str) -> None:
        now = time.perf_counter()
        self.marks[step] = round(now - self._last, 3)
        self._last = now

    @property
    def total(self) -> float:
        return round(time.perf_counter() - self._t0, 3)


async def recent_rejections(db, user_id: str, session_id: str) -> list[str]:
    since = datetime.now(UTC) - REJECTED_WINDOW
    cursor = db.utterances.find(
        {"user_id": user_id, "session_id": session_id, "status": "rejected", "created_at": {"$gte": since}},
        {"sentence": 1},
    ).sort("created_at", -1).limit(3)
    return [d["sentence"] async for d in cursor if d.get("sentence")]


async def attempt_number(db, user_id: str, session_id: str) -> int:
    """1 for a new message; 2, 3... when the user is repeating after thumbs-down."""
    attempt = 1
    cursor = db.utterances.find({"user_id": user_id, "session_id": session_id, "speaker": {"$ne": "other"}}).sort("created_at", -1).limit(5)
    async for d in cursor:
        if d.get("status") != "rejected":
            break
        attempt += 1
    return attempt


def _whisper_language(main_language: str) -> str | None:
    """Force the user's language, or auto-detect per recording for mixed-language users."""
    return None if main_language == "both" else main_language


def _output_language(agent_lang: str, candidates: list[Transcript], main_language: str) -> str:
    """tr/en for the voice: the agent's answer, else what Whisper detected, else the user's setting."""
    if agent_lang in ("tr", "en"):
        return agent_lang
    detected = next((c.language for c in candidates if c.language in ("tr", "en")), None)
    if detected:
        return detected
    return main_language if main_language in ("tr", "en") else "tr"


async def rerank_step(db, user_id: str, candidates: list[Transcript], matches: list[SoundMatch], main_language: str) -> RerankResult | None:
    """L6: L4 + L5 before the agent. Never stops the user: on any error, carry on without it."""
    try:
        return await rerank_for_user(db, user_id, candidates, [(m.text, m.score) for m in matches], main_language)
    except Exception:
        logger.exception("Reranker failed; continuing without it")
        return None


async def translate(db, user: dict, session_id: str, audio_path: str) -> dict:
    """Run the pipeline on an already-saved upload. Returns the API response body."""
    timer = Timer()
    user_id = str(user["_id"])
    main_language = user.get("main_language", "tr")

    # Sentences spoken earlier that never got a thumbs-down are approved (and learned) first.
    await approve_unanswered_spoken(db, user_id)

    ctx = ToolContext(db=db, user_id=user_id, session_id=session_id)
    # Audio clean-up and memory look-ups don't depend on each other: run them together.
    fp, (prompt, words, turns, rejected, attempt) = await asyncio.gather(
        fingerprint_upload(audio_path),  # 16 kHz WAV + voiceprint (raises AudioError)
        asyncio.gather(
            build_prompt(db, user_id, language=main_language),
            get_personal_words(ctx),
            get_recent_turns(ctx),
            recent_rejections(db, user_id, session_id),
            attempt_number(db, user_id, session_id),
        ),
    )
    wav = storage.absolute_path(fp["wav_path"])
    timer.mark("audio+memory")

    async def whisper(path: Path) -> list[Transcript]:
        try:
            return await get_candidates(
                path,
                _whisper_language(main_language),
                prompt or None,
                languages=MIXED_LANGUAGES if main_language == "both" else None,
            )
        except ASRError as exc:
            logger.error("Whisper failed: %s", exc)
            return []

    noise_mode = get_settings().noise_cleanup
    noise_info: dict = {}

    async def candidates_task() -> list[Transcript]:
        # H5: the original recording always goes to Whisper. With NOISE_CLEANUP=wiener, a cleaned
        # copy goes too, in parallel, as extra guesses only; a quiet room makes no extra call.
        if noise_mode != "wiener":
            return await whisper(Path(wav))
        original = asyncio.create_task(whisper(Path(wav)))
        noise_info.update(await noise_step(storage.absolute_path(audio_path), Path(wav)))
        cleaned = await whisper(noise_info["cleaned_path"]) if noise_info.get("cleaned_path") else []
        return merge_audio_guesses(await original, cleaned)

    query = Voiceprint(vector=fp["audio_vector"], frames=fp["audio_frames"])
    candidates, matches, wrong_before = await asyncio.gather(
        candidates_task(),
        match_sound(None, user_id, db, query=query),
        not_this(query, user_id, db),
    )
    # "Not this": guesses rejected in this conversation + wrong guesses for similar-sounding recordings.
    rejected = list(dict.fromkeys([*rejected, *wrong_before]))[:5]
    timer.mark("whisper+sound")

    reranker_on = bool(get_settings().reranker)
    ranked = await rerank_step(db, user_id, candidates, matches, main_language) if reranker_on else None
    if reranker_on:
        timer.mark("rerank")

    cand_texts = [c.text for c in candidates]
    match_pairs = [(m.text, m.score) for m in matches]
    # Mixed-language users: tell the agent which language each reading was forced into.
    agent_candidates = (
        [(c.text, describe_readings(c)) for c in candidates]
        if main_language == "both"
        else cand_texts
    )
    try:
        result = await interpret(
            ctx,
            agent_candidates,
            [(m.text, m.score, m.corrected) for m in matches],
            main_language,
            personal_words=[(w["word"], w["kind"]) for w in words],
            recent_turns=[(t["speaker"], t["text"]) for t in turns],
            rejected=rejected,
            ranked=ranked.for_agent() if ranked else None,
        )
    except AgentError as exc:
        # Never stop the user: fall back to the best guess with a low confidence, which
        # always means "check with the user first", never "speak".
        logger.error("Agent failed, using fallback: %s", exc)
        fallback = (ranked.best if ranked else None) or (cand_texts[0] if cand_texts else (matches[0].text if matches else ""))
        result = AgentResult(sentence=fallback, confidence=0.3, language="mixed", reason=f"Agent unavailable: {exc}")
    timer.mark("agent")

    score = combined_score(result.confidence, cand_texts, result.sentence, match_pairs)
    threshold = float(user.get("threshold", get_settings().default_threshold))
    action = "speak" if result.sentence and score.score >= threshold else "check"
    language = _output_language(result.language, candidates, main_language)

    utterance_id = ObjectId()
    now = datetime.now(UTC)
    doc = {
        "_id": utterance_id,
        "user_id": user_id,
        "session_id": session_id,
        "speaker": "user",
        "audio_path": audio_path,
        **fp,
        "candidates": [
            {"text": c.text, "language": c.language, "prompt_used": c.prompt_used, "temperature": c.temperature, "avg_logprob": c.avg_logprob, "audio": c.audio}
            for c in candidates
        ],
        "sound_matches": [{"text": m.text, "score": m.score, "source": m.source, "ref_id": m.ref_id, "corrected": m.corrected} for m in matches],
        "sentence": result.sentence,
        "language": language,
        "agent": {"confidence": result.confidence, "language": result.language, "reason": result.reason, "tool_calls": result.tool_calls},
        "score": score.as_dict(),
        "threshold": threshold,
        "action": action,
        # Spoken sentences are part of the conversation right away; checks wait for a thumbs up.
        "status": "spoken" if action == "speak" else "pending",
        "attempt": attempt,
        "created_at": now,
    }
    timer.mark("score")
    doc["timings"] = {**timer.marks, "total": timer.total}
    await db.utterances.insert_one(doc)
    # B3: recognition's sentence becomes version 1 (sentence_id = utterance id). Nothing heard: no version.
    version = await sentence_versions.create_first_version(db, str(utterance_id), user_id, result.sentence) if result.sentence else None
    if version:  # B7: the sentence's trace starts at recognition (no text in traces)
        await record_trace_fields(str(utterance_id), user_id=user_id, version_id=version["version_id"],
                                  confirmed=False, learning=None, action=action, score=score.score)
    await record_reranker(str(utterance_id), user_id, reranker_on, ranked, result.sentence)
    if noise_mode == "wiener":  # H5: SNR and whether the cleaned audio was used, into the trace (B7)
        await record_trace_fields(str(utterance_id), user_id=user_id, noise_cleanup=noise_mode,
                                  snr_db=noise_info.get("snr_db"), cleaned_audio=bool(noise_info.get("cleaned_path")),
                                  guess_audio=[c.audio for c in candidates])
    logger.info(
        "translate user=%s attempt=%d score=%.2f action=%s timings=%s",
        user_id, attempt, score.score, action, doc["timings"],
    )
    return {
        "utterance_id": str(utterance_id),
        "sentence_id": str(utterance_id),
        "version": version,
        "sentence": result.sentence,
        "score": score.score,
        "action": action,
        "language": language,
        "attempt": attempt,
        "reason": result.reason,
        "score_parts": score.as_dict(),
        "timings": doc["timings"],
    }


async def noise_step(src: Path, wav: Path) -> dict:
    """H3-H5: measure the room on the UNTRIMMED recording; in a noisy room write a cleaned copy.
    Returns {"snr_db", "cleaned_path"}. Never stops the user: any error means no cleaned guess."""
    from starlette.concurrency import run_in_threadpool

    try:
        samples = await audio_io.load_untrimmed(src)
        snr = await run_in_threadpool(noise.estimate_snr, samples)
        cleaned = await run_in_threadpool(noise.clean, samples, audio_io.SAMPLE_RATE, snr) if snr is not None else None
        path = None
        if cleaned is not None:
            path = await run_in_threadpool(audio_io.write_wav, wav.with_name(f"{wav.stem}.cleaned.wav"), cleaned)
        return {"snr_db": None if snr is None else round(snr, 1), "cleaned_path": path}
    except Exception:
        logger.exception("Noise step failed; using the original audio only")
        return {"snr_db": None, "cleaned_path": None}


def merge_audio_guesses(original: list[Transcript], cleaned: list[Transcript]) -> list[Transcript]:
    """Original guesses first; cleaned-audio guesses only add to them. The same words from both
    audios become one guess tagged "both"."""
    merged = list(original)
    by_text = {normalize(c.text): c for c in merged}
    for c in cleaned:
        key = normalize(c.text)
        if key in by_text:
            by_text[key].audio = "both"
            by_text[key].readings.extend(f"cleaned:{r}" for r in (c.readings or [c.reading]))
        else:
            c.audio = "cleaned"
            c.readings = [f"cleaned:{r}" for r in (c.readings or [c.reading])]
            by_text[key] = c
            merged.append(c)
    return merged


async def record_reranker(sentence_id: str, user_id: str, reranker_on: bool, ranked: RerankResult | None, choice: str) -> None:
    """L6: guesses and scores into the trace (B7). record_trace_fields never raises.

    With the switch on, the guesses, top 5 and agent choice are sentence text; delete-my-data
    removes traces with the rest of the user's data (B8).
    """
    fields: dict = {"user_id": user_id, "reranker": "on" if reranker_on else "off"}
    if ranked:
        fields["rerank"] = {**ranked.trace(), "agent_choice": choice}
    elif reranker_on:
        fields["reranker_error"] = True
    await record_trace_fields(sentence_id, **fields)


__all__ = ["translate", "SoundMatch"]
