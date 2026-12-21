"""Normalized source models shared between Antigravity workflows and the built-in LLM agent."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from any2score.schema import ScoreSpec

SourceKind = Literal[
    "web_chord",
    "text_chord",
    "text_jianpu",
    "image_jianpu",
    "pdf_jianpu",
    "audio",
    "musicxml",
    "midi",
]


class ChordLyricLine(BaseModel):
    """One normalized line of a chord chart with inline [Chord] annotations."""

    section: str | None = None
    inline_text: str
    chords: list[str] = Field(default_factory=list)
    lyrics: str = ""


class SourceItem(BaseModel):
    """A single ingested source (URL, text chord sheet, Jianpu text, Jianpu image, or PDF)."""

    kind: SourceKind
    origin: str
    title: str | None = None
    artist: str | None = None
    key: str | None = None
    capo: int | None = None
    tempo: int | None = None
    time_signature: str | None = None
    raw_text: str = ""
    chord_lines: list[ChordLyricLine] = Field(default_factory=list)
    image_paths: list[str] = Field(default_factory=list)
    parsed_score: ScoreSpec | None = None
    warnings: list[str] = Field(default_factory=list)


class SourceBundle(BaseModel):
    """A collection of one or more sources for a single song (enables multi-source fusion)."""

    query_hint: str | None = None
    items: list[SourceItem] = Field(default_factory=list)

    @property
    def all_image_paths(self) -> list[str]:
        paths: list[str] = []
        for item in self.items:
            paths.extend(item.image_paths)
        return paths

    @property
    def inferred_title(self) -> str | None:
        for item in self.items:
            if item.title:
                return item.title
        return self.query_hint

    @property
    def inferred_artist(self) -> str | None:
        for item in self.items:
            if item.artist:
                return item.artist
        return None

    @property
    def inferred_key(self) -> str | None:
        for item in self.items:
            if item.key:
                return item.key
        return None

    @property
    def inferred_capo(self) -> int | None:
        for item in self.items:
            if item.capo is not None:
                return item.capo
        return None

    @property
    def inferred_tempo(self) -> int | None:
        for item in self.items:
            if item.tempo is not None:
                return item.tempo
        return None

    def to_markdown_summary(self) -> str:
        """Render a concise Markdown briefing for Antigravity or an LLM agent."""
        parts: list[str] = ["# any2score Source Bundle\n"]
        if self.inferred_title:
            parts.append(f"- **Title (detected)**: {self.inferred_title}")
        if self.inferred_artist:
            parts.append(f"- **Artist (detected)**: {self.inferred_artist}")
        if self.inferred_key:
            parts.append(f"- **Key (detected)**: {self.inferred_key}")
        if self.inferred_capo is not None:
            parts.append(f"- **Capo (detected)**: {self.inferred_capo}")
        if self.inferred_tempo is not None:
            parts.append(f"- **Tempo (detected)**: {self.inferred_tempo} BPM")
        parts.append("")

        for i, item in enumerate(self.items, start=1):
            parts.append(f"## Source {i}: `{item.kind}` ({item.origin})\n")
            for w in item.warnings:
                parts.append(f"> Warning: {w}")
            if item.image_paths:
                parts.append("### Prepared Images (inspect with multimodal vision / read_file):")
                for img in item.image_paths:
                    parts.append(f"- `{img}`")
                parts.append("")
            if item.chord_lines:
                parts.append("### Normalized Chord + Lyric Lines:")
                parts.append("```text")
                cur_sec: str | None = None
                for cl in item.chord_lines:
                    if cl.section and cl.section != cur_sec:
                        cur_sec = cl.section
                        parts.append(f"\n[{cur_sec}]")
                    parts.append(cl.inline_text)
                parts.append("```\n")
            elif item.raw_text:
                parts.append("### Extracted Source Text:")
                parts.append("```text")
                parts.append(item.raw_text[:12000])
                parts.append("```\n")
            if item.parsed_score is not None:
                parts.append(
                    f"*(Deterministic parser already generated a valid LeadSheet IR with "
                    f"{len(item.parsed_score.measures)} measures.)*\n"
                )
        return "\n".join(parts)
