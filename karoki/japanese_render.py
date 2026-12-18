from functools import lru_cache
import logging
import math
import sys
from pathlib import Path
from karoki.karaoke import (background_padding, countdown_body, display_sweep_line, ktv_plan, line_fill_text, punctuation_text,
                            sweep_text, sweep_ruby_text, write_ass)


@lru_cache(maxsize=64)
def _font(size: int, family: str = "Arial Unicode MS"):
    from fontTools.ttLib import TTFont
    from PIL import ImageFont
    from karoki.subtitle_style import font_path
    # Match the bold face selected by the project's CoreText/libass provider.
    index = {"Arial Unicode MS": 0, "Hiragino Sans GB": 2, "Songti SC": 1}[family]
    path = font_path(family)
    if path.endswith(".otf"):
        index = 0
    font = ImageFont.truetype(path, size, index=index)
    metrics = getattr(_font, "_ass_metrics", {})
    if (path, index) not in metrics:
        with TTFont(path, fontNumber=index, lazy=True, checkChecksums=0) as face:
            em = face["head"].unitsPerEm
            ascent, descent = face["OS/2"].usWinAscent, face["OS/2"].usWinDescent
            postscript_name = face["name"].getDebugName(6)
        if ascent + descent <= 0:
            raise ValueError("The selected subtitle font has no usable libass Win metrics")
        metrics[path, index] = (em / (ascent + descent), postscript_name)
        _font._ass_metrics = metrics
    font._ass_advance_scale, font._ass_font_name = metrics[path, index]
    return font


def _fit(text: str, default: int, family: str = "Arial Unicode MS", width_scale: float = 1) -> int:
    width = _advance(text, default, family) * width_scale
    size = min(default, max(16, int(default * min(1, 1720 / max(1, width)))))
    # Keep the usual lower bound unless an unusually long row or tall
    # viewport still cannot fit. Preserve the text rather than clipping it.
    while size > 1 and _advance(text, size, family) * width_scale > 1720:
        size -= 1
    return size


def _advance(text: str, size: int, family: str = "Arial Unicode MS") -> float:
    font = _font(size, family)
    # Measure the literal glyphs emitted by escape(), including its existing
    # full-width replacements for ASS syntax characters.
    text = text.replace("\\", "＼").replace("{", "｛").replace("}", "｝")
    # libass uses OS/2 Win ascent+descent for REAL_DIM requests. Pillow's
    # rounded hhea metrics differ substantially for Songti and Hiragino.
    return font.getlength(text) * font._ass_advance_scale


def _ruby_font_size(size: int, scale: float) -> int:
    """Retain the normal reading minimum except when the whole row needs a tiny fit."""
    return max(12, round(size * scale)) if size >= 16 else max(1, round(size * scale))


def _ruby_layout(text: str, annotations: list[dict], default: int, scale: float,
                 family: str, width_scale: float = 1, outline: float = 3,
                 body_outline: float = 4) -> tuple[int, dict[int, float], int, list[float]]:
    """Allocate each source block's combined body/ruby footprint, then fit the row."""
    for size in range(_fit(text, default, family, width_scale), 0, -1):
        ruby_size = _ruby_font_size(size, scale)
        widths = [_advance(part["reading_hiragana"], ruby_size, family) * width_scale for part in annotations]
        padding = {}
        for part, reading_width in zip(annotations, widths):
            start, end = part["char_start"], part["char_end"]
            body_width = _advance(text[start:end], size, family) * width_scale
            # Reserve the reading's box/outline and the neighbouring body's
            # outline, including unannotated kana rather than only other ruby.
            half_extra = max(0, reading_width + 2 * (outline + body_outline) * width_scale - body_width) / 2
            for boundary in (start, end):
                padding[boundary] = padding.get(boundary, 0) + half_extra
        padding = {boundary: value for boundary, value in padding.items() if value > 0}
        width = _advance(text, size, family) * width_scale + sum(padding.values())
        left = 960 - width / 2
        centers = [left + (_advance(text[:part["char_start"]], size, family) +
                          _advance(text[:part["char_end"]], size, family)) * width_scale / 2 +
                   sum(value for boundary, value in padding.items() if boundary <= part["char_start"])
                   for part in annotations]
        left = min([960 - width / 2] + [x - w / 2 - outline * width_scale for x, w in zip(centers, widths)])
        right = max([960 + width / 2] + [x + w / 2 + outline * width_scale for x, w in zip(centers, widths)])
        if left >= 100 and right <= 1820:
            break
    # ASS spacing is in PlayRes units; unlike font advances it is not scaled
    # by the video's glyph-aspect correction. Keep these units separate.
    return size, padding, ruby_size, centers


def _spaced_sweep(body: str, padding: dict[int, float]) -> str:
    """Insert width-only block padding without splitting or retiming karaoke units."""
    import re
    if not padding:
        return body
    pieces, cursor = [], 0
    def spacer(boundary):
        value = padding.get(boundary, 0)
        return "{\\fsp" + f"{value:.4f}" + "}\u2060{\\fsp0}" if value else ""
    for token in re.findall(r"\{[^}]*\}|.", body, re.DOTALL):
        if token.startswith("{") or token == "\u2060":
            pieces.append(token)
        else:
            pieces.extend((spacer(cursor), token))
            cursor += 1
    pieces.append(spacer(cursor))
    return "".join(pieces)


def _span_sweep_bounds(text, start, end, size, family, padding, width_scale, origin):
    """Return the same physical clip boundaries for a word or its source subspan."""
    left = math.floor(origin + _advance(text[:start], size, family) * width_scale +
                      sum(value for boundary, value in padding.items() if boundary <= start))
    right = math.ceil(origin + _advance(text[:end], size, family) * width_scale +
                      sum(value for boundary, value in padding.items() if boundary < end))
    return left, right


def _inside_interval(item, onset, finish):
    start, end = item.get("start_ms"), item.get("end_ms")
    return (type(start) in (int, float) and type(end) in (int, float)
            and math.isfinite(start + end) and onset <= start < end <= finish)


def _supported_ctc_detail(item):
    # Match the existing low-posterior diagnostic boundary. This is a
    # conservative display-detail gate, not a probability of timing accuracy.
    score = item.get("score")
    return type(score) in (int, float) and math.isfinite(score) and .1 <= score <= 1


def _literal_kana_source_span(unit):
    """Recognize a literal source mapping without inferring a pronunciation."""
    from karoki.japanese import _KANA, _hiragana

    surface, reading, parts = unit.get("text"), unit.get("reading"), unit.get("subunits")
    if (not isinstance(surface, str) or not isinstance(reading, str)
            or not _KANA.fullmatch(_hiragana(surface)) or _hiragana(surface) != _hiragana(reading)
            or not isinstance(parts, list) or not parts):
        return False
    for item in [unit, *parts]:
        if (not isinstance(item, dict) or item.get("estimated") or item.get("timestamp_repaired")
                or item.get("repaired")):
            return False
    return all(isinstance(part.get("text"), str) and isinstance(part.get("reading"), str)
               and part.get("reading_source") == "literal_surface"
               and _KANA.fullmatch(_hiragana(part["text"]))
               and _hiragana(part["text"]) == _hiragana(part["reading"])
               and type(part.get("score")) in (int, float) and math.isfinite(part["score"])
               and 0 <= part["score"] <= 1
               and type(part.get("start_ms")) in (int, float) and type(part.get("end_ms")) in (int, float)
               and math.isfinite(part["start_ms"] + part["end_ms"])
               and part["start_ms"] // 10 < part["end_ms"] // 10 for part in parts)


def _measured_subunits(line, unit, *, literal_kana=False):
    """Accept complete CTC source spans; retain the parent when metadata is stale."""
    literal_kana = literal_kana and _literal_kana_source_span(unit)
    text, parts = line["text"], unit.get("subunits")
    start, end = unit.get("char_start"), unit.get("char_end")
    onset, finish, reading = unit.get("start_ms"), unit.get("end_ms"), unit.get("reading")
    if (not isinstance(parts, list) or not parts or type(start) is not int or type(end) is not int
            or not 0 <= start < end <= len(text) or unit.get("text") != text[start:end]
            or not isinstance(reading, str) or not reading or unit.get("timing_source") not in ("mms_ctc", "omni_ctc")
            or type(onset) not in (int, float) or type(finish) not in (int, float)
            or not math.isfinite(onset + finish) or finish <= onset):
        return None
    cursor, clock, readings = start, onset, []
    for part in parts:
        if not isinstance(part, dict):
            return None
        left, right = part.get("char_start"), part.get("char_end")
        if (type(left) is not int or type(right) is not int or left != cursor or not left < right <= end
                or part.get("text") != text[left:right] or not isinstance(part.get("reading"), str)
                or not part["reading"] or part.get("timing_source") not in ("mms_ctc", "omni_ctc")
                or not literal_kana and not _supported_ctc_detail(part)
                or not _inside_interval(part, clock, finish)):
            return None
        cursor, clock = right, part["end_ms"]
        readings.append(part["reading"])
    if (cursor != end or "".join(readings) != reading
            or parts[0]["start_ms"] != onset or parts[-1]["end_ms"] != finish):
        return None
    from karoki.japanese import _hiragana
    for annotation in line.get("furigana", []) or []:
        if not isinstance(annotation, dict):
            continue
        left, right = annotation.get("char_start"), annotation.get("char_end")
        if type(left) is not int or type(right) is not int or not start <= left < right <= end:
            continue
        covered = [part for part in parts if part["char_start"] < right and part["char_end"] > left]
        # A source reading enters the CTC target as hiragana with its
        # iteration marks spelled out (こゝろ is こころ); compare that form.
        source = annotation.get("reading_hiragana")
        if (not covered or covered[0]["char_start"] != left or covered[-1]["char_end"] != right
                or not isinstance(source, str)
                or "".join(part["reading"] for part in covered) != _hiragana(source)):
            return None
    return parts


def literal_kana_sweep_line(line):
    """Use only complete literal-kana child clocks for the default body sweep."""
    units = []
    for unit in line.get("units", []):
        parts = (_measured_subunits(line, unit, literal_kana=True)
                 if _literal_kana_source_span(unit) else None)
        units.extend(parts if parts is not None else [unit])
    return line | {"units": units}


def _source_sweep_line(line):
    """Choose one complete measured representation per word, without mixing clocks."""
    units = []
    for unit in line.get("units", []):
        parts = _measured_subunits(line, unit)
        literal = parts is None
        if literal:
            # Literal kana already has an exact source mapping. Preserve its
            # saved pauses rather than sweeping a coarse word across them.
            parts = _measured_subunits(line, unit, literal_kana=True)
        units.extend([part | {"_ctc_source_subunit": not literal} for part in parts]
                     if parts is not None else [unit])
    return line | {"units": units}


def _measured_ruby_text(line, annotation, event_start, colors):
    """Use saved reading CTC spans only when they exactly cover the current ruby."""
    left, right = annotation["char_start"], annotation["char_end"]
    parts = [unit for unit in line.get("units", [])
             if type(unit.get("char_start")) is int and type(unit.get("char_end")) is int
             and unit["char_start"] < right and unit["char_end"] > left]
    if not parts or parts[0]["char_start"] != left or parts[-1]["char_end"] != right:
        return None
    source_cursor, reading_cursor, clock, readings, units = left, 0, None, [], []
    for part in parts:
        reading, measured = part.get("reading"), part.get("reading_units")
        if (not part.get("_ctc_source_subunit") or part["char_start"] != source_cursor
                or not isinstance(reading, str) or not reading
                or not isinstance(measured, list) or not measured
                or part.get("timing_source") not in ("mms_ctc", "omni_ctc")):
            return None
        onset, finish = part.get("start_ms"), part.get("end_ms")
        if (type(onset) not in (int, float) or type(finish) not in (int, float)
                or not math.isfinite(onset + finish) or finish <= onset or clock is not None and onset < clock):
            return None
        cursor, part_clock = 0, onset
        for measured_unit in measured:
            if not isinstance(measured_unit, dict):
                return None
            start, end = measured_unit.get("reading_start"), measured_unit.get("reading_end")
            if (type(start) is not int or type(end) is not int or start != cursor or not start < end <= len(reading)
                    or measured_unit.get("reading") != reading[start:end]
                    or measured_unit.get("timing_source") not in ("mms_ctc", "omni_ctc")
                    or not _supported_ctc_detail(measured_unit)
                    or not _inside_interval(measured_unit, part_clock, finish)):
                return None
            units.append({"char_start": reading_cursor + start, "char_end": reading_cursor + end,
                          "start_ms": measured_unit["start_ms"], "end_ms": measured_unit["end_ms"]})
            cursor, part_clock = end, measured_unit["end_ms"]
        if (cursor != len(reading) or measured[0]["start_ms"] != onset
                or measured[-1]["end_ms"] != finish):
            return None
        source_cursor, reading_cursor, clock = part["char_end"], reading_cursor + len(reading), finish
        readings.append(reading)
    from karoki.reading_timing import _LONG_VOWELS
    # CTC measured the pronunciation, which writes a vowel that lengthens the
    # previous mora as ー (とうきょう is とーきょー). The ruby keeps its written
    # kana on the same clocks; any other difference is a stale mapping.
    reading, written = "".join(readings), annotation["reading_hiragana"]
    if (not isinstance(written, str) or len(reading) != len(written)
            or any(said != wrote and (said != "ー" or wrote not in _LONG_VOWELS) for wrote, said in zip(written, reading))
            or units[0]["start_ms"] // 10 < event_start // 10):
        return None
    from karoki.subtitle_style import ass_color
    return ("{\\1c" + ass_color(colors.get("highlight_color", "FFFF00")) + "\\2c" +
            ass_color(colors.get("primary_color", "FFFFFF")) + "}" +
            sweep_text({"text": written, "units": units}, event_start, **colors))


def _ruby_sweep_line(line, annotation, size, family, padding, width_scale, origin):
    """Project a reading onto its base glyph sweep without changing acoustic units."""
    text = line["text"]
    left, right = annotation["char_start"], annotation["char_end"]
    if type(left) is not int or type(right) is not int or not 0 <= left < right <= len(text):
        return line | {"units": []}
    projected = []
    for unit in line.get("units", []):
        start, end = unit.get("char_start"), unit.get("char_end")
        onset, finish = unit.get("start_ms"), unit.get("end_ms")
        if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text)
                or start >= right or end <= left):
            continue
        if (type(onset) not in (int, float) or type(finish) not in (int, float)
                or not math.isfinite(onset + finish) or finish < onset
                or finish == onset and not unit.get("onset_only")):
            return line | {"units": []}
        covered_start, covered_end = max(start, left), min(end, right)
        if (covered_start, covered_end) != (start, end):
            x1, x2 = _span_sweep_bounds(text, start, end, size, family, padding, width_scale, origin)
            first, last = _span_sweep_bounds(text, covered_start, covered_end, size, family,
                                            padding, width_scale, origin)
            if x2 <= x1:
                continue
            duration = finish - onset
            onset, finish = (onset + duration * max(0, min(1, (first - x1) / (x2 - x1))),
                             onset + duration * max(0, min(1, (last - x1) / (x2 - x1))))
        projected.append(unit | {"char_start": covered_start, "char_end": covered_end,
                                 "start_ms": onset, "end_ms": finish})
    # This copy exists only while rendering. Its times describe the physical
    # body sweep, never independently measured kana or mora boundaries.
    return line | {"units": projected}


def _word_color_overlays(line, event_start, size, family, padding, width_scale, *, origin_x=None):
    """Clip word sweeps and fill missing text by the next existing onset."""
    text = line["text"]
    width = _advance(text, size, family) * width_scale + sum(padding.values())
    left = 960 - width / 2 if origin_x is None else origin_x
    overlays = []

    def overlay(start, end, onset, finish):
        x1, x2 = _span_sweep_bounds(text, start, end, size, family, padding, width_scale, left)
        full = f"\\clip({x1},0,{x2},1080)"
        if finish <= event_start:
            overlays.append(full)
        else:
            overlays.append(f"\\clip({x1},0,{x1},1080)\\t({max(0, int(onset - event_start))},"
                            f"{int(finish - event_start)},{full})")

    cursor, clock = 0, event_start
    for unit in line.get("units", []):
        start, end = unit.get("char_start"), unit.get("char_end")
        onset, finish = unit.get("start_ms"), unit.get("end_ms")
        if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text)
                or type(onset) not in (int, float) or type(finish) not in (int, float)
                or not math.isfinite(onset + finish) or finish < onset
                or finish == onset and not unit.get("onset_only")):
            continue
        missing = next((index for index in range(cursor, start) if text[index].isalnum()), None)
        if missing is not None:
            # Match sweep_text's display-only bridge. A zero-length prefix
            # fills at the first onset; a trailing suffix has no next anchor.
            bridge_start = max(event_start, min(onset, line.get("start_ms", onset))) if cursor == 0 else clock
            overlay(missing, start, min(bridge_start, onset), onset)
        overlay(start, end, onset, finish)
        cursor, clock = end, onset if unit.get("onset_only") else finish
    return overlays


def _milliseconds(value: str) -> int:
    hours, minutes, rest = value.split(":")
    seconds, hundredths = rest.split(".")
    return (int(hours) * 3600 + int(minutes) * 60 + int(seconds)) * 1000 + int(hundredths) * 10


def reading_source(line: dict) -> dict:
    """The line a display conversion starts from."""
    return display_sweep_line(line) | {"text": line["text"].replace("\r", " ").replace("\n", " ")}


def _reading_base(line: dict) -> dict:
    source = reading_source(line)
    units = source.get("original_units", source.get("units"))
    return source | {"original_text": source.get("original_text", source["text"]),
                     "original_units": units if isinstance(units, list) else []}


def restore_reading(line: dict, compact: dict) -> dict:
    """The converted line compact_reading was made from."""
    return _reading_base(line) | compact


def render_variant(lines: list[dict], mode: str, path: Path, provisional: bool = False, *,
                   style: dict | None = None, ending_cue: dict | None = None,
                   video_size: tuple[int, int] | None = None,
                   viewport_size: tuple[int, int] | None = None, interface_language: str = "zh",
                   readings: dict | None = None) -> None:
    """Use playback viewport geometry; `readings` are the document's stored conversions of these lines."""
    from karoki.japanese import convert_line
    from karoki.subtitle_style import ass_color, ktv_row_center, ktv_row_positions, validate_style
    settings = validate_style(style or {}) if style is not None else None
    layout_x, layout_y = viewport_size if viewport_size is not None else video_size if video_size is not None else (1920, 1080)
    if any(type(value) is not int or value <= 0 for value in (layout_x, layout_y)):
        raise ValueError("Subtitle display dimensions must be positive integers")
    width_scale = 1920 * layout_y / (1080 * layout_x)
    family = settings["font_family"] if settings else "Arial Unicode MS"
    requested_size = settings["font_size"] if settings else 68
    base_y = settings["vertical_position"] if settings else 840
    scale = settings["ruby_scale"] if settings else .42
    colors = {key: settings[key] for key in ("primary_color", "highlight_color")} if settings else {}
    def convert(line):
        source = reading_source(line)
        try:
            return convert_line(source, mode)
        except ValueError:
            logging.getLogger(__name__).warning("Could not convert lyric line at %s ms to %s; using original text",
                                                line["start_ms"], mode)
            return convert_line(source, "original")

    def stored(line, compact):
        restored = restore_reading(line, compact)
        if mode == "romaji_original":  # the romaji conversion with the original text beneath
            restored |= {"display_mode": mode, "secondary_text": restored["original_text"]}
        return restored

    if readings is None or mode == "original":
        converted = [convert(line) for line in lines]
    else:
        converted = [stored(line, compact)
                     for line, compact in zip(lines, readings[mode.removesuffix("_original")], strict=True)]
    converted.sort(key=lambda line: line["start_ms"])
    if mode in ("ruby", "original"):
        converted = [_source_sweep_line(line) for line in converted]
    lanes = {item["index"]: item["lane"] for item in ktv_plan(converted)}
    # Each row keeps one fitted size for its whole display, so a long row shrinks
    # only itself. Rows and styles keep the largest fitted size.
    sizes = [_fit(line["text"], requested_size, family, width_scale) for line in converted]
    layouts = [_ruby_layout(line["text"], line.get("ruby_annotations", []), requested_size, scale, family,
                            width_scale, body_outline=4) for line in converted] if mode == "ruby" else []
    sizes = [layout[0] for layout in layouts] or sizes
    size = max(sizes, default=requested_size)
    ruby_size = _ruby_font_size(size, scale) if mode == "ruby" else 0
    original_sizes = [_fit(line["original_text"], round(line_size * 46 / 68), family, width_scale)
                      for line, line_size in zip(converted, sizes)] if mode == "romaji_original" else []
    original_size = max(original_sizes, default=0)
    positions = ktv_row_positions(size, base_y, ruby_size=ruby_size, original_size=original_size)
    write_ass(converted, path, provisional, review_sweep=True, style=settings, ending_cue=ending_cue, language="ja",
              interface_language=interface_language)
    source = path.read_text().replace("PlayResY: 1080", f"PlayResY: 1080\nLayoutResX: {layout_x}\nLayoutResY: {layout_y}")
    if not settings:
        source = source.replace("Hiragino Sans GB", family)
    font_name = _font(size, family)._ass_font_name if family == "Hiragino Sans GB" or sys.platform == "win32" else family
    output, additions = [], []
    for row in source.splitlines():
        if row.startswith(("Style: Lyrics,", "Style: Next,", "Style: Countdown,")):
            fields = row.split(",")
            fields[1:3] = [font_name, str(size)]
            output.append(",".join(fields))
            continue
        if not row.startswith("Dialogue:"):
            output.append(row)
            continue
        fields = row.split(",", 9)
        if fields[3] not in ("Lyrics", "Countdown"):
            output.append(row)
            continue
        # Stable identity comes from the planner, not the number of emitted
        # previews, overlays, or interlude notices.
        if not fields[4].startswith("line-"):
            raise ValueError("Karaoke body events must carry a source line identity")
        line_index = int(fields[4][5:])
        line = converted[line_index]
        dynamic = bool(line.get("units"))
        lane = lanes[line_index]
        y, padding, annotations = positions[lane], {}, line.get("ruby_annotations", [])
        centers = []
        line_size, line_ruby = sizes[line_index], 0
        if mode == "ruby":
            line_size, padding, line_ruby, centers = layouts[line_index]
        width = _advance(line["text"], line_size, family) * width_scale + sum(padding.values())
        left_extent = right_extent = width / 2 + 4 * width_scale
        if centers:
            reading_widths = [_advance(part["reading_hiragana"], line_ruby, family) * width_scale for part in annotations]
            left_extent = max([left_extent] + [960 - center + reading_width / 2 + 3 * width_scale
                                              for center, reading_width in zip(centers, reading_widths)])
            right_extent = max([right_extent] + [center - 960 + reading_width / 2 + 3 * width_scale
                                                for center, reading_width in zip(centers, reading_widths)])
        if mode == "romaji_original":
            original_extent = (_advance(line["original_text"], original_sizes[line_index], family) / 2 + 4) * width_scale
            left_extent, right_extent = max(left_extent, original_extent), max(right_extent, original_extent)
        x = ktv_row_center(lane, left_extent, right_extent)
        origin = x - width / 2
        if fields[3] == "Countdown":
            first = len(line["text"]) - len(line["text"].lstrip())
            first_x = origin + (
                _advance(line["text"][:first], line_size, family) +
                _advance(line["text"][:first + 1], line_size, family)) * width_scale / 2
            first_x += sum(value for boundary, value in padding.items() if boundary <= first)
            fields[9] = countdown_body(fields[9].count("●"), line_size, first_x, y, ruby_size=line_ruby,
                                       family=family, width_scale=width_scale)
            output.append(",".join(fields))
            continue
        if centers:
            shift = origin - (960 - width / 2)
            centers = [center + shift for center in centers]
        event_start = _milliseconds(fields[1])
        prefix = "{\\an5\\pos(" + f"{x:.2f}" + "," + str(y) + ")\\fs" + str(line_size) + "}"
        if mode == "ruby":
            body = _spaced_sweep(punctuation_text(line, event_start, **colors), padding)
            for clip in _word_color_overlays(line, event_start, line_size, family, padding, width_scale, origin_x=origin):
                highlight = "{\\1c" + ass_color(colors.get("highlight_color", "FFFF00")) + "\\shad0\\4a&HFF&" + clip + "}"
                additions.append(f"Dialogue: 1,{fields[1]},{fields[2]},Lyrics,{fields[4]},0,0,0,,{prefix}{highlight}{body}")
            body = "{\\1c" + ass_color(colors.get("primary_color", "FFFFFF")) + "}" + \
                _spaced_sweep(punctuation_text(line, event_start, reset_color=colors.get("primary_color", "FFFFFF"), **colors),
                              padding) if dynamic else \
                _spaced_sweep(line_fill_text(line, event_start, **colors), padding)
        else:
            body = sweep_text(line, event_start, **colors) if dynamic else line_fill_text(line, event_start, **colors)
        fields[9] = prefix + background_padding(settings) + body
        output.append(",".join(fields))
        if mode == "ruby":
            for index, annotation in enumerate(annotations):
                y_ruby = y - (line_size * .45 + line_ruby * .7)
                reading = _measured_ruby_text(line, annotation, event_start, colors) if dynamic else None
                if reading is None:
                    reading = sweep_ruby_text(_ruby_sweep_line(line, annotation, line_size, family, padding,
                                                              width_scale, origin),
                                              annotation, event_start, **colors) if dynamic else \
                        line_fill_text(line | {"text": annotation["reading_hiragana"]}, event_start, **colors)
                # Body events alone own their background. Both fixed slots
                # sweep each reading with its own base glyphs in the word.
                override = "{\\an5\\pos(" + f"{centers[index]:.2f},{y_ruby:.2f}" + ")\\fs" + str(line_ruby) + "\\shad0\\4a&HFF&}"
                additions.append(f"Dialogue: 1,{fields[1]},{fields[2]},Next,{fields[4]},0,0,0,,{override}{reading}")
        elif mode == "romaji_original" and line["original_text"] != line["text"]:
            # A line without Japanese reads the same in romaji, so it is not written twice.
            original = line | {"text": line["original_text"], "units": line.get("original_units", []) if dynamic else []}
            original_y = y + line_size / 2 + original_sizes[line_index] / 2 + 12
            body = sweep_text(original, event_start, **colors) if dynamic else line_fill_text(original, event_start, **colors)
            additions.append(f"Dialogue: 1,{fields[1]},{fields[2]},Lyrics,{fields[4]},0,0,0,,"
                             f"{{\\an5\\pos({x:.2f},{original_y:.2f})\\fs{original_sizes[line_index]}\\shad0\\4a&HFF&}}{body}")
    path.write_text("\n".join(output + additions) + "\n", encoding="utf-8")
