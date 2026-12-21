"""Metadata & URL resolvers for Spotify, YouTube, and Jianpu sheet-music webpages."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from any2score.sources.models import SourceItem
from any2score.sources.web_chord import DEFAULT_HEADERS

JIANPU_PAGE_HOSTS = (
    "everyonepiano.com",
    "everyonepiano.cn",
    "pu13.com",
    "jianpu.cn",
    "poppiano.org",
    "easypiano.hk",
    "fysongs.com",
    "gangqinpu.com",
)


def is_spotify_url(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return "open.spotify.com" in host or host == "spotify.link"


def is_youtube_url(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return any(h in host for h in ("youtube.com", "youtu.be", "music.youtube.com"))


def is_jianpu_webpage_url(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return any(h in host for h in JIANPU_PAGE_HOSTS)


def fetch_spotify_metadata(url: str, timeout: float = 15.0) -> SourceItem:
    """Resolve a Spotify track URL into clean title/artist/album metadata via public oEmbed."""
    title: str | None = None
    artist: str | None = None
    album_desc: str | None = None
    warnings: list[str] = []

    try:
        with httpx.Client(headers=DEFAULT_HEADERS, follow_redirects=True, timeout=timeout) as client:
            oe = client.get("https://open.spotify.com/oembed", params={"url": url})
            if oe.status_code == 200:
                data = oe.json()
                title = data.get("title") or None

            page = client.get(url)
            if page.status_code == 200:
                soup = BeautifulSoup(page.text, "html.parser")
                og_title = soup.find("meta", property="og:title")
                if og_title and og_title.get("content") and not title:
                    title = str(og_title["content"]).strip()
                og_desc = soup.find("meta", property="og:description")
                if og_desc and og_desc.get("content"):
                    album_desc = str(og_desc["content"]).strip()
                    parts = [p.strip() for p in album_desc.split("·") if p.strip()]
                    if parts:
                        artist = parts[0]
                mus = soup.find("meta", attrs={"name": "music:musician_description"})
                if mus and mus.get("content") and not artist:
                    artist = str(mus["content"]).strip()
    except httpx.HTTPError as exc:
        warnings.append(f"Spotify metadata fetch failed: {exc}")

    warnings.append(
        "Spotify URLs provide track metadata only (DRM audio is not downloaded). "
        "Combine with a web chord chart, Jianpu sheet, or local audio file for full transcription."
    )
    summary_lines = [
        f"Spotify Track: {title or 'Unknown'}",
        f"Artist: {artist or 'Unknown'}",
        f"Details: {album_desc or '-'}",
        f"URL: {url}",
    ]
    return SourceItem(
        kind="web_chord",
        origin=url,
        title=title,
        artist=artist,
        raw_text="\n".join(summary_lines),
        warnings=warnings,
    )


def fetch_youtube_metadata(url: str, timeout: float = 15.0) -> SourceItem:
    """Resolve a YouTube URL into title/channel metadata via public YouTube oEmbed."""
    title: str | None = None
    artist: str | None = None
    warnings: list[str] = []

    try:
        with httpx.Client(headers=DEFAULT_HEADERS, follow_redirects=True, timeout=timeout) as client:
            oe = client.get(
                "https://www.youtube.com/oembed",
                params={"url": url, "format": "json"},
            )
            if oe.status_code == 200:
                data = oe.json()
                title = data.get("title") or None
                artist = data.get("author_name") or None
            else:
                warnings.append(f"YouTube oEmbed returned HTTP {oe.status_code}.")
    except httpx.HTTPError as exc:
        warnings.append(f"YouTube metadata fetch failed: {exc}")

    return SourceItem(
        kind="audio",
        origin=url,
        title=title,
        artist=artist,
        raw_text=f"YouTube Video: {title or 'Unknown'}\nChannel: {artist or 'Unknown'}\nURL: {url}",
        warnings=warnings,
    )


def discover_jianpu_sheet_images(html_text: str, base_url: str) -> list[str]:
    """Extract deduplicated Jianpu/sheet-music image URLs from a Jianpu site HTML page."""
    soup = BeautifulSoup(html_text, "html.parser")
    host = urlparse(base_url).netloc.lower()
    urls: list[str] = []
    seen: set[str] = set()

    for img in soup.find_all("img"):
        raw_src = (
            img.get("data-original")
            or img.get("data-src")
            or img.get("data-lazy-src")
            or img.get("src")
            or ""
        )
        src = str(raw_src).strip()
        if not src or src.startswith("data:"):
            continue
        full = urljoin(base_url, src)
        low = full.lower()
        # Exclude obvious UI icons, avatars, logos, ads
        if any(bad in low for bad in ("logo", "avatar", "user.png", "icon", "qr", "banner", "ad_", "ads/", "wechat")):
            continue
        if not any(ext in low for ext in (".png", ".jpg", ".jpeg", ".gif", ".webp")):
            continue

        matched = False
        if "everyonepiano" in host:
            # Prefer Jianpu (-j-b-) or full sheet images under /pianomusic/
            matched = "/pianomusic/" in low
        elif "pu13.com" in host:
            matched = "/uploadfile/" in low or "/uploads/" in low
        elif "jianpu.cn" in host:
            matched = "/img/" in low or "/pu/" in low
        elif "poppiano.org" in host:
            matched = "/sheetjpg/" in low or "/sheet/" in low
        elif "easypiano.hk" in host:
            matched = "/wp-content/uploads/" in low
        else:
            matched = any(k in low for k in ("jianpu", "sheet", "score", "pu", "upload", "music"))

        if matched and full not in seen:
            seen.add(full)
            urls.append(full)

    # For EveryonePiano, prefer numbered Jianpu pages (-j-b-) over thumbnails (-j-s-) when both appear
    if "everyonepiano" in host:
        big = [u for u in urls if "-j-b-" in u.lower()]
        if big:
            return big
    return urls


def fetch_jianpu_webpage(
    url: str,
    images_dir: Path,
    downloads_dir: Path,
    max_pages: int = 12,
    timeout: float = 20.0,
) -> SourceItem:
    """Fetch a Jianpu webpage (EveryonePiano, pu13, jianpu.cn, EasyPiano.hk, poppiano) and download its sheet images."""
    from any2score.sources.jianpu import download_media_url, prepare_jianpu_image

    try:
        with httpx.Client(headers=DEFAULT_HEADERS, follow_redirects=True, timeout=timeout) as client:
            resp = client.get(url)
            resp.raise_for_status()
            html_text = resp.text
            final_url = str(resp.url)
    except httpx.HTTPError as exc:
        return SourceItem(
            kind="image_jianpu",
            origin=url,
            warnings=[f"Failed to fetch Jianpu webpage: {exc}"],
        )

    soup = BeautifulSoup(html_text, "html.parser")
    page_title = soup.title.get_text(strip=True) if soup.title else None
    clean_title = re.split(r"\s*[-|_–—]\s*", page_title)[0].strip() if page_title else None

    img_urls = discover_jianpu_sheet_images(html_text, final_url)[:max_pages]
    saved_images: list[str] = []
    warnings: list[str] = []

    if not img_urls:
        warnings.append("No Jianpu sheet images were automatically detected on this webpage.")
    else:
        for idx, img_url in enumerate(img_urls, start=1):
            try:
                dl = download_media_url(img_url, downloads_dir)
                # Ensure unique filename across multi-page sheets
                renamed = dl.parent / f"sheet_{idx:02d}_{dl.name}"
                if dl != renamed:
                    dl.replace(renamed)
                    dl = renamed
                png = prepare_jianpu_image(dl, images_dir)
                saved_images.append(str(png.resolve()))
            except (httpx.HTTPError, OSError, ValueError) as exc:
                warnings.append(f"Skipped sheet image {img_url}: {exc}")

    return SourceItem(
        kind="image_jianpu",
        origin=url,
        title=clean_title,
        image_paths=saved_images,
        warnings=warnings,
    )
