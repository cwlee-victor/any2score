"""Base interfaces and request/response models for Agent Harness adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path


class HarnessError(RuntimeError):
    """Raised when an agent harness cannot be invoked or returns a fatal error."""


@dataclass(slots=True)
class HarnessRequest:
    system_prompt: str
    user_prompt: str
    workdir: Path
    image_paths: list[Path] = field(default_factory=list)
    json_mode: bool = True
    expected_output_path: Path | None = None
    timeout_sec: int = 300


@dataclass(slots=True)
class HarnessResponse:
    harness_name: str
    raw_text: str
    output_file_written: bool = False
    command: list[str] | None = None
    stderr: str = ""
    fallback_used: bool = False
    usage: dict[str, int | float | str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class HarnessInfo:
    name: str
    display_name: str
    available: bool
    binary_or_mode: str
    notes: str


class AgentHarness(ABC):
    """Unified adapter contract connecting any2score to any external or built-in agent harness."""

    name: str
    display_name: str

    @abstractmethod
    def info(self) -> HarnessInfo:
        """Report availability and binary/endpoint status for `any2score harness list`."""

    @abstractmethod
    def run_turn(self, req: HarnessRequest) -> HarnessResponse:
        """Execute one transcription or repair turn via this harness."""
