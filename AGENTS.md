# any2score — Agent Instructions

This repository converts web chord charts (91譜, Ultimate Guitar, Chord4, U-FRET, ChordPro, text) and Jianpu (簡譜 text, images, PDFs) into an **interactive HTML5 sheet music viewer** (`.html`, featuring fixed base key + live Transpose, Web Audio playback, Staff/Jianpu/C-D-E/Lyrics toggles, direct A4 PDF download, and MuseScore `.musicxml`/`.mscz` export) as well as native MuseScore 4 sheet music (`.mscz`, `.musicxml`, `.pdf`, `.png`) in either `lead-sheet` or `piano-vocal` layout.

## Working in Antigravity (Zero API Key Mode)
When asked to transcribe a song or URL/image/PDF into sheet music, read and follow the workspace skill at `.agents/skills/any2score/SKILL.md`:
1. `uv run any2score fetch <inputs...> -w work/<slug>`
2. Inspect `work/<slug>/source_summary.md` and any `work/<slug>/images/*.png`
3. Produce `work/<slug>/score.json` (LeadSheet IR)
4. Loop `uv run any2score validate work/<slug>/score.json` until valid
5. Run `uv run any2score build work/<slug>/score.json -o out/<slug>.html --pdf --png`
6. Visually inspect `out/<slug>-*.png` via `read_file` before replying to the user.

## Architecture Quick Reference
- `src/any2score/schema.py` — Pydantic LeadSheet IR (`ScoreSpec`, `MeasureSpec`, `NoteEvent`, `ChordEvent`)
- `src/any2score/theory.py` — Rational beat math (`Fraction`), pitch/key/meter/chord parsing, Jianpu degree mapping
- `src/any2score/validator.py` — Strict rhythm, chord, pitch, and tie validation
- `src/any2score/html_renderer.py` — Self-contained interactive HTML5 sheet music renderer (Vector SVG with mid-score key/meter changes, live Transpose & Octave, A–B Loop, Swing, Guitar Chord Diagrams, Web Audio playback, client-side PDF & MusicXML/MSCZ export)
- `src/any2score/library.py` — Searchable local Songbook Hub (`out/index.html`) generator
- `src/any2score/compiler.py` — Deterministic LeadSheet IR -> MusicXML 4.0 compiler
- `src/any2score/piano_arranger.py` — Voice-led piano accompaniment generator (`ballad`, `arpeggio`, `block`)
- `src/any2score/musescore.py` — MuseScore 4 CLI batch exporter (`.mscz`, `.pdf`, `.png`, `.mid`, `.mp3`)
- `src/any2score/sources/` — Web chord extractors, Compact Jianpu DSL + image/PDF/webpage scraper, Spotify/YouTube metadata resolvers, and Phase 2 Audio-to-Melody YIN transcription (`audio.py`)
- `src/any2score/harnesses/` — Pluggable Agent Harness adapters (`pi` default with `direct` API/self-hosted fallback, `claude-code`, `codex`, `antigravity`, `custom`) + zero-dependency Stdio MCP Server (`any2score mcp`)
- `src/any2score/llm/` & `src/any2score/agent.py` — Multi-provider LLM client (`gemini`, `openai`, `openai-compatible`, `anthropic`) with JSON & Compact Jianpu validation repair loops
