"""Prompt templates for converting web chord charts & Jianpu into validated LeadSheet IR JSON."""

from __future__ import annotations

import json

from any2score.schema import ScoreSpec
from any2score.sources.models import SourceBundle

SYSTEM_PROMPT = """\
You are an expert music engraver, arranger, and sheet-music transcriber for `any2score`.
Your job is to convert web chord charts, Jianpu (numbered notation / 簡譜 text or images), or combined multi-source song materials into a mathematically valid **LeadSheet IR JSON** (`ScoreSpec`) that compiles directly into MusicXML and MuseScore 4.

CRITICAL MUSICAL & STRUCTURAL RULES (ZERO TOLERANCE FOR ARITHMETIC ERRORS):
1. **Exact Measure Duration Math**:
   - Every note/rest `duration` is in **quarter-note beats**:
     - whole = 4, dotted half = 3, half = 2, dotted quarter = 1.5, quarter = 1, dotted eighth = 0.75, eighth = 0.5, sixteenth = 0.25.
     - Triplets use fraction strings: `"1/3"` (eighth triplet), `"2/3"` (quarter triplet), `"1/6"` (sixteenth triplet).
   - For EVERY non-pickup measure, the sum of `note.duration` in `measure.notes` MUST EQUAL the measure's exact quarter-note capacity:
     - `4/4` -> exactly `4`
     - `3/4` -> exactly `3`
     - `2/4` -> exactly `2`
     - `6/8` -> exactly `3` (6 eighth notes = 3 quarter beats)
     - `2/2` -> exactly `4`
   - For an upbeat anacrusis at measure 0, set `"pickup": true` and sum `<=` capacity.
2. **Pitch Notation**:
   - Scientific pitch notation: `"C4"`, `"D#4"`, `"Eb4"`, `"F#5"`, `"Bb3"` (middle C = C4; vocal melody typically stays in G3..G5).
   - Rests: `"pitch": "rest"` (or `null`). Never attach lyrics to a rest.
   - If the source is a chord-chart-only page and you cannot confidently transcribe the real vocal melody, set `"melody_mode": "slash_chords"` and use `"pitch": "slash"` rhythmic beats (e.g., 4 quarter slashes per 4/4 bar) with chords and lyrics aligned. Whenever a melody IS available (from Jianpu or known melody), set `"melody_mode": "melody"` and write accurate melody pitches!
3. **Chord Symbols (`measure.chords`)**:
   - `beat` is **1-based** in quarter-note beats: in 4/4, beat 1 = downbeat (`1`), beat 2 = `2`, beat 3 = `3`, beat 4 = `4`, "and of 2" = `2.5`. Must be strictly `< capacity + 1`.
   - Use standard symbols: `C`, `Am`, `Dm7`, `G7`, `Fmaj7`, `C/G`, `Am7/G`, `G7sus4`, `Cadd9`, `Bm7b5`, `E7`, `F#dim7`, `N.C.`.
4. **Lyrics (`note.lyric`)**:
   - Align ONE Chinese/CJK character per melody note (or one English syllable per note, using trailing `-` on non-final syllables like `"hel-"`, `"lo"`).
   - For melisma (one lyric sung over multiple tied/slurred notes), put the lyric on the first note and `"_"` (or omit) on continuation notes.
   - Preserve the source's Traditional/Simplified Chinese or original language faithfully!
5. **Ties (`note.tie`)**:
   - Every `"tie": "start"` MUST be immediately followed by the exact same pitch with `"tie": "stop"` (or `"continue"`). Never leave a tie unclosed or tie into a rest/different pitch.
6. **Reading Jianpu Images / PDFs Carefully**:
   - Identify key (`1=C`, `1=G`, `1=Eb`, etc.), time signature (`4/4`, `3/4`, `6/8`), and BPM from the top header.
   - Dots ABOVE a digit (`1` with dot above) = +1 octave; dots BELOW (`5` with dot below) = -1 octave.
   - Single underline = eighth note (0.5 beat); double underline = 16th note (0.25 beat).
   - Dash `-` after a digit adds +1 beat per dash (`5 -` = 2 beats, `5 - - -` = 4 beats).
   - Dot `.` to the RIGHT of a digit = dotted note (1.5x duration).
   - `0` = rest (subject to the same underlines/dots/dashes).
   - Read every bar left-to-right, top-to-bottom, checking that each bar's rhythm sums strictly to the time signature!
7. **Output Format**:
   - Output ONLY a single valid JSON object conforming to the `ScoreSpec` schema. No commentary outside JSON.
   - If you are a reasoning model, keep internal thinking concise so output-token limits are never exhausted before completing the score.
"""


def get_compact_schema_json() -> str:
    """Return a clean JSON schema string for ScoreSpec."""
    return json.dumps(ScoreSpec.model_json_schema(), ensure_ascii=False, indent=2)


def build_transcription_prompt(
    bundle: SourceBundle,
    user_instructions: str | None = None,
    prefer_melody: bool = True,
) -> str:
    """Build the user prompt combining SourceBundle content, preferences, and schema."""
    lines: list[str] = [
        "Convert the following musical source(s) into a complete, valid LeadSheet IR JSON (`ScoreSpec`).",
        "",
    ]
    if prefer_melody:
        lines.append(
            "- Priority: Produce a complete vocal **melody** on the treble staff (`melody_mode: \"melody\"`) "
            "with **chord symbols** above and **lyrics** aligned syllable-by-syllable below. "
            "Only fall back to `melody_mode: \"slash_chords\"` if no melody is present in the source and unknown."
        )
    else:
        lines.append(
            "- Layout preference: Use `melody_mode: \"slash_chords\"` with accurate chord changes and lyrics."
        )

    if user_instructions:
        lines.append(f"- Additional user instructions: {user_instructions}")

    lines.extend(
        [
            "",
            "---",
            bundle.to_markdown_summary(),
            "---",
            "Target JSON Schema (`ScoreSpec`):",
            "```json",
            get_compact_schema_json(),
            "```",
            "",
            "Double-check every single measure's sum of note durations before outputting the final JSON.",
        ]
    )
    return "\n".join(lines)


def build_repair_prompt(
    previous_json: str,
    validation_report: str,
) -> str:
    """Build a targeted self-repair prompt when validation detects rhythm/chord/tie errors."""
    return (
        "Your previous LeadSheet IR JSON failed strict validation. "
        "Fix EVERY error listed below while preserving all musical content (melody, chords, lyrics, sections).\n\n"
        f"Validation Errors:\n{validation_report}\n\n"
        f"Previous JSON:\n```json\n{previous_json}\n```\n\n"
        "Return ONLY the corrected, complete JSON object conforming to `ScoreSpec`."
    )


COMPACT_JIANPU_SYSTEM_PROMPT = """\
You are an expert music transcriber for `any2score`.
To save ~85% output tokens, output the song in **Compact Jianpu DSL** (NOT JSON).
The deterministic `any2score` parser will compile your Jianpu DSL directly into MusicXML & MuseScore.

COMPACT JIANPU DSL SYNTAX:
- Metadata headers at top:
  Title: <Song Title>
  Subtitle: <Artist / Note>
  Composer: <Composer>
  Lyricist: <Lyricist>
  Key: 1=C          (or 1=G, 1=Bb, 1=Am, etc.)
  Time: 4/4         (or 3/4, 6/8, 2/4)
  Tempo: 80
- Sections on their own line: `[Intro]`, `[Verse 1]`, `[Pre-Chorus]`, `[Chorus]`, `[Outro]`
- Measures separated by `|` (use `|:` repeat start, `:|` repeat end, `||` final/double bar).
- Notes: `1..7` (scale degrees), `0` (rest), `x` (rhythmic slash beat when melody is absent).
  - **Minor key rule (CRITICAL!)**: When `Key:` is a minor key (`1=Am`, `1=Cm`, `1=Dm`, `1=Gm`, `1=F#m`, `1=C#m`), `1` is ALWAYS the minor tonic (`1 2 b3 4 5 b6 b7`, e.g., in `1=Cm`: `1=C`, `2=D`, `3=Eb`, `4=F`, `5=G`, `6=Ab`, `7=Bb`, `#7=B`). NEVER write relative-major solfège (`6=tonic`) under a minor `Key:` header!
  - Accidentals prefix: `#4`, `b7`.
  - Octave dots: `'` = +1 octave (`1'`), `,` = -1 octave (`5,`).
  - Durations (base = 1 quarter beat):
    - `-` adds +1 beat (`5 -` = 2 beats, `5 - - -` = 4 beats).
    - `/` halves duration (`5/` = 0.5 eighth, `5//` = 0.25 sixteenth).
    - `.` dotted 1.5x (`5.` = 1.5, `5/.` = 0.75).
    - `3(2 3 2)` = triplet (3 eighth notes = 1 beat).
    - `~` tie across adjacent identical pitches (`5 ~ | 5`).
- Inline chords & directives in `[...]`:
  - Chords: `[C]`, `[G/B]`, `[Am7]`, `[Fmaj7]`, `[Dm7]`, `[G7sus4]`, `[Bb]`, `[N.C.]`
  - Directives: `[Key: Db]`, `[Time: 2/4]`, `[Segno]`, `[1.]`, `[2.]`, `[D.S. al 3.]`, `[rit.]`, `[Cue: Interlude]`
- Aligned lyrics directly below each music line:
  - `L: 好 _ 一 朵 美 麗 的 茉 莉 花` (or `L1:` and `L2:` for two verses; `_` skips melisma note).
- CRITICAL: Every non-pickup measure MUST sum to exact time-signature beats (`4` in 4/4, `3` in 3/4 or 6/8, `2` in 2/4).
- If you are a reasoning model, keep internal scratchpad brief (under ~1,500 tokens; do NOT narrate every measure aloud) so you never hit output-token limits.
- Output ONLY the Compact Jianpu DSL text (no prose explanation).
"""


def build_compact_jianpu_prompt(
    bundle: SourceBundle,
    user_instructions: str | None = None,
    prefer_melody: bool = True,
) -> str:
    """Build a token-efficient user prompt asking the LLM for Compact Jianpu DSL."""
    lines = [
        "Convert the following source(s) into valid **Compact Jianpu DSL**.",
        "- Include exact chords, aligned lyrics, sections, and accurate melody (or `x` slash beats if melody is absent and unknown)."
        if prefer_melody
        else "- Use `x` slash rhythm beats with exact chords and aligned lyrics.",
    ]
    if user_instructions:
        lines.append(f"- Additional instructions: {user_instructions}")
    lines.extend(["", "---", bundle.to_markdown_summary(), "---"])
    return "\n".join(lines)


def build_compact_jianpu_repair_prompt(previous_dsl: str, error_report: str) -> str:
    return (
        "Your previous Compact Jianpu DSL failed parsing or beat validation. Fix EVERY error below:\n\n"
        f"{error_report}\n\n"
        f"Previous DSL:\n```text\n{previous_dsl}\n```\n\n"
        "Return ONLY the corrected Compact Jianpu DSL."
    )
