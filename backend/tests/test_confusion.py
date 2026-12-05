"""L2-L3: prior rows add up to 1; counts update and smooth correctly."""
import asyncio
import importlib.util
import json
import math
from pathlib import Path

import pytest

from app.db import ensure_schema
from app.services import confusion
from app.services.confusion import KAPPA, Prior, add_counts, cost, get_counts, prob
from app.services.phonetics import ARPABET, GAP, TURKISH_PHONEMES
from scripts import confusion_counts as script

_L2 = Path(__file__).resolve().parents[2] / "eval" / "prior_torgo.py"
_spec = importlib.util.spec_from_file_location("prior_torgo", _L2)
prior_torgo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(prior_torgo)


def run(coro):
    return asyncio.run(coro)


def torgo_prior(tmp_path, examples=(("not", ["ot"]),) * 5):
    """A real L2 prior file built from a small fake TORGO cache, loaded back."""
    cache = tmp_path / "cache"
    folder = cache / "F01"
    folder.mkdir(parents=True)
    for i, (prompt, texts) in enumerate(examples):
        (folder / f"{i}.json").write_text(json.dumps({"prompt": prompt, "candidates": texts}), encoding="utf-8")
    out = tmp_path / "prior_torgo.json"
    prior_torgo.run(cache, out, ["F01"])
    return confusion.load_prior(out, mode="torgo")


def all_symbols(prior):
    return sorted(prior.symbols)


def row_sum(p, counts, prior):
    return sum(prob(p, q, counts, prior) for q in all_symbols(prior))


# --- Starting counts (P_pop) ------------------------------------------------------

def test_l2_file_loads_and_rows_add_up_to_one(tmp_path):
    prior = torgo_prior(tmp_path)
    assert prior.source == "torgo"
    for p in all_symbols(prior):
        assert math.isclose(sum(prior.p_pop(p, q) for q in all_symbols(prior)), 1.0, abs_tol=1e-9), p


def test_prior_keeps_the_torgo_pattern(tmp_path):
    prior = torgo_prior(tmp_path)
    assert prior.p_pop("N", GAP) > prior.p_pop("N", "M")  # TORGO speakers drop N here


def test_unknown_sounds_get_equal_counts_for_every_mistake(tmp_path):
    prior = torgo_prior(tmp_path)
    p = "ɯ"  # Turkish sound, TORGO is English
    mistakes = {prior.p_pop(p, q) for q in prior.columns(p) if q != p}
    assert len(mistakes) == 1 and mistakes.pop() > 0  # every mistake equally likely
    assert prior.p_pop(p, p) == confusion.FALLBACK_MATCH  # but usually heard as itself
    assert math.isclose(sum(prior.p_pop(p, q) for q in prior.columns(p)), 1.0, abs_tol=1e-9)


def test_l2_uniform_file_loads_as_the_fallback(tmp_path):
    out = tmp_path / "prior_torgo.json"
    prior_torgo.run(tmp_path / "no-cache", out, ["F01"], uniform=True)
    prior = confusion.load_prior(out, mode="torgo")
    assert prior.source == "uniform" and not prior.rows
    assert prior.p_pop("N", "N") > prior.p_pop("N", "M")


def test_gap_to_gap_is_not_an_edit():
    assert Prior().p_pop(GAP, GAP) == 0.0
    assert GAP not in Prior().columns(GAP)


def test_prior_none_means_equal_counts(tmp_path):
    prior = confusion.load_prior(tmp_path / "anything.json", mode="none")
    assert prior.source == "none" and not prior.rows


def test_missing_prior_file_falls_back_to_equal_counts(tmp_path):
    prior = confusion.load_prior(tmp_path / "missing.json", mode="torgo")
    assert prior.source == "uniform" and not prior.rows


def test_broken_prior_file_is_refused(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"prob": {"N": {"N": 0.5, GAP: 0.2}}}), encoding="utf-8")
    with pytest.raises(ValueError):
        confusion.load_prior(path, mode="torgo")


def test_prior_setting_is_read(monkeypatch):
    monkeypatch.setenv("PRIOR", "none")
    assert confusion.get_prior().source == "none"


# --- prob (kappa = 20) and cost --------------------------------------------------------

def test_new_user_uses_the_prior(tmp_path):
    prior = torgo_prior(tmp_path)
    assert math.isclose(prob("N", GAP, {}, prior), prior.p_pop("N", GAP))


def test_kappa_formula(tmp_path):
    prior = torgo_prior(tmp_path)
    counts = {"T": {"D": 6, "T": 4}}
    expected = (6 + KAPPA * prior.p_pop("T", "D")) / (10 + KAPPA)
    assert KAPPA == 20
    assert math.isclose(prob("T", "D", counts, prior), expected)


def test_the_more_fixes_the_more_theirs_count(tmp_path):
    prior = torgo_prior(tmp_path)
    own_share = []
    for n in (0, 5, 50, 500):  # this user always hears T as D
        own_share.append(prob("T", "D", {"T": {"D": n}}, prior))
    assert own_share == sorted(own_share)
    assert own_share[-1] > 0.95  # their counts dominate
    assert math.isclose(own_share[0], prior.p_pop("T", "D"))


@pytest.mark.parametrize("p", ["N", "T", GAP, "ɯ", "ʃ"])
def test_user_rows_add_up_to_one(tmp_path, p):
    prior = torgo_prior(tmp_path)
    counts = {"N": {GAP: 3, "N": 7}, GAP: {"S": 2}, "ɯ": {"i": 4}}
    assert math.isclose(row_sum(p, counts, prior), 1.0, abs_tol=1e-9)


def test_cost_is_minus_log_prob_and_finite_everywhere(tmp_path):
    prior = torgo_prior(tmp_path)
    counts = {"N": {GAP: 10}}
    assert math.isclose(cost("N", GAP, counts, prior), -math.log(prob("N", GAP, counts, prior)))
    assert cost("N", GAP, counts, prior) < cost("N", "M", counts, prior)  # usual mistake is cheap
    for p, q in [("N", "ʃ"), ("ɯ", "AA"), (GAP, "ğ" if "ğ" in prior.symbols else "ː"), ("ʃ", GAP)]:
        assert math.isfinite(cost(p, q, counts, prior)), (p, q)


def test_model_wraps_prob_and_cost(tmp_path):
    prior = torgo_prior(tmp_path)
    model = confusion.ConfusionModel({"N": {GAP: 2}}, prior)
    assert model.prob("N", GAP) == prob("N", GAP, {"N": {GAP: 2}}, prior)
    assert model.cost("N", GAP) == cost("N", GAP, {"N": {GAP: 2}}, prior)


def test_vocabulary_covers_english_and_turkish():
    syms = Prior().symbols
    assert set(ARPABET) <= syms and set(TURKISH_PHONEMES) <= syms and GAP in syms


# --- Sentences to counts --------------------------------------------------------

def test_pairs_for_not_vs_ot():
    pairs = confusion.pairs_for("not", "ot")
    assert pairs[("N", GAP)] == 1 and pairs[("T", "T")] == 1


def test_pairs_for_every_guess():
    pairs = confusion.pairs_for_guesses("not", ["ot", "not"])
    assert pairs[("N", GAP)] == 1 and pairs[("N", "N")] == 1 and pairs[("T", "T")] == 2


def test_top_errors_leave_out_matches():
    counts = {"N": {"N": 50, GAP: 3}, "T": {"D": 5, "T": 9}, GAP: {"S": 1}}
    assert confusion.top_errors(counts) == [("T", "D", 5), ("N", GAP, 3), (GAP, "S", 1)]
    assert confusion.top_errors(counts, n=1) == [("T", "D", 5)]


def test_describe():
    assert confusion.describe("N", GAP) == "N dropped"
    assert confusion.describe(GAP, "S") == "S added"
    assert confusion.describe("T", "D") == "T heard as D"


# --- MongoDB collection confusion_counts ------------------------------------------------

def test_add_counts_creates_and_increments(fake_db):
    run(add_counts(fake_db, "u1", [("N", GAP), ("T", "T")]))
    run(add_counts(fake_db, "u1", [("N", GAP)]))
    assert run(get_counts(fake_db, "u1")) == {"N": {GAP: 2}, "T": {"T": 1}}
    doc = run(fake_db.confusion_counts.find_one({"user_id": "u1", "p": "N", "q": GAP}))
    assert doc["count"] == 2  # stored as (user_id, p, q, count)


def test_add_counts_accepts_a_counter_and_weight(fake_db):
    added = run(add_counts(fake_db, "u1", confusion.pairs_for("not", "ot"), weight=2))
    assert added[("N", GAP)] == 2
    assert run(get_counts(fake_db, "u1"))["N"][GAP] == 2


def test_add_nothing_writes_nothing(fake_db):
    assert run(add_counts(fake_db, "u1", [])) == {}
    assert run(get_counts(fake_db, "u1")) == {}


def test_counts_are_per_user(fake_db):
    run(add_counts(fake_db, "u1", [("N", GAP)]))
    run(add_counts(fake_db, "u2", [("T", "D")]))
    assert run(get_counts(fake_db, "u1")) == {"N": {GAP: 1}}
    assert run(get_counts(fake_db, "u2")) == {"T": {"D": 1}}


def test_load_model_mixes_user_counts_with_prior(fake_db, tmp_path):
    prior = torgo_prior(tmp_path)
    run(add_counts(fake_db, "u1", [("T", "D")] * 30))
    model = run(confusion.load_model(fake_db, "u1", prior))
    fresh = run(confusion.load_model(fake_db, "u2", prior))
    assert model.prob("T", "D") > fresh.prob("T", "D")


def test_schema_has_unique_index(fake_db):
    run(ensure_schema(fake_db))

    async def names():
        cursor = fake_db.confusion_counts.list_indexes()
        if asyncio.iscoroutine(cursor):
            cursor = await cursor
        return {i["name"]: i async for i in cursor}

    idx = run(names())["user_id_1_p_1_q_1"]
    assert idx.get("unique") is True


def test_seed_from_setup_clips(fake_db):
    run(confusion.seed_from_setup_clips(fake_db, "u1", [("not now", ["ot now"]), ("no", ["no", "o"])]))
    counts = run(get_counts(fake_db, "u1"))
    assert counts["N"][GAP] == 2  # "not" -> "ot" and "no" -> "o"


# --- Seeding script: setup clips only --------------------------------------------------

LABELS = [
    {"clip": "a.webm", "text": "not now", "split": "setup"},
    {"clip": "b.webm", "text": "no", "split": "setup"},
    {"clip": "c.webm", "text": "secret held out", "split": "heldout"},
]
HEARD = {"a.webm": ["ot now"], "b.webm": ["o"], "c.webm": ["should never be asked"]}


def fake_transcriber(asked):
    async def transcribe(path):
        asked.append(path.name)
        return HEARD[path.name]

    return transcribe


def test_setup_clips_only_list_or_object():
    assert script.setup_clips(LABELS) == [("a.webm", "not now"), ("b.webm", "no")]
    as_object = {e["clip"]: {k: v for k, v in e.items() if k != "clip"} for e in LABELS}
    assert script.setup_clips(as_object) == [("a.webm", "not now"), ("b.webm", "no")]


def test_seed_script_never_touches_held_out_clips(fake_db, tmp_path):
    asked = []
    added, used = run(script.seed(fake_db, "u1", LABELS, tmp_path, "en", fake_transcriber(asked)))
    assert used == 2 and asked == ["a.webm", "b.webm"]
    assert run(get_counts(fake_db, "u1"))["N"][GAP] == 2


def test_seed_twice_needs_reset(fake_db, tmp_path):
    run(script.seed(fake_db, "u1", LABELS, tmp_path, "en", fake_transcriber([])))
    with pytest.raises(RuntimeError):
        run(script.seed(fake_db, "u1", LABELS, tmp_path, "en", fake_transcriber([])))
    run(script.seed(fake_db, "u1", LABELS, tmp_path, "en", fake_transcriber([]), reset=True))
    assert run(get_counts(fake_db, "u1"))["N"][GAP] == 2  # replaced, not doubled


def test_top_errors_print(fake_db, tmp_path, capsys):
    """L3 done when: the participant's top errors print."""
    run(script.seed(fake_db, "u1", LABELS, tmp_path, "en", fake_transcriber([])))
    script.print_top(run(get_counts(fake_db, "u1")), 5)
    out = capsys.readouterr().out
    assert out.splitlines()[0].split() == ["N", "dropped", "2"]


def test_top_errors_print_when_empty(capsys):
    script.print_top({}, 5)
    assert "No errors counted yet." in capsys.readouterr().out
