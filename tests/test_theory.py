"""Tests for music theory primitives: pitches, keys, durations, chords, and Jianpu mapping."""

from fractions import Fraction

import pytest

from any2score.theory import (
    jianpu_degree_to_pitch,
    parse_chord,
    parse_duration,
    parse_key,
    parse_pitch,
    parse_time_signature,
    transpose_chord,
)


def test_parse_pitch_and_midi() -> None:
    c4 = parse_pitch("C4")
    assert c4.midi == 60
    assert c4.to_str() == "C4"

    fs5 = parse_pitch("F♯5")
    assert fs5.step == "F" and fs5.alter == 1 and fs5.octave == 5
    assert fs5.midi == 78

    bb3 = parse_pitch("B♭3")
    assert bb3.step == "B" and bb3.alter == -1 and bb3.octave == 3
    assert bb3.midi == 58


def test_parse_duration_and_triplet_snapping() -> None:
    assert parse_duration(1) == Fraction(1, 1)
    assert parse_duration(1.5) == Fraction(3, 2)
    assert parse_duration("1/3") == Fraction(1, 3)
    assert parse_duration(0.3333) == Fraction(1, 3)
    assert parse_duration(0.6667) == Fraction(2, 3)
    with pytest.raises(ValueError):
        parse_duration(0)


def test_parse_key_and_jianpu_degrees() -> None:
    k_g = parse_key("1=G")
    assert k_g.canonical == "G" and k_g.fifths == 1
    assert jianpu_degree_to_pitch(1, k_g).to_str() == "G4"
    assert jianpu_degree_to_pitch(7, k_g).to_str() == "F#5"

    k_eb = parse_key("Eb")
    assert k_eb.fifths == -3 and k_eb.prefer_flats
    assert jianpu_degree_to_pitch(3, k_eb).to_str() == "G4"
    assert jianpu_degree_to_pitch(4, k_eb).to_str() == "Ab4"

    k_am = parse_key("Am")
    assert k_am.mode == "minor" and k_am.fifths == 0
    assert jianpu_degree_to_pitch(6, k_am).to_str() == "A4"


def test_parse_time_signature() -> None:
    assert parse_time_signature("4/4").quarter_capacity == Fraction(4, 1)
    assert parse_time_signature("3/4").quarter_capacity == Fraction(3, 1)
    assert parse_time_signature("6/8").quarter_capacity == Fraction(3, 1)
    assert parse_time_signature("C").canonical == "4/4"


@pytest.mark.parametrize(
    ("raw", "expected_canonical", "expected_kind"),
    [
        ("C", "C", "major"),
        ("Am", "Am", "minor"),
        ("Fmaj7", "Fmaj7", "major-seventh"),
        ("G7sus4", "G7sus4", "dominant"),
        ("Cadd9", "Cadd9", "major"),
        ("F#m7b5", "F#m7b5", "half-diminished"),
        ("Bø7", "Bm7b5", "half-diminished"),
        ("C/G", "C/G", "major"),
        ("Am7/G", "Am7/G", "minor-seventh"),
        ("D7b9", "D7b9", "dominant"),
        ("N.C.", "N.C.", "none"),
    ],
)
def test_parse_chords(raw: str, expected_canonical: str, expected_kind: str) -> None:
    c = parse_chord(raw)
    assert c.canonical == expected_canonical
    assert c.musicxml_kind == expected_kind


def test_transpose_chord() -> None:
    assert transpose_chord("C/G", 2) == "D/A"
    assert transpose_chord("Am7", 3, prefer_flats=True) == "Cm7"
    assert transpose_chord("N.C.", 5) == "N.C."
