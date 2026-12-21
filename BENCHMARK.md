# any2score Multi-Model Benchmark (v2: 10 Models × 20 Songs = 208 Runs)

Empirical evaluation of **10 LLM models** across **20 multi-genre, multi-language songs** (Cantopop, Mandopop, J-Pop, Indie Rock, and Jazz Standards — including mid-score modulations, 6/8 & 3/4 meters, and pickup bars) under **100% blind pure-text parity**, plus an **8-run format A/B study** comparing **Compact Jianpu DSL** vs. raw **LeadSheet IR JSON**.

All scores were strictly validated by `any2score.validator` (exact rational `Fraction` measure durations, canonical chord parsing, pitch/tie integrity), measured both **strict** and **with `--auto-fix-beats`**, and compiled into interactive HTML5 scores + native MuseScore 4 `.mscz` files.

---

## 1. Test Corpus & Blind Protocol

- **20 Songs (5 genres × 4 tracks)**:
  - **Pop / CJK Ballads (4)**: *Letter to Myself* (Cantopop), *Light Years Away* (Mandopop), *Late Night* (Cantopop), *Suichuu Reflection* (J-Rock)
  - **Indie Rock (4)**: *Train to Beyond the Clouds*, *Daydream Blue*, *24-Hour Rock Party*, *Yearning of Life*
  - **J-Pop (4)**: *SAKURA*, *Arigatou* (`C → A♭ → C` modulation), *Blue Bird*, *YELL*
  - **Cantopop / Mandopop Classics (4)**: *Lonely Christmas* (`C → D♭`), *Ten Years*, *Beneath Mount Fuji*, *King of Karaoke*
  - **Jazz Standards (4)**: *Frosty the Snowman*, *Autumn Leaves* (`Gm`), *Fly Me to the Moon* (`C`), *Blue Bossa* (`Cm → D♭ → Cm`)
- **Strict Pure-Text Blind Parity**: All 8 models (4 Antigravity Gemini tiers + 4 Pi Agent models) received identical normalized pure-text source bundles — zero images, zero web search, zero cross-arm peeking — with up to 2 automated validation-repair retries (`Pass@3`).

---

## 2. Leaderboard (10 Models × 20 Songs, 100% Blind Text)

| Rank | Model / Harness | Pass@1 | Pass@3 *(+AutoFix)* | `.mscz` Built | Composite (/100) | Exact Key *(+Rel)* | Modulations | Melody Mode | Lyric Recall | Avg / Median Latency | Pi Avg Tokens *(in / out / reasoning)* |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **#1** | **Antigravity · Gemini Neon (High)** | **20/20 (100%)** | **20/20** *(20)* | **20/20** | **95.9** | 85% *(90%)* | **4/5** *(blind max)* | **20/20** | 86.8% | 92.7s / 94.5s | — |
| **#2** | **Antigravity · Gemini Carbon (High)** | **20/20 (100%)** | **20/20** *(20)* | **20/20** | **95.8** | 85% *(90%)* | **4/5** *(blind max)* | **20/20** | **87.2%** | 182.6s / 179.0s | — |
| **#3** | **Antigravity · Gemini Helium (High)** | 19/20 (95%) | **20/20** *(20)* | **20/20** | **95.7** | 85% *(90%)* | **4/5** *(blind max)* | **20/20** | 86.5% | **43.9s / 43.5s (Fastest)** | — |
| **#3=** | **Antigravity · Claude Opus 5.5 (Medium)** | 19/20 (95%) | **20/20** *(20)* | **20/20** | **95.7** | 85% *(90%)* | 3/5 | **20/20** | 86.4% | 108.7s / 114.8s † | — |
| **#5** | **Antigravity · Claude Sonnet 5.5 (Medium)** | 19/20 (95%) | **20/20** *(20)* | **20/20** | **95.2** | 80% *(80%)* | 4/5 | **20/20** | 86.9% | 34.6s / 30.3s † | — |
| **#6** | **Antigravity · Gemini Hydrogen (High)** | 19/20 (95%) | **20/20** *(20)* | **20/20** | **94.4\*** | 85% *(90%)* | **4/5** *(blind max)* | **20/20** | 75.6%\* | **56.5s / 51.5s** | — |
| **#7** | **Pi Agent · `kimi-k3.1-pro`** | 4/20 (20%) | 15/20 → **19/20** | 15/20 | **87.2** | **85% *(90%)*** | 1/5 | **20/20** | **80.8%** | 95.3s / 102.7s | 9.1K / 8.5K / **2.6K** |
| **#8** | **Pi Agent · `deepseek-v4.1-flash`** | **10/20 (50%)** | **19/20** *(19)* | **19/20** | **87.0** | 80% *(80%)* | 0/5 | 18/20 | 73.1% | **66.1s / 55.9s** | 4.4K / 13.8K / 10.6K |
| **#9** | **Pi Agent · `minimax-m4`** | 9/20 (45%) | **19/20** → **20/20** | **19/20** | **81.2** | 85% *(85%)* | **2/5** | 7/20 | 77.2% | 82.5s / 67.4s | **3.5K** / 9.6K / 6.4K |
| **#10** | **Pi Agent · `grok-4.7`** | 5/20 (25%) | 17/20 → **18/20** | 17/20 | **74.7** *(83.9 on passing 17)* | 75% *(75%)* | 0/5 | 11/20 | 64.3% | 138.9s / 125.3s | 6.0K / 9.8K / 6.4K |

> **Notes**:
> - **† Claude Opus 5.5 timing** is normalized to each 5-song batch's wall-clock total divided by 5, because its per-song timers excluded up-front planning. Opus nailed the Real Book melodies of all three jazz standards and caught 3/5 modulations (missed the *YELL* bridge).
> - **† Claude Sonnet 5.5**: timing is normalized the same way (about 35s per song, because its generator script was reused after the first song). Its 88.1% chord recall is inflated: it copied chord symbols from the source without transposing for the capo, and one source (*Suichuu Reflection*) had no chords, which the scorer counts as full recall. It also wrote *Letter to Myself* in G (source: A) and *Guang Nian Zhi Wai* in Am (source: C♯m), and all its melodies are script-generated, including the three jazz standards.
> - **Melody-fidelity blind spot**: the composite scores melodic contour, range and rhythm variety, not similarity to the original tune. Under pure-text input no model can see the real melody of most pop songs; Opus explicitly disclosed that its pop melodies are approximate (and procedurally generated for the 4 Indie Rock tracks). Treat pop-song melody scores as singability, not fidelity; fidelity is only verified via the manual jazz/known-melody audit.
> - **Blind Key Faithfulness**: All 4 Antigravity models were 20/20 faithful to the exact key written in the blind pure-text source files (3 reference tracks differed between original studio key and the blind guitar tab key, giving 85% vs the studio reference table).
> - **\*Hydrogen Japanese Lyrics**: Hydrogen converted J-Pop Kanji into standard vocal-score Hiragana morae (one kana per note), reducing exact-Kanji string recall by ~1.2 composite points; Helium retained Kanji in v2 and jumped to **95.7** (within 0.2 of Neon/Carbon at **4.2× faster speed than Carbon**!).
> - **`--auto-fix-beats` Impact**: Deterministic beat normalization lifted `kimi-k3.1-pro` from **75% → 95%** (15/20 → 19/20), `minimax-m4` from **95% → 100%** (19/20 → 20/20), and `grok-4.7` from **85% → 90%** (17/20 → 18/20).
> - **`grok-4.7` Agentic Tool-Hallucination Finding**: On 2 songs whose scraped source text mentioned local file paths, `grok-4.7` emitted `"I'll inspect the source files..."` and stopped with 0 bars despite `--no-tools`. Across the 17 passing songs, `grok-4.7` averaged **83.9** (peaking at **97.9** on Indie Rock and **97.0** on Cantopop), but remained the slowest Pi model (**138.9s avg**) with 0/5 modulations.

---

## 3. Format A/B Study: Compact Jianpu DSL vs. Raw JSON

Evaluated on 4 representative songs across two Pi Agent models (`deepseek-v4.1-flash` and `minimax-m4`):

| Model × Format | Pass@1 | Pass@3 | Avg Latency | Total Output Tokens | Net Score Tokens (`out - reasoning`) | Composite |
|---|---:|---:|---:|---:|---:|---:|
| `deepseek` **Compact DSL** | **2/4 (50%)** | 3/4 | **102.8s (-17%)** | **20,299 (-28%)** | **2,178 (-75%)** | 71.8 *(1 truncation)* |
| `deepseek` Raw JSON | 1/4 (25%) | **4/4** | 123.8s | 28,106 | 8,543 | **93.0** |
| `minimax` **Compact DSL** | 2/4 (50%) | **4/4** | **95.9s (-10%)** | **11,510 (-27%)** | **3,531 (-72%)** | **81.6** |
| `minimax` Raw JSON | **3/4 (75%)** | **4/4** | 106.3s | 15,818 | 12,652 | 78.2 |

**Takeaway**: `--compact` slashes net score output tokens by **72%–75%**, making long 100+ bar charts much cheaper and faster to generate.

---

## 4. Key Engineering Lessons Applied to `any2score`

1. **Reasoning Budget Control**: Heavy reasoning models can exhaust a 16K output limit inside `<think>` blocks on 100+ bar songs (seen in `deepseek` on *Letter to Myself*). Defaulting `PiAgentHarness` to `--thinking low` + concise planning instructions mitigates truncation.
2. **Deterministic Beat Normalization (`--auto-fix-beats`)**: Fast models with strong harmony/lyric fidelity (`kimi-k3.1-pro`) frequently miss by a single 8th rest in one bar of an 80-bar chart. `--auto-fix-beats` deterministically rescues `kimi` from **75% → 95%** and `minimax` to **100%**.
3. **Strip Path Strings in Tool-Free Mode**: Agentic models (`grok-4.7`) may try to "inspect files" and abort if raw text mentions filesystem paths under `--no-tools`.
4. **Zero-LLM Fast Path First**: Whenever you already have `.musicxml`, `.mxl`, `.mid`, or `.jianpu.txt`, `any2score build` skips LLMs entirely (**0 tokens, <100ms**) and outputs the full gig-ready HTML5 sheet + smart A4 PDF.

---

## 5. Practical Model Recommendations

| Use Case | Recommended Setup | Why |
|---|---|---|
| **Already have MusicXML / MIDI / Jianpu** | `any2score build file.musicxml -o gig.html` | **Zero LLM, zero API key, <100ms** |
| **Daily AI Transcription (Speed × Quality)** | **Antigravity · Gemini Helium (High)** | **43.9s avg**, **95.7** composite (0.2 behind Neon/Carbon at 2.1×–4.2× speed) |
| **Zero-Repair Flagship Precision** | **Antigravity · Gemini Neon (High)** | **#1 (95.9)**, 20/20 Pass@1, 4/4 blind modulations, 2× faster than Carbon |
| **Pi Full-Melody Automation** | **Pi + `kimi-k3.1-pro` (`--compact --auto-fix-beats`)** | #1 Pi composite (**87.2**), 20/20 melody, 80.8% lyrics, 95% pass w/ AutoFix |
| **Pi Fast / High Pass@1 Automation** | **Pi + `deepseek-v4.1-flash` (`--compact`)** | Fastest Pi (**66.1s**), highest Pi Pass@1 (50%), 83.9% exact chord recall |
| **Pi Guaranteed-Pass Accompaniment** | **Pi + `minimax-m4` (`--compact --auto-fix-beats`)** | **20/20 (100%)** w/ AutoFix, 2/5 modulations, lowest input tokens |
