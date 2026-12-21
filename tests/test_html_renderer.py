"""Tests for interactive HTML5 sheet music renderer (Transpose, no Paper Mode, roadmap playback, exports)."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from any2score.html_renderer import prepare_html_payload, render_interactive_html
from any2score.schema import ScoreSpec
from any2score.sources.jianpu import parse_jianpu_text


def test_html_renderer_has_transpose_no_paper_mode_and_exports() -> None:
    score = parse_jianpu_text(Path("examples/jasmine_flower.jianpu.txt").read_text(encoding="utf-8"))
    html_out = render_interactive_html(score, mscz_bytes=b"fake-mscz-bytes")

    # Clean light/white theme: Paper Mode completely removed
    assert "paper-mode" not in html_out
    assert "Paper Mode" not in html_out
    assert "btn-paper" not in html_out

    # Fixed base key + Transpose + Octave controls + Sticky playback & follow toggle
    assert 'id="sticky-toolbar"' in html_out
    assert "position: sticky" in html_out
    assert 'id="chk-follow"' in html_out
    assert 'id="sel-transpose"' in html_out
    assert 'id="btn-tr-down"' in html_out
    assert 'id="btn-tr-up"' in html_out
    assert 'id="btn-oct-down"' in html_out
    assert 'id="btn-oct-up"' in html_out
    assert 'id="lbl-octave"' in html_out
    assert 'id="btn-tr-reset"' in html_out
    assert 'id="sel-key"' not in html_out

    # Download PDF + MuseScore (.musicxml + embedded .mscz)
    assert 'id="btn-pdf"' in html_out
    assert 'id="btn-xml"' in html_out
    assert 'id="btn-mscz"' in html_out

    # Sample-accurate Web Audio resume + monotonic clock
    assert "await ensureAudioRunning()" in html_out
    assert "nextBarAudioTime" in html_out


def test_html_payload_roadmap_and_pickup_beats() -> None:
    raw = json.loads(Path("examples/sample_leadsheet.json").read_text(encoding="utf-8"))
    score = ScoreSpec.model_validate(raw)
    payload = prepare_html_payload(score)

    assert payload["baseKey"]["canonical"] == "G"
    assert payload["bars"][0]["pickup"] is True
    assert payload["bars"][0]["beats"] == 1.0
    assert payload["bars"][1]["beats"] == 4.0
    assert payload["playbackSeq"][0]["id"] == 0
    assert payload["playbackSeq"][1]["id"] == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
def test_audio_scheduler_no_pickup_overlap_under_slow_resume(tmp_path: Path) -> None:
    """Execute the actual generated JS scheduler under a slow 250ms AudioContext.resume() and verify zero overlap."""
    raw = json.loads(Path("examples/sample_leadsheet.json").read_text(encoding="utf-8"))
    score = ScoreSpec.model_validate(raw)
    html_out = render_interactive_html(score)

    data_match = re.search(r'<script id="score-data" type="application/json">(.*?)</script>', html_out, re.DOTALL)
    js_match = re.search(r'</script>\s*<script>(.*?)</script>\s*</body>', html_out, re.DOTALL)
    assert data_match and js_match

    harness = f"""
const SCORE_JSON = {json.dumps(data_match.group(1))};
const elements = new Map();
function makeEl(id = "") {{
  const el = {{
    id,
    value: id === "rng-bpm" ? "126" : "0",
    checked: id !== "chk-click",
    textContent: "",
    innerHTML: "",
    style: {{}},
    disabled: false,
    classList: {{ add(){{}}, remove(){{}}, toggle(){{}} }},
    listeners: {{}},
    children: [],
    setAttribute(){{}},
    getAttribute(){{ return "jianpu"; }},
    appendChild(c) {{ this.children.push(c); return c; }},
    scrollIntoView(){{}},
    addEventListener(ev, fn) {{ this.listeners[ev] = fn; }},
  }};
  if (id) elements.set(id, el);
  return el;
}}
for (const id of [
  "score-data", "sticky-toolbar", "sel-transpose", "btn-tr-down", "btn-tr-up",
  "btn-oct-down", "btn-oct-up", "lbl-octave", "btn-tr-reset",
  "rng-bpm", "lbl-bpm", "chk-melody", "chk-chords", "chk-click", "chk-follow",
  "chk-staff", "chk-lyrics", "btn-play", "btn-stop", "btn-pdf", "btn-print", "btn-xml",
  "play-icon", "play-label", "playback-status", "chord-summary", "hdr-subtitle",
  "hdr-key-badge", "roadmap-text", "footer-left", "footer-right", "systems-root"
]) makeEl(id);
elements.get("score-data").textContent = SCORE_JSON;

global.document = {{
  getElementById: (id) => elements.get(id) || null,
  querySelectorAll: () => [],
  createElement: (tag) => makeEl(),
  createElementNS: (ns, tag) => makeEl(),
}};

const startedNotes = [];
class MockAudioContext {{
  constructor() {{
    this.state = "suspended";
    this._startWall = null;
  }}
  get currentTime() {{
    if (this.state !== "running" || this._startWall === null) return 0;
    return (Date.now() - this._startWall) / 1000;
  }}
  resume() {{
    // Simulate real macOS/Chrome 250ms hardware audio wakeup delay!
    return new Promise((resolve) => {{
      setTimeout(() => {{
        this.state = "running";
        this._startWall = Date.now();
        resolve();
      }}, 250);
    }});
  }}
  createGain() {{
    return {{
      gain: {{ value: 1, setValueAtTime(){{}}, linearRampToValueAtTime(){{}}, exponentialRampToValueAtTime(){{}}, cancelScheduledValues(){{}} }},
      connect(){{}}, disconnect(){{}},
    }};
  }}
  createBiquadFilter() {{
    return {{
      type: "",
      frequency: {{ setValueAtTime(){{}}, exponentialRampToValueAtTime(){{}} }},
      connect(){{}},
    }};
  }}
  createOscillator() {{
    const osc = {{
      type: "",
      frequency: {{ setValueAtTime(){{}} }},
      connect(){{}},
      start(t) {{ startedNotes.push(t); }},
      stop(){{}},
    }};
    return osc;
  }}
}}
global.window = {{ AudioContext: MockAudioContext }};

{js_match.group(1)}

(async () => {{
  // Also verify Octave +1 / -1 shifts melody state cleanly
  elements.get("btn-oct-up").listeners.click();
  const upState = window.__any2scoreState();
  elements.get("btn-oct-down").listeners.click();
  elements.get("btn-oct-down").listeners.click();
  const downState = window.__any2scoreState();
  elements.get("btn-tr-reset").listeners.click();

  elements.get("btn-play").listeners.click();
  await new Promise((r) => setTimeout(r, 950));
  const st = window.__any2scoreState();
  elements.get("btn-stop").listeners.click();
  console.log(JSON.stringify({{
    upOct: upState.octaveShift,
    upDStep: upState.currentKey.melodyDStep,
    downOct: downState.octaveShift,
    downDStep: downState.currentKey.melodyDStep,
    timeline: st.scheduledTimeline
  }}));
  process.exit(0);
}})();
"""
    script_file = tmp_path / "verify_audio.mjs"
    script_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(["node", str(script_file)], capture_output=True, text=True, check=True, timeout=15)
    result = json.loads(proc.stdout.strip())
    assert result["upOct"] == 1 and result["upDStep"] == 7
    assert result["downOct"] == -1 and result["downDStep"] == -7
    timeline = result["timeline"]
    assert len(timeline) >= 2, f"Expected >=2 scheduled bars, got {timeline}"
    bar0, bar1 = timeline[0], timeline[1]
    assert bar0["pickup"] is True and bar0["beats"] == 1.0
    assert bar1["pickup"] is False and bar1["beats"] == 4.0
    # Strict non-overlap invariant: Bar 1 MUST start at or after Bar 0 ends!
    assert bar1["startTime"] >= bar0["endTime"] - 1e-6, f"Overlap detected: {bar0} vs {bar1}"
    assert abs(bar1["startTime"] - bar0["endTime"]) < 0.05

