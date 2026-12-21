# Contributing to any2score

Thank you for your interest in contributing to **any2score**!

## Development Setup

```bash
uv sync --extra dev
uv run any2score doctor
uv run pytest -v
uv run ruff check src tests
```

## Architecture Overview

- `src/any2score/schema.py` — Pydantic `ScoreSpec` LeadSheet IR
- `src/any2score/theory.py` — Exact rational (`Fraction`) beat math, pitch/key/meter/chord parser
- `src/any2score/validator.py` — Strict rhythm, pitch, chord, and tie validation
- `src/any2score/compiler.py` — Deterministic LeadSheet IR → MusicXML 4.0 compiler
- `src/any2score/piano_arranger.py` — Voice-led piano accompaniment generator
- `src/any2score/html_renderer.py` — Self-contained interactive HTML5 sheet music viewer
- `src/any2score/musescore.py` — MuseScore 4 CLI batch exporter
- `src/any2score/sources/` — Web chord chart, Jianpu (text/image/PDF), and audio extractors
- `src/any2score/llm/` & `src/any2score/agent.py` — Multi-provider LLM agent with repair loop
- `src/any2score/harnesses/` — Agent harness adapters (Pi Agent, Claude Code, Codex, Antigravity, MCP)

## Pull Request Guidelines

1. Never commit generated scores (`out/`), temporary fetched media (`work/`), or `.env` secrets.
2. Add or update unit tests under `tests/` for new parsers, theory rules, renderers, or harnesses.
3. Ensure `uv run pytest` and `uv run ruff check src tests` pass cleanly.
