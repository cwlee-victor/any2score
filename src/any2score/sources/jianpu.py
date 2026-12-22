"""Jianpu (numbered notation / 簡譜) deterministic text parser and image/PDF ingestion."""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pypdfium2 as pdfium
from PIL import Image

from any2score.schema import ChordEvent, MeasureSpec, NoteEvent, ScoreSpec
from any2score.sources.models import SourceItem
from any2score.sources.web_chord import DEFAULT_HEADERS
from any2score.theory import (
    KeyInfo,
    jianpu_degree_to_pitch,
    normalize_accidentals,
    parse_chord,
    parse_duration,
    parse_key,
    parse_time_signature,
)

_HEADER_RE = re.compile(
    r"^\s*(title|歌名|曲名|subtitle|副標|composer|作曲|artist|歌手|lyricist|作詞|"
    r"key|調性|調號|time|拍號|tempo|bpm|速度|capo|移調夾|octave)\s*[:：=]\s*(.+?)\s*$",
    flags=re.IGNORECASE,
)

_JIANPU_KEY_SHORT_RE = re.compile(r"^\s*1\s*=\s*([A-G][#b♯♭]?m?)\s*(.*)$", flags=re.IGNORECASE)
_LYRIC_LINE_RE = re.compile(r"^\s*(?:L(\d)?|Lyric|Lyrics|詞|歌詞)\s*[:：]\s*(.+)$", flags=re.IGNORECASE)
_SECTION_LINE_RE = re.compile(r"^\s*\[([^\[\]]+)\]\s*$")


@dataclass(slots=True)
class _ParsedEvent:
    pitch_str: str | None  # None => rest, "slash" => rhythmic slash
    duration: Fraction
    tie_start: bool = False
    tie_stop: bool = False
    slur_start: bool = False
    slur_stop: bool = False
    inline_lyric: str | None = None
    inline_lyrics: list[str] | None = None


@dataclass(slots=True)
class _ParsedMeasureDraft:
    section: str | None = None
    key_change: str | None = None
    time_change: str | None = None
    tempo_change: int | None = None
    repeat_start: bool = False
    repeat_end: bool = False
    ending: int | None = None
    segno: bool = False
    ds_text: str | None = None
    cue: str | None = None
    rit: bool = False
    system_break: bool = False
    barline: str = "normal"
    chords: list[tuple[Fraction, str]] | None = None
    events: list[_ParsedEvent] | None = None


def _tokenize_lyrics(lyric_text: str) -> list[str]:
    """Split a lyric line into note-aligned tokens (1 CJK char per note; space/hyphen for Latin)."""
    tokens: list[str] = []
    # Keep punctuation attached to preceding CJK char when appropriate, strip stray spacing
    i = 0
    s = lyric_text.strip()
    while i < len(s):
        ch = s[i]
        if ch.isspace() or ch in "|‖":
            i += 1
            continue
        if ch == "_":
            tokens.append("_")
            i += 1
            continue
        # CJK character (including Hiragana/Katakana/Hangul/Han)
        if ord(ch) > 0x2E7F:
            # Skip standalone CJK punctuation
            if ch in "，。、！？；：「」『』（）—…·":
                i += 1
                continue
            tokens.append(ch)
            i += 1
            continue
        # Latin/numeric word or hyphenated syllable
        j = i
        while j < len(s) and not s[j].isspace() and ord(s[j]) <= 0x2E7F and s[j] != "_":
            j += 1
        word = s[i:j].strip(",.!?;:\"'()")
        if word:
            if "-" in word and not word.startswith("-") and not word.endswith("-"):
                parts = [p for p in word.split("-") if p]
                for p_idx, part in enumerate(parts):
                    tokens.append(f"{part}-" if p_idx < len(parts) - 1 else part)
            else:
                tokens.append(word)
        i = j
    return tokens


def _tokenize_measure_body(body: str) -> list[str]:
    """Tokenize one Jianpu measure string into chords, notes, dashes, ties, and group parens."""
    tokens: list[str] = []
    i = 0
    n = len(body)
    while i < n:
        ch = body[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "[":
            end = body.find("]", i + 1)
            if end != -1:
                tokens.append(body[i : end + 1])
                i = end + 1
                continue
        if ch == "{":
            end = body.find("}", i + 1)
            if end != -1:
                tokens.append(body[i : end + 1])
                i = end + 1
                continue
        # Triplet group prefix: 3( ... )
        if ch == "3" and i + 1 < n and body[i + 1] == "(":
            tokens.append("3(")
            i += 2
            continue
        if ch in "()~":
            tokens.append(ch)
            i += 1
            continue
        if ch == "-":
            tokens.append("-")
            i += 1
            continue
        # Note token: optional #/b + digit 0-7 OR slash 'x' + modifiers (', ,, ^, v, /, ., ~)
        m = re.match(r"((?:[#b♯♭]?[0-7]|[xX])['\",^v˙/._]*)", body[i:])
        if m and m.group(1):
            tokens.append(m.group(1))
            i += len(m.group(1))
            continue
        # Skip unrecognized separator
        i += 1
    return tokens


def _parse_single_jianpu_note(
    token: str,
    key: KeyInfo,
    scale_factor: Fraction,
    base_octave: int | None,
) -> tuple[str | None, Fraction]:
    """Parse one Jianpu note token like '5', '#4/', \"1'.\", '6,/', or slash 'x/'."""
    cleaned = normalize_accidentals(token)
    m = re.fullmatch(r"([#b])?([0-7xX])(.*)", cleaned)
    if not m:
        raise ValueError(f"Invalid Jianpu note token: '{token}'")
    acc_s, deg_s, mods = m.group(1) or "", m.group(2), m.group(3)
    slashes = 0
    dots = 0
    octave_shift = 0
    for ch in mods:
        if ch in {"'", "^", "˙"}:
            octave_shift += 1
        elif ch in {",", "v"}:
            octave_shift -= 1
        elif ch in {"/", "_"}:
            slashes += 1
        elif ch == ".":
            dots += 1

    dur = scale_factor / (2**slashes)
    if dots == 1:
        dur = dur * Fraction(3, 2)
    elif dots == 2:
        dur = dur * Fraction(7, 4)

    if deg_s.lower() == "x":
        return ("slash", dur)

    degree = int(deg_s)
    accidental = 1 if acc_s == "#" else (-1 if acc_s == "b" else 0)
    if degree == 0:
        return (None, dur)

    pitch = jianpu_degree_to_pitch(
        degree=degree,
        key=key,
        octave_shift=octave_shift,
        accidental=accidental,
        base_octave=base_octave,
    )
    return (pitch.to_str(), dur)


def _format_fraction_for_ir(frac: Fraction) -> float | str:
    """Serialize exact Fraction cleanly as int/float (power-of-2 denoms) or 'a/b' (triplets)."""
    if frac.denominator == 1:
        return int(frac.numerator)
    if frac.denominator in {2, 4, 8, 16}:
        return float(frac)
    return f"{frac.numerator}/{frac.denominator}"


def auto_fix_beats(score: ScoreSpec) -> list[str]:
    """Deterministically pad short measures with rests or trim excess trailing beats to exact meter capacity.

    Records each repair directly on ``MeasureSpec.auto_fix_note`` so downstream renderers,
    CLI logs, and MCP callers can highlight which bars require manual review before a gig.
    """
    fixes: list[str] = []
    cur_ts = parse_time_signature(score.time_signature)
    next_num = 0 if (score.measures and score.measures[0].pickup) else 1

    for meas in score.measures:
        bar_num = meas.number if meas.number is not None else next_num
        next_num = bar_num + 1

        if meas.time_signature:
            cur_ts = parse_time_signature(meas.time_signature)
        cap = cur_ts.quarter_capacity
        if meas.pickup:
            continue

        durs = [parse_duration(n.duration) for n in meas.notes]
        total = sum(durs, Fraction(0, 1))
        if total == cap:
            continue

        if total < cap:
            gap = cap - total
            if meas.notes and meas.notes[-1].is_rest:
                meas.notes[-1].duration = _format_fraction_for_ir(durs[-1] + gap)
            else:
                meas.notes.append(NoteEvent(pitch="rest", duration=_format_fraction_for_ir(gap)))
            detail = f"padded +{float(gap):g} beat rest at bar end ({float(total):g} -> {float(cap):g})"
            meas.auto_fix_note = detail
            fixes.append(f"Bar {bar_num}: {detail}")
        else:
            excess = total - cap
            trimmed = Fraction(0, 1)
            while meas.notes and trimmed < excess:
                last_d = parse_duration(meas.notes[-1].duration)
                need = excess - trimmed
                if last_d <= need and len(meas.notes) > 1:
                    meas.notes.pop()
                    trimmed += last_d
                else:
                    new_d = max(Fraction(1, 16), last_d - need)
                    meas.notes[-1].duration = _format_fraction_for_ir(new_d)
                    if meas.notes[-1].tie == "start":
                        meas.notes[-1].tie = None
                    elif meas.notes[-1].tie == "continue":
                        meas.notes[-1].tie = "stop"
                    trimmed += last_d - new_d
                    break
            detail = f"trimmed -{float(excess):g} excess beat(s) at bar end ({float(total):g} -> {float(cap):g})"
            meas.auto_fix_note = detail
            fixes.append(f"Bar {bar_num}: {detail}")

        # Filter any chords whose beat offset exceeds measure capacity
        meas.chords = [
            ch for ch in meas.chords if parse_duration(ch.beat) <= cap
        ]

    # Clean up any dangling ties after trimming/padding
    flat_notes = [n for m in score.measures for n in m.notes]
    for i, n in enumerate(flat_notes):
        prev_n = flat_notes[i - 1] if i > 0 else None
        next_n = flat_notes[i + 1] if i + 1 < len(flat_notes) else None
        if n.tie in {"start", "continue"} and (
            next_n is None or next_n.is_rest or next_n.pitch != n.pitch or next_n.tie not in {"stop", "continue"}
        ):
            n.tie = "stop" if n.tie == "continue" else None
        if n.tie in {"stop", "continue"} and (
            prev_n is None or prev_n.is_rest or prev_n.pitch != n.pitch or prev_n.tie not in {"start", "continue"}
        ):
            n.tie = "start" if n.tie == "continue" else None

    return fixes


def get_auto_fix_summary(score: ScoreSpec) -> list[str]:
    """Return formatted repair notes for all measures marked by ``auto_fix_beats``."""
    summary: list[str] = []
    next_num = 0 if (score.measures and score.measures[0].pickup) else 1
    for meas in score.measures:
        bar_num = meas.number if meas.number is not None else next_num
        next_num = bar_num + 1
        if meas.auto_fix_note:
            summary.append(f"Bar {bar_num}: {meas.auto_fix_note}")
    return summary


def parse_jianpu_text(
    text: str,
    default_title: str = "Untitled Jianpu Score",
    octave_override: int | None = None,
    auto_fix_beats_flag: bool = False,
) -> ScoreSpec:
    """Deterministically parse text Jianpu (with chords & aligned lyrics) into a ScoreSpec IR."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    title = default_title
    subtitle: str | None = None
    composer: str | None = None
    lyricist: str | None = None
    key_str = "C"
    active_key_info: KeyInfo | None = None
    time_str = "4/4"
    tempo = 80
    capo: int | None = None
    base_octave = octave_override

    measures_drafts: list[_ParsedMeasureDraft] = []
    # Map line index -> list of draft indices created on that music line (for lyric alignment)
    last_music_line_drafts: list[_ParsedMeasureDraft] = []
    pending_section: str | None = None
    pending_tie_across_bar = False

    for raw_line in lines:
        s = raw_line.strip()
        if not s or s.startswith(("#", "//")):
            continue

        # Header metadata
        hm = _HEADER_RE.match(s)
        if hm:
            k = hm.group(1).lower()
            v = hm.group(2).strip()
            if k in {"title", "歌名", "曲名"}:
                title = v
            elif k in {"subtitle", "副標"}:
                subtitle = v
            elif k in {"composer", "作曲", "artist", "歌手"}:
                composer = v
            elif k in {"lyricist", "作詞"}:
                lyricist = v
            elif k in {"key", "調性", "調號"}:
                key_str = normalize_accidentals(re.sub(r"^1\s*=\s*", "", v))
            elif k in {"time", "拍號"}:
                time_str = v
            elif k in {"tempo", "bpm", "速度"}:
                m_num = re.search(r"\d+", v)
                if m_num:
                    tempo = int(m_num.group(0))
            elif k in {"capo", "移調夾"}:
                m_num = re.search(r"\d+", v)
                if m_num:
                    capo = int(m_num.group(0))
            elif k == "octave":
                m_num = re.search(r"\d+", v)
                if m_num:
                    base_octave = int(m_num.group(0))
            continue

        # Short Jianpu header line like "1=C 4/4 BPM=76"
        km = _JIANPU_KEY_SHORT_RE.match(s)
        if km and "|" not in s:
            key_str = normalize_accidentals(km.group(1))
            rest = km.group(2)
            tm = re.search(r"(\d+/\d+)", rest)
            if tm:
                time_str = tm.group(1)
            bm = re.search(r"(?:BPM|Tempo|q)\s*[:=]?\s*(\d{2,3})", rest, re.IGNORECASE)
            if bm:
                tempo = int(bm.group(1))
            continue

        # Section header line like "[Verse 1]" or "[副歌]"
        sm = _SECTION_LINE_RE.match(s)
        if sm and "|" not in s:
            pending_section = sm.group(1).strip()
            continue

        # Lyric line aligning to the preceding music line's measures (supports L:, L1:, L2:)
        lm = _LYRIC_LINE_RE.match(s)
        if lm:
            verse_num = int(lm.group(1)) if lm.group(1) else 1
            lyric_tokens = _tokenize_lyrics(lm.group(2))
            tok_idx = 0
            for draft in last_music_line_drafts:
                if not draft.events:
                    continue
                for ev in draft.events:
                    if ev.pitch_str is None or ev.tie_stop:
                        continue
                    if tok_idx < len(lyric_tokens):
                        tok = lyric_tokens[tok_idx]
                        tok_idx += 1
                        if verse_num == 1 and ev.inline_lyrics is None:
                            ev.inline_lyric = tok
                        else:
                            if ev.inline_lyrics is None:
                                ev.inline_lyrics = [ev.inline_lyric or ""]
                                ev.inline_lyric = None
                            while len(ev.inline_lyrics) < verse_num:
                                ev.inline_lyrics.append("")
                            ev.inline_lyrics[verse_num - 1] = tok
            continue

        # Ignore non-music markup / tool-call lines and require barlines on Jianpu music lines
        if (
            "<｜" in s
            or "<invoke" in s
            or "</invoke" in s
            or "<parameter" in s
            or ("|" not in s and "‖" not in s)
        ):
            continue

        # Music line containing Jianpu measures separated by barlines
        key_info = active_key_info if active_key_info is not None else parse_key(key_str)

        # Split preserving repeat barlines (`|:`, `:|`, `||`, `|`)
        raw_line_norm = s.replace("‖", "||")
        # Normalize tokens around barlines by scanning bar delimiters
        bar_pattern = re.compile(r"(\|\:|\:\||\|\||\|)")
        parts = bar_pattern.split(raw_line_norm)

        line_drafts: list[_ParsedMeasureDraft] = []
        next_repeat_start = False

        idx = 0
        while idx < len(parts):
            seg = parts[idx].strip()
            if seg in {"|", "||", "|:", ":|"}:
                if seg == "|:":
                    next_repeat_start = True
                elif seg == ":|" and line_drafts:
                    line_drafts[-1].repeat_end = True
                elif seg == "||" and line_drafts:
                    line_drafts[-1].barline = "double"
                idx += 1
                continue

            if not seg:
                idx += 1
                continue

            tokens = _tokenize_measure_body(seg)
            if not tokens:
                idx += 1
                continue

            chords_in_bar: list[tuple[Fraction, str]] = []
            events_in_bar: list[_ParsedEvent] = []
            scale_stack: list[Fraction] = [Fraction(1, 1)]
            cursor = Fraction(0, 1)
            pending_tie_in_bar = pending_tie_across_bar
            pending_tie_across_bar = False
            bar_key_change: str | None = None
            bar_time_change: str | None = None
            bar_tempo_change: int | None = None
            bar_ending: int | None = None
            bar_segno = False
            bar_ds_text: str | None = None
            bar_cue: str | None = None
            bar_rit = False
            bar_sys_break = False

            for tok in tokens:
                if tok == "(":
                    scale_stack.append(scale_stack[-1] * Fraction(1, 2))
                    continue
                if tok == "3(":
                    # Triplet group: 3 notes in the time of 2 (on current level's eighth = 1/3 beat)
                    scale_stack.append(scale_stack[-1] * Fraction(1, 3))
                    continue
                if tok == ")":
                    if len(scale_stack) > 1:
                        scale_stack.pop()
                    continue
                if tok.startswith("[") and tok.endswith("]"):
                    sym = tok[1:-1].strip()
                    if not sym:
                        continue
                    low_sym = sym.lower()
                    # Inline bar directives for Compact Jianpu DSL
                    if low_sym.startswith("key:"):
                        raw_k = normalize_accidentals(re.sub(r"^1\s*=\s*", "", sym.split(":", 1)[1].strip()))
                        key_info = parse_key(raw_k)
                        active_key_info = key_info
                        bar_key_change = key_info.canonical
                        continue
                    if low_sym.startswith("time:"):
                        bar_time_change = parse_time_signature(sym.split(":", 1)[1].strip()).canonical
                        continue
                    if low_sym.startswith(("tempo:", "bpm:")):
                        m_bpm = re.search(r"\d+", sym)
                        if m_bpm:
                            bar_tempo_change = int(m_bpm.group(0))
                        continue
                    if low_sym == "segno":
                        bar_segno = True
                        continue
                    if low_sym in {"rit", "rit."}:
                        bar_rit = True
                        continue
                    if low_sym == "break":
                        bar_sys_break = True
                        continue
                    if low_sym.startswith("cue:"):
                        bar_cue = sym.split(":", 1)[1].strip()
                        continue
                    if low_sym.startswith(("d.s.", "d.c.")):
                        bar_ds_text = sym
                        continue
                    m_end = re.fullmatch(r"([1-4])\.", sym)
                    if m_end:
                        bar_ending = int(m_end.group(1))
                        continue
                    # Otherwise treat as a chord symbol
                    canonical = parse_chord(sym).canonical
                    chords_in_bar.append((cursor, canonical))
                    continue
                if tok.startswith("{") and tok.endswith("}"):
                    lyr = tok[1:-1].strip()
                    if events_in_bar and lyr:
                        events_in_bar[-1].inline_lyric = lyr
                    continue
                if tok == "~":
                    if events_in_bar and events_in_bar[-1].pitch_str is not None:
                        events_in_bar[-1].tie_start = True
                        pending_tie_in_bar = True
                    continue
                if tok == "-":
                    if not events_in_bar:
                        raise ValueError(f"Unexpected '-' prolongation dash at start of measure: '{seg}'")
                    add_dur = scale_stack[-1]
                    events_in_bar[-1].duration += add_dur
                    cursor += add_dur
                    continue

                # Regular Jianpu note or rest
                pitch_str, dur = _parse_single_jianpu_note(
                    tok, key=key_info, scale_factor=scale_stack[-1], base_octave=base_octave
                )
                ev = _ParsedEvent(pitch_str=pitch_str, duration=dur)
                if pending_tie_in_bar and pitch_str is not None:
                    ev.tie_stop = True
                    pending_tie_in_bar = False
                events_in_bar.append(ev)
                cursor += dur

            if pending_tie_in_bar:
                pending_tie_across_bar = True

            draft = _ParsedMeasureDraft(
                section=pending_section,
                key_change=bar_key_change,
                time_change=bar_time_change,
                tempo_change=bar_tempo_change,
                repeat_start=next_repeat_start,
                ending=bar_ending,
                segno=bar_segno,
                ds_text=bar_ds_text,
                cue=bar_cue,
                rit=bar_rit,
                system_break=bar_sys_break,
                chords=chords_in_bar,
                events=events_in_bar,
            )
            pending_section = None
            next_repeat_start = False
            line_drafts.append(draft)
            measures_drafts.append(draft)
            idx += 1

        if line_drafts:
            last_music_line_drafts = line_drafts

    if not measures_drafts:
        raise ValueError("No Jianpu measures found in input text.")

    ts_info = parse_time_signature(time_str)
    capacity = ts_info.quarter_capacity

    # Convert drafts into MeasureSpec list (auto-detect pickup on measure 0 if shorter than capacity)
    ir_measures: list[MeasureSpec] = []
    has_pitched_melody = False
    for m_idx, draft in enumerate(measures_drafts):
        events = draft.events or []
        total_dur = sum((ev.duration for ev in events), Fraction(0, 1))
        is_pickup = (m_idx == 0 and total_dur < capacity)

        ir_notes: list[NoteEvent] = []
        for ev in events:
            if ev.pitch_str is not None and ev.pitch_str != "slash":
                has_pitched_melody = True
            tie_state: str | None = None
            if ev.tie_start and ev.tie_stop:
                tie_state = "continue"
            elif ev.tie_start:
                tie_state = "start"
            elif ev.tie_stop:
                tie_state = "stop"
            ir_notes.append(
                NoteEvent(
                    pitch=ev.pitch_str if ev.pitch_str is not None else "rest",
                    duration=_format_fraction_for_ir(ev.duration),
                    lyric=ev.inline_lyric,
                    lyrics=ev.inline_lyrics,
                    tie=tie_state,  # type: ignore[arg-type]
                )
            )

        ir_chords = [
            ChordEvent(
                beat=_format_fraction_for_ir(offset + Fraction(1, 1)),
                symbol=sym,
            )
            for offset, sym in (draft.chords or [])
        ]

        ir_measures.append(
            MeasureSpec(
                section=draft.section,
                pickup=is_pickup,
                key=draft.key_change,
                time_signature=draft.time_change,
                tempo=draft.tempo_change,
                repeat_start=draft.repeat_start,
                repeat_end=draft.repeat_end,
                ending=draft.ending,
                segno=draft.segno,
                ds_text=draft.ds_text,
                cue=draft.cue,
                rit=draft.rit,
                system_break=draft.system_break,
                barline=draft.barline,  # type: ignore[arg-type]
                chords=ir_chords,
                notes=ir_notes,
            )
        )

    score = ScoreSpec(
        title=title,
        subtitle=subtitle,
        composer=composer,
        lyricist=lyricist,
        key=parse_key(key_str).canonical,
        time_signature=ts_info.canonical,
        tempo=tempo,
        capo=capo,
        melody_mode="melody" if has_pitched_melody else "slash_chords",
        measures=ir_measures,
    )
    if auto_fix_beats_flag:
        auto_fix_beats(score)
    return score


def looks_like_jianpu_text(text: str) -> bool:
    """Detect whether a plain text file is text Jianpu rather than a chord-only chart."""
    if re.search(r"^\s*1\s*=\s*[A-G]", text, flags=re.MULTILINE | re.IGNORECASE):
        return True
    # Check for barlines with Jianpu scale digits (e.g., "| 5 3 2 1 |")
    bar_matches = re.findall(r"\|\s*(?:\[[^\]]+\]\s*)?[#b]?[0-7]", text)
    return len(bar_matches) >= 2


def prepare_jianpu_image(
    source_path: Path,
    dest_dir: Path,
    max_dimension: int = 2400,
) -> Path:
    """Normalize a local Jianpu image into a crisp RGB PNG inside dest_dir."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    out_path = dest_dir / f"{source_path.stem}.png"
    with Image.open(source_path) as img:
        rgb = img.convert("RGB")
        w, h = rgb.size
        if max(w, h) > max_dimension:
            scale = max_dimension / max(w, h)
            rgb = rgb.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)
        rgb.save(out_path, format="PNG")
    return out_path


def rasterize_jianpu_pdf(
    pdf_path: Path,
    dest_dir: Path,
    dpi: int = 200,
    max_pages: int = 12,
) -> list[Path]:
    """Render pages of a Jianpu PDF into high-resolution PNGs via pypdfium2."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    pdf = pdfium.PdfDocument(str(pdf_path))
    scale = dpi / 72.0
    out_paths: list[Path] = []
    page_count = min(len(pdf), max_pages)
    for idx in range(page_count):
        page = pdf[idx]
        bitmap = page.render(scale=scale)
        pil_img = bitmap.to_pil()
        out_file = dest_dir / f"{pdf_path.stem}_page_{idx + 1:02d}.png"
        pil_img.save(out_file, format="PNG")
        out_paths.append(out_file)
        page.close()
    pdf.close()
    return out_paths


def ingest_jianpu_file(
    file_path: Path,
    images_dir: Path,
    origin_label: str | None = None,
) -> SourceItem:
    """Ingest a local Jianpu text, image, or PDF file into a SourceItem."""
    origin = origin_label or str(file_path.resolve())
    suffix = file_path.suffix.lower()

    if suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}:
        prepared = prepare_jianpu_image(file_path, images_dir)
        return SourceItem(
            kind="image_jianpu",
            origin=origin,
            title=file_path.stem,
            image_paths=[str(prepared.resolve())],
        )

    if suffix == ".pdf":
        page_imgs = rasterize_jianpu_pdf(file_path, images_dir)
        return SourceItem(
            kind="pdf_jianpu",
            origin=origin,
            title=file_path.stem,
            image_paths=[str(p.resolve()) for p in page_imgs],
        )

    # Plain text Jianpu
    raw = file_path.read_text(encoding="utf-8")
    parsed_score: ScoreSpec | None = None
    warnings: list[str] = []
    try:
        parsed_score = parse_jianpu_text(raw, default_title=file_path.stem)
    except (ValueError, KeyError, IndexError) as exc:
        warnings.append(f"Deterministic Jianpu parse failed ({exc}); falling back to LLM agent.")

    return SourceItem(
        kind="text_jianpu",
        origin=origin,
        title=parsed_score.title if parsed_score else file_path.stem,
        artist=parsed_score.composer if parsed_score else None,
        key=parsed_score.key if parsed_score else None,
        capo=parsed_score.capo if parsed_score else None,
        tempo=parsed_score.tempo if parsed_score else None,
        time_signature=parsed_score.time_signature if parsed_score else None,
        raw_text=raw,
        parsed_score=parsed_score,
        warnings=warnings,
    )


def download_media_url(url: str, dest_dir: Path, timeout: float = 30.0) -> Path:
    """Download a remote image or PDF Jianpu sheet into dest_dir."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    parsed = urlparse(url)
    name = Path(parsed.path).name or "jianpu_sheet"
    if "." not in name:
        name += ".png"

    with httpx.Client(headers=DEFAULT_HEADERS, follow_redirects=True, timeout=timeout) as client:
        resp = client.get(url)
        resp.raise_for_status()
        ct = resp.headers.get("content-type", "").lower()
        if "pdf" in ct and not name.lower().endswith(".pdf"):
            name = f"{Path(name).stem}.pdf"
        elif "jpeg" in ct and not name.lower().endswith((".jpg", ".jpeg")):
            name = f"{Path(name).stem}.jpg"
        elif "png" in ct and not name.lower().endswith(".png"):
            name = f"{Path(name).stem}.png"
        out_path = dest_dir / name
        out_path.write_bytes(resp.content)
        return out_path
