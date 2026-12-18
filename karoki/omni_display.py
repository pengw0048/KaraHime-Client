"""Bridge missing text for display without altering the supplied clock."""
from copy import deepcopy

DISPLAY_VERSION = "untimed-text-display-block-v3"


def display_units(text, units):
    """Missing text receives an explicit display block, never invented word clocks."""
    output, previous = [], None
    for source in units:
        unit = deepcopy(source)
        left = previous["char_end"] if previous else 0
        missing = [position for position in range(left, unit["char_start"]) if text[position].isalnum()]
        if missing:
            start, end = (previous["end_ms"] if previous else unit["start_ms"]), unit["start_ms"]
            if previous and previous.get("end_is_estimate") and previous["raw_end_ms"] < end:
                previous["end_ms"] = previous["raw_end_ms"]
                start = previous["end_ms"]
            start = min(start, end)
            a, b = missing[0], missing[-1] + 1
            output.append({"text": text[a:b], "char_start": a, "char_end": b, "start_ms": start, "end_ms": end,
                           "timing_source": "display_only_missing_text_bridge", "display_source": DISPLAY_VERSION,
                           "estimated": True, "display_only": True, "acoustic_timing": False,
                           "onset_only": start == end, "end_is_estimate": True})
        output.append(unit)
        previous = unit
    if previous:
        missing = [position for position in range(previous["char_end"], len(text)) if text[position].isalnum()]
        if missing:
            a, b = missing[0], missing[-1] + 1
            output.append({"text": text[a:b], "char_start": a, "char_end": b,
                           "start_ms": previous["end_ms"], "end_ms": previous["end_ms"],
                           "timing_source": "display_only_missing_suffix_at_previous_anchor_end", "display_source": DISPLAY_VERSION,
                           "estimated": True, "display_only": True, "acoustic_timing": False, "onset_only": True})
    return output
