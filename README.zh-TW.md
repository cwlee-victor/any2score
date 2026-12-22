# any2score（繁體中文說明）

**將 MusicXML、MIDI、簡譜、網頁和弦譜與音頻，轉換為零 CDN、離線可用的現場互動 HTML5 樂譜與 MuseScore 4 檔案。**

[**線上互動樂譜示範**](https://cwlee-victor.github.io/any2score/) · [English README](README.md) · [十模型 × 20 首完整評測報告 (BENCHMARK.md)](BENCHMARK.md) · [作者個人主站](https://cwlee-victor.github.io/)

---

## 核心特色

- **⚡ 零 LLM 直轉模式（免 API Key、<100ms）**
  - 直接丟入 `.musicxml` / `.xml` / `.mxl` / `.mid` / `.midi` 或 `.jianpu.txt`，一條指令 `any2score build` 即刻產出完整互動式現場 HTML5 樂譜與智慧 A4 PDF。
- **互動式 HTML5 樂譜為第一成品（單檔離線可用、無外部 CDN）**
  - **多語系介面 (`EN / 繁中 / 简中`)**：自動偵測瀏覽器語系，工具列可一鍵切換，並同步套用於頁面與匯出的 A4 PDF。
  - **固定 Base Key ＋ 即時移調 (`-6..+7`) ＋ 八度調整 (`-2..+2`)**：同步更新五線譜、和弦、指法圖、Web Audio 試聽、A4 PDF 與 MusicXML。
  - **移調樂器快捷預設 & 譜號切換**：一鍵切換 **`Concert C` / `B♭ (+2)` / `E♭ (-3)` / `F (+7)`**（小號、單簧管、薩克斯風、法國號），並支援即時切換 **高音譜號 (`𝄞`) / 低音譜號 (`𝄢`)**。
  - **吉他（6 弦）＆ 烏克麗麗（4 弦 `G-C-E-A`）和弦指法圖**：內建開放與自動橫按演算法，隨即時移調自動更新。
  - **樂手翻譜與現場演出體驗（Page-Turn & Stage UX）**：
    - 支援 **捲動（含 A4 分頁線）／單頁翻譜／雙頁對開（Open-Book Spread）** 一鍵切換，搭配 **段落快速跳轉條**、**少翻頁緊湊排頁**、**舞台專注模式 (`F`)**、**免手依 BPM 慢捲**、**Screen Wake Lock 防休眠**、觸控左右滑動與藍牙翻譜踏板（`←/→`、`PgUp/PgDn`）。
    - **智慧樂理分頁與 `V.S.` 翻頁預告（前端＋A4 PDF 同步）**：避開段落標題孤立在頁尾、優先於休止符／長音換頁，並在每一非末頁底部印出下頁起始小節、段落名、即時移調後的和弦與開頭歌詞。
  - **精準置頂 Web Audio 播放器**：單行 Sticky 控制列、**A–B 循環練習 (Loop)**、**Swing 爵士搖擺**、節拍器與 `Space`/`Esc` 快捷鍵，弱起小節與正拍嚴格無縫銜接。
  - **五種鋼琴伴奏風格 (`piano-vocal`)**：支援 `ballad`、`arpeggio`、`block`、**`jazz`**（Walking Bass + Charleston 切分 Comping）與 **`bossa`**（Bossa Nova 經典節奏）。
- **多 Agent Harness 統一介面 ＋ 標準 Stdio MCP Server**
  - **預設 `pi`（Pi Agent）**，未安裝時若已填寫自有 LLM API Key 或自託管模型（Ollama / vLLM / LM Studio 的 `OPENAI_BASE_URL`），自動平滑回退至內建 `direct` 引擎。
  - 完整支援 **Antigravity**、**Claude Code**、**Codex CLI**、任意 **`custom`** 命令與零依賴 **Stdio MCP Server (`any2score mcp`)**。
- **音頻轉主旋律與和弦（純 NumPy YIN ＋ Chroma 和弦偵測）**
  - 內建 FFT 加速 YIN 基頻追蹤、Chroma 模板和弦辨識、節拍／調性偵測與可選的 `yt-dlp` / `demucs` 人聲分離。
- **省 65–75% Token 的 Compact Jianpu DSL ＋ `--auto-fix-beats`**
  - `generate --compact` 大幅壓低輸出 Token 與延遲；選配 `--auto-fix-beats` 可自動補齊／裁剪模型偶發的小節半拍算數誤差（評測中將 `kimi-k3.1-pro` 過關率從 75% 拉升至 **95%**、`minimax-m4` 拉升至 **100%**）。

---

## 5 秒快速上手（零 API Key！）

```bash
git clone https://github.com/cwlee-victor/any2score.git
cd any2score
uv sync --extra dev

# 1. 直接從簡譜、MusicXML、MXL 或 MIDI 生成互動式 HTML5 樂譜（0 Token！）
uv run any2score build examples/jasmine_flower.jianpu.txt -o out/jasmine.html --no-mscz
uv run any2score build examples/amazing_grace.json -o out/amazing_grace.html --no-mscz
uv run any2score build path/to/song.musicxml -o out/song.html --no-mscz
uv run any2score build path/to/song.mid -o out/midi_song.html --no-mscz

# 2. 建立可搜尋的本地歌本總覽頁（out/index.html）
uv run any2score library

# 3. 檢查本機環境（MuseScore 4、音訊工具、Harness）
uv run any2score doctor
```

---

## 透過 AI Harness / LLM 轉譜（網頁和弦譜、圖片簡譜、音頻）

```bash
# 預設走 Pi Agent（支援 Compact 省 Token 與自動補拍）
uv run any2score generate "https://..." -o out/song.html --compact --auto-fix-beats --pdf

# 透過 Claude Code / Codex / 自託管 Ollama 執行
uv run any2score harness config claude-code --write
uv run any2score generate input.txt -o out/song.html --harness claude-code
uv run any2score generate input.txt -o out/song.html --harness direct --provider openai-compatible --base-url http://localhost:11434/v1 --model qwen2.5

# 音頻抽旋律 + Chroma 和弦，並以 Jazz 鋼琴伴奏編曲
uv run any2score transcribe-audio song.wav -o work/song.json --bpm 120 --key C
uv run any2score build work/song.json -o out/song.html --layout piano-vocal --piano-style jazz --pdf
```

---

## CLI 指令總覽

| 指令 | 說明 |
| :--- | :--- |
| `any2score build <input> -o <out.html>` | 編譯 `.json` / `.musicxml` / `.mxl` / `.mid` / `.jianpu.txt` → 互動 HTML5 ＋ MuseScore |
| `any2score fetch <inputs...> -w <dir>` | 擷取網頁和弦譜、簡譜網頁／圖／PDF、MusicXML／MIDI、Spotify／YouTube 或音檔 |
| `any2score transcribe-audio <file> -o <json>` | 從音檔提取 YIN 主旋律、Chroma 和弦、速度與調性 |
| `any2score parse-jianpu <file> -o <json>` | 確定性解析 Compact Jianpu DSL（支援 `--auto-fix-beats`） |
| `any2score validate <score.json>` | 嚴格驗證小節總拍數、和弦語法、音高與連結線配對 |
| `any2score generate <inputs...> -o <out.html>` | 透過選定 Harness（預設 `pi`）執行完整端到端管線與驗證修復迴圈 |
| `any2score library [-d out]` | 掃描生成的 `.html` 樂譜建立可搜尋歌本首頁 `index.html` |
| `any2score harness list \| config <target>` | 檢視 Harness 狀態並產出 Claude Code / Antigravity / Codex / Pi / MCP 設定 |
| `any2score mcp` | 啟動標準 Stdio JSON-RPC 2.0 MCP Server |
| `any2score doctor` | 檢查 Python、MuseScore 4、音訊工具、Harness 與 LLM 設定 |

---

## 開發與測試

```bash
uv run pytest -v
uv run ruff check src tests
```
