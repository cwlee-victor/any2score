"""Deterministic LeadSheet IR -> MusicXML 4.0 compiler."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Literal

from any2score.piano_arranger import PianoEvent, PianoStyle, generate_piano_accompaniment
from any2score.schema import MeasureSpec, NoteEvent, ScoreSpec
from any2score.theory import (
    ParsedChord,
    Pitch,
    parse_beat_offset,
    parse_chord,
    parse_duration,
    parse_key,
    parse_pitch,
    parse_time_signature,
)
from any2score.validator import validate_score

ScoreLayout = Literal["lead-sheet", "piano-vocal"]

# Ordered atomic notation values (quarter-note units -> (MusicXML type, dot_count, is_triplet))
_ATOMIC_DURATIONS: list[tuple[Fraction, str, int, bool]] = [
    (Fraction(4, 1), "whole", 0, False),
    (Fraction(3, 1), "half", 1, False),
    (Fraction(2, 1), "half", 0, False),
    (Fraction(7, 4), "quarter", 2, False),
    (Fraction(3, 2), "quarter", 1, False),
    (Fraction(4, 3), "half", 0, True),
    (Fraction(1, 1), "quarter", 0, False),
    (Fraction(3, 4), "eighth", 1, False),
    (Fraction(2, 3), "quarter", 0, True),
    (Fraction(1, 2), "eighth", 0, False),
    (Fraction(3, 8), "16th", 1, False),
    (Fraction(1, 3), "eighth", 0, True),
    (Fraction(1, 4), "16th", 0, False),
    (Fraction(1, 6), "16th", 0, True),
    (Fraction(1, 8), "32nd", 0, False),
    (Fraction(1, 12), "32nd", 0, True),
]

_EXACT_DURATION_MAP: dict[Fraction, tuple[str, int, bool]] = {
    dur: (ntype, dots, is_trip) for dur, ntype, dots, is_trip in _ATOMIC_DURATIONS
}


@dataclass(frozen=True, slots=True)
class NotationChunk:
    duration: Fraction
    note_type: str
    dots: int
    is_triplet: bool


def decompose_duration(duration: Fraction) -> list[NotationChunk]:
    """Decompose any positive rational duration into tied standard MusicXML note shapes."""
    if duration in _EXACT_DURATION_MAP:
        ntype, dots, is_trip = _EXACT_DURATION_MAP[duration]
        return [NotationChunk(duration, ntype, dots, is_trip)]

    chunks: list[NotationChunk] = []
    remaining = duration
    guard = 0
    while remaining > 0 and guard < 16:
        guard += 1
        matched = False
        for atom_dur, ntype, dots, is_trip in _ATOMIC_DURATIONS:
            # Prefer non-triplet atoms unless remaining itself has factor 3 in denominator
            if is_trip and (remaining.denominator % 3 != 0):
                continue
            if atom_dur <= remaining:
                chunks.append(NotationChunk(atom_dur, ntype, dots, is_trip))
                remaining -= atom_dur
                matched = True
                break
        if not matched:
            # Ultimate fallback: allow triplet atoms or tiny remainder
            for atom_dur, ntype, dots, is_trip in _ATOMIC_DURATIONS:
                if atom_dur <= remaining:
                    chunks.append(NotationChunk(atom_dur, ntype, dots, is_trip))
                    remaining -= atom_dur
                    matched = True
                    break
            if not matched:
                chunks.append(NotationChunk(remaining, "32nd", 0, False))
                break
    return chunks


def _compute_divisions(score: ScoreSpec) -> int:
    """Compute MusicXML <divisions> as LCM of all beat denominators (minimum 24)."""
    lcm = 24
    for measure in score.measures:
        for note in measure.notes:
            d = parse_duration(note.duration)
            lcm = math.lcm(lcm, d.denominator)
        for chord in measure.chords:
            off = parse_beat_offset(chord.beat)
            lcm = math.lcm(lcm, off.denominator)
    return lcm


def _add_harmony_element(
    parent: ET.Element,
    chord: ParsedChord,
    offset_divs: int = 0,
) -> None:
    """Append a MusicXML <harmony> (or N.C. direction) element."""
    if chord.is_no_chord:
        direction = ET.SubElement(parent, "direction", placement="above")
        dt = ET.SubElement(direction, "direction-type")
        words = ET.SubElement(dt, "words", {"font-weight": "bold", "font-size": "11"})
        words.text = "N.C."
        if offset_divs > 0:
            off_el = ET.SubElement(direction, "offset")
            off_el.text = str(offset_divs)
        return

    harmony = ET.SubElement(parent, "harmony", placement="above")
    root = ET.SubElement(harmony, "root")
    r_step = ET.SubElement(root, "root-step")
    r_step.text = chord.root_step
    if chord.root_alter != 0:
        r_alter = ET.SubElement(root, "root-alter")
        r_alter.text = str(chord.root_alter)

    kind = ET.SubElement(harmony, "kind", text=chord.kind_text)
    kind.text = chord.musicxml_kind

    if chord.bass_step is not None:
        bass = ET.SubElement(harmony, "bass")
        b_step = ET.SubElement(bass, "bass-step")
        b_step.text = chord.bass_step
        if chord.bass_alter != 0:
            b_alter = ET.SubElement(bass, "bass-alter")
            b_alter.text = str(chord.bass_alter)

    # Emit <degree print-object="no"> so chord playback knows extensions without duplicating kind[@text]
    for deg in chord.degrees:
        deg_el = ET.SubElement(harmony, "degree", {"print-object": "no"})
        dv = ET.SubElement(deg_el, "degree-value")
        dv.text = str(deg.value)
        da = ET.SubElement(deg_el, "degree-alter")
        da.text = str(deg.alter)
        dt_el = ET.SubElement(deg_el, "degree-type")
        dt_el.text = deg.degree_type

    if offset_divs > 0:
        off_el = ET.SubElement(harmony, "offset")
        off_el.text = str(offset_divs)


def _add_tempo_direction(parent: ET.Element, bpm: int) -> None:
    direction = ET.SubElement(parent, "direction", placement="above")
    dt = ET.SubElement(direction, "direction-type")
    metro = ET.SubElement(dt, "metronome")
    bu = ET.SubElement(metro, "beat-unit")
    bu.text = "quarter"
    pm = ET.SubElement(metro, "per-minute")
    pm.text = str(bpm)
    ET.SubElement(direction, "sound", tempo=str(bpm))


def _add_rehearsal_mark(parent: ET.Element, label: str) -> None:
    direction = ET.SubElement(parent, "direction", placement="above")
    dt = ET.SubElement(direction, "direction-type")
    reh = ET.SubElement(dt, "rehearsal", enclosure="rectangle")
    reh.text = label


def _add_words_direction(parent: ET.Element, text: str, placement: str = "above") -> None:
    direction = ET.SubElement(parent, "direction", placement=placement)
    dt = ET.SubElement(direction, "direction-type")
    w = ET.SubElement(dt, "words", {"font-style": "italic", "font-size": "10"})
    w.text = text


def _add_dynamic_direction(parent: ET.Element, dynamic: str) -> None:
    valid_dynamics = {
        "ppp", "pp", "p", "mp", "mf", "f", "ff", "fff", "sfz", "fp", "rfz",
    }
    d = dynamic.strip().lower()
    if d not in valid_dynamics:
        return
    direction = ET.SubElement(parent, "direction", placement="below")
    dt = ET.SubElement(direction, "direction-type")
    dyn = ET.SubElement(dt, "dynamics")
    ET.SubElement(dyn, d)


def _emit_lyrics(
    note_el: ET.Element,
    note: NoteEvent,
    in_word_state: dict[int, bool],
) -> None:
    """Attach MusicXML <lyric> elements for 1 or more verses with hyphen/syllabic handling."""
    verse_texts: list[str]
    if note.lyrics:
        verse_texts = note.lyrics
    elif note.lyric is not None:
        verse_texts = [note.lyric]
    else:
        return

    for idx, raw_text in enumerate(verse_texts, start=1):
        text = raw_text.strip()
        if not text:
            continue
        if text == "_":
            # Melisma continuation note: leave lyric empty so previous syllable sustains cleanly
            continue

        starts_hyphen = text.startswith("-")
        ends_hyphen = text.endswith("-")
        clean_text = text.strip("-")
        if not clean_text:
            continue

        currently_in_word = in_word_state.get(idx, False)
        if note.syllabic and idx == 1:
            syllabic = note.syllabic
            in_word_state[idx] = syllabic in {"begin", "middle"}
        else:
            if (starts_hyphen or currently_in_word) and ends_hyphen:
                syllabic = "middle"
                in_word_state[idx] = True
            elif ends_hyphen:
                syllabic = "begin"
                in_word_state[idx] = True
            elif starts_hyphen or currently_in_word:
                syllabic = "end"
                in_word_state[idx] = False
            else:
                syllabic = "single"
                in_word_state[idx] = False

        lyr_el = ET.SubElement(note_el, "lyric", number=str(idx))
        syl_el = ET.SubElement(lyr_el, "syllabic")
        syl_el.text = syllabic
        txt_el = ET.SubElement(lyr_el, "text")
        txt_el.text = clean_text


def _emit_pitch(note_el: ET.Element, pitch: Pitch) -> None:
    p_el = ET.SubElement(note_el, "pitch")
    step_el = ET.SubElement(p_el, "step")
    step_el.text = pitch.step
    if pitch.alter != 0:
        alt_el = ET.SubElement(p_el, "alter")
        alt_el.text = str(pitch.alter)
    oct_el = ET.SubElement(p_el, "octave")
    oct_el.text = str(pitch.octave)


def _emit_barline_left(measure_el: ET.Element, measure: MeasureSpec) -> None:
    if not measure.repeat_start and measure.ending is None:
        return
    bl = ET.SubElement(measure_el, "barline", location="left")
    if measure.repeat_start:
        bs = ET.SubElement(bl, "bar-style")
        bs.text = "heavy-light"
        ET.SubElement(bl, "repeat", direction="forward")
    if measure.ending is not None:
        ET.SubElement(bl, "ending", number=str(measure.ending), type="start")


def _emit_barline_right(
    measure_el: ET.Element,
    measure: MeasureSpec,
    is_last: bool,
    close_ending_num: int | None = None,
) -> None:
    need_final = measure.barline == "final" or (is_last and not measure.repeat_end and measure.barline == "normal")
    need_double = measure.barline == "double"
    if not (measure.repeat_end or close_ending_num is not None or need_final or need_double):
        return

    bl = ET.SubElement(measure_el, "barline", location="right")
    if measure.repeat_end:
        bs = ET.SubElement(bl, "bar-style")
        bs.text = "light-heavy"
        if close_ending_num is not None:
            ET.SubElement(bl, "ending", number=str(close_ending_num), type="stop")
        ET.SubElement(bl, "repeat", direction="backward")
    else:
        if need_final:
            bs = ET.SubElement(bl, "bar-style")
            bs.text = "light-heavy"
        elif need_double:
            bs = ET.SubElement(bl, "bar-style")
            bs.text = "light-light"
        if close_ending_num is not None:
            end_type = "discontinue" if is_last else "stop"
            ET.SubElement(bl, "ending", number=str(close_ending_num), type=end_type)


def _emit_piano_hand_events(
    measure_el: ET.Element,
    events: list[PianoEvent],
    divisions: int,
    staff: int,
    voice: int,
) -> None:
    """Emit all PianoEvents for one hand (RH staff=1 or LH staff=2) inside a MusicXML measure."""
    for ev in events:
        chunks = decompose_duration(ev.duration)
        for c_idx, chunk in enumerate(chunks):
            dur_divs = int(chunk.duration * divisions)
            tie_start = c_idx < len(chunks) - 1 and bool(ev.pitches)
            tie_stop = c_idx > 0 and bool(ev.pitches)

            if not ev.pitches:
                note_el = ET.SubElement(measure_el, "note")
                ET.SubElement(note_el, "rest")
                d_el = ET.SubElement(note_el, "duration")
                d_el.text = str(dur_divs)
                v_el = ET.SubElement(note_el, "voice")
                v_el.text = str(voice)
                t_el = ET.SubElement(note_el, "type")
                t_el.text = chunk.note_type
                for _ in range(chunk.dots):
                    ET.SubElement(note_el, "dot")
                if chunk.is_triplet:
                    tm = ET.SubElement(note_el, "time-modification")
                    ET.SubElement(tm, "actual-notes").text = "3"
                    ET.SubElement(tm, "normal-notes").text = "2"
                st_el = ET.SubElement(note_el, "staff")
                st_el.text = str(staff)
                continue

            for p_idx, pitch in enumerate(ev.pitches):
                note_el = ET.SubElement(measure_el, "note")
                if p_idx > 0:
                    ET.SubElement(note_el, "chord")
                _emit_pitch(note_el, pitch)
                d_el = ET.SubElement(note_el, "duration")
                d_el.text = str(dur_divs)
                if tie_stop:
                    ET.SubElement(note_el, "tie", type="stop")
                if tie_start:
                    ET.SubElement(note_el, "tie", type="start")
                v_el = ET.SubElement(note_el, "voice")
                v_el.text = str(voice)
                t_el = ET.SubElement(note_el, "type")
                t_el.text = chunk.note_type
                for _ in range(chunk.dots):
                    ET.SubElement(note_el, "dot")
                if chunk.is_triplet:
                    tm = ET.SubElement(note_el, "time-modification")
                    ET.SubElement(tm, "actual-notes").text = "3"
                    ET.SubElement(tm, "normal-notes").text = "2"
                st_el = ET.SubElement(note_el, "staff")
                st_el.text = str(staff)
                if tie_stop or tie_start:
                    notations = ET.SubElement(note_el, "notations")
                    if tie_stop:
                        ET.SubElement(notations, "tied", type="stop")
                    if tie_start:
                        ET.SubElement(notations, "tied", type="start")


def compile_to_musicxml(
    score: ScoreSpec,
    layout: ScoreLayout = "lead-sheet",
    piano_style: PianoStyle = "ballad",
    strict: bool = True,
) -> str:
    """Compile a ScoreSpec LeadSheet IR into formatted MusicXML 4.0 XML text."""
    if strict:
        validation = validate_score(score)
        if not validation.is_valid:
            raise ValueError(
                "Score validation failed before MusicXML compilation:\n"
                + validation.format_report()
            )

    divisions = _compute_divisions(score)
    root = ET.Element("score-partwise", version="4.0")

    # Work title
    work = ET.SubElement(root, "work")
    wt = ET.SubElement(work, "work-title")
    wt.text = score.title

    # Identification / credits
    ident = ET.SubElement(root, "identification")
    if score.composer:
        c_el = ET.SubElement(ident, "creator", type="composer")
        c_el.text = score.composer
    if score.lyricist:
        l_el = ET.SubElement(ident, "creator", type="lyricist")
        l_el.text = score.lyricist
    if score.arranger:
        a_el = ET.SubElement(ident, "creator", type="arranger")
        a_el.text = score.arranger
    encoding = ET.SubElement(ident, "encoding")
    sw = ET.SubElement(encoding, "software")
    sw.text = "any2score 0.1.0"

    # Page & typography defaults (A4 + CJK-friendly lyric font stack)
    defaults = ET.SubElement(root, "defaults")
    scaling = ET.SubElement(defaults, "scaling")
    ET.SubElement(scaling, "millimeters").text = "7.0"
    ET.SubElement(scaling, "tenths").text = "40"
    page_layout = ET.SubElement(defaults, "page-layout")
    ET.SubElement(page_layout, "page-height").text = "1697"
    ET.SubElement(page_layout, "page-width").text = "1200"
    margins = ET.SubElement(page_layout, "page-margins", type="both")
    ET.SubElement(margins, "left-margin").text = "75"
    ET.SubElement(margins, "right-margin").text = "75"
    ET.SubElement(margins, "top-margin").text = "75"
    ET.SubElement(margins, "bottom-margin").text = "75"
    ET.SubElement(
        defaults,
        "lyric-font",
        {"font-family": "PingFang TC, Noto Sans CJK TC, Edwin, sans-serif", "font-size": "11"},
    )
    ET.SubElement(
        defaults,
        "word-font",
        {"font-family": "PingFang TC, Noto Sans CJK TC, Edwin, sans-serif", "font-size": "10"},
    )

    # Visual title/subtitle/composer credits on page 1
    credit_title = ET.SubElement(root, "credit", page="1")
    ET.SubElement(credit_title, "credit-type").text = "title"
    cw = ET.SubElement(
        credit_title,
        "credit-words",
        {
            "default-x": "600",
            "default-y": "1615",
            "justify": "center",
            "valign": "top",
            "font-size": "22",
            "font-weight": "bold",
        },
    )
    cw.text = score.title

    if score.subtitle:
        credit_sub = ET.SubElement(root, "credit", page="1")
        ET.SubElement(credit_sub, "credit-type").text = "subtitle"
        csw = ET.SubElement(
            credit_sub,
            "credit-words",
            {
                "default-x": "600",
                "default-y": "1565",
                "justify": "center",
                "valign": "top",
                "font-size": "13",
            },
        )
        csw.text = score.subtitle

    if score.composer:
        credit_comp = ET.SubElement(root, "credit", page="1")
        ET.SubElement(credit_comp, "credit-type").text = "composer"
        ccw = ET.SubElement(
            credit_comp,
            "credit-words",
            {
                "default-x": "1125",
                "default-y": "1525",
                "justify": "right",
                "valign": "top",
                "font-size": "11",
            },
        )
        ccw.text = score.composer

    if score.lyricist:
        credit_lyr = ET.SubElement(root, "credit", page="1")
        ET.SubElement(credit_lyr, "credit-type").text = "lyricist"
        clw = ET.SubElement(
            credit_lyr,
            "credit-words",
            {
                "default-x": "75",
                "default-y": "1525",
                "justify": "left",
                "valign": "top",
                "font-size": "11",
            },
        )
        clw.text = score.lyricist

    # Part list
    part_list = ET.SubElement(root, "part-list")
    sp1 = ET.SubElement(part_list, "score-part", id="P1")
    ET.SubElement(sp1, "part-name").text = "Voice" if layout == "piano-vocal" else "Melody"
    ET.SubElement(sp1, "part-abbreviation").text = "Vo." if layout == "piano-vocal" else "Mel."
    si1 = ET.SubElement(sp1, "score-instrument", id="P1-I1")
    ET.SubElement(si1, "instrument-name").text = "Voice"
    mi1 = ET.SubElement(sp1, "midi-instrument", id="P1-I1")
    ET.SubElement(mi1, "midi-channel").text = "1"
    ET.SubElement(mi1, "midi-program").text = "53"  # Choir Aahs / Voice Oohs (54) or Flute (74)

    if layout == "piano-vocal":
        sp2 = ET.SubElement(part_list, "score-part", id="P2")
        ET.SubElement(sp2, "part-name").text = "Piano"
        ET.SubElement(sp2, "part-abbreviation").text = "Pno."
        si2 = ET.SubElement(sp2, "score-instrument", id="P2-I1")
        ET.SubElement(si2, "instrument-name").text = "Piano"
        mi2 = ET.SubElement(sp2, "midi-instrument", id="P2-I1")
        ET.SubElement(mi2, "midi-channel").text = "2"
        ET.SubElement(mi2, "midi-program").text = "1"  # Acoustic Grand Piano

    # Precompute where multi-measure volta endings close
    ending_close_at: dict[int, int] = {}
    for m_i, m_spec in enumerate(score.measures):
        if m_spec.ending is not None:
            span = m_spec.ending_span or 1
            close_idx = min(len(score.measures) - 1, m_i + span - 1)
            ending_close_at[close_idx] = m_spec.ending

    # Build Part 1 (Melody + Chord Symbols + Lyrics)
    part1 = ET.SubElement(root, "part", id="P1")
    current_key = parse_key(score.key)
    current_ts = parse_time_signature(score.time_signature)
    in_word_state: dict[int, bool] = {}
    next_number = 0 if (score.measures and score.measures[0].pickup) else 1
    bars_since_break = 0

    for idx, measure in enumerate(score.measures):
        m_num = measure.number if measure.number is not None else next_number
        next_number = m_num + 1
        is_first = idx == 0
        is_last = idx == len(score.measures) - 1

        m_attrs: dict[str, str] = {"number": str(m_num)}
        if measure.pickup:
            m_attrs["implicit"] = "yes"
        measure_el = ET.SubElement(part1, "measure", m_attrs)

        # Start major sections cleanly at the left of a new system for easier musician reading/page turns
        if idx > 0 and measure.section and bars_since_break >= 3:
            ET.SubElement(measure_el, "print", {"new-system": "yes"})
            bars_since_break = 0
        bars_since_break += 1

        _emit_barline_left(measure_el, measure)

        # Attributes (first measure or on key/time change)
        need_attrs = is_first or measure.key is not None or measure.time_signature is not None
        if need_attrs:
            attrs_el = ET.SubElement(measure_el, "attributes")
            if is_first:
                ET.SubElement(attrs_el, "divisions").text = str(divisions)
            if is_first or measure.key is not None:
                if measure.key:
                    current_key = parse_key(measure.key)
                key_el = ET.SubElement(attrs_el, "key")
                ET.SubElement(key_el, "fifths").text = str(current_key.fifths)
                ET.SubElement(key_el, "mode").text = current_key.mode
            if is_first or measure.time_signature is not None:
                if measure.time_signature:
                    current_ts = parse_time_signature(measure.time_signature)
                time_el = ET.SubElement(attrs_el, "time")
                ET.SubElement(time_el, "beats").text = str(current_ts.beats)
                ET.SubElement(time_el, "beat-type").text = str(current_ts.beat_type)
            if is_first:
                clef_el = ET.SubElement(attrs_el, "clef")
                ET.SubElement(clef_el, "sign").text = "G"
                ET.SubElement(clef_el, "line").text = "2"

        if is_first:
            _add_tempo_direction(measure_el, score.tempo)
            if score.capo:
                _add_words_direction(measure_el, f"Capo {score.capo}")
        elif measure.tempo is not None:
            _add_tempo_direction(measure_el, measure.tempo)

        if measure.section:
            _add_rehearsal_mark(measure_el, measure.section)

        if measure.segno:
            seg_dir = ET.SubElement(measure_el, "direction", placement="above")
            seg_dt = ET.SubElement(seg_dir, "direction-type")
            ET.SubElement(seg_dt, "segno")

        if measure.rit:
            _add_words_direction(measure_el, "rit.", placement="below")

        if measure.cue:
            _add_words_direction(measure_el, measure.cue, placement="below")

        # Prepare sorted chord queue for this measure
        chord_queue: list[tuple[Fraction, ParsedChord]] = sorted(
            [(parse_beat_offset(ce.beat), parse_chord(ce.symbol)) for ce in measure.chords],
            key=lambda item: item[0],
        )
        chord_idx = 0

        # Track consecutive triplet notes to draw clean 3-note tuplet brackets
        triplet_counter = 0
        cursor = Fraction(0, 1)

        for note in measure.notes:
            note_dur = parse_duration(note.duration)
            note_start = cursor
            note_end = cursor + note_dur

            # Emit chords at note_start OR inside (note_start, note_end) using <offset>
            while chord_idx < len(chord_queue) and chord_queue[chord_idx][0] < note_end:
                c_off, parsed_chord = chord_queue[chord_idx]
                rel_divs = int((c_off - note_start) * divisions)
                _add_harmony_element(measure_el, parsed_chord, offset_divs=max(0, rel_divs))
                chord_idx += 1

            if note.dynamic:
                _add_dynamic_direction(measure_el, note.dynamic)

            chunks = decompose_duration(note_dur)
            for c_idx, chunk in enumerate(chunks):
                dur_divs = int(chunk.duration * divisions)
                note_el = ET.SubElement(measure_el, "note")

                is_first_chunk = c_idx == 0
                is_last_chunk = c_idx == len(chunks) - 1

                # Combine outer ties with internal decomposition ties
                has_tie_stop = (is_first_chunk and note.tie in {"stop", "continue"}) or (not is_first_chunk)
                has_tie_start = (is_last_chunk and note.tie in {"start", "continue"}) or (not is_last_chunk)

                if note.is_rest:
                    ET.SubElement(note_el, "rest")
                    has_tie_stop = False
                    has_tie_start = False
                elif note.is_slash:
                    # Rhythmic slash notehead on middle line B4
                    _emit_pitch(note_el, Pitch("B", 0, 4))
                    has_tie_stop = False
                    has_tie_start = False
                else:
                    pitch = parse_pitch(note.pitch or "")
                    _emit_pitch(note_el, pitch)

                ET.SubElement(note_el, "duration").text = str(dur_divs)
                if has_tie_stop:
                    ET.SubElement(note_el, "tie", type="stop")
                if has_tie_start:
                    ET.SubElement(note_el, "tie", type="start")
                ET.SubElement(note_el, "voice").text = "1"
                ET.SubElement(note_el, "type").text = chunk.note_type
                for _ in range(chunk.dots):
                    ET.SubElement(note_el, "dot")

                tuplet_action: str | None = None
                if chunk.is_triplet:
                    tm = ET.SubElement(note_el, "time-modification")
                    ET.SubElement(tm, "actual-notes").text = "3"
                    ET.SubElement(tm, "normal-notes").text = "2"
                    if triplet_counter == 0:
                        tuplet_action = "start"
                    triplet_counter += 1
                    if triplet_counter == 3:
                        tuplet_action = "stop"
                        triplet_counter = 0
                else:
                    triplet_counter = 0

                if note.is_slash:
                    ET.SubElement(note_el, "stem").text = "down"
                    ET.SubElement(note_el, "notehead").text = "slash"

                # Notations (ties, slurs, tuplets)
                need_slur = (is_first_chunk and note.slur == "start") or (
                    is_last_chunk and note.slur == "stop"
                )
                if has_tie_stop or has_tie_start or need_slur or tuplet_action:
                    notations = ET.SubElement(note_el, "notations")
                    if has_tie_stop:
                        ET.SubElement(notations, "tied", type="stop")
                    if has_tie_start:
                        ET.SubElement(notations, "tied", type="start")
                    if is_first_chunk and note.slur == "start":
                        ET.SubElement(notations, "slur", type="start", number="1")
                    if is_last_chunk and note.slur == "stop":
                        ET.SubElement(notations, "slur", type="stop", number="1")
                    if tuplet_action:
                        ET.SubElement(notations, "tuplet", type=tuplet_action, bracket="yes")

                if is_first_chunk and not note.is_rest:
                    _emit_lyrics(note_el, note, in_word_state)

            cursor = note_end

        # Any trailing chords (defensive)
        while chord_idx < len(chord_queue):
            _, parsed_chord = chord_queue[chord_idx]
            _add_harmony_element(measure_el, parsed_chord)
            chord_idx += 1

        if measure.ds_text:
            _add_words_direction(measure_el, measure.ds_text, placement="above")

        _emit_barline_right(
            measure_el,
            measure,
            is_last=is_last,
            close_ending_num=ending_close_at.get(idx),
        )

    # Optional Part 2 (Piano Grand Staff accompaniment)
    if layout == "piano-vocal":
        piano_measures = generate_piano_accompaniment(score, style=piano_style)
        part2 = ET.SubElement(root, "part", id="P2")
        p_key = parse_key(score.key)
        p_ts = parse_time_signature(score.time_signature)
        p_next_num = 0 if (score.measures and score.measures[0].pickup) else 1

        for idx, (measure, p_meas) in enumerate(zip(score.measures, piano_measures, strict=True)):
            m_num = measure.number if measure.number is not None else p_next_num
            p_next_num = m_num + 1
            is_first = idx == 0
            is_last = idx == len(score.measures) - 1

            m_attrs = {"number": str(m_num)}
            if measure.pickup:
                m_attrs["implicit"] = "yes"
            m_el = ET.SubElement(part2, "measure", m_attrs)

            _emit_barline_left(m_el, measure)

            need_attrs = is_first or measure.key is not None or measure.time_signature is not None
            if need_attrs:
                attrs_el = ET.SubElement(m_el, "attributes")
                if is_first:
                    ET.SubElement(attrs_el, "divisions").text = str(divisions)
                if is_first or measure.key is not None:
                    if measure.key:
                        p_key = parse_key(measure.key)
                    key_el = ET.SubElement(attrs_el, "key")
                    ET.SubElement(key_el, "fifths").text = str(p_key.fifths)
                    ET.SubElement(key_el, "mode").text = p_key.mode
                if is_first or measure.time_signature is not None:
                    if measure.time_signature:
                        p_ts = parse_time_signature(measure.time_signature)
                    time_el = ET.SubElement(attrs_el, "time")
                    ET.SubElement(time_el, "beats").text = str(p_ts.beats)
                    ET.SubElement(time_el, "beat-type").text = str(p_ts.beat_type)
                if is_first:
                    ET.SubElement(attrs_el, "staves").text = "2"
                    c1 = ET.SubElement(attrs_el, "clef", number="1")
                    ET.SubElement(c1, "sign").text = "G"
                    ET.SubElement(c1, "line").text = "2"
                    c2 = ET.SubElement(attrs_el, "clef", number="2")
                    ET.SubElement(c2, "sign").text = "F"
                    ET.SubElement(c2, "line").text = "4"

            # Emit RH (staff 1, voice 1)
            _emit_piano_hand_events(m_el, p_meas.rh, divisions=divisions, staff=1, voice=1)

            # Backup full measure duration to start LH (staff 2, voice 2)
            m_dur_frac = sum((e.duration for e in p_meas.rh), Fraction(0, 1))
            backup = ET.SubElement(m_el, "backup")
            ET.SubElement(backup, "duration").text = str(int(m_dur_frac * divisions))

            _emit_piano_hand_events(m_el, p_meas.lh, divisions=divisions, staff=2, voice=2)
            _emit_barline_right(
                m_el,
                measure,
                is_last=is_last,
                close_ending_num=ending_close_at.get(idx),
            )

    ET.indent(root, space="  ")
    xml_body = ET.tostring(root, encoding="unicode")
    header = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE score-partwise PUBLIC '
        '"-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
        '"http://www.musicxml.org/dtds/partwise.dtd">\n'
    )
    return header + xml_body + "\n"


def write_musicxml(
    score: ScoreSpec,
    output_path: Path,
    layout: ScoreLayout = "lead-sheet",
    piano_style: PianoStyle = "ballad",
    strict: bool = True,
) -> Path:
    """Compile a ScoreSpec and save it as a UTF-8 .musicxml file."""
    xml_text = compile_to_musicxml(
        score=score,
        layout=layout,
        piano_style=piano_style,
        strict=strict,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(xml_text, encoding="utf-8")
    return output_path
