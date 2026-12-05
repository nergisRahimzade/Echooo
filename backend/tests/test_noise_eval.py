"""H6 noise test (eval/mix_noise.py) and H1 attempt log (eval/attempt_log.py): the parts that run
without recordings or API keys."""

import asyncio
import csv
import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from app.services import sentence_versions as sv
from tests.test_approval_rules import act, ayse, eleven, speak  # noqa: F401
from tests.test_noise import speech_like

EVAL = Path(__file__).resolve().parents[2] / "eval"


def load(name):
    spec = importlib.util.spec_from_file_location(name, EVAL / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


mix = load("mix_noise")
log = load("attempt_log")


def run(coro):
    return asyncio.run(coro)


# ---------- H6 ----------

@pytest.mark.parametrize("level", [10, 5, 0])
def test_mix_hits_the_requested_snr(level):
    clean = speech_like(seconds=1.0, amp=0.2)
    room = np.random.default_rng(0).normal(0, 0.05, 4000)  # shorter than the clip: gets looped
    mixed = mix.mix_at_snr(clean, room, level).astype(np.float64)
    noise_part = mixed - clean
    measured = 10 * np.log10(mix.power(clean) / mix.power(noise_part))
    assert measured == pytest.approx(level, abs=0.1)
    assert mixed.dtype == np.float64 and mixed.size == clean.size


def test_fit_noise_loops_from_an_offset():
    n = np.arange(5, dtype=np.float64)
    assert list(mix.fit_noise(n, 7, offset=3)) == [3, 4, 0, 1, 2, 3, 4]
    with pytest.raises(ValueError):
        mix.fit_noise(np.array([]), 3)


def test_only_heldout_clips_with_key_info_are_used():
    labels = [
        {"clip": "a.wav", "text": "Su istiyorum", "key": "su", "split": "heldout"},
        {"clip": "b.wav", "text": "Merhaba", "key": "merhaba", "split": "setup"},  # setup: never tested on
        {"clip": "c.wav", "text": "Çay", "split": "test"},  # no key info: cannot be scored
    ]
    assert [c["clip"] for c in mix.heldout_clips(labels)] == ["a.wav"]


def test_report_counts_off_and_on_per_level_with_w1_verdict():
    rows = [{"level": 10, "off_pick_right": i < 2, "on_pick_right": i < 6, "off_any_right": True,
             "on_any_right": True, "cleaned_used": True} for i in range(8)]
    rows += [{"level": 0, "off_pick_right": i < 3, "on_pick_right": i < 4, "off_any_right": False,
              "on_any_right": i < 4, "cleaned_used": i < 5} for i in range(8)]
    report = mix.summarize(rows, levels=(10, 0))
    assert (report["10"]["off"], report["10"]["on"], report["10"]["n"]) == (2, 6, 8)
    assert report["10"]["verdict"].startswith("ON higher by 4")
    assert report["0"]["verdict"].startswith("too close to call")
    text = mix.table(report, "top guess")
    assert "| 10 dB | off 2 of 8, on 6 of 8 |" in text and "| 0 dB | off 3 of 8, on 4 of 8 |" in text


def test_spectrogram_png_is_written(tmp_path):
    x = speech_like(seconds=0.5)
    path = mix.spectrogram_png(x + np.random.default_rng(0).normal(0, 0.02, x.size), x, tmp_path / "s.png")
    data = path.read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n") and b"IHDR" in data and b"IEND" in data


# ---------- H1 ----------

def test_speak_records_the_play_on_the_trace(client, fake_db, eleven, ayse):  # noqa: F811
    uid, auth, sid, v1 = ayse
    act(client, auth, sid, "confirm", v1["version_id"])
    assert speak(client, auth, sid, v1["version_id"]).status_code == 200
    trace = run(fake_db.traces.find_one({"sentence_id": sid}))
    assert trace["played_at"] and trace["played_version_id"] == v1["version_id"]


def test_refused_speak_records_no_play(client, fake_db, eleven, ayse):  # noqa: F811
    uid, auth, sid, v1 = ayse
    assert speak(client, auth, sid, v1["version_id"]).status_code == 403
    trace = run(fake_db.traces.find_one({"sentence_id": sid})) or {}
    assert "played_at" not in trace


def _utt(fake_db, uid, sentence, minutes):
    t0 = datetime(2026, 12, 5, 12, 0, tzinfo=UTC) + timedelta(minutes=minutes)
    oid = run(fake_db.utterances.insert_one({"user_id": uid, "speaker": "user", "sentence": sentence,
                                             "candidates": [{"text": sentence.lower()}], "created_at": t0})).inserted_id
    return str(oid), t0


def test_every_attempt_gets_a_row_played_cancelled_unfinished(fake_db):
    uid = "u1"
    played, t_played = _utt(fake_db, uid, "Su istiyorum.", 0)
    v1 = run(sv.create_first_version(fake_db, played, uid, "Su istiyorum."))
    v2 = run(sv.create_version(fake_db, played, uid, "Çay istiyorum.", author="helper", created_by=uid))
    run(fake_db.approvals.insert_one({"version_id": v2["version_id"], "user_id": uid, "action": "confirm", "at": t_played}))
    run(fake_db.traces.insert_one({"sentence_id": played, "played_at": t_played + timedelta(seconds=12.34)}))

    cancelled, _ = _utt(fake_db, uid, "Merhaba.", 1)
    c1 = run(sv.create_first_version(fake_db, cancelled, uid, "Merhaba."))
    run(fake_db.approvals.insert_one({"version_id": c1["version_id"], "user_id": uid, "action": "cancel", "at": datetime.now(UTC)}))

    unfinished, _ = _utt(fake_db, uid, "Kahve.", 2)
    _utt(fake_db, "someone-else", "Not theirs.", 3)

    rows = run(log.collect(fake_db, uid))
    assert [r["attempt"] for r in rows] == [1, 2, 3] and len(rows) == 3  # every attempt, only this user's
    p, c, u = rows
    assert (p["outcome"], p["final_text"], p["number_of_fixes"], p["who_edited"], p["who_approved"]) == \
        ("played", "Çay istiyorum.", 1, "helper", "user")
    assert p["seconds_to_playable"] == "12.3" and p["whisper_text"] == "su istiyorum." and p["echo_sentence"] == "Su istiyorum."
    assert (c["outcome"], c["final_text"], c["who_approved"]) == ("cancelled", "", "")
    assert (u["outcome"], u["number_of_fixes"], u["who_edited"], u["seconds_to_playable"]) == ("unfinished", 0, "none", "")
    assert p["key_info_right_before_fix"] == "" and p["key_info_right_after_fix"] == ""  # filled in by hand


def test_rerun_keeps_hand_filled_columns_and_adds_only_new_attempts(fake_db, tmp_path):
    out = tmp_path / "attempts.csv"
    _utt(fake_db, "u1", "Su.", 0)
    assert log.merge_into_csv(run(log.collect(fake_db, "u1")), out) == 1
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    rows[0]["key_info_right_before_fix"] = "n"
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=log.COLUMNS)
        w.writeheader()
        w.writerows(rows)
    _utt(fake_db, "u1", "Çay.", 1)
    assert log.merge_into_csv(run(log.collect(fake_db, "u1")), out) == 1
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    assert len(rows) == 2 and rows[0]["key_info_right_before_fix"] == "n"
    assert list(rows[0]) == log.COLUMNS
