"""L1: 'not' vs. 'ot' gives one dropped N."""
import pytest

from app.services.phonetics import GAP, align, to_phonemes


def _deletions(pairs):
    return [p for p in pairs if p[1] == GAP]


def _insertions(pairs):
    return [p for p in pairs if p[0] == GAP]


# --- The L1 "done when" test -------------------------------------------------

def test_not_vs_ot_gives_one_dropped_n():
    pairs = align(to_phonemes("not", "en"), to_phonemes("ot", "en"))
    assert _deletions(pairs) == [("N", GAP)]
    assert _insertions(pairs) == []


# --- to_phonemes: English ----------------------------------------------------

def test_english_phonemes_without_stress_digits():
    assert to_phonemes("not", "en") == ["N", "AA", "T"]


def test_english_drops_spaces_and_punctuation():
    phones = to_phonemes("I do not want it.", "en")
    assert phones == ["AY", "D", "UW", "N", "AA", "T", "W", "AA", "N", "T", "IH", "T"]


def test_english_region_code_accepted():
    assert to_phonemes("not", "en-US") == to_phonemes("not", "en")


# --- to_phonemes: Turkish ----------------------------------------------------

def test_turkish_letter_to_sound():
    assert to_phonemes("çay", "tr") == ["tʃ", "a", "j"]
    assert to_phonemes("şeker", "tr") == ["ʃ", "e", "k", "e", "ɾ"]


def test_turkish_dotted_and_dotless_i_uppercase():
    assert to_phonemes("IŞIK", "tr") == ["ɯ", "ʃ", "ɯ", "k"]
    assert to_phonemes("İstanbul", "tr")[0] == "i"


def test_turkish_skips_spaces_and_punctuation():
    assert to_phonemes("su, ver!", "tr") == ["s", "u", "v", "e", "ɾ"]


# --- to_phonemes: edge cases -------------------------------------------------

def test_empty_text_gives_no_phonemes():
    assert to_phonemes("", "en") == []
    assert to_phonemes("   ", "tr") == []


def test_unsupported_language_raises():
    with pytest.raises(ValueError):
        to_phonemes("bonjour", "fr")


# --- align -------------------------------------------------------------------

def test_identical_sequences_all_matches():
    assert align(["N", "AA", "T"], ["N", "AA", "T"]) == [("N", "N"), ("AA", "AA"), ("T", "T")]


def test_substitution_pair():
    assert align(["T", "IH", "N"], ["D", "IH", "N"]) == [("T", "D"), ("IH", "IH"), ("N", "N")]


def test_insertion_pair():
    assert align(["AA", "T"], ["N", "AA", "T"]) == [(GAP, "N"), ("AA", "AA"), ("T", "T")]


def test_empty_sides():
    assert align([], ["N"]) == [(GAP, "N")]
    assert align(["N"], []) == [("N", GAP)]
    assert align([], []) == []


def test_string_input_is_split_on_whitespace():
    assert align("N AA T", "AA T") == [("N", GAP), ("AA", "AA"), ("T", "T")]


def test_pairs_cover_both_sequences_and_minimal_edits():
    ref = ["DH", "AH", "K", "AE", "T"]
    hyp = ["K", "AE", "P", "S"]
    pairs = align(ref, hyp)
    assert [p for p, _ in pairs if p != GAP] == ref
    assert [q for _, q in pairs if q != GAP] == hyp
    assert sum(p != q for p, q in pairs) == 4  # Levenshtein distance
