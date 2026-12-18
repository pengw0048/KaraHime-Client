import math

import numpy as np
import pytest

from karoki import live_pitch, scoring


def packet(start, samples):
    return live_pitch.HEADER.pack(start, len(samples), 0) + np.asarray(samples, dtype="<f4").tobytes()


def test_packets_survive_arbitrary_read_boundaries():
    data = packet(10.0, [0.1, 0.2]) + packet(10.5, [0.3])
    reader = live_pitch.PacketReader()
    parts = [reader.feed(data[:7]), reader.feed(data[7:30]), reader.feed(data[30:])]
    packets = [p for part in parts for p in part]
    assert [(start, list(np.round(samples, 3))) for start, samples in packets] == [(10.0, [0.1, 0.2]), (10.5, [0.3])]


def test_stream_emits_timed_pitch_and_restarts_after_a_gap():
    n = np.arange(16000) / 16000  # a voice-like A3 with harmonics; SwiftF0 is unsure of pure sines
    tone = (0.3 * sum(np.sin(2 * np.pi * 220 * h * n) / h for h in range(1, 8))).astype(np.float32)
    stream = live_pitch.PitchStream()
    frames = []
    for k in range(0, 16000, 120):
        stream.add(100.0 + k / 16000, tone[k:k + 120])
        frames += stream.frames()
    assert frames[0][0] == 100.0 and abs(frames[1][0] - frames[0][0] - 0.016) < 1e-9
    voiced = [midi for _, midi in frames[5:] if not math.isnan(midi)]
    assert len(voiced) > 40 and abs(np.median(voiced) - 57) < 0.2  # A3
    stream.add(200.0, tone[:2000])
    assert stream.frames()[0][0] == 200.0


def notes():
    return {"tuning": 0.2, "lines": [{"start": 0.0, "end": 2.0}, {"start": 3.0, "end": 4.0}],
            "notes": [{"line": 0, "t0": 0.0, "t1": 1.0, "semi": 60}, {"line": 0, "t0": 1.0, "t1": 2.0, "semi": 64},
                      {"line": 1, "t0": 3.0, "t1": 4.0, "semi": 67}]}


def test_lines_score_on_pitch_frames_forgiving_octaves_and_following_transposition():
    scorer = scoring.Scorer(notes(), transpose=-2)
    for k in range(200):  # line 0: on pitch an octave up, with the recording's tuning and the transposition
        t = k / 100
        target = (60 if t < 1 else 64) + 0.2 - 2 + 12
        assert scorer.frame(t, target)["hit"] in (True, None)
    assert scorer.finish(2.1) == []  # not settled yet
    assert scorer.finish(2.3) == [0]
    for k in range(100):  # line 1: silent
        scorer.frame(3 + k / 100, math.nan)
    assert scorer.finish(5.0) == [1]
    assert [line["score"] for line in scorer.lines] == [1.0, 0.0]
    summary = scorer.summary()
    assert summary["score"] == 50.0 and summary["grade"] == "C" and summary["lines"] == [100.0, 0.0]
    assert summary["metrics"] == {"pitch": 100, "coverage": 67, "long_notes": 67}


def test_lane_frames_fold_toward_the_current_note():
    scorer = scoring.Scorer(notes())
    shown = scorer.frame(0.5, 60.2 - 12)
    assert shown["midi"] == 60.2 and shown["hit"] is True
    assert scoring.grade(91) == "SS" and scoring.grade(59.9) == "C"


@pytest.mark.parametrize("lyric_end", [0.8, 6.0])
def test_line_settles_after_its_last_note_even_if_the_lyric_ends_elsewhere(lyric_end):
    song = {"lines": [{"start": 0, "end": lyric_end}],
            "notes": [{"line": 0, "t0": 0, "t1": 1.0, "semi": 60}]}
    scorer = scoring.Scorer(song)
    for k in range(100):
        scorer.frame(k / 100, 60)
    assert scorer.finish(1.29) == []
    assert scorer.finish(1.31) == [0]
    assert scorer.lines[0]["score"] == 1.0


def test_slightly_late_and_short_held_notes_preserve_most_points_but_reduce_coverage():
    held = {"tuning": 0.0, "lines": [{"start": 0.0, "end": 2.0}], "notes": [{"line": 0, "t0": 0.0, "t1": 2.0, "semi": 60}]}
    late = scoring.Scorer(held)
    for k in range(200):
        late.frame(k / 100, math.nan if k < 15 else 60.0)  # comes in 150 ms late
    late.finish(5.0)
    assert late.summary()["score"] > 99
    assert late.summary()["metrics"] == {"pitch": 100, "coverage": 95, "long_notes": 95}
    short = scoring.Scorer(held)
    for k in range(200):
        short.frame(k / 100, 60.0 if k < 100 else math.nan)  # stops halfway through the held note
    short.finish(5.0)
    assert short.summary()["score"] == pytest.approx(92.5, abs=0.1)
    assert short.summary()["metrics"] == {"pitch": 100, "coverage": 50, "long_notes": 50}
    wrong = scoring.Scorer(held)
    for k in range(200):
        wrong.frame(k / 100, 63.0)  # held to the end, a minor third off
    wrong.finish(5.0)
    assert wrong.summary()["score"] == 15.0
    assert wrong.summary()["metrics"] == {"pitch": 0, "coverage": 100, "long_notes": 100}


@pytest.mark.parametrize(("error", "credit", "hit"), [(0.4, 100, True), (-0.75, 75, False), (1, 50, False), (-1.6, 0, False)])
def test_pitch_credit_falls_with_distance_after_octave_folding(error, credit, hit):
    song = {"lines": [{"start": 0, "end": 0.4}], "notes": [{"line": 0, "t0": 0, "t1": 0.4, "semi": 60}]}
    scorer = scoring.Scorer(song)
    for k in range(40):
        shown = scorer.frame(k / 100, 72 + error)
        if shown["hit"] is not None:
            assert shown["hit"] is hit and shown["note"] == 0
    scorer.finish(1.0)
    assert scorer.summary()["metrics"] == {"pitch": credit, "coverage": 100, "long_notes": None}


def test_a_few_well_pitched_frames_cannot_earn_a_high_line_score():
    scorer = scoring.Scorer(notes())
    for k in range(200):
        scorer.frame(k / 100, 60.2 if 30 <= k < 40 else math.nan)
    assert 0.1 < scorer.close_line(0) < 0.12
    assert scorer.summary() is None


def test_a_seek_back_forgets_only_the_lines_playback_reaches_again():
    song = {"tuning": 0.0, "lines": [{"start": 1.0, "end": 3.0}, {"start": 4.2, "end": 6.0}],
            "notes": [{"line": 0, "t0": 1.0, "t1": 3.0, "semi": 60}, {"line": 1, "t0": 4.2, "t1": 6.0, "semi": 60}]}
    scorer = scoring.Scorer(song)
    for k in range(100, 600):
        scorer.frame(k / 100, 60.0)
    assert scorer.finish(6.5) == [0, 1]
    scorer.rewind(3.2)  # a lyric tap on line 1 seeks one second before it, 0.2 s after line 0 ended
    assert scorer.lines[0]["score"] == 1.0 and scorer.lines[1]["score"] is None and scorer.lines[1]["total"] == 0
    assert scorer.summary()["lines"] == [100.0, None]


def test_the_closing_grade_matches_the_shown_score():
    scorer = scoring.Scorer(notes())
    for line, score in zip(scorer.lines, (1.0, 0.79966)):  # a total of 89.983, shown as 90.0
        line.update(score=score, credit=10, total=10, voiced=10)
    summary = scorer.summary()
    assert summary["score"] == 90.0 and summary["grade"] == "SS"
