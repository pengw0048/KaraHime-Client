from pathlib import Path
import math
import sys
import unicodedata
RENDER_VERSION = "ktv-section-two-row-v27"  # Use the body inset for interlude and ending notices.
KTV_GAP_MS = 8000
KTV_PREVIEW_MS = 4000
KTV_HOLD_MS = 1000
NOTICE_ENGLISH = {"间奏": "Interlude", "本段歌词结束": "End of lyrics"}


def stamp(milliseconds: int) -> str:
    centiseconds = max(0, milliseconds // 10)
    hours, rest = divmod(centiseconds, 360000)
    minutes, rest = divmod(rest, 6000)
    seconds, fraction = divmod(rest, 100)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{fraction:02d}"


def escape(text: str) -> str:
    return text.replace("\\", "＼").replace("{", "｛").replace("}", "｝").replace("\n", "\\N")


def line_fill_text(line: dict, event_start: int, *, primary_color: str = "FFFFFF",
                   highlight_color: str = "FFFF00") -> str:
    """Fill an untimed line at its existing onset, without inventing word clocks."""
    from karoki.subtitle_style import ass_color
    # ASS event times have centisecond precision, including the Japanese
    # renderer's second pass over the events emitted by write_ass.
    color = highlight_color if event_start // 10 >= line["start_ms"] // 10 else primary_color
    return "{\\1c" + ass_color(color) + "}" + escape(line["text"])


def punctuation_times(line: dict) -> dict[int, int]:
    """Attach display symbols to neighbouring acoustic units without retiming them."""
    text = line["text"]
    units = [unit for unit in line.get("units", [])
             if type(unit.get("char_start")) is int and type(unit.get("char_end")) is int
             and 0 <= unit["char_start"] < unit["char_end"] <= len(text)]
    pairs = dict(zip("「『【（([{《〈“‘«‹", "」』】）)]}》〉”’»›"))
    paired_openers, stack = set(), []

    def neighbour(index, step):
        index += step
        while 0 <= index < len(text) and unicodedata.category(text[index]).startswith("M"):
            index += step
        return text[index] if 0 <= index < len(text) else ""

    def apostrophe(index):
        return text[index] in "'’" and neighbour(index, -1).isalnum() and neighbour(index, 1).isalnum()

    for index, char in enumerate(text):
        if apostrophe(index):
            continue
        if char in "\"'":
            matching = next((position for position in range(len(stack) - 1, -1, -1)
                             if stack[position][1] == char), None)
            if matching is None:
                # A straight apostrophe right after a word (singin') can close
                # a quote but never opens one. Double quotes have no elision
                # and sit right after the previous character in zh/ja.
                if char == '"' or not neighbour(index, -1).isalnum():
                    stack.append((index, char))
            else:
                paired_openers.add(stack[matching][0])
                del stack[matching:]
        elif char in pairs:
            stack.append((index, pairs[char]))
        elif char in pairs.values():
            matching = next((position for position in range(len(stack) - 1, -1, -1)
                             if stack[position][1] == char), None)
            if matching is not None:
                paired_openers.add(stack[matching][0])
                del stack[matching:]

    times = {}
    for index, char in enumerate(text):
        if not unicodedata.category(char).startswith(("P", "S")) or apostrophe(index):
            continue
        before = [unit for unit in units if unit.get("char_start", len(text)) < index
                  and any(value.isalnum() for value in text[unit["char_start"]:min(index, unit["char_end"])])]
        after = [unit for unit in units if unit.get("char_end", 0) > index
                 and any(value.isalnum() for value in text[max(index + 1, unit["char_start"]):unit["char_end"]])]
        # An opening bracket or curly quote whose pair closes on a later line
        # still opens the next word.
        if index in paired_openers or char in pairs and after:
            unit, endpoint = (after[0], "start_ms") if after else (None, "start_ms")
        elif before:
            unit, endpoint = before[-1], "end_ms"
            # A missing word between this unit and its punctuation fills up
            # to the next onset. Its symbol must wait for that fill too.
            if any(value.isalnum() for value in text[unit["char_end"]:index]):
                unit, endpoint = (after[0], "start_ms") if after else (None, "start_ms")
        else:
            unit, endpoint = (after[0], "start_ms") if after else (None, "start_ms")
        if unit is not None and type(unit.get(endpoint)) in (int, float) and math.isfinite(unit[endpoint]):
            times[index] = int(unit[endpoint])
    return times


def punctuation_text(line: dict, event_start: int, *, char_start: int = 0, char_end: int | None = None,
                     primary_color: str = "FFFFFF", highlight_color: str = "FFFF00",
                     reset_color: str | None = None, symbol_times: dict[int, int] | None = None) -> str:
    """Change each symbol's color at its own anchor, independent from word sweeps."""
    from karoki.subtitle_style import ass_color
    symbol_times = punctuation_times(line) if symbol_times is None else symbol_times
    reset = ass_color(reset_color or highlight_color)
    primary, highlight = ass_color(primary_color), ass_color(highlight_color)
    pieces = []
    for index in range(char_start, len(line["text"]) if char_end is None else char_end):
        char = escape(line["text"][index])
        if index not in symbol_times:
            pieces.append(char)
            continue
        delay = symbol_times[index] - event_start
        if delay <= 0:
            style = "{\\1c" + highlight + "\\2c" + highlight + "}"
        else:
            style = ("{\\1c" + primary + "\\2c" + primary + f"\\t({delay},{delay}," +
                     "\\1c" + highlight + "\\2c" + highlight + ")}")
        pieces.extend((style, char, "{\\1c" + reset + "\\2c" + primary + "}"))
    return "".join(pieces)


def display_sweep_line(line: dict) -> dict:
    """Project missing Omni glyphs for rendering without changing measured units."""
    units = line.get("units", [])
    if units and all(unit.get("timing_source") == "omni_ctc" for unit in units):
        from karoki.omni_display import display_units
        return line | {"units": display_units(line["text"], units)}
    return line


def sweep_text(line: dict, event_start: int, *, primary_color: str = "FFFFFF", highlight_color: str = "FFFF00") -> str:
    """Sweep measured units and bridge missing text to the next measured onset."""
    line = display_sweep_line(line)
    if any(unit.get("subunits") for unit in line.get("units", [])):
        from karoki.japanese_render import literal_kana_sweep_line
        line = literal_kana_sweep_line(line)
    if any(unit.get("syllables") for unit in line.get("units", [])):
        from karoki.syllables import sweep_units
        line = sweep_units(line)
    text = line["text"]
    units = line.get("units", [])
    if not units:
        return escape(text)
    pieces, char_cursor, clock_cs, reset_color = [], 0, event_start // 10, False
    symbol_times = punctuation_times(line)
    for unit in units:
        left, right = unit["char_start"], unit["char_end"]
        start_cs, end_cs = unit["start_ms"] // 10, unit["end_ms"] // 10
        onset_only = unit.get("onset_only", False)
        if not (char_cursor <= left < right <= len(text)) or start_cs < clock_cs or (end_cs <= start_cs and not onset_only):
            raise ValueError("Karaoke units must have ordered text spans and acoustic times")
        if left > char_cursor:
            from karoki.subtitle_style import ass_color
            # Missing words finish by the next measured onset. Leading words
            # start at the phrase onset, after the unsung preview.
            # This changes display only; acoustic units remain untouched.
            bridge = any(char.isalnum() for char in text[char_cursor:left])
            if bridge and char_cursor == 0:
                onset_cs = max(clock_cs, min(start_cs, line.get("start_ms", unit["start_ms"]) // 10))
                if onset_cs > clock_cs:
                    pieces.append("{\\k" + str(onset_cs - clock_cs) + "}\u2060")
                clock_cs = onset_cs
            bridge_start = char_cursor
            if bridge:
                bridge_start = next(index for index in range(char_cursor, left) if text[index].isalnum())
                if bridge_start > char_cursor:
                    # Keep punctuation belonging to the previous word outside
                    # the missing word's karaoke syllable so libass can sweep the word.
                    symbols = punctuation_text(line, event_start, char_start=char_cursor, char_end=bridge_start,
                                               primary_color=primary_color, highlight_color=highlight_color,
                                               reset_color=primary_color, symbol_times=symbol_times)
                    pieces.append("{\\k0\\1c" + ass_color(primary_color) + "}" + symbols)
            color = highlight_color if bridge else primary_color
            prefix = punctuation_text(line, event_start, char_start=bridge_start, char_end=left,
                                      primary_color=primary_color, highlight_color=highlight_color,
                                      reset_color=color, symbol_times=symbol_times)
            # Unlike k0, kf0 keeps a leading zero-length fill unsung until
            # its scheduled onset in libass.
            tag = "\\kf" + str(start_cs - clock_cs) if bridge and (start_cs > clock_cs or char_cursor == 0) else "\\k0"
            pieces.append("{" + tag + "\\1c" + ass_color(color) + "}" + prefix)
            if bridge:
                clock_cs = start_cs
            reset_color = True
        if start_cs > clock_cs:
            # Invisible timing syllables preserve pauses without stretching
            # the preceding sung word across an instrumental gap.
            pieces.append("{\\k" + str(start_cs - clock_cs) + "}\u2060")
        tag = "\\k0" if onset_only else "\\kf" + str(end_cs - start_cs)
        if reset_color:
            from karoki.subtitle_style import ass_color
            tag += "\\1c" + ass_color(highlight_color)
        body = punctuation_text(line, event_start, char_start=left, char_end=right,
                                primary_color=primary_color, highlight_color=highlight_color,
                                symbol_times=symbol_times)
        pieces.append("{" + tag + "}" + body)
        char_cursor, clock_cs = right, start_cs if onset_only else end_cs
    suffix = text[char_cursor:]
    if suffix:
        from karoki.subtitle_style import ass_color
        pieces.append("{\\k0\\1c" + ass_color(primary_color) + "}")
    pieces.append(punctuation_text(line, event_start, char_start=char_cursor,
                                   primary_color=primary_color, highlight_color=highlight_color,
                                   reset_color=primary_color, symbol_times=symbol_times))
    return "".join(pieces)


def sweep_ruby_text(line: dict, annotation: dict, event_start: int, *,
                    primary_color: str = "FFFFFF", highlight_color: str = "FFFF00") -> str:
    """Sweep one reading block over its covered acoustic word interval, never kana times."""
    from karoki.subtitle_style import ass_color
    reading = escape(annotation["reading_hiragana"])
    plain = "{\\1c" + ass_color(primary_color) + "}" + reading
    left, right = annotation["char_start"], annotation["char_end"]
    text = line["text"]
    if type(left) is not int or type(right) is not int or not 0 <= left < right <= len(text):
        return plain
    units = [unit for unit in line.get("units", []) if type(unit.get("char_start")) is int
             and type(unit.get("char_end")) is int and 0 <= unit["char_start"] < unit["char_end"] <= len(text)
             and unit["char_start"] < right and unit["char_end"] > left]
    covered = {position for unit in units for position in range(max(left, unit["char_start"]), min(right, unit["char_end"]))}
    if not units or any(text[position].isalnum() and position not in covered for position in range(left, right)):
        return plain
    for unit in units:
        start, end = unit.get("start_ms"), unit.get("end_ms")
        if (type(start) not in (int, float) or type(end) not in (int, float) or not math.isfinite(start + end)
                or end < start or end == start and not unit.get("onset_only")):
            return plain
    start = int(min(unit["start_ms"] for unit in units) // 10)
    end = int(max(unit["end_ms"] for unit in units) // 10)
    offset = start - event_start // 10
    onset_only = all(unit.get("onset_only") for unit in units)
    if offset < 0 or end <= start and not onset_only:
        return plain
    delay = "{\\k" + str(offset) + "}\u2060" if offset else ""
    tag = "\\k0" if onset_only else "\\kf" + str(end - start)
    colors = "{\\1c" + ass_color(highlight_color) + "\\2c" + ass_color(primary_color) + "}"
    return colors + delay + "{" + tag + "}" + reading
HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Lyrics,Hiragino Sans GB,68,&H0000FFFF,&H00FFFFFF,&H00121021,&H80000000,1,0,0,0,100,100,0,0,1,4,1,5,100,100,0,1
Style: Next,Hiragino Sans GB,68,&H00D5CCDF,&H00D5CCDF,&H00121021,&H80000000,1,0,0,0,100,100,0,0,1,3,1,5,100,100,0,1
Style: Notice,Hiragino Sans GB,30,&H00D5CCDF,&H00D5CCDF,&H00121021,&H80000000,0,0,0,0,100,100,0,0,1,2,0,5,80,80,0,1
Style: Warning,Hiragino Sans GB,26,&H0000FFFF,&H0000FFFF,&H00121021,&H80000000,0,0,0,0,100,100,0,0,1,2,0,8,80,80,50,1
Style: Countdown,Hiragino Sans GB,30,&H00FFFFFF,&H00FFFFFF,&H00000000,&HFF000000,1,0,0,0,100,100,0,0,1,2,0,4,100,100,0,1
Style: KaraHimeViewportMarker,Arial,1,&HFF000000,&HFF000000,&HFF000000,&HFF000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1
Style: Panel,Arial,10,&H00221814,&H00221814,&H00221814,&H00221814,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1
Style: LocalPanel,Arial,10,&H80221814,&H80221814,&H80221814,&H80221814,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""


def ktv_plan(lines: list[dict]) -> list[dict]:
    """Plan display lifetimes independently of the unchanged acoustic clocks.

    Finished rows linger until the next onset or one second after their end.
    A same-slot successor still preempts the previous display at its own onset.
    """
    plan, run_start, run_first, previous_end = [], 0, 0, 0
    for index, line in enumerate(lines):
        onset, finish = line["start_ms"], line["end_ms"]
        display_end = finish + KTV_HOLD_MS
        if index + 1 < len(lines):
            display_end = max(finish, min(display_end, lines[index + 1]["start_ms"]))
        if index == 0 or onset - previous_end >= KTV_GAP_MS:
            run_first = index
            run_start = max(previous_end if index else 0, onset - KTV_PREVIEW_MS)
        start = run_start
        previous = None
        if index - 2 >= run_first:
            previous = plan[index - 2]
            start = max(start, previous["end_ms"])
        adjustments = []
        if start > onset:
            if previous is None:
                raise ValueError("A karaoke display onset precedes its section window")
            original_end = previous["end_ms"]
            previous["end_ms"] = min(original_end, onset)
            previous.setdefault("display_adjustments", []).append({
                "reason": "same_slot_preempted", "successor_index": index,
                "previous_end_ms": original_end, "display_end_ms": previous["end_ms"],
                "acoustic_end_ms": lines[previous["index"]]["end_ms"],
                "suppressed": previous["end_ms"] <= previous["start_ms"]})
            adjustments.append({"reason": "same_slot_priority", "predecessor_index": previous["index"],
                                "previous_start_ms": start, "display_start_ms": onset,
                                "acoustic_start_ms": onset})
            start = onset
        item = {"index": index, "lane": (index - run_first) % 2, "start_ms": start, "end_ms": display_end,
                "section_first": run_first}
        if adjustments:
            item["display_adjustments"] = adjustments
        plan.append(item)
        previous_end = max(previous_end, finish)
    return plan


def background_padding(settings):
    # For libass BorderStyle 4, xshad adds horizontal padding on both sides
    # without increasing the height of the box into the other row or ruby.
    return r"{\xshad14}" if settings and settings["background_opacity"] else ""


def countdown_body(count: int, size: int, x: float, row_y: int, *, ruby_size: int = 0,
                   family: str = "Arial Unicode MS", width_scale: float = 1) -> str:
    """Keep the first dot above the first lyric character as the count shrinks."""
    from karoki.japanese_render import _advance
    dot_size = max(12, round(size * .65))
    x -= _advance("●", dot_size, family) * width_scale / 2
    y = row_y - size / 2 - ruby_size * 1.4 - dot_size / 2 - 12
    return ("{\\an4\\pos(" + f"{x:.2f},{y:.2f}" + ")\\fs" + str(dot_size) +
            "\\bord2\\shad0}" + " ".join("●" for _ in range(count)))


def write_ass(lines: list[dict], path: Path, provisional: bool = False, *, review_sweep: bool = False,
              style: dict | None = None, ending_cue: dict | None = None,
              viewport_size: tuple[int, int] | None = None, language: str | None = None,
              interface_language: str = "zh") -> None:
    from karoki.subtitle_style import ass_color, ktv_row_center, ktv_row_positions, validate_style
    from karoki.japanese_render import _advance, _fit, _font
    settings = validate_style(style or {}) if style is not None else None
    family = settings["font_family"] if settings else "Hiragino Sans GB"
    requested_size = settings["font_size"] if settings else 68
    layout_x, layout_y = viewport_size if viewport_size is not None else (1920, 1080)
    if any(type(value) is not int or value <= 0 for value in (layout_x, layout_y)):
        raise ValueError("Subtitle display dimensions must be positive integers")
    width_scale = 1920 * layout_y / (1080 * layout_x)
    lines = sorted(lines, key=lambda line: line["start_ms"])
    display_lines = [line | {"text": line["text"].replace("\r", " ").replace("\n", " ")} for line in lines]
    # Each row shrinks only itself; rows and styles keep the largest fitted size.
    sizes = [_fit(line["text"], requested_size, family, width_scale) for line in display_lines]
    size = max(sizes, default=requested_size)
    font_name = _font(size, family)._ass_font_name if family == "Hiragino Sans GB" or sys.platform == "win32" else family
    positions = ktv_row_positions(size, settings["vertical_position"] if settings else 840)
    colors = {key: settings[key] for key in ("primary_color", "highlight_color")} if settings else {}
    primary_color = colors.get("primary_color", "FFFFFF")
    header = HEADER
    # libass uses the track language for the font's localized Han glyphs.
    language = language.split("-", 1)[0].lower() if isinstance(language, str) else ""
    if len(language) == 2 and language.isascii() and language.isalpha():
        header = header.replace("ScriptType: v4.00+", f"ScriptType: v4.00+\nLanguage: {language}")
    if viewport_size is not None:
        header = header.replace("PlayResY: 1080", f"PlayResY: 1080\nLayoutResX: {layout_x}\nLayoutResY: {layout_y}")
    rows = []
    opacity = settings["background_opacity"] if settings else 0
    for row in header.splitlines():
        if row.startswith("Style:"):
            parts = row.split(",")
            if parts[0] in ("Style: Lyrics", "Style: Next"):
                parts[1:3] = [font_name, str(size)]
                if settings:
                    parts[3:5] = [ass_color(settings["highlight_color"] if parts[0] == "Style: Lyrics" else primary_color),
                                  ass_color(primary_color)]
            elif parts[0] == "Style: Countdown":
                parts[1] = font_name
                parts[3:5] = [ass_color(primary_color)] * 2
            if opacity and parts[0] in ("Style: Lyrics", "Style: Next", "Style: Notice"):
                # libass owns one background for each complete body event.
                parts[6] = f"&H{round(255 * (1 - opacity / 100)):02X}221814"
                parts[15], parts[17] = "4", "0"
            row = ",".join(parts)
        rows.append(row)
    header = "\n".join(rows) + "\n"
    cue = ending_cue if lines else None
    if cue and (cue.get("kind") not in ("section_end", "display_end") or cue.get("start_ms") != max(line["end_ms"] for line in lines)
                or type(cue.get("end_ms")) is not int or cue["end_ms"] <= cue["start_ms"]):
        raise ValueError("Ending cue must follow the complete displayed timeline")
    events = []
    notice_prefix = "{\\pos(960," + str(sum(positions) // 2) + ")}" + background_padding(settings)
    notices = NOTICE_ENGLISH if interface_language == "en" else {}

    def event(start, end, style_name, body, name="", layer=0):
        if end > start:
            events.append(f"Dialogue: {layer},{stamp(start)},{stamp(end)},{style_name},{name},0,0,0,,{body}")

    previous_end = display_end = 0
    for item in ktv_plan(display_lines):
        index, lane, start, end = item["index"], item["lane"], item["start_ms"], item["end_ms"]
        if cue:
            # Short outros give the notice time by shortening only the final hold.
            end = min(end, max(cue["start_ms"], cue["end_ms"] - KTV_HOLD_MS))
        line = display_lines[index]
        if end <= start:
            previous_end = max(previous_end, line["end_ms"])
            continue
        if line["start_ms"] - previous_end >= KTV_GAP_MS and start > previous_end:
            event(display_end, start, "Notice", notice_prefix + notices.get("间奏", "间奏"))
        line_size = sizes[index]
        width = _advance(line["text"], line_size, family) * width_scale
        x = ktv_row_center(lane, width / 2 + 4 * width_scale)
        if item["section_first"] == index:
            onset = line["start_ms"]
            first = len(line["text"]) - len(line["text"].lstrip())
            first_x = x - width / 2 + (
                _advance(line["text"][:first], line_size, family) +
                _advance(line["text"][:first + 1], line_size, family)) * width_scale / 2
            for count in range(4, 0, -1):
                event(max(start, onset - count * 1000), min(end, onset - (count - 1) * 1000),
                      "Countdown", countdown_body(count, line_size, first_x, positions[lane],
                                                   family=family, width_scale=width_scale), name=f"line-{index}")
        prefix = "{\\an5\\pos(" + f"{x:.2f}" + "," + str(positions[lane]) + ")\\fs" + str(line_size) + "}"
        prefix += background_padding(settings)
        if provisional and not review_sweep or not line.get("units"):
            onset = line["start_ms"]
            event(start, min(end, onset), "Lyrics", prefix + line_fill_text(line, start, **colors),
                  name=f"line-{index}")
            event(max(start, onset), end, "Lyrics", prefix + line_fill_text(line, max(start, onset), **colors),
                  name=f"line-{index}")
        else:
            event(start, end, "Lyrics", prefix + sweep_text(line, start, **colors), name=f"line-{index}")
        previous_end = max(previous_end, line["end_ms"])
        display_end = max(display_end, end)
    if cue:
        event(max(cue["start_ms"], display_end), cue["end_ms"], "Notice",
              notice_prefix + escape(notices.get(cue["text"], cue["text"])))
    path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
