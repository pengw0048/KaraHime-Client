"""Run against an installed, disposable application tree without a desktop session."""
import asyncio
import shutil
from types import SimpleNamespace
import json
import urllib.request
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

root = Path.cwd()
os.environ["PATH"] = str(root / "runtime/bin") + os.pathsep + os.environ["PATH"]
os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(root / "runtime/browsers")
os.environ["KAROKI_CLOUD_URL"] = "http://127.0.0.1:9"
assert not (root / "data").exists(), "Use only a clean disposable installation"
from karoki import pipeline
from karoki.japanese_render import _font
from karoki.subtitle_style import available_fonts
from karoki.player import MpvPlayer
from karoki.subscription_client import WindowsCredentialStore
from playwright.sync_api import sync_playwright
import win32cred
import websockets


async def test_replay(player, audio):
    from karoki.scoring_session import ScoringSession

    fixture = Path(__file__).resolve().parents[2] / "dist/windows"
    capture = json.loads((fixture / "take.json").read_text(encoding="utf-8"))
    clock = (capture["start_monotonic_ns"] / 1e9, 0.0, True)

    class Microphone:
        def channel_managers(self):
            return {1: SimpleNamespace(_status={"running": True})}

        async def start_recording(self, path, *, channel):
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(fixture / "take.wav", path)

        async def stop_recording(self, *, channel):
            return capture

    async def check_track(start, end, phase, **kwargs):
        if phase == "replay":
            assert player.property("aid") == player.track_ids["take"]
            played.append(phase)

    played = []
    session = SimpleNamespace(offset_s=0, end_line=lambda *args, **kwargs: None)
    session.song_time = lambda t, clock: ScoringSession.song_time(session, t, clock=clock)
    app = SimpleNamespace(player=player, player_state={}, scoring=session, learning={"play_clock": clock},
                          microphone=Microphone(), _player_call=asyncio.to_thread, _learn_play=check_track)
    actions = pipeline.Pipeline._LearnActions(app)
    actions._asset = lambda: {"instrumental_path": str(audio)}
    await actions.sing(0, 0, 1, 0)
    await actions.replay(0, 0, 1)
    assert played == ["replay"] and player.property("aid") == player.track_ids["instrumental"]
    # The fixture injects a positive 40 ms pulse above a zero-mean sine accompaniment.
    import numpy as np
    mix = next((root / "data/recordings/learn").glob("*.replay.flac"))
    pcm = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(mix), "-ac", "1", "-f", "f32le", "-"])
    assert np.frombuffer(pcm, dtype="<f4")[:1920].mean() > .08
    print("Native take mixed, selected and restored", flush=True)


def test_media():
    assert len(available_fonts()) == 3
    for font in available_fonts():
        assert _font(60, font["id"]).getlength("夜に駆ける") > 100
    player = MpvPlayer(headless=True)
    try:
        try:
            player.start()
        except Exception:
            print(player.log_path.read_text(errors="replace")[-1500:])
            raise
        print("Player", player.property("mpv-version"), flush=True)
        player.set_pitch(2)
        path = root / "data/测试 song.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:size=320x180",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", "5", "-c:v", "mpeg4", str(path)], check=True)
        # Released 3.0 clients save Opus bytes with an MP3 extension.
        opus = path.with_suffix(".opus")
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-c:a", "libopus", "-b:a", "192k", str(opus)],
                       check=True)
        legacy = path.with_suffix(".mp3")
        shutil.copyfile(opus, legacy)
        for stem in (opus, legacy):
            subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(stem), "-f", "null", "-"], check=True)
            player.load(str(path), str(stem), paused=True)
            player.command("set_property", "pause", False)
            deadline = time.monotonic() + 5
            while (player.property("time-pos", 0) or 0) < .2:
                assert time.monotonic() < deadline, "Opus playback did not advance"
                time.sleep(.05)
            assert player.property("aid") == player.track_ids["instrumental"]
            assert player.property("audio-codec-name") == "opus"
            print("Opus accompaniment loaded", stem.suffix, flush=True)
        audio = path.with_suffix(".wav")
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), str(audio)], check=True)
        player.load(str(path), str(audio), paused=True, pitch_semitones=0)
        assert player.property("pitch") == 1
        asyncio.run(test_replay(player, audio))
        from karoki.preparation_process import ResidentPreparationProcess
        async def measure():
            worker = ResidentPreparationProcess(root)
            try:
                result = await worker.call("prepare_loudness", str(audio), timeout=30)
                assert result
            finally:
                await worker.close()
        asyncio.run(measure())
    finally:
        player.close()


async def test_service():
    app = pipeline.Pipeline("http://127.0.0.1:8080", headless=True)
    try:
        await app.start()
        assert isinstance(await app.state(), dict)
        print("Pipeline and SQLite ready", flush=True)
        if os.environ.get("TEST_LIVE_SEARCH") == "true":
            await app.set_search_settings(["youtube", "youtube_music", "bilibili"])
    finally:
        await app.close()


if __name__ == "__main__":
    print(sys.executable, sys.flags.utf8_mode, sys.getfilesystemencoding(), flush=True)
    with tempfile.TemporaryDirectory() as profile, sync_playwright() as pw:
        with pw.chromium.launch_persistent_context(profile, headless=True) as browser:
            browser.new_page().goto("about:blank")
    test_media()
    asyncio.run(test_service())
    child = subprocess.check_output([sys.executable, "-c", "import sys; print(sys.flags.utf8_mode, '歌')"])
    assert child.decode().strip() == "1 歌"
    with subprocess.Popen([sys.executable, "-u", "-m", "karoki.windows_desktop", "--headless"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as service:
        line = service.stdout.readline().decode().strip()
        assert line.startswith("READY "), line
        url = "http://127.0.0.1:" + line.split()[1]
        def read(path):
            with urllib.request.urlopen(url + path, timeout=15) as response:
                return response.read()
        assert json.loads(read("/api/health"))["status"] == "ready"
        assert json.loads(read("/api/client"))["host"]
        assert b"KaraHime" in read("/") and b"stage.js" in read("/stage.html")
        if os.environ.get("TEST_LIVE_SEARCH") == "true":
            request = urllib.request.Request(url + "/api/search", json.dumps({"query": "Aimer カタオモイ"}).encode(),
                                             {"Content-Type": "application/json", "Origin": url})
            with urllib.request.urlopen(request, timeout=90) as response:
                result = json.load(response)
            print("Search providers:", {k: v["status"] for k, v in result["providers"].items()}, flush=True)
        service.stdin.close()
        service.wait(timeout=30)
        print("Desktop service ready, local host access confirmed, clean exit", service.returncode)
