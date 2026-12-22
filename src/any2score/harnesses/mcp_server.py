"""Zero-dependency Stdio JSON-RPC 2.0 MCP Server exposing any2score tools to ANY agent harness."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from any2score import __version__
from any2score.compiler import ScoreLayout, write_musicxml
from any2score.config import load_settings
from any2score.html_renderer import write_interactive_html
from any2score.library import build_library_index
from any2score.llm.prompts import COMPACT_JIANPU_SYSTEM_PROMPT, get_compact_schema_json
from any2score.musescore import export_with_musescore
from any2score.piano_arranger import PianoStyle
from any2score.schema import ScoreSpec
from any2score.sources.audio import transcribe_audio_to_score
from any2score.sources.ingest import ingest_sources
from any2score.sources.jianpu import auto_fix_beats, get_auto_fix_summary, parse_jianpu_text
from any2score.sources.score_import import DIRECT_SCORE_EXTS, import_score_file
from any2score.transpose import transpose_score
from any2score.validator import validate_score

MCP_PROTOCOL_VERSION = "2024-11-05"

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "any2score_fetch",
        "description": (
            "Ingest one or more sources (web chord chart URLs, Jianpu webpages/images/PDFs, "
            "Spotify/YouTube URLs, or local audio .wav/.mp3/.m4a files) into a normalized workspace bundle."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "inputs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "URLs or local file paths to ingest.",
                },
                "workdir": {"type": "string", "default": "work/mcp_job"},
                "separate_vocals": {"type": "boolean", "default": False},
            },
            "required": ["inputs"],
        },
    },
    {
        "name": "any2score_parse_jianpu",
        "description": (
            "Deterministically compile Compact Jianpu DSL text (with chords, lyrics, modulations, repeats) "
            "into a validated LeadSheet IR JSON file."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "jianpu_text": {"type": "string"},
                "output_json": {"type": "string", "default": "work/mcp_job/score.json"},
                "title": {"type": "string", "default": "Untitled"},
                "auto_fix_beats": {"type": "boolean", "default": False},
            },
            "required": ["jianpu_text"],
        },
    },
    {
        "name": "any2score_import_score",
        "description": (
            "Zero-LLM direct importer converting .musicxml, .xml, .mxl, .mid, or .midi files "
            "into a validated LeadSheet IR JSON."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "input_path": {"type": "string"},
                "output_json": {"type": "string", "default": "work/mcp_job/imported_score.json"},
                "title": {"type": "string"},
            },
            "required": ["input_path"],
        },
    },
    {
        "name": "any2score_transcribe_audio",
        "description": "Extract quantized melody & Chroma chord progression draft from a local audio file into LeadSheet IR JSON.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "audio_path": {"type": "string"},
                "output_json": {"type": "string", "default": "work/mcp_job/audio_score.json"},
                "bpm": {"type": "integer"},
                "key": {"type": "string"},
                "time_signature": {"type": "string", "default": "4/4"},
                "separate_vocals": {"type": "boolean", "default": False},
                "detect_chords": {"type": "boolean", "default": True},
            },
            "required": ["audio_path"],
        },
    },
    {
        "name": "any2score_validate",
        "description": "Strictly validate a LeadSheet IR JSON file (exact rational measure durations, chords, pitches, ties).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "score_json_path": {"type": "string"},
            },
            "required": ["score_json_path"],
        },
    },
    {
        "name": "any2score_build",
        "description": (
            "Compile LeadSheet IR JSON (or direct .musicxml/.xml/.mxl/.mid/.midi/.jianpu.txt) "
            "into an interactive HTML5 sheet music app (.html) plus MusicXML 4.0 and MuseScore 4 outputs (.mscz, .pdf, .png, .mid)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "score_json_path": {"type": "string", "description": "Path to .json, .musicxml, .mxl, .mid, or .jianpu.txt file."},
                "output_path": {"type": "string", "default": "out/score.html"},
                "layout": {"type": "string", "enum": ["lead-sheet", "piano-vocal"], "default": "lead-sheet"},
                "piano_style": {"type": "string", "enum": ["ballad", "arpeggio", "block", "jazz", "bossa"], "default": "ballad"},
                "transpose": {"type": "integer", "default": 0},
                "auto_fix_beats": {"type": "boolean", "default": False},
                "pdf": {"type": "boolean", "default": True},
                "png": {"type": "boolean", "default": False},
                "mid": {"type": "boolean", "default": False},
            },
            "required": ["score_json_path"],
        },
    },
    {
        "name": "any2score_library",
        "description": "Scan generated HTML scores in `out/` and rebuild the searchable Songbook Hub (`out/index.html`).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "out_dir": {"type": "string", "default": "out"},
            },
        },
    },
    {
        "name": "any2score_schema",
        "description": "Return the LeadSheet IR (`ScoreSpec`) JSON Schema and Compact Jianpu DSL syntax reference.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "format": {"type": "string", "enum": ["json", "jianpu", "both"], "default": "both"},
            },
        },
    },
]


def dispatch_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Execute one MCP tool call and return a JSON-serializable result dict."""
    if name == "any2score_fetch":
        workdir = Path(str(args.get("workdir", "work/mcp_job")))
        bundle = ingest_sources(
            inputs=[str(x) for x in args["inputs"]],
            workdir=workdir,
            separate_vocals=bool(args.get("separate_vocals", False)),
        )
        return {
            "workdir": str(workdir.resolve()),
            "summary_path": str((workdir / "source_summary.md").resolve()),
            "image_paths": bundle.all_image_paths,
            "draft_score_path": str((workdir / "draft_score.json").resolve())
            if (workdir / "draft_score.json").exists()
            else None,
            "summary_markdown": bundle.to_markdown_summary(),
        }

    if name == "any2score_parse_jianpu":
        score = parse_jianpu_text(
            str(args["jianpu_text"]),
            default_title=str(args.get("title", "Untitled")),
            auto_fix_beats_flag=bool(args.get("auto_fix_beats", False)),
        )
        out_path = Path(str(args.get("output_json", "work/mcp_job/score.json")))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(score.model_dump(exclude_none=True), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        val = validate_score(score)
        return {
            "output_json": str(out_path.resolve()),
            "valid": val.is_valid,
            "report": val.format_report(),
            "measures": len(score.measures),
            "key": score.key,
            "auto_fixed_bars": get_auto_fix_summary(score),
        }

    if name == "any2score_import_score":
        in_path = Path(str(args["input_path"])).expanduser().resolve()
        score = import_score_file(in_path, title_override=args.get("title"))
        out_path = Path(str(args.get("output_json", "work/mcp_job/imported_score.json")))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(score.model_dump(exclude_none=True), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        val = validate_score(score)
        return {
            "output_json": str(out_path.resolve()),
            "valid": val.is_valid,
            "title": score.title,
            "key": score.key,
            "time_signature": score.time_signature,
            "tempo": score.tempo,
            "measures": len(score.measures),
        }

    if name == "any2score_transcribe_audio":
        audio_path = Path(str(args["audio_path"])).expanduser().resolve()
        out_path = Path(str(args.get("output_json", "work/mcp_job/audio_score.json")))
        score, stats = transcribe_audio_to_score(
            audio_path=audio_path,
            bpm_override=args.get("bpm"),
            key_override=args.get("key"),
            time_signature=str(args.get("time_signature", "4/4")),
            separate_vocals=bool(args.get("separate_vocals", False)),
            detect_chords=bool(args.get("detect_chords", True)),
            workdir=out_path.parent,
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(score.model_dump(exclude_none=True), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        val = validate_score(score)
        return {
            "output_json": str(out_path.resolve()),
            "valid": val.is_valid,
            "stats": stats,
        }

    if name == "any2score_validate":
        p = Path(str(args["score_json_path"]))
        score = ScoreSpec.model_validate(json.loads(p.read_text(encoding="utf-8")))
        val = validate_score(score)
        return {
            "valid": val.is_valid,
            "errors": [e.format() for e in val.errors],
            "warnings": [w.format() for w in val.warnings],
            "auto_fixed_bars": get_auto_fix_summary(score),
            "report": val.format_report(),
        }

    if name == "any2score_build":
        p = Path(str(args["score_json_path"]))
        ext = p.suffix.lower()
        if ext in DIRECT_SCORE_EXTS:
            score = import_score_file(p)
        elif ext in {".txt", ".jianpu"}:
            score = parse_jianpu_text(
                p.read_text(encoding="utf-8"),
                default_title=p.stem,
                auto_fix_beats_flag=bool(args.get("auto_fix_beats", False)),
            )
        else:
            score = ScoreSpec.model_validate(json.loads(p.read_text(encoding="utf-8")))
        if bool(args.get("auto_fix_beats", False)):
            auto_fix_beats(score)
        tr = int(args.get("transpose", 0))
        if tr != 0:
            score = transpose_score(score, tr)
        out_path = Path(str(args.get("output_path", "out/score.html")))
        layout: ScoreLayout = args.get("layout", "lead-sheet")
        piano_style: PianoStyle = args.get("piano_style", "ballad")
        xml_path = out_path.with_suffix(".musicxml")
        write_musicxml(score, xml_path, layout=layout, piano_style=piano_style, strict=True)

        settings = load_settings()
        mscz_path: Path | None = None
        pdf_path: Path | None = None
        png_paths: list[str] = []
        if settings.musescore_bin:
            exp = export_with_musescore(
                musicxml_path=xml_path,
                output_mscz=out_path.with_suffix(".mscz"),
                export_pdf=bool(args.get("pdf", True)),
                export_png=bool(args.get("png", False)),
                export_midi=bool(args.get("mid", False)),
                musescore_bin=settings.musescore_bin,
            )
            mscz_path = exp.mscz_path
            pdf_path = exp.pdf_path
            png_paths = [str(x) for x in exp.png_paths]

        html_path = write_interactive_html(score, out_path.with_suffix(".html"), mscz_path=mscz_path, strict=True)
        return {
            "html_path": str(html_path.resolve()),
            "musicxml_path": str(xml_path.resolve()),
            "mscz_path": str(mscz_path.resolve()) if mscz_path else None,
            "pdf_path": str(pdf_path.resolve()) if pdf_path else None,
            "png_paths": png_paths,
            "auto_fixed_bars": get_auto_fix_summary(score),
        }

    if name == "any2score_library":
        out_dir = Path(str(args.get("out_dir", "out")))
        idx_path, entries = build_library_index(out_dir)
        return {"index_path": str(idx_path.resolve()), "song_count": len(entries)}

    if name == "any2score_schema":
        fmt = str(args.get("format", "both"))
        out: dict[str, str] = {}
        if fmt in {"json", "both"}:
            out["score_spec_json_schema"] = get_compact_schema_json()
        if fmt in {"jianpu", "both"}:
            out["compact_jianpu_dsl"] = COMPACT_JIANPU_SYSTEM_PROMPT
        return out

    raise ValueError(f"Unknown MCP tool: {name}")


def handle_mcp_request(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Handle a single JSON-RPC 2.0 MCP message (returns None for notifications)."""
    method = msg.get("method")
    req_id = msg.get("id")

    if method == "notifications/initialized" or req_id is None:
        return None

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "any2score", "version": __version__},
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOL_DEFINITIONS}}

    if method == "tools/call":
        params = msg.get("params") or {}
        tool_name = str(params.get("name", ""))
        arguments = params.get("arguments") or {}
        try:
            res = dispatch_tool_call(tool_name, arguments)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_mcp_stdio() -> None:
    """Run the JSON-RPC 2.0 MCP server over stdin/stdout (newline-delimited JSON)."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue

        reply = handle_mcp_request(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()
