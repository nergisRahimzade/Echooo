"""H1 Attempt log (Hayley): one row in eval/attempts.csv for EVERY attempt, so the numbers are honest.

Every sentence the participant said (played, cancelled or never finished) gets a row, built from
what the backend stored: the utterance, its versions (B3), approvals (B4) and trace (B7).

  attempt                     1, 2, 3... in the order they were said
  whisper_text                Whisper's first guess
  echo_sentence               Echo's chosen sentence (version 1)
  final_text                  the version the user confirmed last (empty if none)
  key_info_right_before_fix   y / n: FILL IN BY HAND (only a person knows what was meant)
  key_info_right_after_fix    y / n: FILL IN BY HAND
  number_of_fixes             versions after the first
  seconds_to_playable         from the recording to the first successful play (POST /speak)
  outcome                     played (audio was returned) / cancelled (last approval was a cancel)
                              / unfinished (anything else)
  who_edited                  user, helper, user+helper, or none
  who_approved                user (Confirm), auto (v1 auto-approval), or empty
  utterance_id                the backend's id, so re-running only adds new attempts

Re-running keeps every existing row (and the hand-filled columns) and appends new attempts only.

Usage (from the repo root, with backend/.env pointing at the database):
    python eval/attempt_log.py --user-id <participant user id> [--out eval/attempts.csv]
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import sys
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR.parent / "backend"))

COLUMNS = [
    "attempt", "whisper_text", "echo_sentence", "final_text", "key_info_right_before_fix",
    "key_info_right_after_fix", "number_of_fixes", "seconds_to_playable", "outcome",
    "who_edited", "who_approved", "utterance_id",
]
DEFAULT_OUT = EVAL_DIR / "attempts.csv"


def build_row(n: int, utt: dict, versions: list[dict], approvals: list[dict], trace: dict | None) -> dict:
    """One attempt's row from stored documents (pure: no database access)."""
    versions = sorted(versions, key=lambda v: v["number"])
    by_id = {v["version_id"]: v for v in versions}
    approvals = sorted(approvals, key=lambda a: a["at"])
    confirms = [a for a in approvals if a["action"] == "confirm"]
    final = by_id.get(confirms[-1]["version_id"], {}).get("text", "") if confirms else ""
    trace = trace or {}

    if trace.get("played_at"):
        outcome = "played"
    elif approvals and approvals[-1]["action"] == "cancel":
        outcome = "cancelled"
    else:
        outcome = "unfinished"
    seconds = ""
    if trace.get("played_at") and utt.get("created_at"):
        seconds = f"{(trace['played_at'] - utt['created_at']).total_seconds():.1f}"
    editors = sorted({v["author"] for v in versions if v["number"] > 1})
    if confirms:
        approved = "user"
    elif utt.get("auto_approved"):
        approved = "auto"
    else:
        approved = ""
    candidates = utt.get("candidates") or []
    return {
        "attempt": n,
        "whisper_text": candidates[0].get("text", "") if candidates else "",
        "echo_sentence": utt.get("sentence") or "",
        "final_text": final,
        "key_info_right_before_fix": "",
        "key_info_right_after_fix": "",
        "number_of_fixes": sum(1 for v in versions if v["number"] > 1),
        "seconds_to_playable": seconds,
        "outcome": outcome,
        "who_edited": "+".join(editors) if editors else "none",
        "who_approved": approved,
        "utterance_id": str(utt["_id"]),
    }


async def collect(db, user_id: str) -> list[dict]:
    """Rows for every attempt of this user, oldest first."""
    rows = []
    cursor = db.utterances.find({"user_id": user_id, "speaker": "user"}).sort("created_at", 1)
    n = 0
    async for utt in cursor:
        n += 1
        sid = str(utt["_id"])
        versions = [v async for v in db.sentence_versions.find({"sentence_id": sid})]
        ids = [v["version_id"] for v in versions]
        approvals = [a async for a in db.approvals.find({"version_id": {"$in": ids}, "user_id": user_id})] if ids else []
        trace = await db.traces.find_one({"sentence_id": sid})
        rows.append(build_row(n, utt, versions, approvals, trace))
    return rows


def merge_into_csv(rows: list[dict], path: Path) -> int:
    """Keep existing rows (and hand-filled columns); append attempts not yet in the file. Returns rows added."""
    existing: list[dict] = []
    if path.exists():
        with path.open(newline="", encoding="utf-8") as f:
            existing = list(csv.DictReader(f))
    seen = {r.get("utterance_id") for r in existing}
    new = [r for r in rows if r["utterance_id"] not in seen]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        for r in existing + new:
            writer.writerow({c: r.get(c, "") for c in COLUMNS})
    return len(new)


async def _main(user_id: str, out: Path) -> int:
    from app import db as dbmod
    from app.config import get_settings

    s = get_settings()
    await dbmod.connect(s.mongodb_uri, s.mongodb_db)
    try:
        return merge_into_csv(await collect(dbmod.get_db(), user_id), out)
    finally:
        await dbmod.close()


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--user-id", required=True)
    p.add_argument("--out", default=str(DEFAULT_OUT))
    args = p.parse_args(argv)
    added = asyncio.run(_main(args.user_id, Path(args.out)))
    print(f"{added} new attempt(s) added to {args.out}. Fill in the key-information columns by hand.")


if __name__ == "__main__":
    main()
