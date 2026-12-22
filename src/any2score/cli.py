"""Typer CLI for any2score (Interactive HTML + MuseScore + Audio + Multi-Harness + MCP)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated, Literal

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from any2score import __version__
from any2score.compiler import ScoreLayout, write_musicxml
from any2score.config import load_settings
from any2score.harnesses.adapters import list_all_harnesses
from any2score.harnesses.mcp_server import serve_mcp_stdio
from any2score.harnesses.runner import run_with_harness
from any2score.html_renderer import write_interactive_html
from any2score.library import build_library_index
from any2score.llm.prompts import (
    COMPACT_JIANPU_SYSTEM_PROMPT,
    build_transcription_prompt,
    get_compact_schema_json,
)
from any2score.musescore import MuseScoreError, export_with_musescore, get_musescore_version
from any2score.piano_arranger import PianoStyle
from any2score.schema import ScoreSpec
from any2score.sources.audio import detect_audio_tools, transcribe_audio_to_score
from any2score.sources.ingest import ingest_sources
from any2score.sources.jianpu import auto_fix_beats, get_auto_fix_summary, parse_jianpu_text
from any2score.sources.score_import import DIRECT_SCORE_EXTS, import_score_file
from any2score.transpose import transpose_score
from any2score.validator import validate_score

app = typer.Typer(
    name="any2score",
    help="Convert web chord charts, Jianpu (text/images/PDFs/pages), and audio into interactive HTML5 sheet music & MuseScore 4 scores.",
    no_args_is_help=True,
)
harness_app = typer.Typer(help="Inspect and configure agent harnesses (Pi Agent, Claude Code, Codex, Antigravity, MCP).")
app.add_typer(harness_app, name="harness")

console = Console()
err_console = Console(stderr=True)


@app.command()
def fetch(
    inputs: Annotated[
        list[str],
        typer.Argument(help="URL(s) or local file(s): chord chart, Jianpu webpage/text/image/PDF, Spotify, YouTube, or audio."),
    ],
    workdir: Annotated[
        Path,
        typer.Option("-w", "--workdir", help="Directory to store extracted bundle, images, and prompt."),
    ] = Path("work/latest"),
    kind: Annotated[
        str | None,
        typer.Option("--kind", help="Optional forced kind: web_chord, text_chord, text_jianpu, image_jianpu, pdf_jianpu, audio, musicxml, midi."),
    ] = None,
    query: Annotated[
        str | None,
        typer.Option("--query", help="Optional song title / artist hint."),
    ] = None,
    separate_vocals: Annotated[
        bool,
        typer.Option("--separate-vocals", help="Run Demucs vocal separation on audio inputs when installed."),
    ] = False,
    bpm: Annotated[int | None, typer.Option("--bpm", help="Optional BPM hint for audio melody extraction.")] = None,
    key: Annotated[str | None, typer.Option("--key", help="Optional Key hint for audio melody extraction.")] = None,
) -> None:
    """Fetch & normalize web chord charts, Jianpu sheets, media links, or audio into an agent-ready bundle."""
    bundle = ingest_sources(
        inputs=inputs,
        workdir=workdir,
        query_hint=query,
        force_kind=kind,
        separate_vocals=separate_vocals,
        bpm_override=bpm,
        key_override=key,
    )
    prompt_path = workdir / "agent_prompt.md"
    prompt_path.write_text(build_transcription_prompt(bundle), encoding="utf-8")

    table = Table(title=f"Fetched Sources -> {workdir}")
    table.add_column("#", style="cyan", no_wrap=True)
    table.add_column("Kind", style="magenta")
    table.add_column("Origin")
    table.add_column("Details", style="green")

    for idx, item in enumerate(bundle.items, start=1):
        details: list[str] = []
        if item.title:
            details.append(f"title={item.title}")
        if item.key:
            details.append(f"key={item.key}")
        if item.chord_lines:
            chord_n = sum(len(cl.chords) for cl in item.chord_lines)
            details.append(f"{len(item.chord_lines)} lines, {chord_n} chords")
        if item.image_paths:
            details.append(f"{len(item.image_paths)} image(s)")
        if item.parsed_score:
            details.append(f"parsed {len(item.parsed_score.measures)} measures -> draft_score.json")
        if item.warnings:
            details.append(f"{len(item.warnings)} warning(s)")
        table.add_row(str(idx), item.kind, item.origin, "; ".join(details) or "-")

    console.print(table)
    for item in bundle.items:
        for w in item.warnings:
            console.print(f"[yellow]Warning ({item.origin}):[/yellow] {w}")

    console.print("\n[bold]Saved:[/bold]")
    console.print(f"  - Summary : {workdir / 'source_summary.md'}")
    console.print(f"  - Bundle  : {workdir / 'bundle.json'}")
    console.print(f"  - Prompt  : {prompt_path}")
    if (workdir / "draft_score.json").exists():
        console.print(f"  - Draft IR: {workdir / 'draft_score.json'}")
    if bundle.all_image_paths:
        console.print("  - Images  :")
        for img in bundle.all_image_paths:
            console.print(f"      {img}")


@app.command("transcribe-audio")
def transcribe_audio_cmd(
    audio_file: Annotated[Path, typer.Argument(exists=True, help="Local audio file (.wav, .mp3, .m4a, .flac, ...).")],
    output: Annotated[Path, typer.Option("-o", "--output", help="Output LeadSheet IR JSON path.")] = Path("work/audio_score.json"),
    title: Annotated[str | None, typer.Option("--title", help="Optional song title.")] = None,
    bpm: Annotated[int | None, typer.Option("--bpm", help="Optional BPM override (auto-estimated if omitted).")] = None,
    key: Annotated[str | None, typer.Option("--key", help="Optional key override (auto-estimated if omitted).")] = None,
    time_sig: Annotated[str, typer.Option("--time", help="Time signature (e.g., 4/4, 3/4, 6/8).")] = "4/4",
    grid: Annotated[Literal["eighth", "sixteenth"], typer.Option("--grid", help="Quantization grid resolution.")] = "eighth",
    separate_vocals: Annotated[bool, typer.Option("--separate-vocals", help="Run Demucs vocal separation if installed.")] = False,
    chords: Annotated[bool, typer.Option("--chords/--no-chords", help="Estimate chord progression via Chroma template matching (default: enabled).")] = True,
) -> None:
    """Extract melody notes, Chroma chords, tempo, and key from an audio file into a validated LeadSheet IR JSON."""
    try:
        score, stats = transcribe_audio_to_score(
            audio_path=audio_file,
            title=title,
            bpm_override=bpm,
            key_override=key,
            time_signature=time_sig,
            grid=grid,
            separate_vocals=separate_vocals,
            detect_chords=chords,
            workdir=output.parent,
        )
    except Exception as exc:
        err_console.print(f"[red]Audio transcription failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(score.model_dump(exclude_none=True), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    val = validate_score(score)
    console.print(
        f"[green]Transcribed audio -> {output}[/green] "
        f"(duration={stats['duration_sec']}s, key={stats['key']}, bpm={stats['bpm']}, "
        f"notes={stats['detected_notes']}, chords={stats.get('detected_chords', 0)}, "
        f"measures={stats['measures']}, mode={stats['source_mode']})"
    )
    if not val.is_valid:
        err_console.print(val.format_report())
        raise typer.Exit(code=1)


@app.command("parse-jianpu")
def parse_jianpu_cmd(
    input_file: Annotated[Path, typer.Argument(exists=True, help="Path to text Jianpu / Compact DSL (.txt) file.")],
    output: Annotated[
        Path,
        typer.Option("-o", "--output", help="Output LeadSheet IR JSON path."),
    ] = Path("work/score.json"),
    octave: Annotated[
        int | None,
        typer.Option("--octave", help="Optional base octave override for Jianpu '1' (e.g., 4 or 3)."),
    ] = None,
    auto_fix: Annotated[
        bool,
        typer.Option("--auto-fix-beats", help="Automatically pad short bars with rests or trim excess beats to match time signature."),
    ] = False,
) -> None:
    """Deterministically convert text Jianpu / Compact DSL (with chords & lyrics) into LeadSheet IR JSON."""
    text = input_file.read_text(encoding="utf-8")
    try:
        score = parse_jianpu_text(
            text,
            default_title=input_file.stem,
            octave_override=octave,
            auto_fix_beats_flag=auto_fix,
        )
    except Exception as exc:
        err_console.print(f"[red]Jianpu parse failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(score.model_dump(exclude_none=True), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    val = validate_score(score)
    console.print(
        f"[green]Parsed Jianpu -> {output}[/green] "
        f"({score.title}, key={score.key}, time={score.time_signature}, {len(score.measures)} measures)"
    )
    fixes = get_auto_fix_summary(score)
    if fixes:
        console.print(f"[yellow]Auto-fixed {len(fixes)} bar(s) — verify rhythm before gig:[/yellow]")
        for f_line in fixes:
            console.print(f"  [yellow]•[/yellow] {f_line}")
    if val.issues:
        console.print(val.format_report())
    if not val.is_valid:
        raise typer.Exit(code=1)


@app.command()
def validate(
    score_json: Annotated[Path, typer.Argument(exists=True, help="Path to LeadSheet IR JSON file.")],
) -> None:
    """Validate a LeadSheet IR JSON file (schema, measure beat totals, chords, pitches, ties)."""
    try:
        raw = json.loads(score_json.read_text(encoding="utf-8"))
        score = ScoreSpec.model_validate(raw)
    except (json.JSONDecodeError, ValidationError) as exc:
        err_console.print(f"[red]Schema / JSON error:[/red]\n{exc}")
        raise typer.Exit(code=1) from exc

    res = validate_score(score)
    if res.is_valid:
        console.print(
            f"[green]VALID[/green]: {score.title} "
            f"(key={score.key}, time={score.time_signature}, tempo={score.tempo}, "
            f"measures={len(score.measures)})"
        )
        if res.warnings:
            console.print("[yellow]Warnings:[/yellow]")
            for w in res.warnings:
                console.print(f"  {w.format()}")
    else:
        err_console.print(f"[red]INVALID ({len(res.errors)} error(s)):[/red]")
        err_console.print(res.format_report())
        raise typer.Exit(code=1)


def _load_score_for_build(input_path: Path, auto_fix: bool = False) -> tuple[ScoreSpec, str]:
    """Load LeadSheet IR JSON, or directly import MusicXML / MXL / MIDI / Jianpu text (zero LLM)."""
    ext = input_path.suffix.lower()
    if ext in DIRECT_SCORE_EXTS:
        score = import_score_file(input_path)
        label = f"Imported {ext.lstrip('.').upper()} (zero-LLM)"
    elif ext in {".txt", ".jianpu"}:
        score = parse_jianpu_text(
            input_path.read_text(encoding="utf-8"),
            default_title=input_path.stem,
            auto_fix_beats_flag=auto_fix,
        )
        label = "Parsed Jianpu DSL (zero-LLM)"
    else:
        raw = json.loads(input_path.read_text(encoding="utf-8"))
        score = ScoreSpec.model_validate(raw)
        label = "LeadSheet IR JSON"

    if auto_fix:
        auto_fix_beats(score)
    return score, label


@app.command()
def build(
    score_input: Annotated[
        Path,
        typer.Argument(
            exists=True,
            help="Input score: LeadSheet IR .json, OR direct .musicxml / .xml / .mxl / .mid / .midi / .jianpu.txt (zero LLM!).",
        ),
    ],
    output: Annotated[
        Path,
        typer.Option("-o", "--output", help="Output path (.html, .mscz, or .musicxml)."),
    ] = Path("out/score.html"),
    layout: Annotated[
        ScoreLayout,
        typer.Option("--layout", help="MuseScore layout: 'lead-sheet' or 'piano-vocal'."),
    ] = "lead-sheet",
    piano_style: Annotated[
        PianoStyle,
        typer.Option("--piano-style", help="Piano accompaniment pattern: ballad | arpeggio | block | jazz | bossa."),
    ] = "ballad",
    transpose: Annotated[
        int,
        typer.Option("--transpose", help="Transpose entire score by N semitones (e.g., +2, -3)."),
    ] = 0,
    html: Annotated[
        bool,
        typer.Option("--html/--no-html", help="Generate interactive HTML score viewer (default: enabled)."),
    ] = True,
    mscz: Annotated[
        bool,
        typer.Option("--mscz/--no-mscz", help="Generate native MuseScore 4 .mscz file (and embed in HTML)."),
    ] = True,
    pdf: Annotated[bool, typer.Option("--pdf", help="Also export MuseScore PDF via MuseScore 4.")] = False,
    png: Annotated[bool, typer.Option("--png", help="Also export PNG page images via MuseScore 4.")] = False,
    mid: Annotated[bool, typer.Option("--mid", help="Also export MIDI via MuseScore 4.")] = False,
    mp3: Annotated[bool, typer.Option("--mp3", help="Also export MP3 audio via MuseScore 4.")] = False,
    dpi: Annotated[int, typer.Option("--dpi", help="PNG image resolution DPI.")] = 180,
    xml_only: Annotated[bool, typer.Option("--xml-only", help="Only write .musicxml without HTML or MuseScore.")] = False,
    auto_fix: Annotated[bool, typer.Option("--auto-fix-beats", help="Auto-pad/trim mismatched bar durations before compiling.")] = False,
    no_strict: Annotated[bool, typer.Option("--no-strict", help="Allow compiling despite validation errors.")] = False,
) -> None:
    """Compile LeadSheet IR, MusicXML (.musicxml/.mxl), MIDI (.mid), or Jianpu -> Interactive HTML5 + MuseScore."""
    try:
        score, source_label = _load_score_for_build(score_input, auto_fix=auto_fix)
    except (json.JSONDecodeError, ValidationError, ValueError, OSError) as exc:
        err_console.print(f"[red]Failed to load score input '{score_input}':[/red]\n{exc}")
        raise typer.Exit(code=1) from exc

    if source_label != "LeadSheet IR JSON":
        console.print(
            f"[cyan]{source_label}:[/cyan] {score.title} "
            f"(key={score.key}, time={score.time_signature}, tempo={score.tempo}, measures={len(score.measures)})"
        )
    fixes = get_auto_fix_summary(score)
    if fixes:
        console.print(f"[yellow]Auto-fixed {len(fixes)} bar(s) — verify rhythm before gig:[/yellow]")
        for f_line in fixes:
            console.print(f"  [yellow]•[/yellow] {f_line}")

    if transpose != 0:
        score = transpose_score(score, transpose)

    musicxml_path = output if output.suffix.lower() == ".musicxml" else output.with_suffix(".musicxml")
    try:
        write_musicxml(
            score=score,
            output_path=musicxml_path,
            layout=layout,
            piano_style=piano_style,
            strict=not no_strict,
        )
    except ValueError as exc:
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(f"[green]MusicXML compiled:[/green] {musicxml_path}")
    if xml_only:
        return

    settings = load_settings()
    exp_mscz_path: Path | None = None
    want_musescore = mscz or pdf or png or mid or mp3
    if want_musescore:
        if settings.musescore_bin is None and output.suffix.lower() == ".html" and not (pdf or png or mid or mp3):
            console.print("[yellow]MuseScore CLI not found; skipping .mscz embed (MusicXML export remains available in HTML).[/yellow]")
        else:
            mscz_target = output.with_suffix(".mscz") if mscz else None
            try:
                exp = export_with_musescore(
                    musicxml_path=musicxml_path,
                    output_mscz=mscz_target,
                    export_pdf=pdf,
                    export_png=png,
                    export_midi=mid,
                    export_mp3=mp3,
                    png_dpi=dpi,
                    musescore_bin=settings.musescore_bin,
                )
            except MuseScoreError as exc:
                err_console.print(f"[red]MuseScore export failed:[/red] {exc}")
                raise typer.Exit(code=1) from exc

            exp_mscz_path = exp.mscz_path
            if exp.mscz_path:
                console.print(f"[green]MuseScore file   :[/green] {exp.mscz_path}")
            if exp.pdf_path:
                console.print(f"[green]PDF exported     :[/green] {exp.pdf_path}")
            if exp.png_paths:
                console.print("[green]PNG pages        :[/green]")
                for p in exp.png_paths:
                    console.print(f"  - {p}")
            if exp.midi_path:
                console.print(f"[green]MIDI exported    :[/green] {exp.midi_path}")
            if exp.mp3_path:
                console.print(f"[green]MP3 exported     :[/green] {exp.mp3_path}")

    if html:
        html_target = output.with_suffix(".html")
        write_interactive_html(
            score=score,
            output_path=html_target,
            mscz_path=exp_mscz_path,
            strict=not no_strict,
        )
        console.print(f"[bold green]Interactive HTML :[/bold green] {html_target}")


@app.command()
def library(
    out_dir: Annotated[Path, typer.Option("--dir", "-d", help="Directory containing generated .html scores.")] = Path("out"),
    output: Annotated[Path | None, typer.Option("-o", "--output", help="Output index.html path (default: <dir>/index.html).")] = None,
) -> None:
    """Scan generated interactive HTML scores and build a searchable Songbook Hub (out/index.html)."""
    index_path, entries = build_library_index(out_dir=out_dir, output_path=output)
    console.print(f"[bold green]Songbook Hub built:[/bold green] {index_path} ({len(entries)} song(s))")


@app.command()
def generate(
    inputs: Annotated[
        list[str],
        typer.Argument(help="URL(s) or local file(s): web chord chart, Jianpu webpage/text/image/PDF, Spotify, YouTube, or audio."),
    ],
    output: Annotated[
        Path,
        typer.Option("-o", "--output", help="Output path (.html or .mscz)."),
    ] = Path("out/score.html"),
    workdir: Annotated[
        Path,
        typer.Option("-w", "--workdir", help="Working directory for intermediate bundle & score.json."),
    ] = Path("work/latest"),
    harness: Annotated[
        str | None,
        typer.Option(
            "--harness",
            help="Agent harness: pi (default, auto-falls back to direct API), direct, claude-code, codex, antigravity, custom.",
        ),
    ] = None,
    harness_cmd: Annotated[
        str | None,
        typer.Option("--harness-cmd", help="Command template when --harness custom is used."),
    ] = None,
    provider: Annotated[
        str | None,
        typer.Option("--provider", help="LLM provider (for pi/direct): gemini | openai | openai-compatible | anthropic."),
    ] = None,
    model: Annotated[str | None, typer.Option("--model", help="LLM model name override.")] = None,
    base_url: Annotated[str | None, typer.Option("--base-url", help="Custom OpenAI-compatible base URL (Ollama/vLLM/OpenRouter).")] = None,
    layout: Annotated[
        ScoreLayout,
        typer.Option("--layout", help="Score layout: 'lead-sheet' or 'piano-vocal'."),
    ] = "lead-sheet",
    piano_style: Annotated[
        PianoStyle,
        typer.Option("--piano-style", help="Piano accompaniment style: ballad | arpeggio | block | jazz | bossa."),
    ] = "ballad",
    compact: Annotated[
        bool,
        typer.Option("--compact", help="Use token-saving Compact Jianpu DSL output (~70% fewer output tokens)."),
    ] = False,
    auto_fix: Annotated[
        bool,
        typer.Option("--auto-fix-beats", help="Auto-pad/trim small bar beat-math errors in Compact Jianpu mode."),
    ] = False,
    pdf: Annotated[bool, typer.Option("--pdf", help="Also export PDF.")] = False,
    png: Annotated[bool, typer.Option("--png", help="Also export PNG pages.")] = False,
    mid: Annotated[bool, typer.Option("--mid", help="Also export MIDI.")] = False,
    instructions: Annotated[
        str | None,
        typer.Option("--instructions", help="Extra instructions for the arranger/transcriber."),
    ] = None,
    slash_only: Annotated[
        bool,
        typer.Option("--slash-only", help="Prefer chord-slash rhythm instead of generating melody."),
    ] = False,
    separate_vocals: Annotated[
        bool,
        typer.Option("--separate-vocals", help="Run Demucs vocal separation on audio inputs when installed."),
    ] = False,
    retries: Annotated[int, typer.Option("--retries", help="Max validation self-repair retries.")] = 3,
    force_llm: Annotated[
        bool,
        typer.Option("--force-llm", help="Always invoke harness/LLM even when deterministic parse succeeds."),
    ] = False,
    xml_only: Annotated[bool, typer.Option("--xml-only", help="Skip HTML/MuseScore export and stop at .musicxml.")] = False,
) -> None:
    """Run full pipeline via selected Agent Harness (default: Pi Agent, with direct API/self-hosted fallback)."""
    settings = load_settings()
    try:
        res = run_with_harness(
            inputs=inputs,
            output_path=output,
            workdir=workdir,
            settings=settings,
            harness_name=harness,
            provider=provider,
            model=model,
            base_url=base_url,
            harness_cmd=harness_cmd,
            layout=layout,
            piano_style=piano_style,
            export_html=not xml_only,
            export_mscz=not xml_only,
            export_pdf=pdf and not xml_only,
            export_png=png and not xml_only,
            export_midi=mid and not xml_only,
            user_instructions=instructions,
            prefer_melody=not slash_only,
            compact_jianpu=compact,
            max_retries=retries,
            force_agent=force_llm,
            separate_vocals=separate_vocals,
            auto_fix_beats_flag=auto_fix,
        )
    except Exception as exc:
        err_console.print(f"[red]Pipeline failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    mode_str = f"{res.harness_name} (repairs={res.repair_attempts})"
    fixes = get_auto_fix_summary(res.score)
    console.print(
        Panel.fit(
            f"[bold green]Done![/bold green] {res.score.title}\n"
            f"Harness  : {mode_str}\n"
            f"Key/Time : {res.score.key} | {res.score.time_signature} | {res.score.tempo} BPM\n"
            f"Measures : {len(res.score.measures)}\n"
            + (f"Auto-Fix : [yellow]{len(fixes)} bar(s) — check HTML highlights[/yellow]\n" if fixes else "")
            + f"IR JSON  : {res.score_json_path}\n"
            + (f"HTML App : {res.html_path}\n" if res.html_path else "")
            + (f"MuseScore: {res.export.mscz_path}\n" if res.export and res.export.mscz_path else "")
            + (f"PDF      : {res.export.pdf_path}\n" if res.export and res.export.pdf_path else "")
            + (
                f"PNGs     : {', '.join(str(p) for p in res.export.png_paths)}"
                if res.export and res.export.png_paths
                else ""
            ),
            title="any2score",
        )
    )


@app.command()
def mcp() -> None:
    """Start the built-in Stdio JSON-RPC 2.0 MCP server for Claude Code, Antigravity, Codex, Pi, Cursor, etc."""
    serve_mcp_stdio()


@harness_app.command("list")
def harness_list_cmd() -> None:
    """List all supported agent harnesses and their local availability."""
    settings = load_settings()
    table = Table(title="any2score Agent Harnesses")
    table.add_column("Harness", style="cyan")
    table.add_column("Status")
    table.add_column("Binary / Mode")
    table.add_column("Notes")

    for info in list_all_harnesses(settings):
        badge = "[green]READY[/green]" if info.available else "[yellow]UNAVAILABLE[/yellow]"
        table.add_row(f"{info.name} ({info.display_name})", badge, info.binary_or_mode, info.notes)
    table.add_row(
        "mcp (Stdio MCP Server)",
        "[green]READY[/green]",
        "uv run any2score mcp",
        "Connect any MCP client (Claude Code, Antigravity, Codex, Pi, Cursor)",
    )
    console.print(table)


@harness_app.command("config")
def harness_config_cmd(
    target: Annotated[
        Literal["claude-code", "antigravity", "codex", "pi", "mcp"],
        typer.Argument(help="Target harness to generate MCP/integration config for."),
    ],
    write: Annotated[
        bool,
        typer.Option("--write", help="Write the config file into the current workspace (for claude-code .mcp.json)."),
    ] = False,
) -> None:
    """Print (or write) ready-to-use integration config for Claude Code, Antigravity, Codex, Pi, or generic MCP."""
    cwd = str(Path.cwd().resolve())
    mcp_entry = {
        "command": "uv",
        "args": ["run", "--directory", cwd, "any2score", "mcp"],
    }

    if target in {"claude-code", "mcp"}:
        payload = {"mcpServers": {"any2score": mcp_entry}}
        text = json.dumps(payload, indent=2)
        if write and target == "claude-code":
            dest = Path(".mcp.json")
            dest.write_text(text + "\n", encoding="utf-8")
            console.print(f"[green]Wrote Claude Code MCP config:[/green] {dest.resolve()}")
        else:
            console.print(Panel(text, title=f"{target} MCP config (.mcp.json)"))
        return

    if target == "antigravity":
        payload = {"mcpServers": {"any2score": mcp_entry}}
        text = json.dumps(payload, indent=2)
        console.print(
            Panel(
                "Antigravity automatically discovers `.agents/skills/any2score/SKILL.md` and `AGENTS.md` in this repo.\n"
                "To also expose any2score tools via MCP, add this to your Antigravity `mcp_config.json`:\n\n" + text,
                title="Antigravity Integration",
            )
        )
        return

    if target == "codex":
        toml_snippet = (
            "[mcp_servers.any2score]\n"
            'command = "uv"\n'
            f'args = ["run", "--directory", "{cwd}", "any2score", "mcp"]\n'
        )
        console.print(
            Panel(
                "Codex CLI automatically reads `AGENTS.md` in this repo and can run via `any2score generate --harness codex`.\n"
                "To connect via MCP, add this to `~/.codex/config.toml`:\n\n" + toml_snippet,
                title="Codex CLI Integration",
            )
        )
        return

    if target == "pi":
        pi_note = (
            "Pi Agent (`@mariozechner/pi-coding-agent`) is the DEFAULT harness for `any2score generate`:\n"
            "  1. Install Pi CLI: `npm install -g @mariozechner/pi-coding-agent`\n"
            "  2. Run: `uv run any2score generate <inputs...> --harness pi --provider google --model gemini-2.5-pro`\n"
            "  3. Or use a self-hosted LLM (Ollama/vLLM) via `OPENAI_BASE_URL=http://localhost:11434/v1` —\n"
            "     even if `pi` is not installed yet, `--harness pi` automatically falls back to any2score's direct LLM engine!\n"
            "  4. Pi also reads `AGENTS.md` and `.agents/skills/any2score/SKILL.md` when launched in this repo."
        )
        console.print(Panel(pi_note, title="Pi Agent (Default Harness)"))


@app.command()
def schema(
    compact: Annotated[bool, typer.Option("--compact", help="Print the token-saving Compact Jianpu DSL syntax instead of JSON Schema.")] = False,
) -> None:
    """Print the LeadSheet IR (ScoreSpec) JSON Schema or Compact Jianpu DSL syntax."""
    if compact:
        sys.stdout.write(COMPACT_JIANPU_SYSTEM_PROMPT + "\n")
    else:
        sys.stdout.write(get_compact_schema_json() + "\n")


@app.command()
def doctor() -> None:
    """Inspect Python, MuseScore 4, Audio tools, Agent Harnesses, and LLM providers."""
    settings = load_settings()
    ms_ver = get_musescore_version(settings.musescore_bin)
    audio_tools = detect_audio_tools()

    table = Table(title=f"any2score v{__version__} Environment Check")
    table.add_column("Component", style="cyan")
    table.add_column("Status")
    table.add_column("Details")

    table.add_row("Python", "[green]OK[/green]", sys.version.split()[0])
    if settings.musescore_bin and ms_ver:
        table.add_row("MuseScore CLI", "[green]OK[/green]", f"{ms_ver} ({settings.musescore_bin})")
    else:
        table.add_row("MuseScore CLI", "[red]MISSING[/red]", "Install MuseScore 4 or set MUSESCORE_BIN in .env")

    # Audio toolchain
    audio_found = [k for k, v in audio_tools.items() if v]
    audio_missing = [k for k, v in audio_tools.items() if not v]
    table.add_row(
        "Audio Pipeline",
        "[green]READY[/green]",
        f"YIN melody + Chroma chords built-in; detected: {', '.join(audio_found) or 'WAV native'}; optional: {', '.join(audio_missing) or 'all installed'}",
    )
    table.add_row(
        "Zero-LLM Import",
        "[green]READY[/green]",
        "Direct .musicxml / .xml / .mxl / .mid / .midi / .jianpu.txt -> Interactive HTML5",
    )

    # Harnesses
    for h in list_all_harnesses(settings):
        badge = "[green]READY[/green]" if h.available else "[yellow]UNSET[/yellow]"
        table.add_row(f"Harness: {h.name}", badge, h.binary_or_mode)

    table.add_row("MCP Server", "[green]READY[/green]", "uv run any2score mcp")

    provider_status = {
        "gemini": bool(settings.gemini_api_key),
        "openai": bool(settings.openai_api_key or settings.openai_base_url),
        "anthropic": bool(settings.anthropic_api_key),
    }
    for pname, ok in provider_status.items():
        badge = "[green]CONFIGURED[/green]" if ok else "[yellow]UNSET[/yellow]"
        default_tag = " (default)" if settings.provider == pname else ""
        table.add_row(f"LLM API: {pname}{default_tag}", badge, "Used by `pi` / `direct` harness")

    console.print(table)


if __name__ == "__main__":
    app()
