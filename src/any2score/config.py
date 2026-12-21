"""Configuration and environment discovery for any2score."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

DEFAULT_MACOS_MUSESCORE_PATHS = [
    "/Applications/MuseScore 4.app/Contents/MacOS/mscore",
    "/Applications/MuseScore 4.app/Contents/MacOS/mscore4",
    "/Applications/MuseScore 3.app/Contents/MacOS/mscore",
]

DEFAULT_LINUX_WINDOWS_NAMES = [
    "mscore4",
    "mscore",
    "musescore4",
    "musescore",
    "MuseScore4.exe",
    "MuseScore3.exe",
]


@dataclass(slots=True)
class Settings:
    provider: str = "gemini"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-pro"
    openai_api_key: str | None = None
    openai_base_url: str | None = None
    openai_model: str = "gpt-4o"
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-3-7-sonnet-latest"
    musescore_bin: str | None = None


def detect_musescore_bin(configured: str | None = None) -> str | None:
    """Locate the local MuseScore executable if installed."""
    candidates: list[str] = []
    if configured:
        candidates.append(configured)
    env_bin = os.getenv("MUSESCORE_BIN")
    if env_bin:
        candidates.append(env_bin)

    for candidate in candidates:
        p = Path(candidate).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
        found = shutil.which(candidate)
        if found:
            return found

    for mac_path in DEFAULT_MACOS_MUSESCORE_PATHS:
        p = Path(mac_path)
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)

    for name in DEFAULT_LINUX_WINDOWS_NAMES:
        found = shutil.which(name)
        if found:
            return found

    return None


def load_settings(env_file: Path | None = None) -> Settings:
    """Load settings from .env and environment variables."""
    if env_file and env_file.exists():
        load_dotenv(env_file)
    else:
        load_dotenv()

    return Settings(
        provider=os.getenv("ANY2SCORE_PROVIDER", "gemini").strip().lower(),
        gemini_api_key=os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or None,
        gemini_model=os.getenv("ANY2SCORE_GEMINI_MODEL", "gemini-2.5-pro").strip(),
        openai_api_key=os.getenv("OPENAI_API_KEY") or None,
        openai_base_url=os.getenv("OPENAI_BASE_URL") or None,
        openai_model=os.getenv("ANY2SCORE_OPENAI_MODEL", "gpt-4o").strip(),
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY") or None,
        anthropic_model=os.getenv("ANY2SCORE_ANTHROPIC_MODEL", "claude-3-7-sonnet-latest").strip(),
        musescore_bin=detect_musescore_bin(),
    )
