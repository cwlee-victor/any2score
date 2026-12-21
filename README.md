# any2score

將網上的 **Chord 譜**（Ultimate Guitar、91譜、Chord4、Polygon、U-FRET、J-Total、ChordPro）、**簡譜**（文字簡譜、圖片／PDF 簡譜、EveryonePiano／pu13／jianpu.cn／EasyPiano.hk 網頁自動抽圖）與 **音頻**（`.wav` / `.mp3` / `.m4a` / YouTube），透過 **Web / Media / Audio → Pluggable Agent Harness → LeadSheet IR → Interactive HTML5 + MusicXML 4.0 + MuseScore 4** 管線，轉換為帶有 **主旋律（Melody）＋ 和弦名（Chord Symbols）＋ 歌詞（Lyrics）** 的互動樂譜與 MuseScore 檔案。

## 核心特色

- **互動式 HTML5 樂譜為第一成品（零外部 CDN、離線可用）**
  - 高解析向量五線譜（含**曲中轉調調號繪製與換拍記號**），可一鍵切換五線譜、歌詞、簡譜／`C D E` 標記與**吉他和弦指法圖**。
  - **固定 Base Key ＋ 即時 Transpose（−6..+6）＋ Octave（−2..+2 八度）**：五線譜、和弦、指法圖、音頻試聽、PDF 與 MusicXML 全部同步更新。
  - **極簡置頂 Web Audio 鋼琴播放器**：單行 Sticky 控制列、**A–B 段落循環練習（Loop）**、**Swing 爵士搖擺開關**、智慧跟隨開關與 `Space`/`Esc` 快捷鍵，弱起小節與正拍嚴格無縫銜接。
  - **樂手翻譜與現場演出模式（Page-Turn & Stage UX）**：
    - 支援 **捲動（含 A4 分頁預覽線）／單頁翻譜／雙頁對開（Open-Book Spread）** 一鍵切換，搭配 **段落快速跳轉條**（`Intro / Verse / Chorus / Bridge`）、**少翻頁緊湊排頁**（常可把 3 頁壓成 2 頁零翻頁對開）、**舞台專注模式 (`F`)**、**免手依 BPM 慢捲**、**Screen Wake Lock 防休眠**、觸控左右滑動與藍牙翻譜踏板（`←/→`、`PgUp/PgDn`）支援。
    - **智慧樂理分頁與 `V.S.` 翻頁預告（前端＋A4 PDF 同步）**：自動避開段落標題孤立在頁尾，優先於休止符／長音處換頁，並在每一非末頁底部與 PDF 印出 **翻頁預告 V.S.**（顯示下頁起始小節、段落名、即時移調後的起始和弦與開頭歌詞），第 2 頁起附帶含曲名、調性、左／右頁標記的 Running Header，徹底解決散頁與翻譜盲區。
  - **一鍵下載**：直接生成多頁 A4 **PDF（即時顯示頁數）**、匯出即時移調後的 **MuseScore (`.musicxml`，含段落換行排譜)** 與內嵌原生 **`.mscz`**。
  - **本地歌本總覽頁（`any2score library`）**：自動掃描 `out/` 生成可搜尋、篩選的個人歌本首頁 `out/index.html`。
- **多 Agent Harness 統一介面（預設 Pi Agent，可自由串接任意 Harness）**
  - **預設 `pi`（Pi Coding Agent）**：裝有 `pi` 時直連 Pi Agent；若未安裝任何外部 Harness 而只填了自有 LLM API Key（Gemini / OpenAI / Anthropic）或自託管模型（Ollama / vLLM / LM Studio 的 `OPENAI_BASE_URL`），自動平滑回退到內建 `direct` 引擎直接跑。
  - **一鍵支援外部 Harness**：支援 **`claude-code`**、**`codex`**、**`antigravity`** 與任意 **`custom`** 命令模板。
  - **內建標準 Stdio MCP Server（`any2score mcp`）**：零額外依賴，讓 Claude Code、Antigravity、Codex、Pi、Cursor 等任何 MCP Client 原生呼叫 `fetch / parse-jianpu / transcribe-audio / validate / build / library / schema`。
- **Phase 2 音頻轉主旋律管線（Audio → Melody）**
  - 內建 FFT 加速 YIN 基頻追蹤、節拍與調性偵測、小節量化（支援 `.wav`、透過 `ffmpeg` 或 macOS `afconvert` 讀取 `.mp3`/`.m4a`，並自動整合選配的 `yt-dlp` 與 `demucs` 人聲分離），可與網頁和弦譜進行多來源融合。
- **省 85% Token 的 Compact Jianpu DSL**
  - `generate --compact` 讓模型輸出極簡文字簡譜（含轉調、換拍、雙行歌詞、反覆與房號、Slash 節奏），再由本地確定性編譯成 `ScoreSpec` JSON。

## 環境需求與安裝

- Python 3.11+（建議使用 [`uv`](https://docs.astral.sh/uv/)）
- [MuseScore 4](https://musescore.org/)（自動偵測本機執行檔，亦可於 `.env` 指定 `MUSESCORE_BIN`）
- 選配音訊增強：`brew install ffmpeg yt-dlp`（YouTube 抓音與跨平台解碼）、`demucs`（人聲分離）

```bash
uv sync --extra dev
uv run any2score doctor
uv run any2score harness list
```

## 快速上手

### 1. 直接由現有 AI Harness 驅動（Antigravity / Claude Code / Codex / Pi，零額外 API Key）
- **Antigravity**：直接開啟本 repo（自動載入 `.agents/skills/any2score/SKILL.md` 與 `AGENTS.md`）。
- **Claude Code**：自動讀取 `CLAUDE.md`，或執行 `uv run any2score harness config claude-code --write` 寫入 `.mcp.json` 掛載 MCP 工具。
- **Codex / Pi / 其他 MCP Client**：執行 `uv run any2score harness config codex`（或 `pi` / `mcp`）取得設定，或直接執行 `uv run any2score mcp`。

### 2. CLI 端到端執行（預設 Pi Agent / 自有 API / 自託管 LLM / 外部 Harness）
```bash
cp .env.example .env

# 預設走 Pi Agent（若未裝 pi 且已設定 API Key 或 OPENAI_BASE_URL，自動使用內建 direct 引擎）
uv run any2score generate "https://..." -o out/song.html --pdf --png

# 省 Token 模式（輸出 Compact Jianpu DSL）
uv run any2score generate path/to/jianpu.png -o out/song.html --compact --pdf

# 切換自託管 LLM（Ollama / vLLM）
uv run any2score generate input.txt -o out/song.html --harness direct --provider openai-compatible --base-url http://localhost:11434/v1 --model qwen2.5

# 指定透過本機 Claude Code / Codex / 自訂 Harness 執行
uv run any2score generate "https://..." -o out/song.html --harness claude-code
uv run any2score generate "https://..." -o out/song.html --harness codex
uv run any2score generate "https://..." -o out/song.html --harness custom --harness-cmd 'my-agent --prompt-file {prompt_file}'
```

### 3. 音頻抽旋律、簡譜直譯與歌本總覽
```bash
# 音頻直接轉五線譜主旋律草稿（支援 .wav / .mp3 / .m4a）
uv run any2score transcribe-audio song.wav -o work/song.json --bpm 120 --key C
uv run any2score build work/song.json -o out/song.html --pdf

# 多來源融合：本機音檔 ＋ 網頁和弦譜
uv run any2score fetch song.mp3 "https://chord4.com/..." -w work/fusion_song

# 簡譜網頁自動抽全套譜圖（EveryonePiano / pu13 / jianpu.cn / EasyPiano.hk）
uv run any2score fetch "https://tw.everyonepiano.com/Number-15604.html" -w work/song

# 簡譜文字確定性直譯（0 Token）
uv run any2score parse-jianpu examples/jasmine_flower.jianpu.txt -o work/jasmine.json
uv run any2score build work/jasmine.json -o out/jasmine.html --pdf --png

# 建立本地歌本總覽頁（out/index.html）
uv run any2score library
```

## CLI 指令一覽

| 指令 | 說明 |
| :--- | :--- |
| `any2score fetch <inputs...> -w <dir>` | 擷取網頁和弦譜、簡譜網頁／圖／PDF、Spotify／YouTube 或音檔，整理成工作包 |
| `any2score transcribe-audio <file> -o <json>` | Phase 2：從音檔提取主旋律、速度與調性並量化為 LeadSheet IR |
| `any2score parse-jianpu <file> -o <json>` | 確定性解析 Compact Jianpu DSL（含轉調、換拍、雙行歌詞與房號） |
| `any2score validate <score.json>` | 嚴格驗證小節總拍數、和弦語法、音高與連結線配對 |
| `any2score build <score.json> -o <out.html>` | 編譯互動式 HTML 樂譜＋MusicXML＋MuseScore 4（`.mscz` / `.pdf` / `.png` / `.mid`） |
| `any2score generate <inputs...> -o <out.html>` | 透過選定 Harness（預設 `pi`）執行完整端到端管線與驗證修復迴圈 |
| `any2score library` | 掃描 `out/*.html` 生成可搜尋的本地歌本首頁 `out/index.html` |
| `any2score harness list \| config <target>` | 檢視已安裝 Harness 狀態並產出 Claude Code / Antigravity / Codex / Pi / MCP 設定 |
| `any2score mcp` | 啟動標準 Stdio JSON-RPC 2.0 MCP Server |
| `any2score schema [--compact]` | 輸出 LeadSheet IR JSON Schema 或 Compact Jianpu DSL 語法 |
| `any2score doctor` | 檢查 Python、MuseScore 4、音訊工具、Harness 與 LLM 設定 |

## 開發與測試

```bash
uv run pytest -v
uv run ruff check src tests
```
