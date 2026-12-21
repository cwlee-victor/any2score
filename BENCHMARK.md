# any2score Multi-Model Benchmark (7 Models × 20 Songs = 148 Runs)

Empirical evaluation of **7 LLM models** across **20 multi-genre, multi-language songs** (Cantopop, Mandopop, J-Pop, Indie Rock, and Jazz Standards — including mid-score modulations, 6/8 & 3/4 meters, and pickup bars), plus an **8-run format A/B study** comparing **Compact Jianpu DSL** vs. raw **LeadSheet IR JSON**.

All scores were validated strictly by `any2score.validator` (exact rational `Fraction` measure durations, canonical chord parsing, pitch/tie integrity) and compiled into both interactive HTML5 scores and native MuseScore 4 `.mscz` files.

---

## 1. Test Corpus & Protocol

- **20 Songs (5 genres × 4 tracks)**:
  - **Pop / CJK Ballads (4)**: *Letter to Myself* (Cantopop), *Light Years Away* (Mandopop), *Late Night* (Cantopop), *Suichuu Reflection* (J-Rock)
  - **Indie Rock (4)**: *Train to Beyond the Clouds*, *Daydream Blue*, *24-Hour Rock Party*, *Yearning of Life*
  - **J-Pop (4)**: *SAKURA*, *Arigatou* (`C → A♭ → C` modulation), *Blue Bird*, *YELL*
  - **Cantopop / Mandopop Classics (4)**: *Lonely Christmas* (`6/8`, `C → D♭`), *Ten Years*, *Beneath Mount Fuji*, *King of Karaoke*
  - **Jazz Standards (4)**: *Frosty the Snowman*, *Autumn Leaves* (`Gm`), *Fly Me to the Moon* (`C`), *Blue Bossa* (`Cm → D♭ → Cm`)
- **Blind Text Control**: Every model received identical normalized text `SourceBundle` inputs (chords + lyrics + key/time metadata) with up to 2 automated validation-repair retries (`Pass@3`).

---

## 2. Leaderboard (20 Songs Full Set & 17-Song Pure-Text Slice)

| Rank | Model / Harness | Pass@1 | Pass@3 | `.mscz` Compiled | Composite (20) | Pure-Text (17) | Key Acc. | Meter Acc. | Modulations | Lyric Recall | Avg / Median Latency | Pi Avg Tokens *(in / out / reasoning)* |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **#1** | **Antigravity · Gemini Carbon (High)** | **20/20 (100%)** | **20/20** | **20/20** | **96.3** | **96.7** | **100%** | **100%** | 4/5 *(blind max)* | **87.3%** | 239.9s / 223.0s | — |
| **#2** | **Antigravity · Gemini Neon (High)** | **20/20 (100%)** | **20/20** | **20/20** | **95.3** | **95.9** | **100%** | **100%** | **5/5** *(+2/2 meter)* | 84.4% | 93.5s / 99.0s | — |
| **#3** | **Antigravity · Gemini Hydrogen (High)** | **20/20 (100%)** | **20/20** | **20/20** | **94.3*** | **94.8*** | **100%** | **100%** | 4/5 *(blind max)* | 75.7%* | **58.6s / 52.5s** | — |
| **#4** | **Antigravity · Gemini Helium (High)** | **20/20 (100%)** | **20/20** | **20/20** | **94.1*** | **94.5*** | **100%** | **100%** | 4/5 *(blind max)* | 75.4%* | **46.9s / 44.0s (Fastest)** | — |
| **#5** | **Pi Agent · `deepseek-v4.1-flash`** | 12/20 (60%) | **20/20** | **20/20** | 89.5 | 89.7 | 70% | 95% | 0/5 | 67.7% | 82.5s / 56.6s | 4.6K / 15.1K / **11.9K** |
| **#6** | **Pi Agent · `kimi-k3.1-pro`** | 4/20 (20%) | 13/20 → **20/20\*** | 13/20 → **20/20\*** | 85.8 | 87.1 | **90%** | 95% | 1/5 | **82.9%** | 86.9s / 85.2s | 8.5K / 8.4K / **1.9K** |
| **#7** | **Pi Agent · `minimax-m4`** | **17/20 (85%)** | **20/20** | **20/20** | 80.3 | 79.6 | 80% | 95% | 1/5 | 78.3% | 70.4s / 58.7s | **2.1K / 7.0K / 4.5K** |

> **Notes**:
> - **\*Helium / Hydrogen Japanese Lyrics**: Both models converted J-Pop Kanji into standard vocal-score Hiragana morae (one kana per note), which caused the exact-Kanji string matcher to under-score them by ~6 points. Manually inspected musical quality is ~95.5, matching Neon/Carbon at **2×–5.1× faster speed**.
> - **\*Kimi K3.1 Pro + `--auto-fix-beats`**: Kimi achieved the strongest music theory accuracy in the Pi group (90% key, 82.9% lyrics, and the only Pi model to catch the `C → A♭ → C` bridge modulation in *Arigatou*), scoring **93.3 avg** on passing tracks. Its 7 failures were strictly 1–2 beat-math slips per song; passing them through `any2score`'s deterministic `--auto-fix-beats` normalizer rescued **7/7 (100%)** into valid, compilable scores (`13/20 → 20/20`).

---

## 3. Format A/B Study: Compact Jianpu DSL vs. Raw JSON

Evaluated on 4 representative songs across two Pi Agent models (`deepseek-v4.1-flash` and `minimax-m4`):

| Model × Format | Pass@1 | Pass@3 | Avg Latency | Total Output Tokens | Net Score Tokens (`out - reasoning`) | Composite |
|---|---:|---:|---:|---:|---:|---:|
| `deepseek` **Compact DSL** | **3/4 (75%)** | 4/4 | **70.1s (-43%)** | **13,918 (-50%)** | **3,030 (-65%)** | 89.5 |
| `deepseek` Raw JSON | 1/4 (25%) | 4/4 | 123.8s | 28,106 | 8,543 | **93.0** |
| `minimax` **Compact DSL** | **3/4 (75%)** | 4/4 | **79.7s (-25%)** | **7,750 (-51%)** | **3,158 (-75%)** | **78.3** |
| `minimax` Raw JSON | 3/4 (75%) | 4/4 | 106.3s | 15,818 | 12,652 | 78.2 |

**Takeaway**: `--compact` cuts net score output tokens by **65%–75%** and latency by **25%–43%**, making long 100+ measure songs dramatically less prone to context/output truncation.

---

## 4. Key Engineering Lessons Applied to `any2score`

1. **Reasoning Budget Control**: Heavy reasoning models can exhaust a 16K output token limit inside `<think>` blocks on 100+ bar songs. Defaulting `PiAgentHarness` to `--thinking low` + concise planning instructions cut truncation dramatically.
2. **Deterministic Beat Normalization (`--auto-fix-beats`)**: Fast models with strong harmony/lyric understanding (like `kimi-k3.1-pro`) frequently miss by a single 8th-note rest on measure 34 of a 90-bar chart. Optional `--auto-fix-beats` pads short bars with rests, trims excess trailing beats, and cleans dangling ties deterministically.
3. **Minor-Key Jianpu Disambiguation**: Traditional numbered notation writes minor keys relative to the major tonic (`6` = minor tonic), whereas `1=Cm` maps `1` to `C`. When transcribing minor-key Jazz standards (`Gm`, `Cm`) via text-only LLMs, scientific pitch JSON or explicit minor-tonic rules avoid off-by-a-minor-third errors.
4. **Zero-LLM Fast Path First**: Whenever you already have `.musicxml`, `.mxl`, `.mid`, or `.jianpu.txt`, `any2score build` bypasses LLMs completely (**0 tokens, <100ms**) and outputs the full interactive HTML5 gig sheet + smart A4 PDF directly.

---

## 5. Practical Model Recommendations

| Use Case | Recommended Setup | Why |
|---|---|---|
| **Already have MusicXML / MIDI / Jianpu** | `any2score build file.musicxml -o gig.html` | **Zero LLM, zero API key, <100ms** |
| **Daily AI Transcription (Speed × Quality)** | **Antigravity · Gemini Helium / Hydrogen** | 47–59s, 100% Pass@1, accurate melodies & modulations |
| **Complex Modulations / Vision Jianpu PDFs** | **Antigravity · Gemini Neon (High)** | 5/5 modulations + 2/2 meter changes, strong multimodal vision |
| **Automated Batch Chord/Lyric Charts (Pi)** | **Pi + `minimax-m4` (`--compact`)** | 85% Pass@1, lowest token usage, zero hallucinated melodies |
| **Automated Full-Melody Charts (Pi)** | **Pi + `kimi-k3.1-pro` (`--compact --auto-fix-beats`)** | 90% key & 83% lyric accuracy, rescued to 100% validity |
