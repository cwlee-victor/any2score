"""Local Songbook Library Hub generator (`out/index.html`) scanning generated interactive HTML scores."""

from __future__ import annotations

import html as html_lib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

_SCORE_DATA_RE = re.compile(
    r'<script\s+id="score-data"\s+type="application/json">(.*?)</script>',
    re.DOTALL,
)


@dataclass(slots=True)
class SongEntry:
    html_name: str
    title: str
    subtitle: str
    composer: str
    lyricist: str
    key: str
    time_signature: str
    tempo: int
    measures: int
    melody_mode: str
    mscz_name: str | None
    pdf_name: str | None
    xml_name: str | None
    mid_name: str | None


def scan_library(out_dir: Path) -> list[SongEntry]:
    """Scan an output directory for any2score interactive HTML scores and companion files."""
    if not out_dir.exists():
        return []

    entries: list[SongEntry] = []
    for html_file in sorted(out_dir.glob("*.html")):
        if html_file.name.lower() == "index.html":
            continue
        try:
            text = html_file.read_text(encoding="utf-8")
        except OSError:
            continue
        m = _SCORE_DATA_RE.search(text)
        if not m:
            continue
        try:
            raw_json = m.group(1).replace("<\\/", "</")
            payload = json.loads(raw_json)
        except json.JSONDecodeError:
            continue

        stem = html_file.stem
        mscz = html_file.with_suffix(".mscz")
        pdf = html_file.with_suffix(".pdf")
        xml = html_file.with_suffix(".musicxml")
        mid = html_file.with_suffix(".mid")

        entries.append(
            SongEntry(
                html_name=html_file.name,
                title=str(payload.get("title") or stem),
                subtitle=str(payload.get("subtitle") or ""),
                composer=str(payload.get("composer") or ""),
                lyricist=str(payload.get("lyricist") or ""),
                key=str((payload.get("baseKey") or {}).get("canonical") or "C"),
                time_signature=str((payload.get("timeSignature") or {}).get("canonical") or "4/4"),
                tempo=int(payload.get("tempo") or 80),
                measures=len(payload.get("bars") or []),
                melody_mode=str(payload.get("melodyMode") or "melody"),
                mscz_name=mscz.name if mscz.exists() else None,
                pdf_name=pdf.name if pdf.exists() else None,
                xml_name=xml.name if xml.exists() else None,
                mid_name=mid.name if mid.exists() else None,
            )
        )
    return entries


def build_library_index(out_dir: Path, output_path: Path | None = None) -> tuple[Path, list[SongEntry]]:
    """Generate a sleek searchable Songbook Hub HTML page (`out/index.html`)."""
    entries = scan_library(out_dir)
    target = output_path or (out_dir / "index.html")
    target.parent.mkdir(parents=True, exist_ok=True)

    cards_data = [
        {
            "htmlHref": quote(e.html_name),
            "title": e.title,
            "subtitle": e.subtitle,
            "composer": e.composer,
            "lyricist": e.lyricist,
            "key": e.key,
            "timeSignature": e.time_signature,
            "tempo": e.tempo,
            "measures": e.measures,
            "melodyMode": e.melody_mode,
            "msczHref": quote(e.mscz_name) if e.mscz_name else None,
            "pdfHref": quote(e.pdf_name) if e.pdf_name else None,
            "xmlHref": quote(e.xml_name) if e.xml_name else None,
        }
        for e in entries
    ]
    data_json = json.dumps(cards_data, ensure_ascii=False).replace("</", "<\\/")
    count_label = html_lib.escape(f"{len(entries)} score(s)")

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>any2score Songbook Hub ({count_label})</title>
  <style>
    :root {{
      --bg: #f8fafc; --card: #ffffff; --fg: #0f172a; --muted: #64748b;
      --border: #e2e8f0; --primary: #1d4ed8; --primary-soft: rgba(29, 78, 216, 0.1);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; background: var(--bg); color: var(--fg);
      font-family: "PingFang TC", "Noto Sans TC", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }}
    .wrap {{ max-width: 1060px; margin: 0 auto; padding: 28px 18px 48px; }}
    header {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 12px; margin-bottom: 18px; }}
    h1 {{ margin: 0; font-size: 26px; font-weight: 800; letter-spacing: -0.02em; }}
    .sub {{ color: var(--muted); font-size: 13px; margin-top: 4px; }}
    .controls {{
      display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 18px;
      background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 12px 14px;
    }}
    .search {{
      flex: 1 1 260px; height: 36px; padding: 0 12px; border-radius: 8px;
      border: 1px solid var(--border); font-size: 13px; color: var(--fg);
    }}
    .sel {{
      height: 36px; padding: 0 10px; border-radius: 8px;
      border: 1px solid var(--border); background: var(--card); font-size: 13px; font-weight: 600;
    }}
    .grid {{
      display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 14px;
    }}
    .song-card {{
      background: var(--card); border: 1px solid var(--border); border-radius: 14px;
      padding: 16px; display: flex; flex-direction: column; gap: 10px;
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04); transition: transform 120ms ease, box-shadow 120ms ease;
    }}
    .song-card:hover {{ transform: translateY(-1px); box-shadow: 0 6px 18px rgba(15, 23, 42, 0.07); }}
    .song-title {{ font-size: 18px; font-weight: 800; color: var(--fg); text-decoration: none; }}
    .song-title:hover {{ color: var(--primary); }}
    .song-sub {{ font-size: 12px; color: var(--muted); line-height: 1.4; }}
    .badges {{ display: flex; flex-wrap: wrap; gap: 6px; }}
    .badge {{
      font-size: 11.5px; font-weight: 700; padding: 3px 8px; border-radius: 999px;
      background: var(--primary-soft); color: var(--primary);
    }}
    .badge-muted {{ background: #f1f5f9; color: #475569; font-weight: 600; }}
    .actions {{ display: flex; flex-wrap: wrap; gap: 7px; margin-top: auto; padding-top: 6px; border-top: 1px solid var(--border); }}
    .btn {{
      display: inline-flex; align-items: center; height: 30px; padding: 0 11px; border-radius: 8px;
      font-size: 12px; font-weight: 600; text-decoration: none; border: 1px solid var(--border);
      background: #f8fafc; color: var(--fg);
    }}
    .btn-primary {{ background: var(--primary); color: #ffffff; border-color: var(--primary); }}
    .btn:hover {{ opacity: 0.9; }}
    .empty {{ text-align: center; padding: 48px 16px; color: var(--muted); font-size: 14px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <h1 id="hub-title">any2score Songbook</h1>
        <div id="hub-sub" class="sub">Interactive Sheet Music · Live Transpose · Guitar/Ukulele Chords · Web Audio · PDF &amp; MuseScore Export</div>
      </div>
      <div style="display:flex;align-items:center;gap:8px;">
        <div class="badge" id="song-count">{count_label}</div>
        <select id="hub-lang" class="sel" style="height:30px;font-size:12px;" aria-label="Language">
          <option value="en">EN</option>
          <option value="zh-Hant">繁中</option>
          <option value="zh-Hans">简中</option>
        </select>
      </div>
    </header>

    <div class="controls">
      <input id="q" class="search" type="search" placeholder="Search title, composer, key..." />
      <select id="f-key" class="sel"><option value="">All Keys</option></select>
      <select id="f-mode" class="sel">
        <option value="">All Formats</option>
        <option value="melody">Lead Melody</option>
        <option value="slash_chords">Slash Chords</option>
      </select>
    </div>

    <div id="grid" class="grid"></div>
    <div id="empty" class="empty" style="display:none;">No matching scores found.</div>
  </div>

  <script id="library-data" type="application/json">{data_json}</script>
  <script>
  (function () {{
    const SONGS = JSON.parse(document.getElementById("library-data").textContent);
    const HUB_I18N = {{
      en: {{
        title: "any2score Songbook",
        sub: "Interactive Sheet Music · Live Transpose · Guitar/Ukulele Chords · Web Audio · PDF & MuseScore Export",
        searchPh: "Search title, composer, lyricist, key...",
        allKeys: "All Keys",
        allModes: "All Formats",
        melody: "Lead Melody",
        slash: "Slash Chords",
        empty: "No matching scores found.",
        count: (a, b) => `${{a}} / ${{b}} score(s)`,
        bars: (n) => `${{n}} bars`,
        open: "Open Interactive Score",
        comp: "Music: ",
        lyr: "Lyrics: "
      }},
      "zh-Hant": {{
        title: "any2score 個人歌本",
        sub: "互動式五線譜 · 即時移調 · 吉他/烏克麗麗指法 · Web Audio 試聽 · PDF / MuseScore 匯出",
        searchPh: "搜尋歌名、歌手、詞曲作者、調性...",
        allKeys: "所有調性",
        allModes: "所有譜種",
        melody: "含主旋律",
        slash: "節奏 Slash 和弦譜",
        empty: "找不到符合條件的歌曲。",
        count: (a, b) => `${{a}} / ${{b}} 首樂譜`,
        bars: (n) => `${{n}} 小節`,
        open: "開啟互動樂譜",
        comp: "曲：",
        lyr: "詞："
      }},
      "zh-Hans": {{
        title: "any2score 个人歌本",
        sub: "交互式五线谱 · 实时移调 · 吉他/尤克里里指法 · Web Audio 试听 · PDF / MuseScore 导出",
        searchPh: "搜索歌名、歌手、词曲作者、调性...",
        allKeys: "所有调性",
        allModes: "所有谱种",
        melody: "含主旋律",
        slash: "节奏 Slash 和弦谱",
        empty: "找不到符合条件的歌曲。",
        count: (a, b) => `${{a}} / ${{b}} 首乐谱`,
        bars: (n) => `${{n}} 小节`,
        open: "打开交互乐谱",
        comp: "曲：",
        lyr: "词："
      }}
    }};
    function detectLang() {{
      try {{
        const saved = window.localStorage && window.localStorage.getItem("any2score_lang");
        if (saved && HUB_I18N[saved]) return saved;
      }} catch (_) {{}}
      const nl = (typeof navigator !== "undefined" && navigator.language) ? navigator.language.toLowerCase() : "";
      if (nl.startsWith("zh-cn") || nl.startsWith("zh-sg") || nl.includes("hans")) return "zh-Hans";
      if (nl.startsWith("zh")) return "zh-Hant";
      return "en";
    }}
    let lang = detectLang();
    const langSel = document.getElementById("hub-lang");
    langSel.value = lang;

    const keySel = document.getElementById("f-key");
    const keys = Array.from(new Set(SONGS.map(s => s.key))).sort();
    keys.forEach(k => {{
      const opt = document.createElement("option");
      opt.value = k; opt.textContent = `Key: ${{k}}`;
      keySel.appendChild(opt);
    }});

    function applyHubLang() {{
      const L = HUB_I18N[lang] || HUB_I18N.en;
      document.documentElement.lang = lang;
      document.getElementById("hub-title").textContent = L.title;
      document.getElementById("hub-sub").textContent = L.sub;
      document.getElementById("q").placeholder = L.searchPh;
      keySel.options[0].textContent = L.allKeys;
      const fm = document.getElementById("f-mode");
      fm.options[0].textContent = L.allModes;
      fm.options[1].textContent = L.melody;
      fm.options[2].textContent = L.slash;
      document.getElementById("empty").textContent = L.empty;
    }}

    function render() {{
      const L = HUB_I18N[lang] || HUB_I18N.en;
      const q = document.getElementById("q").value.trim().toLowerCase();
      const fk = keySel.value;
      const fm = document.getElementById("f-mode").value;
      const list = SONGS.filter(s => {{
        if (fk && s.key !== fk) return false;
        if (fm && s.melodyMode !== fm) return false;
        if (!q) return true;
        return `${{s.title}} ${{s.subtitle}} ${{s.composer}} ${{s.lyricist}} ${{s.key}}`.toLowerCase().includes(q);
      }});
      document.getElementById("song-count").textContent = L.count(list.length, SONGS.length);
      const grid = document.getElementById("grid");
      const empty = document.getElementById("empty");
      grid.innerHTML = "";
      empty.style.display = list.length ? "none" : "block";
      list.forEach(s => {{
        const card = document.createElement("div");
        card.className = "song-card";
        const credits = [s.composer ? `${{L.comp}}${{s.composer}}` : "", s.lyricist ? `${{L.lyr}}${{s.lyricist}}` : ""].filter(Boolean).join(" · ");
        card.innerHTML = `
          <div>
            <a class="song-title" href="${{s.htmlHref}}">${{s.title}}</a>
            <div class="song-sub">${{s.subtitle || credits || "&nbsp;"}}</div>
          </div>
          <div class="badges">
            <span class="badge">Key: ${{s.key}}</span>
            <span class="badge badge-muted">${{s.timeSignature}} · ♩=${{s.tempo}}</span>
            <span class="badge badge-muted">${{L.bars(s.measures)}}</span>
            <span class="badge badge-muted">${{s.melodyMode === "slash_chords" ? L.slash : L.melody}}</span>
          </div>
          <div class="actions">
            <a class="btn btn-primary" href="${{s.htmlHref}}">${{L.open}}</a>
            ${{s.pdfHref ? `<a class="btn" href="${{s.pdfHref}}" download>PDF</a>` : ""}}
            ${{s.msczHref ? `<a class="btn" href="${{s.msczHref}}" download>.mscz</a>` : ""}}
            ${{s.xmlHref ? `<a class="btn" href="${{s.xmlHref}}" download>.musicxml</a>` : ""}}
          </div>
        `;
        grid.appendChild(card);
      }});
    }}

    langSel.addEventListener("change", () => {{
      lang = langSel.value;
      try {{ if (window.localStorage) window.localStorage.setItem("any2score_lang", lang); }} catch (_) {{}}
      applyHubLang();
      render();
    }});
    document.getElementById("q").addEventListener("input", render);
    keySel.addEventListener("change", render);
    document.getElementById("f-mode").addEventListener("change", render);
    applyHubLang();
    render();
  }})();
  </script>
</body>
</html>
"""
    target.write_text(html_doc, encoding="utf-8")
    return target, entries
