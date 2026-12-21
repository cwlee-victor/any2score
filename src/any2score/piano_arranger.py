"""Voice-led piano accompaniment generator for piano-vocal score layout."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

from any2score.schema import MeasureSpec, ScoreSpec
from any2score.theory import (
    KeyInfo,
    ParsedChord,
    Pitch,
    TimeSignatureInfo,
    midi_to_pitch,
    parse_beat_offset,
    parse_chord,
    parse_duration,
    parse_key,
    parse_time_signature,
)

PianoStyle = Literal["ballad", "arpeggio", "block", "jazz", "bossa"]


@dataclass(frozen=True, slots=True)
class PianoEvent:
    """One chord, single note, or rest in a single piano hand (staff 1 = RH, staff 2 = LH)."""

    pitches: tuple[Pitch, ...]  # empty tuple => rest
    duration: Fraction


@dataclass(slots=True)
class PianoMeasure:
    rh: list[PianoEvent]
    lh: list[PianoEvent]


def _choose_rh_voicing(
    chord: ParsedChord,
    prev_midis: list[int] | None,
    prefer_flats: bool,
    style: PianoStyle = "ballad",
) -> tuple[list[int], tuple[Pitch, ...]]:
    """Build a compact 3-4 note right-hand voicing near C4..E5 with smooth voice leading."""
    if chord.is_no_chord:
        return ([], ())

    # Select core chord tones (cap at 4 notes; jazz/bossa prefer guide-tone 3-7-9/6 color)
    raw_intervals = list(chord.intervals)
    if style in {"jazz", "bossa"}:
        if len(raw_intervals) >= 4:
            # Prefer rootless/shell guide-tone color: 3rd, 5th/6th, 7th, and 9th/extension (or root if 3-note)
            third = raw_intervals[1]
            seventh = raw_intervals[3] if len(raw_intervals) > 3 else raw_intervals[-1]
            color = raw_intervals[-1] if len(raw_intervals) > 4 else (14 if 4 in raw_intervals or 3 in raw_intervals else raw_intervals[2])
            fifth = raw_intervals[2]
            kept = [third, fifth, seventh]
            if color not in kept:
                kept.append(color)
        else:
            # Triad -> add tasteful 6th or maj7/9 color? Keep chord-faithful triad + octave or 6th?
            # Stay strictly chord-faithful to the chord symbol's intervals!
            kept = raw_intervals
    elif len(raw_intervals) > 4:
        # Keep root, 3rd/sus, 7th, and top extension (omit 5th if crowded)
        kept = [raw_intervals[0], raw_intervals[1], raw_intervals[3], raw_intervals[-1]]
    else:
        kept = raw_intervals

    pcs = [(chord.root_pc + iv) % 12 for iv in kept]
    target_center = (
        sum(prev_midis) / len(prev_midis) if prev_midis else 65.0  # F4 center
    )

    # Generate candidate close-position voicings across inversions near C4 (60) .. G5 (79)
    best_midis: list[int] | None = None
    best_cost = float("inf")

    for inv in range(len(pcs)):
        rotated = pcs[inv:] + pcs[:inv]
        for base_oct in (3, 4):
            notes: list[int] = []
            cur = (base_oct + 1) * 12 + rotated[0]
            notes.append(cur)
            for pc in rotated[1:]:
                nxt = (cur // 12) * 12 + pc
                while nxt <= cur:
                    nxt += 12
                notes.append(nxt)
                cur = nxt

            # Keep RH cleanly within G3 (55) .. G5 (79)
            if notes[0] < 55 or notes[-1] > 79:
                continue

            center = sum(notes) / len(notes)
            cost = abs(center - target_center) * 1.5
            if prev_midis:
                # L1 voice-leading distance to previous voicing
                min_len = min(len(notes), len(prev_midis))
                cost += sum(abs(notes[i] - prev_midis[i]) for i in range(min_len))
            # Mild preference for center around E4 (64)
            cost += abs(center - 64.0) * 0.4

            if cost < best_cost:
                best_cost = cost
                best_midis = notes

    if best_midis is None:
        # Fallback simple root-position in octave 4
        best_midis = []
        base = 60 + chord.root_pc
        for iv in kept:
            best_midis.append(base + iv)

    pitches = tuple(midi_to_pitch(m, prefer_flats=prefer_flats) for m in best_midis)
    return (best_midis, pitches)


def _choose_lh_bass(chord: ParsedChord, prefer_flats: bool) -> tuple[Pitch, Pitch, Pitch]:
    """Choose chord-tone bass root (C2..B2), inner companion tone, and octave for LH accompaniment."""
    bass_pc = chord.bass_pc
    bass_midi = 36 + bass_pc  # C2 (36) .. B2 (47)
    if bass_midi > 48:
        bass_midi -= 12

    chord_pcs = {(chord.root_pc + iv) % 12 for iv in chord.intervals}

    # Pick an authentic chord tone between +4 and +10 semitones above bass_midi:
    # - For slash chords (bass != root), prefer the chord's actual root (e.g. G3 over B2 in G/B, C3 over E2 in C/E).
    # - For root-position chords, prefer the chord's 5th (7), b5 (6), or #5 (8).
    preferred_pcs: list[int] = []
    if bass_pc != chord.root_pc:
        preferred_pcs.append(chord.root_pc)
        for iv in (7, 4, 3):
            preferred_pcs.append((chord.root_pc + iv) % 12)
    else:
        for iv in (7, 6, 8, 4, 3):
            pc = (chord.root_pc + iv) % 12
            if pc in chord_pcs:
                preferred_pcs.append(pc)

    mid_midi: int | None = None
    for target_pc in preferred_pcs:
        if target_pc not in chord_pcs or target_pc == bass_pc:
            continue
        diff = (target_pc - bass_pc) % 12
        if 3 <= diff <= 10:
            mid_midi = bass_midi + diff
            break

    if mid_midi is None:
        mid_midi = bass_midi + 7

    root_p = midi_to_pitch(bass_midi, prefer_flats=prefer_flats)
    mid_p = midi_to_pitch(mid_midi, prefer_flats=prefer_flats)
    oct_p = midi_to_pitch(bass_midi + 12, prefer_flats=prefer_flats)
    return (root_p, mid_p, oct_p)


def _measure_chord_spans(
    measure: MeasureSpec,
    measure_length: Fraction,
    carry_chord: ParsedChord | None,
) -> tuple[list[tuple[Fraction, ParsedChord | None]], ParsedChord | None]:
    """Divide a measure into contiguous (duration, active_chord) spans."""
    events: list[tuple[Fraction, ParsedChord]] = []
    for ce in measure.chords:
        off = parse_beat_offset(ce.beat)
        if off < measure_length:
            events.append((off, parse_chord(ce.symbol)))
    events.sort(key=lambda item: item[0])

    # Deduplicate same offset (keep last)
    dedup: list[tuple[Fraction, ParsedChord]] = []
    for off, ch in events:
        if dedup and dedup[-1][0] == off:
            dedup[-1] = (off, ch)
        else:
            dedup.append((off, ch))

    spans: list[tuple[Fraction, ParsedChord | None]] = []
    cursor = Fraction(0, 1)
    active = carry_chord

    if not dedup:
        if measure_length > 0:
            spans.append((measure_length, active))
        return spans, active

    for off, ch in dedup:
        if off > cursor:
            spans.append((off - cursor, active))
        cursor = off
        active = ch

    if cursor < measure_length:
        spans.append((measure_length - cursor, active))

    return spans, active


def _choose_walking_tones(
    chord: ParsedChord,
    next_chord: ParsedChord | None,
    prefer_flats: bool,
) -> tuple[Pitch, Pitch, Pitch, Pitch]:
    """Build 4 jazz walking-bass quarter-note pitches (root -> 3rd -> 5th -> chromatic approach)."""
    root_p, fifth_p, _ = _choose_lh_bass(chord, prefer_flats=prefer_flats)
    base_m = root_p.midi

    # Beat 2: chord 3rd (or 2nd/4th for sus chords)
    third_iv = chord.intervals[1] if len(chord.intervals) > 1 else 4
    third_m = base_m + (third_iv % 12)
    if third_m > 55:
        third_m -= 12
    third_p = midi_to_pitch(third_m, prefer_flats=prefer_flats)

    # Beat 4: chromatic half-step approach into next chord's bass root (or diatonic 6th/7th)
    if next_chord is not None and not next_chord.is_no_chord:
        nxt_root, _, _ = _choose_lh_bass(next_chord, prefer_flats=prefer_flats)
        nxt_m = nxt_root.midi
        # Approach from 1 semitone below if fifth_p is below nxt_m, else 1 semitone above
        approach_m = nxt_m - 1 if fifth_p.midi <= nxt_m else nxt_m + 1
        if approach_m == fifth_p.midi:
            approach_m = nxt_m + 1 if fifth_p.midi < nxt_m else nxt_m - 1
        while approach_m < 34:
            approach_m += 12
        while approach_m > 55:
            approach_m -= 12
    else:
        # Scalar passing tone (major 6th / b7th above root)
        approach_m = base_m + (10 if 10 in chord.intervals else 9)
        if approach_m > 55:
            approach_m -= 12

    approach_p = midi_to_pitch(approach_m, prefer_flats=prefer_flats)
    return (root_p, third_p, fifth_p, approach_p)


def _render_span_events(
    span_dur: Fraction,
    chord: ParsedChord | None,
    rh_pitches: tuple[Pitch, ...],
    prefer_flats: bool,
    style: PianoStyle,
    next_chord: ParsedChord | None = None,
) -> tuple[list[PianoEvent], list[PianoEvent]]:
    """Generate RH and LH events for one chord span of length span_dur."""
    if chord is None or chord.is_no_chord or not rh_pitches:
        return ([PianoEvent((), span_dur)], [PianoEvent((), span_dur)])

    root_p, fifth_p, oct_p = _choose_lh_bass(chord, prefer_flats=prefer_flats)

    if style == "block":
        rh = [PianoEvent(rh_pitches, span_dur)]
        lh = [PianoEvent((root_p, oct_p) if root_p.midi <= 45 else (root_p,), span_dur)]
        return (rh, lh)

    if style == "jazz":
        w1, w2, w3, w4 = _choose_walking_tones(chord, next_chord, prefer_flats=prefer_flats)
        # Classic Charleston / syncopated swing RH comping
        if span_dur == Fraction(4, 1):
            rh = [
                PianoEvent(rh_pitches, Fraction(3, 2)),
                PianoEvent((), Fraction(1, 2)),
                PianoEvent(rh_pitches, Fraction(1, 2)),
                PianoEvent((), Fraction(3, 2)),
            ]
            lh = [
                PianoEvent((w1,), Fraction(1, 1)),
                PianoEvent((w2,), Fraction(1, 1)),
                PianoEvent((w3,), Fraction(1, 1)),
                PianoEvent((w4,), Fraction(1, 1)),
            ]
        elif span_dur == Fraction(3, 1):
            rh = [
                PianoEvent(rh_pitches, Fraction(3, 2)),
                PianoEvent(rh_pitches, Fraction(1, 2)),
                PianoEvent((), Fraction(1, 1)),
            ]
            lh = [
                PianoEvent((w1,), Fraction(1, 1)),
                PianoEvent((w2,), Fraction(1, 1)),
                PianoEvent((w4,), Fraction(1, 1)),
            ]
        elif span_dur == Fraction(2, 1):
            rh = [
                PianoEvent(rh_pitches, Fraction(3, 2)),
                PianoEvent((), Fraction(1, 2)),
            ]
            lh = [
                PianoEvent((w1,), Fraction(1, 1)),
                PianoEvent((w4,), Fraction(1, 1)),
            ]
        else:
            rh = [PianoEvent(rh_pitches, span_dur)]
            lh = [PianoEvent((w1,), span_dur)]
        return (rh, lh)

    if style == "bossa":
        # Authentic Bossa Nova: LH dotted-quarter + eighth root-fifth pulse, RH syncopated clave comping
        if span_dur == Fraction(4, 1):
            rh = [
                PianoEvent(rh_pitches, Fraction(1, 1)),
                PianoEvent((), Fraction(1, 2)),
                PianoEvent(rh_pitches, Fraction(1, 1)),
                PianoEvent((), Fraction(1, 2)),
                PianoEvent(rh_pitches, Fraction(1, 1)),
            ]
            lh = [
                PianoEvent((root_p,), Fraction(3, 2)),
                PianoEvent((fifth_p,), Fraction(1, 2)),
                PianoEvent((fifth_p,), Fraction(3, 2)),
                PianoEvent((root_p,), Fraction(1, 2)),
            ]
        elif span_dur == Fraction(3, 1):
            rh = [
                PianoEvent(rh_pitches, Fraction(1, 1)),
                PianoEvent((), Fraction(1, 2)),
                PianoEvent(rh_pitches, Fraction(1, 1)),
                PianoEvent((), Fraction(1, 2)),
            ]
            lh = [
                PianoEvent((root_p,), Fraction(3, 2)),
                PianoEvent((fifth_p,), Fraction(1, 2)),
                PianoEvent((fifth_p,), Fraction(1, 1)),
            ]
        elif span_dur == Fraction(2, 1):
            rh = [
                PianoEvent(rh_pitches, Fraction(1, 1)),
                PianoEvent((), Fraction(1, 2)),
                PianoEvent(rh_pitches, Fraction(1, 2)),
            ]
            lh = [
                PianoEvent((root_p,), Fraction(3, 2)),
                PianoEvent((fifth_p,), Fraction(1, 2)),
            ]
        else:
            rh = [PianoEvent(rh_pitches, span_dur)]
            lh = [PianoEvent((root_p,), span_dur)]
        return (rh, lh)

    if style == "arpeggio":
        # LH eighth-note arpeggio pattern (root - fifth - octave - fifth ...)
        lh_events: list[PianoEvent] = []
        pattern = [root_p, fifth_p, oct_p, fifth_p]
        rem = span_dur
        step_idx = 0
        eighth = Fraction(1, 2)
        while rem > 0:
            step = min(eighth, rem)
            p = pattern[step_idx % len(pattern)]
            lh_events.append(PianoEvent((p,), step))
            rem -= step
            step_idx += 1

        # RH gentle pad (sustained chord per span, split at 2-beat boundary for clarity)
        rh_events: list[PianoEvent] = []
        rem_rh = span_dur
        while rem_rh > 0:
            chunk = Fraction(2, 1) if rem_rh >= 2 else rem_rh
            rh_events.append(PianoEvent(rh_pitches, chunk))
            rem_rh -= chunk
        return (rh_events, lh_events)

    # Default "ballad" style: warm quarter-pulse RH comping + sustained root/fifth LH
    rh_events = []
    rem = span_dur
    while rem > 0:
        if rem >= 2:
            # Half note + two gentle quarter notes or two half notes
            rh_events.append(PianoEvent(rh_pitches, Fraction(1, 1)))
            rh_events.append(PianoEvent(rh_pitches, Fraction(1, 1)))
            rem -= 2
        elif rem >= 1:
            rh_events.append(PianoEvent(rh_pitches, Fraction(1, 1)))
            rem -= 1
        else:
            rh_events.append(PianoEvent(rh_pitches, rem))
            rem = Fraction(0, 1)

    lh_events = []
    if span_dur == Fraction(4, 1):
        lh_events = [
            PianoEvent((root_p, fifth_p), Fraction(2, 1)),
            PianoEvent((root_p, oct_p), Fraction(2, 1)),
        ]
    elif span_dur == Fraction(3, 1):
        lh_events = [
            PianoEvent((root_p,), Fraction(2, 1)),
            PianoEvent((fifth_p,), Fraction(1, 1)),
        ]
    elif span_dur == Fraction(2, 1):
        lh_events = [
            PianoEvent((root_p,), Fraction(3, 2)),
            PianoEvent((fifth_p,), Fraction(1, 2)),
        ]
    else:
        lh_events = [PianoEvent((root_p,), span_dur)]

    return (rh_events, lh_events)


def generate_piano_accompaniment(
    score: ScoreSpec,
    style: PianoStyle = "ballad",
) -> list[PianoMeasure]:
    """Generate a full measure-aligned piano accompaniment part for a ScoreSpec."""
    current_key: KeyInfo = parse_key(score.key)
    current_ts: TimeSignatureInfo = parse_time_signature(score.time_signature)
    carry_chord: ParsedChord | None = None
    prev_rh_midis: list[int] | None = None
    measures_out: list[PianoMeasure] = []

    # Pre-compute measure chord spans so jazz walking bass can look ahead to the next chord
    measure_plans: list[tuple[KeyInfo, Fraction, list[tuple[Fraction, ParsedChord | None]], bool]] = []
    for measure in score.measures:
        if measure.key:
            current_key = parse_key(measure.key)
        if measure.time_signature:
            current_ts = parse_time_signature(measure.time_signature)

        if measure.pickup:
            m_len = sum((parse_duration(n.duration) for n in measure.notes), Fraction(0, 1))
            if m_len <= 0:
                m_len = current_ts.quarter_capacity
            if not measure.chords:
                measure_plans.append((current_key, m_len, [], True))
                continue
        else:
            m_len = current_ts.quarter_capacity

        spans, carry_chord = _measure_chord_spans(measure, m_len, carry_chord)
        measure_plans.append((current_key, m_len, spans, False))

    # Flatten chord sequence for lookahead
    flat_chords: list[ParsedChord | None] = []
    for _, _, spans, is_silent_pickup in measure_plans:
        if not is_silent_pickup:
            for _, ch in spans:
                flat_chords.append(ch)

    span_global_idx = 0
    for key_for_bar, m_len, spans, is_silent_pickup in measure_plans:
        if is_silent_pickup:
            measures_out.append(
                PianoMeasure(
                    rh=[PianoEvent((), m_len)],
                    lh=[PianoEvent((), m_len)],
                )
            )
            continue

        rh_all: list[PianoEvent] = []
        lh_all: list[PianoEvent] = []

        for span_dur, chord in spans:
            next_ch = flat_chords[span_global_idx + 1] if (span_global_idx + 1) < len(flat_chords) else None
            span_global_idx += 1
            if chord is None or chord.is_no_chord:
                rh_ev, lh_ev = _render_span_events(
                    span_dur, None, (), key_for_bar.prefer_flats, style, next_chord=next_ch
                )
            else:
                prev_rh_midis, rh_pitches = _choose_rh_voicing(
                    chord, prev_rh_midis, prefer_flats=key_for_bar.prefer_flats, style=style
                )
                rh_ev, lh_ev = _render_span_events(
                    span_dur, chord, rh_pitches, key_for_bar.prefer_flats, style, next_chord=next_ch
                )
            rh_all.extend(rh_ev)
            lh_all.extend(lh_ev)

        measures_out.append(PianoMeasure(rh=rh_all, lh=lh_all))

    return measures_out
