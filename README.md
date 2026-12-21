# any2score

**Turn MusicXML, MIDI, Jianpu, web chord charts, and audio into gig-ready, zero-CDN offline HTML5 sheet music & MuseScore 4 scores.**

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![MCP Compatible](https://img.shields.io/badge/MCP-Stdio%20Server-purple.svg)](#agent-harnesses--mcp)

[繁體中文說明 (Traditional Chinese README)](README.zh-TW.md) · [7-Model × 20-Song Benchmark](BENCHMARK.md) · [Public-Domain Showcase (`docs/`)](docs/index.html)

---

## Why `any2score`?

Most sheet music workflows force you to choose between static PDFs (painful to transpose or flip on an iPad) and heavy desktop notation software. **`any2score`** compiles any source into a **single self-contained HTML5 file** that works 100% offline on desktop, iPad, or stage tablets — plus native **MuseScore 4** (`.musicxml` / `.mscz`) and **smart A4 PDFs**.

### Works Two Ways: Zero-LLM (Instant) or AI-Assisted (Any Agent / LLM)

- **⚡ Zero-LLM Direct Mode (0 API keys, <100ms)**: Drop in any `.musicxml`, `.mxl`, `.mid`, `.midi`, or `.jianpu.txt` and immediately get an interactive gig sheet with live transpose, Guitar/Ukulele chord diagrams, Bass/Treble clef toggle, Web Audio playback, and smart V.S. A4 PDF export.
- **🤖 Multi-Harness AI Mode (Web / Images / PDFs / Audio)**: Feed web chord charts (Ultimate Guitar, 91譜, Chord4, U-FRET, ChordPro), Jianpu images/PDFs/webpages, Spotify/YouTube links, or local audio (`.wav`/`.mp3`/`.m4a`), and let your existing coding agent (**Pi Agent**, **Claude Code**, **Antigravity**, **Codex**, **Cursor via MCP**) or **self-hosted LLM (Ollama / vLLM)** transcribe it into validated melody + chords + lyrics.

---

## Highlights for Working Musicians

- **Zero-CDN Single-File HTML5 App**: Works completely offline on macOS, Windows, Linux, iPadOS, and Android.
- **Fixed Base Key + Live Transpose (`-6..+7`) + Octave (`-2..+2`)**: Instant diatonic respelling across staff, chord symbols, guitar/ukulele diagrams, Web Audio playback, PDF, and MusicXML export.
- **Transposing Instrument Presets & Clef Switching**: One-click **`Concert C` / `B♭ (+2)` / `E♭ (-3)` / `F (+7)`** presets for trumpet, clarinet, sax, and horn, plus live **Treble (`𝄞`) / Bass (`𝄢`) Clef** toggle.
- **Guitar (6-string) & Ukulele (4-string) Chord Diagrams**: Auto-generated open & movable barre fingerings that update live as you transpose.
- **Gig-Ready Page Turning & Stage Mode**:
  - Switch between **Scroll** (with A4 break markers), **1-Page**, and **2-Page Open-Book Spread**.
  - **Smart Musical Pagination & `V.S.` Turn Cues**: Avoids orphan section headers, prefers breaks on rests/long notes, and prints next-page **`V.S.`** lookahead bars (measure #, section, transposed chords, opening lyrics) in both the browser and A4 PDF.
  - **Compact Pages** toggle (often fits 3-page charts onto a 2-page zero-turn spread!), **Section Quick-Jump pills**, **Stage Mode (`F`)** with **Screen Wake Lock**, **Hands-Free BPM Auto-Scroll**, touch swipe, and **Bluetooth Foot-Pedal (`←/→`, `PgUp/PgDn`)** support.
- **Sample-Accurate Web Audio Player**: Sticky 1-click Play/Pause/Stop bar, **A–B Loop**, **Jazz Swing**, Metronome, Melody/Chords mute, and strictly non-overlapping pickup-bar scheduling.
- **Multilingual UI (`EN / 繁中 / 简中`)**: Auto-detects browser locale with a live toolbar switcher.
- **MuseScore 4 & Voice-Led Piano Arranger**: Exports clean `.musicxml` / `.mscz` / `.pdf` / `.png` / `.mid`, with `lead-sheet` or `piano-vocal` layouts in **`ballad`**, **`arpeggio`**, **`block`**, **`jazz`** (walking bass + Charleston comping), and **`bossa`** styles.
- **Built-In Pure-NumPy Audio Analyzer**: FFT-accelerated **YIN pitch tracking** + **Chroma chord recognition** + tempo/key detection + optional `yt-dlp` / `demucs` vocal separation.

---

## 5-Second Quickstart (Zero API Keys!)

```bash
git clone https://github.com/cwlee-victor/any2score.git
cd any2score
uv sync --extra dev

# 1. Build an interactive HTML5 score directly from Jianpu, MusicXML, MXL, or MIDI (0 tokens!)
uv run any2score build examples/jasmine_flower.jianpu.txt -o out/jasmine.html --no-mscz
uv run any2score build examples/amazing_grace.json -o out/amazing_grace.html --no-mscz
uv run any2score build path/to/any_song.musicxml -o out/song.html --no-mscz
uv run any2score build path/to/any_song.mid -o out/midi_song.html --no-mscz

# 2. Build a searchable local Songbook Hub (out/index.html)
uv run any2score library

# 3. Check your local environment (MuseScore 4, audio tools, harnesses)
uv run any2score doctor
```

> Install [MuseScore 4](https://musescore.org/) to also embed native `.mscz` files and batch-export `--pdf`, `--png`, `--mid`, or `--mp3`.

---

## Architecture

```text
  MusicXML / MXL / MIDI / Jianpu DSL ──────────────┐ (Zero-LLM Fast Path, <100ms)
                                                   ▼
  Web Chords / Jianpu PDF·Img / Audio ──► [ Pluggable Agent Harness / MCP ] ──► LeadSheet IR (ScoreSpec)
                                           (Pi · Claude Code · Antigravity       strict Fraction validator
                                            Codex · Direct API · Ollama)         + optional --auto-fix-beats
                                                   │
                 ┌─────────────────────────────────┼─────────────────────────────────┐
                 ▼                                 ▼                                 ▼
     Interactive HTML5 App (.html)        MusicXML 4.0 + Piano Arranger       Songbook Hub (index.html)
     (SVG · Transpose · Clef · Uke/Gtr    (lead-sheet | piano-vocal:          Searchable local library
      Web Audio · V.S. A4 PDF · i18n)      ballad/arpeggio/block/jazz/bossa)  & GitHub Pages showcase
                                                   │
                                                   ▼
                                          MuseScore 4 CLI (.mscz / .pdf / .png / .mid)
```

---

## Agent Harnesses & MCP

`any2score` works cleanly with whichever AI coding environment you already pay for — no duplicate API billing required:

| Harness / Client | Integration | Setup |
|---|---|---|
| **Antigravity** | Auto-discovers `.agents/skills/any2score/SKILL.md` & `AGENTS.md` | Open repo (or run `any2score harness config antigravity`) |
| **Claude Code** | Auto-reads `CLAUDE.md` + Stdio MCP Server | `uv run any2score harness config claude-code --write` |
| **Codex CLI** | Auto-reads `AGENTS.md` + `--harness codex` + MCP | `uv run any2score harness config codex` |
| **Pi Agent (Default)** | Built-in default for `any2score generate` (auto-falls back to `direct` API) | `uv run any2score generate <inputs...> -o out/song.html --compact` |
| **Any MCP Client (Cursor, etc.)** | Zero-dependency Stdio JSON-RPC 2.0 MCP Server | `uv run any2score mcp` |
| **Local / Self-Hosted LLM** | OpenAI-compatible endpoint (Ollama, vLLM, LM Studio) | `--harness direct --provider openai-compatible --base-url http://localhost:11434/v1` |

### Audio-to-LeadSheet Pipeline (YIN Melody + Chroma Chords)

```bash
# Extract melody + Chroma chord progression from local audio (.wav / .mp3 / .m4a)
uv run any2score transcribe-audio song.wav -o work/song.json --bpm 120 --key C
uv run any2score build work/song.json -o out/song.html --layout piano-vocal --piano-style jazz --pdf

# Multi-source fusion: combine local audio + web chord chart
uv run any2score fetch song.mp3 "https://tabs.ultimate-guitar.com/..." -w work/fusion
```

---

## Benchmark Summary (7 Models × 20 Songs)

We evaluated 7 models across 20 songs in 5 genres (148 total runs). Full results & analysis are in [BENCHMARK.md](BENCHMARK.md).

| Model / Harness | Pass@1 | Pass@3 | Composite (20) | Avg Latency | Key Finding |
|---|---:|---:|---:|---:|---|
| **Antigravity · Gemini Carbon (High)** | 100% | 100% | **96.3** | 239.9s | Highest lyric recall (87.3%) & musical polish |
| **Antigravity · Gemini Neon (High)** | 100% | 100% | **95.3** | 93.5s | 5/5 modulations + 2/2 meter changes |
| **Antigravity · Gemini Helium (High)** | 100% | 100% | **94.1\*** | **46.9s** | 5.1× faster than Carbon; best daily speed/quality |
| **Pi · `deepseek-v4.1-flash` (`--compact`)** | 60% | 100% | 89.5 | 82.5s | Compact DSL saves **65% tokens & 43% latency** vs JSON |
| **Pi · `kimi-k3.1-pro` (`--compact`)** | 20% | 65% → **100%\*** | 85.8 | 86.9s | Best Pi theory (90% key); `--auto-fix-beats` rescues 7/7 fails |
| **Pi · `minimax-m4` (`--compact`)** | **85%** | 100% | 80.3 | 70.4s | Lowest tokens & highest Pi Pass@1; zero hallucinated melodies |

---

## CLI Reference

| Command | Purpose |
|---|---|
| `any2score build <input> -o <out.html>` | Compile `.json`, `.musicxml`, `.mxl`, `.mid`, `.midi`, or `.jianpu.txt` → Interactive HTML5 + MuseScore |
| `any2score fetch <inputs...> -w <dir>` | Ingest web chords, Jianpu webpages/images/PDFs, MusicXML/MIDI, Spotify/YouTube, or audio |
| `any2score transcribe-audio <file> -o <json>` | Extract YIN melody + Chroma chords + BPM/key from local audio |
| `any2score parse-jianpu <file> -o <json>` | Deterministically parse Compact Jianpu DSL (`--auto-fix-beats` optional) |
| `any2score validate <score.json>` | Strictly validate rational bar beat totals, chord syntax, pitches, and ties |
| `any2score generate <inputs...> -o <out.html>` | End-to-end pipeline via selected Agent Harness (`--compact`, `--auto-fix-beats`, `--piano-style jazz\|bossa`) |
| `any2score library [-d out]` | Scan generated `.html` scores and build a searchable Songbook Hub (`index.html`) |
| `any2score harness list \| config <target>` | Check available harnesses and print Claude Code / Antigravity / Codex / Pi / MCP configs |
| `any2score mcp` | Start the built-in Stdio JSON-RPC 2.0 MCP server |
| `any2score doctor` | Check Python, MuseScore 4, audio tools, harnesses, and LLM settings |

---

## Development & Contributing

```bash
uv sync --extra dev
uv run pytest -v
uv run ruff check src tests
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines. Licensed under the [MIT License](LICENSE).
