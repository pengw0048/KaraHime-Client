"""Live pitch of one microphone from the helper's dry 16 kHz stream (see native/mic-helper PitchStream)."""

from __future__ import annotations

import math
import struct

import numpy as np

SAMPLE_RATE = 16000
HOP = 256  # SwiftF0 frame step: 16 ms
LEFT = 11  # frames of context re-run before the newest frames
AHEAD = 2  # newest frames wait for right context before they are emitted
CONFIDENCE = 0.3
SILENCE = 1e-3  # peak level below which a frame is unvoiced
GAP_S = 0.1  # a jump in packet times larger than this restarts the stream
HEADER = struct.Struct("<dII")


class PacketReader:
    """Split the helper's byte stream into (host seconds of the first sample, samples) packets."""

    def __init__(self):
        self._pending = b""

    def feed(self, data: bytes) -> list[tuple[float, np.ndarray]]:
        self._pending += data
        packets, at = [], 0
        while len(self._pending) - at >= HEADER.size:
            start, count, _ = HEADER.unpack_from(self._pending, at)
            size = HEADER.size + 4 * count
            if len(self._pending) - at < size:
                break
            packets.append((start, np.frombuffer(self._pending, dtype="<f4", count=count, offset=at + HEADER.size).copy()))
            at += size
        self._pending = self._pending[at:]
        return packets


class PitchStream:
    """Rolling buffer that emits (host seconds, MIDI or NaN) once per 16 ms frame."""

    def __init__(self, detector=None):
        self._detector = detector
        self.reset()

    def reset(self) -> None:
        self._buffer = np.zeros(0, dtype=np.float32)
        self._base = 0  # absolute index of _buffer[0]
        self._total = 0
        self._emitted = 0  # frames already emitted
        self._origin = None  # host seconds of absolute sample 0

    def add(self, start: float, samples: np.ndarray) -> None:
        if self._origin is not None and abs(start - (self._origin + self._total / SAMPLE_RATE)) > GAP_S:
            self.reset()  # dropped packets or a restarted tap
        if self._origin is None:
            self._origin = start
        self._buffer = np.concatenate([self._buffer, samples.astype(np.float32, copy=False)])
        self._total += len(samples)

    def frames(self) -> list[tuple[float, float]]:
        available = self._total // HOP
        last = available - AHEAD
        if last - self._emitted < 2 or self._origin is None:
            return []
        if self._detector is None:
            from swift_f0 import SwiftF0
            self._detector = SwiftF0(spin=False)
        first = max(0, self._emitted - LEFT)
        audio = self._buffer[first * HOP - self._base:available * HOP - self._base]
        result = self._detector.detect(audio, SAMPLE_RATE, fmin=60.0, fmax=1100.0)
        out = []
        for frame in range(self._emitted, last):
            i = frame - first
            if i >= len(result.pitch_hz):
                break
            chunk = audio[i * HOP:(i + 1) * HOP]
            confidence = 0.0 if not len(chunk) or float(np.max(np.abs(chunk))) < SILENCE else float(result.confidence[i])
            hz = float(result.pitch_hz[i])
            midi = 69 + 12 * math.log2(hz / 440) if confidence >= CONFIDENCE and hz > 0 else math.nan
            out.append((self._origin + frame * HOP / SAMPLE_RATE, midi))
        self._emitted = last
        keep = max(0, self._emitted - LEFT) * HOP
        if keep > self._base:
            self._buffer = self._buffer[keep - self._base:]
            self._base = keep
        return out
