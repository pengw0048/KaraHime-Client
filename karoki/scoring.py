"""Judge sung pitch against a song's written notes, line by line, as karaoke scoring does."""

from __future__ import annotations

import bisect
import math

FULL_PITCH = 0.5  # semitones from the target
ZERO_PITCH = 1.5
GRACE = 0.05  # seconds ignored at each end of a longer note
COVERAGE_WEIGHT = 0.15
UNCAPPED_COVERAGE = 0.5  # cap scores below this coverage, so isolated hits cannot score highly
LONG_NOTE_S = 0.6
SLOT_EPSILON = 1e-9  # seconds, for cancellation when subtracting host-clock anchors
SETTLE = 0.3  # seconds after a line ends before its score is final
SANG = 0.2  # share of judged frames that must be voiced for a microphone to count as singing the line
GRADES = ((95, "SSS"), (90, "SS"), (80, "S"), (70, "A"), (60, "B"), (0, "C"))


def grade(score: float) -> str:
    return next(name for floor, name in GRADES if score >= floor)


def fold(midi: float, near: float) -> float:
    """The octave of `midi` closest to `near`."""
    return near + ((midi - near + 6) % 12) - 6


class Scorer:
    """Scores frames of (song seconds, sung MIDI or NaN). Targets include the recording's tuning and transposition."""

    def __init__(self, notes: dict, transpose: int = 0, *, frame_seconds: float | None = None):
        offset = notes.get("tuning", 0.0) + transpose
        self.notes = [{**n, "index": index, "target": n["semi"] + offset, "credit": 0.0, "total": 0, "dev": 0.0, "voiced": 0}
                      for index, n in enumerate(notes["notes"])]
        self.starts = [n["t0"] for n in self.notes]
        note_ends = {}
        for note in self.notes:
            index, end = note["line"], note["t1"]
            note_ends[index] = max(note_ends.get(index, end), end)
        # A lyric can stay on screen into an interlude. Settle its score from the last scorable note.
        self.lines = [{"end": note_ends.get(index, line["end"]), "credit": 0.0, "total": 0, "voiced": 0, "score": None}
                      for index, line in enumerate(notes["lines"])]
        self.frame_seconds = frame_seconds
        self.frames: list[dict[int, tuple[float, float | None]]] = [{} for _ in self.lines]
        self.last_target = self.notes[0]["target"] if self.notes else 60.0

    def note_at(self, t: float) -> dict | None:
        k = bisect.bisect_right(self.starts, t) - 1
        for i in range(k, max(-1, k - 3), -1):
            if t < self.notes[i]["t1"]:
                return self.notes[i]
        return None

    def frame(self, t: float, midi: float, only_line: int | None = None) -> dict:
        """Judge one frame and return the sung pitch and target the lane should draw."""
        slot = None if self.frame_seconds is None else math.floor((t + SLOT_EPSILON) / self.frame_seconds)
        center = t if slot is None else (slot + 0.5) * self.frame_seconds
        note = self.note_at(center)
        if note is not None:
            self.last_target = note["target"]
        sung = fold(midi, self.last_target) if math.isfinite(midi) else None
        shown = {"t": round(t, 3), "midi": None if sung is None else round(sung, 2), "hit": None, "note": None}
        if note is None or (only_line is not None and note["line"] != only_line):
            return shown
        line = self.lines[note["line"]]
        if line["score"] is not None:
            return shown
        shown["note"] = note["index"]
        grace = GRACE if note["t1"] - note["t0"] > 4 * GRACE else 0
        if not note["t0"] + grace <= center <= note["t1"] - grace:
            return shown
        deviation, credit = None, 0.0
        if sung is not None:
            deviation = sung - note["target"]
            credit = max(0.0, min(1.0, (ZERO_PITCH - abs(deviation)) / (ZERO_PITCH - FULL_PITCH)))
        shown["hit"] = credit == 1.0
        self._count(note, line, slot, credit, deviation)
        return shown

    def cover_playback(self, start: float, end: float, only_line: int | None = None) -> None:
        """Count played slots even when no microphone supplies data. Real samples can replace these slots."""
        if self.frame_seconds is None:
            return
        first = math.ceil((start - SLOT_EPSILON) / self.frame_seconds - 0.5)
        stop = math.ceil((end - SLOT_EPSILON) / self.frame_seconds - 0.5)
        last_target = self.last_target
        for slot in range(first, stop):
            self.frame((slot + 0.5) * self.frame_seconds, math.nan, only_line)
        self.last_target = last_target

    def _count(self, note: dict, line: dict, slot: int | None, credit: float, deviation: float | None) -> None:
        previous = None
        if slot is not None:
            frames = self.frames[note["line"]]
            previous = frames.get(slot)
            if previous is not None:
                old_credit, old_deviation = previous
                # Keep one winner per playback frame. Break ties by distance, with silence last.
                quality = (credit, -abs(deviation), -deviation) if deviation is not None else (credit, -math.inf, 0)
                old_quality = ((old_credit, -abs(old_deviation), -old_deviation) if old_deviation is not None
                               else (old_credit, -math.inf, 0))
                if quality <= old_quality:
                    return
            frames[slot] = (credit, deviation)
        old_credit, old_deviation = previous if previous is not None else (0, None)
        for totals in (line, note):
            totals["total"] += previous is None
            totals["voiced"] += (deviation is not None) - (old_deviation is not None)
            totals["credit"] += credit - old_credit
        note["dev"] += (deviation or 0) - (old_deviation or 0)

    def set_transpose(self, transpose: int, tuning: float) -> None:
        for note in self.notes:
            note["target"] = note["semi"] + tuning + transpose

    def reset_line(self, index: int) -> None:
        self.frames[index].clear()
        self.lines[index].update(credit=0.0, total=0, voiced=0, score=None)
        for note in self.notes:
            if note["line"] == index:
                note.update(credit=0.0, total=0, dev=0.0, voiced=0)

    def close_line(self, index: int) -> float | None:
        """Score one line now (learning ends a line when its sing step ends)."""
        line = self.lines[index]
        if line["score"] is None and line["total"]:
            coverage = line["voiced"] / line["total"]
            pitch = line["credit"] / max(1, line["voiced"])
            score = pitch * (1 - COVERAGE_WEIGHT) + coverage * COVERAGE_WEIGHT
            line["score"] = min(score, coverage / UNCAPPED_COVERAGE)
            self.frames[index].clear()
        return line["score"]

    def rewind(self, t: float) -> None:
        """Forget judgments of lines that end after `t` (a seek back or a restart)."""
        for index, line in enumerate(self.lines):
            if line["end"] > t:
                self.reset_line(index)

    def finish(self, now: float) -> list[int]:
        """Close lines that ended before `now` and return the newly scored line indexes."""
        done = []
        for index, line in enumerate(self.lines):
            if line["score"] is None and now >= line["end"] + SETTLE and self.close_line(index) is not None:
                done.append(index)
        return done

    def sang(self, index: int) -> bool:
        line = self.lines[index]
        return bool(line["total"]) and line["voiced"] >= SANG * line["total"]

    def total(self) -> float | None:
        scored = [line["score"] for line in self.lines if line["score"] is not None]
        return 100 * sum(scored) / len(scored) if scored else None

    def summary(self) -> dict | None:
        """Return the score, per-line results, and measured components for this microphone."""
        total = self.total()
        if total is None or not any(self.sang(k) for k, line in enumerate(self.lines) if line["score"] is not None):
            return None  # An idle microphone is not a player.
        judged = [line for line in self.lines if line["score"] is not None]
        voiced = sum(line["voiced"] for line in judged)
        frames = sum(line["total"] for line in judged)
        long_notes = [n for n in self.notes if n["t1"] - n["t0"] >= LONG_NOTE_S and self.lines[n["line"]]["score"] is not None]
        long_frames = sum(n["total"] for n in long_notes)
        shown = round(total, 1)
        return {"score": shown, "grade": grade(shown),
                "lines": [None if line["score"] is None else round(100 * line["score"], 1) for line in self.lines],
                "metrics": {"pitch": round(100 * sum(line["credit"] for line in judged) / voiced),
                            "coverage": round(100 * voiced / frames),
                            "long_notes": round(100 * sum(n["voiced"] for n in long_notes) / long_frames) if long_frames else None}}
