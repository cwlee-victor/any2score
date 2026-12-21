"""Music theory primitives: pitches, keys, meters, rational durations, and chord symbols."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from fractions import Fraction

STEP_TO_SEMITONE = {
    "C": 0,
    "D": 2,
    "E": 4,
    "F": 5,
    "G": 7,
    "A": 9,
    "B": 11,
}

SHARP_PC_NAMES = [
    ("C", 0),
    ("C", 1),
    ("D", 0),
    ("D", 1),
    ("E", 0),
    ("F", 0),
    ("F", 1),
    ("G", 0),
    ("G", 1),
    ("A", 0),
    ("A", 1),
    ("B", 0),
]

FLAT_PC_NAMES = [
    ("C", 0),
    ("D", -1),
    ("D", 0),
    ("E", -1),
    ("E", 0),
    ("F", 0),
    ("G", -1),
    ("G", 0),
    ("A", -1),
    ("A", 0),
    ("B", -1),
    ("B", 0),
]

MAJOR_KEY_FIFTHS: dict[str, int] = {
    "Cb": -7,
    "Gb": -6,
    "Db": -5,
    "Ab": -4,
    "Eb": -3,
    "Bb": -2,
    "F": -1,
    "C": 0,
    "G": 1,
    "D": 2,
    "A": 3,
    "E": 4,
    "B": 5,
    "F#": 6,
    "C#": 7,
}

MINOR_KEY_FIFTHS: dict[str, int] = {
    "Ab": -7,
    "Eb": -6,
    "Bb": -5,
    "F": -4,
    "C": -3,
    "G": -2,
    "D": -1,
    "A": 0,
    "E": 1,
    "B": 2,
    "F#": 3,
    "C#": 4,
    "G#": 5,
    "D#": 6,
    "A#": 7,
}

# Relative major tonic for minor keys (used by Jianpu 1=Do mapping)
MINOR_TO_RELATIVE_MAJOR: dict[str, str] = {
    "Ab": "Cb",
    "Eb": "Gb",
    "Bb": "Db",
    "F": "Ab",
    "C": "Eb",
    "G": "Bb",
    "D": "F",
    "A": "C",
    "E": "G",
    "B": "D",
    "F#": "A",
    "C#": "E",
    "G#": "B",
    "D#": "F#",
    "A#": "C#",
}

MAJOR_SCALE_INTERVALS = [0, 2, 4, 5, 7, 9, 11]
DIATONIC_STEPS = ["C", "D", "E", "F", "G", "A", "B"]

# Allowed clean denominators for beat fractions (supports up to 32nd notes and 16th triplets)
SNAP_DENOMINATORS = (1, 2, 3, 4, 6, 8, 12, 16, 24)


@dataclass(frozen=True, slots=True)
class Pitch:
    step: str
    alter: int
    octave: int

    @property
    def midi(self) -> int:
        return (self.octave + 1) * 12 + STEP_TO_SEMITONE[self.step] + self.alter

    @property
    def pitch_class(self) -> int:
        return (STEP_TO_SEMITONE[self.step] + self.alter) % 12

    def to_str(self) -> str:
        acc = "#" * self.alter if self.alter > 0 else "b" * (-self.alter)
        return f"{self.step}{acc}{self.octave}"


@dataclass(frozen=True, slots=True)
class KeyInfo:
    tonic: str
    mode: str  # "major" or "minor"
    fifths: int
    prefer_flats: bool

    @property
    def relative_major_tonic(self) -> str:
        if self.mode == "major":
            return self.tonic
        return MINOR_TO_RELATIVE_MAJOR.get(self.tonic, "C")

    @property
    def canonical(self) -> str:
        return f"{self.tonic}m" if self.mode == "minor" else self.tonic


@dataclass(frozen=True, slots=True)
class TimeSignatureInfo:
    beats: int
    beat_type: int

    @property
    def quarter_capacity(self) -> Fraction:
        """Measure duration measured in quarter-note beats."""
        return Fraction(self.beats * 4, self.beat_type)

    @property
    def canonical(self) -> str:
        return f"{self.beats}/{self.beat_type}"


@dataclass(frozen=True, slots=True)
class ChordDegree:
    value: int
    alter: int
    degree_type: str  # "add", "alter", "subtract"


@dataclass(frozen=True, slots=True)
class ParsedChord:
    raw: str
    canonical: str
    is_no_chord: bool = False
    root_step: str = "C"
    root_alter: int = 0
    musicxml_kind: str = "major"
    kind_text: str = ""
    degrees: tuple[ChordDegree, ...] = field(default_factory=tuple)
    bass_step: str | None = None
    bass_alter: int = 0
    intervals: tuple[int, ...] = (0, 4, 7)

    @property
    def root_pc(self) -> int:
        return (STEP_TO_SEMITONE[self.root_step] + self.root_alter) % 12

    @property
    def bass_pc(self) -> int:
        if self.bass_step is None:
            return self.root_pc
        return (STEP_TO_SEMITONE[self.bass_step] + self.bass_alter) % 12


def normalize_accidentals(text: str) -> str:
    return (
        text.replace("♯", "#")
        .replace("♭", "b")
        .replace("𝄪", "##")
        .replace("𝄫", "bb")
        .replace("–", "-")
        .replace("—", "-")
    )


def _format_step_alter(step: str, alter: int) -> str:
    if alter > 0:
        return f"{step}{'#' * alter}"
    if alter < 0:
        return f"{step}{'b' * (-alter)}"
    return step


def parse_pitch(text: str) -> Pitch:
    """Parse scientific pitch notation like 'C4', 'F#5', 'Bb3', 'Eb4'."""
    cleaned = normalize_accidentals(text.strip())
    m = re.fullmatch(r"([A-Ga-g])(#{1,2}|b{1,2})?(-?\d)", cleaned)
    if not m:
        raise ValueError(f"Invalid pitch '{text}'. Expected scientific pitch like 'C4', 'F#5', 'Bb3'.")
    step = m.group(1).upper()
    acc = m.group(2) or ""
    octave = int(m.group(3))
    alter = acc.count("#") - acc.count("b")
    if octave < 0 or octave > 8:
        raise ValueError(f"Pitch octave out of musical range [0, 8]: '{text}'.")
    return Pitch(step=step, alter=alter, octave=octave)


def midi_to_pitch(midi: int, prefer_flats: bool = False) -> Pitch:
    pc = midi % 12
    octave = (midi // 12) - 1
    table = FLAT_PC_NAMES if prefer_flats else SHARP_PC_NAMES
    step, alter = table[pc]
    return Pitch(step=step, alter=alter, octave=octave)


def transpose_pitch(pitch: Pitch, semitones: int, prefer_flats: bool = False) -> Pitch:
    return midi_to_pitch(pitch.midi + semitones, prefer_flats=prefer_flats)


def parse_key(text: str) -> KeyInfo:
    """Parse key signatures like 'C', 'G', 'Am', 'F#m', 'Bb', 'Eb major', 'D minor'."""
    cleaned = normalize_accidentals(text.strip())
    # Handle Jianpu prefix like "1=C" or "1 = Eb"
    cleaned = re.sub(r"^1\s*=\s*", "", cleaned)
    m = re.fullmatch(
        r"([A-Ga-g])(#|b)?\s*(maj|major|min|minor|m)?",
        cleaned,
        flags=re.IGNORECASE,
    )
    if not m:
        raise ValueError(f"Invalid key signature '{text}'. Examples: 'C', 'G', 'Bb', 'Am', 'F#m'.")
    step = m.group(1).upper()
    acc = m.group(2) or ""
    mode_token = (m.group(3) or "").lower()
    mode = "minor" if mode_token in {"m", "min", "minor"} else "major"
    tonic = f"{step}{acc}"

    # Enharmonic fallback for rare keys (e.g., D# major -> Eb major, Gb minor -> F# minor)
    enharmonic_major = {"D#": "Eb", "G#": "Ab", "A#": "Bb", "E#": "F", "B#": "C", "Fb": "E"}
    enharmonic_minor = {"Db": "C#", "Gb": "F#", "Cb": "B", "E#": "F", "B#": "C", "Fb": "E"}
    if mode == "major":
        tonic = enharmonic_major.get(tonic, tonic)
        if tonic not in MAJOR_KEY_FIFTHS:
            raise ValueError(f"Unsupported major key '{text}'.")
        fifths = MAJOR_KEY_FIFTHS[tonic]
    else:
        tonic = enharmonic_minor.get(tonic, tonic)
        if tonic not in MINOR_KEY_FIFTHS:
            raise ValueError(f"Unsupported minor key '{text}'.")
        fifths = MINOR_KEY_FIFTHS[tonic]

    prefer_flats = fifths < 0 or "b" in tonic
    return KeyInfo(tonic=tonic, mode=mode, fifths=fifths, prefer_flats=prefer_flats)


def major_scale_pitches(tonic: str) -> list[tuple[str, int]]:
    """Return the 7 spelled (step, alter) pairs of a major scale starting on tonic."""
    key = parse_key(tonic)
    tonic_step = key.tonic[0]
    tonic_alter = 1 if "#" in key.tonic else (-1 if "b" in key.tonic else 0)
    tonic_pc = (STEP_TO_SEMITONE[tonic_step] + tonic_alter) % 12
    start_idx = DIATONIC_STEPS.index(tonic_step)

    result: list[tuple[str, int]] = []
    for deg_idx, interval in enumerate(MAJOR_SCALE_INTERVALS):
        step = DIATONIC_STEPS[(start_idx + deg_idx) % 7]
        target_pc = (tonic_pc + interval) % 12
        natural_pc = STEP_TO_SEMITONE[step]
        diff = (target_pc - natural_pc) % 12
        if diff > 6:
            diff -= 12
        result.append((step, diff))
    return result


def jianpu_degree_to_pitch(
    degree: int,
    key: KeyInfo,
    octave_shift: int = 0,
    accidental: int = 0,
    base_octave: int | None = None,
) -> Pitch:
    """Convert a Jianpu scale degree (1..7) into a spelled scientific Pitch."""
    if degree < 1 or degree > 7:
        raise ValueError(f"Jianpu degree must be 1..7, got {degree}.")
    rel_major = key.relative_major_tonic
    scale = major_scale_pitches(rel_major)
    tonic_step, tonic_alter = scale[0]
    tonic_pc = (STEP_TO_SEMITONE[tonic_step] + tonic_alter) % 12

    if base_octave is None:
        # Vocal treble staff default: C..G -> octave 4 (C4..G4), Ab..B -> octave 3 (Ab3..B3)
        base_octave = 4 if tonic_pc <= 7 else 3

    step, scale_alter = scale[degree - 1]
    alter = scale_alter + accidental
    # Compute MIDI directly from tonic MIDI + scale interval + accidental + octave_shift
    tonic_midi = (base_octave + 1) * 12 + tonic_pc
    target_midi = tonic_midi + MAJOR_SCALE_INTERVALS[degree - 1] + accidental + octave_shift * 12

    # Compute exact octave matching (step, alter) -> target_midi
    natural_step_pc = STEP_TO_SEMITONE[step]
    octave = (target_midi - natural_step_pc - alter) // 12 - 1
    return Pitch(step=step, alter=alter, octave=octave)


def parse_time_signature(text: str) -> TimeSignatureInfo:
    """Parse time signatures like '4/4', '3/4', '6/8', '2/4', 'C', 'C|'."""
    cleaned = text.strip()
    if cleaned.upper() == "C":
        return TimeSignatureInfo(4, 4)
    if cleaned in {"C|", "cut"}:
        return TimeSignatureInfo(2, 2)
    m = re.fullmatch(r"(\d+)\s*/\s*(\d+)", cleaned)
    if not m:
        raise ValueError(f"Invalid time signature '{text}'. Expected format like '4/4', '3/4', '6/8'.")
    beats = int(m.group(1))
    beat_type = int(m.group(2))
    if beats < 1 or beats > 24:
        raise ValueError(f"Time signature numerator out of range: '{text}'.")
    if beat_type not in {1, 2, 4, 8, 16, 32}:
        raise ValueError(f"Time signature denominator must be a power of 2 (1..32): '{text}'.")
    return TimeSignatureInfo(beats=beats, beat_type=beat_type)


def _snap_float_to_fraction(val: float) -> Fraction:
    """Snap a float beat value to a clean musical fraction if very close (e.g. 0.333 -> 1/3)."""
    best: Fraction | None = None
    best_err = float("inf")
    for denom in SNAP_DENOMINATORS:
        num = round(val * denom)
        err = abs(val - num / denom)
        if err < best_err:
            best_err = err
            best = Fraction(num, denom)
    if best is not None and best_err <= 2e-3:
        return best
    return Fraction(val).limit_denominator(48)


def parse_fraction_value(value: float | str | Fraction) -> Fraction:
    """Parse an int, float, rational string ('1/3', '1+1/3', '2.5'), or Fraction."""
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value, 1)
    if isinstance(value, float):
        return _snap_float_to_fraction(value)
    if isinstance(value, str):
        s = value.strip()
        if not s:
            raise ValueError("Empty duration/beat string.")
        if "+" in s:
            parts = s.split("+")
            total = Fraction(0, 1)
            for p in parts:
                total += parse_fraction_value(p)
            return total
        if "/" in s:
            num_s, den_s = s.split("/", 1)
            return Fraction(int(num_s.strip()), int(den_s.strip()))
        try:
            return _snap_float_to_fraction(float(s))
        except ValueError as exc:
            raise ValueError(f"Invalid numeric/fraction value '{value}'.") from exc
    raise ValueError(f"Unsupported duration/beat type: {type(value).__name__}")


def parse_duration(value: float | str | Fraction) -> Fraction:
    """Parse a positive note/rest duration measured in quarter-note beats."""
    frac = parse_fraction_value(value)
    if frac <= 0:
        raise ValueError(f"Duration must be positive, got '{value}'.")
    return frac


def parse_beat_offset(beat: float | str | Fraction) -> Fraction:
    """Convert a 1-based beat position in a measure to a 0-based quarter-note offset."""
    frac = parse_fraction_value(beat)
    offset = frac - Fraction(1, 1)
    if offset < 0:
        raise ValueError(f"Beat position must be >= 1, got '{beat}'.")
    return offset


# Mapping of normalized chord quality strings -> (musicxml_kind, display_text, degrees, intervals)
_CHORD_QUALITY_TABLE: dict[str, tuple[str, str, tuple[ChordDegree, ...], tuple[int, ...]]] = {
    "": ("major", "", (), (0, 4, 7)),
    "maj": ("major", "", (), (0, 4, 7)),
    "M": ("major", "", (), (0, 4, 7)),
    "5": ("power", "5", (), (0, 7)),
    "m": ("minor", "m", (), (0, 3, 7)),
    "min": ("minor", "m", (), (0, 3, 7)),
    "-": ("minor", "m", (), (0, 3, 7)),
    "dim": ("diminished", "dim", (), (0, 3, 6)),
    "°": ("diminished", "dim", (), (0, 3, 6)),
    "o": ("diminished", "dim", (), (0, 3, 6)),
    "aug": ("augmented", "aug", (), (0, 4, 8)),
    "+": ("augmented", "aug", (), (0, 4, 8)),
    "sus": ("suspended-fourth", "sus4", (), (0, 5, 7)),
    "sus4": ("suspended-fourth", "sus4", (), (0, 5, 7)),
    "sus2": ("suspended-second", "sus2", (), (0, 2, 7)),
    "6": ("major-sixth", "6", (), (0, 4, 7, 9)),
    "maj6": ("major-sixth", "6", (), (0, 4, 7, 9)),
    "m6": ("minor-sixth", "m6", (), (0, 3, 7, 9)),
    "min6": ("minor-sixth", "m6", (), (0, 3, 7, 9)),
    "6/9": ("major-sixth", "6/9", (ChordDegree(9, 0, "add"),), (0, 4, 7, 9, 14)),
    "69": ("major-sixth", "6/9", (ChordDegree(9, 0, "add"),), (0, 4, 7, 9, 14)),
    "7": ("dominant", "7", (), (0, 4, 7, 10)),
    "dom7": ("dominant", "7", (), (0, 4, 7, 10)),
    "maj7": ("major-seventh", "maj7", (), (0, 4, 7, 11)),
    "M7": ("major-seventh", "maj7", (), (0, 4, 7, 11)),
    "△7": ("major-seventh", "maj7", (), (0, 4, 7, 11)),
    "△": ("major-seventh", "maj7", (), (0, 4, 7, 11)),
    "Δ7": ("major-seventh", "maj7", (), (0, 4, 7, 11)),
    "Δ": ("major-seventh", "maj7", (), (0, 4, 7, 11)),
    "m7": ("minor-seventh", "m7", (), (0, 3, 7, 10)),
    "min7": ("minor-seventh", "m7", (), (0, 3, 7, 10)),
    "-7": ("minor-seventh", "m7", (), (0, 3, 7, 10)),
    "dim7": ("diminished-seventh", "dim7", (), (0, 3, 6, 9)),
    "°7": ("diminished-seventh", "dim7", (), (0, 3, 6, 9)),
    "o7": ("diminished-seventh", "dim7", (), (0, 3, 6, 9)),
    "m7b5": ("half-diminished", "m7b5", (), (0, 3, 6, 10)),
    "min7b5": ("half-diminished", "m7b5", (), (0, 3, 6, 10)),
    "-7b5": ("half-diminished", "m7b5", (), (0, 3, 6, 10)),
    "ø": ("half-diminished", "m7b5", (), (0, 3, 6, 10)),
    "ø7": ("half-diminished", "m7b5", (), (0, 3, 6, 10)),
    "mmaj7": ("major-minor", "m(maj7)", (), (0, 3, 7, 11)),
    "mM7": ("major-minor", "m(maj7)", (), (0, 3, 7, 11)),
    "m(maj7)": ("major-minor", "m(maj7)", (), (0, 3, 7, 11)),
    "aug7": ("augmented-seventh", "aug7", (), (0, 4, 8, 10)),
    "+7": ("augmented-seventh", "aug7", (), (0, 4, 8, 10)),
    "7#5": ("augmented-seventh", "7#5", (), (0, 4, 8, 10)),
    "7b5": ("dominant", "7b5", (ChordDegree(5, -1, "alter"),), (0, 4, 6, 10)),
    "7sus4": ("dominant", "7sus4", (ChordDegree(4, 0, "add"), ChordDegree(3, 0, "subtract")), (0, 5, 7, 10)),
    "7sus": ("dominant", "7sus4", (ChordDegree(4, 0, "add"), ChordDegree(3, 0, "subtract")), (0, 5, 7, 10)),
    "7sus2": ("dominant", "7sus2", (ChordDegree(2, 0, "add"), ChordDegree(3, 0, "subtract")), (0, 2, 7, 10)),
    "9sus4": ("dominant-ninth", "9sus4", (ChordDegree(4, 0, "add"), ChordDegree(3, 0, "subtract")), (0, 5, 7, 10, 14)),
    "9": ("dominant-ninth", "9", (), (0, 4, 7, 10, 14)),
    "maj9": ("major-ninth", "maj9", (), (0, 4, 7, 11, 14)),
    "M9": ("major-ninth", "maj9", (), (0, 4, 7, 11, 14)),
    "m9": ("minor-ninth", "m9", (), (0, 3, 7, 10, 14)),
    "min9": ("minor-ninth", "m9", (), (0, 3, 7, 10, 14)),
    "11": ("dominant-11th", "11", (), (0, 4, 7, 10, 14, 17)),
    "m11": ("minor-11th", "m11", (), (0, 3, 7, 10, 14, 17)),
    "maj11": ("major-11th", "maj11", (), (0, 4, 7, 11, 14, 17)),
    "13": ("dominant-13th", "13", (), (0, 4, 7, 10, 14, 21)),
    "m13": ("minor-13th", "m13", (), (0, 3, 7, 10, 14, 21)),
    "maj13": ("major-13th", "maj13", (), (0, 4, 7, 11, 14, 21)),
    "add9": ("major", "add9", (ChordDegree(9, 0, "add"),), (0, 4, 7, 14)),
    "add2": ("major", "add9", (ChordDegree(9, 0, "add"),), (0, 2, 4, 7)),
    "2": ("major", "add9", (ChordDegree(9, 0, "add"),), (0, 2, 4, 7)),
    "(add9)": ("major", "add9", (ChordDegree(9, 0, "add"),), (0, 4, 7, 14)),
    "madd9": ("minor", "m(add9)", (ChordDegree(9, 0, "add"),), (0, 3, 7, 14)),
    "m(add9)": ("minor", "m(add9)", (ChordDegree(9, 0, "add"),), (0, 3, 7, 14)),
    "add4": ("major", "add4", (ChordDegree(4, 0, "add"),), (0, 4, 5, 7)),
    "add11": ("major", "add11", (ChordDegree(11, 0, "add"),), (0, 4, 7, 17)),
    "7b9": ("dominant", "7b9", (ChordDegree(9, -1, "add"),), (0, 4, 7, 10, 13)),
    "7#9": ("dominant", "7#9", (ChordDegree(9, 1, "add"),), (0, 4, 7, 10, 15)),
    "7#11": ("dominant", "7#11", (ChordDegree(11, 1, "add"),), (0, 4, 7, 10, 18)),
    "7b13": ("dominant", "7b13", (ChordDegree(13, -1, "add"),), (0, 4, 7, 10, 20)),
    "7alt": (
        "dominant",
        "7alt",
        (ChordDegree(9, -1, "add"), ChordDegree(5, 1, "alter")),
        (0, 4, 8, 10, 13),
    ),
    "maj7#11": ("major-seventh", "maj7#11", (ChordDegree(11, 1, "add"),), (0, 4, 7, 11, 18)),
    "maj7#5": ("major-seventh", "maj7#5", (ChordDegree(5, 1, "alter"),), (0, 4, 8, 11)),
}

_ALTERATION_RE = re.compile(r"(add|no|omit)?(#|b)?(2|4|5|6|9|11|13)")


def _parse_extended_quality(
    quality: str,
) -> tuple[str, str, tuple[ChordDegree, ...], tuple[int, ...]] | None:
    """Fallback parser for composite chord qualities like 'm7(9,11)', 'maj7(b5)', '9#11'."""
    if quality in _CHORD_QUALITY_TABLE:
        return _CHORD_QUALITY_TABLE[quality]

    # Try stripping outer parentheses around alterations: e.g., "m7(b5)" -> "m7b5"
    compact = quality.replace("(", "").replace(")", "").replace(",", "").replace(" ", "")
    if compact in _CHORD_QUALITY_TABLE:
        return _CHORD_QUALITY_TABLE[compact]

    # Try splitting base quality prefix + trailing alterations
    prefixes = [
        "maj13", "maj11", "maj9", "maj7", "M7", "m13", "m11", "m9", "m7",
        "dim7", "dim", "aug7", "aug", "sus4", "sus2", "13", "11", "9", "7", "6", "m", "",
    ]
    for prefix in prefixes:
        if compact.startswith(prefix):
            rest = compact[len(prefix) :]
            if not rest:
                continue
            matches = list(_ALTERATION_RE.finditer(rest))
            if matches and "".join(m.group(0) for m in matches) == rest:
                base_kind, base_text, base_degrees, base_intervals = _CHORD_QUALITY_TABLE[prefix]
                degrees = list(base_degrees)
                intervals = list(base_intervals)
                deg_semitone = {2: 2, 4: 5, 5: 7, 6: 9, 9: 14, 11: 17, 13: 21}
                for m in matches:
                    mod, acc, deg_s = m.group(1), m.group(2), m.group(3)
                    deg_num = int(deg_s)
                    alt = 1 if acc == "#" else (-1 if acc == "b" else 0)
                    if mod in {"no", "omit"}:
                        degrees.append(ChordDegree(deg_num, 0, "subtract"))
                    elif deg_num == 5 and alt != 0 and mod != "add":
                        degrees.append(ChordDegree(5, alt, "alter"))
                        if 7 in intervals:
                            intervals.remove(7)
                        intervals.append(7 + alt)
                    else:
                        degrees.append(ChordDegree(deg_num, alt, "add"))
                        intervals.append(deg_semitone[deg_num] + alt)
                display = f"{base_text}{rest}"
                return (base_kind, display, tuple(degrees), tuple(sorted(set(intervals))))
    return None


def parse_chord(symbol: str) -> ParsedChord:
    """Parse a pop/jazz/C-pop chord symbol into structured MusicXML & voicing info."""
    raw = symbol.strip()
    if not raw:
        raise ValueError("Empty chord symbol.")

    cleaned = normalize_accidentals(raw)
    if cleaned.upper() in {"N.C.", "N.C", "NC", "NO CHORD"}:
        return ParsedChord(
            raw=raw,
            canonical="N.C.",
            is_no_chord=True,
            musicxml_kind="none",
            kind_text="N.C.",
            intervals=(),
        )

    # Split optional slash bass note (careful not to split "6/9")
    bass_step: str | None = None
    bass_alter = 0
    chord_main = cleaned
    if "/" in cleaned:
        left, right = cleaned.rsplit("/", 1)
        bm = re.fullmatch(r"([A-Ga-g])(#|b)?", right.strip())
        if bm:
            chord_main = left.strip()
            bass_step = bm.group(1).upper()
            bass_alter = 1 if bm.group(2) == "#" else (-1 if bm.group(2) == "b" else 0)

    rm = re.match(r"^([A-Ga-g])(#|b)?(.*)$", chord_main)
    if not rm:
        raise ValueError(f"Invalid chord symbol '{raw}'.")

    root_step = rm.group(1).upper()
    root_acc = rm.group(2) or ""
    root_alter = 1 if root_acc == "#" else (-1 if root_acc == "b" else 0)
    quality_raw = rm.group(3).strip()

    parsed_q = _parse_extended_quality(quality_raw)
    if parsed_q is None:
        raise ValueError(
            f"Unsupported chord quality '{quality_raw}' in chord '{raw}'. "
            "Use standard symbols like C, Am, G7, Fmaj7, Dm7, C/G, Cadd9, Bm7b5, G7sus4."
        )

    musicxml_kind, kind_text, degrees, intervals = parsed_q
    root_disp = _format_step_alter(root_step, root_alter)
    canonical = f"{root_disp}{kind_text}"
    if bass_step is not None:
        canonical = f"{canonical}/{_format_step_alter(bass_step, bass_alter)}"

    return ParsedChord(
        raw=raw,
        canonical=canonical,
        is_no_chord=False,
        root_step=root_step,
        root_alter=root_alter,
        musicxml_kind=musicxml_kind,
        kind_text=kind_text,
        degrees=degrees,
        bass_step=bass_step,
        bass_alter=bass_alter,
        intervals=intervals,
    )


def transpose_chord(symbol: str, semitones: int, prefer_flats: bool = False) -> str:
    """Transpose a chord symbol by a number of semitones."""
    chord = parse_chord(symbol)
    if chord.is_no_chord or semitones % 12 == 0:
        return chord.canonical
    table = FLAT_PC_NAMES if prefer_flats else SHARP_PC_NAMES
    new_root_step, new_root_alter = table[(chord.root_pc + semitones) % 12]
    out = f"{_format_step_alter(new_root_step, new_root_alter)}{chord.kind_text}"
    if chord.bass_step is not None:
        new_bass_step, new_bass_alter = table[(chord.bass_pc + semitones) % 12]
        out = f"{out}/{_format_step_alter(new_bass_step, new_bass_alter)}"
    return out
