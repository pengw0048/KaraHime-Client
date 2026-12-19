"""Exercise output recovery without opening a window or touching system audio."""

import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from karoki import player


@pytest.mark.parametrize("condition", ["pause", "idle-active", "eof-reached", "seeking", "paused-for-cache",
                                       "moving-audio", "moving-video", "missing-audio"])
def test_only_reopen_once_when_both_clocks_stop(monkeypatch, condition):
    mpv = player.MpvPlayer(headless=True)
    mpv.process = SimpleNamespace(poll=lambda: None)
    properties = {"time-pos": 5, "audio-pts": 5, "idle-active": False, "seeking": False, "paused-for-cache": False}
    calls = []
    monkeypatch.setattr(mpv, "property", lambda name, fallback=None: properties.get(name, fallback))
    monkeypatch.setattr(mpv, "command", lambda *args: calls.append(args))
    monkeypatch.setattr(player, "time", SimpleNamespace(monotonic=lambda: now))
    for now in range(5):
        if condition == "moving-audio":
            properties["audio-pts"] += 1
        elif condition == "moving-video":
            properties["time-pos"] += 1
        elif condition == "missing-audio":
            properties["audio-pts"] = None
        else:
            properties[condition] = True
        mpv.state()
    assert calls == []
    properties.update({"time-pos": 20, "audio-pts": 20, condition: False})
    for now in range(5, 8):
        mpv.state()
    assert calls == []
    for now in range(8, 16):
        if now == 9:
            properties.update({"time-pos": 20.48, "audio-pts": 20.41})
        mpv.state()
    assert calls == [("ao-reload",)]


@pytest.mark.skipif(not player.MPV.is_file() or not shutil.which("ffmpeg"), reason="Local mpv and FFmpeg required")
def test_frozen_null_output_resumes_in_place(monkeypatch):
    with tempfile.TemporaryDirectory(dir=None if player.WINDOWS else "/tmp") as directory:
        root = Path(directory).resolve()
        monkeypatch.setattr(player, "ROOT", root)
        media = root / "data" / "fixture.mp4"
        media.parent.mkdir()
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:r=25:d=15",
                        "-f", "lavfi", "-i", "sine=duration=15", "-c:v", "mpeg4", "-c:a", "aac", str(media)],
                       check=True, timeout=20)
        mpv = player.MpvPlayer(headless=True)
        try:
            mpv.start()
            mpv.command("set_property", "ao-null-speed", 0)
            mpv.load(str(media), str(media), resume_at=3, volume=42)
            time.sleep(.4)
            # The new speed only takes effect when the null output is reopened.
            mpv.command("set_property", "ao-null-speed", 1)
            track = mpv.property("aid")
            start = mpv.state()["position_s"]
            assert start == pytest.approx(3, abs=.1)
            time.sleep(.5)
            assert mpv.state()["position_s"] == start
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                time.sleep(.2)
                state = mpv.state()
                if state["position_s"] > start + .5:
                    break
            assert start + .5 < state["position_s"] < start + 1.5
            assert mpv.property("audio-pts") > start + .3
            assert mpv.property("aid") == track and state["volume"] == 42
        finally:
            mpv.close()
