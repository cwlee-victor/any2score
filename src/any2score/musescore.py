"""MuseScore 4 CLI wrapper for converting MusicXML into .mscz, .pdf, .png, and .mid."""

from __future__ import annotations

import json
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from any2score.config import detect_musescore_bin


@dataclass(slots=True)
class ExportResult:
    musicxml_path: Path
    mscz_path: Path | None = None
    pdf_path: Path | None = None
    png_paths: list[Path] = field(default_factory=list)
    midi_path: Path | None = None
    mp3_path: Path | None = None
    stderr: str = ""


class MuseScoreError(RuntimeError):
    """Raised when MuseScore CLI cannot be found or fails to export."""


def get_musescore_version(musescore_bin: str | None = None) -> str | None:
    binary = detect_musescore_bin(musescore_bin)
    if not binary:
        return None
    proc = subprocess.run(
        [binary, "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    output = (proc.stdout or proc.stderr).strip()
    return output or None


def export_with_musescore(
    musicxml_path: Path,
    output_mscz: Path | None = None,
    export_pdf: bool = False,
    export_png: bool = False,
    export_midi: bool = False,
    export_mp3: bool = False,
    png_dpi: int = 180,
    style_path: Path | None = None,
    musescore_bin: str | None = None,
) -> ExportResult:
    """Invoke local MuseScore 4 CLI using a single batch job (-j) to export requested targets."""
    binary = detect_musescore_bin(musescore_bin)
    if not binary:
        raise MuseScoreError(
            "MuseScore CLI executable not found. Install MuseScore 4 or set MUSESCORE_BIN in .env."
        )

    src = musicxml_path.resolve()
    if not src.exists():
        raise FileNotFoundError(f"MusicXML file not found: {src}")

    base = (output_mscz.resolve().with_suffix("") if output_mscz else src.with_suffix(""))
    base.parent.mkdir(parents=True, exist_ok=True)

    outputs: list[Path] = []
    result = ExportResult(musicxml_path=src)

    if output_mscz is not None:
        mscz_target = output_mscz.resolve()
        if mscz_target.suffix.lower() != ".mscz":
            mscz_target = mscz_target.with_suffix(".mscz")
        outputs.append(mscz_target)
        result.mscz_path = mscz_target

    if export_pdf:
        pdf_target = base.with_suffix(".pdf")
        outputs.append(pdf_target)
        result.pdf_path = pdf_target

    png_target: Path | None = None
    if export_png:
        png_target = base.with_suffix(".png")
        outputs.append(png_target)

    if export_midi:
        midi_target = base.with_suffix(".mid")
        outputs.append(midi_target)
        result.midi_path = midi_target

    if export_mp3:
        mp3_target = base.with_suffix(".mp3")
        outputs.append(mp3_target)
        result.mp3_path = mp3_target

    if not outputs:
        return result

    # MuseScore 4 batch job JSON converts one input to multiple outputs in a single Qt launch!
    job_payload = [
        {
            "in": str(src),
            "out": [str(p) for p in outputs],
        }
    ]

    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".json",
        prefix="any2score_msjob_",
        delete=False,
        encoding="utf-8",
    ) as tmp:
        json.dump(job_payload, tmp, ensure_ascii=False, indent=2)
        job_file = Path(tmp.name)

    cmd = [binary, "--job", str(job_file), "--image-resolution", str(png_dpi)]
    if style_path and style_path.exists():
        cmd.extend(["--style", str(style_path.resolve())])

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    finally:
        job_file.unlink(missing_ok=True)

    result.stderr = (proc.stderr or "").strip()

    if proc.returncode != 0:
        raise MuseScoreError(
            f"MuseScore CLI exited with code {proc.returncode}.\n"
            f"Command: {' '.join(cmd)}\n"
            f"Stderr:\n{result.stderr}"
        )

    # MuseScore exports PNG pages as <stem>-1.png, <stem>-2.png, ...
    if png_target is not None:
        stem = png_target.stem
        candidates = sorted(png_target.parent.glob(f"{stem}-*.png"))
        if not candidates and png_target.exists():
            candidates = [png_target]
        result.png_paths = candidates

    # Verify primary requested outputs exist
    if result.mscz_path and not result.mscz_path.exists():
        raise MuseScoreError(f"Expected MuseScore output was not created: {result.mscz_path}")

    return result
