"""Tests for MusicXML compilation, piano arranger, transposition, and MuseScore 4 export."""

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from any2score.compiler import compile_to_musicxml, write_musicxml
from any2score.config import detect_musescore_bin
from any2score.musescore import export_with_musescore
from any2score.schema import ScoreSpec
from any2score.sources.jianpu import parse_jianpu_text
from any2score.transpose import transpose_score


def test_compile_lead_sheet_and_piano_vocal_xml() -> None:
    raw = json.loads(Path("examples/sample_leadsheet.json").read_text(encoding="utf-8"))
    score = ScoreSpec.model_validate(raw)

    xml_ls = compile_to_musicxml(score, layout="lead-sheet")
    root_ls = ET.fromstring(xml_ls)
    assert len(root_ls.findall("part")) == 1
    harmonies = root_ls.findall(".//harmony")
    assert len(harmonies) >= 7
    lyrics = root_ls.findall(".//lyric")
    assert len(lyrics) >= 10

    xml_pv = compile_to_musicxml(score, layout="piano-vocal", piano_style="arpeggio")
    root_pv = ET.fromstring(xml_pv)
    parts = root_pv.findall("part")
    assert len(parts) == 2
    assert len(parts[0].findall("measure")) == len(parts[1].findall("measure"))


def test_transpose_score_preserves_validity() -> None:
    score = parse_jianpu_text(Path("examples/jasmine_flower.jianpu.txt").read_text(encoding="utf-8"))
    transposed = transpose_score(score, 2)
    assert transposed.key == "D"
    assert transposed.measures[0].chords[0].symbol == "D"
    # Compilation with strict=True verifies validity after transposition
    xml_out = compile_to_musicxml(transposed, layout="lead-sheet", strict=True)
    assert "<fifths>2</fifths>" in xml_out


def test_compile_slash_chords_mode() -> None:
    from any2score.schema import ChordEvent, MeasureSpec, NoteEvent

    score = ScoreSpec(
        title="Slash Rhythm Demo",
        key="C",
        time_signature="4/4",
        tempo=92,
        melody_mode="slash_chords",
        measures=[
            MeasureSpec(
                section="Verse",
                chords=[ChordEvent(beat=1, symbol="C"), ChordEvent(beat=3, symbol="Am7")],
                notes=[
                    NoteEvent(pitch="slash", duration=1, lyric="一"),
                    NoteEvent(pitch="slash", duration=1, lyric="閃"),
                    NoteEvent(pitch="slash", duration=1, lyric="一"),
                    NoteEvent(pitch="slash", duration=1, lyric="閃"),
                ],
            )
        ],
    )
    xml_out = compile_to_musicxml(score, layout="lead-sheet", strict=True)
    assert "<notehead>slash</notehead>" in xml_out
    assert "<text>一</text>" in xml_out


def test_piano_arranger_slash_chord_uses_only_chord_tones() -> None:
    from any2score.piano_arranger import generate_piano_accompaniment
    from any2score.schema import ChordEvent, MeasureSpec, NoteEvent

    score = ScoreSpec(
        title="Slash Bass Test",
        key="C",
        time_signature="4/4",
        measures=[
            MeasureSpec(
                chords=[ChordEvent(beat=1, symbol="G/B"), ChordEvent(beat=3, symbol="C/E")],
                notes=[NoteEvent(pitch="G4", duration=4)],
            )
        ],
    )
    pm = generate_piano_accompaniment(score, style="arpeggio")[0]
    # G/B chord tones are G(7), B(11), D(2) — must never contain F#(6)
    g_slash_b_events = pm.lh[:4]
    for ev in g_slash_b_events:
        for p in ev.pitches:
            assert p.pitch_class in {7, 11, 2}, f"Unexpected non-chord bass note {p.to_str()} in G/B"
    # C/E chord tones are C(0), E(4), G(7) — must never contain B(11)
    c_slash_e_events = pm.lh[4:]
    for ev in c_slash_e_events:
        for p in ev.pitches:
            assert p.pitch_class in {0, 4, 7}, f"Unexpected non-chord bass note {p.to_str()} in C/E"


@pytest.mark.skipif(detect_musescore_bin() is None, reason="MuseScore CLI not installed")
def test_musescore_real_export_mscz_pdf_png(tmp_path: Path) -> None:
    score = parse_jianpu_text(Path("examples/jasmine_flower.jianpu.txt").read_text(encoding="utf-8"))
    xml_path = tmp_path / "jasmine.musicxml"
    write_musicxml(score, xml_path, layout="piano-vocal", piano_style="ballad")

    res = export_with_musescore(
        musicxml_path=xml_path,
        output_mscz=tmp_path / "jasmine.mscz",
        export_pdf=True,
        export_png=True,
        export_midi=True,
    )
    assert res.mscz_path is not None and res.mscz_path.exists() and res.mscz_path.stat().st_size > 1000
    assert res.pdf_path is not None and res.pdf_path.exists() and res.pdf_path.stat().st_size > 1000
    assert res.midi_path is not None and res.midi_path.exists() and res.midi_path.stat().st_size > 100
    assert len(res.png_paths) >= 1
    assert all(p.exists() and p.stat().st_size > 1000 for p in res.png_paths)
