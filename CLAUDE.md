# any2score — Claude Code Instructions

Follow the project architecture and workflow in `AGENTS.md` and `.agents/skills/any2score/SKILL.md`.

## Quick Workflow (Zero Extra API Key when driven by Claude Code)
1. `uv run any2score fetch <inputs...> -w work/<slug>`
2. Inspect `work/<slug>/source_summary.md` and any `work/<slug>/images/*.png`
3. Author `work/<slug>/score.json` (or write Compact Jianpu DSL and run `uv run any2score parse-jianpu`)
4. Loop `uv run any2score validate work/<slug>/score.json` until `VALID`
5. Run `uv run any2score build work/<slug>/score.json -o out/<slug>.html --pdf --png`
6. Optionally run `uv run any2score library` to update `out/index.html`

## MCP Integration
You can also connect Claude Code to `any2score`'s built-in stdio MCP server:
```bash
uv run any2score harness config claude-code --write
```
