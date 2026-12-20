"""Learn-to-sing mode: each lyric line or group of measures runs an ordered list of steps (listen, vocals, melody, wait, sing, replay, score,
retry)."""

from __future__ import annotations

import asyncio
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from typing import Literal, Protocol

CountMode = Literal["smart", "full", "1", "2", "3", "4"]

STEP_TYPES = {
    "listen": {},
    "vocals": {"value": 100.0, "min": 0.0, "max": 200.0},  # separated vocal volume in percent
    "melody": {"value": 100.0, "min": 0.0, "max": 200.0},  # piano volume in percent
    "wait": {"value": 1.0, "min": 0.0, "max": 10.0},
    "sing": {"value": 0.0, "min": 0.0, "max": 100.0},  # original vocal mixed in to sing along, in percent
    "replay": {},
    "score": {"value": 2.0, "min": 0.0, "max": 10.0},
    "retry": {"value": 60.0, "min": 0.0, "max": 100.0},
}
DEFAULT_STEPS = (("listen", None), ("sing", None), ("replay", None), ("score", 2.0))
LEAD_S, TAIL_S = 1.5, 0.6  # padding around a line when padding is on
TAIL_MAX_S = 1.5  # without padding, a long interlude after a line is cut this long after it ends
RETRIES = 2


def default_steps() -> list[dict]:
    return [{"id": k + 1, "type": kind, "on": True, **({"value": value} if value is not None else {})}
            for k, (kind, value) in enumerate(DEFAULT_STEPS)]


def validate_steps(steps: list, after: int = 0) -> list[dict]:
    """Known step types with values clamped to their range; each step keeps an id so edits mid-run follow it.
    New steps are numbered after `after` too: a run passes the highest id it has seen, so no id is given out twice."""
    if not isinstance(steps, list) or len(steps) > 20:
        raise ValueError("Steps must be a list of at most 20 steps")
    out, used = [], set()
    for step in steps:
        kind = step.get("type") if isinstance(step, dict) else None
        if kind not in STEP_TYPES:
            raise ValueError("Unknown learning step")
        known = step.get("id")
        clean = {"id": known if type(known) is int and 0 < known < 10**9 and known not in used else None, "type": kind,
                 "on": step.get("on", True) is not False}
        used.add(clean["id"])
        limits = STEP_TYPES[kind]
        if "value" in limits:
            value = step.get("value", limits["value"])
            if type(value) not in (int, float):
                raise ValueError("Step values must be numbers")
            clean["value"] = float(min(limits["max"], max(limits["min"], value)))
        out.append(clean)
    following = max([after, *(s["id"] for s in out if s["id"] is not None)])
    for step in out:  # new steps get ids after every id in use
        if step["id"] is None:
            following += 1
            step["id"] = following
    return out


def measure_grid(sheet: dict) -> list:
    downs = sheet.get("downbeats") or []
    if len(downs) < 2 or not all(0 <= a < b for a, b in zip(downs, downs[1:])):
        return []
    timed = [it for line in sheet["lines"] for it in line["items"] if it.get("type") != "bar"]
    if not any(it.get("type") == "note" for it in timed) or any("t" not in it or "t_end" not in it for it in timed):
        return []
    return downs


def bar_practice(notes: dict, sheet: dict, duration: float, bars: int) -> tuple[dict, dict]:
    """Group written measures, keeping pickups and skipping fully instrumental groups."""
    downs = measure_grid(sheet)
    if not downs or bars < 1:
        raise ValueError("No measure grid or invalid group size")
    entrance = min(it["t"] for line in sheet["lines"] for it in line["items"] if it["type"] == "note")
    first = bisect_right(downs, entrance) - 1
    starts = [0.0 if first < 0 else downs[first]]
    starts.extend(t for t in downs[max(0, first) + bars::bars] if t < duration)
    groups = [{} for _ in starts]
    # The sheet already splits ties at bar lines. A slightly early vocal attack must
    # not create an extra practice section just before the written entrance.
    for i, entry in enumerate(sheet["lines"]):
        items = []
        for item in entry["items"]:
            if item["type"] == "bar":
                if items:
                    items.append(item)
                continue
            k = bisect_right(starts, item["t"]) - 1
            if k >= 0 and item["t"] < duration:
                # A quantized tie can extend into a measure after the singer stopped.
                if item.get("tie") and notes["notes"][item["note"]]["t1"] <= starts[k]:
                    items = []
                    continue
                items = groups[k].setdefault(i, [])
                items.append(item)

    lines, targets, entries = [], [], []
    for k, group in enumerate(groups):
        start = starts[k]
        end = starts[k + 1] if k + 1 < len(starts) else duration
        # Judge only recorded pitch inside this section. An attack snapped across
        # the boundary stays visible but must not create a new scoring interval.
        sources = {it["note"] for items in group.values() for it in items if it["type"] == "note"}
        spans = []
        for source in sources:
            note = notes["notes"][source]
            begin, stop = max(start, note["t0"]), min(end, note["t1"])
            if begin < stop:
                spans.append((begin, source, {**note, "line": len(lines), "t0": begin, "t1": stop}))
        if not spans:
            continue
        indices = {}
        for _, source, target in sorted(spans):
            indices[source] = len(targets)
            targets.append(target)
        parts, texts = [], []
        for i, items in group.items():
            if not any(it["type"] == "note" for it in items):
                continue
            remapped = [{**it, "note": indices.get(it["note"])} if it["type"] == "note" else it for it in items]
            parts.append({**sheet["lines"][i], "measure": bisect_right(downs, items[0]["t"]), "items": remapped})
            text = notes["lines"][i]["text"]
            if len(items) != len(sheet["lines"][i]["items"]):
                syllables = [it for it in items if it["type"] == "note" and it.get("lyric")]
                separator = " " if " " in text else ""
                text = "".join(it["lyric"] + ("" if it.get("hyphen") else separator) for it in syllables).strip()
                if not text:
                    head = next(it for it in items if it["type"] == "note")
                    text = notes["notes"][head["note"]].get("lyric", "")
            if text:
                texts.append(text)
        lines.append(dict(start=start, end=end, measure=bisect_right(downs, start),
                          last_measure=bisect_left(downs, end), text=" / ".join(texts)))
        entries.append({"parts": parts})
    if not lines:
        raise ValueError("No sung measures")
    return {**notes, "notes": targets, "lines": lines}, {**sheet, "lines": entries}


def segment(lines: list[dict], index: int, duration: float, padded: bool) -> tuple[float, float]:
    """Seconds of the song a line plays: padded around the line, or up to the next line with interludes cut."""
    line = lines[index]
    if padded:
        return max(0.0, line["start"] - LEAD_S), min(duration, line["end"] + TAIL_S)
    if "measure" in line:
        return line["start"], line["end"]
    following = lines[index + 1]["start"] if index + 1 < len(lines) else duration
    return line["start"], min(duration, following, line["end"] + TAIL_MAX_S)


class Actions(Protocol):
    async def play(self, line: int, start: float, end: float, vocal: str) -> None: ...
    async def vocals(self, line: int, start: float, end: float, volume: float) -> None: ...
    async def melody(self, line: int, start: float, end: float) -> None: ...
    async def sing(self, line: int, start: float, end: float, guide: float) -> float | None: ...
    async def replay(self, line: int, start: float, end: float) -> None: ...
    def changed(self) -> None: ...


@dataclass
class LearnRunner:
    """Runs steps line by line; the step list may change while it runs and the run continues after the current step."""
    lines: list[dict]
    duration: float
    actions: Actions
    steps: list[dict] = field(default_factory=default_steps)
    padded: bool = False
    count_in: bool | CountMode = False
    sheet: dict = field(default_factory=dict)
    auto_next: bool = True
    line: int = 0
    running: bool = False
    current: dict | None = None
    note: str = ""  # what the current step is doing, e.g. a retry count
    scores: dict = field(default_factory=dict)  # line index to 0..100
    last_id: int = 0  # the highest step id seen; steps added later are numbered after it
    _resume_after: tuple = ()  # ids of the steps before a removed running step; the run continues after them

    def __post_init__(self) -> None:
        self.last_id = max([self.last_id, *(s["id"] for s in self.steps)])

    def set_steps(self, steps: list[dict]) -> None:
        current = self.current
        if current is not None and not any(s["id"] == current["id"] for s in steps):
            k = next((k for k, s in enumerate(self.steps) if s["id"] == current["id"]), None)
            if k is not None:  # this edit removed the running step: continue after the steps that preceded it
                self._resume_after = tuple(s["id"] for s in self.steps[:k])
        self.steps = steps
        self.last_id = max([self.last_id, *(s["id"] for s in steps)])
        self.actions.changed()

    def _after(self, step: dict) -> int:
        k = next((k for k, s in enumerate(self.steps) if s["id"] == step["id"]), None)
        if k is not None:
            return k + 1
        return max((k + 1 for k, s in enumerate(self.steps) if s["id"] in self._resume_after), default=0)

    async def run(self) -> None:
        self.running = True
        try:
            while True:
                await self.run_line(self.line)
                if not self.auto_next or self.line + 1 >= len(self.lines) or not any(s["on"] for s in self.steps):
                    break  # with every step off, moving on would race to the last line
                self.line += 1
                self.actions.changed()
        finally:
            self.running, self.current, self.note = False, None, ""
            self.actions.changed()

    def count_beats(self, index: int) -> list[float]:
        """Use the written entrance, including the beat of a pickup but never the first sung downbeat."""
        beats = self.sheet.get("beats", [])
        if not self.count_in or not beats or (self.current and self.current["type"] != "sing"):
            return []
        entry = self.sheet["lines"][index]
        part = entry["parts"][0] if "parts" in entry else entry
        items = part["items"]
        entrance = next((it["t"] for it in items if it["type"] == "note"), self.lines[index]["start"])
        stop = bisect_left(beats, entrance)
        # Use the score's beat unit, including compound meters.
        if self.count_in in ("smart", "full"):
            count = part.get("meter") or 4
            downs = self.sheet.get("downbeats", [])
            bar = bisect_right(downs, entrance) - 1
            if self.count_in == "smart" and bar >= 0:
                start = bisect_left(beats, downs[bar])
                elapsed = stop - start
                # Zero or one click cannot establish tempo. Use the previous measured
                # bar across meter changes, falling back to the score for missing bars.
                if elapsed < 2:
                    previous = start - bisect_left(beats, downs[bar - 1]) if bar else 0
                    count = elapsed + (previous if 2 <= previous <= 7 else count)
                elif elapsed <= 7:
                    count = elapsed
        else:
            # Legacy True means three beats.
            count = 3 if self.count_in is True else int(self.count_in)
        cues = beats[max(0, stop - count):stop]
        # A tracker can drop out in a quiet passage. Avoid counting down several seconds too early.
        tempo = self.sheet.get("tempo")
        if cues and tempo and tempo > 0:
            period = 60 / tempo
            if entrance - cues[-1] > 2 * period:
                end = entrance if "parts" in entry else min(entrance, self.lines[index]["start"])
                return [round(end - k * period, 3) for k in range(count, 0, -1) if end >= k * period]
            # Keep the recovered beat phase and fill only the missing prefix.
            for i in range(len(cues) - 1, 0, -1):
                if cues[i] - cues[i - 1] > 2 * period:
                    return [round(cues[i] - k * period, 3) for k in range(i, 0, -1)] + cues[i:]
        return cues

    def bounds(self, index: int) -> tuple[float, float]:
        start, end = segment(self.lines, index, self.duration, self.padded)
        beats = self.count_beats(index)
        if beats:
            # Give the stage clock time to schedule the first click after seeking.
            start = min(start, max(0.0, beats[0] - 0.2))
        return start, end

    async def run_line(self, index: int) -> None:
        tries, last_sing, latest, k = 0, None, None, 0
        while k < len(self.steps):
            step = self.steps[k]
            if not step["on"]:
                k += 1
                continue
            if step["type"] == "sing":
                last_sing = step
            if step["type"] == "retry":
                back = next((j for j, s in enumerate(self.steps) if last_sing and s["id"] == last_sing["id"]), None)
                score = latest  # this attempt's score, not an earlier one's
                if back is not None and score is not None and score < step["value"] and tries < RETRIES:
                    tries += 1
                    self.current, self.note = step, f"retry:{tries + 1}"
                    self.actions.changed()
                    k = back
                    continue
                k += 1
                continue
            self.current, self.note = step, f"retry:{tries + 1}" if tries else ""
            self.actions.changed()
            start, end = self.bounds(index)
            if step["type"] == "listen":
                await self.actions.play(index, start, end, "original")
            elif step["type"] == "vocals":
                await self.actions.vocals(index, start, end, step["value"])
            elif step["type"] == "melody":
                await self.actions.melody(index, start, end)
            elif step["type"] in ("wait", "score"):
                await asyncio.sleep(step["value"])
            elif step["type"] == "sing":
                latest = await self.actions.sing(index, start, end, step["value"])
                if latest is None:
                    self.scores.pop(index, None)
                else:
                    self.scores[index] = latest
            elif step["type"] == "replay":
                await self.actions.replay(index, start, end)
            k = self._after(step)


def mix_segment(base: str, start: float, end: float, output: str, *, take: str, take_start: float,
                semitones: int = 0, gain_db: float = 0.0, take_scale: float | None = None) -> None:
    """A track on the song clock: silence until `start`, then `base` (the accompaniment) for start..end with the
    singer's take (recorded from song second `take_start`) mixed in. mpv plays it as one more audio track; its pitch
    setting shifts the whole track, so the take is shifted back by `semitones`. As in song recordings, only the
    accompaniment carries the song's normalization `gain_db`; the player applies none to this track.
    With `take_scale`, the take is the song's separated vocals: normalized like the accompaniment, then scaled."""
    import subprocess
    from karoki.loudness import audio_filter

    normalization = audio_filter(gain_db).removeprefix("lavfi=[").removesuffix("]")
    arguments = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", base]
    chains, labels = [f"[0:a]asetpts=PTS-STARTPTS,aresample=48000,{normalization},aformat=channel_layouts=stereo[a]"], ["[a]"]
    lead = max(0.0, take_start - start)  # take begins after the segment starts
    skip = max(0.0, start - take_start)  # take began before the segment
    factor = 2 ** (-semitones / 12)
    shift = f"asetrate={48000 * factor:.3f},aresample=48000,atempo={1 / factor:.6f}," if semitones else ""
    level = f"{normalization},volume={take_scale:.6f}," if take_scale is not None else ""
    arguments += ["-ss", f"{skip:.3f}", "-i", take]
    chains.append(f"[1:a]asetpts=PTS-STARTPTS,aresample=48000,{shift}{level}"
                  f"aformat=channel_layouts=stereo,adelay=delays={round(lead * 1000)}:all=1[v]")
    labels.append("[v]")
    # Levels as in song recordings: the singer's take as captured, a limiter against clipping.
    chains.append("".join(labels) + f"amix=inputs={len(labels)}:duration=first:normalize=0,"
                  f"alimiter=limit=0.98:level=0:latency=1,adelay=delays={round(start * 1000)}:all=1")
    subprocess.run(arguments + ["-filter_complex", ";".join(chains), "-c:a", "flac", output], check=True, timeout=120)
