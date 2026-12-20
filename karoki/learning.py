"""Learn-to-sing mode: each lyric line runs an ordered list of steps (listen, vocals, melody, wait, sing, replay, score,
retry)."""

from __future__ import annotations

import asyncio
from bisect import bisect_left
from dataclasses import dataclass, field
from typing import Protocol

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


def segment(lines: list[dict], index: int, duration: float, padded: bool) -> tuple[float, float]:
    """Seconds of the song a line plays: padded around the line, or up to the next line with interludes cut."""
    line = lines[index]
    if padded:
        return max(0.0, line["start"] - LEAD_S), min(duration, line["end"] + TAIL_S)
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
    count_in: bool = False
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
        items = self.sheet["lines"][index]["items"]
        entrance = next((it["t"] for it in items if it["type"] == "note"), self.lines[index]["start"])
        stop = bisect_left(beats, entrance)
        cues = beats[max(0, stop - 3):stop]
        # A tracker can drop out in a quiet passage. Avoid counting down several seconds too early.
        tempo = self.sheet.get("tempo")
        if cues and tempo and tempo > 0:
            period = 60 / tempo
            if entrance - cues[-1] > 2 * period:
                end = min(entrance, self.lines[index]["start"])
                return [round(end - k * period, 3) for k in (3, 2, 1) if end >= k * period]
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
