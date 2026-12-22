# any2score

**AI-Agent-Native Sheet Music Pipeline — give Claude Code, Antigravity, Codex, Cursor (MCP), Pi Agent, or local LLMs the tools to turn web chord charts, Jianpu images/PDFs, Spotify/YouTube links, and audio into verified interactive HTML5 gig sheets & MuseScore 4 scores.**

[![MCP Compatible](https://img.shields.io/badge/MCP-Stdio%20Server-purple.svg)](#connect-your-ai-agent)
[![Agent Harnesses](https://img.shields.io/badge/Agents-Claude%20Code%20%7C%20Antigravity%20%7C%20Codex%20%7C%20Pi-blue.svg)](#agent-harnesses--mcp)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

[**Live Interactive Demo**](https://cwlee-victor.github.io/any2score/) · [繁體中文說明](README.zh-TW.md) · [10-Model × 20-Song Agent Benchmark](BENCHMARK.md) · [Author Portfolio](https://cwlee-victor.github.io/)

<p align="center">
  <a href="https://cwlee-victor.github.io/any2score/amazing_grace.html">
    <img src="docs/assets/demo-score.png" alt="any2score interactive offline HTML5 sheet music output (Amazing Grace, Public Domain)" width="860" />
  </a>
  <br />
  <sub>Zero-CDN offline HTML5 output compiled by <code>any2score</code> (Public Domain demo) — click to try live transpose, horn presets, Web Audio playback, A4 PDF, and MuseScore export.</sub>
</p>

---

## Built for AI Agents

LLMs are surprisingly good at reading messy real-world music sources — guitar tab pages, photographed Jianpu sheets, multi-key chord charts, lyrics, and audio pitch/chord contours — **if and only if you give them a deterministic compiler and strict verification loop**.

**`any2score`** is designed as an **agent-native toolkit & MCP server** that turns your existing AI coding agent into a reliable sheet-music transcriber and engraver:

- **Reuses Your Existing AI Agent (Zero Duplicate API Billing)**: Ships with auto-discovered `SKILL.md`, `CLAUDE.md`, `AGENTS.md`, a pluggable harness CLI (`pi`, `antigravity`, `claude-code`, `codex`, `custom`, or local `Ollama` / `vLLM`), and a zero-dependency **Stdio MCP Server (`any2score mcp`)**.
- **Strict Deterministic Verifier & Transparent Auto-Fix**: Agents never ship broken measures. `any2score validate` enforces exact rational `Fraction` bar durations, canonical chord syntax, pitch/key consistency, and tie pairing. Optional `--auto-fix-beats` repairs trailing off-beat bars **and records every fix onto `MeasureSpec.auto_fix_note`**, surfacing an amber pre-gig review banner + clickable bar jump pills in the HTML5 score (and `auto_fixed_bars` in CLI/MCP outputs) so musicians see exactly which bars to double-check before going on stage (hidden automatically in Stage Mode & A4 PDF).
- **Token-Saving Compact Jianpu DSL (`--compact`)**: Slashes score output tokens by **72%–75%** vs raw JSON while remaining 100% deterministic to parse, preventing context/output truncation on 100+ bar songs.
- **Multi-Source Grounding + Visual QA**: Agents can ingest web chord tabs (Ultimate Guitar, 91譜, Chord4, U-FRET, ChordPro), Jianpu webpages/images/PDFs, Spotify/YouTube metadata, and local audio (pure-NumPy YIN melody + Chroma chords), then visually inspect rendered PNGs before delivering the final score.
- **Zero-CDN Gig-Ready Output**: Every validated LeadSheet IR compiles into a single offline HTML5 sheet music app (live transpose, Guitar/Ukulele diagrams, Treble/Bass clef, Web Audio playback, smart V.S. A4 PDF) plus native **MuseScore 4** (`.musicxml` / `.mscz` / `.pdf` / `.png` / `.mid`).

<p align="center">
  <a href="https://cwlee-victor.github.io/any2score/jasmine_flower_autofix_demo.html">
    <img src="docs/assets/demo-autofix.png" alt="any2score pre-gig auto-fix review banner and highlighted repaired bars (Jasmine Flower, Public Domain)" width="860" />
  </a>
  <br />
  <sub>Transparent <code>--auto-fix-beats</code> review UI (<a href="https://cwlee-victor.github.io/any2score/jasmine_flower_autofix_demo.html">try live demo</a>) — highlights trailing pad/trim bars before the gig and hides cleanly in Stage Mode &amp; A4 PDF.</sub>
</p>

> **Bonus — Zero-LLM Fast Path (<100ms)**: Already have `.musicxml`, `.mxl`, `.mid`, `.midi`, or `.jianpu.txt`? `any2score build <file> -o out/song.html` compiles them directly with zero tokens.

---

## Connect Your AI Agent

### 1. Install Once

```bash
git clone https://github.com/cwlee-victor/any2score.git
cd any2score
uv sync --extra dev
uv run any2score doctor
```

### 2. Use Directly Inside Antigravity, Claude Code, or Codex

- **Antigravity**: Open the repository — Antigravity automatically discovers `.agents/skills/any2score/SKILL.md` and `AGENTS.md`. Just ask:
  > *"Transcribe `https://...` (or this Jianpu image / audio file) into an interactive HTML5 score in C with melody, chords, and lyrics."*
- **Claude Code**: Auto-reads `CLAUDE.md`, or register the local MCP server in one command:
  ```bash
  uv run any2score harness config claude-code --write
  ```
- **Codex CLI**: Auto-reads `AGENTS.md`, or print MCP/harness wiring with `uv run any2score harness config codex`.

### 3. Add as an MCP Server (Cursor, Claude Desktop, Any MCP Client)

`any2score mcp` starts a zero-dependency Stdio JSON-RPC 2.0 MCP server exposing `any2score_fetch`, `any2score_transcribe_audio`, `any2score_parse_jianpu`, `any2score_import_score`, `any2score_validate`, `any2score_build`, `any2score_library`, and `any2score_doctor`:

```json
{
  "mcpServers": {
    "any2score": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/any2score", "any2score", "mcp"]
    }
  }
}
```

### 4. Autonomous CLI Pipeline (Pi Agent / Any LLM API / Self-Hosted Ollama)

```bash
# Default Pi Agent harness with token-saving Compact DSL & deterministic beat repair
uv run any2score generate "https://tabs.ultimate-guitar.com/..." -o out/song.html --compact --auto-fix-beats --pdf

# Use Claude Code or Codex CLI as the backing agent harness
uv run any2score generate work/source.txt -o out/song.html --harness claude-code --compact

# Run 100% locally against Ollama / vLLM / LM Studio (OpenAI-compatible)
uv run any2score generate work/source.txt -o out/song.html \
  --harness direct --provider openai-compatible \
  --base-url http://localhost:11434/v1 --model qwen2.5 --compact --auto-fix-beats

# Ground an agent with local audio (YIN melody + Chroma chords) + web chord fusion
uv run any2score fetch song.mp3 "https://..." -w work/fusion
uv run any2score transcribe-audio song.wav -o work/song.json --bpm 120 --key C
```

---

## Agent Pipeline Architecture

```text
  Web Tabs / Jianpu Img·PDF / Spotify·YT / Audio (YIN+Chroma)
                              │
                              ▼  any2score fetch / transcribe-audio
                    Normalized SourceBundle
                              │
                              ▼  SKILL.md / MCP Tools / Pluggable Harness
       ┌────────────────────────────────────────────────┐
       │  AI Agent (Antigravity · Claude Code · Codex   │
       │            Cursor · Pi Agent · Ollama / vLLM)  │
       └──────────────────────┬─────────────────────────┘
                              │ emits Compact Jianpu DSL (-75% tokens)
                              │ or LeadSheet IR JSON
                              ▼
       ┌────────────────────────────────────────────────┐
       │  Deterministic Verifier & Repair Loop          │◄── auto-retry /
       │  Fraction bar math · chord/pitch/tie checks    │    --auto-fix-beats
       └──────────────────────┬─────────────────────────┘
                              │ (also accepts direct MusicXML/MIDI/Jianpu)
              ┌───────────────┴───────────────┐
              ▼                               ▼
   Interactive HTML5 Gig Sheet      MusicXML 4.0 + Piano Arranger
   (Zero CDN · Transpose · Clef     (lead-sheet | piano-vocal:
    Guitar/Uke · Web Audio · V.S.)   ballad/arpeggio/block/jazz/bossa)
              │                               │
              ▼                               ▼
     Songbook Hub (index.html)       MuseScore 4 CLI (.mscz/.pdf/.png/.mid)
```

---

## Agent Harnesses & MCP

| Harness / Client | Integration | Setup |
|---|---|---|
| **Antigravity** | Auto-discovers `.agents/skills/any2score/SKILL.md` & `AGENTS.md` | Open repo (or `uv run any2score harness config antigravity`) |
| **Claude Code** | Auto-reads `CLAUDE.md` + Stdio MCP Server | `uv run any2score harness config claude-code --write` |
| **Codex CLI** | Auto-reads `AGENTS.md` + `--harness codex` + MCP | `uv run any2score harness config codex` |
| **Pi Agent (Default)** | Built-in CLI default (auto-falls back to `direct` API) | `uv run any2score generate <inputs...> -o out/song.html --compact` |
| **Cursor / Any MCP Client** | Zero-dependency Stdio JSON-RPC 2.0 MCP Server | `uv run any2score mcp` |
| **Local / Self-Hosted LLM** | OpenAI-compatible endpoint (Ollama, vLLM, LM Studio) | `--harness direct --provider openai-compatible --base-url http://localhost:11434/v1` |

---

## 10-Model × 20-Song Agent Benchmark (v2, 208 Runs)

We benchmarked **10 models** across **20 multi-genre songs** (Cantopop, Mandopop, J-Pop, Indie Rock, Jazz Standards) under 100% blind pure-text parity with strict rational-beat and MuseScore compilation checks. Full analysis & jazz melody audit: [BENCHMARK.md](BENCHMARK.md).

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
| **Pi · `grok-4.7` (`--compact`)** | 25% | 85% → **90%** | **74.7** | 138.9s | 83.9 avg on passing 17 (2 tool-hallucination 0s) |

---

## Compiled Output Highlights (For Working Musicians)

Every score your agent compiles is a **single offline HTML5 file** (zero CDN) plus optional **MuseScore 4** artifacts:

- **Fixed Base Key + Live Transpose (`-6..+7`) + Octave (`-2..+2`)**: Instant diatonic respelling across staff, chord symbols, Guitar/Ukulele diagrams, Web Audio playback, PDF, and MusicXML export.
- **Transposing Horn Presets & Clef Toggle**: One-click **`Concert C` / `B♭ (+2)` / `E♭ (-3)` / `F (+7)`** presets plus live **Treble (`𝄞`) / Bass (`𝄢`)** clef switch.
- **Guitar (6-string) & Ukulele (4-string) Chord Diagrams**: Auto-transposing open & barre fingerings inside collapsible Overview/Diagrams panels.
- **Gig Page-Turning & Stage Mode**: Scroll / 1-Page / 2-Page Open-Book Spread, **Smart Musical Pagination & `V.S.` Turn Cues**, per-system time signatures, Stage Mode (`F`) + Screen Wake Lock, BPM Auto-Scroll, touch swipe, and Bluetooth foot-pedal (`←/→`, `PgUp/PgDn`).
- **Sample-Accurate Web Audio Player**: Sticky Play/Pause/Stop bar, **A–B Loop**, **Jazz Swing**, Metronome, and multilingual UI (**`EN / 繁中 / 简中`**).
- **MuseScore 4 & 5 Piano Accompaniment Styles**: Exports `.musicxml` / `.mscz` / `.pdf` / `.png` / `.mid`, with `lead-sheet` or `piano-vocal` (`ballad`, `arpeggio`, `block`, `jazz`, `bossa`).

---

## CLI Reference

| Command | Purpose |
|---|---|
| `any2score mcp` | Start the zero-dependency Stdio JSON-RPC 2.0 MCP server for AI agents |
| `any2score harness list \| config <target>` | Check installed agent harnesses and generate Claude Code / Antigravity / Codex / Pi / MCP configs |
| `any2score generate <inputs...> -o <out.html>` | Autonomous AI-assisted transcription + validation repair loop (`--compact`, `--auto-fix-beats`) |
| `any2score fetch <inputs...> -w <dir>` | Ingest web chords, Jianpu webpages/images/PDFs, Spotify/YouTube, audio, or MusicXML/MIDI |
| `any2score transcribe-audio <file> -o <json>` | Pure-NumPy YIN melody + Chroma chord + BPM/key extraction from local audio |
| `any2score parse-jianpu <file> -o <json>` | Deterministically parse Compact Jianpu DSL (`--auto-fix-beats` optional) |
| `any2score validate <score.json>` | Strictly validate rational bar beat totals, chord syntax, pitches, and ties |
| `any2score build <input> -o <out.html>` | Compile `.json`, `.jianpu.txt`, `.musicxml`, `.mxl`, or `.mid` → Interactive HTML5 + MuseScore |
| `any2score library [-d out]` | Scan generated `.html` scores into a searchable Songbook Hub (`index.html`) |
| `any2score doctor` | Verify Python, MuseScore 4, audio tools, harnesses, and LLM settings |

---

## Development & Contributing

```bash
uv sync --extra dev
uv run pytest -v
uv run ruff check src tests
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines. Licensed under the [MIT License](LICENSE).
