"""Zero-LLM direct importers for MusicXML (.musicxml/.xml/.mxl) and Standard MIDI (.mid/.midi) files."""

from __future__ import annotations

import math
import struct
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Literal

from any2score.schema import ChordEvent, MeasureSpec, NoteEvent, ScoreSpec
from any2score.sources.jianpu import auto_fix_beats
from any2score.sources.models import SourceItem
from any2score.theory import (
    Pitch,
    midi_to_pitch,
    parse_chord,
    parse_key,
    parse_time_signature,
)

MUSICXML_EXTS = {".musicxml", ".xml", ".mxl"}
MIDI_EXTS = {".mid", ".midi"}
DIRECT_SCORE_EXTS = MUSICXML_EXTS | MIDI_EXTS

_FIFTHS_TO_MAJOR = {
    -7: "Cb", -6: "Gb", -5: "Db", -4: "Ab", -3: "Eb", -2: "Bb", -1: "F",
    0: "C", 1: "G", 2: "D", 3: "A", 4: "E", 5: "B", 6: "F#", 7: "C#",
}
_FIFTHS_TO_MINOR = {
    -7: "Abm", -6: "Ebm", -5: "Bbm", -4: "Fm", -3: "Cm", -2: "Gm", -1: "Dm",
    0: "Am", 1: "Em", 2: "Bm", 3: "F#m", 4: "C#m", 5: "G#m", 6: "D#m", 7: "A#m",
}

_KIND_TO_SUFFIX = {
    "major": "",
    "minor": "m",
    "dominant": "7",
    "major-seventh": "maj7",
    "minor-seventh": "m7",
    "diminished": "dim",
    "diminished-seventh": "dim7",
    "half-diminished": "m7b5",
    "augmented": "aug",
    "augmented-seventh": "aug7",
    "major-sixth": "6",
    "minor-sixth": "m6",
    "suspended-fourth": "sus4",
    "suspended-second": "sus2",
    "dominant-ninth": "9",
    "major-ninth": "maj9",
    "minor-ninth": "m9",
    "dominant-11th": "11",
    "dominant-13th": "13",
    "power": "5",
    "none": "N.C.",
}


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _find(el: ET.Element, name: str) -> ET.Element | None:
    for child in el:
        if _strip_ns(child.tag) == name:
            return child
    return None


def _findall(el: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in el if _strip_ns(child.tag) == name]


def _text(el: ET.Element | None, default: str = "") -> str:
    if el is None or el.text is None:
        return default
    return el.text.strip()


def _format_frac(f: Fraction) -> int | float | str:
    if f.denominator == 1:
        return int(f.numerator)
    if f.denominator in {2, 4, 8, 16}:
        return float(f)
    return f"{f.numerator}/{f.denominator}"


def _fifths_to_key(fifths: int, mode: str) -> str:
    f = max(-7, min(7, fifths))
    if mode.lower() == "minor":
        return _FIFTHS_TO_MINOR[f]
    return _FIFTHS_TO_MAJOR[f]


def _alter_str(alter: int) -> str:
    if alter == 1:
        return "#"
    if alter == -1:
        return "b"
    if alter == 2:
        return "##"
    if alter == -2:
        return "bb"
    return ""


def _parse_harmony_el(harm_el: ET.Element) -> str | None:
    root_el = _find(harm_el, "root")
    kind_el = _find(harm_el, "kind")
    kind_text = _text(kind_el, "major").lower()
    if kind_text == "none" or root_el is None:
        return "N.C." if kind_text == "none" else None

    step = _text(_find(root_el, "root-step")).upper()
    if not step:
        return None
    alter = round(float(_text(_find(root_el, "root-alter"), "0") or 0))
    suffix = _KIND_TO_SUFFIX.get(kind_text, "")
    # Honor explicit kind/@text when it carries richer jazz/pop extensions (e.g., add9, 7sus4)
    kind_attr_text = (kind_el.attrib.get("text") or "").strip() if kind_el is not None else ""
    if kind_attr_text and len(kind_attr_text) <= 10:
        cand = f"{step}{_alter_str(alter)}{kind_attr_text}"
    else:
        cand = f"{step}{_alter_str(alter)}{suffix}"

    # Check degree alterations like add9
    for deg_el in _findall(harm_el, "degree"):
        d_type = _text(_find(deg_el, "degree-type")).lower()
        d_val = _text(_find(deg_el, "degree-value"))
        if d_type == "add" and d_val == "9" and "add9" not in cand and "9" not in cand:
            cand += "add9"

    bass_el = _find(harm_el, "bass")
    if bass_el is not None:
        b_step = _text(_find(bass_el, "bass-step")).upper()
        if b_step:
            b_alt = round(float(_text(_find(bass_el, "bass-alter"), "0") or 0))
            cand = f"{cand}/{b_step}{_alter_str(b_alt)}"

    try:
        return parse_chord(cand).canonical
    except ValueError:
        fallback = f"{step}{_alter_str(alter)}{suffix}"
        try:
            return parse_chord(fallback).canonical
        except ValueError:
            return None


def _read_musicxml_root(path: Path) -> ET.Element:
    if path.suffix.lower() == ".mxl":
        with zipfile.ZipFile(path, "r") as zf:
            xml_member: str | None = None
            if "META-INF/container.xml" in zf.namelist():
                c_root = ET.fromstring(zf.read("META-INF/container.xml"))
                for elem in c_root.iter():
                    if _strip_ns(elem.tag) == "rootfile" and elem.attrib.get("full-path"):
                        xml_member = elem.attrib["full-path"]
                        break
            if not xml_member:
                for name in zf.namelist():
                    if name.lower().endswith((".musicxml", ".xml")) and not name.startswith("META-INF/"):
                        xml_member = name
                        break
            if not xml_member:
                raise ValueError(f"No MusicXML document found inside MXL archive '{path.name}'.")
            return ET.fromstring(zf.read(xml_member))
    return ET.fromstring(path.read_text(encoding="utf-8", errors="replace"))


def parse_musicxml_to_score(path: Path, title_override: str | None = None) -> ScoreSpec:
    """Import a MusicXML (.musicxml/.xml/.mxl) score directly into a validated LeadSheet IR ScoreSpec."""
    root = _read_musicxml_root(path)

    work_el = _find(root, "work")
    title = title_override or _text(_find(work_el, "work-title") if work_el is not None else None) or _text(_find(root, "movement-title")) or path.stem
    subtitle: str | None = None
    composer: str | None = None
    lyricist: str | None = None

    ident = _find(root, "identification")
    if ident is not None:
        for cr in _findall(ident, "creator"):
            ctype = (cr.attrib.get("type") or "").lower()
            val = _text(cr)
            if not val:
                continue
            if ctype == "composer" and not composer:
                composer = val
            elif ctype == "lyricist" and not lyricist:
                lyricist = val

    parts = _findall(root, "part")
    if not parts:
        raise ValueError(f"MusicXML '{path.name}' contains no <part> elements.")
    part = parts[0]

    divisions = 4
    initial_key: str | None = None
    active_key = "C"
    initial_ts: str | None = None
    active_ts = "4/4"
    initial_tempo: int | None = None
    measures_out: list[MeasureSpec] = []
    has_pitched = False

    for m_idx, m_el in enumerate(_findall(part, "measure")):
        m_num_raw = m_el.attrib.get("number", "")
        is_implicit = m_el.attrib.get("implicit", "").lower() == "yes"
        m_num = int(m_num_raw) if m_num_raw.isdigit() else None

        bar_key_change: str | None = None
        bar_ts_change: str | None = None
        bar_tempo_change: int | None = None
        bar_section: str | None = None
        bar_repeat_start = False
        bar_repeat_end = False
        bar_ending: int | None = None
        bar_segno = False
        bar_barline: Literal["normal", "double", "final"] = "normal"

        chords: list[ChordEvent] = []
        notes: list[NoteEvent] = []
        cursor = Fraction(0, 1)
        chosen_voice: str | None = None

        for child in m_el:
            tag = _strip_ns(child.tag)
            if tag == "attributes":
                div_t = _text(_find(child, "divisions"))
                if div_t:
                    divisions = max(1, round(float(div_t)))
                key_el = _find(child, "key")
                if key_el is not None:
                    f_txt = _text(_find(key_el, "fifths"))
                    if f_txt:
                        mode_txt = _text(_find(key_el, "mode"), "major")
                        k_str = _fifths_to_key(int(f_txt), mode_txt)
                        if initial_key is None:
                            initial_key = k_str
                            active_key = k_str
                        elif k_str != active_key:
                            bar_key_change = k_str
                            active_key = k_str
                time_el = _find(child, "time")
                if time_el is not None:
                    bt = _text(_find(time_el, "beats"))
                    btype = _text(_find(time_el, "beat-type"))
                    if bt.isdigit() and btype.isdigit():
                        ts_s = f"{bt}/{btype}"
                        if initial_ts is None:
                            initial_ts = ts_s
                            active_ts = ts_s
                        elif ts_s != active_ts:
                            bar_ts_change = ts_s
                            active_ts = ts_s

            elif tag == "barline":
                loc = child.attrib.get("location", "right").lower()
                bstyle = _text(_find(child, "bar-style")).lower()
                rep = _find(child, "repeat")
                if rep is not None:
                    direction = (rep.attrib.get("direction") or "").lower()
                    if direction == "forward":
                        bar_repeat_start = True
                    elif direction == "backward":
                        bar_repeat_end = True
                end_el = _find(child, "ending")
                if end_el is not None and end_el.attrib.get("type") == "start":
                    num_s = (end_el.attrib.get("number") or "").split(",")[0].strip()
                    if num_s.isdigit():
                        bar_ending = int(num_s)
                if loc == "right":
                    if bstyle == "light-heavy" and not bar_repeat_end:
                        bar_barline = "final"
                    elif bstyle == "light-light":
                        bar_barline = "double"

            elif tag == "direction":
                sound_el = _find(child, "sound")
                if sound_el is not None and sound_el.attrib.get("tempo"):
                    t_val = max(30, min(260, round(float(sound_el.attrib["tempo"]))))
                    if initial_tempo is None:
                        initial_tempo = t_val
                    elif m_idx > 0:
                        bar_tempo_change = t_val
                for dt in _findall(child, "direction-type"):
                    reh = _find(dt, "rehearsal")
                    if reh is not None and _text(reh) and not bar_section:
                        bar_section = _text(reh)
                    if _find(dt, "segno") is not None:
                        bar_segno = True
                    met = _find(dt, "metronome")
                    if met is not None:
                        pm = _text(_find(met, "per-minute"))
                        if pm and pm.replace(".", "", 1).isdigit():
                            t_val = max(30, min(260, round(float(pm))))
                            if initial_tempo is None:
                                initial_tempo = t_val

            elif tag == "harmony":
                sym = _parse_harmony_el(child)
                if sym:
                    off_txt = _text(_find(child, "offset"), "0")
                    off_beats = Fraction(round(float(off_txt or 0)), divisions)
                    beat_pos = max(Fraction(1, 1), cursor + off_beats + Fraction(1, 1))
                    chords.append(ChordEvent(beat=_format_frac(beat_pos), symbol=sym))

            elif tag == "backup":
                dur_t = _text(_find(child, "duration"), "0")
                cursor = max(Fraction(0, 1), cursor - Fraction(round(float(dur_t or 0)), divisions))

            elif tag == "forward":
                dur_t = _text(_find(child, "duration"), "0")
                cursor += Fraction(round(float(dur_t or 0)), divisions)

            elif tag == "note":
                if _find(child, "grace") is not None:
                    continue
                # Keep only Staff 1 (treble/lead voice) and first voice encountered in measure
                staff_t = _text(_find(child, "staff"), "1")
                if staff_t != "1":
                    continue
                voice_t = _text(_find(child, "voice"), "1")
                if chosen_voice is None:
                    chosen_voice = voice_t
                elif voice_t != chosen_voice:
                    continue

                is_chord_tone = _find(child, "chord") is not None
                dur_t = _text(_find(child, "duration"), "0")
                dur_frac = Fraction(round(float(dur_t or 0)), divisions)
                if dur_frac <= 0:
                    continue

                if is_chord_tone:
                    # Keep highest sounding pitch on simultaneous chord notes in lead voice
                    if notes and _find(child, "pitch") is not None:
                        p_el = _find(child, "pitch")
                        step = _text(_find(p_el, "step")).upper()
                        alt = round(float(_text(_find(p_el, "alter"), "0") or 0))
                        octv = int(_text(_find(p_el, "octave"), "4"))
                        cand_p = Pitch(step, alt, octv)
                        if not notes[-1].is_rest and not notes[-1].is_slash and notes[-1].pitch:
                            try:
                                from any2score.theory import parse_pitch
                                if cand_p.midi > parse_pitch(notes[-1].pitch).midi:
                                    notes[-1].pitch = cand_p.to_str()
                            except ValueError:
                                pass
                    continue

                cursor += dur_frac

                # Parse pitch / rest / slash notehead
                notehead_el = _find(child, "notehead")
                nh_text = _text(notehead_el).lower() if notehead_el is not None else ""
                if _find(child, "rest") is not None:
                    pitch_str = "rest"
                elif nh_text == "slash":
                    pitch_str = "slash"
                else:
                    p_el = _find(child, "pitch")
                    if p_el is None:
                        pitch_str = "rest"
                    else:
                        step = _text(_find(p_el, "step")).upper()
                        alt = round(float(_text(_find(p_el, "alter"), "0") or 0))
                        octv = int(_text(_find(p_el, "octave"), "4"))
                        pitch_str = Pitch(step, alt, octv).to_str()
                        has_pitched = True

                # Ties
                tie_types = {(t.attrib.get("type") or "").lower() for t in _findall(child, "tie")}
                tie_state: Literal["start", "stop", "continue"] | None = None
                if "start" in tie_types and "stop" in tie_types:
                    tie_state = "continue"
                elif "start" in tie_types:
                    tie_state = "start"
                elif "stop" in tie_types:
                    tie_state = "stop"
                if pitch_str in {"rest", "slash"}:
                    tie_state = None

                # Multi-verse lyrics
                verse_map: dict[int, str] = {}
                for lyr_el in _findall(child, "lyric"):
                    num_attr = lyr_el.attrib.get("number", "1")
                    v_num = int(num_attr) if num_attr.isdigit() else 1
                    txt = _text(_find(lyr_el, "text"))
                    syl = _text(_find(lyr_el, "syllabic")).lower()
                    if txt:
                        if syl in {"begin", "middle"} and not txt.endswith("-"):
                            txt = f"{txt}-"
                        verse_map[v_num] = txt

                single_lyric: str | None = None
                multi_lyrics: list[str] | None = None
                if len(verse_map) == 1 and 1 in verse_map:
                    single_lyric = verse_map[1]
                elif verse_map:
                    max_v = max(verse_map)
                    multi_lyrics = [verse_map.get(v, "") for v in range(1, max_v + 1)]

                notes.append(
                    NoteEvent(
                        pitch=pitch_str,
                        duration=_format_frac(dur_frac),
                        lyric=single_lyric,
                        lyrics=multi_lyrics,
                        tie=tie_state,
                    )
                )

        if not notes:
            cap = parse_time_signature(active_ts).quarter_capacity
            notes = [NoteEvent(pitch="rest", duration=_format_frac(cap))]

        cap_now = parse_time_signature(active_ts).quarter_capacity
        total_now = sum((Fraction(n.duration) if isinstance(n.duration, str) else Fraction(n.duration).limit_denominator(16) for n in notes), Fraction(0, 1))
        is_pickup = (m_idx == 0 and (is_implicit or total_now < cap_now))

        measures_out.append(
            MeasureSpec(
                number=m_num,
                section=bar_section,
                pickup=is_pickup,
                key=bar_key_change,
                time_signature=bar_ts_change,
                tempo=bar_tempo_change,
                repeat_start=bar_repeat_start,
                repeat_end=bar_repeat_end,
                ending=bar_ending,
                segno=bar_segno,
                barline=bar_barline,
                chords=chords,
                notes=notes,
            )
        )

    if not measures_out:
        raise ValueError(f"MusicXML '{path.name}' contains no measures.")

    score = ScoreSpec(
        title=title,
        subtitle=subtitle or f"Imported from {path.name}",
        composer=composer,
        lyricist=lyricist,
        key=parse_key(initial_key or "C").canonical,
        time_signature=parse_time_signature(initial_ts or "4/4").canonical,
        tempo=initial_tempo or 100,
        melody_mode="melody" if has_pitched else "slash_chords",
        measures=measures_out,
    )
    auto_fix_beats(score)
    return score


# ---------------------------------------------------------------------------
# Pure-Python Standard MIDI File (SMF Type 0 / Type 1) Importer
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class _MidiNote:
    track: int
    channel: int
    start_tick: int
    end_tick: int
    midi: int
    velocity: int


def _read_vlq(buf: bytes, pos: int) -> tuple[int, int]:
    val = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        val = (val << 7) | (b & 0x7F)
        if not (b & 0x80):
            break
    return val, pos


_MIDI_CHORD_TEMPLATES: list[tuple[str, set[int]]] = [
    ("", {0, 4, 7}),
    ("m", {0, 3, 7}),
    ("7", {0, 4, 7, 10}),
    ("m7", {0, 3, 7, 10}),
    ("maj7", {0, 4, 7, 11}),
    ("dim", {0, 3, 6}),
]


def _infer_chord_from_midis(midis: list[int], prefer_flats: bool) -> str | None:
    if len({m % 12 for m in midis}) < 2:
        return None
    roots = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"] if prefer_flats else ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    pc_counts = [0] * 12
    bass_pc = min(midis) % 12
    for m in midis:
        pc_counts[m % 12] += 1
    best_sym: str | None = None
    best_score = -1.0
    total = sum(pc_counts)
    for root_pc in range(12):
        for suffix, ivs in _MIDI_CHORD_TEMPLATES:
            target = {(root_pc + iv) % 12 for iv in ivs}
            hit = sum(pc_counts[pc] for pc in target)
            miss = total - hit
            coverage = sum(1 for pc in target if pc_counts[pc] > 0) / len(target)
            score = (hit - 0.6 * miss) / max(1, total) + 0.35 * coverage + (0.12 if root_pc == bass_pc else 0.0) - (0.04 if len(ivs) == 4 else 0.0)
            if score > best_score:
                best_score = score
                best_sym = f"{roots[root_pc]}{suffix}"
    return best_sym if best_score >= 0.72 else None


def parse_midi_to_score(
    path: Path,
    title_override: str | None = None,
    grid: Literal["eighth", "sixteenth"] = "eighth",
) -> ScoreSpec:
    """Parse a Standard MIDI File (.mid/.midi) directly into a validated LeadSheet IR ScoreSpec."""
    raw = path.read_bytes()
    if len(raw) < 14 or raw[:4] != b"MThd":
        raise ValueError(f"'{path.name}' is not a valid Standard MIDI File (missing MThd header).")

    hdr_len = struct.unpack(">I", raw[4:8])[0]
    _fmt, n_tracks, division = struct.unpack(">HHH", raw[8:14])
    if division & 0x8000:
        raise ValueError("SMPTE timecode MIDI division is not supported.")
    tpq = max(1, division)

    pos = 8 + hdr_len
    tempo_bpm = 100
    ts_str = "4/4"
    key_str = "C"
    track_names: dict[int, str] = {}
    all_notes: list[_MidiNote] = []
    lyrics_by_tick: dict[int, str] = {}

    for tr_idx in range(n_tracks):
        if pos + 8 > len(raw) or raw[pos : pos + 4] != b"MTrk":
            break
        tr_len = struct.unpack(">I", raw[pos + 4 : pos + 8])[0]
        tr_end = min(len(raw), pos + 8 + tr_len)
        cur = pos + 8
        tick = 0
        running_status = 0
        active: dict[tuple[int, int], tuple[int, int]] = {}

        while cur < tr_end:
            delta, cur = _read_vlq(raw, cur)
            tick += delta
            if cur >= tr_end:
                break
            status = raw[cur]
            if status < 0x80:
                status = running_status
            else:
                cur += 1
                if status < 0xF0:
                    running_status = status

            if status == 0xFF:
                if cur >= tr_end:
                    break
                meta_type = raw[cur]
                cur += 1
                m_len, cur = _read_vlq(raw, cur)
                payload = raw[cur : cur + m_len]
                cur += m_len
                if meta_type == 0x51 and len(payload) == 3:
                    us_per_q = (payload[0] << 16) | (payload[1] << 8) | payload[2]
                    if us_per_q > 0 and tempo_bpm == 100:
                        tempo_bpm = max(40, min(240, round(60_000_000 / us_per_q)))
                elif meta_type == 0x58 and len(payload) >= 2:
                    num = payload[0]
                    den = 2 ** payload[1]
                    if num > 0 and den in {2, 4, 8, 16}:
                        ts_str = f"{num}/{den}"
                elif meta_type == 0x59 and len(payload) >= 2:
                    sf = struct.unpack("b", payload[0:1])[0]
                    mi = payload[1]
                    key_str = _fifths_to_key(sf, "minor" if mi == 1 else "major")
                elif meta_type == 0x03 and payload:
                    track_names[tr_idx] = payload.decode("utf-8", errors="ignore").strip()
                elif meta_type == 0x05 and payload:
                    lt = payload.decode("utf-8", errors="ignore").strip()
                    if lt:
                        lyrics_by_tick[tick] = lt
            elif status in (0xF0, 0xF7):
                s_len, cur = _read_vlq(raw, cur)
                cur += s_len
            else:
                msg_type = status & 0xF0
                ch = status & 0x0F
                if msg_type in (0xC0, 0xD0):
                    cur += 1
                else:
                    if cur + 1 >= tr_end:
                        break
                    d1, d2 = raw[cur], raw[cur + 1]
                    cur += 2
                    if msg_type == 0x90 and d2 > 0:
                        if (ch, d1) in active:
                            st, vel = active.pop((ch, d1))
                            if tick > st:
                                all_notes.append(_MidiNote(tr_idx, ch, st, tick, d1, vel))
                        active[(ch, d1)] = (tick, d2)
                    elif (msg_type == 0x80 or (msg_type == 0x90 and d2 == 0)) and (ch, d1) in active:
                        st, vel = active.pop((ch, d1))
                        if tick > st:
                            all_notes.append(_MidiNote(tr_idx, ch, st, tick, d1, vel))

        for (ch, note_num), (st, vel) in active.items():
            if tick > st:
                all_notes.append(_MidiNote(tr_idx, ch, st, tick, note_num, vel))
        pos = tr_end

    # Exclude percussion channel 9 (0-based)
    melodic_pool = [n for n in all_notes if n.channel != 9]
    if not melodic_pool:
        raise ValueError(f"MIDI file '{path.name}' contains no pitched notes.")

    # Choose best lead track (favor vocal/melody register & higher pitch median)
    by_track: dict[int, list[_MidiNote]] = {}
    for n in melodic_pool:
        by_track.setdefault(n.track, []).append(n)

    def track_score(item: tuple[int, list[_MidiNote]]) -> float:
        t_i, nlist = item
        name = track_names.get(t_i, "").lower()
        name_bonus = 50.0 if any(k in name for k in ("vocal", "melody", "lead", "voice", "flute", "violin", "sax")) else 0.0
        avg_midi = sum(x.midi for x in nlist) / len(nlist)
        reg_bonus = 20.0 if 55 <= avg_midi <= 84 else 0.0
        return name_bonus + reg_bonus + min(40.0, len(nlist) * 0.25) + (avg_midi * 0.2)

    _lead_track_id, lead_raw = max(by_track.items(), key=track_score)

    # Collapse simultaneous polyphonic onsets on lead track to top melody note
    step = Fraction(1, 2) if grid == "eighth" else Fraction(1, 4)
    lead_by_onset: dict[Fraction, tuple[Fraction, int, str | None]] = {}
    for n in sorted(lead_raw, key=lambda x: (x.start_tick, -x.midi)):
        qs = Fraction(round((n.start_tick / tpq) / float(step)), step.denominator)
        qe = Fraction(max(int(qs / step) + 1, round((n.end_tick / tpq) / float(step))), step.denominator)
        lyr = lyrics_by_tick.get(n.start_tick)
        if qs not in lead_by_onset or n.midi > lead_by_onset[qs][1]:
            lead_by_onset[qs] = (qe, n.midi, lyr)

    ordered = sorted(lead_by_onset.items(), key=lambda x: x[0])
    quantized: list[tuple[Fraction, Fraction, int, str | None]] = []
    for qs, (qe, midi, lyr) in ordered:
        if quantized and qs < quantized[-1][1]:
            ps, _, pm, pl = quantized[-1]
            if qs > ps:
                quantized[-1] = (ps, qs, pm, pl)
            else:
                continue
        quantized.append((qs, qe, midi, lyr))

    ts_info = parse_time_signature(ts_str)
    key_info = parse_key(key_str)
    cap = ts_info.quarter_capacity

    # Build contiguous melody timeline
    events: list[tuple[Fraction, Fraction, int | None, str | None]] = []
    cursor = Fraction(0, 1)
    for qs, qe, midi, lyr in quantized:
        if qs > cursor:
            events.append((cursor, qs, None, None))
        events.append((qs, qe, midi, lyr))
        cursor = qe

    total_bars = max(1, math.ceil(cursor / cap))
    if cursor < total_bars * cap:
        events.append((cursor, total_bars * cap, None, None))

    measures_notes: list[list[NoteEvent]] = [[] for _ in range(total_bars)]
    for ev_s, ev_e, midi, lyr in events:
        p = ev_s
        first_slice = True
        while p < ev_e:
            b_idx = int(p // cap)
            b_end = (b_idx + 1) * cap
            seg_e = min(ev_e, b_end)
            seg_d = seg_e - p
            has_more = seg_e < ev_e
            if midi is None:
                measures_notes[b_idx].append(NoteEvent(pitch="rest", duration=_format_frac(seg_d)))
            else:
                pitch_s = midi_to_pitch(midi, prefer_flats=key_info.prefer_flats).to_str()
                tie_s: Literal["start", "stop", "continue"] | None = None
                if not first_slice and has_more:
                    tie_s = "continue"
                elif not first_slice:
                    tie_s = "stop"
                elif has_more:
                    tie_s = "start"
                measures_notes[b_idx].append(
                    NoteEvent(
                        pitch=pitch_s,
                        duration=_format_frac(seg_d),
                        lyric=lyr if first_slice else None,
                        tie=tie_s,
                    )
                )
            p = seg_e
            first_slice = False

    # Infer chords per measure from all pitched MIDI tracks
    measures_out: list[MeasureSpec] = []
    prev_chord: str | None = None
    for b_idx, m_notes in enumerate(measures_notes):
        t0 = float(b_idx * cap) * tpq
        t1 = float((b_idx + 1) * cap) * tpq
        bar_midis = [n.midi for n in melodic_pool if n.start_tick < t1 and n.end_tick > t0]
        ch_sym = _infer_chord_from_midis(bar_midis, prefer_flats=key_info.prefer_flats)
        ch_list: list[ChordEvent] = []
        if ch_sym and (ch_sym != prev_chord or b_idx == 0):
            ch_list.append(ChordEvent(beat=1, symbol=ch_sym))
            prev_chord = ch_sym
        measures_out.append(
            MeasureSpec(
                number=b_idx + 1,
                section="Main" if b_idx == 0 else None,
                barline="final" if b_idx == len(measures_notes) - 1 else "normal",
                chords=ch_list,
                notes=m_notes,
            )
        )

    score = ScoreSpec(
        title=title_override or track_names.get(0) or path.stem,
        subtitle=f"Imported from MIDI ({path.name}, {len(by_track)} track(s))",
        key=key_info.canonical,
        time_signature=ts_info.canonical,
        tempo=tempo_bpm,
        melody_mode="melody",
        measures=measures_out,
    )
    auto_fix_beats(score)
    return score


def import_score_file(path: Path, title_override: str | None = None) -> ScoreSpec:
    """Import .musicxml, .xml, .mxl, .mid, or .midi directly into a validated ScoreSpec (Zero LLM)."""
    ext = path.suffix.lower()
    if ext in MUSICXML_EXTS:
        return parse_musicxml_to_score(path, title_override=title_override)
    if ext in MIDI_EXTS:
        return parse_midi_to_score(path, title_override=title_override)
    raise ValueError(f"Unsupported direct score import format: '{ext}'.")


def ingest_direct_score_file(path: Path, origin_label: str | None = None) -> SourceItem:
    """Wrap a MusicXML or MIDI file as a deterministic SourceItem with parsed_score populated."""
    score = import_score_file(path)
    kind: Literal["musicxml", "midi"] = "midi" if path.suffix.lower() in MIDI_EXTS else "musicxml"
    return SourceItem(
        kind=kind,
        origin=origin_label or str(path.resolve()),
        title=score.title,
        artist=score.composer,
        key=score.key,
        tempo=score.tempo,
        time_signature=score.time_signature,
        raw_text=f"Directly imported {kind} score '{path.name}' ({len(score.measures)} measures, key={score.key}, time={score.time_signature}, tempo={score.tempo}).",
        parsed_score=score,
    )
