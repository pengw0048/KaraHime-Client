"""Display cloud-provided readings and retain the original text for missing variants."""
import copy
import re
import unicodedata

_HAN = re.compile(r"[\u3005\u3006\u3400-\u9fff\U00020000-\U000313ff]")
DISPLAY_MODES = ("original", "ruby", "hiragana", "romaji", "romaji_original")
_KANA = re.compile(r"^[\u3041-\u3096ー]+$")


def _hiragana(reading: str, before: str = "", after: str = "") -> str:
    # A kana iteration mark repeats the preceding kana, voiced for ゞ/ヾ.
    # ``before`` is the original text ahead of ``reading``, for a mark that
    # the sentence library splits into a token of its own. The katakana marks
    # ヽ/ヾ repeat only katakana, so the ヽ that opens a kaomoji after a
    # hiragana word keeps no reading. A run of marks (ハヽヽ, ここゝゝ) repeats
    # the kana ahead of the run and keeps that kana's script. ``after`` is the
    # text that follows: a trailing ヽ/ヾ before an opening bracket opens a
    # kaomoji (ラブヽ(°〇°)ﾉ) and keeps no reading.
    tail = ""
    if after and unicodedata.category(unicodedata.normalize("NFKC", after)[:1] or " ") == "Ps":
        tail = reading[len(reading.rstrip("ヽヾ")):]
        reading = reading[:len(reading) - len(tail)]
    context = unicodedata.normalize("NFKC", before[max(0, len(before.rstrip("ゝゞヽヾ")) - 1):])
    output, previous, katakana = [], "", False
    for char in context + unicodedata.normalize("NFKC", reading):
        if 0x30A1 <= ord(char) <= 0x30F6:
            # ヵ/ヶ abbreviate the counter か (数ヶ月), not the rare small ゕ/ゖ.
            char, katakana = "か" if char in "ヵヶ" else chr(ord(char) - 0x60), True
        elif (char in "ゝゞ" or (char in "ヽヾ" and katakana)) \
                and previous and 0x3041 <= ord(previous) <= 0x3096:
            base = unicodedata.normalize("NFD", previous)[0]
            repeated = unicodedata.normalize("NFC", base + "\u3099") if char in "ゞヾ" else base
            char = repeated if len(repeated) == 1 else char
        else:
            katakana = False
        output.append(char)
        previous = char
    return "".join(output)[len(context):] + tail


def _source_annotations(text: str, annotations) -> tuple[list[dict], list[dict], list[tuple[int, int]]]:
    valid, diagnostics, blocked = [], [], []
    if annotations is None:
        return valid, diagnostics, blocked
    if not isinstance(annotations, list):
        return [], [{"kind": "source_annotation_invalid", "message": "Furigana must be a list of original text spans."}], [(0, len(text))]
    for index, annotation in enumerate(annotations):
        start, end = (annotation.get("char_start"), annotation.get("char_end")) if isinstance(annotation, dict) else (None, None)
        bounded = type(start) is int and type(end) is int and 0 <= start < end <= len(text)
        reading = _hiragana(annotation.get("reading_hiragana", "")) if isinstance(annotation, dict) and isinstance(annotation.get("reading_hiragana"), str) else ""
        surface = text[start:end] if bounded else ""
        if not (bounded and _HAN.search(surface) and all(char.isalnum() for char in surface)
                and annotation.get("surface", surface) == surface and _KANA.fullmatch(reading)):
            diagnostics.append({"kind": "source_annotation_invalid", "annotation_index": index,
                                "char_start": start, "char_end": end,
                                "message": "Rejected source reading with invalid original span, surface, or kana."})
            if type(start) is int and type(end) is int and start < end:
                blocked.append((max(0, start), min(len(text), end)))
            continue
        valid.append({"start": start, "end": end, "surface": surface, "reading": reading,
                      "reading_source": "source_furigana", "source": annotation.get("source"), "annotation_index": index})
    conflicts = set()
    for index, left in enumerate(valid):
        for right_index in range(index + 1, len(valid)):
            right = valid[right_index]
            if left["start"] < right["end"] and right["start"] < left["end"]:
                conflicts.update((index, right_index))
    for index in sorted(conflicts):
        annotation = valid[index]
        blocked.append((annotation["start"], annotation["end"]))
        diagnostics.append({"kind": "source_annotation_conflict", "annotation_index": annotation["annotation_index"],
                            "char_start": annotation["start"], "char_end": annotation["end"],
                            "message": "Overlapping source readings were rejected rather than choosing one."})
    return sorted((annotation for index, annotation in enumerate(valid) if index not in conflicts), key=lambda item: item["start"]), diagnostics, blocked


def convert_line(line: dict, mode: str) -> dict:
    if mode not in DISPLAY_MODES:
        raise ValueError(f"Unknown Japanese display mode: {mode}")
    output = copy.deepcopy(line)
    source_text = line.get("original_text", line.get("text"))
    if not isinstance(source_text, str):
        raise ValueError("Original Japanese lyric text must be a Unicode string")
    raw_units = line.get("original_units", line.get("units"))
    source_units = copy.deepcopy(raw_units) if isinstance(raw_units, list) else []
    output.update({"original_text": source_text, "original_units": source_units,
                   "display_mode": mode, "secondary_text": source_text if mode == "romaji_original" else None,
                   "ruby_annotations": []})
    # Current results include precomputed variants. Older cached lyrics may only have source ruby.
    output.update({"text": source_text, "display_text": source_text, "units": source_units,
                   "display_diagnostics": []})
    if mode == "ruby":
        spans, diagnostics, _ = _source_annotations(source_text, line.get("furigana"))
        output["ruby_annotations"] = [
            {"surface": row["surface"], "reading_hiragana": row["reading"], "char_start": row["start"],
             "char_end": row["end"], "reading_source": row["reading_source"], "source": row["source"]}
            for row in spans
        ]
        output["display_diagnostics"] = diagnostics
    elif mode != "original":
        raise ValueError("Missing cloud readings")
    return output
