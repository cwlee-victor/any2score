"""Self-contained interactive HTML5 sheet music renderer (Vector SVG + Web Audio + Transpose + PDF/MusicXML/MSCZ export)."""

from __future__ import annotations

import base64
import html as html_lib
import json
import re
from fractions import Fraction
from pathlib import Path
from typing import Any

from any2score.compiler import decompose_duration
from any2score.schema import ScoreSpec
from any2score.theory import (
    STEP_TO_SEMITONE,
    parse_beat_offset,
    parse_chord,
    parse_duration,
    parse_key,
    parse_pitch,
    parse_time_signature,
)
from any2score.validator import validate_score

_LETTERS = ["C", "D", "E", "F", "G", "A", "B"]


def _safe_filename(title: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", title.strip()).strip("_")
    return cleaned or "any2score_sheet"


def _compute_system_groups(bars: list[dict[str, Any]]) -> list[list[int]]:
    """Group bar array indices cleanly into phrase-aligned systems (3-4 bars per line)."""
    groups: list[list[int]] = []
    cur: list[int] = []

    for idx, bar in enumerate(bars):
        # Honor explicit system breaks, volta starts, or major section breaks
        need_break = bool(cur) and (
            bool(bar.get("systemBreak"))
            or bool(bar.get("volta"))
            or (
                bool(bar.get("section"))
                and len([i for i in cur if not bars[i]["pickup"]]) >= 3
            )
        )
        if need_break:
            groups.append(cur)
            cur = []

        cur.append(idx)

        full_bars_in_cur = [i for i in cur if not bars[i]["pickup"]]
        avg_notes = (
            sum(len(bars[i]["notes"]) for i in full_bars_in_cur) / len(full_bars_in_cur)
            if full_bars_in_cur
            else 0
        )
        max_full = 3 if avg_notes >= 10 else 4

        # Break immediately after a repeatEnd or dsText bar if we already have >= 3 full bars
        should_end = len(full_bars_in_cur) >= max_full or (
            (bar.get("repeatEnd") or bar.get("dsText")) and len(full_bars_in_cur) >= 3
        )
        if should_end:
            groups.append(cur)
            cur = []

    if cur:
        groups.append(cur)
    return groups


def _build_playback_sequence(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build playback sequence honoring |: ... :|, volta endings (1./2./3.), and Segno / D.S."""
    has_repeats = any(b.get("repeatEnd") or b.get("dsText") for b in bars)
    if not has_repeats:
        seq: list[dict[str, Any]] = []
        cur_label = "Score"
        for idx, b in enumerate(bars):
            if b.get("section"):
                cur_label = b["section"]
            seq.append({"idx": idx, "id": b["id"], "label": cur_label, "pass": 1})
        return seq

    # General roadmap interpreter supporting repeatStart, repeatEnd, volta 1/2/3, segno, dsText
    repeat_start_idx = next((i for i, b in enumerate(bars) if b.get("repeatStart")), 0)
    segno_idx = next((i for i, b in enumerate(bars) if b.get("segno")), repeat_start_idx)

    # Map volta number -> (start_idx, span)
    volta_starts: dict[int, tuple[int, int]] = {}
    for i, b in enumerate(bars):
        if b.get("voltaNum") is not None:
            volta_starts[int(b["voltaNum"])] = (i, int(b.get("voltaSpan") or 1))

    seq = []
    idx = 0
    pass_num = 1
    cur_label = "Intro"
    guard = 0
    max_steps = len(bars) * 6

    while 0 <= idx < len(bars) and guard < max_steps:
        guard += 1
        b = bars[idx]
        if b.get("section"):
            cur_label = b["section"]

        # If entering volta 1 on pass > 1, jump to the matching volta for current pass_num
        if b.get("voltaNum") == 1 and pass_num > 1 and pass_num in volta_starts:
            idx = volta_starts[pass_num][0]
            b = bars[idx]
            if b.get("section"):
                cur_label = b["section"]

        label = f"{cur_label}" + (f" (Pass {pass_num})" if pass_num > 1 and not b.get("volta") else "")
        seq.append({"idx": idx, "id": b["id"], "label": label, "pass": pass_num})

        if b.get("repeatEnd") and pass_num == 1:
            pass_num += 1
            idx = repeat_start_idx
            continue

        if b.get("dsText") and pass_num < 3 and segno_idx < idx:
            pass_num += 1
            idx = segno_idx
            continue

        idx += 1

    return seq


def _build_chord_summary(bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Summarize chord progressions grouped by section for the quick-reference panel."""
    sections: list[dict[str, Any]] = []
    cur_name = "Progression"
    cur_chords: list[str] = []

    def flush() -> None:
        if cur_chords:
            sections.append({"name": cur_name, "chords": cur_chords[:16]})

    for b in bars:
        sec = b.get("section")
        if sec:
            flush()
            cur_name = sec
            cur_chords = []
        bar_chords = [ch["c"] for ch in b.get("chords", [])]
        if bar_chords:
            cur_chords.append(" → ".join(bar_chords))
    flush()

    # Deduplicate identical progressions & keep up to 4 concise rows
    dedup: list[dict[str, Any]] = []
    seen_sigs: set[str] = set()
    for s in sections:
        sig = "|".join(s["chords"])
        if sig in seen_sigs:
            continue
        seen_sigs.add(sig)
        dedup.append(s)
        if len(dedup) >= 4:
            break
    return dedup


def prepare_html_payload(
    score: ScoreSpec,
    mscz_bytes: bytes | None = None,
    strict: bool = True,
) -> dict[str, Any]:
    """Convert a ScoreSpec into the compact JSON payload consumed by the interactive HTML viewer."""
    if strict:
        val = validate_score(score)
        if not val.is_valid:
            raise ValueError(
                "Score validation failed before HTML rendering:\n" + val.format_report()
            )

    base_key = parse_key(score.key)
    tonic_step = base_key.tonic[0]
    tonic_alter = 1 if "#" in base_key.tonic else (-1 if "b" in base_key.tonic else 0)
    tonic_pc = (STEP_TO_SEMITONE[tonic_step] + tonic_alter) % 12

    rel_major = parse_key(base_key.relative_major_tonic)
    rel_step = rel_major.tonic[0]
    rel_alter = 1 if "#" in rel_major.tonic else (-1 if "b" in rel_major.tonic else 0)
    rel_pc = (STEP_TO_SEMITONE[rel_step] + rel_alter) % 12

    ts_info = parse_time_signature(score.time_signature)

    bars_out: list[dict[str, Any]] = []
    next_num = 0 if (score.measures and score.measures[0].pickup) else 1
    current_ts = ts_info
    current_key = base_key

    for m_idx, measure in enumerate(score.measures):
        m_num = measure.number if measure.number is not None else next_num
        next_num = m_num + 1

        time_change: dict[str, int] | None = None
        if measure.time_signature:
            new_ts = parse_time_signature(measure.time_signature)
            if (new_ts.beats, new_ts.beat_type) != (current_ts.beats, current_ts.beat_type):
                time_change = {"beats": new_ts.beats, "beatType": new_ts.beat_type}
            current_ts = new_ts

        key_change: dict[str, Any] | None = None
        if measure.key:
            new_key = parse_key(measure.key)
            if new_key.canonical != current_key.canonical:
                nk_step = new_key.tonic[0]
                nk_alt = 1 if "#" in new_key.tonic else (-1 if "b" in new_key.tonic else 0)
                nk_pc = (STEP_TO_SEMITONE[nk_step] + nk_alt) % 12
                key_change = {
                    "canonical": new_key.canonical,
                    "tonic": new_key.tonic,
                    "mode": new_key.mode,
                    "fifths": new_key.fifths,
                    "tonicLetterIdx": _LETTERS.index(nk_step),
                    "tonicAlter": nk_alt,
                    "tonicPc": nk_pc,
                }
            current_key = new_key

        chords_out = [
            {
                "b": float(parse_beat_offset(ce.beat)),
                "c": parse_chord(ce.symbol).canonical,
            }
            for ce in measure.chords
        ]

        notes_out: list[dict[str, Any]] = []
        total_beats = Fraction(0, 1)

        for ne in measure.notes:
            dur = parse_duration(ne.duration)
            total_beats += dur
            chunks = decompose_duration(dur)

            verse_list: list[str] = []
            if ne.lyrics:
                verse_list = [s or "" for s in ne.lyrics]
            elif ne.lyric is not None:
                verse_list = [ne.lyric]

            for c_idx, chunk in enumerate(chunks):
                is_first = c_idx == 0
                is_last = c_idx == len(chunks) - 1
                tie_stop = (is_first and ne.tie in {"stop", "continue"}) or (not is_first)
                tie_start = (is_last and ne.tie in {"start", "continue"}) or (not is_last)
                if ne.is_rest or ne.is_slash:
                    tie_stop = False
                    tie_start = False

                pitch_str: str | None = None
                if not ne.is_rest and not ne.is_slash and ne.pitch:
                    pitch_str = parse_pitch(ne.pitch).to_str()

                l1 = verse_list[0] if (is_first and len(verse_list) >= 1) else ""
                l2 = verse_list[1] if (is_first and len(verse_list) >= 2) else ""

                notes_out.append(
                    {
                        "p": pitch_str,
                        "slash": ne.is_slash,
                        "d": float(chunk.duration),
                        "num": chunk.duration.numerator,
                        "den": chunk.duration.denominator,
                        "type": chunk.note_type,
                        "dots": chunk.dots,
                        "trip": chunk.is_triplet,
                        "ts": tie_start,
                        "te": tie_stop,
                        "l1": l1,
                        "l2": l2,
                    }
                )

        bars_out.append(
            {
                "idx": m_idx,
                "id": m_num,
                "pickup": measure.pickup,
                "beats": float(total_beats),
                "capacity": float(current_ts.quarter_capacity),
                "tsBeats": current_ts.beats,
                "tsBeatType": current_ts.beat_type,
                "keyChange": key_change,
                "timeChange": time_change,
                "section": measure.section,
                "repeatStart": measure.repeat_start,
                "repeatEnd": measure.repeat_end,
                "volta": f"{measure.ending}." if measure.ending is not None else None,
                "voltaNum": measure.ending,
                "voltaSpan": measure.ending_span or 1,
                "segno": measure.segno,
                "dsText": measure.ds_text,
                "cue": measure.cue,
                "rit": measure.rit,
                "lyricTags": measure.lyric_tags,
                "systemBreak": measure.system_break,
                "autoFix": measure.auto_fix_note,
                "barline": "final" if (measure.barline == "final" or (m_idx == len(score.measures) - 1 and not measure.repeat_end)) else measure.barline,
                "chords": chords_out,
                "notes": notes_out,
            }
        )

    system_groups = _compute_system_groups(bars_out)
    playback_seq = _build_playback_sequence(bars_out)
    chord_summary = _build_chord_summary(bars_out)

    # Auto form summary if not explicitly supplied
    form_summary = score.form_summary
    if not form_summary:
        sec_names = [b["section"] for b in bars_out if b.get("section")]
        form_summary = " → ".join(sec_names) if sec_names else f"{len(bars_out)} measures"

    return {
        "title": score.title,
        "subtitle": score.subtitle or "",
        "composer": score.composer or "",
        "lyricist": score.lyricist or "",
        "arranger": score.arranger or "any2score",
        "capo": score.capo,
        "melodyMode": score.melody_mode,
        "fileSlug": _safe_filename(score.title),
        "baseKey": {
            "canonical": base_key.canonical,
            "tonic": base_key.tonic,
            "mode": base_key.mode,
            "fifths": base_key.fifths,
            "tonicLetterIdx": _LETTERS.index(tonic_step),
            "tonicAlter": tonic_alter,
            "tonicPc": tonic_pc,
            "relMajorPc": rel_pc,
            "relMajorLetterIdx": _LETTERS.index(rel_step),
        },
        "timeSignature": {
            "beats": ts_info.beats,
            "beatType": ts_info.beat_type,
            "capacity": float(ts_info.quarter_capacity),
            "canonical": ts_info.canonical,
        },
        "tempo": score.tempo,
        "formSummary": form_summary,
        "footerNote": score.footer_note or "",
        "chordSummary": chord_summary,
        "bars": bars_out,
        "systemGroups": system_groups,
        "playbackSeq": playback_seq,
        "embeddedMsczB64": base64.b64encode(mscz_bytes).decode("ascii") if mscz_bytes else None,
    }


def render_interactive_html(
    score: ScoreSpec,
    mscz_bytes: bytes | None = None,
    strict: bool = True,
) -> str:
    """Render a complete, zero-CDN interactive HTML5 sheet music application for a ScoreSpec."""
    payload = prepare_html_payload(score=score, mscz_bytes=mscz_bytes, strict=strict)
    json_blob = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    page_title = html_lib.escape(f"{score.title} — {payload['baseKey']['canonical']} Sheet Music")
    h1_title = html_lib.escape(score.title)

    credits_parts: list[str] = []
    if score.composer:
        credits_parts.append(f"Music: {score.composer}")
    if score.lyricist:
        credits_parts.append(f"Lyrics: {score.lyricist}")
    if score.capo:
        credits_parts.append(f"Capo {score.capo}")
    credits_html = html_lib.escape(" · ".join(credits_parts))

    bpm = score.tempo
    bpm_min = max(40, int(bpm * 0.55))
    bpm_max = min(220, max(bpm + 40, int(bpm * 1.45)))

    mscz_btn_html = (
        '          <button id="btn-mscz" class="btn btn-secondary" '
        'data-i18n-title="msczTip" title="Download native MuseScore 4 file (.mscz)">.mscz</button>\n'
        if mscz_bytes
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{page_title}</title>
  <style>
    :root {{
      --bg: #f8fafc;
      --card: #ffffff;
      --fg: #0f172a;
      --muted: #64748b;
      --border: #e2e8f0;
      --primary: #1d4ed8;
      --primary-hover: #1e40af;
      --primary-fg: #ffffff;
      --secondary: #f1f5f9;
      --secondary-hover: #e2e8f0;
      --secondary-fg: #0f172a;
      --score-ink: #0f172a;
      --score-staff: #64748b;
      --score-chord: #1d4ed8;
      --score-muted: #64748b;
      --score-highlight: rgba(29, 78, 216, 0.12);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 0;
      background: var(--bg);
      color: var(--fg);
      font-family: "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      -webkit-font-smoothing: antialiased;
    }}
    .page-shell {{
      max-width: 1060px;
      margin: 0 auto;
      padding: 18px 16px 36px;
      display: flex;
      flex-direction: column;
      gap: 14px;
    }}
    .card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
    }}
    .sticky-player {{
      position: sticky;
      top: 8px;
      z-index: 40;
      padding: 8px 12px;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 6px 10px;
      background: rgba(255, 255, 255, 0.96);
      backdrop-filter: blur(10px);
      -webkit-backdrop-filter: blur(10px);
      box-shadow: 0 4px 16px rgba(15, 23, 42, 0.08);
    }}
    .sticky-player .group {{ gap: 6px; }}
    .toolbar {{
      padding: 12px 15px;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }}
    .toolbar-row {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 10px 14px;
    }}
    .toolbar-row + .toolbar-row {{
      padding-top: 11px;
      border-top: 1px solid var(--border);
    }}
    .group {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
    }}
    .divider {{
      width: 1px;
      height: 20px;
      background: var(--border);
      margin: 0 2px;
    }}
    .btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      height: 32px;
      padding: 0 12px;
      border-radius: 8px;
      font-size: 12px;
      font-weight: 600;
      border: 1px solid transparent;
      cursor: pointer;
      transition: background 120ms ease, opacity 120ms ease, border-color 120ms ease;
      white-space: nowrap;
    }}
    .btn:disabled {{ opacity: 0.55; cursor: not-allowed; }}
    .btn-primary {{
      background: var(--primary);
      color: var(--primary-fg);
    }}
    .btn-primary:hover:not(:disabled) {{ background: var(--primary-hover); }}
    .btn-secondary {{
      background: var(--secondary);
      color: var(--secondary-fg);
      border-color: var(--border);
    }}
    .btn-secondary:hover:not(:disabled) {{ background: var(--secondary-hover); }}
    .btn-icon {{
      width: 28px;
      height: 30px;
      padding: 0;
      font-size: 14px;
      font-weight: 700;
    }}
    .btn-ghost {{
      height: 28px;
      padding: 0 8px;
      background: transparent;
      color: var(--primary);
      border: 1px solid transparent;
      font-size: 11px;
    }}
    .btn-ghost:hover {{ background: var(--score-highlight); }}
    .status-pill {{
      font-size: 12px;
      color: var(--muted);
      font-weight: 500;
      padding-left: 6px;
    }}
    .status-pill strong {{ color: var(--fg); }}
    .transpose-box {{
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 2px 6px;
      border-radius: 9px;
      background: var(--bg);
      border: 1px solid var(--border);
      font-size: 12px;
    }}
    .transpose-label {{
      color: var(--muted);
      font-weight: 600;
      padding: 0 4px;
    }}
    .octave-val {{
      min-width: 34px;
      text-align: center;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-weight: 700;
      font-size: 12px;
      color: var(--fg);
    }}
    select.sel {{
      height: 28px;
      padding: 0 8px;
      border-radius: 6px;
      border: 1px solid var(--border);
      background: var(--card);
      color: var(--fg);
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
    }}
    .chk-pill {{
      display: inline-flex;
      align-items: center;
      gap: 5px;
      height: 30px;
      padding: 0 10px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--card);
      font-size: 12px;
      font-weight: 500;
      color: var(--fg);
      cursor: pointer;
      user-select: none;
    }}
    .chk-plain {{
      display: inline-flex;
      align-items: center;
      gap: 5px;
      font-size: 12px;
      color: var(--muted);
      cursor: pointer;
      user-select: none;
    }}
    .chk-pill input, .chk-plain input {{ accent-color: var(--primary); cursor: pointer; }}
    .bpm-wrap {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      font-size: 12px;
      color: var(--muted);
    }}
    .bpm-wrap input[type="range"] {{
      width: 72px;
      accent-color: var(--primary);
      cursor: pointer;
    }}
    .bpm-val {{
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-weight: 700;
      color: var(--fg);
      min-width: 52px;
    }}
    .seg-group {{
      display: inline-flex;
      border-radius: 8px;
      border: 1px solid var(--border);
      overflow: hidden;
    }}
    .seg-btn {{
      height: 30px;
      padding: 0 10px;
      border: none;
      background: var(--card);
      color: var(--muted);
      font-size: 12px;
      font-weight: 500;
      cursor: pointer;
    }}
    .seg-btn + .seg-btn {{ border-left: 1px solid var(--border); }}
    .seg-btn.active {{
      background: var(--primary);
      color: var(--primary-fg);
      font-weight: 600;
    }}

    .loop-box {{
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 2px 7px;
      border-radius: 8px;
      background: var(--bg);
      border: 1px solid var(--border);
      font-size: 11.5px;
      color: var(--muted);
    }}
    .loop-inp {{
      width: 46px;
      height: 22px;
      padding: 0 3px;
      border-radius: 5px;
      border: 1px solid var(--border);
      background: var(--card);
      color: var(--fg);
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 11.5px;
      font-weight: 600;
      text-align: center;
    }}
    .measure-hit.loop-in {{
      fill: rgba(29, 78, 216, 0.05);
    }}
    .chord-diagrams-card {{
      padding: 12px 16px;
      font-size: 12px;
      display: none;
    }}
    .chord-diagrams-card.open {{
      display: block;
    }}
    .chord-diagrams-grid {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin-top: 8px;
    }}
    .chord-diag-item {{
      border: 1px solid var(--border);
      border-radius: 10px;
      background: var(--bg);
      padding: 6px 8px 4px;
      display: flex;
      flex-direction: column;
      align-items: center;
      min-width: 82px;
    }}
    .chord-diag-name {{
      font-size: 12px;
      font-weight: 700;
      color: var(--score-chord);
      margin-bottom: 2px;
    }}
    /* Chord summary card */
    .chord-summary {{
      padding: 12px 16px;
      font-size: 12px;
    }}
    .chord-summary-head {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding-bottom: 8px;
      margin-bottom: 8px;
      border-bottom: 1px solid var(--border);
    }}
    .card-collapsed .chord-summary-head {{
      padding-bottom: 0;
      margin-bottom: 0;
      border-bottom: none;
    }}
    .card-collapsed .chord-summary-grid,
    .card-collapsed .chord-diagrams-grid {{
      display: none;
    }}
    .btn-collapse {{
      display: inline-flex;
      align-items: center;
      gap: 4px;
      height: 24px;
      padding: 0 8px;
      border-radius: 6px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--muted);
      font-size: 11.5px;
      font-weight: 600;
      cursor: pointer;
      transition: background 120ms ease, color 120ms ease;
    }}
    .btn-collapse:hover {{
      background: var(--secondary-hover);
      color: var(--fg);
    }}
    .collapsible-title {{
      cursor: pointer;
      user-select: none;
    }}
    .collapsible-title:hover {{
      color: var(--primary) !important;
    }}
    .chord-summary-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
      gap: 6px 18px;
    }}
    .chord-prog-line {{
      line-height: 1.5;
    }}
    .chord-prog-name {{
      font-weight: 600;
      color: var(--muted);
      margin-right: 6px;
    }}
    .chord-prog-val {{
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-weight: 700;
      color: var(--score-chord);
    }}

    /* Score surface (always clean crisp white) */
    .score-surface {{
      padding: 26px 28px 28px;
      background: #ffffff;
    }}
    .score-header {{
      text-align: center;
      padding-bottom: 14px;
      margin-bottom: 14px;
      border-bottom: 1px solid var(--border);
    }}
    .score-header h1 {{
      margin: 0;
      font-size: 28px;
      font-weight: 800;
      letter-spacing: -0.02em;
      color: var(--score-ink);
    }}
    .score-subtitle {{
      margin: 5px 0 0;
      font-size: 13px;
      color: var(--score-muted);
    }}
    .score-meta {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      margin-top: 12px;
      font-size: 12px;
      color: var(--score-muted);
    }}
    .key-badge {{
      font-weight: 700;
      color: var(--score-chord);
    }}
    .roadmap-bar {{
      margin-bottom: 14px;
      padding: 8px 12px;
      border-radius: 9px;
      background: var(--score-highlight);
      color: var(--score-ink);
      font-size: 12px;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
    }}
    .systems-root {{
      display: flex;
      flex-direction: column;
      gap: 6px;
      overflow-x: auto;
    }}
    .system-wrap {{ width: 100%; }}
    .system-svg {{
      width: 100%;
      min-width: 680px;
      height: auto;
      display: block;
      user-select: none;
    }}
    .score-footer {{
      margin-top: 20px;
      padding-top: 12px;
      border-top: 1px solid var(--border);
      font-size: 12px;
      color: var(--score-muted);
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
    }}

    /* SVG typography & interactive highlight */
    .measure-hit {{
      cursor: pointer;
      fill: transparent;
      transition: fill 110ms ease;
    }}
    .measure-hit:hover {{ fill: var(--score-highlight); }}
    .measure-hit.active-bar {{ fill: var(--score-highlight); }}
    .measure-hit.autofix-bar {{
      fill: rgba(245, 158, 11, 0.14);
      stroke: rgba(217, 119, 6, 0.58);
      stroke-width: 1.25;
      stroke-dasharray: 4 2;
    }}
    .measure-hit.autofix-bar:hover {{ fill: rgba(245, 158, 11, 0.24); }}
    .measure-hit.autofix-bar.active-bar {{
      fill: rgba(245, 158, 11, 0.28);
      stroke: #b45309;
      stroke-width: 1.75;
      stroke-dasharray: none;
    }}
    .autofix-badge {{ cursor: pointer; }}
    .autofix-badge-bg {{ fill: #fef3c7; stroke: #f59e0b; stroke-width: 0.9; }}
    .autofix-badge-text {{
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-weight: 700;
      fill: #92400e;
    }}
    .autofix-banner {{
      display: none;
      flex-direction: column;
      gap: 7px;
      padding: 10px 14px;
      border: 1px solid #fcd34d;
      background: #fffbeb;
      color: #92400e;
      font-size: 12.5px;
    }}
    .autofix-banner.visible {{ display: flex; }}
    .autofix-head {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
    }}
    .autofix-title {{
      font-weight: 700;
      display: inline-flex;
      align-items: center;
      gap: 6px;
    }}
    .autofix-pills {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 6px;
    }}
    .autofix-pill {{
      height: 25px;
      padding: 0 9px;
      border-radius: 999px;
      border: 1px solid #f59e0b;
      background: #ffffff;
      color: #92400e;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 11.5px;
      font-weight: 700;
      cursor: pointer;
      transition: background 120ms ease, color 120ms ease, border-color 120ms ease;
    }}
    .autofix-pill:hover, .autofix-pill.active {{
      background: #d97706;
      color: #ffffff;
      border-color: #d97706;
    }}
    .autofix-toggle {{
      height: 26px;
      padding: 0 10px;
      border-radius: 7px;
      border: 1px solid #f59e0b;
      background: #ffffff;
      color: #92400e;
      font-size: 11.5px;
      font-weight: 600;
      cursor: pointer;
    }}
    .autofix-toggle:hover {{ background: #fef3c7; }}
    .autofix-detail {{
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 11.5px;
      color: #78350f;
      background: rgba(254, 243, 199, 0.72);
      border-radius: 6px;
      padding: 5px 9px;
      line-height: 1.45;
    }}
    .chord-text {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
      font-weight: 700;
      fill: var(--score-chord);
    }}
    .rehearsal-text {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      font-weight: 700;
      fill: var(--score-ink);
    }}
    .helper-text {{
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      fill: var(--score-muted);
    }}
    .cue-text {{
      font-family: "PingFang TC", "Noto Sans TC", sans-serif;
      fill: var(--score-muted);
    }}
    .lyric-text {{
      font-family: "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", sans-serif;
      font-weight: 500;
      fill: var(--score-ink);
    }}
    .jianpu-main {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      font-weight: 700;
      fill: var(--score-ink);
    }}
    .note-main {{
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-weight: 700;
      fill: var(--score-ink);
    }}
    .lyric-prefix {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      font-weight: 700;
      fill: var(--score-chord);
    }}
    .barnum-text {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      fill: var(--score-muted);
    }}

    /* Musician Section Quick-Jump & Page-Turning UI */
    .section-nav {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 6px;
      padding: 8px 14px;
      font-size: 12px;
    }}
    .section-nav-label {{
      color: var(--muted);
      font-weight: 600;
      margin-right: 2px;
    }}
    .sec-pill {{
      height: 26px;
      padding: 0 10px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--fg);
      font-size: 11.5px;
      font-weight: 600;
      cursor: pointer;
      transition: all 120ms ease;
    }}
    .sec-pill:hover {{
      border-color: var(--primary);
      color: var(--primary);
      background: var(--score-highlight);
    }}
    .sec-pill.active {{
      background: var(--primary);
      border-color: var(--primary);
      color: var(--primary-fg);
    }}
    .sticky-page-ctl {{
      display: none;
      align-items: center;
      gap: 4px;
      padding: 2px 6px;
      border-radius: 8px;
      background: var(--bg);
      border: 1px solid var(--border);
      font-size: 11.5px;
      font-weight: 700;
      color: var(--fg);
    }}
    .sticky-page-ctl.visible {{ display: inline-flex; }}
    .sticky-key-pill {{
      display: none;
      padding: 3px 9px;
      border-radius: 999px;
      background: var(--score-highlight);
      color: var(--primary);
      font-size: 12px;
      font-weight: 700;
    }}
    body.stage-mode .sticky-key-pill {{ display: inline-flex; }}
    body.stage-mode .page-shell {{
      max-width: 100%;
      padding: 6px 14px 20px;
      gap: 8px;
    }}
    body.stage-mode .toolbar,
    body.stage-mode #chord-summary,
    body.stage-mode #autofix-banner,
    body.stage-mode .autofix-badge,
    body.stage-mode .score-footer {{
      display: none !important;
    }}
    body.stage-mode .measure-hit.autofix-bar {{
      fill: transparent !important;
      stroke: none !important;
    }}
    body.stage-mode .score-header {{
      padding-bottom: 6px;
      margin-bottom: 8px;
    }}
    body.stage-mode .score-header h1 {{ font-size: 20px; }}
    body.stage-mode .score-subtitle,
    body.stage-mode .roadmap-bar {{ display: none; }}
    body.stage-mode .score-surface {{ padding: 14px 18px 18px; }}
    .btn-stage-active {{
      background: #0f172a !important;
      color: #ffffff !important;
      border-color: #0f172a !important;
    }}
    .score-stage-wrap {{
      position: relative;
    }}
    .page-tap-zone {{
      display: none;
      position: absolute;
      top: 0;
      bottom: 0;
      width: 9%;
      min-width: 44px;
      max-width: 84px;
      z-index: 10;
      align-items: center;
      justify-content: center;
      cursor: pointer;
      color: var(--primary);
      font-size: 30px;
      font-weight: 700;
      user-select: none;
      border-radius: 10px;
      transition: background 140ms ease, opacity 140ms ease;
      opacity: 0.22;
    }}
    .page-tap-zone:hover {{
      opacity: 0.92;
      background: rgba(29, 78, 216, 0.08);
    }}
    .page-tap-prev {{ left: -8px; }}
    .page-tap-next {{ right: -8px; }}
    .score-stage-wrap.paged-active .page-tap-zone {{ display: flex; }}
    .page-tap-zone.disabled {{ opacity: 0.05; pointer-events: none; }}

    .page-hidden {{ display: none !important; }}
    .page-break-hint {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      margin: 10px 0 6px;
      padding: 5px 12px;
      border-top: 1.5px dashed #cbd5e1;
      border-bottom: 1px solid #f1f5f9;
      background: #f8fafc;
      border-radius: 6px;
      font-size: 11.5px;
      color: var(--muted);
    }}
    .page-break-hint strong {{ color: var(--primary); }}
    .systems-root.view-spread {{
      display: grid;
      grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
      gap: 18px;
      overflow-x: visible;
    }}
    .spread-col {{
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px 12px 10px;
      background: #ffffff;
      display: flex;
      flex-direction: column;
      gap: 4px;
      min-width: 0;
    }}
    .spread-col .system-svg {{
      min-width: 0 !important;
      width: 100%;
    }}
    .spread-col-head {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 11px;
      font-weight: 700;
      color: var(--muted);
      padding-bottom: 6px;
      margin-bottom: 4px;
      border-bottom: 1px solid var(--border);
    }}
    .turn-cue-banner {{
      display: none;
      margin-top: 10px;
      padding: 9px 14px;
      border-radius: 10px;
      border: 1px solid #bfdbfe;
      background: #eff6ff;
      color: #1e3a8a;
      font-size: 12.5px;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      cursor: pointer;
      transition: background 120ms ease;
    }}
    .turn-cue-banner:hover {{ background: #dbeafe; }}
    .turn-cue-banner.visible {{ display: flex; }}
    .turn-cue-badge {{
      display: inline-block;
      padding: 2px 7px;
      border-radius: 6px;
      background: #1d4ed8;
      color: #ffffff;
      font-size: 11px;
      font-weight: 700;
      margin-right: 6px;
      letter-spacing: 0.03em;
    }}
    .turn-cue-chords {{
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-weight: 700;
      color: #1d4ed8;
    }}
    .page-nav-bar {{
      display: none;
      margin-top: 12px;
      padding-top: 10px;
      border-top: 1px solid var(--border);
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      flex-wrap: wrap;
    }}
    .page-nav-bar.visible {{ display: flex; }}
    .page-nav-info {{
      font-size: 13px;
      font-weight: 700;
      color: var(--fg);
      display: flex;
      align-items: center;
      gap: 8px;
    }}
    .page-nav-hint {{
      font-size: 11px;
      font-weight: 500;
      color: var(--muted);
    }}

    @media (max-width: 980px) {{
      .systems-root.view-spread {{
        grid-template-columns: 1fr;
      }}
    }}
    @media (max-width: 640px) {{
      .score-surface {{ padding: 16px 12px 20px; }}
      .score-header h1 {{ font-size: 22px; }}
    }}

    @page {{
      size: A4 portrait;
      margin: 10mm 11mm;
    }}
    @media print {{
      body {{ background: #ffffff !important; color: #000000 !important; -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
      .no-print {{ display: none !important; }}
      .page-hidden {{ display: block !important; }}
      .page-shell {{ max-width: none; padding: 0; gap: 0; }}
      .card, .score-surface {{
        border: none !important;
        box-shadow: none !important;
        padding: 0 !important;
        background: #ffffff !important;
        --score-ink: #000000;
        --score-staff: #333333;
        --score-chord: #1d4ed8;
        --score-muted: #444444;
        --score-highlight: transparent;
      }}
      #chord-diagrams.open {{
        display: block !important;
        margin-bottom: 10px;
        break-inside: avoid;
      }}
      .systems-root.view-spread {{ display: flex !important; flex-direction: column !important; }}
      .spread-col {{ border: none !important; padding: 0 !important; }}
      .spread-col-head, .page-tap-zone, .page-nav-bar, .turn-cue-banner, #autofix-banner, .autofix-badge {{ display: none !important; }}
      .measure-hit.autofix-bar {{ fill: transparent !important; stroke: none !important; }}
      .page-break-hint {{
        break-before: page;
        page-break-before: always;
        border: none;
        border-bottom: 1px solid #cbd5e1;
        background: transparent;
        margin: 0 0 8px 0;
        padding: 0 0 4px 0;
        font-size: 10.5px;
      }}
      .system-wrap {{
        break-inside: avoid;
        page-break-inside: avoid;
      }}
    }}
  </style>
</head>
<body>
  <div class="page-shell">

    <!-- Compact Single-Row Sticky Playback Bar (always 1-click Pause/Stop!) -->
    <div id="sticky-toolbar" class="no-print card sticky-player">
      <div class="group">
        <button id="btn-play" class="btn btn-primary" data-i18n-title="playTip" title="Play / Pause (Space)">
          <span id="play-icon">&#9654;</span>
          <span id="play-label">Play</span>
        </button>
        <button id="btn-stop" class="btn btn-secondary" data-i18n-title="stopTip" title="Stop and rewind (Esc)">Stop</button>
        <label class="chk-plain" data-i18n-title="followTip" title="Auto-scroll / flip pages to follow the active measure">
          <input id="chk-follow" type="checkbox" checked />
          <span data-i18n="follow">Follow</span>
        </label>
        <label class="chk-plain" data-i18n-title="autoScrollTip" title="Hands-free BPM auto-scroll without audio playback">
          <input id="chk-autoscroll" type="checkbox" />
          <span data-i18n="autoscroll">Auto</span>
        </label>
        <span class="divider"></span>
        <span class="status-pill"><strong id="playback-status">Ready</strong></span>
        <span id="sticky-key-pill" class="sticky-key-pill"></span>
        <div id="sticky-page-ctl" class="sticky-page-ctl" data-i18n-title="pageCtlTip" title="Turn pages (Arrow keys or Bluetooth foot pedal PgUp/PgDn)">
          <button id="btn-sticky-prev" class="btn btn-ghost" style="height:22px;padding:0 5px;" data-i18n-title="prevPageShort" title="Previous page">◀</button>
          <span id="lbl-sticky-page">1/1</span>
          <button id="btn-sticky-next" class="btn btn-ghost" style="height:22px;padding:0 5px;" data-i18n-title="nextPageShort" title="Next page">▶</button>
        </div>
      </div>

      <div class="group">
        <label class="bpm-wrap">
          <span data-i18n="tempo">Tempo</span>
          <input id="rng-bpm" type="range" min="{bpm_min}" max="{bpm_max}" value="{bpm}" />
          <span id="lbl-bpm" class="bpm-val">{bpm} BPM</span>
        </label>
        <label class="chk-plain">
          <input id="chk-melody" type="checkbox" checked />
          <span data-i18n="melody">Melody</span>
        </label>
        <label class="chk-plain">
          <input id="chk-chords" type="checkbox" checked />
          <span data-i18n="chords">Chords</span>
        </label>
        <label class="chk-plain">
          <input id="chk-click" type="checkbox" />
          <span data-i18n="click">Click</span>
        </label>
        <label class="chk-plain" data-i18n-title="swingTip" title="Jazz triplet swing feel (8th notes)">
          <input id="chk-swing" type="checkbox" />
          <span>Swing</span>
        </label>
        <div class="loop-box" data-i18n-title="loopTip" title="A-B section loop practice (start-end bar numbers)">
          <label class="chk-plain" style="color:var(--fg);font-weight:600;">
            <input id="chk-loop" type="checkbox" />
            <span>Loop</span>
          </label>
          <input id="inp-loop-a" class="loop-inp" type="number" min="0" value="1" aria-label="Loop start bar" />
          <span>–</span>
          <input id="inp-loop-b" class="loop-inp" type="number" min="1" value="8" aria-label="Loop end bar" />
        </div>
        <button id="btn-stage" class="btn btn-secondary" style="height:28px;padding:0 9px;" data-i18n-title="stageTip" title="Stage focus mode: hide settings, maximize score, keep screen awake (F)" data-i18n="stage">Stage</button>
      </div>
    </div>

    <!-- Score Settings, Transpose/Octave, Horn Presets, Display & Export Controls -->
    <div class="no-print card toolbar">
      <div class="toolbar-row">
        <div class="group">
          <!-- Fixed Base Key + Transpose Control (NOT version-driven) -->
          <div class="transpose-box" data-i18n-title="transposeTip" title="Live transpose from fixed base key (updates staff, chords, audio, and exports)">
            <span class="transpose-label" data-i18n="transpose">Transpose</span>
            <button id="btn-tr-down" class="btn btn-secondary btn-icon" data-i18n-title="trDownTip" title="-1 semitone">−</button>
            <select id="sel-transpose" class="sel" aria-label="Transpose semitones"></select>
            <button id="btn-tr-up" class="btn btn-secondary btn-icon" data-i18n-title="trUpTip" title="+1 semitone">+</button>
          </div>

          <!-- Transposing Instrument Quick-Presets (Concert C / Bb / Eb / F) -->
          <div id="inst-presets" class="seg-group" role="group" aria-label="Transposing instrument presets">
            <button data-inst="C" data-semi="0" class="seg-btn inst-btn active" data-i18n-title="instCTip" title="Concert C (Piano / Guitar / Flute / Violin)">C</button>
            <button data-inst="Bb" data-semi="2" class="seg-btn inst-btn" data-i18n-title="instBbTip" title="B♭ Instrument (+2: Trumpet / Clarinet / Tenor Sax)">B♭</button>
            <button data-inst="Eb" data-semi="-3" class="seg-btn inst-btn" data-i18n-title="instEbTip" title="E♭ Instrument (-3: Alto / Baritone Sax)">E♭</button>
            <button data-inst="F" data-semi="7" class="seg-btn inst-btn" data-i18n-title="instFTip" title="F Instrument (+7: French Horn / English Horn)">F</button>
          </div>

          <!-- Melody Octave Shift Control (-2 .. +2 octaves) -->
          <div class="transpose-box" data-i18n-title="octaveTip" title="Shift staff melody by octaves (-8va / +8va; chords and key stay unchanged)">
            <span class="transpose-label" data-i18n="octave">Octave</span>
            <button id="btn-oct-down" class="btn btn-secondary btn-icon" data-i18n-title="octDownTip" title="-1 octave (-8va)">−</button>
            <span id="lbl-octave" class="octave-val">0</span>
            <button id="btn-oct-up" class="btn btn-secondary btn-icon" data-i18n-title="octUpTip" title="+1 octave (+8va)">+</button>
          </div>

          <button id="btn-tr-reset" class="btn btn-ghost" style="display:none" data-i18n-title="resetTip" title="Reset transpose and octave to original" data-i18n="reset">Reset</button>
        </div>

        <div class="group">
          <button id="btn-pdf" class="btn btn-primary" data-i18n-title="pdfTip" title="Generate and download multi-page A4 PDF (matches current transpose, clef, and layout)">
            <span id="pdf-label">Download PDF</span>
          </button>
          <button id="btn-xml" class="btn btn-secondary" data-i18n-title="xmlTip" title="Export MusicXML 4.0 for MuseScore 4 (includes current transpose, octave, clef, and tempo)">
            MuseScore (.musicxml)
          </button>
{mscz_btn_html}          <button id="btn-print" class="btn btn-secondary" data-i18n="print">Print</button>
          <select id="sel-lang" class="sel" aria-label="Language" title="UI Language / 介面語言">
            <option value="en">EN</option>
            <option value="zh-Hant">繁中</option>
            <option value="zh-Hans">简中</option>
          </select>
        </div>
      </div>

      <div class="toolbar-row">
        <div class="group">
          <span style="font-size:12px;color:var(--muted);font-weight:600;" data-i18n="display">Display:</span>
          <label class="chk-pill" data-i18n-title="staffTip" title="Uncheck to hide the 5-line staff for pure Jianpu / Chord sheet mode">
            <input id="chk-staff" type="checkbox" checked />
            <span data-i18n="staff">Staff</span>
          </label>
          <div class="seg-group" role="group" aria-label="Staff clef">
            <button data-clef="treble" class="seg-btn clef-btn active" data-i18n-title="clefTrebleTip" title="Treble Clef (G clef)" data-i18n="clefTreble">𝄞 Treble</button>
            <button data-clef="bass" class="seg-btn clef-btn" data-i18n-title="clefBassTip" title="Bass Clef (F clef — for Bass, Cello, Trombone, LH)" data-i18n="clefBass">𝄢 Bass</button>
          </div>
          <label class="chk-pill">
            <input id="chk-lyrics" type="checkbox" checked />
            <span data-i18n="lyrics">Lyrics</span>
          </label>
          <label class="chk-pill" data-i18n-title="diagramsTip" title="Show Guitar / Ukulele chord fingering diagrams (updates with live transpose)">
            <input id="chk-diagrams" type="checkbox" />
            <span data-i18n="chordsDiag">Chord Diagrams</span>
          </label>
          <div class="seg-group" role="group" aria-label="Note overlay">
            <button data-overlay="none" class="seg-btn" data-i18n="ovNone">Off</button>
            <button data-overlay="jianpu" class="seg-btn active" data-i18n="ovJianpu">Jianpu</button>
            <button data-overlay="notes" class="seg-btn" data-i18n="ovNotes">C D E</button>
          </div>
        </div>

        <div class="group">
          <span style="font-size:12px;color:var(--muted);font-weight:600;" data-i18n="pagesLabel">View:</span>
          <div class="seg-group" role="group" aria-label="View mode">
            <button data-view="scroll" class="seg-btn view-btn active" data-i18n-title="viewScrollTip" title="Continuous scroll with A4 page-break lines" data-i18n="viewScroll">Scroll</button>
            <button data-view="page" class="seg-btn view-btn" data-i18n-title="viewPageTip" title="Single-page turn mode (tap margins, swipe, or Bluetooth pedal)" data-i18n="viewPage">1-Page</button>
            <button data-view="spread" class="seg-btn view-btn" data-i18n-title="viewSpreadTip" title="2-Page side-by-side spread (ideal for landscape iPad / music stand)" data-i18n="viewSpread">2-Page</button>
          </div>
          <label class="chk-pill" data-i18n-title="compactTip" title="Compact page layout to minimize page turns (applies to 1-Page, 2-Page, and A4 PDF)">
            <input id="chk-compact-pages" type="checkbox" />
            <span data-i18n="compact">Compact</span>
          </label>
        </div>
      </div>
    </div>

    <!-- Chord Progression Quick Reference -->
    <div id="chord-summary" class="no-print card chord-summary"></div>

    <!-- Guitar / Ukulele Chord Diagrams Panel (prints neatly if open) -->
    <div id="chord-diagrams" class="card chord-diagrams-card"></div>

    <!-- Section Quick-Jump Strip for Rehearsal & Live Navigation -->
    <div id="section-nav" class="no-print card section-nav" style="display:none"></div>

    <!-- Auto-Fixed Bars Pre-Gig Review Banner (only visible when --auto-fix-beats modified bars) -->
    <div id="autofix-banner" class="no-print card autofix-banner" role="status"></div>

    <!-- Main Sheet Music Surface -->
    <div id="score-surface" class="card score-surface">
      <header class="score-header">
        <h1>{h1_title}</h1>
        <p id="hdr-subtitle" class="score-subtitle"></p>
        <div class="score-meta">
          <div id="hdr-key-badge" class="key-badge"></div>
          <div id="hdr-credits">{credits_html}</div>
        </div>
      </header>

      <div class="roadmap-bar">
        <span id="roadmap-text"></span>
        <span id="roadmap-hint" class="no-print" style="color:var(--score-muted)" data-i18n="roadmapHint">Click bar to play · Space Play · ←/→ or PgUp/PgDn Turn · F Stage</span>
      </div>

      <div id="score-stage-wrap" class="score-stage-wrap">
        <div id="tap-prev" class="no-print page-tap-zone page-tap-prev" data-i18n-title="tapPrevTip" title="Previous Page (← / PgUp)">‹</div>
        <div id="systems-root" class="systems-root"></div>
        <div id="tap-next" class="no-print page-tap-zone page-tap-next" data-i18n-title="tapNextTip" title="Next Page (→ / PgDn)">›</div>
      </div>

      <!-- Courtesy Next-Page Turn Cue (V.S.) -->
      <div id="turn-cue-banner" class="no-print turn-cue-banner" data-i18n-title="turnCueTip" title="Click to turn to next page"></div>

      <!-- Bottom Page Navigator (visible in 1-Page / 2-Page modes) -->
      <div id="page-nav-bar" class="no-print page-nav-bar">
        <button id="btn-page-prev" class="btn btn-secondary" data-i18n="prevPage">◀ Prev</button>
        <div class="page-nav-info">
          <span id="lbl-page-info">Page 1 / 1</span>
          <span class="page-nav-hint" data-i18n="navHint">Supports ←/→, PgUp/PgDn Bluetooth foot pedals &amp; touch swipe</span>
        </div>
        <button id="btn-page-next" class="btn btn-primary" data-i18n="nextPage">Next ▶</button>
      </div>

      <footer class="score-footer">
        <div id="footer-left"></div>
        <div id="footer-right"></div>
      </footer>
    </div>
  </div>

  <script id="score-data" type="application/json">{json_blob}</script>
  <script>
  (function () {{
    "use strict";

    const SCORE = JSON.parse(document.getElementById("score-data").textContent);

    // =========================================================================
    // 0. LIGHTWEIGHT I18N (EN / 繁體中文 / 简体中文)
    // =========================================================================
    const I18N = {{
      en: {{
        playTip: "Play / Pause (Space)",
        stopTip: "Stop & rewind (Esc)",
        follow: "Follow",
        followTip: "Auto-scroll / turn pages to follow playback",
        autoscroll: "Auto",
        autoScrollTip: "Hands-free BPM auto-scroll without audio playback",
        pageCtlTip: "Turn pages (Arrow keys or Bluetooth foot pedal PgUp/PgDn)",
        prevPageShort: "Previous page",
        nextPageShort: "Next page",
        tempo: "Tempo",
        melody: "Melody",
        chords: "Chords",
        click: "Click",
        swingTip: "Jazz triplet swing feel (8th notes)",
        loopTip: "A-B section loop practice (start-end bar numbers)",
        stage: "Stage",
        exitStage: "Exit Stage",
        stageTip: "Stage focus mode: hide settings, maximize score, keep screen awake (F)",
        transpose: "Transpose",
        transposeTip: "Live transpose from fixed base key (updates staff, chords, audio, and exports)",
        trDownTip: "-1 semitone",
        trUpTip: "+1 semitone",
        instCTip: "Concert C (Piano / Guitar / Flute / Violin)",
        instBbTip: "B♭ Instrument (+2: Trumpet / Clarinet / Tenor Sax)",
        instEbTip: "E♭ Instrument (-3: Alto / Baritone Sax)",
        instFTip: "F Instrument (+7: French Horn / English Horn)",
        octave: "Octave",
        octaveTip: "Shift staff melody by octaves (-8va / +8va; chords and key stay unchanged)",
        octDownTip: "-1 octave (-8va)",
        octUpTip: "+1 octave (+8va)",
        reset: "Reset",
        resetTip: "Reset transpose and octave to original",
        pdfLabel: "Download PDF",
        pdfLabelPages: "Download PDF ({{n}}p)",
        pdfBuilding: "Building PDF...",
        pdfTip: "Generate and download multi-page A4 PDF (matches current transpose, clef, and layout)",
        xmlTip: "Export MusicXML 4.0 for MuseScore 4 (includes current transpose, octave, clef, and tempo)",
        msczTip: "Download native MuseScore 4 file (.mscz)",
        msczTransposedTip: "Downloads base-key .mscz (use MuseScore (.musicxml) to keep current transpose/octave/clef)",
        print: "Print",
        display: "Display:",
        staff: "Staff",
        staffTip: "Uncheck to hide the 5-line staff for pure Jianpu / Chord sheet mode",
        clefTreble: "𝄞 Treble",
        clefTrebleTip: "Treble Clef (G clef)",
        clefBass: "𝄢 Bass",
        clefBassTip: "Bass Clef (F clef — for Bass, Cello, Trombone, LH)",
        lyrics: "Lyrics",
        chordsDiag: "Chord Diagrams",
        diagramsTip: "Show Guitar / Ukulele chord fingering diagrams (updates with live transpose)",
        ovNone: "Off",
        ovJianpu: "Jianpu",
        ovNotes: "C D E",
        pagesLabel: "View:",
        viewScroll: "Scroll",
        viewScrollTip: "Continuous scroll with A4 page-break lines",
        viewPage: "1-Page",
        viewPageTip: "Single-page turn mode (tap margins, swipe, or Bluetooth pedal)",
        viewSpread: "2-Page",
        viewSpreadTip: "2-Page side-by-side spread (ideal for landscape iPad / music stand)",
        compact: "Compact",
        compactTip: "Compact layout to minimize page turns (applies to 1-Page, 2-Page, and A4 PDF)",
        roadmapHint: "Click bar to play · Space Play · ←/→ or PgUp/PgDn Turn · F Stage",
        tapPrevTip: "Previous Page (← / PgUp)",
        tapNextTip: "Next Page (→ / PgDn)",
        turnCueTip: "Click to turn to next page",
        prevPage: "◀ Prev",
        nextPage: "Next ▶",
        navHint: "Supports ←/→, PgUp/PgDn Bluetooth foot pedals & touch swipe",
        noAcc: "0♯/♭",
        chordSummaryTitle: "Chord Progression Overview ({{key}})",
        collapse: "Collapse",
        expand: "Expand",
        guitarTab: "Guitar",
        ukuleleTab: "Ukulele",
        guitarDiagTitle: "Guitar Chord Diagrams ({{key}} · {{n}} chords)",
        ukuleleDiagTitle: "Ukulele Chord Diagrams ({{key}} · {{n}} chords)",
        guitarTuning: "Standard E A D G B E",
        ukuleleTuning: "Standard G C E A",
        secJump: "Jump:",
        secJumpTitle: "Jump to {{name}} (m.{{bar}})",
        autoFixBannerTitle: "⚠ {{n}} auto-repaired bar(s) — check rhythm before gig",
        autoFixHide: "Hide markers",
        autoFixShow: "Show markers",
        autoFixPillTip: "Jump to m.{{bar}} — {{note}}",
        autoFixHint: "Auto-fix pads/trims at bar end so bars compile cleanly; tap a bar pill to jump & verify placement (hidden in Stage Mode & PDF).",
        pageOf: "Page {{p}} / {{n}}",
        pagesRangeOf: "Pages {{a}}–{{b}} / {{n}}",
        pagesShort: "{{n}}p",
        leftPage: "Left L",
        rightPage: "Right R",
        turnCueBadge: "V.S. TURN",
        turnCueNext: "Turn Page →",
        pageN: "p.{{p}}",
        modeStaff: "Staff",
        modeJianpu: "Jianpu",
        modeNotes: "Notes",
        modeLyrics: "Lyrics",
        composerPrefix: "Music: ",
        lyricistPrefix: "Lyrics: ",
        withDiagrams: "(with Chord Diagrams)",
        msczConfirm: "The embedded .mscz uses the original base key ({{base}}).\\nTo keep your current transpose/octave/clef ({{cur}}), click 'MuseScore (.musicxml)' and open it in MuseScore.\\n\\nDownload original-key .mscz anyway?",
        pdfFail: "PDF generation failed. Please use the Print button to save as PDF.\\n"
      }},
      "zh-Hant": {{
        playTip: "播放 / 暫停（快捷鍵：Space）",
        stopTip: "停止並回到開頭（快捷鍵：Esc）",
        follow: "跟隨",
        followTip: "播放時自動捲動／翻頁跟隨目前小節",
        autoscroll: "慢捲",
        autoScrollTip: "不播音訊也能依 BPM 免手自動慢速捲動樂譜（適合現場樂團／自彈自唱）",
        pageCtlTip: "快速翻頁（快捷鍵 ←/→ 或藍牙翻譜踏板 PgUp/PgDn）",
        prevPageShort: "上一頁",
        nextPageShort: "下一頁",
        tempo: "Tempo",
        melody: "Melody",
        chords: "Chords",
        click: "節拍器",
        swingTip: "爵士三連音搖擺節奏（適合 Jazz / Swing 曲目）",
        loopTip: "開啟 A–B 段落循環練習（設定起迄小節編號）",
        stage: "舞台",
        exitStage: "退出舞台",
        stageTip: "舞台專注模式：隱藏設定列、最大化樂譜並鎖定螢幕防休眠（快捷鍵：F）",
        transpose: "Transpose",
        transposeTip: "以原設定調性為基準進行即時移調（五線譜、和弦、試聽與匯出同步更新）",
        trDownTip: "降 1 個半音",
        trUpTip: "升 1 個半音",
        instCTip: "實音 C 調（鋼琴／吉他／長笛／小提琴）",
        instBbTip: "B♭ 移調樂器（+2：小號／單簧管／次中音薩克斯風）",
        instEbTip: "E♭ 移調樂器（-3：中音／上低音薩克斯風）",
        instFTip: "F 移調樂器（+7：法國號／英國管）",
        octave: "Octave",
        octaveTip: "調整五線譜旋律高低八度（−8va / +8va，和弦名與調號不變）",
        octDownTip: "降一個八度 (−8va)",
        octUpTip: "升一個八度 (+8va)",
        reset: "Reset",
        resetTip: "重設移調與八度回原設定",
        pdfLabel: "下載 PDF",
        pdfLabelPages: "下載 PDF ({{n}}頁)",
        pdfBuilding: "生成 PDF...",
        pdfTip: "直接生成並下載多頁 A4 PDF（依目前移調、譜號、八度與顯示設定）",
        xmlTip: "匯出 MusicXML 4.0，可直接用 MuseScore 4 開啟（含目前移調、譜號、八度與速度）",
        msczTip: "下載原生 MuseScore 4 檔案 (.mscz)",
        msczTransposedTip: "下載原設定調性/八度的 .mscz（若要保留目前移調、八度或譜號，請按「MuseScore (.musicxml)」）",
        print: "列印",
        display: "顯示：",
        staff: "五線譜",
        staffTip: "取消勾選即可隱藏五線譜，切換為純簡譜 / 和弦譜模式",
        clefTreble: "𝄞 高音",
        clefTrebleTip: "高音譜號（G 譜號）",
        clefBass: "𝄢 低音",
        clefBassTip: "低音譜號（F 譜號 — 適合貝斯、大提琴、長號、鋼琴左手）",
        lyrics: "歌詞",
        chordsDiag: "和弦指法",
        diagramsTip: "顯示吉他 / 烏克麗麗和弦指法圖（隨即時移調自動更新）",
        ovNone: "無標記",
        ovJianpu: "簡譜",
        ovNotes: "C D E",
        pagesLabel: "翻譜：",
        viewScroll: "捲動",
        viewScrollTip: "連續捲動模式（顯示 A4 分頁預覽線）",
        viewPage: "單頁",
        viewPageTip: "單頁翻譜模式（支援左右點擊、滑動與藍牙翻譜踏板）",
        viewSpread: "雙頁",
        viewSpreadTip: "雙頁對開模式（適合橫向 iPad／譜架少翻頁）",
        compact: "少翻頁緊湊",
        compactTip: "緊湊排頁以減少翻頁次數（同步套用於單頁／雙頁與 A4 PDF 匯出）",
        roadmapHint: "點擊小節試聽 · Space 播放 · ←/→ 或 PgUp/PgDn 翻頁 · F 舞台模式",
        tapPrevTip: "上一頁（← / PgUp）",
        tapNextTip: "下一頁（→ / PgDn）",
        turnCueTip: "點擊立即翻到下一頁",
        prevPage: "◀ 上一頁",
        nextPage: "下一頁 ▶",
        navHint: "支援 ←/→、PgUp/PgDn 藍牙翻譜踏板與觸控左右滑動",
        noAcc: "0 升降",
        chordSummaryTitle: "和弦進行總覽（{{key}}）",
        collapse: "摺疊",
        expand: "展開",
        guitarTab: "吉他",
        ukuleleTab: "烏克麗麗",
        guitarDiagTitle: "吉他和弦指法圖（{{key}} · 共 {{n}} 個和弦）",
        ukuleleDiagTitle: "烏克麗麗和弦指法圖（{{key}} · 共 {{n}} 個和弦）",
        guitarTuning: "標準調弦 E A D G B E",
        ukuleleTuning: "標準調弦 G C E A",
        secJump: "段落跳轉：",
        secJumpTitle: "跳至 {{name}}（第 {{bar}} 小節）",
        autoFixBannerTitle: "⚠ 偵測到 {{n}} 個自動修拍小節——上台前請覆核節奏",
        autoFixHide: "隱藏標記",
        autoFixShow: "顯示標記",
        autoFixPillTip: "跳至第 {{bar}} 小節 — {{note}}",
        autoFixHint: "自動修拍會在小節尾端補休止符或裁拍以確保可編譯；點擊小節編號可快速跳轉並覆核節奏位置（舞台模式與 PDF 會自動隱藏）。",
        pageOf: "第 {{p}} / {{n}} 頁",
        pagesRangeOf: "第 {{a}}–{{b}} / {{n}} 頁",
        pagesShort: "{{n}}頁",
        leftPage: "左頁 L",
        rightPage: "右頁 R",
        turnCueBadge: "翻頁預告 V.S.",
        turnCueNext: "點此翻頁 →",
        pageN: "第 {{p}} 頁",
        modeStaff: "五線譜",
        modeJianpu: "簡譜",
        modeNotes: "音名",
        modeLyrics: "歌詞",
        composerPrefix: "曲：",
        lyricistPrefix: "詞：",
        withDiagrams: "(附和弦指法對照)",
        msczConfirm: "內嵌的 .mscz 檔為原設定調性與八度（{{base}}）。\\n若要保留目前的移調／八度／譜號設定（{{cur}}），建議按「MuseScore (.musicxml)」再以 MuseScore 開啟。\\n\\n仍要下載原調 .mscz 嗎？",
        pdfFail: "PDF 生成失敗，請改用列印按鈕另存 PDF。\\n"
      }},
      "zh-Hans": {{
        playTip: "播放 / 暂停（快捷键：Space）",
        stopTip: "停止并回到开头（快捷键：Esc）",
        follow: "跟随",
        followTip: "播放时自动滚动／翻页跟随当前小节",
        autoscroll: "慢滚",
        autoScrollTip: "不播音频也能按 BPM 免手自动慢速滚动乐谱（适合现场乐队／自弹自唱）",
        pageCtlTip: "快速翻页（快捷键 ←/→ 或蓝牙翻谱踏板 PgUp/PgDn）",
        prevPageShort: "上一页",
        nextPageShort: "下一页",
        tempo: "Tempo",
        melody: "Melody",
        chords: "Chords",
        click: "节拍器",
        swingTip: "爵士三连音摇摆节奏（适合 Jazz / Swing 曲目）",
        loopTip: "开启 A–B 段落循环练习（设置起止小节编号）",
        stage: "舞台",
        exitStage: "退出舞台",
        stageTip: "舞台专注模式：隐藏设置栏、最大化乐谱并锁定屏幕防休眠（快捷键：F）",
        transpose: "Transpose",
        transposeTip: "以原设定调性为基准进行实时移调（五线谱、和弦、试听与导出同步更新）",
        trDownTip: "降 1 个半音",
        trUpTip: "升 1 个半音",
        instCTip: "实音 C 调（钢琴／吉他／长笛／小提琴）",
        instBbTip: "B♭ 移调乐器（+2：小号／单簧管／次中音萨克斯）",
        instEbTip: "E♭ 移调乐器（-3：中音／上低音萨克斯）",
        instFTip: "F 移调乐器（+7：圆号／英国管）",
        octave: "Octave",
        octaveTip: "调整五线谱旋律高低八度（−8va / +8va，和弦名与调号不变）",
        octDownTip: "降一个八度 (−8va)",
        octUpTip: "升一个八度 (+8va)",
        reset: "Reset",
        resetTip: "重置移调与八度回原设定",
        pdfLabel: "下载 PDF",
        pdfLabelPages: "下载 PDF ({{n}}页)",
        pdfBuilding: "生成 PDF...",
        pdfTip: "直接生成并下载多页 A4 PDF（按当前移调、谱号、八度与显示设置）",
        xmlTip: "导出 MusicXML 4.0，可直接用 MuseScore 4 打开（含当前移调、谱号、八度与速度）",
        msczTip: "下载原生 MuseScore 4 文件 (.mscz)",
        msczTransposedTip: "下载原设定调性/八度的 .mscz（若要保留当前移调、八度或谱号，请按「MuseScore (.musicxml)」）",
        print: "打印",
        display: "显示：",
        staff: "五线谱",
        staffTip: "取消勾选即可隐藏五线谱，切换为纯简谱 / 和弦谱模式",
        clefTreble: "𝄞 高音",
        clefTrebleTip: "高音谱号（G 谱号）",
        clefBass: "𝄢 低音",
        clefBassTip: "低音谱号（F 谱号 — 适合贝斯、大提琴、长号、钢琴左手）",
        lyrics: "歌词",
        chordsDiag: "和弦指法",
        diagramsTip: "显示吉他 / 尤克里里和弦指法图（随实时移调自动更新）",
        ovNone: "无标记",
        ovJianpu: "简谱",
        ovNotes: "C D E",
        pagesLabel: "翻谱：",
        viewScroll: "滚动",
        viewScrollTip: "连续滚动模式（显示 A4 分页预览线）",
        viewPage: "单页",
        viewPageTip: "单页翻谱模式（支持左右点击、滑动与蓝牙翻谱踏板）",
        viewSpread: "双页",
        viewSpreadTip: "双页对开模式（适合横向 iPad／谱架少翻页）",
        compact: "少翻页紧凑",
        compactTip: "紧凑排页以减少翻页次数（同步应用于单页／双页与 A4 PDF 导出）",
        roadmapHint: "点击小节试听 · Space 播放 · ←/→ 或 PgUp/PgDn 翻页 · F 舞台模式",
        tapPrevTip: "上一页（← / PgUp）",
        tapNextTip: "下一页（→ / PgDn）",
        turnCueTip: "点击立即翻到下一页",
        prevPage: "◀ 上一页",
        nextPage: "下一页 ▶",
        navHint: "支持 ←/→、PgUp/PgDn 蓝牙翻谱踏板与触控左右滑动",
        noAcc: "0 升降",
        chordSummaryTitle: "和弦进行总览（{{key}}）",
        collapse: "折叠",
        expand: "展开",
        guitarTab: "吉他",
        ukuleleTab: "尤克里里",
        guitarDiagTitle: "吉他和弦指法图（{{key}} · 共 {{n}} 个和弦）",
        ukuleleDiagTitle: "尤克里里和弦指法图（{{key}} · 共 {{n}} 个和弦）",
        guitarTuning: "标准调弦 E A D G B E",
        ukuleleTuning: "标准调弦 G C E A",
        secJump: "段落跳转：",
        secJumpTitle: "跳至 {{name}}（第 {{bar}} 小节）",
        autoFixBannerTitle: "⚠ 检测到 {{n}} 个自动修拍小节——上台前请复核节奏",
        autoFixHide: "隐藏标记",
        autoFixShow: "显示标记",
        autoFixPillTip: "跳至第 {{bar}} 小节 — {{note}}",
        autoFixHint: "自动修拍会在小节尾端补休止符或裁拍以确保可编译；点击小节编号可快速跳转并复核节奏位置（舞台模式与 PDF 会自动隐藏）。",
        pageOf: "第 {{p}} / {{n}} 页",
        pagesRangeOf: "第 {{a}}–{{b}} / {{n}} 页",
        pagesShort: "{{n}}页",
        leftPage: "左页 L",
        rightPage: "右页 R",
        turnCueBadge: "翻页预告 V.S.",
        turnCueNext: "点此翻页 →",
        pageN: "第 {{p}} 页",
        modeStaff: "五线谱",
        modeJianpu: "简谱",
        modeNotes: "音名",
        modeLyrics: "歌词",
        composerPrefix: "曲：",
        lyricistPrefix: "词：",
        withDiagrams: "(附和弦指法对照)",
        msczConfirm: "内嵌的 .mscz 文件为原设定调性与八度（{{base}}）。\\n若要保留当前的移调／八度／谱号设置（{{cur}}），建议按「MuseScore (.musicxml)」再以 MuseScore 打开。\\n\\n仍要下载原调 .mscz 吗？",
        pdfFail: "PDF 生成失败，请改用打印按钮另存 PDF。\\n"
      }}
    }};

    function detectInitialLang() {{
      try {{
        if (typeof window !== "undefined" && window.localStorage) {{
          const saved = window.localStorage.getItem("any2score_lang");
          if (saved && I18N[saved]) return saved;
        }}
      }} catch (_) {{}}
      try {{
        const navLang = (typeof navigator !== "undefined" && navigator.language) ? String(navigator.language).toLowerCase() : "";
        if (navLang.startsWith("zh-cn") || navLang.startsWith("zh-sg") || navLang.includes("hans")) return "zh-Hans";
        if (navLang.startsWith("zh")) return "zh-Hant";
        if (navLang) return "en";
      }} catch (_) {{}}
      return "en";
    }}

    let currentLang = detectInitialLang();
    function t(key, vars = null) {{
      const pack = I18N[currentLang] || I18N.en;
      let s = (pack[key] !== undefined) ? pack[key] : (I18N.en[key] || key);
      if (vars) {{
        for (const [k, v] of Object.entries(vars)) {{
          s = s.split("{{" + k + "}}").join(String(v));
        }}
      }}
      return s;
    }}

    function applyLanguage(lang, persist = true) {{
      if (!I18N[lang]) return;
      currentLang = lang;
      if (persist) {{
        try {{
          if (typeof window !== "undefined" && window.localStorage) {{
            window.localStorage.setItem("any2score_lang", lang);
          }}
        }} catch (_) {{}}
      }}
      if (typeof document !== "undefined" && document.documentElement) {{
        document.documentElement.lang = lang;
      }}
      const selLang = document.getElementById("sel-lang");
      if (selLang) selLang.value = lang;
      if (typeof document.querySelectorAll === "function") {{
        document.querySelectorAll("[data-i18n]").forEach((node) => {{
          const k = node.getAttribute("data-i18n");
          if (k) node.textContent = t(k);
        }});
        document.querySelectorAll("[data-i18n-title]").forEach((node) => {{
          const k = node.getAttribute("data-i18n-title");
          if (k) node.title = t(k);
        }});
      }}
      const btnStage = document.getElementById("btn-stage");
      if (btnStage) btnStage.textContent = isStageMode ? t("exitStage") : t("stage");
      const credEl = document.getElementById("hdr-credits");
      if (credEl) {{
        const parts = [];
        if (SCORE.composer) parts.push(`${{t("composerPrefix")}}${{SCORE.composer}}`);
        if (SCORE.lyricist) parts.push(`${{t("lyricistPrefix")}}${{SCORE.lyricist}}`);
        if (SCORE.capo) parts.push(`Capo ${{SCORE.capo}}`);
        credEl.textContent = parts.join(" · ");
      }}
    }}

    // =========================================================================
    // 1. MUSIC THEORY & GENERAL DIATONIC TRANSPOSITION FROM FIXED BASE KEY
    // =========================================================================
    const LETTERS = ["C", "D", "E", "F", "G", "A", "B"];
    const NAT_SEMI = [0, 2, 4, 5, 7, 9, 11];
    const SHARP_LETTER_ORDER = [3, 0, 4, 1, 5, 2, 6];
    const SHARP_STAFF_STEPS  = [8, 5, 9, 6, 3, 7, 4];
    const FLAT_LETTER_ORDER  = [6, 2, 5, 1, 4, 0, 3];
    const FLAT_STAFF_STEPS   = [4, 7, 3, 6, 2, 5, 1];

    const MAJOR_KEYS_BY_PC = [
      {{ tonic: "C",  letterIdx: 0, alter: 0,  fifths: 0  }},
      {{ tonic: "Db", letterIdx: 1, alter: -1, fifths: -5 }},
      {{ tonic: "D",  letterIdx: 1, alter: 0,  fifths: 2  }},
      {{ tonic: "Eb", letterIdx: 2, alter: -1, fifths: -3 }},
      {{ tonic: "E",  letterIdx: 2, alter: 0,  fifths: 4  }},
      {{ tonic: "F",  letterIdx: 3, alter: 0,  fifths: -1 }},
      {{ tonic: "F#", letterIdx: 3, alter: 1,  fifths: 6  }},
      {{ tonic: "G",  letterIdx: 4, alter: 0,  fifths: 1  }},
      {{ tonic: "Ab", letterIdx: 5, alter: -1, fifths: -4 }},
      {{ tonic: "A",  letterIdx: 5, alter: 0,  fifths: 3  }},
      {{ tonic: "Bb", letterIdx: 6, alter: -1, fifths: -2 }},
      {{ tonic: "B",  letterIdx: 6, alter: 0,  fifths: 5  }}
    ];
    const MINOR_KEYS_BY_PC = [
      {{ tonic: "C",  letterIdx: 0, alter: 0,  fifths: -3 }},
      {{ tonic: "C#", letterIdx: 0, alter: 1,  fifths: 4  }},
      {{ tonic: "D",  letterIdx: 1, alter: 0,  fifths: -1 }},
      {{ tonic: "Eb", letterIdx: 2, alter: -1, fifths: -6 }},
      {{ tonic: "E",  letterIdx: 2, alter: 0,  fifths: 1  }},
      {{ tonic: "F",  letterIdx: 3, alter: 0,  fifths: -4 }},
      {{ tonic: "F#", letterIdx: 3, alter: 1,  fifths: 3  }},
      {{ tonic: "G",  letterIdx: 4, alter: 0,  fifths: -2 }},
      {{ tonic: "G#", letterIdx: 4, alter: 1,  fifths: 5  }},
      {{ tonic: "A",  letterIdx: 5, alter: 0,  fifths: 0  }},
      {{ tonic: "Bb", letterIdx: 6, alter: -1, fifths: -5 }},
      {{ tonic: "B",  letterIdx: 6, alter: 0,  fifths: 2  }}
    ];

    function formatAcc(alter) {{
      if (alter === 1) return "♯";
      if (alter === -1) return "♭";
      if (alter === 2) return "𝄪";
      if (alter === -2) return "𝄫";
      return "";
    }}

    function prettyKeyName(tonic, mode) {{
      const disp = tonic.replace("#", "♯").replace("b", "♭");
      return mode === "minor" ? `${{disp}} Minor` : `${{disp}} Major`;
    }}

    function fifthsBadge(fifths) {{
      if (fifths === 0) return t("noAcc");
      return fifths > 0 ? `${{fifths}}♯` : `${{-fifths}}♭`;
    }}

    const INST_PRESET_LABELS = {{ C: "", Bb: "B♭", Eb: "E♭", F: "F" }};

    function buildTransposeState(deltaSemi, octShift = 0) {{
      const bk = SCORE.baseKey;
      const targetPc = ((bk.tonicPc + deltaSemi) % 12 + 12) % 12;
      const table = bk.mode === "minor" ? MINOR_KEYS_BY_PC : MAJOR_KEYS_BY_PC;
      const target = deltaSemi === 0
        ? {{ tonic: bk.tonic, letterIdx: bk.tonicLetterIdx, alter: bk.tonicAlter, fifths: bk.fifths }}
        : table[targetPc];

      // Diatonic letter delta matching the sign of deltaSemi so pitch contour shifts naturally
      let dStep = target.letterIdx - bk.tonicLetterIdx;
      if (deltaSemi > 0 && dStep < 0) dStep += 7;
      if (deltaSemi < 0 && dStep > 0) dStep -= 7;
      if (deltaSemi === 0) dStep = 0;

      const keyLabel = prettyKeyName(target.tonic, bk.mode);
      const instTag = (activeInstrument && activeInstrument !== "C" && INST_PRESET_LABELS[activeInstrument])
        ? ` [${{INST_PRESET_LABELS[activeInstrument]}}]`
        : "";
      const octTag = octShift === 0 ? "" : ` · ${{octShift > 0 ? "+" : ""}}${{octShift}} Oct`;
      const trTag = deltaSemi === 0
        ? `Base Key: ${{keyLabel}}${{octTag}}`
        : `${{keyLabel}}${{instTag}} (Transpose ${{deltaSemi > 0 ? "+" : ""}}${{deltaSemi}}${{octTag}})`;
      const shortKey = target.tonic.replace("#", "♯").replace("b", "♭") + (bk.mode === "minor" ? "m" : "");

      return {{
        deltaSemi,
        octShift,
        dStep,
        melodyDStep: dStep + octShift * 7,
        melodyDSemi: deltaSemi + octShift * 12,
        tonic: target.tonic,
        mode: bk.mode,
        fifths: target.fifths,
        keyLabel,
        shortKey,
        instTag,
        badgeLabel: trTag,
        sigText: fifthsBadge(target.fifths)
      }};
    }}

    function parsePitch(str) {{
      if (!str) return null;
      const m = /^([A-G])(#{{1,2}}|b{{1,2}})?(-?\\d+)$/.exec(str);
      if (!m) return null;
      const letterIdx = LETTERS.indexOf(m[1]);
      const acc = m[2] || "";
      const alter = acc === "#" ? 1 : acc === "##" ? 2 : acc === "b" ? -1 : acc === "bb" ? -2 : 0;
      const octave = parseInt(m[3], 10);
      return {{ letterIdx, alter, octave }};
    }}

    function transposePitch(pitchStr, trState, includeOctave = true) {{
      if (!pitchStr) return null;
      const p = parsePitch(pitchStr);
      if (!p) return null;
      const stepDelta = includeOctave ? trState.melodyDStep : trState.dStep;
      const semiDelta = includeOctave ? trState.melodyDSemi : trState.deltaSemi;
      const baseDiatonic = p.octave * 7 + p.letterIdx;
      const baseSemi = p.octave * 12 + NAT_SEMI[p.letterIdx] + p.alter;
      const newDiatonic = baseDiatonic + stepDelta;
      const newOctave = Math.floor(newDiatonic / 7);
      const newLetterIdx = ((newDiatonic % 7) + 7) % 7;
      const newSemi = baseSemi + semiDelta;
      const natSemi = newOctave * 12 + NAT_SEMI[newLetterIdx];
      let newAlter = newSemi - natSemi;
      // Guard against triple accidentals by enharmonic respelling if ever encountered
      let finalLetterIdx = newLetterIdx;
      let finalOctave = newOctave;
      let finalDiatonic = newDiatonic;
      if (newAlter > 2 || newAlter < -2) {{
        const pc = ((newSemi % 12) + 12) % 12;
        const preferFlat = trState.fifths < 0;
        const fallback = preferFlat
          ? [[0,0],[1,-1],[1,0],[2,-1],[2,0],[3,0],[4,-1],[4,0],[5,-1],[5,0],[6,-1],[6,0]]
          : [[0,0],[0,1],[1,0],[1,1],[2,0],[3,0],[3,1],[4,0],[4,1],[5,0],[5,1],[6,0]];
        finalLetterIdx = fallback[pc][0];
        newAlter = fallback[pc][1];
        finalOctave = Math.floor(newSemi / 12);
        finalDiatonic = finalOctave * 7 + finalLetterIdx;
      }}
      // E4 = 0 in Treble Clef; G2 = 0 in Bass Clef (+12 diatonic steps relative to Treble)
      const staffStep = (finalDiatonic - (4 * 7 + 2)) + (currentClef === "bass" ? 12 : 0);
      return {{
        letterIdx: finalLetterIdx,
        letter: LETTERS[finalLetterIdx],
        alter: newAlter,
        octave: finalOctave,
        staffStep,
        midi: newSemi + 12
      }};
    }}

    function formatPitchName(tp) {{
      return tp.letter + formatAcc(tp.alter) + tp.octave;
    }}

    function keySigAlters(fifths) {{
      const map = [0, 0, 0, 0, 0, 0, 0];
      if (fifths > 0) {{
        for (let i = 0; i < fifths; i++) map[SHARP_LETTER_ORDER[i]] = 1;
      }} else if (fifths < 0) {{
        for (let i = 0; i < -fifths; i++) map[FLAT_LETTER_ORDER[i]] = -1;
      }}
      return map;
    }}

    function transposeNoteToken(token, trState) {{
      const m = /^([A-G])([#b]?)$/.exec(token);
      if (!m) return token;
      const tp = transposePitch(m[1] + m[2] + "4", trState, false);
      if (!tp) return token;
      return tp.letter + formatAcc(tp.alter);
    }}

    function transposeChord(chordStr, trState) {{
      if (!chordStr) return "";
      if (chordStr === "N.C.") return "N.C.";
      // Preserve arrow separators if used in summary strings
      if (chordStr.includes(" → ")) {{
        return chordStr.split(" → ").map(c => transposeChord(c.trim(), trState)).join(" → ");
      }}
      const parts = chordStr.split("/");
      const mainMatch = /^([A-G][#b]?)(.*)$/.exec(parts[0]);
      if (!mainMatch) return chordStr;
      let out = transposeNoteToken(mainMatch[1], trState) + mainMatch[2].replace(/b5/g, "♭5").replace(/b9/g, "♭9").replace(/#9/g, "♯9").replace(/#11/g, "♯11").replace(/#5/g, "♯5");
      if (parts.length > 1) {{
        const bassToken = parts[1].trim();
        if (/^[A-G][#b]?$/.test(bassToken)) {{
          out += "/" + transposeNoteToken(bassToken, trState);
        }} else {{
          out += "/" + bassToken;
        }}
      }}
      return out;
    }}

    // Movable-Do Jianpu relative to the song's base relative major tonic
    const MAJOR_DEGREE_SEMI = [0, 2, 4, 5, 7, 9, 11];
    function jianpuParts(basePitchStr, octOffset = 0) {{
      if (!basePitchStr) return null;
      const p = parsePitch(basePitchStr);
      if (!p) return null;
      const relPc = SCORE.baseKey.relMajorPc;
      const baseOctave = relPc <= 7 ? 4 : 3;
      const tonicMidi = (baseOctave + 1) * 12 + relPc;
      const noteMidi = (p.octave + 1) * 12 + NAT_SEMI[p.letterIdx] + p.alter;
      const relSemi = noteMidi - tonicMidi;
      const octShift = Math.floor(relSemi / 12) + octOffset;
      const pcInScale = ((relSemi % 12) + 12) % 12;

      const exactIdx = MAJOR_DEGREE_SEMI.indexOf(pcInScale);
      if (exactIdx !== -1) {{
        return {{ deg: String(exactIdx + 1), acc: "", octShift }};
      }}
      // Chromatic degree spelling (use flat for b7/b3/b6, sharp for #4/#1)
      const chromMap = {{
        1: {{ deg: "1", acc: "♯" }},
        3: {{ deg: "3", acc: "♭" }},
        6: {{ deg: "4", acc: "♯" }},
        8: {{ deg: "5", acc: "♯" }},
        10: {{ deg: "7", acc: "♭" }}
      }};
      const c = chromMap[pcInScale] || {{ deg: "1", acc: "" }};
      return {{ deg: c.deg, acc: c.acc, octShift }};
    }}

    function jianpuInlineLabel(basePitchStr, octOffset = 0) {{
      const jp = jianpuParts(basePitchStr, octOffset);
      if (!jp) return "0";
      const oct = jp.octShift >= 2 ? "˙˙" : jp.octShift === 1 ? "˙" : jp.octShift === -1 ? "," : jp.octShift <= -2 ? ",," : "";
      return jp.acc + jp.deg + oct;
    }}

    // Accurate chord-tone voicing for Web Audio accompaniment (handles slash bass cleanly!)
    function chordToMidis(chordStr, deltaSemi) {{
      if (!chordStr || chordStr === "N.C.") return [];
      const parts = chordStr.split("/");
      const m = /^([A-G])([#b]?)(.*)$/.exec(parts[0]);
      if (!m) return [];
      const rootPc = (NAT_SEMI[LETTERS.indexOf(m[1])] + (m[2] === "#" ? 1 : m[2] === "b" ? -1 : 0) + 12) % 12;
      const qual = m[3];
      let intervals = [0, 4, 7];
      if (qual === "m") intervals = [0, 3, 7];
      else if (qual === "m7") intervals = [0, 3, 7, 10];
      else if (qual === "m9") intervals = [0, 3, 7, 10, 14];
      else if (qual === "7" || qual === "9") intervals = [0, 4, 7, 10];
      else if (qual === "maj7" || qual === "maj9") intervals = [0, 4, 7, 11];
      else if (qual === "sus4" || qual === "7sus4") intervals = [0, 5, 7, ...(qual.includes("7") ? [10] : [])];
      else if (qual === "sus2") intervals = [0, 2, 7];
      else if (qual === "dim") intervals = [0, 3, 6];
      else if (qual === "dim7") intervals = [0, 3, 6, 9];
      else if (qual === "m7b5") intervals = [0, 3, 6, 10];
      else if (qual === "aug") intervals = [0, 4, 8];
      else if (qual === "add9" || qual === "6") intervals = [0, 4, 7, qual === "6" ? 9 : 14];

      let bassPc = rootPc;
      if (parts.length > 1) {{
        const bm = /^([A-G])([#b]?)$/.exec(parts[1]);
        if (bm) bassPc = (NAT_SEMI[LETTERS.indexOf(bm[1])] + (bm[2] === "#" ? 1 : bm[2] === "b" ? -1 : 0) + 12) % 12;
      }}
      const trBassPc = ((bassPc + deltaSemi) % 12 + 12) % 12;
      const trRootPc = ((rootPc + deltaSemi) % 12 + 12) % 12;
      const bassMidi = 36 + trBassPc + (trBassPc < 4 ? 12 : 0);
      const upper = intervals.slice(0, 4).map(iv => {{
        let note = 48 + trRootPc + iv;
        while (note > 64) note -= 12;
        while (note < 48) note += 12;
        return note;
      }});
      return [bassMidi, ...upper];
    }}

    // =========================================================================
    // 2. PRECISION VECTOR SVG MUSIC ENGRAVER (SUPPORTS 16THS, TRIPLETS, SLASH)
    // =========================================================================
    const SVG_NS = "http://www.w3.org/2000/svg";
    const VIEW_W = 940;
    const LINE_GAP = 10;
    const BASE_STAFF_TOP = 72;
    let STAFF_TOP = BASE_STAFF_TOP;
    let STAFF_BOT = STAFF_TOP + 4 * LINE_GAP; // 112
    const LEFT_PAD = 12;
    const RIGHT_PAD = 12;

    function el(tag, attrs = {{}}, text = null) {{
      const node = document.createElementNS(SVG_NS, tag);
      for (const [k, v] of Object.entries(attrs)) {{
        if (v !== null && v !== undefined) node.setAttribute(k, String(v));
      }}
      if (text !== null) node.textContent = text;
      return node;
    }}

    function stepToY(staffStep) {{
      return STAFF_BOT - staffStep * (LINE_GAP / 2);
    }}

    function drawTrebleClef(g, x) {{
      const yG = STAFF_TOP + 30;
      const cg = el("g", {{
        transform: `translate(${{x}}, ${{yG}})`,
        fill: "none",
        stroke: "var(--score-ink)",
        "stroke-linecap": "round",
        "stroke-linejoin": "round"
      }});
      cg.appendChild(el("path", {{
        d: [
          "M 2 2",
          "C -3 2, -6 -2, -5 -7",
          "C -4 -12, 3 -14, 7 -10",
          "C 12 -5, 11 5, 3 9",
          "C -5 13, -13 6, -12 -4",
          "C -11 -16, 4 -24, 6 -36",
          "C 7 -44, 3 -49, 0 -46",
          "C -4 -42, -3 -30, 0 -14",
          "L 3 16",
          "C 4 22, 0 26, -5 25",
          "C -8 24, -9 21, -7 19"
        ].join(" "),
        "stroke-width": "2.1"
      }}));
      cg.appendChild(el("circle", {{ cx: -6.5, cy: 19.5, r: 2.1, fill: "var(--score-ink)", stroke: "none" }}));
      g.appendChild(cg);
    }}

    function drawBassClef(g, x) {{
      // Authentic vector F-clef centered on Line 4 (F3 = STAFF_TOP + 10)
      const yF = STAFF_TOP + 10;
      const cg = el("g", {{
        transform: `translate(${{x}}, ${{yF}})`,
        fill: "none",
        stroke: "var(--score-ink)",
        "stroke-linecap": "round",
        "stroke-linejoin": "round"
      }});
      cg.appendChild(el("circle", {{ cx: -6.5, cy: 0, r: 3.1, fill: "var(--score-ink)", stroke: "none" }}));
      cg.appendChild(el("path", {{
        d: "M -7.5 0 C -8 -7.5, -2 -10.5, 3.2 -8.5 C 8.8 -6.2, 10.2 2.5, 5.2 11.2 C 1.2 18.2, -5.2 22.8, -10.2 25.2",
        "stroke-width": "2.6"
      }}));
      cg.appendChild(el("circle", {{ cx: 12.2, cy: -4.8, r: 1.9, fill: "var(--score-ink)", stroke: "none" }}));
      cg.appendChild(el("circle", {{ cx: 12.2, cy: 5.2, r: 1.9, fill: "var(--score-ink)", stroke: "none" }}));
      g.appendChild(cg);
    }}

    function drawClef(g, x) {{
      if (currentClef === "bass") drawBassClef(g, x);
      else drawTrebleClef(g, x);
    }}

    function drawSharp(g, x, y, scale = 1) {{
      const sg = el("g", {{ transform: `translate(${{x}}, ${{y}}) scale(${{scale}})`, stroke: "var(--score-ink)" }});
      sg.appendChild(el("line", {{ x1: -2.3, y1: -8, x2: -2.3, y2: 8.5, "stroke-width": 1.25 }}));
      sg.appendChild(el("line", {{ x1: 2.3,  y1: -8.5, x2: 2.3,  y2: 8,   "stroke-width": 1.25 }}));
      sg.appendChild(el("line", {{ x1: -5.2, y1: -2.0, x2: 5.2,  y2: -4.2, "stroke-width": 2.3 }}));
      sg.appendChild(el("line", {{ x1: -5.2, y1: 4.2,  x2: 5.2,  y2: 2.0,  "stroke-width": 2.3 }}));
      g.appendChild(sg);
    }}

    function drawFlat(g, x, y, scale = 1) {{
      const fg = el("g", {{ transform: `translate(${{x}}, ${{y}}) scale(${{scale}})`, fill: "none", stroke: "var(--score-ink)" }});
      fg.appendChild(el("line", {{ x1: -2.5, y1: -12, x2: -2.5, y2: 4.5, "stroke-width": 1.4 }}));
      fg.appendChild(el("path", {{
        d: "M -2.5 -1.5 C 1.5 -5.2, 6.2 -2.2, 4.0 1.4 C 2.3 3.8, -0.8 4.8, -2.5 4.8",
        "stroke-width": 1.85,
        "stroke-linejoin": "round"
      }}));
      g.appendChild(fg);
    }}

    function drawNatural(g, x, y, scale = 1) {{
      const ng = el("g", {{ transform: `translate(${{x}}, ${{y}}) scale(${{scale}})`, stroke: "var(--score-ink)" }});
      ng.appendChild(el("line", {{ x1: -2.4, y1: -9.5, x2: -2.4, y2: 3.8,  "stroke-width": 1.25 }}));
      ng.appendChild(el("line", {{ x1: 2.4,  y1: -3.8, x2: 2.4,  y2: 9.5,  "stroke-width": 1.25 }}));
      ng.appendChild(el("line", {{ x1: -2.8, y1: -2.2, x2: 2.8,  y2: -4.0, "stroke-width": 2.2 }}));
      ng.appendChild(el("line", {{ x1: -2.8, y1: 4.0,  x2: 2.8,  y2: 2.2,  "stroke-width": 2.2 }}));
      g.appendChild(ng);
    }}

    function drawAccidental(g, alter, x, y) {{
      if (alter === 1) drawSharp(g, x, y, 0.80);
      else if (alter === -1) drawFlat(g, x, y, 0.82);
      else if (alter === 0) drawNatural(g, x, y, 0.80);
      else if (alter === 2) {{ drawSharp(g, x - 3, y, 0.72); drawSharp(g, x + 3, y, 0.72); }}
      else if (alter === -2) {{ drawFlat(g, x - 3, y, 0.74); drawFlat(g, x + 3, y, 0.74); }}
    }}

    function drawKeySignature(g, xStart, fifths) {{
      const clefOff = currentClef === "bass" ? -2 : 0;
      let x = xStart;
      if (fifths > 0) {{
        for (let i = 0; i < fifths; i++) {{
          drawSharp(g, x, stepToY(SHARP_STAFF_STEPS[i] + clefOff), 0.88);
          x += 10.5;
        }}
      }} else if (fifths < 0) {{
        for (let i = 0; i < -fifths; i++) {{
          drawFlat(g, x, stepToY(FLAT_STAFF_STEPS[i] + clefOff), 0.88);
          x += 9.5;
        }}
      }}
      return x;
    }}

    function transposedKeyFifthsForKeyObj(keyObj, deltaSemi) {{
      const targetPc = ((keyObj.tonicPc + deltaSemi) % 12 + 12) % 12;
      const table = keyObj.mode === "minor" ? MINOR_KEYS_BY_PC : MAJOR_KEYS_BY_PC;
      return deltaSemi === 0 ? keyObj.fifths : table[targetPc].fifths;
    }}

    function drawKeySignatureChange(g, xStart, oldFifths, newFifths) {{
      const clefOff = currentClef === "bass" ? -2 : 0;
      let x = xStart;
      // Draw natural cancellations for old sharps/flats that disappear in new key
      if (oldFifths > 0 && newFifths < oldFifths) {{
        const keep = Math.max(0, newFifths);
        for (let i = keep; i < oldFifths; i++) {{
          drawNatural(g, x, stepToY(SHARP_STAFF_STEPS[i] + clefOff), 0.80);
          x += 8.5;
        }}
      }} else if (oldFifths < 0 && newFifths > oldFifths) {{
        const keep = Math.max(0, -newFifths);
        for (let i = keep; i < -oldFifths; i++) {{
          drawNatural(g, x, stepToY(FLAT_STAFF_STEPS[i] + clefOff), 0.80);
          x += 8.5;
        }}
      }}
      if (newFifths !== 0) {{
        x = drawKeySignature(g, x, newFifths);
      }}
      return x;
    }}

    // Lightweight Guitar Chord Diagram Engine (open shapes + automatic E/A barre solver)
    const GUITAR_OPEN = {{
      "C": [-1,3,2,0,1,0], "Cmaj7": [-1,3,2,0,0,0], "C7": [-1,3,2,3,1,0], "Cadd9": [-1,3,2,0,3,0], "C6": [-1,3,2,2,1,0],
      "D": [-1,-1,0,2,3,2], "Dm": [-1,-1,0,2,3,1], "D7": [-1,-1,0,2,1,2], "Dm7": [-1,-1,0,2,1,1], "Dmaj7": [-1,-1,0,2,2,2], "Dsus4": [-1,-1,0,2,3,3],
      "E": [0,2,2,1,0,0], "Em": [0,2,2,0,0,0], "E7": [0,2,0,1,0,0], "Em7": [0,2,2,0,3,0], "Emaj7": [0,2,1,1,0,0],
      "F": [1,3,3,2,1,1], "Fmaj7": [-1,-1,3,2,1,0], "Fm": [1,3,3,1,1,1], "Fm6": [1,3,0,1,1,1], "F7": [1,3,1,2,1,1],
      "G": [3,2,0,0,0,3], "G7": [3,2,0,0,0,1], "G6": [3,2,0,0,0,0], "Gmaj7": [3,2,0,0,0,2], "Gsus4": [3,3,0,0,1,3], "G7sus4": [3,3,0,0,1,1],
      "A": [-1,0,2,2,2,0], "Am": [-1,0,2,2,1,0], "A7": [-1,0,2,0,2,0], "Am7": [-1,0,2,0,1,0], "Amaj7": [-1,0,2,1,2,0], "Asus4": [-1,0,2,2,3,0],
      "B7": [-1,2,1,2,0,2], "Bm": [-1,2,4,4,3,2], "Bm7": [-1,2,4,2,3,2], "Bm7b5": [-1,2,3,2,3,-1],
      "C/G": [3,3,2,0,1,0], "C/E": [0,3,2,0,1,0], "G/B": [-1,2,0,0,3,3], "D/F#": [2,0,0,2,3,2], "F/G": [3,0,3,2,1,1]
    }};

    function resolveGuitarFrets(displayChord) {{
      const norm = displayChord.replace(/♯/g, "#").replace(/♭/g, "b");
      if (GUITAR_OPEN[norm]) return GUITAR_OPEN[norm];
      const baseOnly = norm.split("/")[0];
      if (GUITAR_OPEN[baseOnly]) return GUITAR_OPEN[baseOnly];
      const m = /^([A-G])([#b]?)(.*)$/.exec(baseOnly);
      if (!m) return null;
      const pc = (NAT_SEMI[LETTERS.indexOf(m[1])] + (m[2] === "#" ? 1 : m[2] === "b" ? -1 : 0) + 12) % 12;
      const q = m[3];
      // E-shape (root on 6th string, E=4) vs A-shape (root on 5th string, A=9)
      const eFret = (pc - 4 + 12) % 12;
      const aFret = (pc - 9 + 12) % 12;
      const useA = (aFret >= 1 && aFret <= 7 && (eFret === 0 || aFret < eFret));
      if (useA) {{
        const f = aFret;
        if (q === "m") return [-1, f, f + 2, f + 2, f + 1, f];
        if (q === "m7") return [-1, f, f + 2, f, f + 1, f];
        if (q === "7") return [-1, f, f + 2, f, f + 2, f];
        if (q === "maj7") return [-1, f, f + 2, f + 1, f + 2, f];
        if (q === "sus4" || q === "7sus4") return [-1, f, f + 2, f + 2, f + 3, f];
        if (q === "dim" || q === "dim7" || q === "m7b5") return [-1, f, f + 1, f + 2, f + 1, -1];
        return [-1, f, f + 2, f + 2, f + 2, f];
      }}
      const f = eFret === 0 ? 12 : eFret;
      if (q === "m") return [f, f + 2, f + 2, f, f, f];
      if (q === "m7") return [f, f + 2, f, f, f, f];
      if (q === "7") return [f, f + 2, f, f + 1, f, f];
      if (q === "maj7") return [f, -1, f + 1, f + 1, f, -1];
      if (q === "sus4" || q === "7sus4") return [f, f + 2, f + 2, f + 2, f, f];
      if (q === "dim" || q === "dim7" || q === "m7b5") return [f, -1, f, f, f - 1, -1];
      return [f, f + 2, f + 2, f + 1, f, f];
    }}

    // Standard 4-string Ukulele (G-C-E-A) open voicings + movable barre solver
    const UKULELE_OPEN = {{
      "C": [0,0,0,3], "Cm": [0,3,3,3], "C7": [0,0,0,1], "Cmaj7": [0,0,0,2], "Cm7": [3,3,3,3], "C6": [0,0,0,0], "Cadd9": [0,2,0,3], "Csus4": [0,0,1,3],
      "Db": [1,1,1,4], "C#": [1,1,1,4], "C#m": [1,4,4,4], "Dbm": [1,4,4,4],
      "D": [2,2,2,0], "Dm": [2,2,1,0], "D7": [2,2,2,3], "Dm7": [2,2,1,3], "Dmaj7": [2,2,2,4], "Dsus4": [0,2,3,0], "D6": [2,2,2,2],
      "Eb": [0,3,3,1], "D#": [0,3,3,1], "Ebm": [3,3,2,1], "Eb7": [3,3,3,4], "Ebmaj7": [3,3,3,5],
      "E": [4,4,4,2], "Em": [0,4,3,2], "E7": [1,2,0,2], "Em7": [0,2,0,2], "Emaj7": [1,3,0,2],
      "F": [2,0,1,0], "Fm": [1,0,1,3], "F7": [2,3,1,0], "Fm7": [1,3,1,3], "Fmaj7": [2,4,1,3], "F6": [2,2,1,3], "Fm6": [1,2,1,3], "Fsus4": [3,0,1,1],
      "F#": [3,1,2,1], "Gb": [3,1,2,1], "F#m": [2,1,2,0], "Gbm": [2,1,2,0], "F#m7": [2,4,2,4], "F#7": [3,4,2,4],
      "G": [0,2,3,2], "Gm": [0,2,3,1], "G7": [0,2,1,2], "Gm7": [0,2,1,1], "Gmaj7": [0,2,2,2], "Gsus4": [0,2,3,3], "G7sus4": [0,2,1,3], "G6": [0,2,0,2],
      "Ab": [5,3,4,3], "G#": [5,3,4,3], "Abm": [4,3,4,2], "G#m": [4,3,4,2], "Ab7": [1,3,2,3], "Abmaj7": [1,3,3,3],
      "A": [2,1,0,0], "Am": [2,0,0,0], "A7": [0,1,0,0], "Am7": [0,0,0,0], "Amaj7": [1,1,0,0], "Asus4": [2,2,0,0], "A6": [2,4,2,4],
      "Bb": [3,2,1,1], "A#": [3,2,1,1], "Bbm": [3,1,1,1], "Bb7": [1,2,1,1], "Bbm7": [1,1,1,1], "Bbmaj7": [3,2,1,0],
      "B": [4,3,2,2], "Bm": [4,2,2,2], "B7": [2,3,2,2], "Bm7": [2,2,2,2], "Bm7b5": [2,2,1,2], "Bmaj7": [4,3,2,1]
    }};

    function resolveUkuleleFrets(displayChord) {{
      const norm = displayChord.replace(/♯/g, "#").replace(/♭/g, "b");
      if (UKULELE_OPEN[norm]) return UKULELE_OPEN[norm];
      const baseOnly = norm.split("/")[0];
      if (UKULELE_OPEN[baseOnly]) return UKULELE_OPEN[baseOnly];
      const m = /^([A-G])([#b]?)(.*)$/.exec(baseOnly);
      if (!m) return null;
      const pc = (NAT_SEMI[LETTERS.indexOf(m[1])] + (m[2] === "#" ? 1 : m[2] === "b" ? -1 : 0) + 12) % 12;
      const q = m[3];
      // Movable Bb-shape (root pc=10 -> shift = (pc - 10 + 12) % 12) or C-shape
      const shift = (pc - 10 + 12) % 12;
      const baseShape =
        q === "m" ? [3, 1, 1, 1] :
        q === "m7" ? [1, 1, 1, 1] :
        (q === "7" || q === "9") ? [1, 2, 1, 1] :
        (q === "maj7" || q === "maj9") ? [3, 2, 1, 0] :
        (q === "sus4" || q === "7sus4") ? [3, 3, 1, 1] :
        (q === "dim" || q === "dim7") ? [0, 1, 0, 1] :
        q === "m7b5" ? [1, 1, 0, 1] :
        q === "aug" ? [3, 2, 2, 1] :
        [3, 2, 1, 1];
      const moved = baseShape.map(f => f + shift);
      const minF = Math.min(...moved);
      return minF >= 12 ? moved.map(f => f - 12) : moved;
    }}

    function buildChordGridSvg(frets, numStrings = 6) {{
      const played = frets.filter(f => f > 0);
      const minFret = played.length ? Math.min(...played) : 1;
      const maxFret = played.length ? Math.max(...played) : 4;
      const startFret = maxFret <= 4 ? 1 : minFret;
      const strGap = numStrings === 4 ? 12.5 : 9.5;
      const fretGap = 11.5;
      const gridW = (numStrings - 1) * strGap;
      const x0 = numStrings === 4 ? 25 : 24;
      const y0 = 16;
      const vbW = Math.max(76, x0 + gridW + 14);
      const svg = el("svg", {{ viewBox: `0 0 ${{vbW}} 74`, width: numStrings === 4 ? 72 : 78, height: 68 }});
      if (startFret === 1) {{
        svg.appendChild(el("line", {{ x1: x0, y1: y0, x2: x0 + gridW, y2: y0, stroke: "#0f172a", "stroke-width": 2.6 }}));
      }} else {{
        svg.appendChild(el("text", {{ x: x0 - 4, y: y0 + 9, "text-anchor": "end", "font-size": 8.5, "font-weight": 700, fill: "#475569" }}, `${{startFret}}fr`));
        svg.appendChild(el("line", {{ x1: x0, y1: y0, x2: x0 + gridW, y2: y0, stroke: "#94a3b8", "stroke-width": 1 }}));
      }}
      for (let r = 1; r <= 4; r++) {{
        const y = y0 + r * fretGap;
        svg.appendChild(el("line", {{ x1: x0, y1: y, x2: x0 + gridW, y2: y, stroke: "#cbd5e1", "stroke-width": 1 }}));
      }}
      for (let s = 0; s < numStrings; s++) {{
        const x = x0 + s * strGap;
        svg.appendChild(el("line", {{ x1: x, y1: y0, x2: x, y2: y0 + 4 * fretGap, stroke: "#64748b", "stroke-width": 1 }}));
        const f = frets[s];
        if (f < 0) {{
          svg.appendChild(el("text", {{ x, y: y0 - 4, "text-anchor": "middle", "font-size": 9, fill: "#94a3b8", "font-weight": 700 }}, "×"));
        }} else if (f === 0) {{
          svg.appendChild(el("circle", {{ cx: x, cy: y0 - 7, r: 2.7, fill: "none", stroke: "#475569", "stroke-width": 1.1 }}));
        }} else {{
          const rel = f - startFret + 1;
          if (rel >= 1 && rel <= 4) {{
            svg.appendChild(el("circle", {{ cx: x, cy: y0 + (rel - 0.5) * fretGap, r: 3.4, fill: "#1d4ed8" }}));
          }}
        }}
      }}
      return svg;
    }}

    function renderChordDiagrams(trState) {{
      const panel = document.getElementById("chord-diagrams");
      const chk = document.getElementById("chk-diagrams");
      if (!panel || !chk) return;
      if (!chk.checked) {{
        panel.classList.remove("open");
        panel.innerHTML = "";
        return;
      }}
      panel.classList.add("open");
      const seen = new Set();
      const uniqueChords = [];
      SCORE.bars.forEach(b => {{
        b.chords.forEach(ch => {{
          const disp = transposeChord(ch.c, trState);
          if (disp && disp !== "N.C." && !seen.has(disp)) {{
            seen.add(disp);
            uniqueChords.push(disp);
          }}
        }});
      }});
      panel.classList.toggle("card-collapsed", diagramsCollapsed);
      const isUke = diagInstrument === "ukulele";
      const titleTxt = isUke
        ? t("ukuleleDiagTitle", {{ key: trState.keyLabel, n: uniqueChords.length }})
        : t("guitarDiagTitle", {{ key: trState.keyLabel, n: uniqueChords.length }});
      const tuningTxt = isUke ? t("ukuleleTuning") : t("guitarTuning");
      const toggleDiagTxt = diagramsCollapsed ? `▸ ${{t("expand")}}` : `▾ ${{t("collapse")}}`;
      panel.innerHTML = `
        <div class="chord-summary-head">
          <div class="group">
            <strong class="collapsible-title" data-toggle-diag="1" style="color:var(--fg)">${{titleTxt}}</strong>
            <div class="seg-group" role="group" aria-label="Chord diagram instrument">
              <button data-diag-inst="guitar" class="seg-btn diag-inst-btn${{!isUke ? " active" : ""}}" style="height:24px;padding:0 9px;font-size:11.5px;">${{t("guitarTab")}}</button>
              <button data-diag-inst="ukulele" class="seg-btn diag-inst-btn${{isUke ? " active" : ""}}" style="height:24px;padding:0 9px;font-size:11.5px;">${{t("ukuleleTab")}}</button>
            </div>
          </div>
          <div class="group" style="gap:8px;">
            <span style="color:var(--muted)">${{tuningTxt}}</span>
            <button id="btn-toggle-diagrams" type="button" class="btn-collapse no-print" aria-expanded="${{!diagramsCollapsed}}">${{toggleDiagTxt}}</button>
          </div>
        </div>
      `;
      if (typeof panel.querySelectorAll === "function") {{
        panel.querySelectorAll(".diag-inst-btn").forEach((btn) => {{
          btn.addEventListener("click", () => {{
            diagInstrument = btn.getAttribute("data-diag-inst") || "guitar";
            diagramsCollapsed = false;
            renderChordDiagrams(buildTransposeState(transposeSemi, octaveShift));
          }});
        }});
        panel.querySelectorAll("[data-toggle-diag], #btn-toggle-diagrams").forEach((elToggle) => {{
          elToggle.addEventListener("click", () => {{
            diagramsCollapsed = !diagramsCollapsed;
            renderChordDiagrams(buildTransposeState(transposeSemi, octaveShift));
          }});
        }});
      }}
      const grid = document.createElement("div");
      grid.className = "chord-diagrams-grid";
      uniqueChords.forEach(sym => {{
        const frets = isUke ? resolveUkuleleFrets(sym) : resolveGuitarFrets(sym);
        if (!frets) return;
        const item = document.createElement("div");
        item.className = "chord-diag-item";
        const lbl = document.createElement("div");
        lbl.className = "chord-diag-name";
        lbl.textContent = sym;
        item.appendChild(lbl);
        item.appendChild(buildChordGridSvg(frets, isUke ? 4 : 6));
        grid.appendChild(item);
      }});
      panel.appendChild(grid);
    }}

    function drawTimeSig(g, x, beats, beatType) {{
      g.appendChild(el("text", {{
        x, y: STAFF_TOP + 17.5, "text-anchor": "middle",
        "font-family": "Georgia, 'Times New Roman', serif",
        "font-size": 21, "font-weight": 700, fill: "var(--score-ink)"
      }}, String(beats)));
      g.appendChild(el("text", {{
        x, y: STAFF_TOP + 37.5, "text-anchor": "middle",
        "font-family": "Georgia, 'Times New Roman', serif",
        "font-size": 21, "font-weight": 700, fill: "var(--score-ink)"
      }}, String(beatType)));
    }}

    function drawSegno(g, x, y) {{
      const sg = el("g", {{ transform: `translate(${{x}}, ${{y}})`, stroke: "var(--score-ink)", fill: "none" }});
      sg.appendChild(el("path", {{
        d: "M 3 -6.5 C -1 -8, -4.5 -5, -2.5 -2 C -0.5 0.5, 4 1, 3 5 C 2 7.5, -2 7.5, -4 5.5",
        "stroke-width": 1.6, "stroke-linecap": "round"
      }}));
      sg.appendChild(el("line", {{ x1: -5.5, y1: 6.5, x2: 5.5, y2: -6.5, "stroke-width": 1.3 }}));
      sg.appendChild(el("circle", {{ cx: -4.8, cy: -1.5, r: 1.3, fill: "var(--score-ink)", stroke: "none" }}));
      sg.appendChild(el("circle", {{ cx: 4.8, cy: 1.5, r: 1.3, fill: "var(--score-ink)", stroke: "none" }}));
      g.appendChild(sg);
    }}

    function drawRest(g, x, nt) {{
      const type = nt.type;
      if (type === "whole") {{
        g.appendChild(el("rect", {{ x: x - 6, y: STAFF_TOP + 10, width: 12, height: 5, fill: "var(--score-ink)" }}));
      }} else if (type === "half") {{
        g.appendChild(el("rect", {{ x: x - 6, y: STAFF_TOP + 15, width: 12, height: 5, fill: "var(--score-ink)" }}));
      }} else if (type === "quarter") {{
        const rg = el("g", {{ transform: `translate(${{x}}, ${{STAFF_TOP + 20}})`, fill: "none", stroke: "var(--score-ink)" }});
        rg.appendChild(el("path", {{
          d: "M -2 -12 L 3 -5 L -2.5 1.5 L 3.2 8.5 C 0 7.5, -3.5 9.5, -1.5 13",
          "stroke-width": 2.1, "stroke-linecap": "round", "stroke-linejoin": "round"
        }}));
        g.appendChild(rg);
      }} else if (type === "16th" || type === "32nd") {{
        const rg = el("g", {{ transform: `translate(${{x}}, ${{STAFF_TOP + 20}})`, fill: "none", stroke: "var(--score-ink)" }});
        rg.appendChild(el("circle", {{ cx: -2.2, cy: -6.5, r: 2.0, fill: "var(--score-ink)", stroke: "none" }}));
        rg.appendChild(el("circle", {{ cx: -3.5, cy: 0.0, r: 2.0, fill: "var(--score-ink)", stroke: "none" }}));
        rg.appendChild(el("path", {{
          d: "M -1.6 -5.5 C 1 -4.5, 3 -6.5, 4.2 -8.5 L -1.5 12 M -2.8 0.8 C 0 1.6, 2 -0.3, 3.0 -2.0",
          "stroke-width": 1.55, "stroke-linecap": "round"
        }}));
        g.appendChild(rg);
      }} else {{
        const rg = el("g", {{ transform: `translate(${{x}}, ${{STAFF_TOP + 20}})`, fill: "none", stroke: "var(--score-ink)" }});
        rg.appendChild(el("circle", {{ cx: -2.8, cy: -4.5, r: 2.2, fill: "var(--score-ink)", stroke: "none" }}));
        rg.appendChild(el("path", {{
          d: "M -2.2 -3.5 C 1 -2.5, 3 -4.5, 4.2 -7 L -0.5 10.5",
          "stroke-width": 1.65, "stroke-linecap": "round"
        }}));
        g.appendChild(rg);
      }}
      if (nt.dots > 0) {{
        g.appendChild(el("circle", {{ cx: x + 8.5, cy: STAFF_TOP + 15, r: 1.9, fill: "var(--score-ink)" }}));
      }}
    }}

    function drawLedgerLines(g, x, staffStep) {{
      if (staffStep <= -2) {{
        for (let s = -2; s >= staffStep; s -= 2) {{
          const y = stepToY(s);
          g.appendChild(el("line", {{ x1: x - 9, y1: y, x2: x + 9, y2: y, stroke: "var(--score-ink)", "stroke-width": 1.15 }}));
        }}
      }} else if (staffStep >= 10) {{
        for (let s = 10; s <= staffStep; s += 2) {{
          const y = stepToY(s);
          g.appendChild(el("line", {{ x1: x - 9, y1: y, x2: x + 9, y2: y, stroke: "var(--score-ink)", "stroke-width": 1.15 }}));
        }}
      }}
    }}

    function drawNotehead(g, x, y, nt) {{
      if (nt.slash) {{
        g.appendChild(el("polygon", {{
          points: `${{x - 5.5}},${{y + 4.5}} ${{x + 1.5}},${{y - 5.5}} ${{x + 5.5}},${{y - 4.5}} ${{x - 1.5}},${{y + 5.5}}`,
          fill: "var(--score-ink)"
        }}));
        return;
      }}
      if (nt.type === "whole") {{
        g.appendChild(el("ellipse", {{
          cx: x, cy: y, rx: 6.4, ry: 4.4, fill: "none", stroke: "var(--score-ink)", "stroke-width": 1.85
        }}));
        g.appendChild(el("ellipse", {{
          cx: x, cy: y, rx: 3.0, ry: 3.7, transform: `rotate(24 ${{x}} ${{y}})`,
          fill: "none", stroke: "var(--score-ink)", "stroke-width": 0.9
        }}));
      }} else if (nt.type === "half") {{
        g.appendChild(el("ellipse", {{
          cx: x, cy: y, rx: 5.6, ry: 4.0, transform: `rotate(-22 ${{x}} ${{y}})`,
          fill: "none", stroke: "var(--score-ink)", "stroke-width": 1.8
        }}));
      }} else {{
        g.appendChild(el("ellipse", {{
          cx: x, cy: y, rx: 5.3, ry: 3.9, transform: `rotate(-22 ${{x}} ${{y}})`,
          fill: "var(--score-ink)"
        }}));
      }}
    }}

    function drawDots(g, x, staffStep, count) {{
      const dotY = (staffStep % 2 === 0) ? stepToY(staffStep) - 3.2 : stepToY(staffStep);
      for (let k = 0; k < count; k++) {{
        g.appendChild(el("circle", {{ cx: x + 9.2 + k * 4.6, cy: dotY, r: 1.9, fill: "var(--score-ink)" }}));
      }}
    }}

    function drawFlag(g, stemX, stemEndY, dir, flagCount) {{
      for (let f = 0; f < flagCount; f++) {{
        const dy = dir === 1 ? f * 6.5 : -f * 6.5;
        const y0 = stemEndY + dy;
        const path = dir === 1
          ? `M ${{stemX}} ${{y0}} C ${{stemX + 3}} ${{y0 + 5}}, ${{stemX + 9}} ${{y0 + 9}}, ${{stemX + 6.5}} ${{y0 + 16}}`
          : `M ${{stemX}} ${{y0}} C ${{stemX + 3}} ${{y0 - 5}}, ${{stemX + 9}} ${{y0 - 9}}, ${{stemX + 6.5}} ${{y0 - 16}}`;
        g.appendChild(el("path", {{
          d: path, fill: "none", stroke: "var(--score-ink)", "stroke-width": 1.9, "stroke-linecap": "round"
        }}));
      }}
    }}

    function drawTie(g, x1, x2, y, stemDir) {{
      const sign = stemDir === 1 ? 1 : -1;
      const yOff = y + sign * 6.5;
      const bow = Math.min(11, Math.max(6.2, (x2 - x1) * 0.16)) * sign;
      const midX = (x1 + x2) / 2;
      g.appendChild(el("path", {{
        d: `M ${{x1}} ${{yOff}} Q ${{midX}} ${{yOff + bow}} ${{x2}} ${{yOff}}`,
        fill: "none", stroke: "var(--score-ink)", "stroke-width": 1.6, "stroke-linecap": "round"
      }}));
    }}

    function drawBarlineY(g, x, kind, yTop, yBot) {{
      const yMid = (yTop + yBot) / 2;
      if (kind === "final") {{
        g.appendChild(el("line", {{ x1: x - 5.5, y1: yTop, x2: x - 5.5, y2: yBot, stroke: "var(--score-ink)", "stroke-width": 1.2 }}));
        g.appendChild(el("line", {{ x1: x - 1.5, y1: yTop, x2: x - 1.5, y2: yBot, stroke: "var(--score-ink)", "stroke-width": 3.5 }}));
      }} else if (kind === "double") {{
        g.appendChild(el("line", {{ x1: x - 4.5, y1: yTop, x2: x - 4.5, y2: yBot, stroke: "var(--score-ink)", "stroke-width": 1.2 }}));
        g.appendChild(el("line", {{ x1: x - 0.8, y1: yTop, x2: x - 0.8, y2: yBot, stroke: "var(--score-ink)", "stroke-width": 1.2 }}));
      }} else if (kind === "repeatEnd") {{
        g.appendChild(el("line", {{ x1: x - 5.5, y1: yTop, x2: x - 5.5, y2: yBot, stroke: "var(--score-ink)", "stroke-width": 1.2 }}));
        g.appendChild(el("line", {{ x1: x - 1.5, y1: yTop, x2: x - 1.5, y2: yBot, stroke: "var(--score-ink)", "stroke-width": 3.5 }}));
        g.appendChild(el("circle", {{ cx: x - 10, cy: yMid - 5, r: 2.0, fill: "var(--score-ink)" }}));
        g.appendChild(el("circle", {{ cx: x - 10, cy: yMid + 5, r: 2.0, fill: "var(--score-ink)" }}));
      }} else if (kind === "repeatStart") {{
        g.appendChild(el("line", {{ x1: x + 1.5, y1: yTop, x2: x + 1.5, y2: yBot, stroke: "var(--score-ink)", "stroke-width": 3.5 }}));
        g.appendChild(el("line", {{ x1: x + 5.5, y1: yTop, x2: x + 5.5, y2: yBot, stroke: "var(--score-ink)", "stroke-width": 1.2 }}));
        g.appendChild(el("circle", {{ cx: x + 10, cy: yMid - 5, r: 2.0, fill: "var(--score-ink)" }}));
        g.appendChild(el("circle", {{ cx: x + 10, cy: yMid + 5, r: 2.0, fill: "var(--score-ink)" }}));
      }} else {{
        g.appendChild(el("line", {{ x1: x, y1: yTop, x2: x, y2: yBot, stroke: "var(--score-ink)", "stroke-width": 1.15 }}));
      }}
    }}

    function drawChordLabel(g, x, y, text) {{
      const t = el("text", {{ x, y, class: "chord-text", "font-size": 15 }});
      const slashParts = text.split("/");
      const m = /^([A-G][♯♭]?)(m|maj|sus|dim|aug|add)?(7|9|11|13|6|4|2)?(.*)$/.exec(slashParts[0]);
      if (m) {{
        t.appendChild(el("tspan", {{}}, m[1]));
        if (m[2]) t.appendChild(el("tspan", {{ "font-size": 13 }}, m[2]));
        if (m[3]) t.appendChild(el("tspan", {{ "font-size": 11.5, dy: -3.5 }}, m[3]));
        if (m[4]) t.appendChild(el("tspan", {{ "font-size": 11.5, dy: m[3] ? 3.5 : 0 }}, m[4]));
        if (slashParts.length > 1) {{
          t.appendChild(el("tspan", {{ "font-size": 13, dy: (m[3] && !m[4]) ? 3.5 : 0 }}, "/" + slashParts[1]));
        }}
      }} else {{
        t.textContent = text;
      }}
      g.appendChild(t);
    }}

    function beamLevelForType(type) {{
      if (type === "eighth") return 1;
      if (type === "16th") return 2;
      if (type === "32nd") return 3;
      return 0;
    }}

    // =========================================================================
    // 3. STATE & RENDERING
    // =========================================================================
    let transposeSemi = 0;
    let octaveShift = 0;
    let activeInstrument = "C"; // "C" | "Bb" | "Eb" | "F" | ""
    let currentClef = "treble"; // "treble" | "bass"
    let diagInstrument = "guitar"; // "guitar" | "ukulele"
    let summaryCollapsed = false;
    let diagramsCollapsed = false;
    let currentOverlay = "jianpu";
    let viewMode = "scroll"; // "scroll" | "page" | "spread"
    let currentPageIdx = 0;
    let isStageMode = false;
    let wakeLockSentinel = null;
    let autoScrollRaf = null;
    let autoScrollLastTs = 0;
    let renderedSystemMeta = [];
    let plannedPages = [];
    const barHitRects = new Map(); // bar.idx -> SVGRectElement
    const barToPageIdx = new Map(); // bar.idx -> pageIdx
    const barToSectionName = new Map(); // bar.idx -> section label
    let showAutoFixMarks = true;
    let selectedAutoFixBarIdx = null;

    async function syncWakeLock() {{
      const chkAuto = document.getElementById("chk-autoscroll");
      const needLock = isPlaying || isStageMode || Boolean(chkAuto && chkAuto.checked);
      if (typeof navigator === "undefined" || !navigator.wakeLock || typeof navigator.wakeLock.request !== "function") return;
      try {{
        if (needLock && !wakeLockSentinel) {{
          wakeLockSentinel = await navigator.wakeLock.request("screen");
          wakeLockSentinel.addEventListener("release", () => {{ wakeLockSentinel = null; }});
        }} else if (!needLock && wakeLockSentinel) {{
          const s = wakeLockSentinel;
          wakeLockSentinel = null;
          await s.release();
        }}
      }} catch (_) {{}}
    }}

    function computeSystemMeta(group, sysIdx, wrapEl, svgH, trState) {{
      const firstBar = SCORE.bars[group[0]];
      const lastBar = SCORE.bars[group[group.length - 1]];
      const lastNt = lastBar && lastBar.notes && lastBar.notes.length ? lastBar.notes[lastBar.notes.length - 1] : null;
      const endsWithRest = Boolean(!lastNt || !lastNt.p || lastNt.d >= 2);
      const startsSection = (firstBar && firstBar.section) ? String(firstBar.section) : "";
      const firstChords = [];
      const lyricChars = [];
      group.forEach((bIdx) => {{
        const b = SCORE.bars[bIdx];
        if (!b) return;
        (b.chords || []).forEach((ch) => {{
          if (firstChords.length < 4) {{
            const sym = transposeChord(ch.c || ch.s || "", trState);
            if (sym && firstChords[firstChords.length - 1] !== sym) firstChords.push(sym);
          }}
        }});
        if (lyricChars.length < 16) {{
          (b.notes || []).forEach((nt) => {{
            const t = (nt.l1 && nt.l1 !== "_" && nt.l1 !== "—") ? nt.l1 : "";
            if (t && lyricChars.length < 16) lyricChars.push(t);
          }});
        }}
      }});
      let joinedLyric = "";
      lyricChars.forEach((tok) => {{
        if (!joinedLyric) {{
          joinedLyric = tok;
        }} else if (joinedLyric.endsWith("-")) {{
          joinedLyric = joinedLyric.slice(0, -1) + tok;
        }} else if (tok.charCodeAt(0) > 255 && joinedLyric.charCodeAt(joinedLyric.length - 1) > 255) {{
          joinedLyric += tok;
        }} else {{
          joinedLyric += " " + tok;
        }}
      }});
      const hasCjk = /[\u3000-\u9fff]/.test(joinedLyric);
      return {{
        sysIdx,
        bars: group,
        firstBarId: firstBar ? firstBar.id : 1,
        lastBarId: lastBar ? lastBar.id : 1,
        startsSection,
        endsWithRest,
        firstChords,
        firstLyric: joinedLyric.replace(/-+$/, "").slice(0, hasCjk ? 12 : 24).trim(),
        svgH,
        wrap: wrapEl
      }};
    }}

    function planSmartPages(metaList, compactMode, showStaff) {{
      const CW = 1240;
      const CH = 1754;
      const MARGIN_X = compactMode ? 44 : 58;
      const MARGIN_TOP = compactMode ? 36 : 54;
      const MARGIN_BOT = compactMode ? 76 : 86; // room for V.S. turn cue + bold page number
      const CONTENT_W = CW - MARGIN_X * 2;
      const scale = compactMode ? 0.80 : 1.0;
      const sysGap = compactMode ? 2 : (showStaff ? 7 : 10);
      const page1Start = MARGIN_TOP + (compactMode ? 120 : 164);
      const pageNStart = MARGIN_TOP + (compactMode ? 34 : 44);

      const items = metaList.map((m) => {{
        const drawW = CONTENT_W * scale;
        return {{
          meta: m,
          drawW,
          drawH: (m.svgH / VIEW_W) * drawW
        }};
      }});
      const avgH = items.length ? (items.reduce((a, x) => a + x.drawH, 0) / items.length) : 180;

      const pages = [];
      let cur = [];
      let curY = page1Start;

      for (let i = 0; i < items.length; i++) {{
        const it = items[i];
        const maxBottom = CH - MARGIN_BOT;
        const willOverflow = cur.length > 0 && (curY + it.drawH > maxBottom);

        // Rule 1: Avoid orphan section header at very bottom of a page
        const isOrphanSection = (
          !willOverflow &&
          cur.length >= 2 &&
          Boolean(it.meta.startsSection) &&
          i < items.length - 1 &&
          (maxBottom - (curY + it.drawH + sysGap)) < (avgH * 0.82)
        );

        if (willOverflow || isOrphanSection) {{
          // Rule 2: Rest-aware page-turn break (V.S. preference)
          let carried = null;
          if (willOverflow && cur.length >= 4) {{
            const lastOnPage = cur[cur.length - 1];
            const prevOnPage = cur[cur.length - 2];
            if (!lastOnPage.meta.endsWithRest && prevOnPage.meta.endsWithRest && !lastOnPage.meta.startsSection) {{
              carried = cur.pop();
            }}
          }}
          pages.push(cur);
          cur = [];
          curY = pageNStart;
          if (carried) {{
            cur.push({{ ...carried, y: curY }});
            curY += carried.drawH + sysGap;
          }}
        }}
        cur.push({{ ...it, y: curY }});
        curY += it.drawH + sysGap;
      }}
      if (cur.length > 0) pages.push(cur);

      // Rule 3: Anti-orphan trailing 1-system page rebalance when feasible
      if (pages.length >= 2 && pages[pages.length - 1].length === 1) {{
        const prevP = pages[pages.length - 2];
        const lastP = pages[pages.length - 1];
        if (prevP.length >= 5 && !prevP[prevP.length - 1].meta.startsSection) {{
          const moved = prevP.pop();
          lastP.unshift(moved);
          let y = pageNStart;
          lastP.forEach((entry) => {{
            entry.y = y;
            y += entry.drawH + sysGap;
          }});
        }}
      }}

      return {{ pages, CW, CH, MARGIN_X, MARGIN_TOP, MARGIN_BOT, CONTENT_W, scale, compactMode }};
    }}

    function buildTurnCueInfo(nextPage, showLyrics) {{
      if (!nextPage || !nextPage.length) return null;
      const m = nextPage[0].meta;
      const secPart = m.startsSection ? `[${{m.startsSection}}] ` : "";
      const chordStr = m.firstChords.length ? m.firstChords.join(" – ") : "";
      const lyricStr = (showLyrics && m.firstLyric)
        ? (currentLang === "en" ? `"${{m.firstLyric}}…"` : `「${{m.firstLyric}}…」`)
        : "";
      return {{
        barLabel: `m.${{m.firstBarId}}`,
        section: m.startsSection,
        chords: chordStr,
        lyric: lyricStr,
        plainText: `${{t("turnCueBadge")}} → m.${{m.firstBarId}} ${{secPart}}${{chordStr}}${{lyricStr ? "  " + lyricStr : ""}}`.trim()
      }};
    }}

    function renderSectionNav() {{
      const nav = document.getElementById("section-nav");
      if (!nav) return;
      const seen = [];
      barToSectionName.clear();
      let activeSec = "";
      SCORE.bars.forEach((b) => {{
        if (b.section) {{
          activeSec = b.section;
          seen.push({{ name: b.section, barIdx: b.idx, barId: b.id }});
        }}
        if (activeSec) barToSectionName.set(b.idx, activeSec);
      }});
      if (seen.length < 2) {{
        nav.style.display = "none";
        return;
      }}
      nav.style.display = "flex";
      nav.innerHTML = `<span class="section-nav-label">${{t("secJump")}}</span>`;
      seen.forEach((sec) => {{
        const btn = document.createElement("button");
        btn.className = "sec-pill";
        btn.setAttribute("data-sec-bar", String(sec.barIdx));
        btn.textContent = `${{sec.name}} (m.${{sec.barId}})`;
        btn.title = t("secJumpTitle", {{ name: sec.name, bar: sec.barId }});
        btn.addEventListener("click", () => jumpToBar(sec.barIdx));
        nav.appendChild(btn);
      }});
    }}

    function renderAutoFixBanner() {{
      const banner = document.getElementById("autofix-banner");
      if (!banner) return;
      const fixedBars = SCORE.bars.filter((b) => Boolean(b.autoFix));
      if (!fixedBars.length) {{
        banner.classList.remove("visible");
        banner.style.display = "none";
        banner.innerHTML = "";
        return;
      }}
      banner.style.display = "";
      banner.classList.add("visible");
      banner.innerHTML = "";

      const head = document.createElement("div");
      head.className = "autofix-head";
      const titleSpan = document.createElement("span");
      titleSpan.className = "autofix-title";
      titleSpan.textContent = t("autoFixBannerTitle", {{ n: fixedBars.length }});
      head.appendChild(titleSpan);

      const toggleBtn = document.createElement("button");
      toggleBtn.id = "btn-toggle-autofix";
      toggleBtn.type = "button";
      toggleBtn.className = "autofix-toggle";
      toggleBtn.textContent = showAutoFixMarks ? t("autoFixHide") : t("autoFixShow");
      toggleBtn.addEventListener("click", () => {{
        showAutoFixMarks = !showAutoFixMarks;
        renderScore();
      }});
      head.appendChild(toggleBtn);
      banner.appendChild(head);

      const pillsWrap = document.createElement("div");
      pillsWrap.className = "autofix-pills";
      fixedBars.forEach((b) => {{
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "autofix-pill" + (selectedAutoFixBarIdx === b.idx ? " active" : "");
        btn.setAttribute("data-autofix-bar", String(b.idx));
        const deltaM = String(b.autoFix).match(/([+-][0-9.]+)/);
        btn.textContent = deltaM ? `m.${{b.id}} (${{deltaM[1]}})` : `m.${{b.id}}`;
        btn.title = t("autoFixPillTip", {{ bar: b.id, note: b.autoFix }});
        btn.addEventListener("click", () => {{
          selectedAutoFixBarIdx = b.idx;
          renderAutoFixBanner();
          jumpToBar(b.idx);
        }});
        pillsWrap.appendChild(btn);
      }});
      banner.appendChild(pillsWrap);

      const detail = document.createElement("div");
      detail.id = "autofix-detail";
      detail.className = "autofix-detail";
      const activeFixed = fixedBars.find((b) => b.idx === selectedAutoFixBarIdx);
      if (activeFixed) {{
        detail.textContent = `m.${{activeFixed.id}}: ${{activeFixed.autoFix}}`;
      }} else if (fixedBars.length <= 3) {{
        detail.textContent = fixedBars.map((b) => `m.${{b.id}}: ${{b.autoFix}}`).join("  ·  ");
      }} else {{
        detail.textContent = t("autoFixHint");
      }}
      banner.appendChild(detail);
    }}

    function jumpToBar(barIdx) {{
      const targetPage = barToPageIdx.get(barIdx);
      if (viewMode !== "scroll" && typeof targetPage === "number") {{
        goToPage(targetPage);
      }}
      highlightBar(barIdx);
      if (viewMode === "scroll" && barHitRects.has(barIdx)) {{
        const rect = barHitRects.get(barIdx);
        if (typeof rect.getBoundingClientRect === "function" && typeof window.scrollTo === "function") {{
          const tb = document.getElementById("sticky-toolbar");
          const topOff = (tb && typeof tb.getBoundingClientRect === "function") ? tb.getBoundingClientRect().bottom + 18 : 96;
          const y = (window.scrollY || 0) + rect.getBoundingClientRect().top - topOff;
          window.scrollTo({{ top: Math.max(0, y), behavior: "smooth" }});
        }}
      }}
    }}

    function goToPage(pIdx) {{
      const total = plannedPages.length;
      if (total <= 0) return;
      if (viewMode === "spread") {{
        const evenIdx = Math.floor(Math.max(0, Math.min(total - 1, pIdx)) / 2) * 2;
        currentPageIdx = evenIdx;
      }} else {{
        currentPageIdx = Math.max(0, Math.min(total - 1, pIdx));
      }}
      applyCurrentViewDOM();
      if (viewMode !== "scroll" && typeof window.scrollTo === "function") {{
        const surf = document.getElementById("score-surface");
        if (surf && typeof surf.getBoundingClientRect === "function") {{
          const tb = document.getElementById("sticky-toolbar");
          const topOff = (tb && typeof tb.getBoundingClientRect === "function") ? tb.getBoundingClientRect().bottom + 10 : 72;
          const y = (window.scrollY || 0) + surf.getBoundingClientRect().top - topOff;
          if (y < (window.scrollY || 0) - 20) window.scrollTo({{ top: Math.max(0, y), behavior: "smooth" }});
        }}
      }}
    }}

    function stepPage(delta) {{
      if (viewMode === "scroll") {{
        if (typeof window.scrollBy === "function") {{
          const stepPx = Math.round((window.innerHeight || 760) * 0.72) * delta;
          window.scrollBy({{ top: stepPx, behavior: "smooth" }});
        }}
        return;
      }}
      const inc = viewMode === "spread" ? delta * 2 : delta;
      goToPage(currentPageIdx + inc);
    }}

    function applyCurrentViewDOM() {{
      const root = document.getElementById("systems-root");
      const stageWrap = document.getElementById("score-stage-wrap");
      const navBar = document.getElementById("page-nav-bar");
      const turnBanner = document.getElementById("turn-cue-banner");
      const stickyCtl = document.getElementById("sticky-page-ctl");
      const lblSticky = document.getElementById("lbl-sticky-page");
      const lblInfo = document.getElementById("lbl-page-info");
      const btnPrev = document.getElementById("btn-page-prev");
      const btnNext = document.getElementById("btn-page-next");
      const tapPrev = document.getElementById("tap-prev");
      const tapNext = document.getElementById("tap-next");
      if (!root) return;

      const total = plannedPages.length;
      const showLyrics = Boolean(document.getElementById("chk-lyrics") && document.getElementById("chk-lyrics").checked);
      const trState = buildTransposeState(transposeSemi, octaveShift);

      // Re-attach all system wraps cleanly into root according to viewMode
      root.innerHTML = "";
      root.classList.remove("view-page", "view-spread");

      if (viewMode === "scroll") {{
        plannedPages.forEach((pageEntries, pIdx) => {{
          if (pIdx > 0) {{
            const br = document.createElement("div");
            br.className = "page-break-hint";
            const cue = buildTurnCueInfo(pageEntries, showLyrics);
            const firstM = pageEntries[0].meta;
            br.innerHTML = `<span><strong>${{t("pageOf", {{ p: pIdx + 1, n: total }})}}</strong> · ${{SCORE.title}} (${{trState.keyLabel}})</span><span>${{firstM.startsSection ? `[${{firstM.startsSection}}] ` : ""}}m.${{firstM.firstBarId}}${{cue && cue.chords ? " · " + cue.chords : ""}}</span>`;
            root.appendChild(br);
          }}
          pageEntries.forEach((entry) => {{
            entry.meta.wrap.classList.remove("page-hidden");
            root.appendChild(entry.meta.wrap);
          }});
        }});
        if (stageWrap) stageWrap.classList.remove("paged-active");
        if (navBar) navBar.classList.remove("visible");
        if (turnBanner) turnBanner.classList.remove("visible");
        if (stickyCtl) stickyCtl.classList.toggle("visible", isStageMode && total > 1);
        if (lblSticky) lblSticky.textContent = t("pagesShort", {{ n: total }});
        return;
      }}

      if (currentPageIdx >= total) currentPageIdx = Math.max(0, total - 1);
      if (viewMode === "spread") {{
        currentPageIdx = Math.floor(currentPageIdx / 2) * 2;
        root.classList.add("view-spread");
        const visibleSet = new Set([currentPageIdx, currentPageIdx + 1]);
        [currentPageIdx, currentPageIdx + 1].forEach((pIdx, colPos) => {{
          if (pIdx >= total) return;
          const col = document.createElement("div");
          col.className = "spread-col";
          const hd = document.createElement("div");
          hd.className = "spread-col-head";
          const firstB = plannedPages[pIdx][0].meta.firstBarId;
          const lastB = plannedPages[pIdx][plannedPages[pIdx].length - 1].meta.lastBarId;
          hd.innerHTML = `<span>${{colPos === 0 ? t("leftPage") : t("rightPage")}} · ${{t("pageOf", {{ p: pIdx + 1, n: total }})}}</span><span>m.${{firstB}}–${{lastB}}</span>`;
          col.appendChild(hd);
          plannedPages[pIdx].forEach((entry) => {{
            entry.meta.wrap.classList.remove("page-hidden");
            col.appendChild(entry.meta.wrap);
          }});
          root.appendChild(col);
        }});
        // Keep hidden pages in DOM for seamless printing & PDF export
        plannedPages.forEach((pageEntries, pIdx) => {{
          if (visibleSet.has(pIdx)) return;
          pageEntries.forEach((entry) => {{
            entry.meta.wrap.classList.add("page-hidden");
            root.appendChild(entry.meta.wrap);
          }});
        }});
      }} else {{
        root.classList.add("view-page");
        plannedPages.forEach((pageEntries, pIdx) => {{
          const isCur = pIdx === currentPageIdx;
          pageEntries.forEach((entry) => {{
            entry.meta.wrap.classList.toggle("page-hidden", !isCur);
            root.appendChild(entry.meta.wrap);
          }});
        }});
      }}

      const lastShownIdx = viewMode === "spread" ? Math.min(total - 1, currentPageIdx + 1) : currentPageIdx;
      const hasPrev = currentPageIdx > 0;
      const hasNext = lastShownIdx < total - 1;
      const pageLabel = (viewMode === "spread" && lastShownIdx > currentPageIdx)
        ? t("pagesRangeOf", {{ a: currentPageIdx + 1, b: lastShownIdx + 1, n: total }})
        : t("pageOf", {{ p: currentPageIdx + 1, n: total }});
      const compactLbl = (viewMode === "spread" && lastShownIdx > currentPageIdx)
        ? `${{currentPageIdx + 1}}-${{lastShownIdx + 1}}/${{total}}`
        : `${{currentPageIdx + 1}}/${{total}}`;

      if (stageWrap) stageWrap.classList.add("paged-active");
      if (navBar) navBar.classList.add("visible");
      if (stickyCtl) stickyCtl.classList.add("visible");
      if (lblInfo) lblInfo.textContent = pageLabel;
      if (lblSticky) lblSticky.textContent = compactLbl;
      if (btnPrev) btnPrev.disabled = !hasPrev;
      if (btnNext) btnNext.disabled = !hasNext;
      if (tapPrev) tapPrev.classList.toggle("disabled", !hasPrev);
      if (tapNext) tapNext.classList.toggle("disabled", !hasNext);

      // Update courtesy V.S. next-page lookahead banner
      if (turnBanner) {{
        if (hasNext) {{
          const cue = buildTurnCueInfo(plannedPages[lastShownIdx + 1], showLyrics);
          if (cue) {{
            turnBanner.innerHTML = `
              <div>
                <span class="turn-cue-badge">${{t("turnCueBadge")}}</span>
                <strong>${{t("pageN", {{ p: lastShownIdx + 2 }})}}</strong> · ${{cue.barLabel}} ${{cue.section ? `[${{cue.section}}]` : ""}}
                ${{cue.chords ? `<span class="turn-cue-chords"> ${{cue.chords}}</span>` : ""}}
                ${{cue.lyric ? `<span style="margin-left:6px;color:#334155">${{cue.lyric}}</span>` : ""}}
              </div>
              <span style="font-weight:700;white-space:nowrap;">${{t("turnCueNext")}}</span>
            `;
            turnBanner.classList.add("visible");
          }}
        }} else {{
          turnBanner.classList.remove("visible");
        }}
      }}
    }}

    function startAutoScrollLoop() {{
      if (autoScrollRaf) return;
      autoScrollLastTs = 0;
      const tick = (ts) => {{
        const chk = document.getElementById("chk-autoscroll");
        if (!chk || !chk.checked) {{
          autoScrollRaf = null;
          syncWakeLock();
          return;
        }}
        if (autoScrollLastTs) {{
          const dt = Math.min(0.1, (ts - autoScrollLastTs) / 1000);
          const bpm = parseInt((document.getElementById("rng-bpm") || {{ value: SCORE.tempo }}).value, 10) || SCORE.tempo;
          const pxPerSec = Math.max(12, (bpm / 60) * 16);
          if (typeof window.scrollBy === "function") {{
            window.scrollBy(0, pxPerSec * dt);
          }}
          if (typeof document !== "undefined" && document.documentElement && typeof window.scrollY === "number") {{
            const maxY = document.documentElement.scrollHeight - (window.innerHeight || 800);
            if (window.scrollY >= maxY - 2) {{
              chk.checked = false;
              autoScrollRaf = null;
              syncWakeLock();
              return;
            }}
          }}
        }}
        autoScrollLastTs = ts;
        if (typeof requestAnimationFrame === "function") {{
          autoScrollRaf = requestAnimationFrame(tick);
        }}
      }};
      syncWakeLock();
      if (typeof requestAnimationFrame === "function") {{
        autoScrollRaf = requestAnimationFrame(tick);
      }}
    }}

    function stopAutoScrollLoop() {{
      if (autoScrollRaf && typeof cancelAnimationFrame === "function") {{
        cancelAnimationFrame(autoScrollRaf);
      }}
      autoScrollRaf = null;
      const chk = document.getElementById("chk-autoscroll");
      if (chk) chk.checked = false;
      syncWakeLock();
    }}

    function toggleStageMode(forceVal) {{
      isStageMode = typeof forceVal === "boolean" ? forceVal : !isStageMode;
      if (document.body && document.body.classList) {{
        document.body.classList.toggle("stage-mode", isStageMode);
      }}
      const btn = document.getElementById("btn-stage");
      if (btn) {{
        btn.textContent = isStageMode ? t("exitStage") : t("stage");
        btn.classList.toggle("btn-stage-active", isStageMode);
      }}
      applyCurrentViewDOM();
      syncWakeLock();
    }}

    function syncInstrumentPresetUI() {{
      if (typeof document.querySelectorAll !== "function") return;
      document.querySelectorAll(".inst-btn[data-inst]").forEach((btn) => {{
        btn.classList.toggle("active", btn.getAttribute("data-inst") === activeInstrument);
      }});
    }}

    function populateTransposeSelect() {{
      const sel = document.getElementById("sel-transpose");
      sel.innerHTML = "";
      for (let s = -6; s <= 7; s++) {{
        const st = buildTransposeState(s, octaveShift);
        const opt = document.createElement("option");
        opt.value = String(s);
        const sign = s > 0 ? `+${{s}}` : String(s);
        opt.textContent = s === 0
          ? `0 (${{st.keyLabel}} · ${{st.sigText}})`
          : `${{sign}} → ${{st.keyLabel}} (${{st.sigText}})`;
        if (s === transposeSemi) opt.selected = true;
        sel.appendChild(opt);
      }}
      const octLbl = document.getElementById("lbl-octave");
      if (octLbl) octLbl.textContent = octaveShift === 0 ? "0" : (octaveShift > 0 ? `+${{octaveShift}}` : String(octaveShift));
      const octDown = document.getElementById("btn-oct-down");
      const octUp = document.getElementById("btn-oct-up");
      if (octDown) octDown.disabled = octaveShift <= -2;
      if (octUp) octUp.disabled = octaveShift >= 2;
      document.getElementById("btn-tr-reset").style.display = (transposeSemi === 0 && octaveShift === 0) ? "none" : "inline-flex";
      document.getElementById("btn-tr-down").disabled = transposeSemi <= -6;
      document.getElementById("btn-tr-up").disabled = transposeSemi >= 7;
      syncInstrumentPresetUI();
    }}

    function computePitchRange(trState) {{
      let minTp = null;
      let maxTp = null;
      SCORE.bars.forEach(b => {{
        b.notes.forEach(nt => {{
          if (nt.p) {{
            const tp = transposePitch(nt.p, trState);
            if (tp) {{
              if (!minTp || tp.midi < minTp.midi) minTp = tp;
              if (!maxTp || tp.midi > maxTp.midi) maxTp = tp;
            }}
          }}
        }});
      }});
      if (!minTp || !maxTp) return "";
      return `${{formatPitchName(minTp)}} – ${{formatPitchName(maxTp)}}`;
    }}

    function getModeSubtitle(showStaff, showLyrics) {{
      const parts = [];
      if (showStaff) parts.push(currentClef === "bass" ? `𝄢 ${{t("modeStaff")}}` : t("modeStaff"));
      if (currentOverlay === "jianpu") parts.push(t("modeJianpu"));
      else if (currentOverlay === "notes") parts.push(t("modeNotes"));
      parts.push("Chords");
      if (showLyrics) parts.push(t("modeLyrics"));
      const sub = SCORE.subtitle ? `${{SCORE.subtitle}} — ` : "";
      return `${{sub}}Lead Sheet (${{parts.join(" + ")}})`;
    }}

    function renderChordSummary(trState) {{
      const box = document.getElementById("chord-summary");
      if (!SCORE.chordSummary || SCORE.chordSummary.length === 0) {{
        box.style.display = "none";
        return;
      }}
      box.style.display = "block";
      box.classList.toggle("card-collapsed", summaryCollapsed);
      const rowsHtml = SCORE.chordSummary.map(sec => {{
        const trLine = sec.chords.map(c => transposeChord(c, trState)).join("  –  ");
        return `<div class="chord-prog-line"><span class="chord-prog-name">${{sec.name}}:</span><span class="chord-prog-val">${{trLine}}</span></div>`;
      }}).join("");
      const bpm = document.getElementById("rng-bpm").value;
      const toggleSumTxt = summaryCollapsed ? `▸ ${{t("expand")}}` : `▾ ${{t("collapse")}}`;
      box.innerHTML = `
        <div class="chord-summary-head">
          <strong class="collapsible-title" data-toggle-summary="1" style="color:var(--fg)">${{t("chordSummaryTitle", {{ key: trState.keyLabel }})}}</strong>
          <div class="group" style="gap:8px;">
            <span style="color:var(--muted)">${{SCORE.timeSignature.canonical}} · ♩ = ${{bpm}}${{trState.deltaSemi !== 0 ? ` · Transposed ${{trState.deltaSemi > 0 ? "+" : ""}}${{trState.deltaSemi}}` : ""}}</span>
            <button id="btn-toggle-summary" type="button" class="btn-collapse no-print" aria-expanded="${{!summaryCollapsed}}">${{toggleSumTxt}}</button>
          </div>
        </div>
        <div class="chord-summary-grid">${{rowsHtml}}</div>
      `;
      if (typeof box.querySelectorAll === "function") {{
        box.querySelectorAll("[data-toggle-summary], #btn-toggle-summary").forEach((elToggle) => {{
          elToggle.addEventListener("click", () => {{
            summaryCollapsed = !summaryCollapsed;
            renderChordSummary(buildTransposeState(transposeSemi, octaveShift));
          }});
        }});
      }}
    }}

    function renderScore() {{
      const trState = buildTransposeState(transposeSemi, octaveShift);
      const baseSig = keySigAlters(trState.fifths);
      const root = document.getElementById("systems-root");
      root.innerHTML = "";
      barHitRects.clear();
      renderedSystemMeta = [];

      const showStaff = document.getElementById("chk-staff").checked;
      const showLyrics = document.getElementById("chk-lyrics").checked;
      const bpm = document.getElementById("rng-bpm").value;
      const rangeStr = computePitchRange(trState);
      const stickyKeyEl = document.getElementById("sticky-key-pill");
      if (stickyKeyEl) {{
        stickyKeyEl.textContent = `${{trState.keyLabel}}${{trState.deltaSemi !== 0 ? ` (${{trState.deltaSemi > 0 ? "+" : ""}}${{trState.deltaSemi}})` : ""}}`;
      }}

      document.getElementById("hdr-subtitle").textContent = getModeSubtitle(showStaff, showLyrics);
      document.getElementById("hdr-key-badge").textContent =
        `${{trState.badgeLabel}} (${{trState.sigText}}) · ${{SCORE.timeSignature.canonical}} · ♩ = ${{bpm}}${{rangeStr ? ` · Range: ${{rangeStr}}` : ""}}`;
      document.getElementById("roadmap-text").innerHTML = `<strong>Form:</strong> ${{SCORE.formSummary}}`;
      document.getElementById("footer-left").textContent = SCORE.footerNote || `Base Key: ${{prettyKeyName(SCORE.baseKey.tonic, SCORE.baseKey.mode)}}`;
      document.getElementById("footer-right").textContent =
        trState.deltaSemi === 0
          ? `Key of ${{trState.keyLabel}}${{rangeStr ? ` · Vocal Range ${{rangeStr}}` : ""}}`
          : `Base Key ${{prettyKeyName(SCORE.baseKey.tonic, SCORE.baseKey.mode)}} → Transposed ${{trState.deltaSemi > 0 ? "+" : ""}}${{trState.deltaSemi}} (${{trState.keyLabel}})`;

      renderChordSummary(trState);
      renderChordDiagrams(trState);

      const msczBtn = document.getElementById("btn-mscz");
      if (msczBtn) {{
        msczBtn.title = (trState.deltaSemi === 0 && trState.octShift === 0 && currentClef === "treble")
          ? t("msczTip")
          : t("msczTransposedTip");
      }}

      // Track active key signature across systems (supports mid-score modulations!)
      let runningFifths = trState.fifths;
      const loopEnabled = document.getElementById("chk-loop") && document.getElementById("chk-loop").checked;
      const loopA = document.getElementById("inp-loop-a") ? parseInt(document.getElementById("inp-loop-a").value, 10) : 1;
      const loopB = document.getElementById("inp-loop-b") ? parseInt(document.getElementById("inp-loop-b").value, 10) : 9999;

      SCORE.systemGroups.forEach((group, sysIdx) => {{
        const sysStartFifths = runningFifths;
        let hasL1 = false;
        let hasL2 = false;
        let hasCue = false;
        let sysMaxStep = 8;

        group.forEach(barIdx => {{
          const b = SCORE.bars[barIdx];
          if (b.cue || b.rit) hasCue = true;
          b.notes.forEach(nt => {{
            if (nt.l1) hasL1 = true;
            if (nt.l2) hasL2 = true;
            if (showStaff && nt.p) {{
              const tp = transposePitch(nt.p, trState);
              if (tp && tp.staffStep > sysMaxStep) sysMaxStep = tp.staffStep;
            }}
          }});
        }});

        // Expand top headroom smoothly when high octave shifts (+8va/+15ma) push notes above staff
        const extraTop = showStaff ? Math.max(0, (sysMaxStep - 10) * (LINE_GAP / 2) + (sysMaxStep > 10 ? 6 : 0)) : 0;
        STAFF_TOP = BASE_STAFF_TOP + extraTop;
        STAFF_BOT = STAFF_TOP + 4 * LINE_GAP;

        let sysMaxNoteY = STAFF_BOT;
        if (showStaff) {{
          group.forEach(barIdx => {{
            SCORE.bars[barIdx].notes.forEach(nt => {{
              if (nt.p) {{
                const tp = transposePitch(nt.p, trState);
                if (tp) {{
                  const ny = stepToY(tp.staffStep);
                  if (ny > sysMaxNoteY) sysMaxNoteY = ny;
                }}
              }}
            }});
          }});
        }}

        let helperY, lyricY1, lyricY2, cueY, dynamicSysH;
        const barlineTop = showStaff ? STAFF_TOP : (currentOverlay !== "none" ? 54 : 33);
        const barlineBot = showStaff ? STAFF_BOT : (currentOverlay !== "none" ? 90 : 56);

        if (showStaff) {{
          let curY = Math.max(STAFF_BOT + 24, sysMaxNoteY + 19);
          helperY = curY;
          if (currentOverlay !== "none") curY += 18;
          lyricY1 = curY + 2;
          if (showLyrics && hasL1) curY += 20;
          lyricY2 = curY + 2;
          if (showLyrics && hasL2) curY += 20;
          cueY = curY + 2;
          if (hasCue) curY += 16;
          dynamicSysH = Math.max(150, curY + 10);
        }} else {{
          let curY = currentOverlay !== "none" ? 78 : 52;
          helperY = curY;
          curY += currentOverlay !== "none" ? 26 : 18;
          lyricY1 = curY + 2;
          if (showLyrics && hasL1) curY += 21;
          lyricY2 = curY + 2;
          if (showLyrics && hasL2) curY += 21;
          cueY = curY + 2;
          if (hasCue) curY += 16;
          dynamicSysH = Math.max(84, curY + 10);
        }}

        const wrap = document.createElement("div");
        wrap.className = "system-wrap";
        const svg = el("svg", {{
          viewBox: `0 0 ${{VIEW_W}} ${{dynamicSysH}}`,
          class: "system-svg",
          role: "img",
          "aria-label": `System ${{sysIdx + 1}}`
        }});

        const staffLeft = LEFT_PAD;
        const staffRight = VIEW_W - RIGHT_PAD;
        let cursorX = staffLeft;

        const firstBarOfSys = SCORE.bars[group[0]];
        const sysTsBeats = firstBarOfSys ? firstBarOfSys.tsBeats : SCORE.timeSignature.beats;
        const sysTsBeatType = firstBarOfSys ? firstBarOfSys.tsBeatType : SCORE.timeSignature.beatType;

        if (showStaff) {{
          for (let i = 0; i < 5; i++) {{
            const y = STAFF_TOP + i * LINE_GAP;
            svg.appendChild(el("line", {{
              x1: staffLeft, y1: y, x2: staffRight, y2: y,
              stroke: "var(--score-staff)", "stroke-width": 1.0
            }}));
          }}
          svg.appendChild(el("line", {{
            x1: staffLeft, y1: STAFF_TOP, x2: staffLeft, y2: STAFF_BOT,
            stroke: "var(--score-ink)", "stroke-width": 1.3
          }}));
          drawClef(svg, staffLeft + 21);
          cursorX = drawKeySignature(svg, staffLeft + 44, sysStartFifths);
          // Show active time signature on EVERY system line so uneven/changing meters are always unmistakable
          cursorX += 8;
          drawTimeSig(svg, cursorX, sysTsBeats, sysTsBeatType);
          cursorX += 16;
        }} else {{
          cursorX = staffLeft + 34;
          svg.appendChild(el("text", {{
            x: staffLeft + 15, y: barlineBot - 4,
            "text-anchor": "middle", "font-family": "Georgia, 'Times New Roman', serif",
            "font-size": 11.5, "font-weight": 700, fill: "var(--score-muted)"
          }}, `${{sysTsBeats}}/${{sysTsBeatType}}`));
          svg.appendChild(el("line", {{
            x1: cursorX, y1: barlineTop, x2: cursorX, y2: barlineBot,
            stroke: "var(--score-ink)", "stroke-width": 1.3
          }}));
          if (currentOverlay === "none") {{
            svg.appendChild(el("line", {{
              x1: cursorX, y1: barlineBot, x2: staffRight, y2: barlineBot,
              stroke: "var(--score-staff)", "stroke-width": 0.6, "stroke-opacity": 0.35
            }}));
          }}
        }}

        // Proportional bar widths based on note count, meter capacity, and pickup ratio
        const availW = staffRight - cursorX;
        const baseCap = Math.max(1, SCORE.timeSignature.capacity || 4);
        const weights = group.map(barIdx => {{
          const b = SCORE.bars[barIdx];
          if (b.pickup) return Math.max(0.28, (b.beats / Math.max(1, b.capacity)) * 1.15);
          const capRatio = Math.max(0.55, Math.min(1.5, (b.capacity || baseCap) / baseCap));
          return Math.max(0.58, (0.68 + b.notes.length * 0.085) * capRatio);
        }});
        const totalW = weights.reduce((a, b) => a + b, 0);

        const barLayouts = [];
        let bx = cursorX;
        group.forEach((barIdx, idx) => {{
          const bw = (weights[idx] / totalW) * availW;
          barLayouts.push({{ bar: SCORE.bars[barIdx], x0: bx, x1: bx + bw, w: bw }});
          bx += bw;
        }});

        // Volta brackets
        barLayouts.forEach((bl, idx) => {{
          if (bl.bar.volta) {{
            const endIdx = Math.min(barLayouts.length - 1, idx + (bl.bar.voltaSpan || 1) - 1);
            const vx0 = bl.x0 + 2;
            const vx1 = barLayouts[endIdx].x1 - 3;
            const vy = 10;
            const isLastVolta = bl.bar.voltaNum >= 3 || bl.bar.barline === "final";
            svg.appendChild(el("path", {{
              d: `M ${{vx0}} ${{vy + 12}} L ${{vx0}} ${{vy}} L ${{vx1}} ${{vy}}` + (isLastVolta ? "" : ` L ${{vx1}} ${{vy + 12}}`),
              fill: "none", stroke: "var(--score-ink)", "stroke-width": 1.25
            }}));
            svg.appendChild(el("text", {{
              x: vx0 + 5, y: vy + 13, class: "rehearsal-text", "font-size": 12
            }}, bl.bar.volta));
          }}
        }});

        // Render measures
        barLayouts.forEach((bl, idx) => {{
          const {{ bar, x0, x1, w }} = bl;
          const isFirst = idx === 0;

          const hitTop = showStaff ? Math.min(30, STAFF_TOP - 42) : 24;
          const inLoop = loopEnabled && bar.id >= Math.min(loopA, loopB) && bar.id <= Math.max(loopA, loopB);
          const isAutoFixed = showAutoFixMarks && Boolean(bar.autoFix);
          const hitClasses = ["measure-hit"];
          if (inLoop) hitClasses.push("loop-in");
          if (isAutoFixed) hitClasses.push("autofix-bar");
          const hit = el("rect", {{
            x: x0 + 1, y: hitTop, width: Math.max(10, w - 2), height: Math.max(30, dynamicSysH - hitTop - 4),
            rx: 5, class: hitClasses.join(" ")
          }});
          if (isAutoFixed) {{
            hit.appendChild(el("title", {{}}, `m.${{bar.id}} — auto-fix: ${{bar.autoFix}}`));
          }}
          hit.addEventListener("click", () => startPlaybackFromBarIdx(bar.idx));
          svg.appendChild(hit);
          barHitRects.set(bar.idx, hit);

          if (isAutoFixed) {{
            const badgeLabel = w >= 110 ? `⚠ m.${{bar.id}} fix` : "⚠ fix";
            const badgeW = Math.min(Math.max(40, badgeLabel.length * 6.4 + 10), Math.max(40, w - 8));
            const bx = Math.max(x0 + 3, x1 - badgeW - 3);
            const bg = el("g", {{ class: "autofix-badge" }});
            bg.appendChild(el("title", {{}}, `m.${{bar.id}} — auto-fix: ${{bar.autoFix}}`));
            bg.appendChild(el("rect", {{
              x: bx, y: 5, width: badgeW, height: 15, rx: 3.5, class: "autofix-badge-bg"
            }}));
            bg.appendChild(el("text", {{
              x: bx + badgeW / 2, y: 15.5, "text-anchor": "middle",
              class: "autofix-badge-text", "font-size": 9.5
            }}, badgeLabel));
            bg.addEventListener("click", (ev) => {{
              if (ev && typeof ev.stopPropagation === "function") ev.stopPropagation();
              selectedAutoFixBarIdx = bar.idx;
              renderAutoFixBanner();
              jumpToBar(bar.idx);
            }});
            svg.appendChild(bg);
          }}

          if (showLyrics && bar.lyricTags && isFirst) {{
            if (bar.lyricTags[0]) {{
              svg.appendChild(el("text", {{ x: staffLeft + 4, y: lyricY1, class: "lyric-prefix", "font-size": 12 }}, bar.lyricTags[0]));
            }}
            if (bar.lyricTags[1]) {{
              svg.appendChild(el("text", {{ x: staffLeft + 4, y: lyricY2, class: "lyric-prefix", "font-size": 12 }}, bar.lyricTags[1]));
            }}
          }}

          if (isFirst && bar.id > 0) {{
            svg.appendChild(el("text", {{
              x: staffLeft + 2, y: showStaff ? STAFF_TOP - 8 : barlineTop + 11,
              class: "barnum-text", "font-size": 12
            }}, String(bar.id)));
          }}

          if (bar.section) {{
            const rx = (bar.pickup || !showStaff) ? (showStaff ? staffLeft + 2 : x0 + 2) : x0 + 2;
            const estW = Array.from(bar.section).reduce((acc, ch) => acc + (ch.charCodeAt(0) > 255 ? 12 : 7.4), 14);
            svg.appendChild(el("rect", {{
              x: rx, y: 5, width: estW, height: 19, rx: 4,
              fill: "none", stroke: "var(--score-ink)", "stroke-width": 1.15
            }}));
            svg.appendChild(el("text", {{
              x: rx + 7, y: 18.5, class: "rehearsal-text", "font-size": 12
            }}, bar.section));
          }}

          if (bar.segno) {{
            const secLen = bar.section ? bar.section.length * 7.6 + 26 : 16;
            drawSegno(svg, x0 + secLen, 14);
          }}

          if (bar.dsText) {{
            svg.appendChild(el("text", {{
              x: x1 - 8, y: 29, "text-anchor": "end", class: "rehearsal-text",
              "font-size": 12, "font-style": "italic"
            }}, bar.dsText));
          }}

          if (bar.rit) {{
            svg.appendChild(el("text", {{
              x: x0 + 10, y: cueY, class: "cue-text", "font-size": 12.5, "font-style": "italic"
            }}, "rit."));
          }}

          let innerLeft = x0 + (bar.repeatStart ? 18 : 12);
          const innerRight = x1 - (bar.repeatEnd || bar.barline === "final" ? 16 : 10);
          if (bar.repeatStart) drawBarlineY(svg, x0, "repeatStart", barlineTop, barlineBot);

          // Mid-score key signature modulation & time signature change inside measure
          if (bar.keyChange) {{
            const prevFifths = runningFifths;
            runningFifths = transposedKeyFifthsForKeyObj(bar.keyChange, trState.deltaSemi);
            if (showStaff) {{
              innerLeft = drawKeySignatureChange(svg, innerLeft + 4, prevFifths, runningFifths) + 4;
            }}
          }}
          if (bar.timeChange && !isFirst) {{
            if (showStaff) {{
              drawTimeSig(svg, innerLeft + 8, bar.timeChange.beats, bar.timeChange.beatType);
              innerLeft += 20;
            }} else {{
              svg.appendChild(el("text", {{
                x: innerLeft + 8, y: (barlineTop + barlineBot) / 2 + 4,
                "text-anchor": "middle", "font-family": "Georgia, 'Times New Roman', serif",
                "font-size": 12.5, "font-weight": 700, fill: "var(--score-chord)"
              }}, `${{bar.timeChange.beats}}/${{bar.timeChange.beatType}}`));
              innerLeft += 24;
            }}
          }}

          if (bar.barline === "final") drawBarlineY(svg, x1, "final", barlineTop, barlineBot);
          else if (bar.repeatEnd) drawBarlineY(svg, x1, "repeatEnd", barlineTop, barlineBot);
          else if (bar.barline === "double") drawBarlineY(svg, x1, "double", barlineTop, barlineBot);
          else drawBarlineY(svg, x1, "single", barlineTop, barlineBot);

          const activeAcc = keySigAlters(runningFifths);
          const barDur = Math.max(0.25, bar.beats);
          const usableW = Math.max(24, innerRight - innerLeft);

          // Note X positions proportional to beat offset within bar
          let beatCursor = 0;
          const positioned = bar.notes.map((nt) => {{
            const beatOffset = beatCursor;
            beatCursor += nt.d;
            const frac = bar.pickup
              ? (beatOffset / barDur) * 0.68 + 0.14
              : (beatOffset / barDur) * 0.89 + 0.04;
            let nx = innerLeft + frac * usableW;
            const tp = nt.p ? transposePitch(nt.p, trState) : (nt.slash ? {{ letterIdx: 6, letter: "B", alter: 0, octave: 4, staffStep: 4, midi: 71 }} : null);
            let showAcc = null;
            if (tp && !nt.slash) {{
              if (activeAcc[tp.letterIdx] !== tp.alter) {{
                showAcc = tp.alter;
                activeAcc[tp.letterIdx] = tp.alter;
                if (showStaff && beatOffset > 0) nx += 3.2;
              }}
            }}
            return {{ nt, beatOffset, x: nx, tp, showAcc }};
          }});
          bl.positioned = positioned;

          // Chords aligned to beat offset
          bar.chords.forEach((ch) => {{
            const frac = bar.pickup
              ? (ch.b / barDur) * 0.68 + 0.14
              : (ch.b / barDur) * 0.89 + 0.04;
            const cx = innerLeft + frac * usableW - 4;
            drawChordLabel(svg, cx, 49, transposeChord(ch.c, trState));
          }});

          // Beam grouping (supports 8th & 16th notes cleanly per beat/half-bar)
          const has16th = positioned.some(it => beamLevelForType(it.nt.type) >= 2);
          const beatGroupSize = has16th ? 1.0 : (bar.tsBeats === 6 && bar.tsBeatType === 8 ? 1.5 : 2.0);
          const beamGroups = [];
          let curGroup = [];
          let curBucket = -1;
          positioned.forEach((item, i) => {{
            const lvl = beamLevelForType(item.nt.type);
            const bucket = Math.floor((item.beatOffset + 1e-6) / beatGroupSize);
            const eligible = lvl >= 1 && (showStaff ? Boolean(item.tp) : true);
            if (eligible) {{
              if (curGroup.length > 0 && bucket !== curBucket) {{
                if (curGroup.length >= 2) beamGroups.push(curGroup);
                curGroup = [];
              }}
              curGroup.push(i);
              curBucket = bucket;
            }} else {{
              if (curGroup.length >= 2) beamGroups.push(curGroup);
              curGroup = [];
              curBucket = -1;
            }}
          }});
          if (curGroup.length >= 2) beamGroups.push(curGroup);

          const beamedIndexSet = new Set();
          beamGroups.forEach(grp => grp.forEach(i2 => beamedIndexSet.add(i2)));

          if (showStaff) {{
            positioned.forEach((item) => {{
              if (!item.tp) return;
              item.stemDir = item.nt.slash ? -1 : (item.tp.staffStep >= 4 ? -1 : 1);
            }});
            beamGroups.forEach((grp) => {{
              const avgStep = grp.reduce((s, i) => s + positioned[i].tp.staffStep, 0) / grp.length;
              const dir = avgStep >= 4 ? -1 : 1;
              grp.forEach(i => {{ positioned[i].stemDir = dir; }});
            }});

            positioned.forEach((item, i) => {{
              const {{ nt, x, tp, showAcc }} = item;
              if (!tp) {{
                drawRest(svg, x, nt);
                return;
              }}
              const y = stepToY(tp.staffStep);
              if (!nt.slash) drawLedgerLines(svg, x, tp.staffStep);
              if (showAcc !== null) drawAccidental(svg, showAcc, x - 10.8, y);
              drawNotehead(svg, x, y, nt);
              if (nt.dots > 0) drawDots(svg, x, tp.staffStep, nt.dots);

              if (nt.type !== "whole" && !beamedIndexSet.has(i)) {{
                const dir = item.stemDir;
                const stemX = dir === 1 ? x + 4.9 : x - 4.9;
                const stemEndY = y - dir * 29;
                svg.appendChild(el("line", {{
                  x1: stemX, y1: y, x2: stemX, y2: stemEndY,
                  stroke: "var(--score-ink)", "stroke-width": 1.3
                }}));
                const flags = beamLevelForType(nt.type);
                if (flags > 0) drawFlag(svg, stemX, stemEndY, dir, flags);
              }}

              if (currentOverlay !== "none" && !nt.te && !nt.slash) {{
                const lbl = currentOverlay === "jianpu"
                  ? jianpuInlineLabel(nt.p, octaveShift)
                  : (tp.letter + formatAcc(tp.alter));
                svg.appendChild(el("text", {{
                  x, y: helperY, "text-anchor": "middle",
                  class: "helper-text", "font-size": 11.5
                }}, lbl));
              }}

              if (showLyrics) {{
                if (nt.l1 && nt.l1 !== "_") {{
                  svg.appendChild(el("text", {{
                    x, y: lyricY1, "text-anchor": "middle",
                    class: nt.l1 === "—" ? "cue-text" : "lyric-text",
                    "font-size": nt.l1 === "—" ? 12 : 13.5
                  }}, nt.l1));
                }}
                if (nt.l2 && nt.l2 !== "_") {{
                  svg.appendChild(el("text", {{
                    x, y: lyricY2, "text-anchor": "middle",
                    class: nt.l2 === "—" ? "cue-text" : "lyric-text",
                    "font-size": nt.l2 === "—" ? 12 : 13.5
                  }}, nt.l2));
                }}
              }}
            }});

            // Draw primary + secondary (16th) beams
            beamGroups.forEach((grp) => {{
              const first = positioned[grp[0]];
              const last = positioned[grp[grp.length - 1]];
              const dir = first.stemDir;
              const stemLen = 28;
              const yFirst = stepToY(first.tp.staffStep);
              const yLast = stepToY(last.tp.staffStep);

              const xA = first.x + (dir === 1 ? 4.9 : -4.9);
              const xB = last.x + (dir === 1 ? 4.9 : -4.9);
              const rawSlope = (yLast - yFirst) / Math.max(1, xB - xA);
              const slope = Math.max(-0.20, Math.min(0.20, rawSlope * 0.6));

              let bOffset = 0;
              if (dir === 1) {{
                let minAtA = Infinity;
                grp.forEach(i => {{
                  const it = positioned[i];
                  const xi = it.x + 4.9;
                  const yi = stepToY(it.tp.staffStep);
                  const req = (yi - stemLen) - slope * (xi - xA);
                  if (req < minAtA) minAtA = req;
                }});
                bOffset = minAtA;
              }} else {{
                let maxAtA = -Infinity;
                grp.forEach(i => {{
                  const it = positioned[i];
                  const xi = it.x - 4.9;
                  const yi = stepToY(it.tp.staffStep);
                  const req = (yi + stemLen) - slope * (xi - xA);
                  if (req > maxAtA) maxAtA = req;
                }});
                bOffset = maxAtA;
              }}

              const beamYAt = (xx) => bOffset + slope * (xx - xA);
              grp.forEach(i => {{
                const it = positioned[i];
                const sx = it.x + (dir === 1 ? 4.9 : -4.9);
                const sy = stepToY(it.tp.staffStep);
                svg.appendChild(el("line", {{
                  x1: sx, y1: sy, x2: sx, y2: beamYAt(sx),
                  stroke: "var(--score-ink)", "stroke-width": 1.3
                }}));
              }});

              const thick = dir === 1 ? 3.8 : -3.8;
              const drawBeamBar = (xa, xb, levelOffset) => {{
                const dy = dir === 1 ? levelOffset * 6.0 : -levelOffset * 6.0;
                const y1 = beamYAt(xa) + dy;
                const y2 = beamYAt(xb) + dy;
                svg.appendChild(el("polygon", {{
                  points: `${{xa - 0.5}},${{y1}} ${{xb + 0.5}},${{y2}} ${{xb + 0.5}},${{y2 + thick}} ${{xa - 0.5}},${{y1 + thick}}`,
                  fill: "var(--score-ink)"
                }}));
              }};
              drawBeamBar(xA, xB, 0);

              // Secondary beams for 16th/32nd sub-runs
              let runStart = null;
              for (let k = 0; k < grp.length; k++) {{
                const lvl = beamLevelForType(positioned[grp[k]].nt.type);
                if (lvl >= 2 && runStart === null) runStart = k;
                const isEnd = (lvl < 2 || k === grp.length - 1);
                if (runStart !== null && isEnd) {{
                  const runEnd = lvl >= 2 ? k : k - 1;
                  const sxA = positioned[grp[runStart]].x + (dir === 1 ? 4.9 : -4.9);
                  const sxB = positioned[grp[runEnd]].x + (dir === 1 ? 4.9 : -4.9);
                  if (runEnd > runStart) {{
                    drawBeamBar(sxA, sxB, 1);
                  }} else {{
                    // Partial hook for single 16th inside mixed 8th/16th group
                    const hookLen = runStart === 0 ? 7 : -7;
                    drawBeamBar(Math.min(sxA, sxA + hookLen), Math.max(sxA, sxA + hookLen), 1);
                  }}
                  runStart = null;
                }}
              }}
            }});

            // Draw intra-bar ties
            for (let i = 0; i < positioned.length - 1; i++) {{
              const cur = positioned[i];
              const nxt = positioned[i + 1];
              if (cur.nt.ts && nxt.nt.te && cur.tp && nxt.tp) {{
                drawTie(svg, cur.x + 5.5, nxt.x - 5.5, stepToY(cur.tp.staffStep), cur.stemDir || 1);
              }}
            }}
          }} else {{
            // === STAFF-OFF MODE: CLEAN JIANPU / NOTE-NAME / CHORD+LYRICS ===
            const beatPx = (0.89 * usableW) / Math.max(1, barDur);
            positioned.forEach((item, i) => {{
              const {{ nt, x, tp }} = item;
              const lvl = beamLevelForType(nt.type);

              if (currentOverlay === "jianpu") {{
                if (!nt.p) {{
                  svg.appendChild(el("text", {{
                    x, y: helperY, "text-anchor": "middle",
                    class: "jianpu-main", "font-size": 15.5, opacity: 0.55
                  }}, "0"));
                  if (nt.d >= 2) {{
                    for (let k = 1; k < Math.floor(nt.d); k++) {{
                      svg.appendChild(el("text", {{
                        x: x + k * beatPx, y: helperY, "text-anchor": "middle",
                        class: "jianpu-main", "font-size": 15.5, opacity: 0.55
                      }}, "0"));
                    }}
                  }}
                }} else {{
                  const jp = jianpuParts(nt.p, octaveShift);
                  svg.appendChild(el("text", {{
                    x, y: helperY, "text-anchor": "middle",
                    class: "jianpu-main", "font-size": 16
                  }}, jp.deg));
                  if (jp.acc) {{
                    svg.appendChild(el("text", {{
                      x: x - 9, y: helperY - 5, "text-anchor": "middle",
                      class: "jianpu-main", "font-size": 11.5
                    }}, jp.acc));
                  }}
                  if (jp.octShift >= 1) {{
                    svg.appendChild(el("circle", {{ cx: x, cy: helperY - 15.5, r: 1.7, fill: "var(--score-ink)" }}));
                    if (jp.octShift >= 2) {{
                      svg.appendChild(el("circle", {{ cx: x, cy: helperY - 20.5, r: 1.7, fill: "var(--score-ink)" }}));
                    }}
                  }} else if (jp.octShift <= -1) {{
                    const baseDotY = helperY + (lvl >= 2 ? 12 : lvl === 1 ? 9 : 5.5);
                    svg.appendChild(el("circle", {{ cx: x, cy: baseDotY, r: 1.7, fill: "var(--score-ink)" }}));
                    if (jp.octShift <= -2) {{
                      svg.appendChild(el("circle", {{ cx: x, cy: baseDotY + 4.8, r: 1.7, fill: "var(--score-ink)" }}));
                    }}
                  }}
                  if (nt.dots > 0) {{
                    svg.appendChild(el("circle", {{ cx: x + 9.2, cy: helperY - 4.5, r: 1.6, fill: "var(--score-ink)" }}));
                  }}
                  if (nt.d >= 2) {{
                    const dashes = Math.floor(nt.d) - 1;
                    for (let k = 1; k <= dashes; k++) {{
                      svg.appendChild(el("text", {{
                        x: x + k * beatPx, y: helperY, "text-anchor": "middle",
                        class: "jianpu-main", "font-size": 15
                      }}, "–"));
                    }}
                  }}
                }}
                if (lvl >= 1 && !beamedIndexSet.has(i)) {{
                  for (let u = 0; u < Math.min(2, lvl); u++) {{
                    svg.appendChild(el("line", {{
                      x1: x - 5.5, y1: helperY + 4.5 + u * 3.2, x2: x + 5.5, y2: helperY + 4.5 + u * 3.2,
                      stroke: "var(--score-ink)", "stroke-width": 1.35
                    }}));
                  }}
                }}
              }} else if (currentOverlay === "notes") {{
                if (!tp || nt.slash) {{
                  svg.appendChild(el("text", {{
                    x, y: helperY, "text-anchor": "middle",
                    class: "note-main", "font-size": 13.5, opacity: 0.45
                  }}, "·"));
                }} else {{
                  const nm = tp.letter + formatAcc(tp.alter);
                  svg.appendChild(el("text", {{
                    x, y: helperY, "text-anchor": "middle",
                    class: "note-main", "font-size": 13
                  }}, nm));
                  if (nt.dots > 0) {{
                    svg.appendChild(el("circle", {{ cx: x + 10, cy: helperY - 4, r: 1.5, fill: "var(--score-ink)" }}));
                  }}
                  if (nt.d >= 2) {{
                    const dashes = Math.floor(nt.d) - 1;
                    for (let k = 1; k <= dashes; k++) {{
                      svg.appendChild(el("text", {{
                        x: x + k * beatPx, y: helperY, "text-anchor": "middle",
                        class: "note-main", "font-size": 14, opacity: 0.7
                      }}, "–"));
                    }}
                  }}
                }}
                if (lvl >= 1 && !beamedIndexSet.has(i)) {{
                  for (let u = 0; u < Math.min(2, lvl); u++) {{
                    svg.appendChild(el("line", {{
                      x1: x - 6, y1: helperY + 4.5 + u * 3.2, x2: x + 6, y2: helperY + 4.5 + u * 3.2,
                      stroke: "var(--score-ink)", "stroke-width": 1.3
                    }}));
                  }}
                }}
              }}

              if (showLyrics && tp) {{
                if (nt.l1 && nt.l1 !== "_") {{
                  svg.appendChild(el("text", {{
                    x, y: lyricY1, "text-anchor": "middle",
                    class: nt.l1 === "—" ? "cue-text" : "lyric-text",
                    "font-size": nt.l1 === "—" ? 12 : 14
                  }}, nt.l1));
                }}
                if (nt.l2 && nt.l2 !== "_") {{
                  svg.appendChild(el("text", {{
                    x, y: lyricY2, "text-anchor": "middle",
                    class: nt.l2 === "—" ? "cue-text" : "lyric-text",
                    "font-size": nt.l2 === "—" ? 12 : 14
                  }}, nt.l2));
                }}
              }}
            }});

            if (currentOverlay !== "none") {{
              beamGroups.forEach((grp) => {{
                const xA = positioned[grp[0]].x - 5.5;
                const xB = positioned[grp[grp.length - 1]].x + 5.5;
                svg.appendChild(el("line", {{
                  x1: xA, y1: helperY + 4.5, x2: xB, y2: helperY + 4.5,
                  stroke: "var(--score-ink)", "stroke-width": 1.4
                }}));
                // Double underline for 16th runs
                let runStart = null;
                for (let k = 0; k < grp.length; k++) {{
                  const lvl = beamLevelForType(positioned[grp[k]].nt.type);
                  if (lvl >= 2 && runStart === null) runStart = k;
                  const isEnd = (lvl < 2 || k === grp.length - 1);
                  if (runStart !== null && isEnd) {{
                    const runEnd = lvl >= 2 ? k : k - 1;
                    svg.appendChild(el("line", {{
                      x1: positioned[grp[runStart]].x - 5.5, y1: helperY + 7.7,
                      x2: positioned[grp[runEnd]].x + 5.5, y2: helperY + 7.7,
                      stroke: "var(--score-ink)", "stroke-width": 1.35
                    }}));
                    runStart = null;
                  }}
                }}
              }});
            }}
          }}

          if (bar.cue) {{
            svg.appendChild(el("text", {{ x: innerLeft, y: cueY, class: "cue-text", "font-size": 12 }}, bar.cue));
          }}
        }});

        // Cross-barline & system-wrap ties
        if (showStaff || currentOverlay !== "none") {{
          barLayouts.forEach((bl, idx) => {{
            const items = bl.positioned;
            if (!items || !items.length) return;
            const firstItem = items[0];
            const lastItem = items[items.length - 1];

            if (showStaff) {{
              if (idx === 0 && firstItem.nt.te && firstItem.tp) {{
                const y = stepToY(firstItem.tp.staffStep);
                drawTie(svg, Math.max(bl.x0 + 2, firstItem.x - 18), firstItem.x - 5, y, firstItem.stemDir || 1);
              }}
              if (lastItem.nt.ts && lastItem.tp) {{
                const y = stepToY(lastItem.tp.staffStep);
                if (idx < barLayouts.length - 1) {{
                  const nextFirst = barLayouts[idx + 1].positioned[0];
                  if (nextFirst && nextFirst.tp) {{
                    drawTie(svg, lastItem.x + 5.5, nextFirst.x - 5.5, y, lastItem.stemDir || 1);
                  }}
                }} else {{
                  drawTie(svg, lastItem.x + 5.5, Math.min(bl.x1 - 2, lastItem.x + 20), y, lastItem.stemDir || 1);
                }}
              }}
            }} else {{
              const tieY = helperY - 12;
              if (idx === 0 && firstItem.nt.te && firstItem.tp) {{
                drawTie(svg, Math.max(bl.x0 + 2, firstItem.x - 16), firstItem.x - 4, tieY, -1);
              }}
              if (lastItem.nt.ts && lastItem.tp) {{
                if (idx < barLayouts.length - 1) {{
                  const nextFirst = barLayouts[idx + 1].positioned[0];
                  if (nextFirst && nextFirst.tp) {{
                    drawTie(svg, lastItem.x + 5, nextFirst.x - 5, tieY, -1);
                  }}
                }} else {{
                  drawTie(svg, lastItem.x + 5, Math.min(bl.x1 - 2, lastItem.x + 16), tieY, -1);
                }}
              }}
            }}
          }});
        }}

        wrap.appendChild(svg);
        renderedSystemMeta.push(computeSystemMeta(group, sysIdx, wrap, dynamicSysH, trState));
        root.appendChild(wrap);
      }});

      // Plan musically-aware pages (shared between Page/Spread UI, Print & Direct A4 PDF!)
      const compactPages = Boolean(document.getElementById("chk-compact-pages") && document.getElementById("chk-compact-pages").checked);
      const plan = planSmartPages(renderedSystemMeta, compactPages, showStaff);
      plannedPages = plan.pages;
      barToPageIdx.clear();
      plannedPages.forEach((entries, pIdx) => {{
        entries.forEach((entry) => {{
          entry.meta.bars.forEach((bIdx) => barToPageIdx.set(bIdx, pIdx));
        }});
      }});
      const pdfLbl = document.getElementById("pdf-label");
      if (pdfLbl && !(document.getElementById("btn-pdf") && document.getElementById("btn-pdf").disabled)) {{
        pdfLbl.textContent = t("pdfLabelPages", {{ n: plannedPages.length }});
      }}
      renderSectionNav();
      renderAutoFixBanner();
      applyCurrentViewDOM();
    }}

    // =========================================================================
    // 4. SAMPLE-ACCURATE WEB AUDIO PLAYBACK ENGINE (ZERO PICKUP OVERLAP!)
    // =========================================================================
    let audioCtx = null;
    let sessionGain = null;
    let isPlaying = false;
    let seqIndex = 0;
    let nextBarAudioTime = 0;
    let lookaheadTimer = null;
    const uiTimers = new Set();
    let activeBarIdx = null;
    let playbackSessionId = 0;
    const scheduledTimeline = [];

    async function ensureAudioRunning() {{
      if (!audioCtx) {{
        const AC = window.AudioContext || window.webkitAudioContext;
        audioCtx = new AC();
      }}
      if (audioCtx.state === "suspended") {{
        await audioCtx.resume();
      }}
    }}

    function midiToFreq(m) {{
      return 440 * Math.pow(2, (m - 69) / 12);
    }}

    function playPianoNote(midi, startTime, durationSec, volume, destGain) {{
      if (!audioCtx || !destGain) return;
      const dur = Math.max(0.05, durationSec);
      const osc1 = audioCtx.createOscillator();
      const osc2 = audioCtx.createOscillator();
      const gain = audioCtx.createGain();
      const filter = audioCtx.createBiquadFilter();

      osc1.type = "triangle";
      osc2.type = "sine";
      const freq = midiToFreq(midi);
      osc1.frequency.setValueAtTime(freq, startTime);
      osc2.frequency.setValueAtTime(freq * 2, startTime);

      const osc2Gain = audioCtx.createGain();
      osc2Gain.gain.setValueAtTime(0.18, startTime);

      filter.type = "lowpass";
      filter.frequency.setValueAtTime(Math.min(4800, freq * 5.5), startTime);
      filter.frequency.exponentialRampToValueAtTime(Math.max(500, freq * 1.8), startTime + Math.max(0.18, dur));

      gain.gain.setValueAtTime(0.0001, startTime);
      gain.gain.linearRampToValueAtTime(volume, startTime + 0.014);
      gain.gain.exponentialRampToValueAtTime(volume * 0.45, startTime + Math.min(0.32, dur * 0.6));
      gain.gain.exponentialRampToValueAtTime(0.0001, startTime + dur + 0.09);

      osc1.connect(filter);
      osc2.connect(osc2Gain);
      osc2Gain.connect(filter);
      filter.connect(gain);
      gain.connect(destGain);

      osc1.start(startTime);
      osc2.start(startTime);
      osc1.stop(startTime + dur + 0.12);
      osc2.stop(startTime + dur + 0.12);
    }}

    function playClick(startTime, accent, destGain) {{
      if (!audioCtx || !destGain) return;
      const osc = audioCtx.createOscillator();
      const g = audioCtx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(accent ? 1200 : 880, startTime);
      g.gain.setValueAtTime(0.0001, startTime);
      g.gain.linearRampToValueAtTime(accent ? 0.12 : 0.07, startTime + 0.004);
      g.gain.exponentialRampToValueAtTime(0.0001, startTime + 0.042);
      osc.connect(g);
      g.connect(destGain);
      osc.start(startTime);
      osc.stop(startTime + 0.05);
    }}

    function scrollBarPolitely(rect) {{
      const chkFollow = document.getElementById("chk-follow");
      if (chkFollow && !chkFollow.checked) return;
      if (typeof window.scrollTo !== "function" || typeof rect.getBoundingClientRect !== "function") return;
      const tb = document.getElementById("sticky-toolbar");
      const stickyBottom = (tb && typeof tb.getBoundingClientRect === "function")
        ? Math.max(0, tb.getBoundingClientRect().bottom) + 14
        : 96;
      const r = rect.getBoundingClientRect();
      const viewH = window.innerHeight || 800;
      if (r.top < stickyBottom || r.bottom > viewH - 28) {{
        const targetY = (window.scrollY || 0) + r.top - stickyBottom - 16;
        window.scrollTo({{ top: Math.max(0, targetY), behavior: "smooth" }});
      }}
    }}

    function highlightBar(barIdx) {{
      if (activeBarIdx !== null && barHitRects.has(activeBarIdx)) {{
        barHitRects.get(activeBarIdx).classList.remove("active-bar");
      }}
      activeBarIdx = barIdx;
      if (barIdx !== null && barHitRects.has(barIdx)) {{
        const chkFollow = document.getElementById("chk-follow");
        const followOn = !chkFollow || chkFollow.checked;
        if (followOn && viewMode !== "scroll") {{
          const targetPage = barToPageIdx.get(barIdx);
          if (typeof targetPage === "number") {{
            const lastVis = viewMode === "spread" ? currentPageIdx + 1 : currentPageIdx;
            if (targetPage < currentPageIdx || targetPage > lastVis) {{
              goToPage(targetPage);
            }}
          }}
        }}
        const rect = barHitRects.get(barIdx);
        rect.classList.add("active-bar");
        if (viewMode === "scroll") {{
          scrollBarPolitely(rect);
        }}
      }}
      // Highlight active section pill if present
      const secName = barToSectionName.get(barIdx);
      if (secName && typeof document.querySelectorAll === "function") {{
        let lastActiveIdx = -1;
        document.querySelectorAll(".sec-pill").forEach((pill) => {{
          const b = parseInt(pill.getAttribute("data-sec-bar") || "-1", 10);
          if (b <= barIdx) lastActiveIdx = b;
        }});
        document.querySelectorAll(".sec-pill").forEach((pill) => {{
          const b = parseInt(pill.getAttribute("data-sec-bar") || "-1", 10);
          pill.classList.toggle("active", b === lastActiveIdx);
        }});
      }}
    }}

    function updatePlayUI() {{
      document.getElementById("play-icon").innerHTML = isPlaying ? "&#10074;&#10074;" : "&#9654;";
      document.getElementById("play-label").textContent = isPlaying ? "Pause" : "Play";
      syncWakeLock();
    }}

    function clearPlaybackSession() {{
      playbackSessionId++;
      clearTimeout(lookaheadTimer);
      lookaheadTimer = null;
      uiTimers.forEach(t => clearTimeout(t));
      uiTimers.clear();
      if (sessionGain && audioCtx) {{
        const oldGain = sessionGain;
        const t = audioCtx.currentTime;
        try {{
          oldGain.gain.cancelScheduledValues(t);
          oldGain.gain.setValueAtTime(Math.max(0.0001, oldGain.gain.value), t);
          oldGain.gain.linearRampToValueAtTime(0.0001, t + 0.025);
          setTimeout(() => {{ try {{ oldGain.disconnect(); }} catch (_) {{}} }}, 60);
        }} catch (_) {{}}
      }}
      sessionGain = null;
    }}

    function computeTiedDurationSec(bar, noteIndex, seqPos, secPerBeat, bpm) {{
      let totalSec = bar.notes[noteIndex].d * secPerBeat;
      let curBar = bar;
      let curNoteIdx = noteIndex;
      let curSeqPos = seqPos;

      while (curBar.notes[curNoteIdx].ts) {{
        if (curNoteIdx + 1 < curBar.notes.length) {{
          const nxt = curBar.notes[curNoteIdx + 1];
          if (!nxt.te) break;
          totalSec += nxt.d * (60 / (curBar.rit ? bpm * 0.8 : bpm));
          curNoteIdx++;
        }} else if (curSeqPos + 1 < SCORE.playbackSeq.length) {{
          curSeqPos++;
          curBar = SCORE.bars[SCORE.playbackSeq[curSeqPos].idx];
          curNoteIdx = 0;
          if (!curBar.notes[0] || !curBar.notes[0].te) break;
          totalSec += curBar.notes[0].d * (60 / (curBar.rit ? bpm * 0.8 : bpm));
        }} else {{
          break;
        }}
      }}
      return totalSec;
    }}

    function scheduleOneBarAt(seqPos, barStartTime, mySessionId, destGain) {{
      const step = SCORE.playbackSeq[seqPos];
      const bar = SCORE.bars[step.idx];
      const trState = buildTransposeState(transposeSemi, octaveShift);
      const bpm = parseInt(document.getElementById("rng-bpm").value, 10) || SCORE.tempo;
      const secPerBeat = 60 / (bar.rit ? bpm * 0.8 : bpm);
      const barBeats = Math.max(0.25, bar.beats);
      const barDurSec = barBeats * secPerBeat;
      const wantMelody = document.getElementById("chk-melody").checked;
      const wantChords = document.getElementById("chk-chords").checked;
      const wantClick = document.getElementById("chk-click").checked;

      scheduledTimeline.push({{
        seqPos,
        barIdx: bar.idx,
        barId: bar.id,
        pickup: bar.pickup,
        beats: barBeats,
        startTime: barStartTime,
        endTime: barStartTime + barDurSec
      }});

      // Sync UI highlight to exact audio onset
      const uiDelayMs = Math.max(0, (barStartTime - audioCtx.currentTime) * 1000);
      const tId = setTimeout(() => {{
        uiTimers.delete(tId);
        if (!isPlaying || mySessionId !== playbackSessionId) return;
        highlightBar(bar.idx);
        document.getElementById("playback-status").textContent =
          `${{step.label}} · Bar ${{bar.pickup ? "Pickup" : bar.id}}`;
      }}, uiDelayMs);
      uiTimers.add(tId);

      // Metronome
      if (wantClick) {{
        const clicks = Math.max(1, Math.round(barBeats));
        for (let b = 0; b < clicks; b++) {{
          if (b < barBeats - 1e-6) {{
            playClick(barStartTime + b * secPerBeat, !bar.pickup && b === 0, destGain);
          }}
        }}
      }}

      // Chords accompaniment
      if (wantChords && bar.chords.length > 0) {{
        bar.chords.forEach((ch, idx) => {{
          const nextBeat = idx < bar.chords.length - 1 ? bar.chords[idx + 1].b : barBeats;
          const durSec = Math.max(0.1, (nextBeat - ch.b) * secPerBeat);
          const midis = chordToMidis(ch.c, trState.deltaSemi);
          midis.forEach((m, mi) => {{
            playPianoNote(m, barStartTime + ch.b * secPerBeat + mi * 0.016, durSec * 0.94, mi === 0 ? 0.13 : 0.072, destGain);
          }});
        }});
      }}

      // Melody notes (strictly non-overlapping across pickup -> bar 1! Optional Swing feel)
      const wantSwing = Boolean(document.getElementById("chk-swing") && document.getElementById("chk-swing").checked && bar.tsBeatType === 4);
      const swingOnset = (beatOff) => {{
        if (!wantSwing) return beatOff;
        const frac = beatOff - Math.floor(beatOff);
        if (Math.abs(frac - 0.5) < 0.02) return Math.floor(beatOff) + 0.64;
        return beatOff;
      }};
      if (wantMelody) {{
        let bCursor = 0;
        bar.notes.forEach((nt, nIdx) => {{
          const sOn = swingOnset(bCursor);
          const sEnd = swingOnset(bCursor + nt.d);
          const swungNoteDurSec = Math.max(0.06, (sEnd - sOn) * secPerBeat);
          if (nt.p && !nt.slash && !nt.te) {{
            const baseDurSec = computeTiedDurationSec(bar, nIdx, seqPos, secPerBeat, bpm);
            const finalDurSec = wantSwing && !nt.ts ? swungNoteDurSec : baseDurSec;
            const tp = transposePitch(nt.p, trState);
            if (tp) {{
              const clampedMidi = Math.max(24, Math.min(108, tp.midi));
              playPianoNote(clampedMidi, barStartTime + sOn * secPerBeat, finalDurSec * 0.93, 0.24, destGain);
            }}
          }}
          bCursor += nt.d;
        }});
      }}

      return barStartTime + barDurSec;
    }}

    function getActiveLoopBounds() {{
      const chk = document.getElementById("chk-loop");
      if (!chk || !chk.checked) return null;
      const rawA = parseInt(document.getElementById("inp-loop-a").value, 10);
      const rawB = parseInt(document.getElementById("inp-loop-b").value, 10);
      if (Number.isNaN(rawA) || Number.isNaN(rawB)) return null;
      const lo = Math.min(rawA, rawB);
      const hi = Math.max(rawA, rawB);
      const startSeq = SCORE.playbackSeq.findIndex(s => s.id >= lo);
      let endSeq = -1;
      for (let i = SCORE.playbackSeq.length - 1; i >= 0; i--) {{
        if (SCORE.playbackSeq[i].id <= hi) {{ endSeq = i; break; }}
      }}
      if (startSeq < 0 || endSeq < startSeq) return null;
      return {{ startSeq, endSeq }};
    }}

    function scheduleLoop(mySessionId, destGain) {{
      if (!isPlaying || mySessionId !== playbackSessionId) return;

      const LOOKAHEAD_SEC = 0.28;
      const loopBounds = getActiveLoopBounds();
      while (seqIndex < SCORE.playbackSeq.length && nextBarAudioTime < audioCtx.currentTime + LOOKAHEAD_SEC) {{
        if (loopBounds && (seqIndex < loopBounds.startSeq || seqIndex > loopBounds.endSeq)) {{
          seqIndex = loopBounds.startSeq;
        }}
        // Strictly monotonic clock: never rewinds behind previous bar's endTime!
        const startTime = Math.max(nextBarAudioTime, audioCtx.currentTime + 0.02);
        nextBarAudioTime = scheduleOneBarAt(seqIndex, startTime, mySessionId, destGain);
        seqIndex++;
        if (loopBounds && seqIndex > loopBounds.endSeq) {{
          seqIndex = loopBounds.startSeq;
        }}
      }}

      if (!loopBounds && seqIndex >= SCORE.playbackSeq.length) {{
        const remainingMs = Math.max(20, (nextBarAudioTime - audioCtx.currentTime) * 1000 + 80);
        const endTimer = setTimeout(() => {{
          uiTimers.delete(endTimer);
          if (mySessionId === playbackSessionId) stopPlayback();
        }}, remainingMs);
        uiTimers.add(endTimer);
        return;
      }}

      lookaheadTimer = setTimeout(() => scheduleLoop(mySessionId, destGain), 40);
    }}

    async function beginPlaybackFromSeq(startSeqIdx) {{
      clearPlaybackSession();
      const mySessionId = playbackSessionId;
      isPlaying = true;
      seqIndex = Math.max(0, Math.min(startSeqIdx, SCORE.playbackSeq.length - 1));
      scheduledTimeline.length = 0;
      updatePlayUI();
      document.getElementById("playback-status").textContent = "Starting...";

      await ensureAudioRunning();
      if (!isPlaying || mySessionId !== playbackSessionId) return;

      sessionGain = audioCtx.createGain();
      sessionGain.gain.setValueAtTime(1.0, audioCtx.currentTime);
      sessionGain.connect(audioCtx.destination);
      nextBarAudioTime = audioCtx.currentTime + 0.08;
      scheduleLoop(mySessionId, sessionGain);
    }}

    function togglePlayback() {{
      if (isPlaying) {{
        isPlaying = false;
        clearPlaybackSession();
        // Rewind seqIndex to currently highlighted bar so Resume continues smoothly
        if (activeBarIdx !== null) {{
          const curSeq = SCORE.playbackSeq.findIndex(s => s.idx === activeBarIdx);
          if (curSeq >= 0) seqIndex = curSeq;
        }}
        updatePlayUI();
        document.getElementById("playback-status").textContent = "Paused";
      }} else {{
        const startAt = seqIndex >= SCORE.playbackSeq.length ? 0 : seqIndex;
        beginPlaybackFromSeq(startAt);
      }}
    }}

    function stopPlayback() {{
      isPlaying = false;
      clearPlaybackSession();
      seqIndex = 0;
      highlightBar(null);
      updatePlayUI();
      document.getElementById("playback-status").textContent = "Ready";
    }}

    function startPlaybackFromBarIdx(barIdx) {{
      const found = SCORE.playbackSeq.findIndex(s => s.idx === barIdx);
      beginPlaybackFromSeq(found >= 0 ? found : 0);
    }}

    // Expose read-only inspection helper for verification tests
    window.__any2scoreState = () => ({{
      lang: currentLang,
      currentClef,
      activeInstrument,
      diagInstrument,
      summaryCollapsed,
      diagramsCollapsed,
      transposeSemi,
      octaveShift,
      currentKey: buildTransposeState(transposeSemi, octaveShift),
      isPlaying,
      scheduledTimeline: scheduledTimeline.slice()
    }});

    // =========================================================================
    // 5. LIVE TRANSPOSED MUSICXML 4.0 EXPORTER (FOR MUSESCORE 4) + EMBEDDED MSCZ
    // =========================================================================
    function xmlEsc(s) {{
      return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
    }}

    function chordToHarmonyXML(chordStr, trState, offsetDivs) {{
      const trStr = transposeChord(chordStr, trState);
      if (trStr === "N.C.") {{
        return `<direction placement="above"><direction-type><words font-weight="bold">N.C.</words></direction-type>${{offsetDivs > 0 ? `<offset>${{offsetDivs}}</offset>` : ""}}</direction>`;
      }}
      const parts = trStr.split("/");
      const m = /^([A-G])([♯♭]?)(.*)$/.exec(parts[0]);
      if (!m) return "";
      const alter = m[2] === "♯" ? 1 : m[2] === "♭" ? -1 : 0;
      const qual = m[3].replace(/♭/g, "b").replace(/♯/g, "#");
      const kindMap = {{
        "": "major", "m": "minor", "7": "dominant", "maj7": "major-seventh",
        "m7": "minor-seventh", "dim": "diminished", "dim7": "diminished-seventh",
        "m7b5": "half-diminished", "aug": "augmented", "sus4": "suspended-fourth",
        "sus2": "suspended-second", "6": "major-sixth", "m6": "minor-sixth",
        "9": "dominant-ninth", "maj9": "major-ninth", "m9": "minor-ninth",
        "7sus4": "dominant", "add9": "major", "m(add9)": "minor"
      }};
      const kind = kindMap[qual] || "major";
      let bassXML = "";
      if (parts.length > 1) {{
        const bm = /^([A-G])([♯♭]?)$/.exec(parts[1]);
        if (bm) {{
          const bAlt = bm[2] === "♯" ? 1 : bm[2] === "♭" ? -1 : 0;
          bassXML = `<bass><bass-step>${{bm[1]}}</bass-step>${{bAlt ? `<bass-alter>${{bAlt}}</bass-alter>` : ""}}</bass>`;
        }}
      }}
      const offXML = offsetDivs > 0 ? `<offset>${{offsetDivs}}</offset>` : "";
      return `<harmony placement="above"><root><root-step>${{m[1]}}</root-step>${{alter ? `<root-alter>${{alter}}</root-alter>` : ""}}</root><kind text="${{xmlEsc(qual)}}">${{kind}}</kind>${{bassXML}}${{offXML}}</harmony>`;
    }}

    function buildMusicXML() {{
      const trState = buildTransposeState(transposeSemi, octaveShift);
      const bpm = parseInt(document.getElementById("rng-bpm").value, 10) || SCORE.tempo;
      const divisions = 24;

      // Track volta closing measures
      const endingCloseAt = new Map();
      SCORE.bars.forEach((b, i) => {{
        if (b.voltaNum != null) {{
          const closeIdx = Math.min(SCORE.bars.length - 1, i + (b.voltaSpan || 1) - 1);
          endingCloseAt.set(closeIdx, b.voltaNum);
        }}
      }});

      let measuresXML = "";
      SCORE.bars.forEach((bar, bIdx) => {{
        measuresXML += `    <measure number="${{bar.id}}"${{bar.pickup ? ' implicit="yes"' : ""}}>\\n`;
        if (bar.repeatStart || bar.voltaNum != null) {{
          measuresXML += `      <barline location="left">`;
          if (bar.repeatStart) measuresXML += `<bar-style>heavy-light</bar-style><repeat direction="forward"/>`;
          if (bar.voltaNum != null) measuresXML += `<ending number="${{bar.voltaNum}}" type="start"/>`;
          measuresXML += `</barline>\\n`;
        }}
        if (bIdx === 0) {{
          const clefXml = currentClef === "bass" ? "<clef><sign>F</sign><line>4</line></clef>" : "<clef><sign>G</sign><line>2</line></clef>";
          measuresXML += `      <attributes><divisions>${{divisions}}</divisions><key><fifths>${{trState.fifths}}</fifths><mode>${{trState.mode}}</mode></key><time><beats>${{SCORE.timeSignature.beats}}</beats><beat-type>${{SCORE.timeSignature.beatType}}</beat-type></time>${{clefXml}}</attributes>\\n`;
          measuresXML += `      <direction placement="above"><direction-type><metronome><beat-unit>quarter</beat-unit><per-minute>${{bpm}}</per-minute></metronome></direction-type><sound tempo="${{bpm}}"/></direction>\\n`;
        }} else if (bar.keyChange || bar.timeChange) {{
          let attrInner = "";
          if (bar.keyChange) {{
            const nf = transposedKeyFifthsForKeyObj(bar.keyChange, trState.deltaSemi);
            attrInner += `<key><fifths>${{nf}}</fifths><mode>${{bar.keyChange.mode}}</mode></key>`;
          }}
          if (bar.timeChange) {{
            attrInner += `<time><beats>${{bar.timeChange.beats}}</beats><beat-type>${{bar.timeChange.beatType}}</beat-type></time>`;
          }}
          measuresXML += `      <attributes>${{attrInner}}</attributes>\\n`;
        }}
        if (bar.section) {{
          measuresXML += `      <direction placement="above"><direction-type><rehearsal enclosure="rectangle">${{xmlEsc(bar.section)}}</rehearsal></direction-type></direction>\\n`;
        }}
        if (bar.segno) {{
          measuresXML += `      <direction placement="above"><direction-type><segno/></direction-type></direction>\\n`;
        }}

        const sortedChords = bar.chords.slice().sort((a, b) => a.b - b.b);
        let chIdx = 0;
        let bCur = 0;
        bar.notes.forEach((nt) => {{
          const noteEnd = bCur + nt.d;
          while (chIdx < sortedChords.length && sortedChords[chIdx].b < noteEnd - 1e-6) {{
            const offDivs = Math.max(0, Math.round((sortedChords[chIdx].b - bCur) * divisions));
            measuresXML += `      ${{chordToHarmonyXML(sortedChords[chIdx].c, trState, offDivs)}}\\n`;
            chIdx++;
          }}
          const divDur = Math.max(1, Math.round(nt.d * divisions));
          const dotXML = "<dot/>".repeat(nt.dots || 0);
          const tripXML = nt.trip ? "<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>" : "";

          if (!nt.p && !nt.slash) {{
            measuresXML += `      <note><rest/><duration>${{divDur}}</duration><voice>1</voice><type>${{nt.type}}</type>${{dotXML}}${{tripXML}}</note>\\n`;
          }} else {{
            const tp = nt.slash
              ? (currentClef === "bass" ? {{ letter: "D", alter: 0, octave: 3 }} : {{ letter: "B", alter: 0, octave: 4 }})
              : transposePitch(nt.p, trState);
            const ties = `${{nt.te ? '<tie type="stop"/>' : ""}}${{nt.ts ? '<tie type="start"/>' : ""}}`;
            const nots = (nt.te || nt.ts)
              ? `<notations>${{nt.te ? '<tied type="stop"/>' : ""}}${{nt.ts ? '<tied type="start"/>' : ""}}</notations>`
              : "";
            const slashXML = nt.slash ? "<stem>down</stem><notehead>slash</notehead>" : "";
            let lyricsXML = "";
            if (nt.l1 && nt.l1 !== "—" && nt.l1 !== "_") {{
              lyricsXML += `<lyric number="1"><syllabic>single</syllabic><text>${{xmlEsc(nt.l1)}}</text></lyric>`;
            }}
            if (nt.l2 && nt.l2 !== "—" && nt.l2 !== "_") {{
              lyricsXML += `<lyric number="2"><syllabic>single</syllabic><text>${{xmlEsc(nt.l2)}}</text></lyric>`;
            }}
            measuresXML += `      <note><pitch><step>${{tp.letter}}</step>${{tp.alter ? `<alter>${{tp.alter}}</alter>` : ""}}<octave>${{tp.octave}}</octave></pitch><duration>${{divDur}}</duration>${{ties}}<voice>1</voice><type>${{nt.type}}</type>${{dotXML}}${{tripXML}}${{slashXML}}${{nots}}${{lyricsXML}}</note>\\n`;
          }}
          bCur = noteEnd;
        }});

        const closeVolta = endingCloseAt.get(bIdx);
        if (bar.repeatEnd || closeVolta != null || bar.barline === "final" || bar.barline === "double") {{
          measuresXML += `      <barline location="right">`;
          if (bar.repeatEnd) {{
            measuresXML += `<bar-style>light-heavy</bar-style>`;
            if (closeVolta != null) measuresXML += `<ending number="${{closeVolta}}" type="stop"/>`;
            measuresXML += `<repeat direction="backward"/>`;
          }} else {{
            if (bar.barline === "final") measuresXML += `<bar-style>light-heavy</bar-style>`;
            else if (bar.barline === "double") measuresXML += `<bar-style>light-light</bar-style>`;
            if (closeVolta != null) measuresXML += `<ending number="${{closeVolta}}" type="${{bIdx === SCORE.bars.length - 1 ? "discontinue" : "stop"}}"/>`;
          }}
          measuresXML += `</barline>\\n`;
        }}
        measuresXML += `    </measure>\\n`;
      }});

      return `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" "http://www.musicxml.org/dtds/partwise.dtd">
<score-partwise version="4.0">
  <work><work-title>${{xmlEsc(SCORE.title)}} (${{xmlEsc(trState.keyLabel)}})</work-title></work>
  <identification>
    ${{SCORE.composer ? `<creator type="composer">${{xmlEsc(SCORE.composer)}}</creator>` : ""}}
    ${{SCORE.lyricist ? `<creator type="lyricist">${{xmlEsc(SCORE.lyricist)}}</creator>` : ""}}
    <encoding><software>any2score interactive viewer</software></encoding>
  </identification>
  <defaults>
    <lyric-font font-family="PingFang TC, Noto Sans CJK TC, Edwin, sans-serif" font-size="11"/>
  </defaults>
  <part-list>
    <score-part id="P1"><part-name>Melody (${{xmlEsc(trState.shortKey)}})</part-name></score-part>
  </part-list>
  <part id="P1">
${{measuresXML}}  </part>
</score-partwise>`;
    }}

    function triggerDownload(blob, filename) {{
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(() => URL.revokeObjectURL(url), 1500);
    }}

    function downloadMusicXML() {{
      const trState = buildTransposeState(transposeSemi, octaveShift);
      const xml = buildMusicXML();
      const blob = new Blob([xml], {{ type: "application/vnd.recordare.musicxml+xml;charset=utf-8" }});
      const keySlug = trState.tonic.replace("#", "sharp").replace("b", "flat");
      const octSlug = octaveShift === 0 ? "" : (octaveShift > 0 ? `_oct+${{octaveShift}}` : `_oct${{octaveShift}}`);
      triggerDownload(blob, `${{SCORE.fileSlug}}_${{keySlug}}${{octSlug}}.musicxml`);
    }}

    function downloadEmbeddedMscz() {{
      if (!SCORE.embeddedMsczB64) return;
      if (transposeSemi !== 0 || octaveShift !== 0 || currentClef !== "treble") {{
        const ok = confirm(t("msczConfirm", {{
          base: prettyKeyName(SCORE.baseKey.tonic, SCORE.baseKey.mode),
          cur: buildTransposeState(transposeSemi, octaveShift).badgeLabel
        }}));
        if (!ok) return;
      }}
      const bin = atob(SCORE.embeddedMsczB64);
      const u8 = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
      const blob = new Blob([u8], {{ type: "application/octet-stream" }});
      triggerDownload(blob, `${{SCORE.fileSlug}}_${{SCORE.baseKey.tonic}}.mscz`);
    }}

    // =========================================================================
    // 6. ZERO-DEPENDENCY CLIENT-SIDE MULTI-PAGE A4 PDF GENERATOR (PDF 1.4)
    // =========================================================================
    function buildPdfFromJpegPages(pages) {{
      const ptW = 595.28;
      const ptH = 841.89;
      const enc = new TextEncoder();
      const chunks = [];
      let byteLen = 0;
      const pushBytes = (u8) => {{ chunks.push(u8); byteLen += u8.length; }};
      const pushStr = (s) => pushBytes(enc.encode(s));

      pushBytes(new Uint8Array([0x25, 0x50, 0x44, 0x46, 0x2D, 0x31, 0x2E, 0x34, 0x0A, 0x25, 0xE2, 0xE3, 0xCF, 0xD3, 0x0A]));
      const totalObjs = 2 + pages.length * 3;
      const offsets = new Array(totalObjs + 1).fill(0);

      offsets[1] = byteLen;
      pushStr("1 0 obj\\n<< /Type /Catalog /Pages 2 0 R >>\\nendobj\\n");

      offsets[2] = byteLen;
      const kids = pages.map((_, idx) => `${{3 + idx * 3}} 0 R`).join(" ");
      pushStr(`2 0 obj\\n<< /Type /Pages /Kids [${{kids}}] /Count ${{pages.length}} >>\\nendobj\\n`);

      pages.forEach((pg, idx) => {{
        const pageObj = 3 + idx * 3;
        const imgObj  = 4 + idx * 3;
        const cntObj  = 5 + idx * 3;

        offsets[pageObj] = byteLen;
        pushStr(
          `${{pageObj}} 0 obj\\n` +
          `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${{ptW.toFixed(2)}} ${{ptH.toFixed(2)}}] ` +
          `/Resources << /XObject << /Im0 ${{imgObj}} 0 R >> >> /Contents ${{cntObj}} 0 R >>\\nendobj\\n`
        );

        offsets[imgObj] = byteLen;
        pushStr(
          `${{imgObj}} 0 obj\\n` +
          `<< /Type /XObject /Subtype /Image /Width ${{pg.w}} /Height ${{pg.h}} ` +
          `/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${{pg.bytes.length}} >>\\nstream\\n`
        );
        pushBytes(pg.bytes);
        pushStr("\\nendstream\\nendobj\\n");

        const content = `q ${{ptW.toFixed(2)}} 0 0 ${{ptH.toFixed(2)}} 0 0 cm /Im0 Do Q\\n`;
        const contentBytes = enc.encode(content);
        offsets[cntObj] = byteLen;
        pushStr(`${{cntObj}} 0 obj\\n<< /Length ${{contentBytes.length}} >>\\nstream\\n`);
        pushBytes(contentBytes);
        pushStr("endstream\\nendobj\\n");
      }});

      const xrefOffset = byteLen;
      pushStr(`xref\\n0 ${{totalObjs + 1}}\\n0000000000 65535 f \\n`);
      for (let i = 1; i <= totalObjs; i++) {{
        pushStr(String(offsets[i]).padStart(10, "0") + " 00000 n \\n");
      }}
      pushStr(`trailer\\n<< /Size ${{totalObjs + 1}} /Root 1 0 R >>\\nstartxref\\n${{xrefOffset}}\\n%%EOF\\n`);

      const out = new Uint8Array(byteLen);
      let pos = 0;
      for (const c of chunks) {{ out.set(c, pos); pos += c.length; }}
      return out;
    }}

    function svgToStandaloneDataUrl(svgNode) {{
      const vb = (svgNode.getAttribute("viewBox") || "0 0 940 160").split(" ").map(Number);
      const w = vb[2] || 940;
      const h = vb[3] || 160;
      const clone = svgNode.cloneNode(true);
      clone.setAttribute("xmlns", SVG_NS);
      clone.setAttribute("width", String(w));
      clone.setAttribute("height", String(h));

      const styleEl = document.createElementNS(SVG_NS, "style");
      styleEl.textContent = [
        `.chord-text {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; font-weight: 700; fill: #1d4ed8; }}`,
        `.rehearsal-text {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; font-weight: 700; fill: #0f172a; }}`,
        `.helper-text {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; fill: #475569; }}`,
        `.cue-text {{ font-family: "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", -apple-system, sans-serif; fill: #475569; }}`,
        `.lyric-text {{ font-family: "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", -apple-system, sans-serif; font-weight: 500; fill: #0f172a; }}`,
        `.lyric-prefix {{ font-family: -apple-system, Helvetica, Arial, sans-serif; font-weight: 700; fill: #1d4ed8; }}`,
        `.jianpu-main {{ font-family: -apple-system, Helvetica, Arial, sans-serif; font-weight: 700; fill: #0f172a; }}`,
        `.note-main {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-weight: 700; fill: #0f172a; }}`,
        `.barnum-text {{ font-family: -apple-system, Helvetica, Arial, sans-serif; fill: #475569; }}`,
        `.measure-hit {{ fill: transparent; }}`,
        `.measure-hit.autofix-bar {{ fill: transparent; stroke: none; }}`,
        `.autofix-badge {{ display: none; }}`
      ].join("\\n");
      clone.insertBefore(styleEl, clone.firstChild);

      let xml = new XMLSerializer().serializeToString(clone)
        .replace(/var\\(--score-ink\\)/g, "#0f172a")
        .replace(/var\\(--score-staff\\)/g, "#475569")
        .replace(/var\\(--score-chord\\)/g, "#1d4ed8")
        .replace(/var\\(--score-muted\\)/g, "#475569")
        .replace(/var\\(--score-highlight\\)/g, "transparent");

      const bytes = new TextEncoder().encode(xml);
      let bin = "";
      for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
      return {{ url: "data:image/svg+xml;base64," + btoa(bin), w, h }};
    }}

    function loadImage(src) {{
      return new Promise((resolve, reject) => {{
        const img = new Image();
        img.onload = () => resolve(img);
        img.onerror = reject;
        img.src = src;
      }});
    }}

    function dataUrlToU8(dataUrl) {{
      const bin = atob(dataUrl.split(",")[1]);
      const u8 = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
      return u8;
    }}

    async function downloadDirectPDF() {{
      const btn = document.getElementById("btn-pdf");
      const lbl = document.getElementById("pdf-label");
      btn.disabled = true;
      lbl.textContent = t("pdfBuilding");

      try {{
        const trState = buildTransposeState(transposeSemi, octaveShift);
        const showStaff = document.getElementById("chk-staff").checked;
        const showLyrics = document.getElementById("chk-lyrics").checked;
        const showDiagrams = Boolean(document.getElementById("chk-diagrams") && document.getElementById("chk-diagrams").checked);
        const compactPages = Boolean(document.getElementById("chk-compact-pages") && document.getElementById("chk-compact-pages").checked);
        const bpm = document.getElementById("rng-bpm").value;

        // Re-use the exact musician-aware smart page plan (works identically in Scroll, 1-Page & Spread modes!)
        const plan = planSmartPages(renderedSystemMeta, compactPages, showStaff);
        const {{ pages: pagePlans, CW, CH, MARGIN_X, MARGIN_TOP, MARGIN_BOT, CONTENT_W }} = plan;

        // Rasterize all system SVGs cleanly in parallel order
        const imgBySysIdx = new Map();
        for (const meta of renderedSystemMeta) {{
          const svgNode = meta.wrap.querySelector("svg");
          if (!svgNode) continue;
          const {{ url }} = svgToStandaloneDataUrl(svgNode);
          imgBySysIdx.set(meta.sysIdx, await loadImage(url));
        }}

        const totalPages = pagePlans.length;
        const jpegPages = [];
        const fontSans = `"PingFang TC", "Noto Sans TC", "Microsoft JhengHei", -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif`;
        const fontMono = `ui-monospace, SFMono-Regular, Menlo, Consolas, monospace`;

        for (let pIdx = 0; pIdx < totalPages; pIdx++) {{
          const canvas = document.createElement("canvas");
          canvas.width = CW;
          canvas.height = CH;
          const ctx = canvas.getContext("2d");
          ctx.fillStyle = "#ffffff";
          ctx.fillRect(0, 0, CW, CH);

          if (pIdx === 0) {{
            ctx.fillStyle = "#0f172a";
            ctx.textAlign = "center";
            ctx.font = `700 ${{compactPages ? 36 : 42}}px ${{fontSans}}`;
            ctx.fillText(SCORE.title, CW / 2, MARGIN_TOP + (compactPages ? 34 : 40));

            ctx.fillStyle = "#475569";
            ctx.font = `400 ${{compactPages ? 16 : 18}}px ${{fontSans}}`;
            ctx.fillText(getModeSubtitle(showStaff, showLyrics), CW / 2, MARGIN_TOP + (compactPages ? 62 : 72));

            ctx.textAlign = "left";
            ctx.fillStyle = "#1d4ed8";
            ctx.font = `700 17px ${{fontSans}}`;
            const octTag = trState.octShift ? ` · ${{trState.octShift > 0 ? "+" : ""}}${{trState.octShift * 8}}va` : "";
            ctx.fillText(`${{trState.badgeLabel}}${{octTag}} · ${{SCORE.timeSignature.canonical}} · ♩ = ${{bpm}}`, MARGIN_X, MARGIN_TOP + (compactPages ? 94 : 112));

            ctx.textAlign = "right";
            ctx.fillStyle = "#475569";
            ctx.font = `400 16px ${{fontSans}}`;
            const rightCredits = [
              SCORE.composer ? `${{t("composerPrefix")}}${{SCORE.composer}}` : "",
              SCORE.lyricist ? `${{t("lyricistPrefix")}}${{SCORE.lyricist}}` : ""
            ].filter(Boolean).join(" · ");
            ctx.fillText(rightCredits, CW - MARGIN_X, MARGIN_TOP + (compactPages ? 94 : 112));

            ctx.strokeStyle = "#cbd5e1";
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            ctx.moveTo(MARGIN_X, MARGIN_TOP + (compactPages ? 106 : 126));
            ctx.lineTo(CW - MARGIN_X, MARGIN_TOP + (compactPages ? 106 : 126));
            ctx.stroke();

            ctx.textAlign = "left";
            ctx.fillStyle = "#334155";
            ctx.font = `500 13.5px ${{fontSans}}`;
            const formStr = `Form: ${{SCORE.formSummary}}${{showDiagrams ? `  ·  ${{t("withDiagrams")}}` : ""}}`;
            ctx.fillText(formStr.slice(0, 108), MARGIN_X, MARGIN_TOP + (compactPages ? 128 : 149));
          }} else {{
            // Crisp musician Running Header on Page 2+ so loose A4 sheets never get mixed up!
            ctx.fillStyle = "#0f172a";
            ctx.font = `700 16px ${{fontSans}}`;
            ctx.textAlign = "left";
            ctx.fillText(`${{SCORE.title}}`, MARGIN_X, MARGIN_TOP + 18);

            const titleW = ctx.measureText(SCORE.title).width;
            ctx.fillStyle = "#1d4ed8";
            ctx.font = `600 15px ${{fontSans}}`;
            ctx.fillText(`  ·  ${{trState.keyLabel}}${{trState.instTag}}${{trState.deltaSemi !== 0 ? ` (${{trState.deltaSemi > 0 ? "+" : ""}}${{trState.deltaSemi}})` : ""}} · ${{SCORE.timeSignature.canonical}} · ♩=${{bpm}}`, MARGIN_X + titleW, MARGIN_TOP + 18);

            // Spread orientation cue (L/R) + prominent Page N/Total
            const spreadSide = (pIdx % 2 === 0) ? t("leftPage") : t("rightPage");
            ctx.textAlign = "right";
            ctx.fillStyle = "#475569";
            ctx.font = `700 16px ${{fontSans}}`;
            ctx.fillText(`${{spreadSide}}  ·  ${{t("pageOf", {{ p: pIdx + 1, n: totalPages }})}}`, CW - MARGIN_X, MARGIN_TOP + 18);

            ctx.strokeStyle = "#cbd5e1";
            ctx.lineWidth = 1.2;
            ctx.beginPath();
            ctx.moveTo(MARGIN_X, MARGIN_TOP + 28);
            ctx.lineTo(CW - MARGIN_X, MARGIN_TOP + 28);
            ctx.stroke();
          }}

          for (const item of pagePlans[pIdx]) {{
            const img = imgBySysIdx.get(item.meta.sysIdx);
            if (img) {{
              const xOff = MARGIN_X + (CONTENT_W - item.drawW) / 2;
              ctx.drawImage(img, xOff, item.y, item.drawW, item.drawH);
            }}
          }}

          // Bottom Footer: Courtesy V.S. Next-Page Turn Cue on Pages 1 .. N-1!
          const footerY = CH - 34;
          if (pIdx < totalPages - 1) {{
            const cue = buildTurnCueInfo(pagePlans[pIdx + 1], showLyrics);
            const boxY = CH - 72;
            const boxH = 38;
            ctx.fillStyle = "#eff6ff";
            ctx.strokeStyle = "#93c5fd";
            ctx.lineWidth = 1.5;
            ctx.fillRect(MARGIN_X, boxY, CONTENT_W - 118, boxH);
            ctx.strokeRect(MARGIN_X, boxY, CONTENT_W - 118, boxH);

            ctx.fillStyle = "#1d4ed8";
            ctx.fillRect(MARGIN_X, boxY, 108, boxH);
            ctx.fillStyle = "#ffffff";
            ctx.textAlign = "center";
            ctx.font = `700 14px ${{fontSans}}`;
            ctx.fillText(t("turnCueBadge"), MARGIN_X + 54, boxY + 24);

            if (cue) {{
              ctx.textAlign = "left";
              ctx.fillStyle = "#0f172a";
              ctx.font = `700 14px ${{fontSans}}`;
              const secPrefix = `${{t("pageN", {{ p: pIdx + 2 }})}} ${{cue.barLabel}}${{cue.section ? ` [${{cue.section}}]` : ""}}  `;
              ctx.fillText(secPrefix, MARGIN_X + 120, boxY + 24);
              const preW = ctx.measureText(secPrefix).width;
              ctx.fillStyle = "#1d4ed8";
              ctx.font = `700 14.5px ${{fontMono}}`;
              const chordText = cue.chords ? `${{cue.chords}}  ` : "";
              ctx.fillText(chordText, MARGIN_X + 120 + preW, boxY + 24);
              const chW = ctx.measureText(chordText).width;
              if (cue.lyric) {{
                ctx.fillStyle = "#334155";
                ctx.font = `500 14px ${{fontSans}}`;
                ctx.fillText(cue.lyric, MARGIN_X + 120 + preW + chW, boxY + 24);
              }}
            }}

            // High-contrast bottom-right page turn badge for dim stage readability
            ctx.fillStyle = "#0f172a";
            ctx.textAlign = "right";
            ctx.font = `700 18px ${{fontSans}}`;
            ctx.fillText(`${{pIdx + 1}} / ${{totalPages}} →`, CW - MARGIN_X, boxY + 25);
          }} else {{
            ctx.fillStyle = "#64748b";
            ctx.font = `400 14px ${{fontSans}}`;
            if (SCORE.footerNote) {{
              ctx.textAlign = "left";
              ctx.fillText(SCORE.footerNote, MARGIN_X, footerY);
            }}
            ctx.fillStyle = "#0f172a";
            ctx.font = `700 16px ${{fontSans}}`;
            ctx.textAlign = "right";
            ctx.fillText(`${{pIdx + 1}} / ${{totalPages}} · Fine`, CW - MARGIN_X, footerY);
          }}

          jpegPages.push({{ bytes: dataUrlToU8(canvas.toDataURL("image/jpeg", 0.95)), w: CW, h: CH }});
        }}

        const pdfBytes = buildPdfFromJpegPages(jpegPages);
        const modeTag = showStaff ? "Staff" : (currentOverlay === "jianpu" ? "Jianpu" : currentOverlay === "notes" ? "Notes" : "Chords");
        const keySlug = trState.tonic.replace("#", "sharp").replace("b", "flat");
        triggerDownload(new Blob([pdfBytes], {{ type: "application/pdf" }}), `${{SCORE.fileSlug}}_${{keySlug}}_${{modeTag}}_${{totalPages}}p.pdf`);
      }} catch (err) {{
        console.error("PDF generation failed:", err);
        alert(t("pdfFail") + err.message);
      }} finally {{
        btn.disabled = false;
        lbl.textContent = t("pdfLabelPages", {{ n: plannedPages.length || 1 }});
      }}
    }}

    // =========================================================================
    // 7. EVENT WIRING (PEDAL / KEYBOARD / SWIPE / STAGE MODE / AUTO-SCROLL / I18N)
    // =========================================================================
    function setTranspose(val, explicitInst = null) {{
      transposeSemi = Math.max(-6, Math.min(7, val));
      if (explicitInst !== null) {{
        activeInstrument = explicitInst;
      }} else {{
        activeInstrument = transposeSemi === 0 ? "C" : (transposeSemi === 2 ? "Bb" : (transposeSemi === -3 ? "Eb" : (transposeSemi === 7 ? "F" : "")));
      }}
      populateTransposeSelect();
      renderScore();
    }}

    function setClef(clef) {{
      if (clef !== "treble" && clef !== "bass") return;
      currentClef = clef;
      if (typeof document.querySelectorAll === "function") {{
        document.querySelectorAll(".clef-btn[data-clef]").forEach((b) => {{
          b.classList.toggle("active", b.getAttribute("data-clef") === currentClef);
        }});
      }}
      renderScore();
    }}

    function setOctave(val) {{
      octaveShift = Math.max(-2, Math.min(2, val));
      populateTransposeSelect();
      renderScore();
    }}

    function setViewMode(mode) {{
      if (!["scroll", "page", "spread"].includes(mode)) return;
      viewMode = mode;
      if (typeof document.querySelectorAll === "function") {{
        document.querySelectorAll(".view-btn[data-view]").forEach((b) => {{
          b.classList.toggle("active", b.getAttribute("data-view") === viewMode);
        }});
      }}
      if (viewMode !== "scroll") stopAutoScrollLoop();
      applyCurrentViewDOM();
    }}

    document.getElementById("sel-transpose").addEventListener("change", (e) => {{
      setTranspose(parseInt(e.target.value, 10) || 0);
    }});
    document.getElementById("btn-tr-down").addEventListener("click", () => setTranspose(transposeSemi - 1));
    document.getElementById("btn-tr-up").addEventListener("click", () => setTranspose(transposeSemi + 1));
    document.getElementById("btn-oct-down").addEventListener("click", () => setOctave(octaveShift - 1));
    document.getElementById("btn-oct-up").addEventListener("click", () => setOctave(octaveShift + 1));
    document.getElementById("btn-tr-reset").addEventListener("click", () => {{
      transposeSemi = 0;
      octaveShift = 0;
      activeInstrument = "C";
      populateTransposeSelect();
      renderScore();
    }});

    document.querySelectorAll(".inst-btn[data-inst]").forEach((btn) => {{
      btn.addEventListener("click", () => {{
        const inst = btn.getAttribute("data-inst") || "C";
        const semi = parseInt(btn.getAttribute("data-semi") || "0", 10) || 0;
        setTranspose(semi, inst);
      }});
    }});

    document.querySelectorAll(".clef-btn[data-clef]").forEach((btn) => {{
      btn.addEventListener("click", () => setClef(btn.getAttribute("data-clef")));
    }});

    const selLangEl = document.getElementById("sel-lang");
    if (selLangEl) {{
      selLangEl.addEventListener("change", (e) => {{
        applyLanguage(e.target.value, true);
        populateTransposeSelect();
        renderScore();
      }});
    }}

    // Keyboard & Bluetooth Foot-Pedal shortcuts (AirTurn / PageFlip emit ArrowLeft/Right or PageUp/PageDown!)
    if (typeof window.addEventListener === "function") {{
      window.addEventListener("keydown", (e) => {{
        const tag = (e.target && e.target.tagName) ? e.target.tagName.toUpperCase() : "";
        if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;
        if (e.code === "Space") {{
          e.preventDefault();
          const chkAuto = document.getElementById("chk-autoscroll");
          if (!isPlaying && chkAuto && chkAuto.checked) {{
            stopAutoScrollLoop();
          }} else {{
            togglePlayback();
          }}
        }} else if (e.code === "Escape") {{
          if (isPlaying) {{
            e.preventDefault();
            stopPlayback();
          }} else if (isStageMode) {{
            e.preventDefault();
            toggleStageMode(false);
          }} else {{
            stopAutoScrollLoop();
          }}
        }} else if (e.code === "ArrowRight" || e.code === "PageDown") {{
          e.preventDefault();
          stepPage(1);
        }} else if (e.code === "ArrowLeft" || e.code === "PageUp") {{
          e.preventDefault();
          stepPage(-1);
        }} else if (e.code === "Home" && viewMode !== "scroll") {{
          e.preventDefault();
          goToPage(0);
        }} else if (e.code === "End" && viewMode !== "scroll") {{
          e.preventDefault();
          goToPage(Math.max(0, plannedPages.length - 1));
        }} else if (e.key === "f" || e.key === "F") {{
          e.preventDefault();
          toggleStageMode();
        }} else if (e.key === "p" || e.key === "P") {{
          e.preventDefault();
          const order = ["scroll", "page", "spread"];
          setViewMode(order[(order.indexOf(viewMode) + 1) % order.length]);
        }}
      }});
    }}

    // Touch swipe page-turn support for iPad / tablets
    const scoreSurfEl = document.getElementById("score-surface");
    if (scoreSurfEl && typeof scoreSurfEl.addEventListener === "function") {{
      let touchStartX = 0, touchStartY = 0;
      scoreSurfEl.addEventListener("touchstart", (e) => {{
        if (!e.touches || !e.touches.length) return;
        touchStartX = e.touches[0].clientX;
        touchStartY = e.touches[0].clientY;
      }}, {{ passive: true }});
      scoreSurfEl.addEventListener("touchend", (e) => {{
        if (viewMode === "scroll" || !e.changedTouches || !e.changedTouches.length) return;
        const dx = e.changedTouches[0].clientX - touchStartX;
        const dy = e.changedTouches[0].clientY - touchStartY;
        if (Math.abs(dx) > 55 && Math.abs(dx) > Math.abs(dy) * 1.4) {{
          stepPage(dx < 0 ? 1 : -1);
        }}
      }}, {{ passive: true }});
    }}

    document.getElementById("rng-bpm").addEventListener("input", (e) => {{
      document.getElementById("lbl-bpm").textContent = `${{e.target.value}} BPM`;
      renderScore();
    }});

    document.querySelectorAll(".seg-btn[data-overlay]").forEach((btn) => {{
      btn.addEventListener("click", () => {{
        currentOverlay = btn.getAttribute("data-overlay");
        document.querySelectorAll(".seg-btn[data-overlay]").forEach(b => {{
          b.classList.toggle("active", b.getAttribute("data-overlay") === currentOverlay);
        }});
        renderScore();
      }});
    }});

    document.querySelectorAll(".view-btn[data-view]").forEach((btn) => {{
      btn.addEventListener("click", () => setViewMode(btn.getAttribute("data-view")));
    }});

    const chkCompact = document.getElementById("chk-compact-pages");
    if (chkCompact) chkCompact.addEventListener("change", renderScore);
    const btnStage = document.getElementById("btn-stage");
    if (btnStage) btnStage.addEventListener("click", () => toggleStageMode());
    const chkAutoScroll = document.getElementById("chk-autoscroll");
    if (chkAutoScroll) {{
      chkAutoScroll.addEventListener("change", () => {{
        if (chkAutoScroll.checked) {{
          if (viewMode !== "scroll") setViewMode("scroll");
          startAutoScrollLoop();
        }} else {{
          stopAutoScrollLoop();
        }}
      }});
    }}
    const bindClick = (id, fn) => {{ const n = document.getElementById(id); if (n) n.addEventListener("click", fn); }};
    bindClick("btn-page-prev", () => stepPage(-1));
    bindClick("btn-page-next", () => stepPage(1));
    bindClick("btn-sticky-prev", () => stepPage(-1));
    bindClick("btn-sticky-next", () => stepPage(1));
    bindClick("tap-prev", () => stepPage(-1));
    bindClick("tap-next", () => stepPage(1));
    bindClick("turn-cue-banner", () => stepPage(1));

    document.getElementById("btn-play").addEventListener("click", togglePlayback);
    document.getElementById("btn-stop").addEventListener("click", stopPlayback);
    document.getElementById("btn-pdf").addEventListener("click", downloadDirectPDF);
    document.getElementById("btn-print").addEventListener("click", () => window.print());
    document.getElementById("btn-xml").addEventListener("click", downloadMusicXML);
    const msczEl = document.getElementById("btn-mscz");
    if (msczEl) msczEl.addEventListener("click", downloadEmbeddedMscz);
    document.getElementById("chk-staff").addEventListener("change", renderScore);
    document.getElementById("chk-lyrics").addEventListener("change", renderScore);
    const chkDiag = document.getElementById("chk-diagrams");
    if (chkDiag) chkDiag.addEventListener("change", () => {{
      if (chkDiag.checked) diagramsCollapsed = false;
      renderScore();
    }});
    const chkLoop = document.getElementById("chk-loop");
    const inpLoopA = document.getElementById("inp-loop-a");
    const inpLoopB = document.getElementById("inp-loop-b");
    if (inpLoopA && inpLoopB && SCORE.bars.length > 0) {{
      const firstFull = SCORE.bars.find(b => !b.pickup) || SCORE.bars[0];
      const lastBar = SCORE.bars[SCORE.bars.length - 1];
      inpLoopA.value = String(firstFull.id);
      inpLoopB.value = String(lastBar.id);
      inpLoopA.max = String(lastBar.id);
      inpLoopB.max = String(lastBar.id);
    }}
    if (chkLoop) chkLoop.addEventListener("change", renderScore);
    if (inpLoopA) inpLoopA.addEventListener("change", renderScore);
    if (inpLoopB) inpLoopB.addEventListener("change", renderScore);

    // Auto-enable Swing toggle if score metadata mentions Swing or Jazz
    const chkSwing = document.getElementById("chk-swing");
    if (chkSwing && /swing|jazz/i.test(`${{SCORE.subtitle}} ${{SCORE.arranger}} ${{SCORE.bars[0] && SCORE.bars[0].cue || ""}}`)) {{
      chkSwing.checked = true;
    }}

    applyLanguage(currentLang, false);
    populateTransposeSelect();
    renderScore();
  }})();
  </script>
</body>
</html>
"""


def write_interactive_html(
    score: ScoreSpec,
    output_path: Path,
    mscz_path: Path | None = None,
    strict: bool = True,
) -> Path:
    """Compile a ScoreSpec into a standalone interactive HTML file (optionally embedding .mscz)."""
    mscz_bytes = mscz_path.read_bytes() if (mscz_path and mscz_path.exists()) else None
    html_str = render_interactive_html(score=score, mscz_bytes=mscz_bytes, strict=strict)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html_str, encoding="utf-8")
    return output_path
