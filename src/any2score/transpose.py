"""Whole-score transposition helper (key signatures, melody pitches, and chord symbols)."""

from __future__ import annotations

from any2score.schema import ScoreSpec
from any2score.theory import (
    FLAT_PC_NAMES,
    SHARP_PC_NAMES,
    STEP_TO_SEMITONE,
    parse_key,
    parse_pitch,
    transpose_chord,
    transpose_pitch,
)


def _transpose_key_str(key_str: str, semitones: int) -> tuple[str, bool]:
    info = parse_key(key_str)
    tonic_step = info.tonic[0]
    tonic_alter = 1 if "#" in info.tonic else (-1 if "b" in info.tonic else 0)
    tonic_pc = (STEP_TO_SEMITONE[tonic_step] + tonic_alter) % 12
    new_pc = (tonic_pc + semitones) % 12

    # Pick common key spelling (avoid 6+ sharps/flats where simpler enharmonic exists)
    if info.mode == "major":
        preferred = {
            0: "C", 1: "Db", 2: "D", 3: "Eb", 4: "E", 5: "F",
            6: "F#", 7: "G", 8: "Ab", 9: "A", 10: "Bb", 11: "B",
        }[new_pc]
        new_key = parse_key(preferred)
    else:
        preferred = {
            0: "Cm", 1: "C#m", 2: "Dm", 3: "Ebm", 4: "Em", 5: "Fm",
            6: "F#m", 7: "Gm", 8: "G#m", 9: "Am", 10: "Bbm", 11: "Bm",
        }[new_pc]
        new_key = parse_key(preferred)
    return (new_key.canonical, new_key.prefer_flats)


def transpose_score(score: ScoreSpec, semitones: int) -> ScoreSpec:
    """Return a deep-copied ScoreSpec transposed by `semitones` (positive = up, negative = down)."""
    if semitones == 0:
        return score.model_copy(deep=True)

    out = score.model_copy(deep=True)
    new_key, prefer_flats = _transpose_key_str(out.key, semitones)
    out.key = new_key

    # Keep track of current spelling preference across modulations
    cur_flats = prefer_flats
    for measure in out.measures:
        if measure.key:
            mod_key, cur_flats = _transpose_key_str(measure.key, semitones)
            measure.key = mod_key

        for chord in measure.chords:
            chord.symbol = transpose_chord(chord.symbol, semitones, prefer_flats=cur_flats)

        for note in measure.notes:
            if not note.is_rest and not note.is_slash and note.pitch:
                p = parse_pitch(note.pitch)
                note.pitch = transpose_pitch(p, semitones, prefer_flats=cur_flats).to_str()

    # Keep unused imports silenced cleanly
    _ = (FLAT_PC_NAMES, SHARP_PC_NAMES)
    return out
