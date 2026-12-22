"""Tests for Phase 3A (Chroma chords, auto-fix beats), Zero-LLM MusicXML/MIDI import, and Phase 3C (i18n, Ukulele, Horn presets, Bass Clef, Jazz/Bossa piano)."""

from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
import wave
import zipfile
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from any2score.compiler import write_musicxml
from any2score.harnesses.mcp_server import dispatch_tool_call
from any2score.html_renderer import render_interactive_html
from any2score.piano_arranger import generate_piano_accompaniment
from any2score.schema import ChordEvent, MeasureSpec, NoteEvent, ScoreSpec
from any2score.sources.audio import transcribe_audio_to_score
from any2score.sources.jianpu import auto_fix_beats, get_auto_fix_summary, parse_jianpu_text
from any2score.sources.score_import import import_score_file, parse_midi_to_score
from any2score.theory import parse_duration
from any2score.validator import validate_score


def _write_chord_wav(path: Path, chords_hz: list[list[float]], bar_sec: float = 2.0, sr: int = 22050) -> None:
    chunks: list[np.ndarray] = []
    n_bar = int(sr * bar_sec)
    t = np.arange(n_bar, dtype=np.float64) / sr
    env = np.minimum(1.0, t / 0.02) * np.minimum(1.0, (bar_sec - t) / 0.04)
    for freqs in chords_hz:
        sig = np.zeros(n_bar, dtype=np.float64)
        for f in freqs:
            sig += 0.35 * np.sin(2.0 * np.pi * f * t) + 0.12 * np.sin(4.0 * np.pi * f * t)
        chunks.append(sig * env)
    audio = np.concatenate(chunks)
    audio = audio / max(1e-6, float(np.max(np.abs(audio)))) * 0.85
    pcm = (audio * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def test_chroma_chord_detection_wav(tmp_path: Path) -> None:
    wav_path = tmp_path / "c_am_f_g.wav"
    # C major, A minor, F major, G major (120 BPM => 2.0s per 4/4 bar)
    _write_chord_wav(
        wav_path,
        [
            [261.63, 329.63, 392.00],  # C
            [220.00, 261.63, 329.63],  # Am
            [174.61, 220.00, 261.63],  # F
            [196.00, 246.94, 293.66],  # G
        ],
    )
    score, stats = transcribe_audio_to_score(
        wav_path, bpm_override=120, key_override="C", detect_chords=True
    )
    assert validate_score(score).is_valid
    assert len(score.measures) == 4
    detected = [[c.symbol for c in m.chords] for m in score.measures]
    assert detected == [["C"], ["Am"], ["F"], ["G"]]
    assert stats["detected_chords"] == 4

    score_no_ch, stats_no_ch = transcribe_audio_to_score(
        wav_path, bpm_override=120, key_override="C", detect_chords=False
    )
    assert validate_score(score_no_ch).is_valid
    assert stats_no_ch["detected_chords"] == 0
    assert all(len(m.chords) == 0 for m in score_no_ch.measures)


def test_auto_fix_beats_pads_trims_and_cleans_ties() -> None:
    broken = ScoreSpec(
        title="Broken Beats",
        key="C",
        time_signature="4/4",
        tempo=100,
        measures=[
            MeasureSpec(
                number=1,
                chords=[ChordEvent(beat=1, symbol="C"), ChordEvent(beat=5, symbol="G")],
                notes=[
                    NoteEvent(pitch="C4", duration=1),
                    NoteEvent(pitch="E4", duration=2, tie="start"),  # total=3 (<4), dangling tie
                ],
            ),
            MeasureSpec(
                number=2,
                chords=[ChordEvent(beat=1, symbol="F")],
                notes=[
                    NoteEvent(pitch="F4", duration=2),
                    NoteEvent(pitch="A4", duration=2),
                    NoteEvent(pitch="C5", duration=1),  # total=5 (>4)
                ],
            ),
        ],
    )
    assert not validate_score(broken).is_valid
    fixes = auto_fix_beats(broken)
    assert len(fixes) >= 2
    val = validate_score(broken)
    assert val.is_valid, val.format_report()
    assert len(broken.measures[0].chords) == 1  # out-of-bounds beat=5 removed
    assert broken.measures[0].auto_fix_note and "padded +1" in broken.measures[0].auto_fix_note
    assert broken.measures[1].auto_fix_note and "trimmed -1" in broken.measures[1].auto_fix_note
    assert get_auto_fix_summary(broken) == fixes

    # Also test end-to-end through parse_jianpu_text(auto_fix_beats_flag=True)
    # Note: bar 1 is full (4 beats) so bar 2 is NOT mistaken for a pickup measure
    dsl = "Title: FixTest\nKey: 1=C\nTime: 4/4\nTempo: 90\n[Verse]\n[C] 1 2 3 4 | [Am] 1 2 3 | [G] 5 5 5 5 5 ||\n"
    parsed = parse_jianpu_text(dsl, auto_fix_beats_flag=True)
    assert validate_score(parsed).is_valid
    assert parsed.measures[0].auto_fix_note is None
    assert parsed.measures[1].auto_fix_note and "padded +1" in parsed.measures[1].auto_fix_note
    assert parsed.measures[2].auto_fix_note and "trimmed -1" in parsed.measures[2].auto_fix_note
    assert len(get_auto_fix_summary(parsed)) == 2


def test_musicxml_and_mxl_roundtrip_import(tmp_path: Path) -> None:
    orig = ScoreSpec.model_validate(json.loads(Path("examples/amazing_grace.json").read_text(encoding="utf-8")))
    xml_path = tmp_path / "amazing_grace.musicxml"
    write_musicxml(orig, xml_path, layout="lead-sheet")

    re_xml = import_score_file(xml_path)
    val = validate_score(re_xml)
    assert val.is_valid, val.format_report()
    assert re_xml.key == "G"
    assert re_xml.time_signature == "3/4"
    assert len(re_xml.measures) == len(orig.measures)
    assert re_xml.measures[0].pickup is True
    assert any(m.key == "A" for m in re_xml.measures)
    assert any(c.symbol == "G7/B" for m in re_xml.measures for c in m.chords)

    # Compressed .mxl ZIP container roundtrip
    mxl_path = tmp_path / "amazing_grace.mxl"
    with zipfile.ZipFile(mxl_path, "w") as zf:
        zf.writestr(
            "META-INF/container.xml",
            '<container><rootfiles><rootfile full-path="score.musicxml"/></rootfiles></container>',
        )
        zf.writestr("score.musicxml", xml_path.read_text(encoding="utf-8"))
    re_mxl = import_score_file(mxl_path)
    assert validate_score(re_mxl).is_valid
    assert len(re_mxl.measures) == len(orig.measures)


def test_midi_type1_import_with_chord_inference(tmp_path: Path) -> None:
    def vlq(v: int) -> bytes:
        out = [v & 0x7F]
        v >>= 7
        while v:
            out.append((v & 0x7F) | 0x80)
            v >>= 7
        return bytes(reversed(out))

    tpq = 480
    t0 = bytearray()
    t0 += b"\x00\xFF\x51\x03" + (500000).to_bytes(3, "big")  # 120 BPM
    t0 += b"\x00\xFF\x58\x04\x04\x02\x18\x08"  # 4/4
    for m in [60, 64, 67, 72, 69, 64, 60, 69, 65, 69, 72, 69, 67, 71, 74, 72]:
        t0 += b"\x00\x90" + bytes([m, 90]) + vlq(tpq) + b"\x80" + bytes([m, 0])
    t0 += b"\x00\xFF\x2F\x00"

    t1 = bytearray()
    for ch_notes in ([48, 52, 55], [45, 48, 52], [41, 45, 48], [43, 47, 50]):
        for n in ch_notes:
            t1 += b"\x00\x91" + bytes([n, 70])
        for idx, n in enumerate(ch_notes):
            t1 += (vlq(tpq * 4) if idx == 0 else b"\x00") + b"\x81" + bytes([n, 0])
    t1 += b"\x00\xFF\x2F\x00"

    mid_path = tmp_path / "demo.mid"
    mid_path.write_bytes(
        b"MThd"
        + struct.pack(">IHHH", 6, 1, 2, tpq)
        + b"MTrk"
        + struct.pack(">I", len(t0))
        + bytes(t0)
        + b"MTrk"
        + struct.pack(">I", len(t1))
        + bytes(t1)
    )
    score = parse_midi_to_score(mid_path)
    val = validate_score(score)
    assert val.is_valid, val.format_report()
    assert score.tempo == 120
    assert len(score.measures) == 4
    assert [[c.symbol for c in m.chords] for m in score.measures] == [["C"], ["Am"], ["F"], ["G"]]


@pytest.mark.parametrize("style", ["jazz", "bossa"])
@pytest.mark.parametrize("example_path", ["examples/sample_leadsheet.json", "examples/amazing_grace.json"])
def test_piano_arranger_jazz_and_bossa(tmp_path: Path, style: str, example_path: str) -> None:
    score = ScoreSpec.model_validate(json.loads(Path(example_path).read_text(encoding="utf-8")))
    piano_bars = generate_piano_accompaniment(score, style=style)  # type: ignore[arg-type]
    assert len(piano_bars) == len(score.measures)
    for m, pb in zip(score.measures, piano_bars, strict=True):
        expected = sum((parse_duration(n.duration) for n in m.notes), Fraction(0, 1))
        assert sum((e.duration for e in pb.rh), Fraction(0, 1)) == expected
        assert sum((e.duration for e in pb.lh), Fraction(0, 1)) == expected

    out_xml = tmp_path / f"out_{style}.musicxml"
    write_musicxml(score, out_xml, layout="piano-vocal", piano_style=style)  # type: ignore[arg-type]
    assert out_xml.exists() and "<clef>" in out_xml.read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
def test_html_renderer_phase3c_i18n_ukulele_horns_bass_clef(tmp_path: Path) -> None:
    score = ScoreSpec.model_validate(json.loads(Path("examples/amazing_grace.json").read_text(encoding="utf-8")))
    html_out = render_interactive_html(score)

    assert 'id="sel-lang"' in html_out
    assert 'id="inst-presets"' in html_out
    assert 'data-clef="bass"' in html_out
    assert "UKULELE_OPEN" in html_out
    assert "drawBassClef" in html_out

    data_match = re.search(r'<script id="score-data" type="application/json">(.*?)</script>', html_out, re.DOTALL)
    js_match = re.search(r'</script>\s*<script>(.*?)</script>\s*</body>', html_out, re.DOTALL)
    assert data_match and js_match

    harness = f"""
const SCORE_JSON = {json.dumps(data_match.group(1))};
const elements = new Map();
const bySelector = new Map();
function makeEl(id = "", attrs = {{}}) {{
  const el = {{
    id,
    value: id === "rng-bpm" ? "76" : (id === "sel-lang" ? "en" : "0"),
    checked: id === "chk-staff" || id === "chk-lyrics" || id === "chk-diagrams",
    textContent: "",
    _innerHTML: "",
    get innerHTML() {{ return this._innerHTML; }},
    set innerHTML(v) {{ this._innerHTML = v; if (v === "") this.children = []; }},
    title: "",
    style: {{}},
    disabled: false,
    attrs: {{ ...attrs }},
    classList: {{ add(){{}}, remove(){{}}, toggle(){{}} }},
    listeners: {{}},
    children: [],
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return this.attrs[k] ?? null; }},
    appendChild(c) {{ this.children.push(c); return c; }},
    querySelectorAll() {{ return []; }},
    click() {{}},
    addEventListener(ev, fn) {{ this.listeners[ev] = fn; }},
  }};
  if (id) elements.set(id, el);
  return el;
}}
for (const id of [
  "score-data", "sticky-toolbar", "sel-transpose", "sel-lang",
  "btn-tr-down", "btn-tr-up", "btn-oct-down", "btn-oct-up", "lbl-octave", "btn-tr-reset",
  "rng-bpm", "lbl-bpm", "chk-melody", "chk-chords", "chk-click", "chk-follow",
  "chk-staff", "chk-lyrics", "chk-diagrams", "chord-diagrams", "btn-play", "btn-stop",
  "btn-pdf", "pdf-label", "btn-print", "btn-xml", "play-icon", "play-label",
  "playback-status", "chord-summary", "hdr-subtitle", "hdr-key-badge", "hdr-credits",
  "roadmap-text", "footer-left", "footer-right", "systems-root", "section-nav", "btn-stage"
]) makeEl(id);
elements.get("score-data").textContent = SCORE_JSON;

const instBtns = [
  makeEl("", {{ "data-inst": "C", "data-semi": "0" }}),
  makeEl("", {{ "data-inst": "Bb", "data-semi": "2" }}),
  makeEl("", {{ "data-inst": "Eb", "data-semi": "-3" }}),
  makeEl("", {{ "data-inst": "F", "data-semi": "7" }}),
];
const clefBtns = [
  makeEl("", {{ "data-clef": "treble" }}),
  makeEl("", {{ "data-clef": "bass" }}),
];
bySelector.set(".inst-btn[data-inst]", instBtns);
bySelector.set(".clef-btn[data-clef]", clefBtns);

global.document = {{
  documentElement: {{ lang: "en" }},
  getElementById: (id) => elements.get(id) || null,
  querySelectorAll: (sel) => bySelector.get(sel) || [],
  createElement: () => makeEl(),
  createElementNS: () => makeEl(),
}};
global.window = {{}};
global.Blob = class {{ constructor(parts) {{ this.text = parts.join(""); }} }};
global.URL = {{ createObjectURL: (b) => {{ global.__lastBlob = b; return "blob:mock"; }}, revokeObjectURL() {{}} }};
global.document.body = {{ appendChild(){{}}, removeChild(){{}}, classList: {{ toggle(){{}} }} }};

{js_match.group(1)}

// 1. Test Language switch: EN -> zh-Hant -> zh-Hans
elements.get("sel-lang").listeners.change({{ target: {{ value: "zh-Hant" }} }});
const langHant = window.__any2scoreState().lang;
const pdfHant = elements.get("pdf-label").textContent;
elements.get("sel-lang").listeners.change({{ target: {{ value: "en" }} }});
const langEn = window.__any2scoreState().lang;
const pdfEn = elements.get("pdf-label").textContent;

// 2. Test Horn presets: Bb (+2), Eb (-3), F (+7)
instBtns[1].listeners.click();
const bbState = window.__any2scoreState();
instBtns[2].listeners.click();
const ebState = window.__any2scoreState();
instBtns[3].listeners.click();
const fState = window.__any2scoreState();

// 3. Test Bass Clef + MusicXML export
clefBtns[1].listeners.click();
const bassState = window.__any2scoreState();
elements.get("btn-xml").listeners.click();
const exportedXml = global.__lastBlob ? global.__lastBlob.text : "";

console.log(JSON.stringify({{
  langHant,
  pdfHant,
  langEn,
  pdfEn,
  bbSemi: bbState.transposeSemi,
  bbKey: bbState.currentKey.tonic,
  ebSemi: ebState.transposeSemi,
  ebKey: ebState.currentKey.tonic,
  fSemi: fState.transposeSemi,
  fKey: fState.currentKey.tonic,
  bassClef: bassState.currentClef,
  hasBassXmlClef: exportedXml.includes("<clef><sign>F</sign><line>4</line></clef>"),
  hasDiagHtml: elements.get("chord-diagrams").innerHTML.includes("Ukulele")
}}));
"""
    script_file = tmp_path / "verify_phase3c.mjs"
    script_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(["node", str(script_file)], check=False, capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f"Node failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    res = json.loads(proc.stdout.strip())
    assert res["langHant"] == "zh-Hant" and "下載 PDF" in res["pdfHant"]
    assert res["langEn"] == "en" and "Download PDF" in res["pdfEn"]
    assert res["bbSemi"] == 2 and res["bbKey"] == "A"
    assert res["ebSemi"] == -3 and res["ebKey"] == "E"
    assert res["fSemi"] == 7 and res["fKey"] == "D"
    assert res["bassClef"] == "bass"
    assert res["hasBassXmlClef"] is True
    assert res["hasDiagHtml"] is True


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
def test_html_renderer_collapsible_panels_and_every_system_time_signature(tmp_path: Path) -> None:
    """Verify Chord Summary & Diagrams are collapsible and EVERY system line draws its active time signature."""
    # Multi-system score with an uneven 2/4 bar switching back to 4/4 (like SAKURA!)
    score = ScoreSpec(
        title="Meter Shift Demo",
        key="C",
        time_signature="4/4",
        tempo=92,
        measures=[
            MeasureSpec(number=1, section="A", chords=[ChordEvent(beat=1, symbol="C")], notes=[NoteEvent(pitch="C4", duration=4)]),
            MeasureSpec(number=2, chords=[ChordEvent(beat=1, symbol="G")], notes=[NoteEvent(pitch="D4", duration=4)]),
            MeasureSpec(number=3, chords=[ChordEvent(beat=1, symbol="Am")], notes=[NoteEvent(pitch="E4", duration=4)]),
            MeasureSpec(number=4, time_signature="2/4", chords=[ChordEvent(beat=1, symbol="F")], notes=[NoteEvent(pitch="F4", duration=2)]),
            MeasureSpec(number=5, time_signature="4/4", section="B", system_break=True, chords=[ChordEvent(beat=1, symbol="G")], notes=[NoteEvent(pitch="G4", duration=4)]),
            MeasureSpec(number=6, chords=[ChordEvent(beat=1, symbol="C")], notes=[NoteEvent(pitch="C5", duration=4)]),
            MeasureSpec(number=7, time_signature="2/4", system_break=True, chords=[ChordEvent(beat=1, symbol="F")], notes=[NoteEvent(pitch="A4", duration=2)]),
            MeasureSpec(number=8, time_signature="4/4", barline="final", chords=[ChordEvent(beat=1, symbol="C")], notes=[NoteEvent(pitch="C5", duration=4)]),
        ],
    )
    assert validate_score(score).is_valid
    html_out = render_interactive_html(score)
    assert "btn-toggle-summary" in html_out
    assert "btn-toggle-diagrams" in html_out
    assert "card-collapsed" in html_out

    data_match = re.search(r'<script id="score-data" type="application/json">(.*?)</script>', html_out, re.DOTALL)
    js_match = re.search(r'</script>\s*<script>(.*?)</script>\s*</body>', html_out, re.DOTALL)
    assert data_match and js_match

    harness = f"""
const SCORE_JSON = {json.dumps(data_match.group(1))};
const elements = new Map();
function makeEl(id = "", tag = "div") {{
  const cls = new Set();
  const el = {{
    id,
    tag,
    value: id === "rng-bpm" ? "92" : (id === "sel-lang" ? "en" : "0"),
    checked: id === "chk-staff" || id === "chk-lyrics" || id === "chk-diagrams",
    textContent: "",
    _innerHTML: "",
    get innerHTML() {{ return this._innerHTML; }},
    set innerHTML(v) {{ this._innerHTML = v; if (v === "") this.children = []; }},
    title: "",
    style: {{}},
    disabled: false,
    attrs: {{}},
    classList: {{
      add(c) {{ cls.add(c); }},
      remove(c) {{ cls.delete(c); }},
      toggle(c, force) {{ if (force === undefined) {{ cls.has(c) ? cls.delete(c) : cls.add(c); }} else {{ force ? cls.add(c) : cls.delete(c); }} }},
      contains(c) {{ return cls.has(c); }},
    }},
    listeners: {{}},
    children: [],
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return this.attrs[k] ?? null; }},
    appendChild(c) {{ this.children.push(c); return c; }},
    querySelectorAll(sel) {{
      if (sel.includes("btn-toggle-summary") && this._sumToggle) return [this._sumToggle];
      if (sel.includes("btn-toggle-diagrams") && this._diagToggle) return [this._diagToggle];
      return [];
    }},
    addEventListener(ev, fn) {{ this.listeners[ev] = fn; }},
  }};
  if (id === "chord-summary") el._sumToggle = makeEl("btn-toggle-summary", "button");
  if (id === "chord-diagrams") el._diagToggle = makeEl("btn-toggle-diagrams", "button");
  if (id) elements.set(id, el);
  return el;
}}
for (const id of [
  "score-data", "sticky-toolbar", "sel-transpose", "sel-lang",
  "btn-tr-down", "btn-tr-up", "btn-oct-down", "btn-oct-up", "lbl-octave", "btn-tr-reset",
  "rng-bpm", "lbl-bpm", "chk-melody", "chk-chords", "chk-click", "chk-follow",
  "chk-staff", "chk-lyrics", "chk-diagrams", "chord-diagrams", "btn-play", "btn-stop",
  "btn-pdf", "pdf-label", "btn-print", "btn-xml", "play-icon", "play-label",
  "playback-status", "chord-summary", "hdr-subtitle", "hdr-key-badge", "hdr-credits",
  "roadmap-text", "footer-left", "footer-right", "systems-root", "section-nav", "btn-stage"
]) makeEl(id);
elements.get("score-data").textContent = SCORE_JSON;

global.document = {{
  documentElement: {{ lang: "en" }},
  getElementById: (id) => elements.get(id) || makeEl(id),
  querySelectorAll: () => [],
  createElement: (tag) => makeEl("", tag),
  createElementNS: (_ns, tag) => makeEl("", tag),
  body: {{ appendChild(){{}}, removeChild(){{}}, classList: {{ toggle(){{}} }} }},
}};
global.window = {{}};

{js_match.group(1)}

// Count time-signature numerals (font-size === "21") rendered in each system SVG
const root = elements.get("systems-root");
const perSystemTimeSigs = root.children
  .filter(w => w.children.length > 0 && w.children[0].tag === "svg")
  .map(w => {{
    const svg = w.children[0];
    const tsNums = svg.children.filter(n => n.tag === "text" && n.attrs["font-size"] === "21").map(n => n.textContent);
    const pairs = [];
    for (let i = 0; i < tsNums.length; i += 2) pairs.push(tsNums[i] + "/" + tsNums[i + 1]);
    return pairs;
  }});

// Toggle collapse on both Chord Progression Overview and Chord Diagrams
elements.get("chord-summary")._sumToggle.listeners.click();
elements.get("chord-diagrams")._diagToggle.listeners.click();
const afterCollapse = window.__any2scoreState();
const sumHasCollapsedClass = elements.get("chord-summary").classList.contains("card-collapsed");
const diagHasCollapsedClass = elements.get("chord-diagrams").classList.contains("card-collapsed");

console.log(JSON.stringify({{
  perSystemTimeSigs,
  summaryCollapsed: afterCollapse.summaryCollapsed,
  diagramsCollapsed: afterCollapse.diagramsCollapsed,
  sumHasCollapsedClass,
  diagHasCollapsedClass,
}}));
"""
    script_file = tmp_path / "verify_collapse_ts.mjs"
    script_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(["node", str(script_file)], check=False, capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f"Node failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    res = json.loads(proc.stdout.strip())
    # System 0 starts in 4/4 and has mid-line 2/4 at bar 4 -> ["4/4", "2/4"]
    # System 1 starts in 4/4 (bar 5) -> ["4/4"] (no duplicate!)
    # System 2 starts in 2/4 (bar 7) and switches mid-line to 4/4 (bar 8) -> ["2/4", "4/4"]
    assert res["perSystemTimeSigs"] == [["4/4", "2/4"], ["4/4"], ["2/4", "4/4"]]
    assert res["summaryCollapsed"] is True and res["sumHasCollapsedClass"] is True
    assert res["diagramsCollapsed"] is True and res["diagHasCollapsedClass"] is True


def test_mcp_import_score_and_direct_build(tmp_path: Path) -> None:
    orig = ScoreSpec.model_validate(json.loads(Path("examples/sample_leadsheet.json").read_text(encoding="utf-8")))
    xml_path = tmp_path / "in.musicxml"
    write_musicxml(orig, xml_path)

    imp = dispatch_tool_call(
        "any2score_import_score",
        {"input_path": str(xml_path), "output_json": str(tmp_path / "imp.json")},
    )
    assert imp["valid"] is True
    assert imp["measures"] == len(orig.measures)

    built = dispatch_tool_call(
        "any2score_build",
        {
            "score_json_path": str(xml_path),
            "output_path": str(tmp_path / "direct.html"),
            "pdf": False,
        },
    )
    assert Path(built["html_path"]).exists()
    assert built["auto_fixed_bars"] == []

    # Verify MCP surfaces auto_fixed_bars when auto_fix_beats=True repairs measures
    fixed_dsl = "Title: MCP Fix\nKey: 1=C\nTime: 4/4\nTempo: 90\n[Verse]\n[C] 1 2 3 4 | [G] 5 5 5 ||\n"
    parsed_mcp = dispatch_tool_call(
        "any2score_parse_jianpu",
        {
            "jianpu_text": fixed_dsl,
            "title": "MCP Fix",
            "output_json": str(tmp_path / "mcp_fix.json"),
            "auto_fix_beats": True,
        },
    )
    assert parsed_mcp["valid"] is True
    assert len(parsed_mcp["auto_fixed_bars"]) == 1
    assert "Bar 2:" in parsed_mcp["auto_fixed_bars"][0]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
def test_auto_fix_markers_rendered_and_toggled_in_html(tmp_path: Path) -> None:
    dsl = (
        "Title: AutoFix HTML Check\n"
        "Key: 1=C\n"
        "Time: 4/4\n"
        "Tempo: 96\n"
        "[Verse]\n"
        "[C] 1 2 3 4 | [Am] 6 5 3 | [F] 4 3 2 1 5 | [G] 5 - - - ||\n"
    )
    score = parse_jianpu_text(dsl, auto_fix_beats_flag=True)
    assert len(get_auto_fix_summary(score)) == 2

    html_out = render_interactive_html(score)
    assert 'id="autofix-banner"' in html_out
    assert "autofix-bar" in html_out

    data_match = re.search(r'<script id="score-data" type="application/json">(.*?)</script>', html_out, re.DOTALL)
    js_match = re.search(r'</script>\s*<script>(.*?)</script>\s*</body>', html_out, re.DOTALL)
    assert data_match and js_match

    harness = f"""
const SCORE_JSON = {json.dumps(data_match.group(1))};
const elements = new Map();
function makeEl(id = "", tag = "div") {{
  const cls = new Set();
  const el = {{
    id, tag,
    value: id === "rng-bpm" ? "96" : (id === "sel-lang" ? "en" : "0"),
    checked: id === "chk-staff" || id === "chk-lyrics",
    textContent: "",
    _innerHTML: "",
    get innerHTML() {{ return this._innerHTML; }},
    set innerHTML(v) {{ this._innerHTML = v; if (v === "") this.children = []; }},
    title: "",
    style: {{}},
    attrs: {{}},
    className: "",
    classList: {{
      add(c) {{ cls.add(c); }},
      remove(c) {{ cls.delete(c); }},
      toggle(c, f) {{ if (f === undefined) {{ cls.has(c) ? cls.delete(c) : cls.add(c); }} else if (f) cls.add(c); else cls.delete(c); }},
      contains(c) {{ return cls.has(c); }},
    }},
    listeners: {{}},
    children: [],
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return this.attrs[k] ?? null; }},
    appendChild(c) {{ this.children.push(c); return c; }},
    querySelectorAll() {{ return []; }},
    click() {{ if (this.listeners.click) this.listeners.click(); }},
    addEventListener(ev, fn) {{ this.listeners[ev] = fn; }},
  }};
  if (id) elements.set(id, el);
  return el;
}}
for (const id of [
  "score-data", "sel-lang", "rng-bpm", "lbl-bpm", "lbl-key", "lbl-oct", "lbl-status",
  "sticky-key-pill", "hdr-subtitle", "hdr-key-badge", "chk-staff", "chk-lyrics",
  "chk-diagrams", "chk-follow", "chk-autoscroll", "chk-melody", "chk-chords", "chk-metro",
  "chk-swing", "chk-loop", "inp-loop-a", "inp-loop-b", "chk-compact-pages", "btn-mscz",
  "btn-pdf", "pdf-label", "chord-summary", "chord-diagrams", "roadmap-text", "footer-left",
  "footer-right", "systems-root", "section-nav", "autofix-banner", "btn-stage"
]) makeEl(id);
elements.get("score-data").textContent = SCORE_JSON;

global.document = {{
  documentElement: {{ lang: "en" }},
  getElementById: (id) => elements.get(id) || makeEl(id),
  querySelectorAll: () => [],
  createElement: (tag) => makeEl("", tag),
  createElementNS: (_ns, tag) => makeEl("", tag),
  body: {{ appendChild(){{}}, removeChild(){{}}, classList: {{ toggle(){{}} }} }},
}};
global.window = {{}};

{js_match.group(1)}

function countSvgAutoFix() {{
  let rects = 0, badges = 0;
  for (const wrap of elements.get("systems-root").children) {{
    const svg = wrap.children[0];
    if (!svg) continue;
    for (const n of svg.children) {{
      if (n.tag === "rect" && String(n.attrs.class || "").includes("autofix-bar")) rects++;
      if (n.tag === "g" && String(n.attrs.class || "").includes("autofix-badge")) badges++;
    }}
  }}
  return {{ rects, badges }};
}}

const banner = elements.get("autofix-banner");
const initial = countSvgAutoFix();
const bannerVisible = banner.classList.contains("visible");
const pills = banner.children[1] ? banner.children[1].children.map(p => p.textContent) : [];
const detailBefore = banner.children[2] ? banner.children[2].textContent : "";

// Click the Hide markers toggle and ensure SVG marks disappear cleanly
const toggleBtn = banner.children[0].children[1];
toggleBtn.click();
const afterHide = countSvgAutoFix();

console.log(JSON.stringify({{ bannerVisible, pills, detailBefore, initial, afterHide }}));
"""
    script_file = tmp_path / "verify_autofix_html.mjs"
    script_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(["node", str(script_file)], check=False, capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f"Node failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    res = json.loads(proc.stdout.strip())
    assert res["bannerVisible"] is True
    assert res["pills"] == ["m.2 (+1)", "m.3 (-1)"]
    assert "padded +1 beat rest" in res["detailBefore"]
    assert "trimmed -1 excess" in res["detailBefore"]
    assert res["initial"] == {"rects": 2, "badges": 2}
    assert res["afterHide"] == {"rects": 0, "badges": 0}
