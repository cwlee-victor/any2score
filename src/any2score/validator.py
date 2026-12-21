"""Strict structural, rhythmic, and music-theory validation for LeadSheet IR."""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Literal

from any2score.schema import ScoreSpec
from any2score.theory import (
    Pitch,
    parse_beat_offset,
    parse_chord,
    parse_duration,
    parse_key,
    parse_pitch,
    parse_time_signature,
)


@dataclass(slots=True)
class ValidationIssue:
    severity: Literal["error", "warning"]
    measure: int | None
    field: str
    message: str
    suggestion: str | None = None

    def format(self) -> str:
        loc = f"Measure {self.measure}" if self.measure is not None else "Score"
        base = f"[{self.severity.upper()}] {loc} ({self.field}): {self.message}"
        if self.suggestion:
            base += f" -> Hint: {self.suggestion}"
        return base


@dataclass(slots=True)
class ValidationResult:
    issues: list[ValidationIssue] = field(default_factory=list)

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0

    def format_report(self) -> str:
        if not self.issues:
            return "OK: Score passed all structural, rhythmic, pitch, and chord checks."
        lines = [issue.format() for issue in self.issues]
        return "\n".join(lines)


def validate_score(score: ScoreSpec) -> ValidationResult:
    """Validate a ScoreSpec thoroughly and return structured errors and warnings."""
    result = ValidationResult()

    # 1. Global key & time signature
    try:
        parse_key(score.key)
    except ValueError as exc:
        result.issues.append(
            ValidationIssue("error", None, "key", str(exc), "Use keys like 'C', 'G', 'Bb', 'Am', 'F#m'.")
        )

    try:
        current_ts = parse_time_signature(score.time_signature)
    except ValueError as exc:
        result.issues.append(
            ValidationIssue("error", None, "time_signature", str(exc), "Use meters like '4/4', '3/4', '6/8'.")
        )
        current_ts = parse_time_signature("4/4")

    open_tie_pitch: Pitch | None = None
    open_tie_measure: int | None = None
    open_slur = False
    has_any_melody = False
    has_any_chord = False
    has_any_lyric = False

    next_number = 0 if (score.measures and score.measures[0].pickup) else 1

    for idx, measure in enumerate(score.measures):
        m_num = measure.number if measure.number is not None else next_number
        next_number = m_num + 1

        # Local key/time changes
        if measure.key:
            try:
                parse_key(measure.key)
            except ValueError as exc:
                result.issues.append(
                    ValidationIssue("error", m_num, "key", str(exc))
                )

        if measure.time_signature:
            try:
                current_ts = parse_time_signature(measure.time_signature)
            except ValueError as exc:
                result.issues.append(
                    ValidationIssue("error", m_num, "time_signature", str(exc))
                )

        capacity = current_ts.quarter_capacity

        # Validate notes & total beat sum
        if not measure.notes:
            result.issues.append(
                ValidationIssue(
                    "error",
                    m_num,
                    "notes",
                    "Measure has no notes or rests.",
                    f"Add at least a whole/measure rest of duration {float(capacity)}.",
                )
            )
            continue

        total_dur = Fraction(0, 1)
        for n_idx, note in enumerate(measure.notes):
            try:
                dur = parse_duration(note.duration)
            except ValueError as exc:
                result.issues.append(
                    ValidationIssue("error", m_num, f"notes[{n_idx}].duration", str(exc))
                )
                continue

            total_dur += dur

            if note.lyric or note.lyrics:
                has_any_lyric = True
                if note.is_rest:
                    result.issues.append(
                        ValidationIssue(
                            "warning",
                            m_num,
                            f"notes[{n_idx}].lyric",
                            "Lyric attached to a rest will not be rendered cleanly.",
                            "Attach lyrics to pitched notes or slash beats instead of rests.",
                        )
                    )

            pitch_obj: Pitch | None = None
            if note.is_rest:
                if open_tie_pitch is not None:
                    result.issues.append(
                        ValidationIssue(
                            "error",
                            m_num,
                            f"notes[{n_idx}].tie",
                            f"Open tie from measure {open_tie_measure} ({open_tie_pitch.to_str()}) was interrupted by a rest.",
                            "Close the tie on a matching pitch or remove 'tie: start' from the previous note.",
                        )
                    )
                    open_tie_pitch = None
            elif note.is_slash:
                if open_tie_pitch is not None:
                    open_tie_pitch = None
            else:
                has_any_melody = True
                try:
                    pitch_obj = parse_pitch(note.pitch or "")
                except ValueError as exc:
                    result.issues.append(
                        ValidationIssue("error", m_num, f"notes[{n_idx}].pitch", str(exc))
                    )
                    continue

                if pitch_obj.midi < 48 or pitch_obj.midi > 88:
                    result.issues.append(
                        ValidationIssue(
                            "warning",
                            m_num,
                            f"notes[{n_idx}].pitch",
                            f"Pitch '{pitch_obj.to_str()}' is unusually extreme for vocal treble staff.",
                            "Check octave (typical vocal melody is G3..G5).",
                        )
                    )

                # Tie state machine
                if open_tie_pitch is not None:
                    if note.tie not in {"stop", "continue"}:
                        result.issues.append(
                            ValidationIssue(
                                "error",
                                m_num,
                                f"notes[{n_idx}].tie",
                                f"Expected tie 'stop' or 'continue' to resolve open tie from measure {open_tie_measure} ({open_tie_pitch.to_str()}).",
                                "Set tie='stop' on this note (if same pitch) or remove tie='start' on the preceding note.",
                            )
                        )
                        open_tie_pitch = None
                    elif pitch_obj.midi != open_tie_pitch.midi:
                        result.issues.append(
                            ValidationIssue(
                                "error",
                                m_num,
                                f"notes[{n_idx}].pitch",
                                f"Tied note pitch '{pitch_obj.to_str()}' does not match tied source '{open_tie_pitch.to_str()}'.",
                                "Ties only connect identical pitches; use 'slur' for different pitches.",
                            )
                        )
                        open_tie_pitch = None
                    else:
                        if note.tie == "stop":
                            open_tie_pitch = None
                        else:
                            open_tie_pitch = pitch_obj
                            open_tie_measure = m_num
                else:
                    if note.tie == "start":
                        open_tie_pitch = pitch_obj
                        open_tie_measure = m_num
                    elif note.tie in {"stop", "continue"}:
                        result.issues.append(
                            ValidationIssue(
                                "error",
                                m_num,
                                f"notes[{n_idx}].tie",
                                f"Unexpected tie='{note.tie}' without a preceding tie='start'.",
                                "Remove this tie or add tie='start' to the preceding note of the same pitch.",
                            )
                        )

            if note.slur == "start":
                open_slur = True
            elif note.slur == "stop":
                open_slur = False

        # Measure duration check
        if measure.pickup:
            if total_dur > capacity:
                result.issues.append(
                    ValidationIssue(
                        "error",
                        m_num,
                        "notes",
                        f"Pickup measure duration ({float(total_dur):g} beats) exceeds time signature capacity ({float(capacity):g} beats for {current_ts.canonical}).",
                        "Reduce note durations in pickup measure or set pickup=false.",
                    )
                )
        else:
            if total_dur != capacity:
                diff = capacity - total_dur
                direction = "short" if diff > 0 else "over"
                result.issues.append(
                    ValidationIssue(
                        "error",
                        m_num,
                        "notes",
                        (
                            f"Measure duration mismatch: notes sum to {total_dur} "
                            f"({float(total_dur):.4g} quarter beats), expected {capacity} "
                            f"({float(capacity):.4g}) for {current_ts.canonical} ({direction} by {abs(diff)})."
                        ),
                        (
                            f"Adjust note/rest durations in measure {m_num} so they sum to exactly {capacity} quarter beats."
                        ),
                    )
                )

        # Validate chords in measure
        measure_limit = total_dur if measure.pickup else capacity
        seen_chord_offsets: set[Fraction] = set()
        for c_idx, chord in enumerate(measure.chords):
            has_any_chord = True
            try:
                parse_chord(chord.symbol)
            except ValueError as exc:
                result.issues.append(
                    ValidationIssue("error", m_num, f"chords[{c_idx}].symbol", str(exc))
                )
            try:
                offset = parse_beat_offset(chord.beat)
            except ValueError as exc:
                result.issues.append(
                    ValidationIssue("error", m_num, f"chords[{c_idx}].beat", str(exc))
                )
                continue

            if offset >= measure_limit:
                result.issues.append(
                    ValidationIssue(
                        "error",
                        m_num,
                        f"chords[{c_idx}].beat",
                        (
                            f"Chord '{chord.symbol}' at beat {chord.beat} (offset {offset}) "
                            f"falls outside measure length ({measure_limit} quarter beats)."
                        ),
                        f"Place chord beat strictly in [1, {float(measure_limit) + 1:g}).",
                    )
                )
            if offset in seen_chord_offsets:
                result.issues.append(
                    ValidationIssue(
                        "warning",
                        m_num,
                        f"chords[{c_idx}].beat",
                        f"Duplicate chord at beat {chord.beat} in measure {m_num}.",
                    )
                )
            seen_chord_offsets.add(offset)

        # Last measure check for pickup misuse
        if measure.pickup and idx > 0 and idx < len(score.measures) - 1:
            result.issues.append(
                ValidationIssue(
                    "warning",
                    m_num,
                    "pickup",
                    "Pickup (anacrusis) measure usually appears only at the start (or final complement measure).",
                )
            )

    if open_tie_pitch is not None:
        result.issues.append(
            ValidationIssue(
                "error",
                open_tie_measure,
                "tie",
                f"Unclosed tie starting at measure {open_tie_measure} ({open_tie_pitch.to_str()}).",
                "Remove tie='start' from the last tied note or close it with tie='stop'.",
            )
        )

    if open_slur:
        result.issues.append(
            ValidationIssue("warning", None, "slur", "Unclosed slur detected before end of score.")
        )

    if not has_any_melody and score.melody_mode == "melody":
        result.issues.append(
            ValidationIssue(
                "warning",
                None,
                "melody_mode",
                "Score has no pitched melody notes; consider setting melody_mode='slash_chords' or adding melody pitches.",
            )
        )

    if not has_any_chord:
        result.issues.append(
            ValidationIssue(
                "warning",
                None,
                "chords",
                "Score has no chord symbols.",
            )
        )

    if not has_any_lyric:
        result.issues.append(
            ValidationIssue(
                "warning",
                None,
                "lyrics",
                "Score has no lyrics.",
            )
        )

    return result
