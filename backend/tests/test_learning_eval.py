"""L8: learning test (eval/run_eval.py) and shared metrics (eval/metrics.py)."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from app.services.confusion import Prior

EVAL = Path(__file__).resolve().parents[2] / "eval"


def load(name):
    spec = importlib.util.spec_from_file_location(name, EVAL / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


metrics = load("metrics")
ev = load("run_eval")


# --- metrics -----------------------------------------------------------------------------------------

def test_wrong_positions():
    assert metrics.wrong_positions("Not now.", "ot now") == {0}
    assert metrics.wrong_positions("not now", "not now please") == set()  # extra word blames no true word
    assert metrics.wrong_positions("I want water", "I water") == {1}
    assert metrics.wrong_positions("not now", "") == {0, 1}


def test_wer():
    assert metrics.wer("not now", "ot now") == 0.5
    assert metrics.wer("a b", "a b c") == 0.5
    assert metrics.wer("", "") == 0.0 and metrics.wer("", "x") == 1.0


def test_key_info_and_meaning_kept():
    assert metrics.key_info_kept("I want water now", "water") is True
    assert metrics.key_info_kept("I want food", ["water"]) is False
    assert metrics.key_info_kept("anything", None) is None
    assert metrics.meaning_kept([True, False, None, True], attempts=5) == 0.4  # unfinished attempts stay in


def test_rank_summary():
    s = metrics.rank_summary([1, 3, None, 7], k=5)
    assert s == {"clips": 4, "first": 1, "top5": 2, "missing": 1, "mean_rank": round(11 / 3, 3), "mrr": round((1 + 1 / 3 + 1 / 7) / 4, 4)}


@pytest.mark.parametrize("on, off, start", [(5, 3, "too close"), (6, 3, "ON higher by 3"), (3, 6, "OFF higher by 3"), (4, 4, "too close")])
def test_w1_verdict(on, off, start):
    assert metrics.w1_verdict(on, off).startswith(start)


# --- the replay ----------------------------------------------------------------------------------------

def user(n_repeats=12):
    setup = [ev.Clip("s1", "good morning", ["good morning"])]
    test = [ev.Clip(f"t{i}", "not now", [{"text": "ot now", "readings": ["en"]}]) for i in range(n_repeats)]
    return ev.SimUser("sim", "en", setup, test)


def test_replay_counts_repeats_and_tags():
    out = ev.replay(user(2), learning=False, prior=Prior(), weights=(0, 0, 1, 0))  # agree only: Whisper's guess wins
    first, second = out["rows"]
    assert first["tag"] == "new" and second["tag"] == "repeated"  # 'not now' was confirmed after clip 1
    assert first["rank"] is None  # never said before: not a guess yet
    assert first["fixed_words_seen"] == 0  # nothing fixed before it
    assert second["rank"] == 2 and second["fixed_words_seen"] == 1 and second["fixed_words_wrong"] == 1  # 'not' wrong again
    assert out["all"]["repeat_error_rate"] == 1.0 and out["new"]["clips"] == 1 and out["repeated"]["clips"] == 1


def test_learning_on_brings_fixed_mistakes_back_less():
    """A user whose N is dropped: with learning on, the counts learn it and the right sentence wins."""
    u, weights = user(12), (1, 1, 0, 0)
    off = ev.replay(u, learning=False, prior=Prior(), weights=weights)
    on = ev.replay(u, learning=True, prior=Prior(), weights=weights)
    assert on["all"]["first"] > off["all"]["first"]
    assert on["all"]["repeat_error_rate"] < off["all"]["repeat_error_rate"]
    assert on["all"]["fixed_words_seen"] == off["all"]["fixed_words_seen"] == 11


def test_off_and_on_start_from_the_same_setup():
    u = user(1)
    off = ev.replay(u, False, Prior(), (1, 1, 1, 1))
    on = ev.replay(u, True, Prior(), (1, 1, 1, 1))
    assert off["rows"] == on["rows"]  # learning only changes what comes AFTER a fix


def test_compare_and_report():
    r = ev.compare(user(4), Prior(), "none", (1, 1, 0, 0))
    assert r["setup_clips"] == 1 and r["test_clips"] == 4 and "flag" in r["verdict"]
    text = ev.report([r])
    assert "sim (prior: none" in text and "| repeated (3) | ON |" in text and "Simulated fixes" in text


# --- loading users --------------------------------------------------------------------------------------

def cache(folder, clip, texts, **extra):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{Path(clip).stem}.json").write_text(json.dumps({"candidates": [{"text": t} for t in texts], **extra}), encoding="utf-8")


def test_participant_from_labels(tmp_path):
    labels = [
        {"clip": "b.webm", "text": "not now", "split": "heldout", "order": 2, "key": "not"},
        {"clip": "a.webm", "text": "good morning", "split": "setup", "order": 0},
        {"clip": "c.webm", "text": "I want water", "split": "heldout", "order": 1},
        {"clip": "d.webm", "text": "no cache", "split": "heldout", "order": 3},
        {"clip": "e.webm", "text": "other split", "split": "practice"},
    ]
    cache(tmp_path / "setup", "a.webm", ["good mornin"])
    cache(tmp_path / "held", "b.webm", ["ot now"], sound_matches=[{"text": "not now", "score": 0.7}])
    cache(tmp_path / "held", "c.webm", ["I want wata"])
    u = ev.participant(labels, tmp_path / "setup", tmp_path / "held")
    assert [c.name for c in u.setup] == ["a.webm"]
    assert [c.name for c in u.test] == ["c.webm", "b.webm"]  # session order
    assert u.missing == 1 and u.test[1].key == "not" and u.test[1].sound == [{"text": "not now", "score": 0.7}]


def test_torgo_test_speakers(tmp_path):
    folder = tmp_path / "M02"
    for i in range(23):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{i:04d}.json").write_text(json.dumps({"prompt": f"word {i}", "candidates": [{"text": f"word {i}"}]}), encoding="utf-8")
    (folder / "9999.json").write_text(json.dumps({"prompt": "[relax your mouth]", "candidates": [{"text": "x"}]}), encoding="utf-8")
    users = ev.torgo_users(tmp_path, speakers=("M02", "M05"))
    assert [u.name for u in users] == ["TORGO M02"]  # no cache for M05
    assert len(users[0].setup) == 20 and len(users[0].test) == 3  # non-verbal prompt skipped
    with pytest.raises(ValueError):
        ev.torgo_users(tmp_path, speakers=("F01",))  # a prior speaker is never a test user


def test_main_writes_results_and_log(tmp_path, capsys):
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps([
        {"clip": "a.webm", "text": "not now", "split": "setup"},
        {"clip": "b.webm", "text": "not now", "split": "heldout"},
    ]), encoding="utf-8")
    cache(tmp_path / "setup", "a.webm", ["ot now"])
    cache(tmp_path / "held", "b.webm", ["ot now"])
    out, log = tmp_path / "r.json", tmp_path / "log.md"
    args = ["--labels", str(labels), "--setup-cache", str(tmp_path / "setup"), "--heldout-cache", str(tmp_path / "held"),
            "--prior-file", str(tmp_path / "none.json"), "--weights", str(tmp_path / "none.json"), "--out", str(out), "--log", str(log)]
    assert ev.main(args) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert [r["prior"] for r in doc["results"]] == ["torgo", "none"] and doc["weights"] == [1.0, 1.0, 1.0, 1.0]
    assert doc["results"][0]["on"]["rows"][0]["tag"] == "repeated"  # said in setup
    assert "Learning test (L8)" in log.read_text(encoding="utf-8")
    ev.main(args)
    assert log.read_text(encoding="utf-8").count("Learning test (L8)") == 2  # appended, never overwritten


def test_main_without_data(tmp_path):
    assert ev.main(["--labels", str(tmp_path / "missing.json"), "--out", str(tmp_path / "r.json"), "--log", str(tmp_path / "l.md")]) == 1
