from __future__ import annotations
from collections import deque
import hashlib
import json
import math
import numpy as np
from karoki.live_pitch import HOP, SAMPLE_RATE, PitchStream
from karoki.scoring import SETTLE, Scorer, grade
TRAIL = 2000  # lane frames kept for clients that join late
SEEK_S = 1.0  # a clock jump larger than this is a seek
SKIP_S = 0.15  # a forward clock jump larger than this was not played
RESULTS_S = 2.5  # seconds a line result stays on the stage


class ScoringSession:
    """One score on the playback clock, with a pitch stream for each microphone."""

    def __init__(self, item_id: int, notes: dict, *, transpose: int = 0, offset_s: float = 0.0):
        self.item_id = item_id
        self.source = None  # the shown lyrics the notes came from, set by the pipeline
        self.transpose = transpose
        self.offset_s = offset_s
        self.streams: dict[int, PitchStream] = {}
        self._set_notes(notes)
        self.clock = None  # (monotonic seconds, song seconds, playing)
        self._seeked_at = -math.inf
        self.since = -math.inf  # host seconds before which captured audio belongs to a pause or an earlier position
        self._cover_from = -math.inf  # song second before which playback is not counted as played
        self.trail = deque(maxlen=TRAIL)  # (sequence, channel, song t, folded MIDI or None, hit, note index)
        self.results = deque(maxlen=64)  # (sequence, line, score 0..100, monotonic)
        self.sequence = 0
        self.learning = False  # learn mode judges one line, only while it is being sung
        self.judge_line: int | None = None
        self._learn_sampled = False
        self._learn_tail = None  # last playing clock and segment end while delayed mic frames drain
        self.takes = 0  # Learn takes and scoring seeks reset the displayed trail.

    def _set_notes(self, notes: dict) -> None:
        self.notes = notes
        self.notes_id = hashlib.sha256(json.dumps(notes, sort_keys=True).encode()).hexdigest()[:16]
        self.scorer = Scorer(notes, self.transpose, frame_seconds=HOP / SAMPLE_RATE)

    def regroup(self, notes: dict) -> None:
        """Keep the clock and microphone streams while changing practice targets."""
        self._set_notes(notes)
        self._clear_take()

    def set_transpose(self, semitones: int) -> None:
        if semitones != self.transpose:
            self.transpose = semitones
            self.scorer.set_transpose(semitones, self.notes.get("tuning", 0.0))

    def sample_clock(self, monotonic: float, position: float | None, playing: bool) -> None:
        if monotonic < self._seeked_at:
            return
        if position is None:
            self.clock = None
            return
        previous, expected = self.clock, self.song_time(monotonic, compensate=False)
        self.clock = (monotonic, position, playing)
        jump = None if expected is None else position - expected
        if previous is None or jump > SKIP_S:
            self._cover_from = position - min(0.0, self.offset_s)  # playback did not play up to here
        if (previous is not None and previous[2] and abs(jump) <= SEEK_S
                and (not self.learning or self.judge_line is not None)):
            # Counting trails playback by SETTLE, so microphone frames still on their way are not counted as silence.
            behind = self.offset_s + SETTLE
            self.scorer.cover_playback(max(previous[1] - behind, self._cover_from), position - behind, self.judge_line)
        if jump is not None and (abs(jump) > SEEK_S or playing and not previous[2]):
            seeking = abs(jump) > SEEK_S
            # Playback restarts here, after a seek or a pause. Audio captured before then (and for the offset the
            # voice lags by) is still on its way through the streams; it belongs to the earlier position or the
            # pause and is never judged on this clock.
            began = monotonic if seeking else monotonic - max(0.0, jump)
            self.since = began + max(0.0, self.offset_s)
            self._cover_from = self.song_time(self.since)
            for stream in self.streams.values():
                stream.reset()
            if seeking and not self.learning:
                if jump < 0:
                    self.scorer.rewind(position - min(0.0, self.offset_s))
                self._clear_take()
        if self.learning:
            return  # learning closes each line when its sing step ends
        for line in self.scorer.finish(position - self.offset_s):
            if self.scorer.sang(line):
                self._line_result(line, 100 * self.scorer.lines[line]["score"], monotonic)

    def _clear_take(self) -> None:
        self.trail.clear()
        self.results.clear()
        self.takes += 1

    def seek(self, monotonic: float, position: float, previous: float | None) -> None:
        """Discard queued audio and reopen lines when an explicit seek moves back."""
        self._seeked_at = monotonic
        self._learn_tail = None
        if not self.learning and (previous is None or position < previous):
            self.scorer.rewind(position - min(0.0, self.offset_s))
        self.clock = None
        self.since = monotonic + max(0.0, self.offset_s)
        for stream in self.streams.values():
            stream.reset()
        self._clear_take()

    def _line_result(self, line: int, score: float, now: float) -> None:
        self.sequence += 1
        self.results.append((self.sequence, line, round(score), now))

    def song_time(self, host: float, *, compensate: bool = True, clock: tuple | None = None) -> float | None:
        """Song second heard at host time `host`, by the latest clock sample or a given one."""
        clock = clock or self.clock
        if clock is None:
            return None
        monotonic, position, playing = clock
        return (position + (host - monotonic) if playing else position) - (self.offset_s if compensate else 0.0)

    def add(self, channel: int, start: float, samples: np.ndarray) -> None:
        stream = self.streams.setdefault(channel, PitchStream())
        clock = self._learn_tail[0] if self._learn_tail else self.clock
        if (clock is None or not clock[2] or start < self.since
                or (self.learning and self.judge_line is None)):
            stream.reset()  # audio from a pause, or from before a seek, is never judged later
            return
        stream.add(start, samples)
        for host, midi in stream.frames():
            t = self.song_time(host, clock=clock)
            if t is None or (self._learn_tail and t >= self._learn_tail[1]):
                continue
            shown = self.scorer.frame(t, midi, self.judge_line if self.learning else None)
            if self.learning and shown["hit"] is not None:
                self._learn_sampled = True
            self.sequence += 1
            self.trail.append((self.sequence, channel, shown["t"], shown["midi"], shown["hit"], shown["note"]))

    def start_line(self, index: int) -> None:
        """Learn mode: judge `index` from now on, forgetting an earlier take of it."""
        self.scorer.reset_line(index)
        self._clear_take()
        self._learn_sampled = False
        self.judge_line = index
        self._learn_tail = None

    def finish_line_playback(self, end: float, clock: tuple) -> float:
        """Pause at the segment boundary but judge delayed frames on the clock that played it."""
        self._learn_tail = (clock, end)
        return clock[0] + end - clock[1] + max(0.0, self.offset_s) + SETTLE

    def end_line(self, index: int, now: float, *, completed: bool = True) -> float | None:
        """Learn mode: return the shared score for a completed sung line, 0..100."""
        if self.judge_line != index:
            return None
        self.judge_line = None
        self._learn_tail = None
        if not completed or not self._learn_sampled:
            self.scorer.reset_line(index)
            return None
        score = self.scorer.close_line(index)
        if score is None:
            return None
        self._line_result(index, 100 * score, now)
        return 100 * score

    def line_notes(self, index: int) -> dict:
        """Per-note hit share and mean deviation of a learned line, for colouring the sheet."""
        return {note["index"]: {"hit": round(note["credit"] / note["total"], 2),
                                "voiced": round(note["voiced"] / note["total"], 2),
                                "dev": round(note["dev"] / note["voiced"], 2) if note["voiced"] else None}
                for note in self.scorer.notes if note["line"] == index and note["total"]}

    def stage(self, cursor: int | None, now: float) -> dict:
        """Lane frames and line results after `cursor`, for one stage client."""
        since = -1 if cursor is None or cursor > self.sequence else cursor  # a cursor past this session is another's
        trail = [[channel, t, midi, hit, note] for sequence, channel, t, midi, hit, note in self.trail if sequence > since]
        results = [{"line": line, "score": score, "grade": grade(score)}
                   for sequence, line, score, at in self.results if sequence > since and now - at < RESULTS_S]
        return {"cursor": self.sequence, "trail": trail, "results": results, "channels": sorted(self.streams),
                "transpose": self.transpose, "offset_s": self.offset_s, "takes": self.takes}

    def summary(self) -> dict | None:
        """Return the song's shared closing score if anyone sang."""
        self.scorer.finish(math.inf)
        return self.scorer.summary()
