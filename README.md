# any2score

將網上的 **Chord 譜**（Ultimate Guitar、91譜、Chord4、U-FRET、ChordPro、純文字和弦譜）與 **簡譜**（文字簡譜、圖片簡譜、PDF 簡譜），透過 **Web / Media → LLM Agent → LeadSheet IR → MusicXML 4.0 → MuseScore 4** 管線，轉換為帶有 **主旋律（Melody）＋ 和弦名（Chord Symbols）＋ 歌詞（Lyrics）** 的五線譜（`.mscz` / `.musicxml` / `.pdf` / `.png` / `.mid`）。

## 特色

- **互動式 HTML 樂譜為第一成品（零外部依賴、離線可用）**：
  - 內建高解析向量五線譜（可一鍵隱藏五線譜切換純簡譜／和弦譜）、歌詞開關、簡譜／`C D E` 標記切換。
  - **固定 Base Key ＋ 即時 Transpose（−6..+6 半音）**：不綁定特定版本，移調即時同步更新五線譜調號、音符、和弦、音名、試聽音頻與匯出檔。
  - **精準 Web Audio 鋼琴試聽**：點擊任意小節播放，支援速度滑桿、主旋律／和弦／節拍器開關，弱起小節與正拍無縫銜接不重疊。
  - **一鍵下載**：直接產生多頁 A4 **PDF**、依目前移調匯出 **MuseScore (`.musicxml`)**，以及下載原生 **`.mscz`**。
- **雙模式驅動**：
  1. **Antigravity 原生模式（免 API Key）**：內建 `.agents/skills/any2score/SKILL.md` 與 `AGENTS.md`，直接在 Antigravity（例如 Gemini Neon）對話中貼網址、圖片或歌譜文字即可自動擷取、轉錄、驗證、編譯並視覺檢查 MuseScore 成品。
  2. **獨立 CLI Agent 模式**：支援多 LLM Provider（預設 **Gemini** 原生多模態讀圖，透過 `.env` 或 `--provider` 切換 OpenAI / OpenAI-compatible / Anthropic），內建「驗證 → 錯誤回饋 → 自動修復」迴圈。
- **兩種五線譜編制可切換**：
  - `lead-sheet`（預設）：單行高音譜表，包含主旋律、上方和弦名、下方歌詞（支援繁體／簡體中文與英文音節連字號）。
  - `piano-vocal`：人聲主旋律＋歌詞＋和弦名，加上自動聲部導引（voice-led）的雙手鋼琴伴奏大譜表（支援 `ballad` / `arpeggio` / `block` 三種織體）。
- **簡譜確定性解析器**：純文字簡譜（含和弦與對齊歌詞）可直接確定性編譯為 MusicXML 與 MuseScore 檔，零 LLM 幻覺；簡譜圖片與 PDF（自動 200 DPI 轉圖）由多模態模型辨識。
- **多來源融合**：支援一次輸入多個來源（例如網頁 Chord 譜＋簡譜圖片），合併成單一完整五線譜。
- **整曲移調**：`build --transpose <半音數>` 一鍵同步移調調號、旋律音高與和弦級數。

## 環境需求與安裝

- Python 3.11+（建議使用 [`uv`](https://docs.astral.sh/uv/)）
- [MuseScore 4](https://musescore.org/)（macOS 會自動偵測 `/Applications/MuseScore 4.app/Contents/MacOS/mscore`，亦可用 `.env` 的 `MUSESCORE_BIN` 指定）

```bash
uv sync --extra dev
uv run any2score doctor
```

## 快速上手

### 1. 直接在 Antigravity 中使用（零 API Key）
在這個 repo 開啟 Antigravity，直接說：
- 「幫我把 `https://...` 這份 chord 譜轉成 MuseScore 五線譜」
- 「把 `work/song_jianpu.png` 這張簡譜圖片轉成五線譜，加上和弦跟歌詞，輸出 piano-vocal 鋼琴彈唱版」
- 「把這個連結的和弦譜和這張簡譜融合，移調升 2 個半音」

Antigravity 會自動載入 `.agents/skills/any2score/SKILL.md`，執行 `fetch → 讀取/轉錄 → validate → build --png --pdf → 視覺檢查樂譜圖片`。

### 2. 簡譜文字直接編譯（確定性，免 LLM）
```bash
uv run any2score parse-jianpu examples/jasmine_flower.jianpu.txt -o work/jasmine.json
uv run any2score build work/jasmine.json -o out/jasmine.mscz --pdf --png
# 或輸出人聲＋鋼琴伴奏大譜表：
uv run any2score build work/jasmine.json -o out/jasmine_pv.mscz --layout piano-vocal --piano-style arpeggio --pdf --png
```

### 3. 獨立 CLI LLM Agent 模式
複製 `.env.example` 為 `.env` 並填入對應 API Key（例如 `GEMINI_API_KEY`）：
```bash
cp .env.example .env
# 網頁 Chord 譜
uv run any2score generate "https://tabs.ultimate-guitar.com/..." -o out/song.mscz --pdf --png

# 簡譜圖片或 PDF（Gemini 原生多模態）
uv run any2score generate path/to/jianpu.png -o out/song.mscz --layout piano-vocal --pdf --png

# 多來源融合（網頁 Chord 譜 ＋ 簡譜圖片）
uv run any2score generate "https://..." path/to/jianpu.pdf -o out/song.mscz --pdf --png

# 切換 OpenAI / Anthropic / OpenAI-compatible（如 OpenRouter / Ollama）
uv run any2score generate input.txt -o out/song.mscz --provider openai --model gpt-4o
uv run any2score generate input.txt -o out/song.mscz --provider openai-compatible --base-url http://localhost:11434/v1 --model qwen2.5
```

## CLI 指令一覽

| 指令 | 說明 |
| :--- | :--- |
| `any2score fetch <inputs...> -w <dir>` | 擷取網頁 Chord 譜／簡譜文字／簡譜圖或 PDF，整理成 Agent 專用工作包 |
| `any2score parse-jianpu <file> -o <json>` | 確定性解析純文字簡譜為 LeadSheet IR JSON |
| `any2score validate <score.json>` | 嚴格驗證小節總拍數、和弦語法、音高與連結線配對 |
| `any2score build <score.json> -o <out.mscz>` | 編譯 MusicXML 並呼叫 MuseScore 4 匯出 `.mscz` / `.pdf` / `.png` / `.mid` |
| `any2score generate <inputs...> -o <out.mscz>` | 獨立端到端 LLM Agent 管線（含自動驗證修復迴圈） |
| `any2score schema` | 輸出 `ScoreSpec` LeadSheet IR 的完整 JSON Schema |
| `any2score doctor` | 檢查 Python、MuseScore 4 CLI 與 LLM 設定狀態 |

## 開發與測試

```bash
uv run pytest
uv run ruff check src tests
```
