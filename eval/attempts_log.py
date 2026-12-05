"""H1 Attempt log (Hayley): every try, including failed and cancelled ones, as eval/attempts.csv.

One row per recording a user made (utterances), in time order, built from what the live app
already stores: the Whisper guesses and Echo's sentence (utterances), every fix (sentence_versions,
author user/helper), every confirm/cancel (approvals) and whether it was played (traces.played,
set by POST /speak). Nothing is dropped: a recording that never got a sentence, a cancel, or a
sentence nobody confirmed all get a row.

Columns (the plan's H1 list):
  attempt, time, user, whisper_text, echo_sentence, final_text,
  key_info_right_before_fix, key_info_right_after_fix   (blank: filled in by hand, by the fixed
                                                         rule, unless --labels gives the truth)
  number_of_fixes, seconds_to_playable, outcome (played / cancelled / unfinished),
  who_edited (user / helper / both / none), who_approved (user / none), noise_snr_db

seconds_to_playable = first confirm of the final version - when the recording arrived.

Usage (from the repo root; reads MONGODB_URI from backend/.env):
    python eval/attempts_log.py --user-id USER [--since 2026-12-05] [--out eval/attempts.csv]
    python eval/attempts_log.py --user-id USER --truth "I don't want the window open." ...
The CSV can hold names of people's sentences: keep it private, don't commit real users' logs.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR.parent / "backend"))
sys.path.insert(0, str(EVAL_DIR))

COLUMNS = [
    "attempt", "time", "user", "whisper_text", "echo_sentence", "final_text",
    "key_info_right_before_fix", "key_info_right_after_fix", "number_of_fixes", "seconds_to_playable",
    "outcome", "who_edited", "who_approved", "noise_snr_db",
]


def _aware(t: datetime | None) -> datetime | None:
    if t is None:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


async def build_rows(db, user_id: str, since: datetime | None = None, truths: list[str] | None = None) -> list[dict]:
    query = {"user_id": user_id, "speaker": {"$ne": "other"}}
    if since:
        query["created_at"] = {"$gte": since}
    rows = []
    cursor = db.utterances.find(query).sort("created_at", 1)
    async for i, u in _enumerate(cursor):
        sid = str(u["_id"])
        versions = [v async for v in db.sentence_versions.find({"sentence_id": sid}).sort("number", 1)]
        version_ids = [v["version_id"] for v in versions]
        approvals = [a async for a in db.approvals.find({"version_id": {"$in": version_ids}}).sort("at", 1)]
        trace = await db.traces.find_one({"sentence_id": sid}) or {}
        latest = versions[-1] if versions else None
        last_action = approvals[-1]["action"] if approvals else None
        confirmed_latest = [a for a in approvals if latest and a["version_id"] == latest["version_id"] and a["action"] == "confirm"]

        if trace.get("played"):
            outcome = "played"
        elif last_action == "cancel":
            outcome = "cancelled"
        else:
            outcome = "unfinished"  # no sentence, never confirmed, or confirmed but never played
        authors = {v.get("author") for v in versions[1:]}
        who_edited = "both" if authors >= {"user", "helper"} else (authors.pop() if len(authors) == 1 else "none")
        created = _aware(u.get("created_at"))
        playable = _aware(confirmed_latest[0]["at"]) if confirmed_latest else None
        candidates = u.get("candidates") or []
        noise = trace.get("noise") or u.get("noise") or {}
        echo_sentence = versions[0]["text"] if versions else (u.get("sentence") or "")
        final_text = latest["text"] if latest else ""
        row = {
            "attempt": i + 1,
            "time": created.isoformat(timespec="seconds") if created else "",
            "user": user_id,
            "whisper_text": candidates[0].get("text", "") if candidates else "",
            "echo_sentence": echo_sentence,
            "final_text": final_text,
            "key_info_right_before_fix": "",
            "key_info_right_after_fix": "",
            "number_of_fixes": max(0, len(versions) - 1),
            "seconds_to_playable": round((playable - created).total_seconds(), 1) if playable and created else "",
            "outcome": outcome,
            "who_edited": who_edited,
            "who_approved": "user" if confirmed_latest else "none",
            "noise_snr_db": noise.get("snr_db", ""),
        }
        if truths and i < len(truths) and truths[i]:
            import metrics

            row["key_info_right_before_fix"] = "y" if metrics.key_info_kept(echo_sentence, truths[i]) else "n"
            ok_after = outcome != "cancelled" and metrics.key_info_kept(final_text, truths[i])
            row["key_info_right_after_fix"] = "y" if ok_after else "n"
        rows.append(row)
    return rows


async def _enumerate(cursor):
    i = 0
    async for doc in cursor:
        yield i, doc
        i += 1


def write_csv(rows: list[dict], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="H1: export every attempt to eval/attempts.csv")
    ap.add_argument("--user-id", required=True)
    ap.add_argument("--since", help="only attempts from this date/time on (ISO, e.g. 2026-12-05)")
    ap.add_argument("--truth", nargs="*", help="the intended sentence per attempt, in order (optional)")
    ap.add_argument("--out", default=str(EVAL_DIR / "attempts.csv"))
    a = ap.parse_args(argv)

    from app.config import read_env_values

    for k, v in read_env_values().items():
        if v and k.startswith("MONGODB"):  # MONGODB_URI, MONGODB_DB
            os.environ.setdefault(k, v)
    from pymongo import AsyncMongoClient

    since = _aware(datetime.fromisoformat(a.since)) if a.since else None
    async def export() -> list[dict]:
        client = AsyncMongoClient(os.environ["MONGODB_URI"], tz_aware=True, serverSelectionTimeoutMS=5000)
        try:
            return await build_rows(client[os.environ.get("MONGODB_DB", "echo")], a.user_id, since, a.truth)
        finally:
            await client.close()

    rows = asyncio.run(export())
    write_csv(rows, Path(a.out))
    counts = {o: sum(r["outcome"] == o for r in rows) for o in ("played", "cancelled", "unfinished")}
    print(f"{len(rows)} attempts -> {a.out}: {counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
