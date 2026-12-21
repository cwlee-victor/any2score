"""Tests for Multi-Harness adapters (Pi default, Direct fallback, Custom CLI, Compact Jianpu) and Stdio MCP server."""

import json
import sys
from pathlib import Path

from typer.testing import CliRunner

from any2score.cli import app
from any2score.config import Settings
from any2score.harnesses.adapters import (
    AntigravityHarness,
    ClaudeCodeHarness,
    CodexHarness,
    CustomCommandHarness,
    DirectLLMHarness,
    PiAgentHarness,
    create_harness,
    list_all_harnesses,
)
from any2score.harnesses.base import AgentHarness, HarnessInfo, HarnessRequest, HarnessResponse
from any2score.harnesses.mcp_server import handle_mcp_request
from any2score.harnesses.runner import generate_score_via_harness
from any2score.sources.models import SourceBundle, SourceItem


class _MockCompactJianpuHarness(AgentHarness):
    name = "mock-compact"
    display_name = "Mock Compact"

    def __init__(self) -> None:
        self.calls = 0

    def info(self) -> HarnessInfo:
        return HarnessInfo(self.name, self.display_name, True, "mock", "")

    def run_turn(self, req: HarnessRequest) -> HarnessResponse:
        self.calls += 1
        if self.calls == 1:
            # Bar 2 intentionally short by 1 beat (non-pickup) to trigger validation repair
            return HarnessResponse(
                harness_name=self.name,
                raw_text=(
                    "Title: Compact Test\n1=C 4/4 BPM=90\n"
                    "[C] 1 2 3 5 | [G] 1 2 3 ||\n"
                    "L: 一 二 三 四 五 六 七"
                ),
            )
        assert "duration mismatch" in req.user_prompt.lower()
        return HarnessResponse(
            harness_name=self.name,
            raw_text=(
                "Title: Compact Test\n1=C 4/4 BPM=90\n"
                "[C] 1 2 3 5 | [G] 1 2 3 5 ||\n"
                "L: 一 二 三 四 五 六 七 八"
            ),
        )


def test_harness_factory_defaults_to_pi_and_supports_all_aliases() -> None:
    settings = Settings(provider="gemini", gemini_api_key="test-key")
    assert isinstance(create_harness(None, settings), PiAgentHarness)
    assert isinstance(create_harness("pi", settings), PiAgentHarness)
    assert isinstance(create_harness("direct", settings), DirectLLMHarness)
    assert isinstance(create_harness("claude", settings), ClaudeCodeHarness)
    assert isinstance(create_harness("codex", settings), CodexHarness)
    assert isinstance(create_harness("agy", settings), AntigravityHarness)
    assert isinstance(create_harness("custom", settings, harness_cmd="echo ok"), CustomCommandHarness)

    all_info = list_all_harnesses(settings)
    names = {i.name for i in all_info}
    assert {"pi", "direct", "claude-code", "codex", "antigravity", "custom"} <= names


def test_custom_harness_executes_and_writes_score_json(tmp_path: Path) -> None:
    helper = tmp_path / "fake_harness.py"
    helper.write_text(
        """
import json, sys
from pathlib import Path
out_file = Path(sys.argv[1])
out_file.write_text(json.dumps({
  "title": "Custom Harness Song",
  "key": "C",
  "time_signature": "4/4",
  "tempo": 92,
  "measures": [{
    "chords": [{"beat": 1, "symbol": "C"}],
    "notes": [
      {"pitch": "C4", "duration": 2, "lyric": "測"},
      {"pitch": "G4", "duration": 2, "lyric": "試"}
    ]
  }]
}), encoding="utf-8")
print("wrote score.json")
""",
        encoding="utf-8",
    )

    harness = CustomCommandHarness(f"{sys.executable} {helper} {{score_json}}")
    bundle = SourceBundle(items=[SourceItem(kind="text_chord", origin="test", raw_text="[C]測試")])
    score, val, repairs, hname, fallback = generate_score_via_harness(
        bundle=bundle,
        harness=harness,
        workdir=tmp_path,
    )
    assert val.is_valid
    assert repairs == 0
    assert hname == "custom"
    assert fallback is False
    assert score.title == "Custom Harness Song"


def test_compact_jianpu_harness_repair_loop(tmp_path: Path) -> None:
    bundle = SourceBundle(items=[SourceItem(kind="text_chord", origin="test", raw_text="[C]一二三四")])
    harness = _MockCompactJianpuHarness()
    score, val, repairs, _, _ = generate_score_via_harness(
        bundle=bundle,
        harness=harness,
        workdir=tmp_path,
        compact_jianpu=True,
        max_retries=2,
    )
    assert val.is_valid
    assert repairs == 1
    assert harness.calls == 2
    assert len(score.measures) == 2
    assert score.measures[1].notes[-1].pitch == "G4"


def test_pi_harness_falls_back_to_direct_when_binary_missing(monkeypatch, tmp_path: Path) -> None:
    import any2score.harnesses.adapters as adapters_mod

    monkeypatch.setattr(adapters_mod, "_discover_pi_binary", lambda explicit=None: None)
    monkeypatch.delenv("ANY2SCORE_PI_BIN", raising=False)

    class _FakeDirectClient:
        def generate(self, system_prompt, user_prompt, image_paths=None, json_mode=True) -> str:
            return json.dumps(
                {
                    "title": "Fallback Song",
                    "key": "C",
                    "time_signature": "4/4",
                    "tempo": 84,
                    "measures": [
                        {
                            "chords": [{"beat": 1, "symbol": "C"}],
                            "notes": [{"pitch": "C4", "duration": 4, "lyric": "穩"}],
                        }
                    ],
                }
            )

    monkeypatch.setattr(adapters_mod, "create_llm_client", lambda **kwargs: _FakeDirectClient())

    settings = Settings(provider="openai", openai_base_url="http://localhost:11434/v1")
    harness = PiAgentHarness(settings=settings)
    info = harness.info()
    assert info.available is True
    assert info.binary_or_mode == "direct-fallback"

    bundle = SourceBundle(items=[SourceItem(kind="text_chord", origin="test", raw_text="[C]穩")])
    score, val, repairs, hname, fallback = generate_score_via_harness(
        bundle=bundle,
        harness=harness,
        workdir=tmp_path,
    )
    assert val.is_valid
    assert repairs == 0
    assert fallback is True
    assert hname == "pi(direct-fallback)"
    assert score.title == "Fallback Song"


def test_mcp_stdio_protocol_roundtrip(tmp_path: Path) -> None:
    # 1. initialize
    init_res = handle_mcp_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_res is not None
    assert init_res["result"]["serverInfo"]["name"] == "any2score"

    # 2. tools/list
    list_res = handle_mcp_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert list_res is not None
    tool_names = {t["name"] for t in list_res["result"]["tools"]}
    assert {"any2score_fetch", "any2score_parse_jianpu", "any2score_transcribe_audio", "any2score_validate", "any2score_build", "any2score_library"} <= tool_names

    # 3. tools/call -> parse_jianpu + validate
    score_out = tmp_path / "mcp_score.json"
    parse_res = handle_mcp_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "any2score_parse_jianpu",
                "arguments": {
                    "jianpu_text": "Title: MCP Demo\n1=C 4/4 BPM=88\n[C] 1 2 3 5 ||\nL: 你 好 世 界",
                    "output_json": str(score_out),
                },
            },
        }
    )
    assert parse_res is not None
    assert parse_res["result"]["isError"] is False
    parsed_payload = json.loads(parse_res["result"]["content"][0]["text"])
    assert parsed_payload["valid"] is True

    val_res = handle_mcp_request(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "any2score_validate", "arguments": {"score_json_path": str(score_out)}},
        }
    )
    assert val_res is not None
    val_payload = json.loads(val_res["result"]["content"][0]["text"])
    assert val_payload["valid"] is True


def test_cli_harness_list_and_config_commands() -> None:
    runner = CliRunner(env={"COLUMNS": "180"})
    res_list = runner.invoke(app, ["harness", "list"])
    assert res_list.exit_code == 0
    assert "Pi Agent" in res_list.stdout
    assert "claude-code" in res_list.stdout
    assert "Claude Code" in res_list.stdout
    assert "codex" in res_list.stdout
    assert "antigravity" in res_list.stdout
    assert "MCP" in res_list.stdout

    for target in ("claude-code", "codex", "antigravity", "pi", "mcp"):
        res_cfg = runner.invoke(app, ["harness", "config", target])
        assert res_cfg.exit_code == 0


def test_pi_json_ndjson_parser_and_empty_attempt_bundle_preservation(tmp_path: Path) -> None:
    from any2score.harnesses.adapters import _parse_pi_json_output

    ndjson = "\n".join(
        [
            '{"type":"turn_start"}',
            json.dumps(
                {
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "thinking", "thinking": "brief"},
                            {"type": "text", "text": "Title: T\n1=C 4/4\n[C] 1 2 3 5 ||"},
                        ],
                        "model": "deepseek-v4.1-flash",
                        "stopReason": "stop",
                        "usage": {"input": 100, "output": 45, "reasoning": 20, "totalTokens": 145},
                    },
                }
            ),
        ]
    )
    txt, usage = _parse_pi_json_output(ndjson)
    assert "[C] 1 2 3 5 ||" in txt
    assert usage["input"] == 100
    assert usage["reasoning"] == 20
    assert usage["stopReason"] == "stop"

    class _EmptyThenValidHarness(AgentHarness):
        name = "mock-empty"
        display_name = "Mock Empty"

        def __init__(self) -> None:
            self.calls = 0

        def info(self) -> HarnessInfo:
            return HarnessInfo(self.name, self.display_name, True, "mock", "")

        def run_turn(self, req: HarnessRequest) -> HarnessResponse:
            self.calls += 1
            if self.calls == 1:
                return HarnessResponse(harness_name=self.name, raw_text="")
            # Original source lyrics MUST still be present in retry prompt!
            assert "獨特歌詞標記" in req.user_prompt
            return HarnessResponse(
                harness_name=self.name,
                raw_text="Title: Recovered\n1=C 4/4 BPM=84\n[C] 1 2 3 5 ||\nL: 獨 特 歌 詞",
            )

    bundle = SourceBundle(items=[SourceItem(kind="text_chord", origin="test", raw_text="[C]獨特歌詞標記")])
    h = _EmptyThenValidHarness()
    score, val, repairs, _, _ = generate_score_via_harness(
        bundle=bundle,
        harness=h,
        workdir=tmp_path,
        compact_jianpu=True,
        max_retries=2,
    )
    assert val.is_valid
    assert repairs == 1
    assert score.title == "Recovered"
