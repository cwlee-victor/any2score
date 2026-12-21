"""Unified multi-source ingestion (Web chords, Jianpu text/images/PDFs/pages, Spotify/YouTube, Audio)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from urllib.parse import urlparse

import httpx

from any2score.sources.audio import AUDIO_EXTS, download_youtube_audio, ingest_audio_input
from any2score.sources.jianpu import (
    download_media_url,
    ingest_jianpu_file,
    looks_like_jianpu_text,
)
from any2score.sources.media_links import (
    fetch_jianpu_webpage,
    fetch_spotify_metadata,
    fetch_youtube_metadata,
    is_jianpu_webpage_url,
    is_spotify_url,
    is_youtube_url,
)
from any2score.sources.models import SourceBundle, SourceItem
from any2score.sources.score_import import DIRECT_SCORE_EXTS, ingest_direct_score_file
from any2score.sources.web_chord import fetch_web_chord_url, parse_chord_chart_text

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
PDF_EXTS = {".pdf"}


def _is_url(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def ingest_single_input(
    source: str,
    workdir: Path,
    force_kind: str | None = None,
    separate_vocals: bool = False,
    bpm_override: int | None = None,
    key_override: str | None = None,
) -> SourceItem:
    """Ingest one input (HTTP URL or local file path) into a normalized SourceItem."""
    images_dir = workdir / "images"
    downloads_dir = workdir / "downloads"

    if _is_url(source):
        path_lower = urlparse(source).path.lower()
        is_media_url = (
            force_kind in {"image_jianpu", "pdf_jianpu"}
            or any(path_lower.endswith(ext) for ext in IMAGE_EXTS | PDF_EXTS)
        )
        if is_media_url:
            try:
                downloaded = download_media_url(source, downloads_dir)
                return ingest_jianpu_file(downloaded, images_dir, origin_label=source)
            except (httpx.HTTPError, OSError, ValueError, RuntimeError) as exc:
                return SourceItem(
                    kind="image_jianpu",
                    origin=source,
                    warnings=[f"Failed to download media URL: {exc}"],
                )

        if force_kind is None and is_spotify_url(source):
            return fetch_spotify_metadata(source)

        if force_kind == "audio" or (force_kind is None and is_youtube_url(source)):
            meta_item = fetch_youtube_metadata(source)
            if shutil.which("yt-dlp"):
                try:
                    audio_file = download_youtube_audio(source, downloads_dir)
                    audio_item = ingest_audio_input(
                        audio_file,
                        workdir=workdir,
                        origin_label=source,
                        title=meta_item.title,
                        bpm_override=bpm_override,
                        key_override=key_override,
                        separate_vocals=separate_vocals,
                    )
                    audio_item.artist = meta_item.artist
                    return audio_item
                except (RuntimeError, OSError, ValueError) as exc:
                    meta_item.warnings.append(f"YouTube audio extraction skipped: {exc}")
            else:
                meta_item.warnings.append(
                    "yt-dlp not installed; fetched YouTube metadata only. "
                    "Install `brew install yt-dlp ffmpeg` to automatically extract melody from YouTube audio."
                )
            return meta_item

        if force_kind is None and is_jianpu_webpage_url(source):
            return fetch_jianpu_webpage(source, images_dir=images_dir, downloads_dir=downloads_dir)

        return fetch_web_chord_url(source)

    file_path = Path(source).expanduser().resolve()
    if not file_path.exists():
        raise FileNotFoundError(f"Input file not found: {file_path}")

    suffix = file_path.suffix.lower()
    if suffix in AUDIO_EXTS or force_kind == "audio":
        return ingest_audio_input(
            file_path,
            workdir=workdir,
            bpm_override=bpm_override,
            key_override=key_override,
            separate_vocals=separate_vocals,
        )

    if suffix in DIRECT_SCORE_EXTS or force_kind in {"musicxml", "midi"}:
        return ingest_direct_score_file(file_path)

    if suffix in IMAGE_EXTS | PDF_EXTS or force_kind in {"image_jianpu", "pdf_jianpu"}:
        return ingest_jianpu_file(file_path, images_dir)

    raw_text = file_path.read_text(encoding="utf-8")
    if force_kind == "text_jianpu" or (force_kind is None and looks_like_jianpu_text(raw_text)):
        return ingest_jianpu_file(file_path, images_dir)

    return parse_chord_chart_text(raw_text, origin=str(file_path), kind="text_chord")


def ingest_sources(
    inputs: list[str],
    workdir: Path,
    query_hint: str | None = None,
    force_kind: str | None = None,
    separate_vocals: bool = False,
    bpm_override: int | None = None,
    key_override: str | None = None,
) -> SourceBundle:
    """Ingest one or more inputs into a SourceBundle and save artifacts in workdir."""
    workdir.mkdir(parents=True, exist_ok=True)
    items = [
        ingest_single_input(
            src,
            workdir=workdir,
            force_kind=force_kind,
            separate_vocals=separate_vocals,
            bpm_override=bpm_override,
            key_override=key_override,
        )
        for src in inputs
    ]
    bundle = SourceBundle(query_hint=query_hint, items=items)

    # Save structured JSON + human/agent-readable Markdown briefing
    (workdir / "bundle.json").write_text(
        bundle.model_dump_json(indent=2),
        encoding="utf-8",
    )
    (workdir / "source_summary.md").write_text(
        bundle.to_markdown_summary(),
        encoding="utf-8",
    )

    # If a deterministic Jianpu or Audio score draft was parsed, save draft_score.json
    for item in items:
        if item.parsed_score is not None:
            (workdir / "draft_score.json").write_text(
                json.dumps(item.parsed_score.model_dump(exclude_none=True), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            break

    return bundle
