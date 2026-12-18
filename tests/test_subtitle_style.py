import copy

import pytest

from karoki.karaoke import write_ass
from karoki.subtitle_style import DEFAULT_STYLE, validate_style


@pytest.mark.parametrize("settings", [
    {"font_family":"Injected,font"}, {"font_family":{}}, {"font_size":True}, {"font_size":47}, {"font_size":121},
    {"vertical_position":901}, {"ruby_scale":float("nan")}, {"primary_color":"{\\kf10}"},
    {"highlight_color":"#FFAA00"}, {"unknown":1},
    {"background_opacity":True}, {"background_opacity":101}, {"background_opacity":-1}, {"background_opacity":30.5},
])
def test_invalid_appearance_never_enters_ass(settings):
    with pytest.raises(ValueError):
        validate_style(settings)


def test_appearance_changes_colors_and_position_without_retiming(tmp_path):
    lines=[{"text":"sung", "start_ms":5000,"end_ms":6500, "units":[
        {"text":"sung","char_start":0,"char_end":4,"start_ms":5000,"end_ms":6500}]}]
    original=copy.deepcopy(lines)
    first,second=tmp_path/'first.ass',tmp_path/'second.ass'
    write_ass(lines,first,style=DEFAULT_STYLE)
    write_ass(lines,second,style=DEFAULT_STYLE|{"font_family":"Songti SC","font_size":90,
        "vertical_position":700,"highlight_color":"3366FF","primary_color":"CCFFCC"})
    text=second.read_text()
    assert "Style: Lyrics,Songti SC,90,&H00FF6633&,&H00CCFFCC&" in text
    assert "\\pos(768.00,700)" in text and "\\kf150" in text
    times=lambda p:[row.split(',')[1:3] for row in p.read_text().splitlines() if row.startswith('Dialogue:')]
    assert times(first)==times(second)
    assert lines==original


def test_ruby_style_uses_selected_font_metrics_and_preserves_word_clock(tmp_path):
    from karoki.japanese_render import render_variant
    lines=[{"text":"私", "start_ms":5000,"end_ms":6500, "furigana":[
        {"surface":"私","char_start":0,"char_end":1,"reading_hiragana":"わたし"}],
        "units":[{"text":"私","char_start":0,"char_end":1,"start_ms":5000,"end_ms":6500}]}]
    original=copy.deepcopy(lines)
    p=tmp_path/'ruby.ass'
    render_variant(lines,'ruby',p,style=DEFAULT_STYLE|{"font_size":80,"vertical_position":700,"ruby_scale":.6})
    text=p.read_text()
    assert "\\pos(768.00,700)\\fs80" in text and "\\kf150" in text
    reading = next(row.split(",", 9) for row in text.splitlines()
                   if row.startswith("Dialogue: 1,") and "わたし" in row)
    assert "\\fs48\\shad0\\4a&HFF&}" in reading[9]
    assert reading[1:3] == ["0:00:01.00", "0:00:07.50"]
    assert "{\\k400}\u2060{\\kf150}わたし" in reading[9]
    assert "\\1c&H0000FFFF&\\2c&H00FFFFFF&" in reading[9]
    assert lines==original


def test_japanese_ending_cue_remains_one_notice_without_ruby_or_audio_retiming(tmp_path):
    from karoki.japanese_render import render_variant
    lines=[{"text":"私", "start_ms":5000,"end_ms":6500,
            "units":[{"char_start":0,"char_end":1,"start_ms":5000,"end_ms":6500}]}]
    cue={"kind":"section_end","start_ms":6500,"end_ms":20000,"text":"本段歌词结束"}
    p=tmp_path/'ending-ruby.ass'
    readings = {"ruby": [{"display_mode": "ruby", "ruby_annotations": [
        {"char_start": 0, "char_end": 1, "surface": "私", "reading_hiragana": "わたし"}]}]}
    render_variant(lines, 'ruby', p, ending_cue=cue, readings=readings)
    text=p.read_text()
    assert text.count("本段歌词结束")==1
    assert "0:00:07.50,0:00:20.00,Notice" in text
    assert "\\kf150" in text


@pytest.mark.parametrize('opacity,alpha,box',[(0,None,'1'),(30,'B2','4'),(100,'00','4')])
def test_background_follows_text_and_can_be_disabled_without_a_footer(tmp_path,opacity,alpha,box):
    lines=[{"text":"one line","start_ms":1000,"end_ms":4000}]
    path=tmp_path/'background.ass'
    write_ass(lines,path,style={"background_opacity":opacity})
    text=path.read_text()
    row=next(row for row in text.splitlines() if row.startswith('Style: Lyrics')).split(',')
    assert row[15]==box
    if alpha is not None:assert row[6]==f'&H{alpha}221814'
    assert row[5]=='&H00121021'
    assert not any(row.startswith('Dialogue:') and row.split(',')[3] in ('Panel','LocalPanel') for row in text.splitlines())
    assert '\\p1' not in text
    assert '0:00:00.00,0:00:01.00' in text
    assert '0:00:01.00,0:00:05.00' in text


def test_opaque_body_has_horizontal_inset_without_padding_ruby(tmp_path):
    path = tmp_path / "sample.ass"
    line = {"text": "Sample ending", "start_ms": 12000, "end_ms": 16000}
    for opacity in (30, 0):
        write_ass([line], path, style=DEFAULT_STYLE | {"background_opacity": opacity})
        body = [row for row in path.read_text().splitlines() if row.startswith("Dialogue:") and ",Lyrics," in row]
        notices = [row for row in path.read_text().splitlines() if ",Notice," in row]
        assert body and notices
        assert all((r"\xshad14" in row) == bool(opacity) for row in body + notices)
