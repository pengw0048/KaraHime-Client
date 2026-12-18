from __future__ import annotations


def sweep_units(line: dict) -> dict:
    """Split each word that carries `syllables` into one timed unit per syllable for the wipe."""
    units = []
    for unit in line.get("units", []):
        parts = unit.get("syllables")
        if not parts or unit.get("onset_only"):
            units.append(unit)
            continue
        start, end = unit["start_ms"], unit["end_ms"]
        # Clocks follow the word: its start may have moved (sung timing), and its end includes the held vowel.
        starts = [start] + [min(max(p["start_ms"], start), end) for p in parts[1:]]
        for k in range(1, len(starts)):
            starts[k] = max(starts[k], starts[k - 1])
        stops = starts[1:] + [end]
        if any(b - a < 10 for a, b in zip(starts, stops)):
            units.append(unit)  # a syllable without its own time: sweep the word as one
            continue
        units.extend({**unit, "char_start": p["char_start"], "char_end": p["char_end"], "start_ms": a, "end_ms": b,
                      "syllables": None} for p, a, b in zip(parts, starts, stops))
    return line | {"units": units}
