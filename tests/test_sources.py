"""Tests for deterministic text Jianpu parser & web chord chart extractors."""

from pathlib import Path

from bs4 import BeautifulSoup

from any2score.sources.jianpu import looks_like_jianpu_text, parse_jianpu_text
from any2score.sources.web_chord import (
    _extract_generic_chord_html,
    is_chord_line,
    parse_chord_chart_text,
)
from any2score.validator import validate_score


def test_parse_jasmine_flower_jianpu_example() -> None:
    example = Path("examples/jasmine_flower.jianpu.txt").read_text(encoding="utf-8")
    assert looks_like_jianpu_text(example)
    score = parse_jianpu_text(example)
    assert score.title.startswith("茉莉花")
    assert score.key == "C"
    assert score.time_signature == "4/4"
    assert len(score.measures) == 13
    val = validate_score(score)
    assert val.is_valid, val.format_report()
    # Verify lyrics and chords attached cleanly
    assert score.measures[0].chords[0].symbol == "C"
    assert score.measures[0].notes[0].lyric == "好"
    assert score.measures[-1].chords[0].symbol == "Cadd9"


def test_jianpu_triplets_ties_and_pickup() -> None:
    text = """
Title: Triplet Tie Test
1=G 4/4 BPM=90
5/ 6/ | [G] 1 3(2 3 2) 1 - ~ | [D7] 1 7, 6, 5, ||
L: 啊 喔 好 呀 呀 呀 嗯 結束 啦
"""
    score = parse_jianpu_text(text)
    assert score.measures[0].pickup is True
    assert score.measures[1].notes[-1].tie == "start"
    assert score.measures[2].notes[0].tie == "stop"
    val = validate_score(score)
    assert val.is_valid, val.format_report()


def test_chord_over_lyrics_and_chordpro_parsing() -> None:
    assert is_chord_line("C       Am7     Fmaj7   G7")
    assert not is_chord_line("故事的小黃花 從出生那年就飄著")

    sheet = """
Title: 晴天測試
Key: G
Capo: 0

[Verse 1]
G       Em7     C       D
故事的小黃花    從出生那年就飄著
"""
    item = parse_chord_chart_text(sheet)
    assert item.title == "晴天測試"
    assert item.key == "G"
    assert len(item.chord_lines) == 1
    assert item.chord_lines[0].chords == ["G", "Em7", "C", "D"]
    assert "[G]" in item.chord_lines[0].inline_text


def test_html_ruby_and_chord_span_extraction() -> None:
    html_doc = """
    <html><head><title>Demo Song - U-FRET</title></head>
    <body><div class="chord-sheet">
      <p><ruby>夜空<rt>Am7</rt></ruby>の<ruby>星<rt>Fmaj7</rt></ruby>に<ruby>願い<rt>G7</rt></ruby>を<ruby>込める<rt>C</rt></ruby></p>
    </div></body></html>
    """
    soup = BeautifulSoup(html_doc, "html.parser")
    item = _extract_generic_chord_html(soup, "https://example.com/song")
    assert item.title == "Demo Song"
    all_chords = [c for line in item.chord_lines for c in line.chords]
    assert all_chords == ["Am7", "Fmaj7", "G7", "C"]
