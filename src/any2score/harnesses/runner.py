"""Harness-agnostic transcription & validation repair runner."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from any2score.agent import extract_json_object, extract_text_block
from any2score.compiler import ScoreLayout, write_musicxml
from any2score.config import Settings
from any2score.harnesses.adapters import create_harness
from any2score.harnesses.base import AgentHarness, HarnessRequest
from any2score.html_renderer import write_interactive_html
from any2score.llm.prompts import (
    COMPACT_JIANPU_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    build_compact_jianpu_prompt,
    build_compact_jianpu_repair_prompt,
    build_repair_prompt,
    build_transcription_prompt,
)
from any2score.musescore import ExportResult, export_with_musescore
from any2score.piano_arranger import PianoStyle
from any2score.schema import ScoreSpec
from any2score.sources.ingest import ingest_sources
from any2score.sources.jianpu import auto_fix_beats, parse_jianpu_text
from any2score.sources.models import SourceBundle
from any2score.validator import ValidationResult, validate_score


@dataclass(slots=True)
class HarnessRunResult:
    harness_name: str
    fallback_used: bool
    bundle: SourceBundle
    score: ScoreSpec
    score_json_path: Path
    validation: ValidationResult
    html_path: Path | None
    export: ExportResult | None
    repair_attempts: int


def generate_score_via_harness(
    bundle: SourceBundle,
    harness: AgentHarness,
    workdir: Path,
    user_instructions: str | None = None,
    prefer_melody: bool = True,
    compact_jianpu: bool = False,
    max_retries: int = 3,
    auto_fix_beats_flag: bool = False,
) -> tuple[ScoreSpec, ValidationResult, int, str, bool]:
    """Drive any AgentHarness through generation + strict validation/self-repair loop."""
    image_paths = [Path(p) for p in bundle.all_image_paths]
    target_json = workdir / "score.json"

    system_prompt = COMPACT_JIANPU_SYSTEM_PROMPT if compact_jianpu else SYSTEM_PROMPT
    initial_user_prompt = (
        build_compact_jianpu_prompt(bundle, user_instructions=user_instructions, prefer_melody=prefer_melody)
        if compact_jianpu
        else build_transcription_prompt(bundle, user_instructions=user_instructions, prefer_melody=prefer_melody)
    )
    user_prompt = initial_user_prompt

    last_payload = ""
    used_harness_name = harness.name
    fallback_used = False

    for attempt in range(max_retries + 1):
        # Remove stale score.json before requesting a new attempt so we detect fresh writes cleanly
        if target_json.exists():
            target_json.unlink()

        resp = harness.run_turn(
            HarnessRequest(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                workdir=workdir,
                image_paths=image_paths,
                json_mode=not compact_jianpu,
                expected_output_path=None if compact_jianpu else target_json,
            )
        )
        used_harness_name = resp.harness_name
        fallback_used = fallback_used or resp.fallback_used

        error_report: str | None = None
        score: ScoreSpec | None = None
        validation: ValidationResult | None = None

        if compact_jianpu:
            last_payload = extract_text_block(resp.raw_text)
            try:
                score = parse_jianpu_text(
                    last_payload,
                    default_title=bundle.inferred_title or "Untitled",
                    auto_fix_beats_flag=auto_fix_beats_flag,
                )
                validation = validate_score(score)
                if validation.is_valid:
                    return score, validation, attempt, used_harness_name, fallback_used
                error_report = validation.format_report()
            except ValueError as exc:
                error_report = f"Compact Jianpu DSL parse error: {exc}"
        else:
            if target_json.exists():
                last_payload = target_json.read_text(encoding="utf-8")
            else:
                last_payload = extract_json_object(resp.raw_text)
            try:
                data = json.loads(last_payload)
                score = ScoreSpec.model_validate(data)
                if auto_fix_beats_flag:
                    auto_fix_beats(score)
                validation = validate_score(score)
                if validation.is_valid:
                    return score, validation, attempt, used_harness_name, fallback_used
                error_report = validation.format_report()
            except json.JSONDecodeError as exc:
                error_report = f"JSON syntax error: {exc}"
            except ValidationError as exc:
                error_report = f"Pydantic schema validation error:\n{exc}"

        if attempt == max_retries:
            if score is not None and validation is not None:
                return score, validation, attempt, used_harness_name, fallback_used
            raise ValueError(
                f"Harness '{used_harness_name}' failed to produce a valid score after {max_retries + 1} attempts.\n"
                f"Last error:\n{error_report}"
            )

        if len(last_payload.strip()) < 20:
            # Do not lose the source bundle if the previous attempt was empty or truncated in thinking
            user_prompt = (
                initial_user_prompt
                + "\n\nIMPORTANT: Your previous attempt produced empty/truncated output "
                + f"({error_report or 'empty output'}). Keep reasoning brief and output the complete score directly."
            )
        else:
            user_prompt = (
                build_compact_jianpu_repair_prompt(last_payload, error_report or "Unknown validation error.")
                if compact_jianpu
                else build_repair_prompt(last_payload, error_report or "Unknown validation error.")
            )

    raise RuntimeError("Unreachable harness repair loop exit.")


def run_with_harness(
    inputs: list[str],
    output_path: Path,
    workdir: Path,
    settings: Settings,
    harness_name: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    harness_cmd: str | None = None,
    layout: ScoreLayout = "lead-sheet",
    piano_style: PianoStyle = "ballad",
    export_html: bool = True,
    export_mscz: bool = True,
    export_pdf: bool = False,
    export_png: bool = False,
    export_midi: bool = False,
    user_instructions: str | None = None,
    prefer_melody: bool = True,
    compact_jianpu: bool = False,
    max_retries: int = 3,
    auto_fix_beats_flag: bool = False,
    force_agent: bool = False,
    separate_vocals: bool = False,
    bpm_override: int | None = None,
    key_override: str | None = None,
) -> HarnessRunResult:
    """Full end-to-end pipeline driven by any selected AgentHarness (default: Pi Agent)."""
    bundle = ingest_sources(
        inputs=inputs,
        workdir=workdir,
        separate_vocals=separate_vocals,
        bpm_override=bpm_override,
        key_override=key_override,
    )

    score: ScoreSpec | None = None
    validation: ValidationResult | None = None
    repair_attempts = 0
    used_harness_name = "deterministic"
    fallback_used = False

    if (
        not force_agent
        and len(bundle.items) == 1
        and bundle.items[0].parsed_score is not None
    ):
        cand = bundle.items[0].parsed_score
        val = validate_score(cand)
        if val.is_valid:
            score = cand
            validation = val

    if score is None or validation is None:
        harness = create_harness(
            name=harness_name,
            settings=settings,
            provider=provider,
            model=model,
            base_url=base_url,
            harness_cmd=harness_cmd,
        )
        score, validation, repair_attempts, used_harness_name, fallback_used = generate_score_via_harness(
            bundle=bundle,
            harness=harness,
            workdir=workdir,
            user_instructions=user_instructions,
            prefer_melody=prefer_melody,
            compact_jianpu=compact_jianpu,
            max_retries=max_retries,
            auto_fix_beats_flag=auto_fix_beats_flag,
        )

    if not score.source_urls:
        score.source_urls = [item.origin for item in bundle.items if item.origin.startswith("http")]

    score_json_path = workdir / "score.json"
    score_json_path.write_text(
        json.dumps(score.model_dump(exclude_none=True), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    if not validation.is_valid:
        raise ValueError(
            "Generated score still contains validation errors after repairs:\n"
            + validation.format_report()
        )

    musicxml_path = output_path.with_suffix(".musicxml")
    write_musicxml(score=score, output_path=musicxml_path, layout=layout, piano_style=piano_style, strict=True)

    export_res: ExportResult | None = None
    if (export_mscz or export_pdf or export_png or export_midi) and settings.musescore_bin:
        export_res = export_with_musescore(
            musicxml_path=musicxml_path,
            output_mscz=output_path.with_suffix(".mscz") if export_mscz else None,
            export_pdf=export_pdf,
            export_png=export_png,
            export_midi=export_midi,
            musescore_bin=settings.musescore_bin,
        )

    html_out: Path | None = None
    if export_html:
        html_out = write_interactive_html(
            score=score,
            output_path=output_path.with_suffix(".html"),
            mscz_path=export_res.mscz_path if export_res else None,
            strict=True,
        )

    return HarnessRunResult(
        harness_name=used_harness_name,
        fallback_used=fallback_used,
        bundle=bundle,
        score=score,
        score_json_path=score_json_path,
        validation=validation,
        html_path=html_out,
        export=export_res,
        repair_attempts=repair_attempts,
    )
