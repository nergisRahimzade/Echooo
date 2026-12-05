"""L4-L5: phrase-bank retrieval and reranker scoring."""
import asyncio
import importlib.util
import itertools
import json
import math
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from app.services import confusion
from app.services.confusion import ConfusionModel, Prior
from app.services.phonetics import GAP
from app.services import rerank as rerank_mod
from app.services.rerank import (
    DEFAULT_WEIGHTS,
    FEATURES,
    WEIGHT_GRID,
    Guess,
    Ranked,
    build_guesses,
    closest_phrases,
    contains,
    features_for,
    gather_guesses,
    load_phrase_bank,
    load_weights,
    order,
    phonemes_of,
    rerank,
    score,
    text_language,
    weighted_distance,
)

_EVAL = Path(__file__).resolve().parents[2] / "eval" / "phrase_bank_recall.py"
_spec = importlib.util.spec_from_file_location("phrase_bank_recall", _EVAL)
recall = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(recall)

_TUNE = _EVAL.parent / "tune_reranker.py"
_spec = importlib.util.spec_from_file_location("tune_reranker", _TUNE)
tune = importlib.util.module_from_spec(_spec)
sys.modules["tune_reranker"] = tune  # dataclasses look their module up here
_spec.loader.exec_module(tune)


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


def test_fill_cache_keeps_whisper_readings(tmp_path):
    """L5 needs n_agree, so the setup cache stores how many Whisper runs gave each guess."""
    async def transcribe(path):
        return [{"text": "ot now", "readings": ["en", "auto:en"]}]

    cache = tmp_path / "cache"
    run(recall.fill_cache(recall.setup_clips(LABELS)[:1], cache, tmp_path, transcribe))
    assert tune.read_record(cache, "a.webm")["candidates"] == [{"text": "ot now", "readings": ["en", "auto:en"]}]
    assert recall.read_cached(cache, "a.webm") == ["ot now"]


# --- L5: the four clues -------------------------------------------------------------------

def test_channel_is_minus_mean_distance_to_the_whisper_guesses():
    model = fresh()
    guesses = build_guesses(["ot now", "not no"], ["not now"], model)
    feats = features_for(guesses, model, {}, "en")
    for g, f in zip(guesses, feats):
        expected = -(weighted_distance("ot now", g.text, model) + weighted_distance("not no", g.text, model)) / 2
        assert math.isclose(f["channel"], expected)


def test_channel_uses_the_users_error_model():
    """A user who drops N: 'not now' explains Whisper's 'ot now' better than for a new user."""
    guesses = build_guesses(["ot now"], ["not now"], fresh())
    i = [g.key for g in guesses].index("not now")
    assert features_for(guesses, drops_n())[i]["channel"] > features_for(guesses, fresh())[i]["channel"]


def test_no_whisper_guess_gives_zero_channel():
    assert features_for([Guess("no", ["sound_match"], sound=0.9)], fresh())[0]["channel"] == 0.0


def test_usage_is_smoothed_log_share_of_the_phrase_bank():
    bank = {"not now": 3, "good morning": 1, "I want water": 0}
    guesses = [Guess("Not now."), Guess("good morning"), Guess("I want water"), Guess("never said")]
    usage = [f["usage"] for f in features_for(guesses, fresh(), bank)]
    total, size = 4, 3
    assert usage == pytest.approx([math.log(4 / (total + size + 1)), math.log(2 / 8), math.log(1 / 8), math.log(1 / 8)])
    assert all(math.isfinite(u) for u in usage)  # never-said sentences are not ruled out


def test_usage_without_a_phrase_bank_is_the_same_for_all():
    feats = features_for([Guess("a b"), Guess("c d")], fresh(), None)
    assert feats[0]["usage"] == feats[1]["usage"] == 0.0


def test_agree_counts_whisper_runs():
    t1 = NS(text="ot now", readings=["en", "auto:en"])
    t2 = NS(text="Ot now!", readings=["tr"])
    t3 = NS(text="hot now", readings=["en"])
    guesses = build_guesses([t1, t2, t3], ["not now"], fresh())
    agree = {g.key: f["agree"] for g, f in zip(guesses, features_for(guesses, fresh()))}
    assert agree == {"ot now": 3.0, "hot now": 1.0, "not now": 0.0}


def test_sound_match_score_kept_and_used():
    guesses = build_guesses(
        ["ot now"], [], fresh(),
        sound_matches=[{"text": "not now", "score": 0.6}, ("Not now", 0.8), NS(text="no", score=0.3), "maybe"],
    )
    sound = {g.key: f["sound"] for g, f in zip(guesses, features_for(guesses, fresh()))}
    assert sound == {"ot now": 0.0, "not now": 0.8, "no": 0.3, "maybe": 0.0}  # best score per sentence


# --- L5: score and order ---------------------------------------------------------------------

def test_score_is_the_weighted_sum():
    f = {"channel": -4.0, "usage": -2.0, "agree": 3.0, "sound": 0.5}
    assert score(f, (1, 1, 1, 1)) == pytest.approx(-2.5)
    assert score(f, (2, 0.5, 0, 1)) == pytest.approx(-8.0 - 1.0 + 0.5)


def test_order_best_first_ties_keep_original_order():
    z = dict.fromkeys(FEATURES, 0.0)
    feats = [z, {**z, "agree": 2.0}, z, {**z, "agree": 2.0}]
    assert order(feats, (1, 1, 1, 1)) == [1, 3, 0, 2]


# --- L5: rerank ---------------------------------------------------------------------------------

def many_guesses():
    whisper = [NS(text="ot now", readings=["en", "auto:en"]), NS(text="hot now", readings=["en"])]
    return build_guesses(whisper, BANK, fresh(), sound_matches=[("not today", 0.9), ("good morning", 0.2)])


def test_rerank_keeps_the_best_five_best_first():
    guesses = many_guesses()
    assert len(guesses) > 5
    ranked = rerank(guesses, fresh(), {"not now": 2}, weights=(1, 1, 1, 1))
    assert len(ranked) == 5 and all(isinstance(r, Ranked) for r in ranked)
    assert [r.score for r in ranked] == sorted((r.score for r in ranked), reverse=True)
    all_scores = [score(f, (1, 1, 1, 1)) for f in features_for(guesses, fresh(), {"not now": 2})]
    assert ranked[0].score == pytest.approx(max(all_scores))
    assert ranked[-1].score == pytest.approx(sorted(all_scores, reverse=True)[4])


def test_rerank_each_clue_can_decide():
    guesses = many_guesses()
    bank = {"not now": 5}
    assert rerank(guesses, fresh(), bank, weights=(0, 1, 0, 0))[0].text == "not now"  # said most
    assert rerank(guesses, fresh(), bank, weights=(0, 0, 1, 0))[0].text == "ot now"  # most Whisper runs
    assert rerank(guesses, fresh(), bank, weights=(0, 0, 0, 1))[0].text == "not today"  # best sound match


def test_rerank_depends_on_the_users_error_model():
    """Same guesses, channel only: the N-dropping user's 'not now' moves above 'lot now'."""
    guesses = [Guess("ot now", ["whisper"], ["en"]), Guess("lot now", ["phrase_bank"]), Guess("not now", ["phrase_bank"])]
    phrases_only = lambda ranked: [r.text for r in ranked if r.text != "ot now"]  # noqa: E731
    assert phrases_only(rerank(guesses, fresh(), weights=(1, 0, 0, 0))) == ["lot now", "not now"]
    assert phrases_only(rerank(guesses, drops_n(), weights=(1, 0, 0, 0))) == ["not now", "lot now"]


def test_rerank_fewer_than_five_and_empty():
    assert [r.text for r in rerank([Guess("a b", ["whisper"], ["en"])], fresh(), weights=(1, 1, 1, 1))] == ["a b"]
    assert rerank([], fresh(), weights=(1, 1, 1, 1)) == []


def test_ranked_as_dict_for_the_trace():
    r = Ranked(Guess("not now", ["phrase_bank", "sound_match"]), -1.234567, {"channel": -2.0, "usage": -1.0, "agree": 0.0, "sound": 0.123456})
    assert r.as_dict() == {
        "text": "not now",
        "score": -1.2346,
        "features": {"channel": -2.0, "usage": -1.0, "agree": 0.0, "sound": 0.1235},
        "sources": ["phrase_bank", "sound_match"],
    }


# --- L5: weights file --------------------------------------------------------------------------

def test_default_weights_before_tuning(tmp_path):
    assert load_weights(tmp_path / "missing.json") == DEFAULT_WEIGHTS == (1.0, 1.0, 1.0, 1.0)


def test_weights_read_from_file_and_used_by_rerank(tmp_path, monkeypatch):
    path = tmp_path / "w.json"
    path.write_text(json.dumps({"weights": {"channel": 0, "usage": 0, "agree": 0, "sound": 2}}), encoding="utf-8")
    assert load_weights(path) == (0.0, 0.0, 0.0, 2.0)
    monkeypatch.setattr(rerank_mod, "DEFAULT_WEIGHTS_PATH", path)
    assert rerank(many_guesses(), fresh())[0].text == "not today"  # sound only


# --- L5: tuning on setup clips (eval/tune_reranker.py) ----------------------------------------------

Z = dict.fromkeys(FEATURES, 0.0)


def clip(truth, keys, feats, whisper_first=None, echo=None):
    return tune.ClipData(clip=truth, truth=truth, keys=keys, feats=[{**Z, **f} for f in feats], whisper_first=whisper_first, echo=echo)


def test_weight_grid_is_every_combination_but_all_zero():
    grid = tune.weight_grid()
    assert len(grid) == 4 ** 4 - 1 and len(set(grid)) == len(grid)
    assert all(set(w) <= set(WEIGHT_GRID) and any(w) for w in grid)
    assert [sum(w) for w in grid] == sorted(sum(w) for w in grid)


def test_choose_finds_weights_that_put_the_right_sentence_first():
    # Right sentence is second by order; only a usage weight above the agree weight lifts it.
    data = [clip("b", ["a", "b"], [{"agree": 1}, {"usage": 1}]) for _ in range(3)]
    w = tune.choose(data)
    assert tune.evaluate(data, w)["top1"] == 3
    assert w == (0.0, 0.5, 0.0, 0.0)  # ties go to the smallest weights


def test_leave_one_out_is_not_optimistic():
    """Two clips that want opposite weights: tuned on both gets 1 right, judged honestly 0."""
    c1 = clip("t", ["x", "t"], [{"usage": 1}, {"channel": 1}])
    c2 = clip("t", ["x", "t"], [{"channel": 1}, {"usage": 1}])
    assert tune.evaluate([c1, c2], tune.choose([c1, c2]))["top1"] == 1
    assert tune.leave_one_out([c1, c2]) == 0


def test_rank_and_top5():
    c = clip("t", list("abcdeft"), [{"agree": 7 - i} for i in range(7)])
    assert tune.rank_of_truth(c, (0, 0, 1, 0)) == 7
    assert tune.evaluate([c], (0, 0, 1, 0)) == {"top1": 0, "top5": 0, "mrr": pytest.approx(1 / 7)}
    assert tune.rank_of_truth(clip("t", ["a"], [{}]), (1, 1, 1, 1)) is None


def setup_cache(tmp_path, echo=False):
    cache = tmp_path / "cache"
    write_cache(cache, "a.webm", ["ot now"])
    write_cache(cache, "b.webm", ["not now"])
    write_cache(cache, "c.webm", ["good mornin"])
    (cache / "d.json").write_text("not json: held-out clips must never be read", encoding="utf-8")
    if echo:
        for name, chosen in [("a", "ot now"), ("b", "not now"), ("c", "good morning")]:
            rec = json.loads((cache / f"{name}.json").read_text(encoding="utf-8"))
            (cache / f"{name}.json").write_text(json.dumps({**rec, "echo": chosen}), encoding="utf-8")
    return cache


def test_prepare_uses_only_other_setup_clips(tmp_path):
    data, missing = tune.prepare(recall.setup_clips(LABELS), setup_cache(tmp_path), Prior(), "en")
    assert missing == 0 and [d.clip for d in data] == ["a.webm", "b.webm", "c.webm"]
    a, b, c = data
    assert "not now" in a.keys  # said in clip b
    assert "good morning" not in c.keys  # only clip c itself said it
    assert a.whisper_first == "ot now" and a.echo is None
    assert all(len(d.feats) == len(d.keys) for d in data)


def test_prepare_leaves_the_clip_out_of_the_error_counts(tmp_path, monkeypatch):
    seen = []
    real = tune.confusion.ConfusionModel

    def spy(counts, prior):
        seen.append(counts)
        return real(counts, prior)

    monkeypatch.setattr(tune.confusion, "ConfusionModel", spy)
    clips = recall.setup_clips(LABELS)
    tune.prepare(clips, setup_cache(tmp_path), Prior(), "en")
    for (clip_name, truth), counts in zip(clips, seen):
        others = sum((confusion.pairs_for_guesses(t, recall.read_cached(tmp_path / "cache", c)) for c, t in clips if c != clip_name), confusion.Counter())
        assert counts == tune._nested(others)


def test_prepare_counts_missing_cache(tmp_path):
    data, missing = tune.prepare(recall.setup_clips(LABELS), tmp_path / "none", Prior(), "en")
    assert data == [] and missing == 3


def test_report_without_cached_echo_compares_with_whisper(tmp_path):
    data, missing = tune.prepare(recall.setup_clips(LABELS), setup_cache(tmp_path), Prior(), "en")
    r = tune.report(data, missing)
    assert r["clips"] == 3 and r["whisper_first"] == 1 and r["echo"] is None
    assert r["baseline"] == "Whisper's first guess"
    assert r["anywhere"] == 2  # clip c's sentence is not a guess
    assert r["reranker_loo"] <= r["reranker_tuned"] <= r["top5"] <= r["anywhere"]
    assert set(r["weights"]) == set(FEATURES)


def test_report_with_cached_echo_compares_with_echo(tmp_path):
    data, missing = tune.prepare(recall.setup_clips(LABELS), setup_cache(tmp_path, echo=True), Prior(), "en")
    r = tune.report(data, missing)
    assert r["echo"] == 2 and r["baseline"] == "current Echo"
    assert r["gap"] == r["reranker_loo"] - 2


@pytest.mark.parametrize("ahead, better", [(0, False), (2, False), (3, True), (4, True), (-3, False)])
def test_w1_rule_three_clips_or_more(ahead, better):
    """Reranker right on 5 clips; current Echo right on 5 - ahead."""
    data = [clip("t", ["t"], [{}]) for _ in range(5)]  # the right sentence is the only guess
    data += [clip("t", ["x", "t"], [{"agree": 1}, {}]) for _ in range(3)]  # never first for the reranker
    for i, d in enumerate(data):
        d.echo = "t" if i < 5 - ahead else "x"
    r = tune.report(data, 0)
    assert r["reranker_loo"] == 5 and r["echo"] == 5 - ahead
    assert r["better"] is better


def test_tuning_saves_weights_rerank_can_load(tmp_path, capsys):
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps(LABELS), encoding="utf-8")
    out = tmp_path / "data" / "reranker_weights.json"
    cache = setup_cache(tmp_path)
    assert tune.main(["--labels", str(labels), "--cache-dir", str(cache), "--prior", str(tmp_path / "no_prior.json"), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "Current Echo" in printed and "not cached" in printed and "RERANKER stays off" in printed
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert load_weights(out) == tuple(doc["weights"][f] for f in FEATURES)
    assert doc["setup_results"]["clips"] == 3


def test_no_save_writes_nothing(tmp_path):
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps(LABELS), encoding="utf-8")
    out = tmp_path / "w.json"
    tune.main(["--labels", str(labels), "--cache-dir", str(setup_cache(tmp_path)), "--prior", str(tmp_path / "x.json"), "--out", str(out), "--no-save"])
    assert not out.exists()
