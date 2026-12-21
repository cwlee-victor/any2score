"""Web & text chord chart fetcher and parser (ChordPro, UG, 91pu/Chord4/U-FRET, chords-over-lyrics)."""

from __future__ import annotations

import html
import json
import re
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup, Tag

from any2score.sources.models import ChordLyricLine, SourceItem
from any2score.theory import normalize_accidentals, parse_chord

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7,ja;q=0.6",
}

_SECTION_RE = re.compile(
    r"^\s*(?:\[|【|\{c:|\{comment:)?\s*"
    r"(Intro|Verse(?:\s*\d+)?|Pre-?Chorus(?:\s*\d+)?|Chorus(?:\s*\d+)?|"
    r"Bridge(?:\s*\d+)?|Interlude|Solo|Outro|Ending|Coda|Hook|Tag|"
    r"前奏|主歌(?:\s*[A-Za-z0-9一二三四]*)?|導歌|預副歌|副歌(?:\s*[A-Za-z0-9一二三四]*)?|"
    r"間奏|橋段|尾奏|A段|B段|C段)"
    r"\s*(?:\]|】|\})?\s*:?\s*$",
    flags=re.IGNORECASE,
)

_CHORDPRO_META_RE = re.compile(r"^\{(title|t|subtitle|st|artist|a|key|capo|tempo|time)\s*:\s*(.+?)\}\s*$", re.IGNORECASE)
_PLAIN_META_LINE_RE = re.compile(
    r"^(?:Title|歌名|曲名|Artist|歌手|演唱|詞曲|Key|原調|調性|Play|Capo|移調夾|BPM|Tempo|速度|Time|拍號)\s*[:：=]\s*.+$",
    re.IGNORECASE,
)
_INLINE_BRACKET_RE = re.compile(r"\[([^\[\]]+)\]")


def _is_valid_chord_token(token: str) -> bool:
    t = token.strip("()|,;:.")
    if not t:
        return False
    # Reject bare lowercase words like "a" or "am" (lowercase 'a' unless "Am" capitalized)
    if not t[0].isupper() and t.upper() not in {"N.C.", "NC"}:
        return False
    # Reject common English words that start with A-G like "And", "Are", "Be", "Can", "Do", "Go"
    if len(t) >= 2 and t[1:].isalpha() and t[1:] not in {"m", "min", "maj", "dim", "aug", "sus", "add", "M"}:
        return False
    try:
        parse_chord(t)
        return True
    except ValueError:
        return False


def is_chord_line(line: str) -> bool:
    """Heuristically decide whether a line consists primarily of chord symbols."""
    stripped = line.strip()
    if not stripped:
        return False
    # Lines with CJK characters are lyric lines (unless inline bracket format, handled separately)
    if re.search(r"[\u4e00-\u9fff\u3040-\u30ff]", stripped):
        return False

    tokens = [tok for tok in re.split(r"\s+", stripped) if tok]
    if not tokens:
        return False

    chord_count = 0
    ignored = 0
    for tok in tokens:
        clean_tok = tok.strip("()[]")
        if clean_tok in {"|", "||", "/", "-", "x2", "x3", "x4", "X2", "X4", ":", ":|", "|:"}:
            ignored += 1
            continue
        if _is_valid_chord_token(clean_tok):
            chord_count += 1

    effective = len(tokens) - ignored
    if chord_count == 0 or effective <= 0:
        return False
    return (chord_count / effective) >= 0.70


def _merge_chord_over_lyric(chord_line: str, lyric_line: str) -> ChordLyricLine:
    """Merge a chord-only line with the lyric line directly below it into inline [Chord] text."""
    # Find (column_index, chord_symbol) pairs
    chord_spans: list[tuple[int, str]] = []
    for m in re.finditer(r"\S+", chord_line):
        tok = m.group(0).strip("()|")
        if _is_valid_chord_token(tok):
            chord_spans.append((m.start(), parse_chord(tok).canonical))

    if not chord_spans:
        return ChordLyricLine(inline_text=lyric_line.strip(), chords=[], lyrics=lyric_line.strip())

    # Map display column (CJK chars are width ~2 in monospace chord sheets) to string index
    col_to_char_idx: list[int] = []
    for idx, ch in enumerate(lyric_line):
        width = 2 if ord(ch) > 0x2E7F else 1
        for _ in range(width):
            col_to_char_idx.append(idx)

    insertions: dict[int, list[str]] = {}
    max_idx = len(lyric_line)
    for col, sym in chord_spans:
        if col < len(col_to_char_idx):
            char_idx = col_to_char_idx[col]
        else:
            char_idx = max_idx
        insertions.setdefault(char_idx, []).append(sym)

    out_parts: list[str] = []
    for idx in range(len(lyric_line) + 1):
        if idx in insertions:
            for sym in insertions[idx]:
                out_parts.append(f"[{sym}]")
        if idx < len(lyric_line):
            out_parts.append(lyric_line[idx])

    inline = "".join(out_parts).strip()
    chords = [sym for _, sym in chord_spans]
    return ChordLyricLine(inline_text=inline, chords=chords, lyrics=lyric_line.strip())


def _extract_metadata_from_lines(lines: list[str]) -> dict[str, str | int | None]:
    meta: dict[str, str | int | None] = {
        "title": None,
        "artist": None,
        "key": None,
        "capo": None,
        "tempo": None,
        "time_signature": None,
    }
    for line in lines[:25]:
        s = line.strip()
        if not s:
            continue
        cm = _CHORDPRO_META_RE.match(s)
        if cm:
            k = cm.group(1).lower()
            v = cm.group(2).strip()
            if k in {"title", "t"}:
                meta["title"] = v
            elif k in {"artist", "a", "subtitle", "st"} and not meta["artist"]:
                meta["artist"] = v
            elif k == "key":
                meta["key"] = v
            elif k == "capo":
                m_num = re.search(r"\d+", v)
                if m_num:
                    meta["capo"] = int(m_num.group(0))
            elif k == "tempo":
                m_num = re.search(r"\d+", v)
                if m_num:
                    meta["tempo"] = int(m_num.group(0))
            elif k == "time":
                meta["time_signature"] = v
            continue

        # Key / Capo / BPM / Artist patterns in C-pop / Western plain text headers
        km = re.search(r"(?:^|\s)(?:Key|原調|調性|Play)\s*[:：=]?\s*([A-G][#b♯♭]?m?)\b", s, re.IGNORECASE)
        if km and not meta["key"]:
            meta["key"] = normalize_accidentals(km.group(1))
        capo_m = re.search(r"(?:Capo|移調夾)\s*[:：=]?\s*(\d+)", s, re.IGNORECASE)
        if capo_m and meta["capo"] is None:
            meta["capo"] = int(capo_m.group(1))
        bpm_m = re.search(r"(?:BPM|Tempo|速度)\s*[:：=]?\s*(\d{2,3})", s, re.IGNORECASE)
        if bpm_m and meta["tempo"] is None:
            meta["tempo"] = int(bpm_m.group(1))
        ts_m = re.search(r"(?:Time|拍號)\s*[:：=]?\s*(\d+/\d+)", s, re.IGNORECASE)
        if ts_m and not meta["time_signature"]:
            meta["time_signature"] = ts_m.group(1)
        title_m = re.match(r"^(?:Title|歌名|曲名)\s*[:：]\s*(.+)$", s, re.IGNORECASE)
        if title_m and not meta["title"]:
            meta["title"] = title_m.group(1).strip()
        art_m = re.match(r"^(?:Artist|歌手|演唱|詞曲)\s*[:：]\s*(.+)$", s, re.IGNORECASE)
        if art_m and not meta["artist"]:
            meta["artist"] = art_m.group(1).strip()

    return meta


def parse_chord_chart_text(text: str, origin: str = "inline_text", kind: str = "text_chord") -> SourceItem:
    """Parse ChordPro, inline-bracket chords, or chords-over-lyrics text into a SourceItem."""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    # Convert Ultimate Guitar [ch]Am7[/ch] tags to [Am7]
    cleaned = re.sub(r"\[ch\](.*?)\[/ch\]", r"[\1]", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\[/?tab\]", "", cleaned, flags=re.IGNORECASE)

    lines = cleaned.split("\n")
    meta = _extract_metadata_from_lines(lines)

    chord_lines: list[ChordLyricLine] = []
    current_section: str | None = None
    i = 0
    while i < len(lines):
        raw_line = lines[i]
        stripped = raw_line.strip()
        if not stripped:
            i += 1
            continue

        # Skip pure ChordPro metadata directives or plain-text header lines
        if _CHORDPRO_META_RE.match(stripped) or (i < 15 and _PLAIN_META_LINE_RE.match(stripped)):
            i += 1
            continue
        if stripped.lower() in {"{soc}", "{start_of_chorus}"}:
            current_section = "Chorus"
            i += 1
            continue
        if stripped.lower() in {"{eoc}", "{end_of_chorus}", "{sov}", "{eov}"}:
            i += 1
            continue

        # Section headers
        sm = _SECTION_RE.match(stripped)
        if sm:
            current_section = sm.group(1).strip()
            i += 1
            continue

        # Inline bracket format: e.g. "[C]故事的小黃[G]花"
        bracket_tokens = _INLINE_BRACKET_RE.findall(stripped)
        valid_inline_chords = [
            parse_chord(tok).canonical for tok in bracket_tokens if _is_valid_chord_token(tok)
        ]
        if valid_inline_chords:
            lyrics_only = _INLINE_BRACKET_RE.sub("", stripped).strip()
            chord_lines.append(
                ChordLyricLine(
                    section=current_section,
                    inline_text=stripped,
                    chords=valid_inline_chords,
                    lyrics=lyrics_only,
                )
            )
            i += 1
            continue

        # Chords-over-lyrics format
        if is_chord_line(raw_line):
            # Look ahead to next non-empty line
            if i + 1 < len(lines):
                nxt = lines[i + 1]
                nxt_s = nxt.strip()
                if nxt_s and not is_chord_line(nxt) and not _SECTION_RE.match(nxt_s) and not _CHORDPRO_META_RE.match(nxt_s):
                    merged = _merge_chord_over_lyric(raw_line, nxt)
                    merged.section = current_section
                    chord_lines.append(merged)
                    i += 2
                    continue
            # Instrumental chord-only bar line (Intro / Interlude / Solo)
            chords = [
                parse_chord(tok.strip("()|")).canonical
                for tok in re.split(r"\s+", stripped)
                if _is_valid_chord_token(tok.strip("()|"))
            ]
            chord_lines.append(
                ChordLyricLine(
                    section=current_section,
                    inline_text=" ".join(f"[{c}]" for c in chords),
                    chords=chords,
                    lyrics="",
                )
            )
            i += 1
            continue

        # Plain lyric line (no chords on this line)
        chord_lines.append(
            ChordLyricLine(
                section=current_section,
                inline_text=stripped,
                chords=[],
                lyrics=stripped,
            )
        )
        i += 1

    return SourceItem(
        kind="web_chord" if kind == "web_chord" else "text_chord",
        origin=origin,
        title=meta["title"] if isinstance(meta["title"], str) else None,
        artist=meta["artist"] if isinstance(meta["artist"], str) else None,
        key=meta["key"] if isinstance(meta["key"], str) else None,
        capo=meta["capo"] if isinstance(meta["capo"], int) else None,
        tempo=meta["tempo"] if isinstance(meta["tempo"], int) else None,
        time_signature=meta["time_signature"] if isinstance(meta["time_signature"], str) else None,
        raw_text=cleaned.strip(),
        chord_lines=chord_lines,
    )


def _extract_ultimate_guitar(soup: BeautifulSoup, url: str) -> SourceItem | None:
    """Extract structured tab data from Ultimate Guitar's embedded js-store JSON."""
    store_div = soup.find("div", class_="js-store")
    if not store_div or not isinstance(store_div, Tag):
        return None
    raw_json = store_div.get("data-content")
    if not isinstance(raw_json, str):
        return None
    try:
        data = json.loads(html.unescape(raw_json))
        page_data = data["store"]["page"]["data"]
        tab = page_data.get("tab", {})
        tab_view = page_data.get("tab_view", {})
        content = tab_view.get("wiki_tab", {}).get("content", "")
        if not content:
            return None
        item = parse_chord_chart_text(content, origin=url, kind="web_chord")
        item.title = tab.get("song_name") or item.title
        item.artist = tab.get("artist_name") or item.artist
        if tab.get("tonality_name"):
            item.key = normalize_accidentals(str(tab["tonality_name"]))
        meta = tab_view.get("meta") or {}
        if isinstance(meta, dict) and meta.get("capo"):
            try:
                item.capo = int(meta["capo"])
            except (TypeError, ValueError):
                pass
        return item
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def _convert_ruby_and_chord_spans(container: Tag) -> str:
    """Convert U-FRET <ruby> and 91pu/Chord4 chord <span> markup into inline [Chord] text."""
    # Clone via parsing string so we don't mutate caller DOM unexpectedly
    frag = BeautifulSoup(str(container), "html.parser")

    # Convert <ruby> lyric + <rt> chord -> [chord]lyric
    for ruby in frag.find_all("ruby"):
        rt = ruby.find("rt")
        if rt:
            chord_txt = rt.get_text(strip=True)
            rt.decompose()
            base_txt = ruby.get_text()
            if chord_txt and _is_valid_chord_token(chord_txt):
                ruby.replace_with(f"[{parse_chord(chord_txt).canonical}]{base_txt}")
            else:
                ruby.replace_with(base_txt)

    # Convert explicit chord spans like <span class="tf">Am7</span> or <span class="chord">G</span>
    chord_class_hints = ("chord", "tf", "tone", "ch", "c_chord")
    for span in frag.find_all(["span", "b", "strong", "a"]):
        classes = " ".join(span.get("class") or []).lower()
        if any(h in classes for h in chord_class_hints):
            txt = span.get_text(strip=True)
            if txt and _is_valid_chord_token(txt):
                span.replace_with(f"[{parse_chord(txt).canonical}]")

    for br in frag.find_all("br"):
        br.replace_with("\n")

    # Preserve block line breaks cleanly
    lines: list[str] = []
    raw = frag.get_text("\n")
    for line in raw.splitlines():
        if line.strip():
            lines.append(line.rstrip())
    return "\n".join(lines)


def _extract_generic_chord_html(soup: BeautifulSoup, url: str) -> SourceItem:
    """Extract chord chart content from general web pages (91pu, Chord4, GuitarPu, U-FRET, blogs)."""
    page_title = soup.title.get_text(strip=True) if soup.title else None

    for junk in soup.find_all(["script", "style", "noscript", "nav", "footer", "aside", "iframe"]):
        junk.decompose()

    # Check best candidate containers first (<pre>, chord-sheet divs, <article>, <main>)
    candidates: list[tuple[int, str]] = []
    for pre in soup.find_all("pre"):
        txt = pre.get_text()
        if len(txt.strip()) >= 40:
            parsed_try = parse_chord_chart_text(txt, origin=url, kind="web_chord")
            chord_total = sum(len(cl.chords) for cl in parsed_try.chord_lines)
            candidates.append((chord_total * 10 + len(parsed_try.chord_lines), txt))

    selector_hints = [
        "div.tone_z", "div#tone_z", "div.chord-sheet", "div.chord_content",
        "div.lyric", "div#my_chord_data", "div.song-content", "article", "main",
    ]
    for sel in selector_hints:
        for el in soup.select(sel):
            converted = _convert_ruby_and_chord_spans(el)
            if len(converted.strip()) >= 40:
                parsed_try = parse_chord_chart_text(converted, origin=url, kind="web_chord")
                chord_total = sum(len(cl.chords) for cl in parsed_try.chord_lines)
                candidates.append((chord_total * 10 + len(parsed_try.chord_lines), converted))

    if candidates:
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        best_text = candidates[0][1]
    else:
        body = soup.body or soup
        best_text = _convert_ruby_and_chord_spans(body)

    item = parse_chord_chart_text(best_text, origin=url, kind="web_chord")
    if not item.title and page_title:
        # Clean common site suffixes like " - 91譜", " | Ultimate Guitar"
        item.title = re.split(r"\s*[-|–—_]\s*", page_title)[0].strip()

    total_chords = sum(len(cl.chords) for cl in item.chord_lines)
    if total_chords == 0:
        item.warnings.append(
            "No chord symbols were automatically detected on this page. "
            "The site may render chords dynamically via JavaScript (e.g., 91譜 canvas/JS). "
            "Tip: copy-paste the chord sheet into a local .txt file or inspect it via Antigravity browser."
        )
    return item


def fetch_web_chord_url(url: str, timeout: float = 20.0) -> SourceItem:
    """Fetch a chord chart webpage and parse its chord+lyric structure."""
    try:
        with httpx.Client(headers=DEFAULT_HEADERS, follow_redirects=True, timeout=timeout) as client:
            resp = client.get(url)
    except httpx.HTTPError as exc:
        return SourceItem(
            kind="web_chord",
            origin=url,
            warnings=[f"HTTP fetch failed: {exc}"],
        )

    if resp.status_code >= 400:
        return SourceItem(
            kind="web_chord",
            origin=url,
            warnings=[
                (
                    f"HTTP {resp.status_code} while fetching {url}. "
                    "The site may block direct HTTP requests or require login/JS rendering."
                )
            ],
        )

    # Smart encoding handling for legacy CJK chord sites
    html_text = resp.text
    soup = BeautifulSoup(html_text, "html.parser")
    host = urlparse(url).netloc.lower()

    if "ultimate-guitar.com" in host:
        ug = _extract_ultimate_guitar(soup, url)
        if ug is not None:
            return ug

    return _extract_generic_chord_html(soup, url)
