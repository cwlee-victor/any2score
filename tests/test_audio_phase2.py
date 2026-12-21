"""Tests for Phase 2 Audio-to-Melody YIN extraction, key/BPM estimation, quantization, and multi-source fusion."""

import math
import wave
from pathlib import Path

import numpy as np

from any2score.sources.audio import transcribe_audio_to_score
from any2score.sources.ingest import ingest_sources
from any2score.validator import validate_score


def _synth_melody_wav(path: Path, notes: list[tuple[int, float]], bpm: int = 120, sr: int = 22050) -> None:
    """Synthesize a realistic monophonic melody WAV with harmonic overtones & note envelopes."""
    sec_per_beat = 60.0 / bpm
    chunks: list[np.ndarray] = []
    for midi, beats in notes:
        dur_sec = beats * sec_per_beat
        n_samples = round(dur_sec * sr)
        t = np.arange(n_samples, dtype=np.float64) / sr
        freq = 440.0 * (2.0 ** ((midi - 69) / 12.0))
        # Fundamental + gentle 2nd/3rd harmonics
        sig = (
            0.70 * np.sin(2.0 * math.pi * freq * t)
            + 0.20 * np.sin(2.0 * math.pi * 2 * freq * t)
            + 0.10 * np.sin(2.0 * math.pi * 3 * freq * t)
        )
        # Clean attack/release gap so repeated notes articulate clearly
        env = np.ones(n_samples, dtype=np.float64)
        atk = min(int(0.015 * sr), n_samples // 4)
        rel = min(int(0.045 * sr), n_samples // 3)
        gap = min(int(0.035 * sr), n_samples // 4)
        if atk > 0:
            env[:atk] = np.linspace(0.0, 1.0, atk)
        if rel > 0 and gap < n_samples:
            end_rel = n_samples - gap
            start_rel = max(atk, end_rel - rel)
            env[start_rel:end_rel] = np.linspace(1.0, 0.0, end_rel - start_rel)
            env[end_rel:] = 0.0
        chunks.append((sig * env).astype(np.float32))

    audio = np.concatenate(chunks)
    pcm = np.clip(audio * 28000.0, -32767, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def test_transcribe_synthesized_twinkle_wav(tmp_path: Path) -> None:
    # Twinkle Twinkle Little Star opening (2 full bars of 4/4 at 120 BPM in C major):
    # C4 C4 G4 G4 | A4 A4 G4(2)
    melody = [(60, 1.0), (60, 1.0), (67, 1.0), (67, 1.0), (69, 1.0), (69, 1.0), (67, 2.0)]
    wav_path = tmp_path / "twinkle.wav"
    _synth_melody_wav(wav_path, melody, bpm=120)

    score, stats = transcribe_audio_to_score(wav_path, title="Twinkle Audio", bpm_override=120)
    val = validate_score(score)
    assert val.is_valid, val.format_report()
    assert stats["key"] == "C"
    assert stats["bpm"] == 120

    # Extract articulated pitched notes in order
    pitches = [
        n.pitch
        for m in score.measures
        for n in m.notes
        if not n.is_rest and n.tie not in {"stop", "continue"}
    ]
    assert pitches[:7] == ["C4", "C4", "G4", "G4", "A4", "A4", "G4"]


def test_multi_source_audio_plus_chord_chart_ingest(tmp_path: Path) -> None:
    wav_path = tmp_path / "hook.wav"
    _synth_melody_wav(wav_path, [(60, 1.0), (64, 1.0), (67, 1.0), (72, 1.0)], bpm=100)

    work = tmp_path / "work"
    bundle = ingest_sources(
        inputs=[str(wav_path), "examples/sample_chordpro.txt"],
        workdir=work,
        bpm_override=100,
    )
    assert len(bundle.items) == 2
    assert bundle.items[0].kind == "audio"
    assert bundle.items[0].parsed_score is not None
    assert bundle.items[1].kind == "text_chord"
    assert (work / "draft_score.json").exists()
    summary = (work / "source_summary.md").read_text(encoding="utf-8")
    assert "Audio Transcription Summary" in summary
    assert "[C]" in summary
