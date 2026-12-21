"""Tests for autonomous LLM validation/repair loop and CLI commands."""

import json
from pathlib import Path

from typer.testing import CliRunner

from any2score.agent import generate_score_with_agent
from any2score.cli import app
from any2score.llm.client import LLMClient
from any2score.sources.models import SourceBundle, SourceItem


class _MockSelfRepairLLM(LLMClient):
    provider_name = "mock"
    model_name = "mock-v1"

    def __init__(self) -> None:
        self.calls = 0

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path] | None = None,
        json_mode: bool = True,
    ) -> str:
        self.calls += 1
        if self.calls == 1:
            # Deliberately return a measure with only 3 beats in 4/4
            return json.dumps(
                {
                    "title": "Repair Test",
                    "key": "C",
                    "time_signature": "4/4",
                    "tempo": 80,
                    "measures": [
                        {
                            "chords": [{"beat": 1, "symbol": "C"}],
                            "notes": [
                                {"pitch": "C4", "duration": 1, "lyric": "一"},
                                {"pitch": "E4", "duration": 2, "lyric": "二"},
                            ],
                        }
                    ],
                }
            )
        # Verify repair prompt contains exact duration mismatch feedback
        assert "duration mismatch" in user_prompt.lower()
        return json.dumps(
            {
                "title": "Repair Test",
                "key": "C",
                "time_signature": "4/4",
                "tempo": 80,
                "measures": [
                    {
                        "chords": [{"beat": 1, "symbol": "C"}],
                        "notes": [
                            {"pitch": "C4", "duration": 1, "lyric": "一"},
                            {"pitch": "E4", "duration": 3, "lyric": "二"},
                        ],
                    }
                ],
            }
        )


def test_agent_validation_repair_loop() -> None:
    bundle = SourceBundle(
        items=[SourceItem(kind="text_chord", origin="test", raw_text="[C]一二")]
    )
    mock_llm = _MockSelfRepairLLM()
    score, validation, repairs = generate_score_with_agent(bundle, mock_llm, max_retries=2)
    assert validation.is_valid
    assert repairs == 1
    assert mock_llm.calls == 2
    assert score.title == "Repair Test"


def test_cli_doctor_fetch_validate_and_parse(tmp_path: Path) -> None:
    runner = CliRunner()

    res_doc = runner.invoke(app, ["doctor"])
    assert res_doc.exit_code == 0
    assert "Harness: antigravity" in res_doc.stdout
    assert "MCP Server" in res_doc.stdout

    work = tmp_path / "work"
    res_fetch = runner.invoke(
        app,
        ["fetch", "examples/sample_chordpro.txt", "examples/jasmine_flower.jianpu.txt", "-w", str(work)],
    )
    assert res_fetch.exit_code == 0
    assert (work / "bundle.json").exists()
    assert (work / "source_summary.md").exists()
    assert (work / "agent_prompt.md").exists()
    assert (work / "draft_score.json").exists()

    res_val = runner.invoke(app, ["validate", "examples/sample_leadsheet.json"])
    assert res_val.exit_code == 0
    assert "VALID" in res_val.stdout
