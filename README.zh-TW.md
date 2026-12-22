# any2score（繁體中文說明）

**專為 AI Coding Agent 打造的樂譜編譯與驗證管線——讓 Claude Code、Antigravity、Codex、Cursor（MCP）、Pi Agent 或本地 LLM 直接把網頁和弦譜、簡譜圖檔／PDF、Spotify／YouTube 連結與音頻，轉成經過嚴格樂理驗證的離線互動 HTML5 現場譜與 MuseScore 4 譜檔。**

[**線上互動樂譜示範**](https://cwlee-victor.github.io/any2score/) · [English README](README.md) · [十模型 × 20 首 Agent 實測評測 (BENCHMARK.md)](BENCHMARK.md) · [作者個人主站](https://cwlee-victor.github.io/)

<p align="center">
  <a href="https://cwlee-victor.github.io/any2score/jasmine_flower.html">
    <img src="docs/assets/demo-jasmine.png" alt="any2score 離線互動 HTML5 樂譜成品示範（茉莉花，公開領域）" width="860" />
  </a>
  <br />
  <sub>由 <code>any2score</code> 編譯的零 CDN 單檔離線互動 HTML5 樂譜（無版權民歌示範）——點擊直接試玩即時移調、吉他／烏克麗麗指法圖、Web Audio 試聽與 A4 PDF 匯出。</sub>
</p>

---

## 為什麼專為 AI Agent 設計？

LLM 非常擅長解讀現實世界中雜亂無章的音樂來源（91譜、Ultimate Guitar、簡譜掃描圖／PDF、多調性和弦、歌詞與音頻旋律輪廓），但**前提是必須配上一套確定性編譯器與嚴格驗證迴圈**。

**`any2score`** 以 **Agent-Native 工具鏈＋MCP Server** 為核心，把你手上已經在用的 AI Agent 變成可靠的扒譜與製譜助手：

- **無縫沿用現有 AI Agent（不重複付 API 費）**：內建自動發現的 `SKILL.md`、`CLAUDE.md`、`AGENTS.md`、可插拔 Harness 介面（`pi`、`antigravity`、`claude-code`、`codex`、`custom` 或本地 `Ollama`／`vLLM`），以及零依賴 **Stdio MCP Server（`any2score mcp`）**。
- **嚴格確定性驗證與透明自動修拍標記**：Agent 不會產出缺拍破譜。`any2score validate` 以有理數 `Fraction` 嚴格檢查每一小節拍數、和弦語法、音高調性與連結線；搭配 `--auto-fix-beats` 確定性修拍時（10 模型評測中將 `kimi-k3.1-pro` 過關率由 75% 拉升至 **95%**、`minimax-m4` 拉升至 **100%**），會把每一處小節尾端補拍／裁拍紀錄寫入 `MeasureSpec.auto_fix_note`，並於 HTML5 樂譜頂部與小節顯示琥珀色上台前覆核標記（舞台模式與 A4 PDF 自動隱藏），同時回傳給 CLI／MCP。
- **省 72%–75% Token 的 Compact Jianpu DSL（`--compact`）**：大幅壓縮長曲目輸出 Token 與推理延遲，減少百小節長歌截斷風險。
- **多源輸入與視覺自檢**：Agent 可一站式擷取網頁和弦譜、簡譜網頁／圖片／PDF、Spotify／YouTube 中繼資料，以及純 NumPy **YIN 主旋律＋Chroma 和弦**音頻分析，出譜後再視覺檢視匯出的 PNG 確認排版無誤。
- **零 CDN 單檔互動 HTML5 成品**：驗證通過的 LeadSheet IR 會確定性編譯成單檔離線可用的 HTML5 樂譜（即時移調、吉他／烏克麗麗指法圖、高低音譜號、Web Audio 試聽、`V.S.` 智慧 A4 翻譜 PDF）及原生 **MuseScore 4** 檔案（`.musicxml`／`.mscz`／`.pdf`／`.png`／`.mid`）。

<p align="center">
  <a href="https://cwlee-victor.github.io/any2score/jasmine_flower_autofix_demo.html">
    <img src="docs/assets/demo-autofix.png" alt="any2score 自動修拍上台前覆核橫幅與小節標記示範（茉莉花，公開領域）" width="860" />
  </a>
  <br />
  <sub>透明的 <code>--auto-fix-beats</code> 上台前覆核標記（<a href="https://cwlee-victor.github.io/any2score/jasmine_flower_autofix_demo.html">線上互動試玩</a>）——清楚標示尾端補拍／裁拍小節，進入舞台模式或匯出 A4 PDF 時自動隱藏。</sub>
</p>

> **附加能力 — 零 LLM 直轉快路徑（<100ms）**：若手上已經有現成 `.musicxml`、`.mxl`、`.mid`、`.midi` 或 `.jianpu.txt`，亦可直接用 `any2score build` 免 Token 即時編譯。

---

## 快速接上你的 AI Agent

### 1. 安裝環境

```bash
git clone https://github.com/cwlee-victor/any2score.git
cd any2score
uv sync --extra dev
uv run any2score doctor
```

### 2. 在 Antigravity / Claude Code / Codex 直接開工

- **Antigravity**：直接開啟本 repo，會自動載入 `.agents/skills/any2score/SKILL.md` 與 `AGENTS.md`，直接用自然語言下單即可：
  > 「幫我把這個網頁和弦譜／簡譜圖片／音檔轉成 C 調互動 HTML5 樂譜，包含主旋律、和弦和歌詞。」
- **Claude Code**：自動讀取 `CLAUDE.md`，亦可用一行指令寫入本地 MCP 設定：
  ```bash
  uv run any2score harness config claude-code --write
  ```
- **Codex CLI**：自動讀取 `AGENTS.md`，或執行 `uv run any2score harness config codex` 產生設定。

### 3. 作為標準 MCP Server 接入（Cursor / Claude Desktop 等）

`any2score mcp` 提供零依賴 Stdio JSON-RPC 2.0 MCP Server（暴露 `fetch`、`transcribe_audio`、`parse_jianpu`、`import_score`、`validate`、`build`、`library`、`doctor` 工具）：

```json
{
  "mcpServers": {
    "any2score": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/any2score", "any2score", "mcp"]
    }
  }
}
```

### 4. 命令列自動轉譜（Pi Agent / 自有 API / 本機 Ollama）

```bash
# 預設走 Pi Agent（搭配省 Token 的 Compact DSL 與自動補拍）
uv run any2score generate "https://..." -o out/song.html --compact --auto-fix-beats --pdf

# 指定以 Claude Code / Codex CLI 作為底層 Agent Harness
uv run any2score generate work/source.txt -o out/song.html --harness claude-code --compact

# 100% 本機接 Ollama / vLLM / LM Studio（OpenAI-compatible）
uv run any2score generate work/source.txt -o out/song.html \
  --harness direct --provider openai-compatible \
  --base-url http://localhost:11434/v1 --model qwen2.5 --compact --auto-fix-beats

# 音頻抽 YIN 主旋律 + Chroma 和弦，亦可與網頁和弦譜融合交給 Agent 精修
uv run any2score transcribe-audio song.wav -o work/song.json --bpm 120 --key C
uv run any2score build work/song.json -o out/song.html --layout piano-vocal --piano-style jazz --pdf
```

---

## 編譯成品亮點（面向現場樂手）

- **固定 Base Key ＋ 即時移調 (`-6..+7`) ＋ 八度調整 (`-2..+2`)**：同步更新五線譜、和弦、吉他（6 弦）／烏克麗麗（4 弦）指法圖、Web Audio 試聽、A4 PDF 與 MusicXML。
- **移調樂器快捷預設 & 譜號切換**：一鍵 **`Concert C` / `B♭ (+2)` / `E♭ (-3)` / `F (+7)`**，以及即時切換 **高音譜號 (`𝄞`) / 低音譜號 (`𝄢`)**。
- **樂手翻譜與舞台模式（Stage UX）**：捲動／單頁／雙頁對開、每行顯示拍號、可折疊和弦總覽與指法圖、**智慧樂理分頁與 `V.S.` 翻頁預告**、舞台專注模式 (`F`)＋防休眠、BPM 自動慢捲與藍牙翻譜踏板支援。
- **精準置頂 Web Audio 播放器**：A–B 循環練習、Jazz Swing 搖擺、節拍器與三語介面（**`EN / 繁中 / 简中`**）。
- **MuseScore 4 與五種鋼琴編曲風格**：支援 `ballad`、`arpeggio`、`block`、`jazz`、`bossa`。

---

## CLI 指令總覽

| 指令 | 說明 |
| :--- | :--- |
| `any2score mcp` | 啟動標準 Stdio JSON-RPC 2.0 MCP Server 供 AI Agent 呼叫 |
| `any2score harness list \| config <target>` | 檢視可用 Harness 並產出 Claude Code / Antigravity / Codex / Pi / MCP 設定 |
| `any2score generate <inputs...> -o <out.html>` | 透過選定 Agent Harness 執行端到端 AI 轉譜與驗證修復迴圈 |
| `any2score fetch <inputs...> -w <dir>` | 擷取網頁和弦譜、簡譜網頁／圖／PDF、Spotify／YouTube、音檔或 MusicXML／MIDI |
| `any2score transcribe-audio <file> -o <json>` | 純 NumPy 提取 YIN 主旋律、Chroma 和弦、速度與調性 |
| `any2score parse-jianpu <file> -o <json>` | 確定性解析 Compact Jianpu DSL（支援 `--auto-fix-beats`） |
| `any2score validate <score.json>` | 嚴格驗證小節有理數拍數、和弦語法、音高與連結線配對 |
| `any2score build <input> -o <out.html>` | 編譯 `.json` / `.jianpu.txt` / `.musicxml` / `.mxl` / `.mid` → 互動 HTML5 ＋ MuseScore |
| `any2score library [-d out]` | 掃描生成的 `.html` 樂譜建立可搜尋歌本首頁 `index.html` |
| `any2score doctor` | 檢查 Python、MuseScore 4、音訊工具、Harness 與 LLM 設定 |

---

## 開發與測試

```bash
uv sync --extra dev
uv run pytest -v
uv run ruff check src tests
```

詳見 [CONTRIBUTING.md](CONTRIBUTING.md)，本專案採 [MIT License](LICENSE) 授權。
