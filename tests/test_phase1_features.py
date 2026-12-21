"""Tests for Phase 1 upgrades: HTML modulations/loop/swing/diagrams, Compact Jianpu DSL, Jianpu page scraper, Songbook Hub."""

from pathlib import Path

from any2score.html_renderer import (
    prepare_html_payload,
    render_interactive_html,
    write_interactive_html,
)
from any2score.library import build_library_index
from any2score.sources.jianpu import parse_jianpu_text
from any2score.sources.media_links import (
    discover_jianpu_sheet_images,
    is_jianpu_webpage_url,
    is_spotify_url,
    is_youtube_url,
)
from any2score.validator import validate_score


def test_compact_jianpu_dsl_directives_modulation_dual_lyrics_and_slash() -> None:
    dsl = """
Title: Compact DSL Showcase
Key: 1=C
Time: 4/4
Tempo: 96

[Verse]
|: [C] 1 2 3 5 | [G] [Segno] 5 4 3 2 |
L1: 一 二 三 四 五 六 七 八
L2: 春 夏 秋 冬 東 南 西 北

[Transition]
[Time: 2/4] [F] x x | [Time: 4/4] [Key: Db] [1.] [Db] 1 2 3 5 :| [2.] [rit.] [Cue: End] [Db] 1 - - - ||
L1: 過 門 轉 調 一 二 完
"""
    score = parse_jianpu_text(dsl)
    assert score.key == "C"  # Initial key preserved despite mid-score [Key: Db]!
    val = validate_score(score)
    assert val.is_valid, val.format_report()

    # Check directives mapped accurately
    assert score.measures[0].repeat_start is True
    assert score.measures[0].notes[0].lyrics == ["一", "春"]
    assert score.measures[1].segno is True
    assert score.measures[2].time_signature == "2/4"
    assert score.measures[2].notes[0].is_slash is True
    assert score.measures[3].key == "Db"
    assert score.measures[3].ending == 1
    assert score.measures[3].repeat_end is True
    assert score.measures[4].ending == 2
    assert score.measures[4].rit is True
    assert score.measures[4].cue == "End"

    # Verify HTML payload captures mid-score key & meter changes and UI controls
    payload = prepare_html_payload(score)
    assert payload["bars"][2]["timeChange"] == {"beats": 2, "beatType": 4}
    assert payload["bars"][3]["keyChange"]["canonical"] == "Db"
    assert payload["bars"][3]["keyChange"]["fifths"] == -5

    html_out = render_interactive_html(score)
    assert 'id="chk-loop"' in html_out
    assert 'id="chk-swing"' in html_out
    assert 'id="chk-diagrams"' in html_out
    assert "drawKeySignatureChange" in html_out
    assert "resolveGuitarFrets" in html_out
    # Musician page-turning, stage mode, and smart V.S. PDF pagination controls
    assert 'data-view="scroll"' in html_out
    assert 'data-view="page"' in html_out
    assert 'data-view="spread"' in html_out
    assert 'id="chk-compact-pages"' in html_out
    assert 'id="chk-autoscroll"' in html_out
    assert 'id="btn-stage"' in html_out
    assert 'id="turn-cue-banner"' in html_out
    assert 'id="section-nav"' in html_out
    assert "planSmartPages" in html_out
    assert "翻頁預告 V.S." in html_out


def test_jianpu_strips_pipe_in_lyrics_and_rejects_dsml_xml() -> None:
    import pytest

    dsl = """
Title: Pipe Lyric Test
1=C 4/4 BPM=80
[C] 1 2 3 5 | [G] 5 4 3 2 ||
L: 一 二 三 四 | 五 六 七 八 |
"""
    score = parse_jianpu_text(dsl)
    lyrics = [n.lyric for m in score.measures for n in m.notes]
    assert lyrics == ["一", "二", "三", "四", "五", "六", "七", "八"]
    assert "|" not in lyrics

    garbage = '<｜DSML｜ invoke name="read_file">\n<｜DSML｜ parameter name="path">page_1.png</｜DSML｜ parameter>'
    with pytest.raises(ValueError, match="No Jianpu measures found"):
        parse_jianpu_text(garbage)


def test_media_link_detectors_and_jianpu_image_discovery() -> None:
    assert is_spotify_url("https://open.spotify.com/track/1TT5txDzWtg7OF8BhS1lWa")
    assert is_youtube_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert is_youtube_url("https://youtu.be/dQw4w9WgXcQ")
    assert is_jianpu_webpage_url("https://tw.everyonepiano.com/Number-15604.html")
    assert is_jianpu_webpage_url("https://www.pu13.com/jianpu/202311/836.html")

    ep_html = """
    <html><body>
      <img src="/public/2016sm/img/user.png" />
      <img data-original="/pianomusic/016/0015604/0015604-j-b-1.png" />
      <img src="/pianomusic/016/0015604/0015604-j-b-2.png" />
      <img src="/pianomusic/016/0015604/0015604-j-s-1.png" />
    </body></html>
    """
    imgs = discover_jianpu_sheet_images(ep_html, "https://tw.everyonepiano.com/Number-15604.html")
    assert imgs == [
        "https://tw.everyonepiano.com/pianomusic/016/0015604/0015604-j-b-1.png",
        "https://tw.everyonepiano.com/pianomusic/016/0015604/0015604-j-b-2.png",
    ]


def test_songbook_library_hub_builder(tmp_path: Path) -> None:
    score = parse_jianpu_text(Path("examples/jasmine_flower.jianpu.txt").read_text(encoding="utf-8"))
    write_interactive_html(score, tmp_path / "jasmine.html")
    (tmp_path / "jasmine.pdf").write_bytes(b"%PDF-1.4")

    idx_path, entries = build_library_index(tmp_path)
    assert idx_path.exists()
    assert len(entries) == 1
    assert entries[0].title.startswith("茉莉花")
    assert entries[0].pdf_name == "jasmine.pdf"
    idx_text = idx_path.read_text(encoding="utf-8")
    assert "jasmine.html" in idx_text
    assert "any2score 個人歌本" in idx_text
