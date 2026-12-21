"""Typer CLI for any2score (works standalone with LLM APIs OR driven by Antigravity)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from any2score import __version__
from any2score.agent import run_full_pipeline
from any2score.compiler import ScoreLayout, write_musicxml
from any2score.config import load_settings
from any2score.html_renderer import write_interactive_html
from any2score.llm.prompts import build_transcription_prompt, get_compact_schema_json
from any2score.musescore import MuseScoreError, export_with_musescore, get_musescore_version
from any2score.piano_arranger import PianoStyle
from any2score.schema import ScoreSpec
from any2score.sources.ingest import ingest_sources
from any2score.sources.jianpu import parse_jianpu_text
from any2score.transpose import transpose_score
from any2score.validator import validate_score

app = typer.Typer(
    name="any2score",
    help="Convert web chord charts & Jianpu (text/images/PDF) into MuseScore sheet music with melody, chords, and lyrics.",
    no_args_is_help=True,
)
console = Console()
err_console = Console(stderr=True)


@app.command()
def fetch(
    inputs: Annotated[
        list[str],
        typer.Argument(help="One or more URLs or local files (chord chart, Jianpu text/image/PDF)."),
    ],
    workdir: Annotated[
        Path,
        typer.Option("-w", "--workdir", help="Directory to store extracted bundle, images, and prompt."),
    ] = Path("work/latest"),
    kind: Annotated[
        str | None,
        typer.Option("--kind", help="Optional forced kind: web_chord, text_chord, text_jianpu, image_jianpu, pdf_jianpu."),
    ] = None,
    query: Annotated[
        str | None,
        typer.Option("--query", help="Optional song title / artist hint."),
    ] = None,
) -> None:
    """Fetch & normalize web chord charts or Jianpu files into an agent-ready workspace bundle."""
    bundle = ingest_sources(inputs=inputs, workdir=workdir, query_hint=query, force_kind=kind)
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


@app.command("parse-jianpu")
def parse_jianpu_cmd(
    input_file: Annotated[Path, typer.Argument(exists=True, help="Path to text Jianpu (.txt) file.")],
    output: Annotated[
        Path,
        typer.Option("-o", "--output", help="Output LeadSheet IR JSON path."),
    ] = Path("work/score.json"),
    octave: Annotated[
        int | None,
        typer.Option("--octave", help="Optional base octave override for Jianpu '1' (e.g., 4 or 3)."),
    ] = None,
) -> None:
    """Deterministically convert text Jianpu (with chords & lyrics) into LeadSheet IR JSON."""
    text = input_file.read_text(encoding="utf-8")
    try:
        score = parse_jianpu_text(text, default_title=input_file.stem, octave_override=octave)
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


@app.command()
def build(
    score_json: Annotated[Path, typer.Argument(exists=True, help="Path to validated LeadSheet IR JSON.")],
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
        typer.Option("--piano-style", help="Piano accompaniment pattern for piano-vocal layout."),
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
    no_strict: Annotated[bool, typer.Option("--no-strict", help="Allow compiling despite validation errors.")] = False,
) -> None:
    """Compile LeadSheet IR JSON -> Interactive HTML viewer + MusicXML + MuseScore (.mscz / .pdf / .png)."""
    try:
        raw = json.loads(score_json.read_text(encoding="utf-8"))
        score = ScoreSpec.model_validate(raw)
    except (json.JSONDecodeError, ValidationError) as exc:
        err_console.print(f"[red]Invalid LeadSheet IR JSON:[/red]\n{exc}")
        raise typer.Exit(code=1) from exc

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
def generate(
    inputs: Annotated[
        list[str],
        typer.Argument(help="URL(s) or local file(s): web chord chart, Jianpu text/image/PDF."),
    ],
    output: Annotated[
        Path,
        typer.Option("-o", "--output", help="Output path (.html or .mscz)."),
    ] = Path("out/score.html"),
    workdir: Annotated[
        Path,
        typer.Option("-w", "--workdir", help="Working directory for intermediate bundle & score.json."),
    ] = Path("work/latest"),
    provider: Annotated[
        str | None,
        typer.Option("--provider", help="LLM provider override: gemini | openai | openai-compatible | anthropic."),
    ] = None,
    model: Annotated[str | None, typer.Option("--model", help="LLM model name override.")] = None,
    base_url: Annotated[str | None, typer.Option("--base-url", help="Custom OpenAI-compatible base URL.")] = None,
    layout: Annotated[
        ScoreLayout,
        typer.Option("--layout", help="Score layout: 'lead-sheet' or 'piano-vocal'."),
    ] = "lead-sheet",
    piano_style: Annotated[
        PianoStyle,
        typer.Option("--piano-style", help="Piano accompaniment style for piano-vocal layout."),
    ] = "ballad",
    pdf: Annotated[bool, typer.Option("--pdf", help="Also export PDF.")] = False,
    png: Annotated[bool, typer.Option("--png", help="Also export PNG pages.")] = False,
    mid: Annotated[bool, typer.Option("--mid", help="Also export MIDI.")] = False,
    instructions: Annotated[
        str | None,
        typer.Option("--instructions", help="Extra instructions for the LLM arranger/transcriber."),
    ] = None,
    slash_only: Annotated[
        bool,
        typer.Option("--slash-only", help="Prefer chord-slash rhythm instead of generating melody."),
    ] = False,
    retries: Annotated[int, typer.Option("--retries", help="Max validation self-repair retries.")] = 3,
    force_llm: Annotated[
        bool,
        typer.Option("--force-llm", help="Always invoke LLM even when deterministic text Jianpu succeeds."),
    ] = False,
    xml_only: Annotated[bool, typer.Option("--xml-only", help="Skip MuseScore export and stop at .musicxml.")] = False,
) -> None:
    """Run full standalone pipeline: Web/Jianpu -> LLM Agent -> Validate/Repair -> MuseScore."""
    settings = load_settings()
    try:
        res = run_full_pipeline(
            inputs=inputs,
            output_mscz=output,
            workdir=workdir,
            settings=settings,
            provider=provider,
            model=model,
            base_url=base_url,
            layout=layout,
            piano_style=piano_style,
            export_pdf=pdf,
            export_png=png,
            export_midi=mid,
            user_instructions=instructions,
            prefer_melody=not slash_only,
            max_retries=retries,
            force_llm=force_llm,
            skip_musescore=xml_only,
        )
    except Exception as exc:
        err_console.print(f"[red]Pipeline failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    mode_str = f"LLM agent (repairs={res.repair_attempts})" if res.used_llm else "Deterministic Jianpu parser"
    console.print(
        Panel.fit(
            f"[bold green]Done![/bold green] {res.score.title}\n"
            f"Mode     : {mode_str}\n"
            f"Key/Time : {res.score.key} | {res.score.time_signature} | {res.score.tempo} BPM\n"
            f"Measures : {len(res.score.measures)}\n"
            f"IR JSON  : {res.score_json_path}\n"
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
def schema() -> None:
    """Print the LeadSheet IR (ScoreSpec) JSON Schema."""
    sys.stdout.write(get_compact_schema_json() + "\n")


@app.command()
def doctor() -> None:
    """Inspect local MuseScore 4 installation, Python runtime, and LLM provider configuration."""
    settings = load_settings()
    ms_ver = get_musescore_version(settings.musescore_bin)

    table = Table(title=f"any2score v{__version__} Environment Check")
    table.add_column("Component", style="cyan")
    table.add_column("Status")
    table.add_column("Details")

    table.add_row("Python", "[green]OK[/green]", sys.version.split()[0])
    if settings.musescore_bin and ms_ver:
        table.add_row("MuseScore CLI", "[green]OK[/green]", f"{ms_ver} ({settings.musescore_bin})")
    else:
        table.add_row(
            "MuseScore CLI",
            "[red]MISSING[/red]",
            "Install MuseScore 4 or set MUSESCORE_BIN in .env",
        )

    table.add_row(
        "Antigravity Agent Mode",
        "[green]READY[/green]",
        "Zero API keys needed — use fetch / validate / build driven by Antigravity",
    )

    provider_status = {
        "gemini": bool(settings.gemini_api_key),
        "openai": bool(settings.openai_api_key or settings.openai_base_url),
        "anthropic": bool(settings.anthropic_api_key),
    }
    for pname, ok in provider_status.items():
        badge = "[green]CONFIGURED[/green]" if ok else "[yellow]UNSET[/yellow]"
        default_tag = " (default)" if settings.provider == pname else ""
        table.add_row(f"LLM: {pname}{default_tag}", badge, "Standalone `any2score generate`")

    console.print(table)


if __name__ == "__main__":
    app()
