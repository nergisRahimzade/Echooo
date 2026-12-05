"""The full translate pipeline: one recording in, one clear sentence + a decision out.

audio clean-up -> (Whisper candidates || sound matching || memory look-ups)
-> [RERANKER=on: phrase-bank guesses (L4) + reranker top 5 (L5)] -> agent -> score
-> action "speak" (score >= the user's threshold) or "check" (ask the user first).
The trace (B7) records the guesses, their scores and the agent's choice.

H2 + H5 (NOISE_CLEANUP=wiener): the untrimmed recording is kept so the silence before speech can
be measured (app.services.noise). In a noisy room a Wiener-cleaned copy also goes to Whisper, in
parallel, and its guesses are ADDED (tagged audio="cleaned") only where they differ from the
original's: the original recording always goes to Whisper, so clean-up can add the right sentence
but never remove it. Quiet rooms (SNR >= 20 dB) make no extra calls. SNR goes into the trace.
NOISE_CLEANUP=isolator does the same with ElevenLabs Voice Isolator doing the cleaning.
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
from app.services import noise, noise_isolator, sentence_versions, storage
from app.services.audio import convert_to_wav, load_wav
from app.text import normalize
from app.services.traces import record_trace_fields
from app.services.learning import approve_unanswered_spoken
from app.services.rerank import RerankResult, rerank_for_user
from app.services.asr import ASRError, Transcript, build_prompt, get_candidates
from app.services.scoring import combined_score
from app.services.sound_match import SoundMatch, match_sound, not_this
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


async def noise_check(audio_path: str) -> tuple[Path | None, dict | None]:
    """H2 + H5: measure the room on the UNTRIMMED recording; return (cleaned WAV or None, trace).

    NOISE_CLEANUP=off: nothing runs (None, None). Any failure: (None, {..., "error": ...}), so the
    request carries on with the original audio only.
    """
    mode = get_settings().noise_cleanup
    if mode == "off":
        return None, None
    if mode == "isolator":
        return await isolator_check(audio_path)
    from scipy.io import wavfile
    from starlette.concurrency import run_in_threadpool

    try:
        src = storage.absolute_path(audio_path)
        # H2: never trimmed or zero-padded, so the lead-in silence still holds the room's sound.
        raw = await convert_to_wav(src, src.with_name(f"{src.stem}.untrimmed.wav"), trim=False)
        samples = await run_in_threadpool(load_wav, raw)
        report = await run_in_threadpool(noise.analyze, samples)
        cleaned = await run_in_threadpool(noise.clean, samples) if report.snr_db < noise.SNR_HI else None
        trace = {"noise_cleanup": "wiener", **report.as_trace(), "cleaned": cleaned is not None}
        if cleaned is None:
            return None, trace
        out = src.with_name(f"{src.stem}.cleaned.wav")
        await run_in_threadpool(wavfile.write, out, noise.SAMPLE_RATE, (cleaned * 32767).astype("int16"))
        return out, trace
    except Exception as exc:  # the original audio always goes on
        logger.warning("Noise check failed, original audio only: %s", type(exc).__name__)
        return None, {"noise_cleanup": "wiener", "error": type(exc).__name__}


async def isolator_check(audio_path: str) -> tuple[Path | None, dict | None]:
    """NOISE_CLEANUP=isolator: like the Wiener arm, but ElevenLabs Voice Isolator does the cleaning.

    The room is measured first (same SNR as Wiener), so quiet rooms spend no ElevenLabs credits.
    In a noisy room the isolated copy goes to Whisper as an extra guess. Any failure: original only.
    """
    from starlette.concurrency import run_in_threadpool

    trace: dict = {"noise_cleanup": "isolator"}
    try:
        src = storage.absolute_path(audio_path)
        raw = await convert_to_wav(src, src.with_name(f"{src.stem}.untrimmed.wav"), trim=False)
        samples = await run_in_threadpool(load_wav, raw)
        report = await run_in_threadpool(noise.analyze, samples)
        trace.update(report.as_trace())
        if not report.snr_db < noise.SNR_HI:  # quiet room (or no speech found): no call
            return None, {**trace, "cleaned": False}
        isolated = await noise_isolator.isolate(raw)
        mp3 = src.with_name(f"{src.stem}.isolated.mp3")
        await run_in_threadpool(mp3.write_bytes, isolated)
        out = await convert_to_wav(mp3, src.with_name(f"{src.stem}.isolated.wav"), trim=False)
        return out, {**trace, "cleaned": True}
    except noise_isolator.IsolatorError as exc:
        logger.warning("Voice Isolator failed, original audio only: %s", exc)
        return None, {**trace, "cleaned": False, "error": str(exc)}
    except Exception as exc:  # the original audio always goes on
        logger.warning("Noise check failed, original audio only: %s", type(exc).__name__)
        return None, {**trace, "cleaned": False, "error": type(exc).__name__}


def merge_candidates(original: list[Transcript], cleaned: list[Transcript]) -> list[tuple[Transcript, str]]:
    """Original guesses first, then cleaned-audio guesses whose text is new. Returns (guess, audio)."""
    seen = {normalize(c.text) for c in original}
    merged = [(c, "original") for c in original]
    for c in cleaned:
        key = normalize(c.text)
        if key and key not in seen:
            seen.add(key)
            merged.append((c, "cleaned"))
    return merged


async def translate(db, user: dict, session_id: str, audio_path: str) -> dict:
    """Run the pipeline on an already-saved upload. Returns the API response body."""
    timer = Timer()
    user_id = str(user["_id"])
    main_language = user.get("main_language", "tr")

    # Sentences spoken earlier that never got a thumbs-down are approved (and learned) first.
    await approve_unanswered_spoken(db, user_id)

    ctx = ToolContext(db=db, user_id=user_id, session_id=session_id)
    # Audio clean-up and memory look-ups don't depend on each other: run them together.
    fp, (prompt, words, turns, rejected, attempt), (cleaned_wav, noise_trace) = await asyncio.gather(
        fingerprint_upload(audio_path),  # 16 kHz WAV + voiceprint (raises AudioError)
        asyncio.gather(
            build_prompt(db, user_id, language=main_language),
            get_personal_words(ctx),
            get_recent_turns(ctx),
            recent_rejections(db, user_id, session_id),
            attempt_number(db, user_id, session_id),
        ),
        noise_check(audio_path),  # H2/H5; (None, None) when NOISE_CLEANUP=off
    )
    wav = storage.absolute_path(fp["wav_path"])
    timer.mark("audio+memory")

    async def candidates_task(path: Path) -> list[Transcript]:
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

    query = Voiceprint(vector=fp["audio_vector"], frames=fp["audio_frames"])

    async def no_candidates() -> list[Transcript]:
        return []

    original, cleaned, matches, wrong_before = await asyncio.gather(
        candidates_task(Path(wav)),
        candidates_task(cleaned_wav) if cleaned_wav else no_candidates(),  # H5: parallel, noisy rooms only
        match_sound(None, user_id, db, query=query),
        not_this(query, user_id, db),
    )
    merged = merge_candidates(original, cleaned)
    candidates = [c for c, _ in merged]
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
            {"text": c.text, "language": c.language, "prompt_used": c.prompt_used, "temperature": c.temperature, "avg_logprob": c.avg_logprob, "audio": src}
            for c, src in merged
        ],
        **({"noise": noise_trace} if noise_trace else {}),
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
                                  confirmed=False, learning=None, action=action, score=score.score,
                                  **({"noise": noise_trace} if noise_trace else {}))
    await record_reranker(str(utterance_id), user_id, reranker_on, ranked, result.sentence)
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
