"""L2: TORGO starting counts. The file loads and every row adds up to 1."""
import importlib.util
import json
import math
from pathlib import Path

import pytest

from app.services.phonetics import ARPABET, GAP

_PATH = Path(__file__).resolve().parents[2] / "eval" / "prior_torgo.py"
_spec = importlib.util.spec_from_file_location("prior_torgo", _PATH)
prior_torgo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(prior_torgo)


def write_clip(cache_dir, speaker, clip, prompt, candidates):
    folder = cache_dir / speaker
    folder.mkdir(parents=True, exist_ok=True)
    record = {"speaker": speaker, "clip": clip, "prompt": prompt, "candidates": candidates}
    (folder / f"{clip}.json").write_text(json.dumps(record), encoding="utf-8")


def assert_rows_sum_to_one(prob):
    for p, row in prob.items():
        assert math.isclose(sum(row.values()), 1.0, abs_tol=1e-9), p
        assert all(v > 0 for v in row.values()), p


# --- The L2 "done when" test -------------------------------------------------

def test_file_loads_and_every_row_adds_up_to_one(tmp_path):
    cache = tmp_path / "cache"
    write_clip(cache, "F01", "c1", "not now", [{"text": "ot now"}, {"text": "not now"}])
    write_clip(cache, "M01", "c2", "the cat", [{"text": "the cap"}])
    out = tmp_path / "prior_torgo.json"

    prior_torgo.run(cache, out, ["F01", "M01"])

    doc = json.loads(out.read_text(encoding="utf-8"))  # the file loads
    assert doc["source"] == "torgo"
    assert_rows_sum_to_one(doc["prob"])


# --- Counting ----------------------------------------------------------------

def test_counts_include_matches_swaps_and_drops():
    counts, n = prior_torgo.count_pairs([("not", ["ot"])])
    assert n == 1
    assert counts[("N", GAP)] == 1
    assert counts[("T", "T")] == 1
    assert sum(counts.values()) == 3


def test_counts_pool_over_speakers_and_every_whisper_output(tmp_path):
    cache = tmp_path / "cache"
    write_clip(cache, "F01", "c1", "not", [{"text": "ot"}, {"text": "ot"}])
    write_clip(cache, "M01", "c1", "not", [{"text": "ot"}])
    doc = prior_torgo.run(cache, tmp_path / "p.json", ["F01", "M01"])
    assert doc["counts"]["N"][GAP] == 3
    assert doc["alignments"] == 3 and doc["clips"] == 2


def test_add_one_smoothing():
    counts, _ = prior_torgo.count_pairs([("not", ["ot"])])
    syms = prior_torgo.symbols_for(counts)
    prob = prior_torgo.build_prior(counts, syms)
    row = prob["N"]
    total = 1 + len(syms) + 1  # one real count, plus 1 added to every column (phonemes + GAP)
    assert math.isclose(row[GAP], 2 / total)
    assert math.isclose(row["N"], 1 / total)  # never seen, still possible


def test_rows_and_columns_cover_the_whole_inventory():
    prob = prior_torgo.build_prior(prior_torgo.Counter(), ARPABET)
    assert set(prob) == set(ARPABET) | {GAP}
    assert set(prob["T"]) == set(ARPABET) | {GAP}  # deletions are a column
    assert GAP not in prob[GAP]  # GAP -> GAP is meaningless


# --- Which clips are used ------------------------------------------------------

@pytest.mark.parametrize(
    "prompt, verbal",
    [
        ("Except in the winter", True),
        ("yes", True),
        ("[say Ah-P-Eee repeatedly]", False),
        ("input/images/kitchen.jpg", False),
        ("", False),
        ("...", False),
    ],
)
def test_non_verbal_prompts_are_skipped(prompt, verbal):
    assert prior_torgo.is_verbal(prompt) is verbal


def test_non_verbal_and_empty_clips_are_not_counted(tmp_path):
    cache = tmp_path / "cache"
    write_clip(cache, "F01", "a", "[relax your mouth]", [{"text": "relax"}])
    write_clip(cache, "F01", "b", "yes", [])
    write_clip(cache, "F01", "c", "no", [{"text": "no"}])
    doc = prior_torgo.run(cache, tmp_path / "p.json", ["F01"])
    assert doc["clips"] == 1


def test_candidates_as_strings_or_single_text(tmp_path):
    cache = tmp_path / "cache"
    write_clip(cache, "F01", "a", "not", ["ot"])
    (cache / "F01" / "b.json").write_text(json.dumps({"prompt": "not", "text": "ot"}), encoding="utf-8")
    doc = prior_torgo.run(cache, tmp_path / "p.json", ["F01"])
    assert doc["counts"]["N"][GAP] == 2


def test_only_requested_speakers_are_read(tmp_path):
    cache = tmp_path / "cache"
    write_clip(cache, "F01", "a", "not", ["ot"])
    write_clip(cache, "F04", "a", "not", ["ot"])
    doc = prior_torgo.run(cache, tmp_path / "p.json", ["F01"])
    assert doc["counts"]["N"][GAP] == 1


def test_backup_test_speakers_never_build_the_prior(tmp_path):
    assert not set(prior_torgo.PRIOR_SPEAKERS) & set(prior_torgo.TEST_SPEAKERS)
    assert len(prior_torgo.PRIOR_SPEAKERS) == 5 and len(prior_torgo.TEST_SPEAKERS) == 3
    with pytest.raises(ValueError):
        prior_torgo.run(tmp_path, tmp_path / "p.json", ["F01", "M02"])


# --- Fallback: equal starting counts ----------------------------------------------

def _assert_uniform(doc):
    assert doc["source"] == "uniform"
    for row in doc["prob"].values():
        assert len(set(row.values())) == 1
    assert_rows_sum_to_one(doc["prob"])


def test_uniform_flag_gives_equal_starting_counts(tmp_path):
    cache = tmp_path / "cache"
    write_clip(cache, "F01", "a", "not", ["ot"])
    _assert_uniform(prior_torgo.run(cache, tmp_path / "p.json", ["F01"], uniform=True))


def test_no_cache_falls_back_to_equal_counts(tmp_path):
    _assert_uniform(prior_torgo.run(tmp_path / "missing", tmp_path / "p.json", ["F01"]))


def test_command_line_writes_the_file(tmp_path, capsys):
    cache = tmp_path / "cache"
    write_clip(cache, "F01", "a", "not", ["ot"])
    out = tmp_path / "data" / "prior_torgo.json"
    assert prior_torgo.main(["--cache-dir", str(cache), "--out", str(out), "--speakers", "F01"]) == 0
    assert_rows_sum_to_one(json.loads(out.read_text(encoding="utf-8"))["prob"])
    assert "N -> -: 1" in capsys.readouterr().out
