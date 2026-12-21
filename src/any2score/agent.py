"""Autonomous end-to-end LLM Agent pipeline with strict validation & self-repair loop."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from any2score.compiler import ScoreLayout, write_musicxml
from any2score.config import Settings
from any2score.html_renderer import write_interactive_html
from any2score.llm.client import LLMClient, create_llm_client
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
from any2score.sources.jianpu import parse_jianpu_text
from any2score.sources.models import SourceBundle
from any2score.validator import ValidationResult, validate_score


@dataclass(slots=True)
class AgentRunResult:
    bundle: SourceBundle
    score: ScoreSpec
    score_json_path: Path
    validation: ValidationResult
    html_path: Path | None
    export: ExportResult | None
    used_llm: bool
    repair_attempts: int


def extract_json_object(raw_text: str) -> str:
    """Extract a JSON object from raw LLM output (stripping markdown fences if present)."""
    text = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if fence_match:
        return fence_match.group(1).strip()

    first = text.find("{")
    last = text.rfind("}")
    if first != -1 and last != -1 and last > first:
        return text[first : last + 1]
    return text


def extract_text_block(raw_text: str) -> str:
    """Strip markdown code fences from Compact Jianpu DSL LLM output."""
    text = raw_text.strip()
    m = re.search(r"```(?:text|jianpu)?\s*(.*?)\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    return m.group(1).strip() if m else text


def generate_score_with_agent(
    bundle: SourceBundle,
    client: LLMClient,
    user_instructions: str | None = None,
    prefer_melody: bool = True,
    max_retries: int = 3,
    compact_jianpu: bool = False,
) -> tuple[ScoreSpec, ValidationResult, int]:
    """Run LLM generation + strict validation/self-repair loop until valid or retries exhausted."""
    image_paths = [Path(p) for p in bundle.all_image_paths]

    if compact_jianpu:
        prompt = build_compact_jianpu_prompt(
            bundle=bundle,
            user_instructions=user_instructions,
            prefer_melody=prefer_melody,
        )
        raw_response = client.generate(
            system_prompt=COMPACT_JIANPU_SYSTEM_PROMPT,
            user_prompt=prompt,
            image_paths=image_paths or None,
            json_mode=False,
        )
        last_dsl = extract_text_block(raw_response)
        for attempt in range(max_retries + 1):
            error_report: str | None = None
            score: ScoreSpec | None = None
            validation: ValidationResult | None = None
            try:
                score = parse_jianpu_text(last_dsl, default_title=bundle.inferred_title or "Untitled")
                validation = validate_score(score)
                if validation.is_valid:
                    return score, validation, attempt
                error_report = validation.format_report()
            except ValueError as exc:
                error_report = f"Jianpu DSL parse error: {exc}"

            if attempt == max_retries:
                if score is not None and validation is not None:
                    return score, validation, attempt
                raise ValueError(
                    f"LLM failed to produce valid Compact Jianpu DSL after {max_retries + 1} attempts.\n"
                    f"Last error:\n{error_report}"
                )
            repair_prompt = build_compact_jianpu_repair_prompt(last_dsl, error_report or "Unknown error")
            raw_repair = client.generate(
                system_prompt=COMPACT_JIANPU_SYSTEM_PROMPT,
                user_prompt=repair_prompt,
                image_paths=image_paths or None,
                json_mode=False,
            )
            last_dsl = extract_text_block(raw_repair)

    prompt = build_transcription_prompt(
        bundle=bundle,
        user_instructions=user_instructions,
        prefer_melody=prefer_melody,
    )

    raw_response = client.generate(
        system_prompt=SYSTEM_PROMPT,
        user_prompt=prompt,
        image_paths=image_paths or None,
        json_mode=True,
    )

    last_json = extract_json_object(raw_response)
    attempts = 0

    for attempt in range(max_retries + 1):
        attempts = attempt
        error_report: str | None = None
        score: ScoreSpec | None = None
        validation: ValidationResult | None = None

        try:
            data = json.loads(last_json)
            score = ScoreSpec.model_validate(data)
            validation = validate_score(score)
            if validation.is_valid:
                return score, validation, attempts
            error_report = validation.format_report()
        except json.JSONDecodeError as exc:
            error_report = f"JSON syntax error: {exc}"
        except ValidationError as exc:
            error_report = f"Pydantic schema validation error:\n{exc}"

        if attempt == max_retries:
            if score is not None and validation is not None:
                return score, validation, attempts
            raise ValueError(
                f"LLM failed to produce valid ScoreSpec JSON after {max_retries + 1} attempts.\n"
                f"Last error:\n{error_report}"
            )

        repair_prompt = build_repair_prompt(last_json, error_report or "Unknown validation error.")
        raw_repair = client.generate(
            system_prompt=SYSTEM_PROMPT,
            user_prompt=repair_prompt,
            image_paths=image_paths or None,
            json_mode=True,
        )
        last_json = extract_json_object(raw_repair)

    raise RuntimeError("Unreachable repair loop exit.")


def run_full_pipeline(
    inputs: list[str],
    output_mscz: Path,
    workdir: Path,
    settings: Settings,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    layout: ScoreLayout = "lead-sheet",
    piano_style: PianoStyle = "ballad",
    export_pdf: bool = False,
    export_png: bool = False,
    export_midi: bool = False,
    export_html: bool = True,
    user_instructions: str | None = None,
    prefer_melody: bool = True,
    max_retries: int = 3,
    force_llm: bool = False,
    skip_musescore: bool = False,
    compact_jianpu: bool = False,
) -> AgentRunResult:
    """Run complete web/Jianpu -> LLM Agent -> MusicXML -> MuseScore pipeline."""
    bundle = ingest_sources(inputs=inputs, workdir=workdir)

    used_llm = False
    repair_attempts = 0
    score: ScoreSpec | None = None
    validation: ValidationResult | None = None

    # Short-circuit if a single text Jianpu source parsed cleanly deterministically
    if (
        not force_llm
        and len(bundle.items) == 1
        and bundle.items[0].parsed_score is not None
    ):
        candidate = bundle.items[0].parsed_score
        val = validate_score(candidate)
        if val.is_valid:
            score = candidate
            validation = val

    if score is None or validation is None:
        client = create_llm_client(
            settings=settings,
            provider=provider,
            model=model,
            base_url=base_url,
        )
        score, validation, repair_attempts = generate_score_with_agent(
            bundle=bundle,
            client=client,
            user_instructions=user_instructions,
            prefer_melody=prefer_melody,
            max_retries=max_retries,
            compact_jianpu=compact_jianpu,
        )
        used_llm = True

    # Attach source URLs if not already populated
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
            + f"\nInspect draft JSON at: {score_json_path}"
        )

    musicxml_path = output_mscz.with_suffix(".musicxml")
    write_musicxml(
        score=score,
        output_path=musicxml_path,
        layout=layout,
        piano_style=piano_style,
        strict=True,
    )

    export_res: ExportResult | None = None
    mscz_target = output_mscz.with_suffix(".mscz")
    if not skip_musescore:
        export_res = export_with_musescore(
            musicxml_path=musicxml_path,
            output_mscz=mscz_target,
            export_pdf=export_pdf,
            export_png=export_png,
            export_midi=export_midi,
            musescore_bin=settings.musescore_bin,
        )

    html_out: Path | None = None
    if export_html:
        html_target = output_mscz.with_suffix(".html")
        html_out = write_interactive_html(
            score=score,
            output_path=html_target,
            mscz_path=export_res.mscz_path if export_res else None,
            strict=True,
        )

    return AgentRunResult(
        bundle=bundle,
        score=score,
        score_json_path=score_json_path,
        validation=validation,
        html_path=html_out,
        export=export_res,
        used_llm=used_llm,
        repair_attempts=repair_attempts,
    )
