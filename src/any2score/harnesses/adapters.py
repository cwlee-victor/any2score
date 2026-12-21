"""Concrete Agent Harness adapters: Pi Agent (default), Direct LLM API, Claude Code, Codex, Antigravity, Custom."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from any2score.config import Settings
from any2score.harnesses.base import (
    AgentHarness,
    HarnessError,
    HarnessInfo,
    HarnessRequest,
    HarnessResponse,
)
from any2score.llm.client import LLMError, create_llm_client


def _compose_combined_prompt(req: HarnessRequest) -> str:
    """Combine system + user instructions with explicit workspace file hints for CLI harnesses."""
    parts = [req.system_prompt.strip(), "", "---", "", req.user_prompt.strip()]
    if req.image_paths:
        parts.append("\nAttached image files in workspace (read with your vision/file tool):")
        for p in req.image_paths:
            parts.append(f"- {p}")
    if req.expected_output_path is not None:
        parts.append(
            f"\nYou may either write the final output directly to `{req.expected_output_path}` "
            "or return it directly in your final response."
        )
    return "\n".join(parts)


class DirectLLMHarness(AgentHarness):
    """Built-in direct LLM API / self-hosted OpenAI-compatible runner (no external harness binary needed)."""

    name = "direct"
    display_name = "Direct LLM API / Self-Hosted"

    def __init__(
        self,
        settings: Settings,
        provider: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
    ) -> None:
        self._settings = settings
        self._provider = provider
        self._model = model
        self._base_url = base_url

    def _has_credentials(self) -> bool:
        prov = (self._provider or self._settings.provider or "gemini").lower()
        if prov == "gemini":
            return bool(self._settings.gemini_api_key)
        if prov in {"openai", "openai-compatible"}:
            return bool(self._settings.openai_api_key or self._base_url or self._settings.openai_base_url)
        if prov == "anthropic":
            return bool(self._settings.anthropic_api_key)
        return False

    def info(self) -> HarnessInfo:
        prov = (self._provider or self._settings.provider or "gemini").lower()
        ok = self._has_credentials()
        detail = f"provider={prov}" + (f" base_url={self._base_url or self._settings.openai_base_url}" if (self._base_url or self._settings.openai_base_url) else "")
        return HarnessInfo(
            name=self.name,
            display_name=self.display_name,
            available=ok,
            binary_or_mode=detail,
            notes="Uses Gemini / OpenAI / Anthropic / Ollama / vLLM directly via .env",
        )

    def run_turn(self, req: HarnessRequest) -> HarnessResponse:
        try:
            client = create_llm_client(
                settings=self._settings,
                provider=self._provider,
                model=self._model,
                base_url=self._base_url,
            )
            text = client.generate(
                system_prompt=req.system_prompt,
                user_prompt=req.user_prompt,
                image_paths=req.image_paths or None,
                json_mode=req.json_mode,
            )
        except LLMError as exc:
            raise HarnessError(str(exc)) from exc
        return HarnessResponse(harness_name=self.name, raw_text=text)


def _discover_pi_binary(explicit: str | None = None) -> str | None:
    """Locate the Pi Coding Agent CLI (`pi`), including its default `~/.pi/agent/npm` install."""
    if explicit:
        return explicit
    env_bin = os.getenv("ANY2SCORE_PI_BIN")
    if env_bin:
        return env_bin
    in_path = shutil.which("pi")
    if in_path:
        return in_path
    home_pi = Path.home() / ".pi" / "agent" / "npm" / "node_modules" / ".bin" / "pi"
    if home_pi.is_file() and os.access(home_pi, os.X_OK):
        return str(home_pi)
    return None


def _parse_pi_json_output(stdout: str) -> tuple[str, dict[str, int | float | str]]:
    """Extract assistant text and token usage from `pi --mode json` NDJSON stream."""
    texts: list[str] = []
    usage: dict[str, int | float | str] = {}
    parsed_any_event = False
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line.startswith("{"):
            continue
        try:
            evt = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(evt, dict) or "type" not in evt:
            continue
        parsed_any_event = True
        if evt.get("type") == "message_end":
            msg = evt.get("message") or {}
            if msg.get("role") == "assistant":
                chunk_texts = [
                    str(part.get("text", ""))
                    for part in (msg.get("content") or [])
                    if isinstance(part, dict) and part.get("type") == "text"
                ]
                if chunk_texts:
                    texts = chunk_texts
                u = msg.get("usage")
                if isinstance(u, dict):
                    for k in ("input", "output", "cacheRead", "cacheWrite", "reasoning", "totalTokens"):
                        if isinstance(u.get(k), (int, float)):
                            usage[k] = u[k]
                if msg.get("stopReason"):
                    usage["stopReason"] = str(msg["stopReason"])
                if msg.get("model"):
                    usage["model"] = str(msg["model"])
    if parsed_any_event:
        return "\n".join(texts).strip(), usage
    return stdout.strip(), usage


class PiAgentHarness(AgentHarness):
    """Default harness: Pi Coding Agent (`pi -p --no-session`), with seamless Direct LLM fallback."""

    name = "pi"
    display_name = "Pi Agent (Default)"

    def __init__(
        self,
        settings: Settings,
        provider: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        pi_bin: str | None = None,
        allow_direct_fallback: bool = True,
        thinking: str | None = None,
    ) -> None:
        self._settings = settings
        self._provider = provider
        self._model = model
        self._base_url = base_url
        self._pi_bin = _discover_pi_binary(pi_bin)
        self._allow_fallback = allow_direct_fallback
        self._thinking = thinking or os.getenv("ANY2SCORE_PI_THINKING") or "low"
        self._direct = DirectLLMHarness(
            settings=settings,
            provider=provider,
            model=model,
            base_url=base_url,
        )

    def info(self) -> HarnessInfo:
        if self._pi_bin:
            return HarnessInfo(
                name=self.name,
                display_name=self.display_name,
                available=True,
                binary_or_mode=self._pi_bin,
                notes="Pi CLI detected (`pi -p --no-session`); supports BYOK & self-hosted LLMs",
            )
        direct_ok = self._direct.info().available
        return HarnessInfo(
            name=self.name,
            display_name=self.display_name,
            available=direct_ok,
            binary_or_mode="direct-fallback" if direct_ok else "pi not installed",
            notes=(
                "Install `npm i -g @mariozechner/pi-coding-agent` for Pi CLI, "
                "or set GEMINI_API_KEY / OPENAI_API_KEY / OPENAI_BASE_URL for direct API fallback."
            ),
        )

    def run_turn(self, req: HarnessRequest) -> HarnessResponse:
        if not self._pi_bin:
            if self._allow_fallback and self._direct.info().available:
                resp = self._direct.run_turn(req)
                resp.harness_name = "pi(direct-fallback)"
                resp.fallback_used = True
                return resp
            raise HarnessError(
                "Pi Agent (`pi`) binary not found and no direct LLM API key / OPENAI_BASE_URL is configured. "
                "Install Pi (`npm i -g @mariozechner/pi-coding-agent`), set an API key in .env, "
                "or switch harness (`--harness claude-code|codex|antigravity|custom`)."
            )

        cmd = [
            self._pi_bin,
            "--print",
            "--no-session",
            "--mode",
            "json",
            "--no-tools",
            "--no-extensions",
            "--no-skills",
            "--no-context-files",
            "--no-prompt-templates",
            "--system-prompt",
            req.system_prompt.strip(),
        ]
        prov = self._provider or self._settings.provider
        if prov and prov != "openai-compatible":
            # Pi uses "google" for Gemini provider; pass other providers (e.g. opencode-go) verbatim
            pi_prov = "google" if prov == "gemini" else prov
            cmd.extend(["--provider", pi_prov])
        if self._model:
            cmd.extend(["--model", self._model])
        if self._thinking:
            cmd.extend(["--thinking", self._thinking])

        env = os.environ.copy()
        if self._base_url:
            env["OPENAI_BASE_URL"] = self._base_url

        proc = subprocess.run(
            cmd,
            input=req.user_prompt.strip(),
            capture_output=True,
            text=True,
            cwd=str(req.workdir),
            env=env,
            check=False,
            timeout=req.timeout_sec,
        )
        if proc.returncode != 0:
            raise HarnessError(f"Pi Agent exited with code {proc.returncode}:\n{proc.stderr.strip()}")

        raw_text, usage = _parse_pi_json_output(proc.stdout or "")
        wrote_file = bool(req.expected_output_path and req.expected_output_path.exists())
        return HarnessResponse(
            harness_name=self.name,
            raw_text=raw_text,
            output_file_written=wrote_file,
            command=cmd,
            stderr=(proc.stderr or "").strip(),
            usage=usage,
        )


class ClaudeCodeHarness(AgentHarness):
    """Adapter for Anthropic's Claude Code CLI (`claude -p`)."""

    name = "claude-code"
    display_name = "Claude Code"

    def __init__(self, model: str | None = None, claude_bin: str | None = None) -> None:
        self._model = model
        self._bin = claude_bin or os.getenv("ANY2SCORE_CLAUDE_BIN") or shutil.which("claude")

    def info(self) -> HarnessInfo:
        return HarnessInfo(
            name=self.name,
            display_name=self.display_name,
            available=bool(self._bin),
            binary_or_mode=self._bin or "claude not installed",
            notes="Runs headless via `claude -p --output-format text` (also supports `any2score mcp`)",
        )

    def run_turn(self, req: HarnessRequest) -> HarnessResponse:
        if not self._bin:
            raise HarnessError("Claude Code CLI (`claude`) not found in PATH.")

        combined = _compose_combined_prompt(req)
        cmd = [self._bin, "-p", "--output-format", "text"]
        if self._model:
            cmd.extend(["--model", self._model])

        proc = subprocess.run(
            cmd,
            input=combined,
            capture_output=True,
            text=True,
            cwd=str(req.workdir),
            check=False,
            timeout=req.timeout_sec,
        )
        if proc.returncode != 0:
            raise HarnessError(f"Claude Code exited with code {proc.returncode}:\n{proc.stderr.strip()}")

        wrote_file = bool(req.expected_output_path and req.expected_output_path.exists())
        return HarnessResponse(
            harness_name=self.name,
            raw_text=(proc.stdout or "").strip(),
            output_file_written=wrote_file,
            command=cmd,
            stderr=(proc.stderr or "").strip(),
        )


class CodexHarness(AgentHarness):
    """Adapter for OpenAI Codex CLI (`codex exec`)."""

    name = "codex"
    display_name = "OpenAI Codex CLI"

    def __init__(self, model: str | None = None, codex_bin: str | None = None) -> None:
        self._model = model
        self._bin = codex_bin or os.getenv("ANY2SCORE_CODEX_BIN") or shutil.which("codex")

    def info(self) -> HarnessInfo:
        return HarnessInfo(
            name=self.name,
            display_name=self.display_name,
            available=bool(self._bin),
            binary_or_mode=self._bin or "codex not installed",
            notes="Runs headless via `codex exec` (also reads AGENTS.md & supports `any2score mcp`)",
        )

    def run_turn(self, req: HarnessRequest) -> HarnessResponse:
        if not self._bin:
            raise HarnessError("Codex CLI (`codex`) not found in PATH.")

        combined = _compose_combined_prompt(req)
        with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as tf:
            last_msg_path = Path(tf.name)

        cmd = [self._bin, "exec", "--output-last-message", str(last_msg_path)]
        if self._model:
            cmd.extend(["--model", self._model])
        cmd.append("-")

        try:
            proc = subprocess.run(
                cmd,
                input=combined,
                capture_output=True,
                text=True,
                cwd=str(req.workdir),
                check=False,
                timeout=req.timeout_sec,
            )
            if proc.returncode != 0:
                raise HarnessError(f"Codex CLI exited with code {proc.returncode}:\n{proc.stderr.strip()}")
            out_text = last_msg_path.read_text(encoding="utf-8").strip() if last_msg_path.exists() else ""
            if not out_text:
                out_text = (proc.stdout or "").strip()
        finally:
            last_msg_path.unlink(missing_ok=True)

        wrote_file = bool(req.expected_output_path and req.expected_output_path.exists())
        return HarnessResponse(
            harness_name=self.name,
            raw_text=out_text,
            output_file_written=wrote_file,
            command=cmd,
            stderr=(proc.stderr or "").strip(),
        )


class AntigravityHarness(AgentHarness):
    """Adapter for Google Antigravity (`agy` CLI if installed, or native workspace skill handoff)."""

    name = "antigravity"
    display_name = "Google Antigravity"

    def __init__(self, model: str | None = None, agy_bin: str | None = None) -> None:
        self._model = model
        self._bin = agy_bin or os.getenv("ANY2SCORE_AGY_BIN") or shutil.which("agy")

    def info(self) -> HarnessInfo:
        return HarnessInfo(
            name=self.name,
            display_name=self.display_name,
            available=True,
            binary_or_mode=self._bin or "workspace-skill (.agents/skills/any2score)",
            notes=(
                "Uses `agy` CLI headless if present, or native Antigravity workspace skill + `any2score mcp`."
            ),
        )

    def run_turn(self, req: HarnessRequest) -> HarnessResponse:
        if not self._bin:
            prompt_file = req.workdir / "agent_prompt.md"
            prompt_file.write_text(_compose_combined_prompt(req), encoding="utf-8")
            raise HarnessError(
                "Antigravity `agy` CLI binary is not in PATH. "
                f"Prepared workspace bundle & prompt at `{prompt_file}` — open this workspace in "
                "Antigravity App/IDE (which auto-loads `.agents/skills/any2score/SKILL.md`), or install `agy` CLI."
            )

        combined = _compose_combined_prompt(req)
        cmd = [self._bin, "-p", combined]
        if self._model:
            cmd.extend(["--model", self._model])

        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            cwd=str(req.workdir),
            check=False,
            timeout=req.timeout_sec,
        )
        if proc.returncode != 0:
            raise HarnessError(f"Antigravity CLI exited with code {proc.returncode}:\n{proc.stderr.strip()}")

        wrote_file = bool(req.expected_output_path and req.expected_output_path.exists())
        return HarnessResponse(
            harness_name=self.name,
            raw_text=(proc.stdout or "").strip(),
            output_file_written=wrote_file,
            command=cmd,
            stderr=(proc.stderr or "").strip(),
        )


class CustomCommandHarness(AgentHarness):
    """Generic adapter connecting ANY user-supplied CLI harness via a command template."""

    name = "custom"
    display_name = "Custom CLI Harness"

    def __init__(self, command_template: str | None = None) -> None:
        self._template = command_template or os.getenv("ANY2SCORE_HARNESS_CMD")

    def info(self) -> HarnessInfo:
        return HarnessInfo(
            name=self.name,
            display_name=self.display_name,
            available=bool(self._template),
            binary_or_mode=self._template or "unset (pass --harness-cmd or ANY2SCORE_HARNESS_CMD)",
            notes="Supports {prompt_file}, {workdir}, {score_json}, {summary_file} placeholders or stdin",
        )

    def run_turn(self, req: HarnessRequest) -> HarnessResponse:
        if not self._template:
            raise HarnessError(
                "Custom harness requires `--harness-cmd` or `ANY2SCORE_HARNESS_CMD` in .env.\n"
                "Example: --harness-cmd 'my-agent --prompt-file {prompt_file}'"
            )

        prompt_file = req.workdir / "harness_turn_prompt.md"
        combined = _compose_combined_prompt(req)
        prompt_file.write_text(combined, encoding="utf-8")

        formatted = self._template.format(
            prompt_file=str(prompt_file.resolve()),
            workdir=str(req.workdir.resolve()),
            score_json=str((req.expected_output_path or (req.workdir / "score.json")).resolve()),
            summary_file=str((req.workdir / "source_summary.md").resolve()),
        )
        cmd = shlex.split(formatted)
        uses_prompt_file = "{prompt_file}" in self._template

        proc = subprocess.run(
            cmd,
            input=None if uses_prompt_file else combined,
            capture_output=True,
            text=True,
            cwd=str(req.workdir),
            check=False,
            timeout=req.timeout_sec,
        )
        if proc.returncode != 0:
            raise HarnessError(f"Custom harness exited with code {proc.returncode}:\n{proc.stderr.strip()}")

        wrote_file = bool(req.expected_output_path and req.expected_output_path.exists())
        return HarnessResponse(
            harness_name=self.name,
            raw_text=(proc.stdout or "").strip(),
            output_file_written=wrote_file,
            command=cmd,
            stderr=(proc.stderr or "").strip(),
        )


def create_harness(
    name: str | None,
    settings: Settings,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    harness_cmd: str | None = None,
) -> AgentHarness:
    """Factory creating the requested AgentHarness (defaults to `pi`)."""
    chosen = (name or os.getenv("ANY2SCORE_HARNESS") or "pi").strip().lower()
    aliases = {
        "pi": "pi",
        "pi-agent": "pi",
        "direct": "direct",
        "api": "direct",
        "llm": "direct",
        "claude": "claude-code",
        "claude-code": "claude-code",
        "codex": "codex",
        "agy": "antigravity",
        "antigravity": "antigravity",
        "custom": "custom",
    }
    canonical = aliases.get(chosen)
    if canonical == "pi":
        return PiAgentHarness(settings=settings, provider=provider, model=model, base_url=base_url)
    if canonical == "direct":
        return DirectLLMHarness(settings=settings, provider=provider, model=model, base_url=base_url)
    if canonical == "claude-code":
        return ClaudeCodeHarness(model=model)
    if canonical == "codex":
        return CodexHarness(model=model)
    if canonical == "antigravity":
        return AntigravityHarness(model=model)
    if canonical == "custom":
        return CustomCommandHarness(command_template=harness_cmd)

    raise HarnessError(
        f"Unknown harness '{chosen}'. Supported harnesses: pi (default), direct, claude-code, codex, antigravity, custom."
    )


def list_all_harnesses(settings: Settings) -> list[HarnessInfo]:
    """Return status info for every supported harness."""
    return [
        PiAgentHarness(settings=settings).info(),
        DirectLLMHarness(settings=settings).info(),
        ClaudeCodeHarness().info(),
        CodexHarness().info(),
        AntigravityHarness().info(),
        CustomCommandHarness().info(),
    ]
