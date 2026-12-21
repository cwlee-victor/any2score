"""Tests for LeadSheet IR validator."""

from any2score.schema import ChordEvent, MeasureSpec, NoteEvent, ScoreSpec
from any2score.validator import validate_score


def test_valid_score_passes() -> None:
    score = ScoreSpec(
        title="Valid Test",
        key="C",
        time_signature="4/4",
        tempo=90,
        measures=[
            MeasureSpec(
                chords=[ChordEvent(beat=1, symbol="C"), ChordEvent(beat=3, symbol="G7")],
                notes=[
                    NoteEvent(pitch="C4", duration=1, lyric="一"),
                    NoteEvent(pitch="E4", duration=1, lyric="二"),
                    NoteEvent(pitch="G4", duration=2, lyric="三"),
                ],
            )
        ],
    )
    res = validate_score(score)
    assert res.is_valid
    assert not res.errors


def test_measure_duration_mismatch_detected() -> None:
    score = ScoreSpec(
        title="Bad Beats",
        key="C",
        time_signature="4/4",
        measures=[
            MeasureSpec(
                notes=[
                    NoteEvent(pitch="C4", duration=1),
                    NoteEvent(pitch="D4", duration=1),
                    NoteEvent(pitch="E4", duration=1),
                ]
            )
        ],
    )
    res = validate_score(score)
    assert not res.is_valid
    assert any("duration mismatch" in e.message.lower() for e in res.errors)


def test_invalid_tie_and_out_of_bounds_chord_detected() -> None:
    score = ScoreSpec(
        title="Bad Tie & Chord",
        key="C",
        time_signature="4/4",
        measures=[
            MeasureSpec(
                chords=[ChordEvent(beat=5.5, symbol="C")],
                notes=[
                    NoteEvent(pitch="C4", duration=2, tie="start"),
                    NoteEvent(pitch="D4", duration=2, tie="stop"),
                ],
            )
        ],
    )
    res = validate_score(score)
    assert not res.is_valid
    assert any("outside measure" in e.message.lower() for e in res.errors)
    assert any("does not match" in e.message.lower() for e in res.errors)
