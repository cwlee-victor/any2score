"""Audio-to-Melody transcription pipeline (WAV/MP3/M4A/YouTube -> YIN pitch tracking -> quantized LeadSheet IR)."""

from __future__ import annotations

import math
import shutil
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Literal

import numpy as np

from any2score.schema import ChordEvent, MeasureSpec, NoteEvent, ScoreSpec
from any2score.sources.models import SourceItem
from any2score.theory import (
    KeyInfo,
    midi_to_pitch,
    parse_key,
    parse_time_signature,
)

AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".aac", ".aif", ".aiff", ".webm"}

# Krumhansl-Schmuckler major & minor pitch-class profiles for key estimation
_KS_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_KS_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
_MAJOR_BY_PC = ["C", "Db", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
_MINOR_BY_PC = ["Cm", "C#m", "Dm", "Ebm", "Em", "Fm", "F#m", "Gm", "G#m", "Am", "Bbm", "Bm"]
_SHARP_ROOTS = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
_FLAT_ROOTS = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]

# Weighted chord templates: (suffix, intervals_and_weights, complexity_penalty)
_CHORD_TEMPLATES: list[tuple[str, dict[int, float], float]] = [
    ("", {0: 1.0, 4: 0.88, 7: 0.90}, 0.00),
    ("m", {0: 1.0, 3: 0.88, 7: 0.90}, 0.00),
    ("7", {0: 1.0, 4: 0.82, 7: 0.82, 10: 0.72}, 0.05),
    ("m7", {0: 1.0, 3: 0.82, 7: 0.82, 10: 0.72}, 0.05),
    ("maj7", {0: 1.0, 4: 0.82, 7: 0.82, 11: 0.72}, 0.05),
    ("dim", {0: 1.0, 3: 0.85, 6: 0.85}, 0.06),
]


def _extract_segment_chroma(segment: np.ndarray, sr: int) -> np.ndarray:
    """Compute a 12-bin pitch-class chroma vector (C..B) for an audio slice via Hann-windowed FFT."""
    if len(segment) < 512:
        return np.zeros(12, dtype=np.float64)
    n_fft = 4096
    hop = 2048
    win = np.hanning(n_fft)
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    # Keep musical harmonic band ~65 Hz (C2) .. 2100 Hz (C7)
    valid = (freqs >= 65.0) & (freqs <= 2100.0)
    v_freqs = freqs[valid]
    if len(v_freqs) == 0:
        return np.zeros(12, dtype=np.float64)

    midi_f = 69.0 + 12.0 * np.log2(v_freqs / 440.0)
    pc_bins = np.round(midi_f).astype(int) % 12
    # Slightly emphasize bass/mid harmonic fundamentals (C2..B4, MIDI 36..71)
    oct_weights = np.where((midi_f >= 36.0) & (midi_f <= 71.0), 1.25, 0.85)

    chroma = np.zeros(12, dtype=np.float64)
    if len(segment) < n_fft:
        padded = np.zeros(n_fft, dtype=np.float64)
        padded[: len(segment)] = segment
        mag = np.abs(np.fft.rfft(padded * win))[valid]
        np.add.at(chroma, pc_bins, (mag**1.5) * oct_weights)
    else:
        for start in range(0, len(segment) - n_fft + 1, hop):
            frame = segment[start : start + n_fft] * win
            mag = np.abs(np.fft.rfft(frame))[valid]
            np.add.at(chroma, pc_bins, (mag**1.5) * oct_weights)

    norm = float(np.linalg.norm(chroma))
    return chroma / norm if norm > 1e-9 else np.zeros(12, dtype=np.float64)


def _diatonic_pcs_for_key(key_info: KeyInfo) -> set[int]:
    """Return the 7 diatonic pitch classes for major or natural minor key."""
    tonic_map = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
    base = tonic_map[key_info.tonic[0]]
    alter = 1 if "#" in key_info.tonic else (-1 if "b" in key_info.tonic else 0)
    tonic_pc = (base + alter) % 12
    scale = (0, 2, 4, 5, 7, 9, 11) if key_info.mode == "major" else (0, 2, 3, 5, 7, 8, 10)
    return {(tonic_pc + iv) % 12 for iv in scale}


def estimate_chords_chroma(
    samples: np.ndarray,
    sr: int,
    bpm: int,
    num_measures: int,
    key_str: str,
    time_signature: str = "4/4",
) -> list[list[ChordEvent]]:
    """Estimate per-measure (and strong half-measure) chords using pure-numpy Chroma template matching."""
    if num_measures <= 0 or len(samples) < 512:
        return [[] for _ in range(max(0, num_measures))]

    ts = parse_time_signature(time_signature)
    key_info = parse_key(key_str)
    roots = _FLAT_ROOTS if key_info.prefer_flats else _SHARP_ROOTS
    diatonic = _diatonic_pcs_for_key(key_info)

    # Precompute L2-normalized template vectors + diatonic bonus
    candidates: list[tuple[str, np.ndarray, float]] = []
    for root_pc in range(12):
        for suffix, weights, penalty in _CHORD_TEMPLATES:
            vec = np.zeros(12, dtype=np.float64)
            pcs_used = []
            for iv, w in weights.items():
                pc = (root_pc + iv) % 12
                vec[pc] = w
                pcs_used.append(pc)
            vec /= float(np.linalg.norm(vec))
            # Mild diatonic prior keeps detections musically coherent in key
            diat_ratio = sum(1 for pc in pcs_used if pc in diatonic) / len(pcs_used)
            prior = 0.045 * diat_ratio - penalty
            candidates.append((f"{roots[root_pc]}{suffix}", vec, prior))

    bar_sec = float(ts.quarter_capacity) * (60.0 / max(40, bpm))
    can_split_half = ts.quarter_capacity >= Fraction(4, 1) and ts.beats % 2 == 0
    half_beat = int(ts.quarter_capacity / 2) + 1

    def score_slice(seg: np.ndarray, prev_sym: str | None) -> tuple[str | None, float]:
        rms = float(np.sqrt(np.mean(seg**2))) if len(seg) else 0.0
        if rms < 0.012:
            return None, 0.0
        chroma = _extract_segment_chroma(seg, sr)
        if float(np.sum(chroma)) <= 0.0:
            return None, 0.0
        best_sym: str | None = None
        best_score = -1.0
        for sym, tmpl, prior in candidates:
            sc = float(np.dot(chroma, tmpl)) + prior
            if prev_sym and sym == prev_sym:
                sc += 0.025  # Continuity smoothing
            if sc > best_score:
                best_score = sc
                best_sym = sym
        if best_score < 0.52:
            return None, best_score
        return best_sym, best_score

    result: list[list[ChordEvent]] = []
    prev_chord: str | None = None
    for bar_idx in range(num_measures):
        s0 = int(bar_idx * bar_sec * sr)
        s1 = min(len(samples), int((bar_idx + 1) * bar_sec * sr))
        if s1 - s0 < 512:
            result.append([])
            continue

        bar_seg = samples[s0:s1]
        if can_split_half and (s1 - s0) >= 2048:
            mid = (s0 + s1) // 2
            sym1, _sc1 = score_slice(samples[s0:mid], prev_chord)
            sym2, sc2 = score_slice(samples[mid:s1], sym1 or prev_chord)
            bar_chords: list[ChordEvent] = []
            if sym1:
                bar_chords.append(ChordEvent(beat=1, symbol=sym1))
                prev_chord = sym1
            if sym2 and sym2 != sym1 and sc2 >= 0.66:
                bar_chords.append(ChordEvent(beat=half_beat, symbol=sym2))
                prev_chord = sym2
            if not bar_chords:
                sym_full, _ = score_slice(bar_seg, prev_chord)
                if sym_full:
                    bar_chords.append(ChordEvent(beat=1, symbol=sym_full))
                    prev_chord = sym_full
            result.append(bar_chords)
        else:
            sym_full, _ = score_slice(bar_seg, prev_chord)
            if sym_full:
                result.append([ChordEvent(beat=1, symbol=sym_full)])
                prev_chord = sym_full
            else:
                result.append([])

    return result


@dataclass(frozen=True, slots=True)
class DetectedNote:
    start_sec: float
    end_sec: float
    midi: int


def detect_audio_tools() -> dict[str, str | None]:
    """Detect optional external audio tools installed on the local machine."""
    return {
        "ffmpeg": shutil.which("ffmpeg"),
        "afconvert": shutil.which("afconvert"),
        "yt-dlp": shutil.which("yt-dlp"),
        "demucs": shutil.which("demucs"),
    }


def download_youtube_audio(url: str, dest_dir: Path) -> Path:
    """Download best audio from a YouTube URL using yt-dlp (if installed)."""
    ytdlp = shutil.which("yt-dlp")
    if not ytdlp:
        raise RuntimeError(
            "yt-dlp is not installed. Install with `brew install yt-dlp ffmpeg` "
            "or `uv pip install yt-dlp` to extract melody directly from YouTube audio."
        )
    dest_dir.mkdir(parents=True, exist_ok=True)
    out_tmpl = str(dest_dir / "yt_audio.%(ext)s")
    cmd = [ytdlp, "-f", "bestaudio/best", "--no-playlist", "-o", out_tmpl, url]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=180)
    if proc.returncode != 0:
        raise RuntimeError(f"yt-dlp failed ({proc.returncode}): {proc.stderr.strip()[:400]}")

    candidates = sorted(dest_dir.glob("yt_audio.*"))
    if not candidates:
        raise RuntimeError("yt-dlp completed but no audio file was created.")
    return candidates[0]


def _convert_to_pcm_wav(input_path: Path, target_wav: Path, target_sr: int = 22050) -> Path:
    """Convert any audio format to 16-bit PCM mono WAV via ffmpeg or macOS afconvert."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        proc = subprocess.run(
            [
                ffmpeg, "-y", "-i", str(input_path),
                "-ac", "1", "-ar", str(target_sr), "-sample_fmt", "s16",
                str(target_wav),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        if proc.returncode == 0 and target_wav.exists():
            return target_wav

    afconvert = shutil.which("afconvert")
    if afconvert:
        proc = subprocess.run(
            [
                afconvert, "-f", "WAVE", "-d", f"LEI16@{target_sr}", "-c", "1",
                str(input_path), str(target_wav),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        if proc.returncode == 0 and target_wav.exists():
            return target_wav

    raise RuntimeError(
        f"Cannot decode '{input_path.name}'. Install ffmpeg (`brew install ffmpeg`) "
        "or supply a standard PCM .wav file."
    )


def maybe_separate_vocals(audio_path: Path, workdir: Path) -> tuple[Path, str]:
    """Use Demucs to isolate vocals when installed; otherwise return original path cleanly."""
    demucs = shutil.which("demucs")
    if not demucs:
        return audio_path, "direct_audio"

    sep_out = workdir / "demucs_out"
    sep_out.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [demucs, "--two-stems=vocals", "-o", str(sep_out), str(audio_path)],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    if proc.returncode == 0:
        vocals = list(sep_out.rglob("vocals.wav"))
        if vocals:
            return vocals[0], "demucs_vocals"
    return audio_path, "direct_audio"


def load_audio_mono(audio_path: Path, target_sr: int = 22050) -> tuple[np.ndarray, int]:
    """Load an audio file as float32 mono samples in [-1, 1], resampling cleanly if needed."""
    src = audio_path
    tmp_wav: Path | None = None
    if src.suffix.lower() != ".wav":
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            tmp_wav = Path(tf.name)
        src = _convert_to_pcm_wav(audio_path, tmp_wav, target_sr=target_sr)

    try:
        with wave.open(str(src), "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            sr = wf.getframerate()
            n_frames = wf.getnframes()
            raw = wf.readframes(n_frames)
    except wave.Error:
        # Non-PCM wav (e.g., float32 wav) -> re-encode to PCM16 via ffmpeg/afconvert
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            tmp_wav = Path(tf.name)
        src = _convert_to_pcm_wav(audio_path, tmp_wav, target_sr=target_sr)
        with wave.open(str(src), "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            sr = wf.getframerate()
            n_frames = wf.getnframes()
            raw = wf.readframes(n_frames)
    finally:
        if tmp_wav is not None:
            tmp_wav.unlink(missing_ok=True)

    if sampwidth == 2:
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sampwidth == 1:
        arr = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sampwidth == 4:
        arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth} bytes")

    if channels > 1:
        arr = arr.reshape(-1, channels).mean(axis=1)

    if sr != target_sr and len(arr) > 1:
        # Linear resampling to target_sr for consistent YIN frame geometry
        duration = len(arr) / sr
        new_len = max(1, round(duration * target_sr))
        old_idx = np.linspace(0.0, len(arr) - 1, num=new_len, dtype=np.float64)
        arr = np.interp(old_idx, np.arange(len(arr)), arr).astype(np.float32)
        sr = target_sr

    peak = float(np.max(np.abs(arr))) if len(arr) else 0.0
    if peak > 1e-6:
        arr = arr / peak
    return arr, sr


def extract_pitch_track_yin(
    samples: np.ndarray,
    sr: int = 22050,
    fmin: float = 98.0,
    fmax: float = 1046.5,
    frame_size: int = 2048,
    hop_size: int = 256,
    yin_threshold: float = 0.16,
    rms_threshold: float = 0.035,
) -> tuple[np.ndarray, np.ndarray]:
    """FFT-accelerated YIN fundamental frequency tracker returning (times_sec, midi_floats_or_nan)."""
    n = len(samples)
    if n < frame_size:
        return np.array([], dtype=np.float64), np.array([], dtype=np.float64)

    tau_min = max(2, int(sr / fmax))
    tau_max = min(frame_size // 2 - 1, int(sr / fmin))
    half_w = frame_size // 2
    fft_n = 1 << (frame_size - 1).bit_length()

    n_frames = 1 + (n - frame_size) // hop_size
    times = np.arange(n_frames, dtype=np.float64) * (hop_size / sr)
    midi_track = np.full(n_frames, np.nan, dtype=np.float64)

    for idx in range(n_frames):
        start = idx * hop_size
        frame = samples[start : start + frame_size]
        rms = float(np.sqrt(np.mean(frame * frame)))
        if rms < rms_threshold:
            continue

        # YIN difference function d(tau) via FFT autocorrelation over window half_w
        x = frame[:half_w]
        y = frame
        # Energy terms
        sq = y * y
        csum = np.concatenate(([0.0], np.cumsum(sq, dtype=np.float64)))
        e0 = csum[half_w]
        # sum_{j=0}^{W-1} y[j+tau]^2 for tau=0..tau_max
        taus = np.arange(tau_max + 1)
        etau = csum[half_w + taus] - csum[taus]

        # Cross-correlation via FFT: sum_{j=0}^{W-1} x[j] * y[j+tau]
        fx = np.fft.rfft(x, n=fft_n)
        fy = np.fft.rfft(y, n=fft_n)
        corr = np.fft.irfft(np.conj(fx) * fy, n=fft_n)[: tau_max + 1]

        diff = np.maximum(0.0, e0 + etau - 2.0 * corr)
        diff[0] = 0.0

        # Cumulative mean normalized difference function (CMNDF)
        cmndf = np.ones_like(diff)
        running = np.cumsum(diff[1:])
        valid_r = running > 1e-12
        cmndf[1:] = np.where(valid_r, diff[1:] * np.arange(1, tau_max + 1) / np.where(valid_r, running, 1.0), 1.0)

        # Find first local minimum below threshold in [tau_min, tau_max]
        sub = cmndf[tau_min : tau_max + 1]
        below = np.where(sub < yin_threshold)[0]
        if len(below) > 0:
            tau = int(tau_min + below[0])
            while tau + 1 <= tau_max and cmndf[tau + 1] < cmndf[tau]:
                tau += 1
        else:
            best_rel = int(np.argmin(sub))
            if sub[best_rel] > 0.30:
                continue
            tau = int(tau_min + best_rel)

        # Parabolic interpolation around tau for sub-sample frequency precision
        if tau_min < tau < tau_max:
            s0, s1, s2 = cmndf[tau - 1], cmndf[tau], cmndf[tau + 1]
            denom = 2.0 * (2.0 * s1 - s2 - s0)
            if abs(denom) > 1e-12:
                tau_refined = tau + (s2 - s0) / denom
            else:
                tau_refined = float(tau)
        else:
            tau_refined = float(tau)

        freq = sr / max(1.0, tau_refined)
        if fmin <= freq <= fmax:
            midi_track[idx] = 69.0 + 12.0 * math.log2(freq / 440.0)

    # 5-frame median filter on voiced frames to remove isolated spikes
    smoothed = midi_track.copy()
    for i in range(len(midi_track)):
        if math.isnan(midi_track[i]):
            continue
        win = midi_track[max(0, i - 2) : min(len(midi_track), i + 3)]
        voiced = win[~np.isnan(win)]
        if len(voiced) >= 3:
            smoothed[i] = float(np.median(voiced))
    return times, smoothed


def segment_pitch_track(
    times: np.ndarray,
    midi_track: np.ndarray,
    samples: np.ndarray,
    sr: int,
    hop_size: int = 256,
    min_note_sec: float = 0.08,
) -> list[DetectedNote]:
    """Segment continuous F0 contour into discrete DetectedNote events (also splitting repeated same-pitch notes on re-articulation)."""
    if len(times) == 0:
        return []
    hop_sec = hop_size / sr

    # Compute per-frame RMS energy to detect repeated-pitch note onsets (re-articulations)
    frame_rms = np.zeros(len(times), dtype=np.float64)
    for i in range(len(times)):
        s0 = i * hop_size
        chunk = samples[s0 : min(len(samples), s0 + hop_size * 2)]
        if len(chunk):
            frame_rms[i] = float(np.sqrt(np.mean(chunk * chunk)))

    notes: list[DetectedNote] = []
    cur_start: int | None = None
    cur_pitches: list[float] = []

    def flush(end_idx: int) -> None:
        nonlocal cur_start, cur_pitches
        if cur_start is not None and cur_pitches:
            t0 = float(times[cur_start])
            t1 = float(times[min(end_idx, len(times) - 1)] + hop_sec)
            if t1 - t0 >= min_note_sec:
                notes.append(DetectedNote(start_sec=t0, end_sec=t1, midi=round(float(np.median(cur_pitches)))))
        cur_start = None
        cur_pitches = []

    for i in range(len(times)):
        m = midi_track[i]
        if math.isnan(m):
            flush(i - 1)
            continue

        if cur_start is None:
            cur_start = i
            cur_pitches = [m]
            continue

        cur_med = float(np.median(cur_pitches))
        pitch_jump = abs(m - cur_med) >= 0.75
        # Sharp amplitude re-attack dip -> new repeated note on same pitch
        reattack = (
            i >= 2
            and (i - cur_start) * hop_sec >= 0.14
            and frame_rms[i - 1] < 0.35 * max(frame_rms[cur_start], 1e-6)
            and frame_rms[i] > 1.7 * frame_rms[i - 1]
        )
        if pitch_jump or reattack:
            flush(i - 1)
            cur_start = i
            cur_pitches = [m]
        else:
            cur_pitches.append(m)

    flush(len(times) - 1)
    return notes


def estimate_bpm(
    notes: list[DetectedNote],
    samples: np.ndarray,
    sr: int = 22050,
    min_bpm: int = 60,
    max_bpm: int = 160,
) -> int:
    """Estimate quarter-note BPM from note inter-onset intervals & amplitude onset autocorrelation."""
    # Prefer note onset intervals when clean monophonic melody notes exist
    if len(notes) >= 4:
        iois = [notes[i + 1].start_sec - notes[i].start_sec for i in range(len(notes) - 1)]
        iois = [dt for dt in iois if 0.18 <= dt <= 1.5]
        if iois:
            best_bpm = 100
            best_score = -1.0
            for bpm in range(min_bpm, max_bpm + 1):
                beat = 60.0 / bpm
                # Reward BPMs where IOIs are clean integer multiples of half-beat or full beat
                score = 0.0
                for dt in iois:
                    ratio = dt / (beat * 0.5)
                    err = abs(ratio - round(ratio))
                    if err < 0.14 and round(ratio) >= 1:
                        # Slightly prefer beat-aligned IOIs over pure 8th subdivisions
                        w = 1.15 if round(ratio) % 2 == 0 else 0.85
                        score += w * (1.0 - err / 0.14)
                # Mild pop-tempo prior centered around 95-120 BPM to avoid octave ambiguity
                score *= 1.0 - 0.12 * abs(bpm - 110) / 110.0
                if score > best_score:
                    best_score = score
                    best_bpm = bpm
            return best_bpm

    # Fallback: RMS onset envelope autocorrelation
    hop = 512
    n_frames = len(samples) // hop
    if n_frames < 20:
        return 100
    env = np.array([float(np.sqrt(np.mean(samples[i * hop : (i + 1) * hop] ** 2))) for i in range(n_frames)])
    onset = np.maximum(0.0, np.diff(env))
    if np.max(onset) < 1e-6:
        return 100
    ac = np.correlate(onset, onset, mode="full")[len(onset) - 1 :]
    fps = sr / hop
    lo_lag = max(1, round(fps * 60.0 / max_bpm))
    hi_lag = min(len(ac) - 1, round(fps * 60.0 / min_bpm))
    if hi_lag <= lo_lag:
        return 100
    best_lag = lo_lag + int(np.argmax(ac[lo_lag : hi_lag + 1]))
    return max(min_bpm, min(max_bpm, round(fps * 60.0 / best_lag)))


def estimate_key(notes: list[DetectedNote]) -> str:
    """Estimate major or minor key using duration-weighted Krumhansl-Schmuckler correlation."""
    if not notes:
        return "C"
    hist = np.zeros(12, dtype=np.float64)
    for note in notes:
        hist[note.midi % 12] += max(0.05, note.end_sec - note.start_sec)
    if np.sum(hist) <= 0:
        return "C"

    best_key = "C"
    best_corr = -2.0
    for pc in range(12):
        maj_prof = np.roll(_KS_MAJOR, pc)
        min_prof = np.roll(_KS_MINOR, pc)
        c_maj = float(np.corrcoef(hist, maj_prof)[0, 1])
        c_min = float(np.corrcoef(hist, min_prof)[0, 1])
        if c_maj > best_corr:
            best_corr = c_maj
            best_key = _MAJOR_BY_PC[pc]
        if c_min > best_corr:
            best_corr = c_min
            best_key = _MINOR_BY_PC[pc]
    return best_key


def _quantize_notes_to_measures(
    notes: list[DetectedNote],
    bpm: int,
    key_str: str,
    time_signature: str,
    grid: Literal["eighth", "sixteenth"] = "eighth",
    duration_sec: float | None = None,
) -> list[MeasureSpec]:
    """Quantize DetectedNote list onto an exact rational beat grid and slice cleanly across barlines."""
    key_info = parse_key(key_str)
    ts_info = parse_time_signature(time_signature)
    cap = ts_info.quarter_capacity
    step = Fraction(1, 2) if grid == "eighth" else Fraction(1, 4)
    sec_per_beat = 60.0 / bpm

    if not notes:
        bar_sec = float(cap) * sec_per_beat
        n_bars = max(1, round(duration_sec / bar_sec)) if (duration_sec and bar_sec > 0) else 1
        beat_durs = [1.0] * int(cap) if cap.denominator == 1 else [float(cap)]
        return [
            MeasureSpec(
                number=idx + 1,
                section="Chords (Audio)" if idx == 0 else None,
                barline="final" if idx == n_bars - 1 else "normal",
                notes=[NoteEvent(pitch="slash", duration=d) for d in beat_durs],
            )
            for idx in range(n_bars)
        ]

    # Shift timeline so the first detected note starts cleanly on beat 0
    t_origin = notes[0].start_sec

    # Snap each note to grid intervals [q_start, q_end) without overlap
    quantized: list[tuple[Fraction, Fraction, int]] = []
    for note in notes:
        rel_start = max(0.0, (note.start_sec - t_origin) / sec_per_beat)
        rel_end = max(rel_start + float(step), (note.end_sec - t_origin) / sec_per_beat)
        qs = Fraction(round(rel_start / float(step)), step.denominator)
        qe = Fraction(max(round(rel_end / float(step)), int(qs / step) + 1), step.denominator)
        if quantized and qs < quantized[-1][1]:
            prev_s, _, prev_m = quantized[-1]
            if qs > prev_s:
                quantized[-1] = (prev_s, qs, prev_m)
            else:
                qs = quantized[-1][1]
                qe = max(qe, qs + step)
        quantized.append((qs, qe, note.midi))

    # Build contiguous timeline of (start, end, midi|None) filling gaps with rests
    events: list[tuple[Fraction, Fraction, int | None]] = []
    cursor = Fraction(0, 1)
    for qs, qe, midi in quantized:
        if qs > cursor:
            events.append((cursor, qs, None))
        events.append((qs, qe, midi))
        cursor = qe

    total_bars = max(1, math.ceil(cursor / cap))
    total_end = total_bars * cap
    if cursor < total_end:
        events.append((cursor, total_end, None))

    # Slice events strictly at measure boundaries with proper tie="start" / "stop" / "continue"
    measures_events: list[list[NoteEvent]] = [[] for _ in range(total_bars)]
    for ev_start, ev_end, midi in events:
        pos = ev_start
        is_first_slice = True
        while pos < ev_end:
            bar_idx = int(pos // cap)
            bar_end = (bar_idx + 1) * cap
            seg_end = min(ev_end, bar_end)
            seg_dur = seg_end - pos
            has_more = seg_end < ev_end

            if midi is None:
                measures_events[bar_idx].append(NoteEvent(pitch="rest", duration=float(seg_dur)))
            else:
                pitch = midi_to_pitch(midi, prefer_flats=key_info.prefer_flats).to_str()
                tie_state: Literal["start", "stop", "continue"] | None = None
                if not is_first_slice and has_more:
                    tie_state = "continue"
                elif not is_first_slice:
                    tie_state = "stop"
                elif has_more:
                    tie_state = "start"
                measures_events[bar_idx].append(
                    NoteEvent(pitch=pitch, duration=float(seg_dur), tie=tie_state)
                )

            pos = seg_end
            is_first_slice = False

    return [
        MeasureSpec(
            number=idx + 1,
            section="Melody (Audio)" if idx == 0 else None,
            barline="final" if idx == len(measures_events) - 1 else "normal",
            notes=m_notes,
        )
        for idx, m_notes in enumerate(measures_events)
    ]


def transcribe_audio_to_score(
    audio_path: Path,
    title: str | None = None,
    bpm_override: int | None = None,
    key_override: str | None = None,
    time_signature: str = "4/4",
    grid: Literal["eighth", "sixteenth"] = "eighth",
    separate_vocals: bool = False,
    detect_chords: bool = True,
    workdir: Path | None = None,
) -> tuple[ScoreSpec, dict[str, object]]:
    """Transcribe a local audio file into a validated LeadSheet IR ScoreSpec + extraction stats."""
    src_path = audio_path
    source_mode = "direct_audio"
    if separate_vocals and workdir is not None:
        src_path, source_mode = maybe_separate_vocals(audio_path, workdir)

    samples, sr = load_audio_mono(src_path)
    times, midi_track = extract_pitch_track_yin(samples, sr=sr)
    detected = segment_pitch_track(times, midi_track, samples, sr=sr)

    bpm = bpm_override or estimate_bpm(detected, samples, sr=sr)
    key_str = parse_key(key_override).canonical if key_override else estimate_key(detected)
    measures = _quantize_notes_to_measures(
        notes=detected,
        bpm=bpm,
        key_str=key_str,
        time_signature=time_signature,
        grid=grid,
        duration_sec=len(samples) / sr if sr > 0 else None,
    )

    detected_chord_count = 0
    if detect_chords and measures:
        # Always detect harmony from the original full mix when vocals were separated
        chord_samples, chord_sr = (load_audio_mono(audio_path) if src_path != audio_path else (samples, sr))
        bar_chords = estimate_chords_chroma(
            samples=chord_samples,
            sr=chord_sr,
            bpm=bpm,
            num_measures=len(measures),
            key_str=key_str,
            time_signature=time_signature,
        )
        for meas, ch_list in zip(measures, bar_chords, strict=False):
            meas.chords = ch_list
            detected_chord_count += len(ch_list)

    score = ScoreSpec(
        title=title or audio_path.stem,
        subtitle=f"Audio Lead Sheet Draft ({source_mode}, {bpm} BPM)",
        key=key_str,
        time_signature=parse_time_signature(time_signature).canonical,
        tempo=bpm,
        melody_mode="melody" if detected else "slash_chords",
        notes_about_transcription=(
            f"Automatically extracted from audio '{audio_path.name}' via YIN pitch tracking "
            f"+ Chroma chord recognition ({source_mode}, {len(detected)} melody notes, "
            f"{detected_chord_count} chord events quantized to {grid}-note grid)."
        ),
        measures=measures,
    )
    stats: dict[str, object] = {
        "duration_sec": round(len(samples) / sr, 2),
        "detected_notes": len(detected),
        "detected_chords": detected_chord_count,
        "bpm": bpm,
        "key": key_str,
        "source_mode": source_mode,
        "measures": len(measures),
    }
    return score, stats


def ingest_audio_input(
    audio_path: Path,
    workdir: Path,
    origin_label: str | None = None,
    title: str | None = None,
    bpm_override: int | None = None,
    key_override: str | None = None,
    time_signature: str = "4/4",
    separate_vocals: bool = False,
) -> SourceItem:
    """Ingest a local audio file into a SourceItem with quantized LeadSheet IR draft."""
    origin = origin_label or str(audio_path.resolve())
    warnings: list[str] = []
    parsed_score: ScoreSpec | None = None
    summary_text = ""

    try:
        parsed_score, stats = transcribe_audio_to_score(
            audio_path=audio_path,
            title=title or audio_path.stem,
            bpm_override=bpm_override,
            key_override=key_override,
            time_signature=time_signature,
            separate_vocals=separate_vocals,
            workdir=workdir,
        )
        # Render concise pitch summary per bar so an LLM agent can fuse with web chords/lyrics!
        bar_lines: list[str] = [
            (
                f"Audio Transcription Summary: duration={stats['duration_sec']}s, "
                f"bpm={stats['bpm']}, key={stats['key']}, notes={stats['detected_notes']}, "
                f"chords={stats.get('detected_chords', 0)}, "
                f"measures={stats['measures']} ({stats['source_mode']})"
            )
        ]
        for m in parsed_score.measures[:64]:
            ch_prefix = ("[" + ",".join(c.symbol for c in m.chords) + "] ") if m.chords else ""
            toks = [f"{n.pitch}({n.duration})" for n in m.notes]
            bar_lines.append(f"Bar {m.number}: {ch_prefix}" + " ".join(toks))
        summary_text = "\n".join(bar_lines)
        if stats["detected_notes"] == 0:
            warnings.append("No pitched melody frames detected above noise threshold.")
    except (RuntimeError, ValueError, OSError) as exc:
        warnings.append(f"Audio melody extraction failed: {exc}")

    return SourceItem(
        kind="audio",
        origin=origin,
        title=parsed_score.title if parsed_score else (title or audio_path.stem),
        key=parsed_score.key if parsed_score else key_override,
        tempo=parsed_score.tempo if parsed_score else bpm_override,
        time_signature=parsed_score.time_signature if parsed_score else time_signature,
        raw_text=summary_text,
        parsed_score=parsed_score,
        warnings=warnings,
    )
