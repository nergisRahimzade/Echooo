"""L4-L5: phrase-bank retrieval and reranker scoring."""
import asyncio
import importlib.util
import itertools
import json
import math
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from app.services import confusion
from app.services.confusion import ConfusionModel, Prior
from app.services.phonetics import GAP
from app.services.rerank import (
    Guess,
    build_guesses,
    closest_phrases,
    contains,
    gather_guesses,
    load_phrase_bank,
    phonemes_of,
    text_language,
    weighted_distance,
)

_EVAL = Path(__file__).resolve().parents[2] / "eval" / "phrase_bank_recall.py"
_spec = importlib.util.spec_from_file_location("phrase_bank_recall", _EVAL)
recall = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(recall)


def run(coro):
    return asyncio.run(coro)


class UnitCost:
    """Plain Levenshtein: matches free, every edit costs 1."""

    def cost(self, p, q):
        return 0.0 if p == q else 1.0


def levenshtein(a, b):
    d = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, d[0] = d[0], i
        for j, y in enumerate(b, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (x != y))
    return d[-1]


def fresh():
    return ConfusionModel({}, Prior())


def drops_n():
    """A user whose N is often dropped (as after a few fixes of 'not' -> 'ot')."""
    return ConfusionModel({"N": {GAP: 30, "N": 10}}, Prior())


# --- weighted_distance -----------------------------------------------------------

@pytest.mark.parametrize(
    "a, b",
    [("N AA T", "AA T"), ("K AE T", "K AE P S"), ("", "S"), ("T", ""), ("", ""), ("DH AH K AE T", "K AE P S")],
)
def test_dp_is_exact_edit_distance_with_unit_costs(a, b):
    assert weighted_distance(a.split(), b.split(), UnitCost()) == levenshtein(b.split(), a.split())


def test_identical_sentence_costs_only_its_matches():
    model = fresh()
    ph = phonemes_of("not now")
    expected = sum(model.cost(p, p) for p in ph)
    assert math.isclose(weighted_distance("not now", "not now", model), expected)


def test_closer_sentence_has_smaller_distance():
    model = fresh()
    assert weighted_distance("ot now", "not now", model) < weighted_distance("ot now", "good morning", model)


def test_uses_the_users_error_model():
    """The user's usual mistake (dropped N) makes 'not' a better explanation of 'ot'."""
    assert weighted_distance("ot", "not", drops_n()) < weighted_distance("ot", "not", fresh())
    # ...and only that mistake gets cheaper: N swapped for M is not helped.
    gap_cost = drops_n().cost("N", GAP)
    assert gap_cost < drops_n().cost("N", "M")


def test_direction_meant_vs_heard():
    """h is what Whisper heard, b what the user meant: a dropped N in h is cost(N, -)."""
    model = ConfusionModel({"N": {GAP: 1000}}, Prior())
    assert weighted_distance(["T"], ["N", "T"], model) < weighted_distance(["N", "T"], ["T"], model)


def test_early_stop_returns_inf_beyond_limit():
    model = fresh()
    full = weighted_distance("ot now", "good morning everyone", model)
    assert weighted_distance("ot now", "good morning everyone", model, limit=full / 2) == math.inf
    assert weighted_distance("ot now", "good morning everyone", model, limit=full + 1) == full


def test_turkish_sentences():
    model = fresh()
    assert weighted_distance("su istiym", "su istiyorum", model, lang="tr") < weighted_distance(
        "su istiym", "kapıyı kapat", model, lang="tr"
    )


def test_language_for_mixed_users():
    assert text_language("hello", "en") == "en"
    assert text_language("çay istiyorum", None) == "tr"
    assert text_language("I want tea", None) == "en"


# --- closest_phrases -------------------------------------------------------------

BANK = ["not now", "good morning", "I want water", "turn off the light", "no", "not today"]


def test_three_closest_nearest_first():
    model = fresh()
    got = closest_phrases("ot now", BANK, model)
    assert len(got) == 3
    assert got[0][0] == "not now"
    assert [d for _, d in got] == sorted(d for _, d in got)


def test_early_stop_does_not_change_the_answer():
    model = fresh()
    brute = sorted(((b, weighted_distance("ot now", b, model)) for b in BANK), key=lambda t: t[1])[:3]
    assert closest_phrases("ot now", BANK, model) == brute


def test_fewer_phrases_than_k():
    assert len(closest_phrases("ot", ["not"], fresh())) == 1
    assert closest_phrases("ot", [], fresh()) == []


# --- build_guesses ------------------------------------------------------------------

def test_phrase_bank_adds_the_right_sentence():
    """L4 goal: Whisper heard 'ot now'; the user said 'not now' before, so it becomes a guess."""
    guesses = build_guesses(["ot now"], BANK, drops_n())
    assert not contains(["ot now"], "not now")
    assert contains(guesses, "not now")
    g = next(g for g in guesses if g.text == "not now")
    assert g.sources == ["phrase_bank"] and g.near == "ot now" and g.distance > 0


def test_three_phrase_bank_guesses_per_whisper_guess():
    guesses = build_guesses(["ot now", "good mornin"], BANK, fresh())
    from_bank = [g for g in guesses if "phrase_bank" in g.sources]
    assert 3 <= len(from_bank) <= 6
    assert [g.text for g in guesses[:2]] == ["ot now", "good mornin"]  # Whisper guesses first


def test_duplicates_removed_and_sources_merged():
    guesses = build_guesses(["Not now.", "not now"], ["not now", "no"], fresh(), sound_matches=["NOT NOW"])
    same = [g for g in guesses if g.key == "not now"]
    assert len(same) == 1
    assert same[0].sources == ["whisper", "sound_match", "phrase_bank"]
    assert same[0].text == "Not now."  # first spelling kept


def test_whisper_readings_are_kept():
    t1 = NS(text="ot now", readings=["tr", "auto:tr"])
    t2 = NS(text="Ot now!", readings=["en"])
    g = build_guesses([t1, t2], [], fresh())[0]
    assert g.readings == ["tr", "auto:tr", "en"]  # how many Whisper runs agree (L5)


def test_empty_texts_are_skipped():
    guesses = build_guesses(["", "  ", "ot"], ["", "not"], fresh())
    assert [g.text for g in guesses] == ["ot", "not"]


def test_phrase_bank_guesses_sorted_by_distance():
    guesses = build_guesses(["ot now"], BANK, fresh())
    dists = [g.distance for g in guesses if g.sources == ["phrase_bank"]]
    assert dists == sorted(dists)


def test_no_whisper_guess_means_no_phrase_bank_guess():
    assert build_guesses([], BANK, fresh(), sound_matches=["no"]) == [Guess("no", ["sound_match"])]


def test_contains():
    assert contains([Guess("Not now.")], "not now")
    assert not contains(["no"], "not now")


# --- MongoDB phrase bank ---------------------------------------------------------------

def seed_db(db):
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    utterances = [
        {"user_id": "u", "status": "approved", "sentence": "not now", "created_at": t0},
        {"user_id": "u", "status": "approved", "sentence": "not now", "created_at": t0},
        {"user_id": "u", "status": "approved", "sentence": "wrong", "final_text": "I want water", "was_corrected": True, "created_at": t0},
        {"user_id": "u", "status": "approved", "sentence": "disputed one", "disputed": True, "created_at": t0},
        {"user_id": "u", "status": "rejected", "sentence": "rejected one", "created_at": t0},
        {"user_id": "other", "status": "approved", "sentence": "someone else", "created_at": t0},
    ]
    samples = [
        {"user_id": "u", "text": "good morning", "language": "en", "created_at": t0},
        {"user_id": "u", "text": "günaydın", "language": "tr", "created_at": t0},
        {"user_id": "u", "text": "not now", "language": "en", "created_at": t0},
    ]
    run(db.utterances.insert_many(utterances))
    run(db.enrollment_samples.insert_many(samples))


def test_phrase_bank_from_approved_and_enrolled(fake_db):
    seed_db(fake_db)
    bank = run(load_phrase_bank(fake_db, "u", "en"))
    assert bank["not now"] == 2  # approved twice (enrollment does not lower it)
    assert bank["I want water"] == 2  # helper correction counts extra
    assert bank["good morning"] == 0  # enrolled, never approved
    assert "günaydın" not in bank  # one-language user: other language left out
    assert not {"disputed one", "rejected one", "someone else", "wrong"} & set(bank)


def test_gather_guesses_end_to_end(fake_db):
    seed_db(fake_db)
    run(confusion.add_counts(fake_db, "u", [("N", GAP)] * 20))
    guesses = run(gather_guesses(fake_db, "u", ["ot now"], "en"))
    assert contains(guesses, "not now")
    assert guesses[0].sources == ["whisper"]


# --- Error-model speed-up stays correct ----------------------------------------------------

def test_model_cost_cache_matches_formula():
    model = drops_n()
    for p, q in itertools.product(["N", "T", GAP], ["N", "AA", GAP]):
        if p == q == GAP:
            continue
        assert model.cost(p, q) == confusion.cost(p, q, model.counts, model.prior)
        assert model.cost(p, q) == model.cost(p, q)


# --- L4 done when: right sentence in the list more often (setup clips) ----------------------

def write_cache(cache_dir, clip, texts):
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / f"{Path(clip).stem}.json").write_text(json.dumps({"candidates": [{"text": t} for t in texts]}), encoding="utf-8")


LABELS = [
    {"clip": "a.webm", "text": "not now", "split": "setup"},
    {"clip": "b.webm", "text": "not now", "split": "setup"},
    {"clip": "c.webm", "text": "good morning", "split": "setup"},
    {"clip": "d.webm", "text": "held out sentence", "split": "heldout"},
]


def test_recall_with_phrase_bank_on_setup_clips(tmp_path):
    cache = tmp_path / "cache"
    write_cache(cache, "a.webm", ["ot now"])
    write_cache(cache, "b.webm", ["not now"])
    write_cache(cache, "c.webm", ["good mornin"])
    write_cache(cache, "d.webm", ["held out sentence"])
    clips = recall.setup_clips(LABELS)
    r = recall.evaluate(clips, cache, fresh(), "en")
    assert r["clips"] == 3 and r["missing"] == 0
    assert r["whisper"] == 1  # only clip b
    assert r["with_bank"] == 2  # clip a gains 'not now' (said in clip b); clip c's text was never said before
    assert r["seen_before"] == 2


def test_recall_counts_missing_cache(tmp_path):
    r = recall.evaluate(recall.setup_clips(LABELS), tmp_path / "none", fresh(), "en")
    assert r["clips"] == 0 and r["missing"] == 3


def test_fill_cache_second_run_makes_no_calls(tmp_path):
    asked = []

    async def transcribe(path):
        asked.append(path.name)
        return ["ot now"]

    clips = recall.setup_clips(LABELS)
    cache = tmp_path / "cache"
    assert run(recall.fill_cache(clips, cache, tmp_path, transcribe)) == 3
    assert run(recall.fill_cache(clips, cache, tmp_path, transcribe)) == 0
    assert asked == ["a.webm", "b.webm", "c.webm"]  # held-out clip never transcribed
    assert recall.read_cached(cache, "a.webm") == ["ot now"]
