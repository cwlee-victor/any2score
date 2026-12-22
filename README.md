# any2score

**Turn MusicXML, MIDI, Jianpu, web chord charts, and audio into gig-ready, zero-CDN offline HTML5 sheet music & MuseScore 4 scores.**

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![MCP Compatible](https://img.shields.io/badge/MCP-Stdio%20Server-purple.svg)](#agent-harnesses--mcp)

[**Live Interactive Demo**](https://cwlee-victor.github.io/any2score/) · [繁體中文說明](README.zh-TW.md) · [10-Model × 20-Song Benchmark](BENCHMARK.md) · [Author Portfolio](https://cwlee-victor.github.io/)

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

## Benchmark Summary (v2: 9 Models × 20 Songs, 100% Blind Text)

We evaluated 10 models across 20 songs in 5 genres under strict pure-text blind parity (208 total runs). Full results & melody audit are in [BENCHMARK.md](BENCHMARK.md).

| Model / Harness | Pass@1 | Pass@3 *(+AutoFix)* | Composite | Avg Latency | Key Finding |
|---|---:|---:|---:|---:|---|
| **Antigravity · Gemini Neon (High)** | **100%** | **100%** | **95.9** | 92.7s | #1 overall; 20/20 Pass@1, 2× faster than Carbon |
| **Antigravity · Gemini Carbon (High)** | **100%** | **100%** | **95.8** | 182.6s | Highest lyric recall (87.2%) & 20/20 Pass@1 |
| **Antigravity · Gemini Helium (High)** | 95% | **100%** | **95.7** | **43.9s** | 4.2× faster than Carbon; best daily speed/quality |
| **Antigravity · Claude Opus 5.5 (Medium)** | 95% | **100%** | **95.7** | 108.7s | Exact Real Book melodies on jazz standards; discloses approximate pop melodies |
| **Antigravity · Claude Sonnet 5.5 (Medium)** | 95% | **100%** | **95.2** | 34.6s | Fast, but script-generated melodies and 2 wrong keys (capo ignored) |
| **Antigravity · Gemini Hydrogen (High)** | 95% | **100%** | **94.4\*** | 56.5s | Standard vocal Hiragana morae; 20/20 full melody |
| **Pi · `kimi-k3.1-pro` (`--compact`)** | 20% | 75% → **95%** | **87.2** | 95.3s | #1 Pi quality (80.8% lyrics, 20/20 melody); AutoFix +20% |
| **Pi · `deepseek-v4.1-flash` (`--compact`)** | **50%** | 95% | **87.0** | **66.1s** | Fastest Pi & highest Pi Pass@1; 83.9% exact chords |
| **Pi · `minimax-m4` (`--compact`)** | 45% | 95% → **100%** | **81.2** | 82.5s | 100% pass w/ AutoFix; lowest input tokens |
| **Pi · `grok-4.7` (`--compact`)** | 25% | 85% → **90%** | **74.7** | 138.9s | 500K output; 83.9 avg on passing 17 (2 tool-hallucination 0s) |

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
