"""Pydantic schema for the LeadSheet Intermediate Representation (IR)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ChordEvent(BaseModel):
    """A chord symbol positioned at a 1-based beat within a measure."""

    beat: float | str = Field(
        default=1.0,
        description="1-based beat position inside the measure (e.g., 1, 2.5, 3, '2+1/3').",
    )
    symbol: str = Field(
        description="Chord symbol (e.g., 'C', 'Am7', 'G/B', 'F#m7b5', 'Cadd9', 'N.C.')."
    )


class NoteEvent(BaseModel):
    """A melody note, rest, or rhythmic slash event with optional lyrics and articulation."""

    pitch: str | None = Field(
        default=None,
        description=(
            "Scientific pitch ('C4', 'F#5', 'Bb4'), 'rest' (or null) for a rest, "
            "or 'slash' for chord-rhythm slash notation when melody is absent."
        ),
    )
    duration: float | str = Field(
        description=(
            "Duration in quarter-note beats: 4 (whole), 2 (half), 1.5 (dotted quarter), "
            "1 (quarter), 0.5 (eighth), 0.25 (sixteenth), or fraction string like '1/3' / '2/3'."
        )
    )
    lyric: str | None = Field(
        default=None,
        description=(
            "Verse 1 lyric text for this note (one CJK character or English syllable). "
            "Use trailing '-' for begin/middle English syllables (e.g., 'hel-', 'lo')."
        ),
    )
    lyrics: list[str] | None = Field(
        default=None,
        description="Optional multi-verse lyrics aligned to this note (overrides lyric if both set).",
    )
    syllabic: Literal["single", "begin", "middle", "end"] | None = Field(
        default=None,
        description="Optional explicit MusicXML syllabic type; auto-inferred from hyphens if omitted.",
    )
    tie: Literal["start", "stop", "continue"] | None = Field(
        default=None,
        description="Tie state across adjacent notes of the same pitch.",
    )
    slur: Literal["start", "stop"] | None = Field(
        default=None,
        description="Optional phrasing/melisma slur start or stop.",
    )
    dynamic: str | None = Field(
        default=None,
        description="Optional dynamic marking at this note (e.g., 'p', 'mp', 'mf', 'f').",
    )

    @property
    def is_rest(self) -> bool:
        return self.pitch is None or self.pitch.strip().lower() in {"", "rest", "r", "0"}

    @property
    def is_slash(self) -> bool:
        return self.pitch is not None and self.pitch.strip().lower() == "slash"


class MeasureSpec(BaseModel):
    """One bar/measure of the score."""

    number: int | None = Field(
        default=None,
        description="Optional measure number (0 for pickup, 1..N otherwise). Auto-assigned if omitted.",
    )
    section: str | None = Field(
        default=None,
        description="Optional rehearsal mark / section label (e.g., 'Intro', 'Verse 1', 'Chorus').",
    )
    pickup: bool = Field(
        default=False,
        description="Set true for an incomplete upbeat (anacrusis) pickup measure.",
    )
    key: str | None = Field(
        default=None,
        description="Optional key change starting in this measure (e.g., 'D', 'Eb').",
    )
    time_signature: str | None = Field(
        default=None,
        description="Optional time signature change starting in this measure (e.g., '3/4').",
    )
    tempo: int | None = Field(
        default=None,
        ge=20,
        le=300,
        description="Optional tempo change (BPM) starting in this measure.",
    )
    repeat_start: bool = False
    repeat_end: bool = False
    ending: int | None = Field(
        default=None,
        ge=1,
        le=4,
        description="Optional volta ending bracket number (1, 2, ...).",
    )
    ending_span: int | None = Field(
        default=None,
        ge=1,
        le=16,
        description="Optional number of measures spanned by this volta ending bracket.",
    )
    segno: bool = Field(default=False, description="Place a Segno sign at the start of this measure.")
    ds_text: str | None = Field(
        default=None,
        description="Optional jump instruction at end of measure (e.g., 'D.S. al 3.', 'D.C. al Fine').",
    )
    cue: str | None = Field(
        default=None,
        description="Optional performance cue below the measure (e.g., '(Band / Guitar Interlude)').",
    )
    rit: bool = Field(default=False, description="Optional ritardando marking.")
    lyric_tags: list[str] | None = Field(
        default=None,
        description="Optional verse prefix tags printed at system start (e.g., ['1.', '2.']).",
    )
    system_break: bool = Field(
        default=False,
        description="Hint to start a new visual system at this measure.",
    )
    barline: Literal["normal", "double", "final"] = "normal"
    auto_fix_note: str | None = Field(
        default=None,
        description="Optional diagnostic note recorded when --auto-fix-beats padded or trimmed this measure.",
    )
    chords: list[ChordEvent] = Field(default_factory=list)
    notes: list[NoteEvent] = Field(default_factory=list)


class ScoreSpec(BaseModel):
    """Top-level LeadSheet IR representing a complete song for MuseScore compilation."""

    title: str = Field(description="Song title.")
    subtitle: str | None = Field(default=None, description="Optional subtitle or original artist.")
    composer: str | None = Field(default=None, description="Composer / artist name.")
    lyricist: str | None = Field(default=None, description="Lyricist name.")
    arranger: str | None = Field(default="any2score", description="Arranger credit.")
    key: str = Field(default="C", description="Initial key signature (e.g., 'C', 'G', 'Bb', 'Am').")
    time_signature: str = Field(
        default="4/4",
        description="Initial time signature (e.g., '4/4', '3/4', '6/8').",
    )
    tempo: int = Field(default=80, ge=20, le=300, description="Initial tempo in quarter-note BPM.")
    capo: int | None = Field(
        default=None,
        ge=0,
        le=12,
        description="Optional guitar capo fret (displayed as performance note).",
    )
    melody_mode: Literal["melody", "slash_chords"] = Field(
        default="melody",
        description="'melody' for full vocal melody notes; 'slash_chords' when only chords/lyrics exist.",
    )
    notes_about_transcription: str | None = Field(
        default=None,
        description="Optional transcription notes or assumptions (not printed on score).",
    )
    form_summary: str | None = Field(
        default=None,
        description="Optional roadmap summary shown above the interactive HTML score.",
    )
    footer_note: str | None = Field(
        default=None,
        description="Optional footer note printed below the score.",
    )
    source_urls: list[str] = Field(default_factory=list)
    measures: list[MeasureSpec] = Field(min_length=1)
