"""Own one local mpv process; expose fixed business controls, never raw IPC."""

from __future__ import annotations

import json
import logging
import math
from contextlib import suppress
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from fractions import Fraction
from karoki.loudness import audio_filter
from karoki.version import APP_TITLE

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = sys.platform == "win32"
MPV = ROOT / ("runtime/bin/mpv.exe" if WINDOWS else "data/tools/mpv/mpv.app/Contents/MacOS/mpv")


def audio_device(uid):
    if WINDOWS:
        return "wasapi/" + uid.removeprefix("{0.0.0.00000000}.")
    return "coreaudio/" + uid


HUD_SCRIPT = Path(__file__).with_name("karahime_hud.lua")
IDLE_IMAGES = {language: ROOT / f"web/assets/idle-stage-{language}.jpg" for language in ("zh", "en")}
WINDOW_BRIDGE = ROOT / "data/tools/karahime-titlebar.dylib"
BUNDLED_WINDOW_BRIDGE = ROOT / "KaraHime.app/Contents/Resources/karahime-titlebar.dylib"
VOCAL_MODES = ("original", "pure_instrumental", "instrumental")


class MpvPlayer:
    def __init__(self, *, headless: bool = False):
        self.headless = headless
        self.process = None
        self._timed_out_process = None
        files = ROOT / "data/player" / f"mpv-{os.getpid()}-{secrets.token_hex(4)}"
        self.log_path = files.with_suffix(".log")
        # A socket address holds 103 bytes, fewer than the data folder of a long user name; start() makes it.
        self.socket_path = self._socket_directory = None
        from karoki.presentation import PlayerPresentation
        self.presentation = PlayerPresentation(files, headless=headless)
        self.vocal_mode = "instrumental"
        self.accompaniment_mode = "instrumental"
        self._lyrics_visible = True
        self.track_ids = {}
        self._idle_image = False
        self._language = "zh"
        self.error = None
        self._log = None
        self._lifeline = None
        self._output_uid = None
        self._last_position = None
        self._reopened_at = None
        self._stalled_audio = None
        self._route_blocked = False
        self._route_resume_mute = False
        self._fullscreen = False
        self._window_maximized = False
        self._window_geometry = None
        self._window_scale = None
        self._pitch_semitones = 0
        self._sync_offset_ms = 0
        self._normalization_gain_db = 0.0
        self._media_display = {}
        self._display_dimensions = (1920, 1080)

    def start(self) -> None:
        if self.process and self.process.poll() is None:
            return
        if not MPV.is_file():
            raise RuntimeError("Local player is missing; run scripts/setup_player.py")
        if WINDOWS:
            self._pipe = r"\\.\pipe\karahime-" + secrets.token_hex(16)
        elif self.socket_path is None:
            self._socket_directory = Path(tempfile.mkdtemp(prefix="kh-", dir="/tmp"))
            self.socket_path = self._socket_directory / "mpv.sock"
        for directory in ([self.log_path.parent] if WINDOWS else [self.socket_path.parent, self.log_path.parent]):
            directory.mkdir(parents=True, exist_ok=True)
            os.chmod(directory, 0o700)
        if not WINDOWS:
            self.socket_path.unlink(missing_ok=True)
        if self._log:
            self._log.close()
        self._log = self.log_path.open("a")
        # mpv quits when this socket closes, so a crashed controller never leaves a playing window behind.
        if self._lifeline:
            self._lifeline.close()
        if not WINDOWS:
            self._lifeline, lifeline = socket.socketpair()
        args = [str(MPV), "--no-config", "--load-scripts=no", "--idle=yes",
                # AppKit owns typing/editing; only our forced mouse bindings remain.
                "--input-default-bindings=no",
                "--osc=no", "--load-context-menu=no", "--load-select=no",
                "--script=" + str(HUD_SCRIPT), "--osd-on-seek=no", "--osd-bar=no",
                "--osd-align-x=center", "--osd-align-y=top", "--osd-margin-y=64",
                "--keep-open=yes", "--no-terminal", "--hwdec=auto-safe",
                # Preserve manual window sizing without stretching the video.
                "--keepaspect-window=no", "--auto-window-resize=no",
                # CoreAudio rejects some planar decoder formats during track
                # changes. Interleaved float preserves precision and source rate.
                "--audio-format=float",
                "--af=" + audio_filter(self._normalization_gain_db),
                "--input-ipc-server=" + (self._pipe if WINDOWS else str(self.socket_path)), "--volume=100", "--volume-max=130",
                "--speed=1", f"--pitch={2 ** (self._pitch_semitones / 12)}",
                f"--audio-delay={self._sync_offset_ms / 1000}",
                "--sub-visibility=" + ("yes" if self._lyrics_visible else "no"),
                # Native output diagnostics can contain private device UIDs.
                "--msg-level=all=no"]
        if WINDOWS:
            args += ["--sub-fonts-dir=" + str(ROOT / "runtime/fonts")]
            if self.headless:
                args.remove("--no-terminal")
                args.remove("--msg-level=all=no")
                args += ["--terminal=yes", "--msg-level=all=warn"]
        else:
            args += ["--macos-geometry-calculation=visible", f"--input-ipc-client=fd://{lifeline.fileno()}"]
        if self._output_uid and not self.headless:
            args += ["--audio-device=" + audio_device(self._output_uid)]
        if self._route_blocked or self._output_uid or self._route_resume_mute:
            args += ["--mute=yes"]
        args += ["--fullscreen=" + ("yes" if self._fullscreen else "no"),
                 "--window-maximized=" + ("yes" if self._window_maximized else "no")]
        if self._window_geometry:
            args += [f"--geometry={self._window_geometry[0]}x{self._window_geometry[1]}"]
        elif self._window_scale is not None:
            args += [f"--window-scale={self._window_scale}"]
        if self.headless:
            args += ["--vo=null", "--ao=null"]
            if not WINDOWS:
                args += ["--macos-app-activation-policy=prohibited"]
        else:
            args += ["--force-window=yes", "--title=" + APP_TITLE]
            if WINDOWS and (parent := os.environ.get("KARAHIME_VIDEO_HWND")):
                args += [f"--wid={int(parent)}"]
            if sys.platform == "darwin":
                # mpv reapplies this option whenever its video output initializes.
                policy = "accessory" if self.presentation.mode == "split" else "regular"
                args += ["--macos-app-activation-policy=" + policy]
        environment = None
        if sys.platform == "darwin" and not self.headless:
            app_bundle = os.environ.get("KARAHIME_APP_BUNDLE")
            bundled_bridge = (Path(app_bundle) / "Contents/Resources/karahime-titlebar.dylib"
                              if app_bundle else BUNDLED_WINDOW_BRIDGE)
            bridge = bundled_bridge if bundled_bridge.is_file() else WINDOW_BRIDGE
            if not bridge.is_file():
                try:
                    subprocess.run(["sh", str(HUD_SCRIPT.parents[1] / "scripts/build_player_bridge.sh")],
                                   check=True, capture_output=True, timeout=30)
                except subprocess.SubprocessError as error:
                    raise RuntimeError("Player window bridge could not be built") from error
            environment = os.environ.copy()
            environment.update(self.presentation.environment())
            existing = environment.get("DYLD_INSERT_LIBRARIES")
            environment["DYLD_INSERT_LIBRARIES"] = str(bridge) + (":" + existing if existing else "")
        if WINDOWS:
            self.process = subprocess.Popen(args, stdout=self._log, stderr=self._log, stdin=subprocess.DEVNULL)
        else:
            self._spawn_unix(args, environment, lifeline)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self._ready():
                return self._initialize_window()
            if self.process.poll() is not None:
                break
            time.sleep(0.05)
        code = self.process.poll()
        self.close(keep_log=True)
        raise RuntimeError(f"Local player failed to start (exit {code})")

    def _spawn_unix(self, args, environment, lifeline):
        try:
            self.process = subprocess.Popen(args, stdout=self._log, stderr=self._log, env=environment,
                                            pass_fds=(lifeline.fileno(),))
        finally:
            lifeline.close()
        # The lifeline never reads, so it asks for no events.
        with suppress(OSError):
            self._lifeline.sendall(b'{"command": ["disable_event", "all"]}\n')

    def _ready(self):
        if WINDOWS:
            try:
                self.command("get_property", "mpv-version")
                return True
            except (OSError, RuntimeError):
                return False
        if self.socket_path.exists() and self._socket_accepts():
            os.chmod(self.socket_path, 0o600)
            return True
        return False

    def _initialize_window(self):
        if self._output_uid and not self.headless:
            try:
                self._confirm_output_device(self._output_uid)
                if not self._route_blocked:
                    self.command("set_property", "mute", self._route_resume_mute)
            except (RuntimeError, OSError):
                # A disconnected saved output stays silent while the
                # controller waits for an explicit verified route.
                self._route_blocked = True
        self._show_idle_image()

    def _socket_accepts(self) -> bool:
        """mpv creates the socket file before it listens; a refused connection means it is not ready yet."""
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            try:
                probe.connect(str(self.socket_path))
            except ConnectionRefusedError:
                return False
            except OSError:
                pass  # any other failure is reported by the first command, as before
        return True

    def command(self, *command):
        process = self.process
        if not process or process.poll() is not None:
            raise RuntimeError("Local player is not running")
        try:
            return self._ipc_reply(command)
        except TimeoutError:
            if self._timed_out_process is process and process.poll() is None:
                logging.getLogger(__name__).warning("Stopping mpv after two consecutive IPC timeouts")
                process.kill()
            self._timed_out_process = process
            raise

    def _ipc_reply(self, command):
        if WINDOWS:
            from karoki.windows_runtime import pipe_reply
            response = pipe_reply(self._pipe, command)
            self._timed_out_process = None
            if response.get("error") != "success":
                raise RuntimeError("Player command failed: " + response.get("error", "unknown"))
            return response.get("data")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.connect(str(self.socket_path))
            client.sendall((json.dumps({"command": list(command), "request_id": 1}) + "\n").encode())
            with client.makefile("r") as stream:
                for line in stream:
                    response = json.loads(line)
                    if response.get("request_id") != 1:
                        continue
                    self._timed_out_process = None
                    if response.get("error") != "success":
                        raise RuntimeError("Player command failed: " + response.get("error", "unknown"))
                    return response.get("data")
        raise RuntimeError("Local player closed its control connection")

    def property(self, name, fallback=None):
        try:
            return self.command("get_property", name)
        except RuntimeError:
            return fallback

    @staticmethod
    def local_asset(path: str | Path) -> str:
        path = Path(path).resolve()
        if not path.is_relative_to(ROOT / "data") or not path.is_file():
            raise ValueError("Player accepts only completed project assets")
        return str(path)

    def load(self, media: str, instrumental: str, subtitles: str | None = None, *, resume_at: float = 0,
             paused: bool = False, vocal_mode: str = "instrumental", volume: float = 100,
             pitch_semitones: int | None = None, sync_offset_ms: int | None = None,
             normalization_gain_db: float = 0.0, pure_instrumental: str | None = None,
             accompaniment_mode: str = "instrumental") -> None:
        self._last_position = None
        self._reopened_at = None
        self._hidden_video = None  # a new file brings its own video track
        normalization_filter = audio_filter(normalization_gain_db)
        if vocal_mode not in VOCAL_MODES:
            raise ValueError("Requested audio mode is not available")
        if accompaniment_mode not in ("instrumental", "pure_instrumental"):
            raise ValueError("Requested accompaniment mode is not available")
        if pitch_semitones is not None:
            self._integer_setting(pitch_semitones, -6, 6, "Pitch")
        if sync_offset_ms is not None:
            self._integer_setting(sync_offset_ms, -500, 500, "Audio synchronization")
        media = self.local_asset(media)
        instrumental = self.local_asset(instrumental)
        pure_instrumental = self.local_asset(pure_instrumental) if pure_instrumental is not None else None
        if vocal_mode == "pure_instrumental" and pure_instrumental is None:
            vocal_mode = "instrumental"
        if accompaniment_mode == "pure_instrumental" and pure_instrumental is None:
            accompaniment_mode = "instrumental"
        self._remember_window()
        # Clearing one song's lyrics must not disable selection for later songs.
        # vid=auto: learn mode turns video off at runtime, which mpv also keeps for the next file.
        options = {"pause": "yes", "audio-files": instrumental, "sid": "auto", "vid": "auto",
                   "sub-visibility": "yes"}
        options["af"] = normalization_filter
        options["lavfi-complex"] = self._audio_canvas(media)
        if subtitles:
            options["sub-files"] = self.local_asset(subtitles)
        self.start()
        self._idle_image = False
        self.command("loadfile", media, "replace", -1, options)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            # The replaced file's track list stays visible until the new file finishes initializing.
            loaded = not self.property("playback-abort", True) and self.property("time-pos") is not None
            tracks = self.property("track-list", []) if loaded else []
            audio = [track for track in tracks if track.get("type") == "audio"]
            external = next((track for track in audio if track.get("external") and
                             Path(track.get("external-filename", "")).resolve() == Path(instrumental)), None)
            original = next((track for track in audio if not track.get("external")), None)
            if external and original:
                self.track_ids = {"original": original["id"], "instrumental": external["id"]}
                self.accompaniment_mode = accompaniment_mode
                if pure_instrumental is not None:
                    self.set_pure_instrumental(pure_instrumental)
                self.set_vocal_mode(vocal_mode)
                # Native controls and older checkpoints may exceed our slider range.
                self.set_volume(max(0, min(130, volume)))
                self.set_pitch(self._pitch_semitones if pitch_semitones is None else pitch_semitones)
                self.set_audio_sync(self._sync_offset_ms if sync_offset_ms is None else sync_offset_ms)
                if resume_at > 0:
                    self.command("seek", resume_at, "absolute+exact")
                self.command("set_property", "pause", paused)
                self._lyrics_visible = True
                self._normalization_gain_db = float(normalization_gain_db)
                self.error = None
                return
            time.sleep(0.05)
        self.command("stop")
        raise RuntimeError("Player did not load both original and instrumental audio tracks")

    def _audio_canvas(self, media: str) -> str:
        """Give audio-only tracks a subtitle canvas without creating a fake MV."""
        source = Path(media)
        identity = (media, source.stat().st_size, source.stat().st_mtime_ns)
        if identity not in self._media_display:
            try:
                output = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                         "stream=codec_type,width,height,sample_aspect_ratio:stream_disposition=attached_pic:stream_side_data=rotation:format=duration", "-of", "json", media],
                                        capture_output=True, text=True, check=True, timeout=30)
            except subprocess.SubprocessError as error:
                raise RuntimeError("Media could not be read") from error
            metadata = json.loads(output.stdout)
            video = any(stream.get("codec_type") == "video" and not stream.get("disposition", {}).get("attached_pic")
                        for stream in metadata.get("streams", []))
            duration = float(metadata.get("format", {}).get("duration", 0))
            if not math.isfinite(duration) or duration <= 0:
                raise ValueError("Media duration must be finite and positive")
            size = (1920, 1080)
            if video:
                stream = next(row for row in metadata["streams"] if row.get("codec_type") == "video" and not row.get("disposition", {}).get("attached_pic"))
                try:
                    ratio = float(Fraction(str(stream.get("sample_aspect_ratio", "1:1")).replace(":", "/")))
                    if ratio <= 0: ratio = 1
                except (ValueError, ZeroDivisionError):
                    ratio = 1
                size = (round(stream["width"] * ratio), stream["height"])
                rotation = next((row.get("rotation", 0) for row in stream.get("side_data_list", []) if "rotation" in row), 0)
                if abs(rotation) % 180 == 90:
                    size = (size[1], size[0])
            self._media_display[identity] = ("" if video else f"color=c=black:s=1920x1080:r=10:d={duration}[vo]", size)
        canvas, self._display_dimensions = self._media_display[identity]
        return canvas

    def subtitle_viewport_size(self) -> tuple[int, int]:
        """Match the rectangle libass uses for positioned subtitle events."""
        dimensions = self.property("osd-dimensions", {}) if self.process and self.process.poll() is None else {}
        if isinstance(dimensions, dict):
            width, height = dimensions.get("w"), dimensions.get("h")
            if type(width) is int and type(height) is int and 160 <= width <= 16000 and 90 <= height <= 16000:
                # The Mac bridge clears margins for our ASS tracks. Stock Windows
                # mpv maps positioned text to the video rectangle. A different
                # LayoutRes aspect shifts BorderStyle 4 boxes inside pillarboxes.
                if WINDOWS:
                    margins = [dimensions.get(key, 0) for key in ("ml", "mr", "mt", "mb")]
                    if all(type(value) is int for value in margins):
                        left, right, top, bottom = margins
                        content = width - left - right, height - top - bottom
                        if min(content) > 0:
                            return content
                return width, height
        return 1920, 1080

    def video_size(self) -> tuple[int, int]:
        params = self.property("video-out-params") or self.property("video-params") or {}
        width, height = params.get("dw", params.get("w")), params.get("dh", params.get("h"))
        return (width, height) if type(width) is int and type(height) is int and width > 0 and height > 0 else self._display_dimensions

    def set_vocal_mode(self, mode: str) -> None:
        if mode not in self.track_ids:
            raise ValueError("Requested audio mode is not available")
        self.command("set_property", "aid", self.track_ids[mode])
        self.vocal_mode = mode
        if mode != "original":
            self.accompaniment_mode = mode

    def set_instrumental(self, path: str | Path) -> None:
        """Replace the external accompaniment without reloading or seeking video."""
        self._set_external_audio("instrumental", path)

    def set_pure_instrumental(self, path: str | Path | None) -> None:
        """Load or retire the optional pure accompaniment without resetting controls."""
        if path is not None:
            self._set_external_audio("pure_instrumental", path)
            return
        if self.accompaniment_mode == "pure_instrumental":
            self.accompaniment_mode = "instrumental"
        old = self.track_ids.get("pure_instrumental")
        if old is None:
            return
        if self.vocal_mode == "pure_instrumental":
            self.set_vocal_mode("instrumental")
        self.command("audio-remove", old)
        del self.track_ids["pure_instrumental"]

    def _set_external_audio(self, mode: str, path: str | Path) -> None:
        path = self.local_asset(path)
        old = self.track_ids.get(mode)
        previous = {row["id"] for row in self.property("track-list", []) if row.get("type") == "audio"}
        self.command("audio-add", path, "auto")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            track = next((row for row in self.property("track-list", []) if row.get("type") == "audio"
                          and row.get("external") and row.get("id") not in previous
                          and Path(row.get("external-filename", "")).resolve() == Path(path)), None)
            if track:
                new = track["id"]
                selected = new if self.vocal_mode == mode else self.track_ids.get(self.vocal_mode, self.track_ids["instrumental"])
                self.command("set_property", "aid", selected)
                self.track_ids[mode] = new
                if old is not None:
                    self.command("audio-remove", old)
                return
            time.sleep(0.05)
        raise RuntimeError("New accompaniment track could not be loaded")

    def set_video(self, enabled: bool) -> None:
        """Stop or resume video decoding (learn mode covers the video); an audio-only song keeps its light canvas."""
        if not self.process or self.process.poll() is not None or self.property("lavfi-complex"):
            return
        if not enabled:
            current = self.property("vid")
            if current not in (False, None, "no"):
                self._hidden_video = current
                self.command("set_property", "vid", "no")
        elif getattr(self, "_hidden_video", None) is not None:
            self.command("set_property", "vid", self._hidden_video)
            self._hidden_video = None

    def play_take(self, path: str | Path, gain_db: float = 0.0, scale: float = 1.0) -> None:
        """Play a learning track instead of the chosen vocal mode. A take's accompaniment already carries the song's
        normalization gain and the singer stays as captured, so it plays at 0 dB; the separated vocals pass the gain."""
        self.end_take()
        self._set_external_audio("take", path)
        self.command("set_property", "aid", self.track_ids["take"])
        self.command("set_property", "af", audio_filter(gain_db, scale))

    def end_take(self) -> None:
        old = self.track_ids.pop("take", None)
        if old is None:
            return
        self.command("set_property", "aid", self.track_ids.get(self.vocal_mode, self.track_ids["instrumental"]))
        self.command("audio-remove", old)
        self.command("set_property", "af", audio_filter(self._normalization_gain_db))

    def pause(self, paused: bool) -> None:
        self._last_position = None
        self._reopened_at = None
        self.command("set_property", "pause", paused)

    def seek(self, position_s: float) -> None:
        if not 0 <= position_s < float("inf"):
            raise ValueError("Seek position must be finite and nonnegative")
        duration = self.property("duration")
        if duration is not None and position_s > duration:
            raise ValueError("Seek position exceeds the song duration")
        self._last_position = None
        self._reopened_at = None
        self.command("seek", position_s, "absolute+exact")

    def set_volume(self, volume: float) -> None:
        if not 0 <= volume <= 130:
            raise ValueError("Volume must be between 0 and 130")
        self.command("set_property", "volume", volume)

    @staticmethod
    def _osd_text(text: str) -> str:
        if not isinstance(text, str) or len(text) > 512:
            raise ValueError("On-screen text must be a string of at most 512 characters")
        # Exclude native OSD control codes. Plain text remains escaped by mpv.
        return "".join(character for character in text if ord(character) >= 32 or character == "\n")

    def set_interface_language(self, language: str) -> None:
        if language not in {"zh", "en"}:
            raise ValueError("Choose a supported interface language")
        changed = language != self._language
        self._language = language
        if self.process and self.process.poll() is None:
            self.command("script-message-to", "karahime_hud", "language", language)
            if changed and self._idle_image:
                self._show_idle_image()

    def show_osd(self, text: str, duration_ms: int = 2200) -> None:
        """Show brief controller feedback without starting or changing playback."""
        text = self._osd_text(text)
        self._integer_setting(duration_ms, 0, 15000, "On-screen duration")
        if self.process and self.process.poll() is None:
            self.command("show-text", text, duration_ms, 1)

    def show_now_next(self, current_title: str, next_title: str | None = None, duration_ms: int = 30000) -> None:
        """Scroll one viewport per interval; keep the tail until it exits."""
        current = " ".join(self._osd_text(current_title).split())
        following = " ".join(self._osd_text("" if next_title is None else next_title).split())
        self._integer_setting(duration_ms, 0, 60000, "Marquee viewport interval")
        if self.process and self.process.poll() is None:
            self.command("script-message-to", "karahime_hud", "now-next", current, following, str(duration_ms))

    def show_idle_prompt(self, enabled: bool) -> None:
        """Show the invitation over a Pipeline-owned cached idle video or the idle stage image."""
        if type(enabled) is not bool:
            raise ValueError("Idle invitation must be a boolean")
        if self.process and self.process.poll() is None:
            self.command("script-message-to", "karahime_hud", "idle-prompt", "1" if enabled else "0")

    def show_no_lyrics(self, enabled: bool) -> None:
        """Let the HUD follow missing or hidden subtitles in the opening 30 seconds."""
        if type(enabled) is not bool:
            raise ValueError("Missing lyrics notice must be a boolean")
        if self.process and self.process.poll() is None:
            self.command("script-message-to", "karahime_hud", "no-lyrics", "1" if enabled else "0")

    @staticmethod
    def _integer_setting(value: int, minimum: int, maximum: int, label: str) -> None:
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"{label} must be an integer between {minimum} and {maximum}")

    def set_pitch(self, semitones: int) -> None:
        """Use mpv's native Rubber Band pitch control at unchanged playback speed."""
        self._integer_setting(semitones, -6, 6, "Pitch")
        scale = 2 ** (semitones / 12)
        if self.process and self.process.poll() is None:
            self.command("set_property", "pitch", scale)
            actual = self.command("get_property", "pitch")
            # mpv serializes this property to six decimal places over IPC.
            if not isinstance(actual, (int, float)) or not math.isclose(actual, scale, abs_tol=1e-6):
                raise RuntimeError("Pitch setting could not be confirmed")
        self._pitch_semitones = semitones

    def set_audio_sync(self, offset_ms: int) -> None:
        """Offset audio against video/lyrics; this does not remove hardware latency."""
        self._integer_setting(offset_ms, -500, 500, "Audio synchronization")
        delay = offset_ms / 1000
        if self.process and self.process.poll() is None:
            self.command("set_property", "audio-delay", delay)
            actual = self.command("get_property", "audio-delay")
            if not isinstance(actual, (int, float)) or not math.isclose(actual, delay, abs_tol=1e-8):
                raise RuntimeError("Audio synchronization setting could not be confirmed")
        self._sync_offset_ms = offset_ms

    def _confirm_output_device(self, uid: str) -> None:
        target = "auto" if uid == "auto" else audio_device(uid)
        devices = self.command("get_property", "audio-device-list")
        if not isinstance(devices, list) or not any(isinstance(device, dict) and device.get("name") == target for device in devices):
            raise RuntimeError("Selected audio output is unavailable")
        self.command("set_property", "audio-device", target)
        if self.command("get_property", "audio-device") != target:
            raise RuntimeError("Selected audio output could not be confirmed")

    def set_lyrics_visible(self, visible: bool) -> None:
        """Hide lyrics without changing the selected subtitle track or audio clock."""
        if type(visible) is not bool:
            raise ValueError("Lyrics visibility must be a boolean")
        if self.process and self.process.poll() is None:
            self.command("set_property", "sub-visibility", visible)
            if self.command("get_property", "sub-visibility") is not visible:
                raise RuntimeError("Lyrics visibility setting could not be confirmed")
        self._lyrics_visible = visible

    def set_subtitles(self, path: str | Path | None) -> None:
        """Replace external lyrics without reloading media or seeking audio."""
        selected = self.local_asset(path) if path is not None else None
        tracks = self.property("track-list", [])
        self.command("set_property", "sid", "no")
        for track in tracks:
            if track.get("type") == "sub" and track.get("external"):
                self.command("sub-remove", track["id"])
        if selected:
            self.command("sub-add", selected, "select")
        self.command("set_property", "sub-visibility", self._lyrics_visible)

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.command("stop")
            self._show_idle_image()
        self.track_ids = {}

    def _show_idle_image(self) -> None:
        """Show the KaraHime stage while nothing plays; the next song load replaces it."""
        image = IDLE_IMAGES[self._language]
        if self.headless or not image.is_file():
            return
        with suppress(RuntimeError, OSError):
            self.command("loadfile", str(image), "replace", -1,
                         {"image-display-duration": "inf", "aid": "no", "sid": "no"})
            # Wait for start-file to reach the HUD before a later prompt message.
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and self.property("path") != str(image):
                time.sleep(0.02)
            self._idle_image = True

    def showing_idle_image(self) -> bool:
        return self._idle_image and bool(self.process and self.process.poll() is None)

    def _check_audio_progress(self, position):
        """A disconnected output can leave mpv responsive with both clocks frozen."""
        # Reopening can drain a fraction of a second of queued audio even
        # when the device is still stalled. Do not loop on that small jump.
        if self._reopened_at is not None and position is not None:
            if abs(position - self._reopened_at) < 1:
                return
            self._reopened_at = None
        if position is None or position != self._last_position:
            self._last_position = position
            self._stalled_audio = None
            return
        # Only probe audio on repeated video timestamps. A still frame can
        # legitimately last several seconds while the soundtrack advances.
        audio = self.property("audio-pts")
        if audio is None or self.property("seeking", True) or self.property("paused-for-cache", True):
            self._stalled_audio = None
            return
        now = time.monotonic()
        if self._stalled_audio is None or self._stalled_audio[0] != audio:
            self._stalled_audio = (audio, now)
            return
        since = self._stalled_audio[1]
        if now - since >= 2:
            # Try once until playback advances. Keep the selected device and tracks.
            self._reopened_at = position
            self._stalled_audio = None
            logging.getLogger(__name__).warning("Playback clocks stalled, reopening audio output")
            try:
                self.command("ao-reload")
            except (RuntimeError, OSError):
                logging.getLogger(__name__).warning("Could not reopen audio output")

    def state(self) -> dict:
        if not self.process or self.process.poll() is not None:
            return {"status": "failed" if self.error or self.process else "idle", "vocal_mode": self.vocal_mode,
                    "accompaniment_mode": self.accompaniment_mode,
                    "available_vocal_modes": [],
                    "lyrics_visible": self._lyrics_visible,
                    "pitch_semitones": self._pitch_semitones, "sync_offset_ms": self._sync_offset_ms,
                    "normalization_gain_db": self._normalization_gain_db,
                    "fullscreen": self._fullscreen, "window_maximized": self._window_maximized,
                    "error": self.error}
        self._remember_window(read_scale=False)
        idle = self._idle_image or self.property("idle-active", True)
        paused = self.property("pause", False)
        pitch, delay = self.property("pitch"), self.property("audio-delay")
        semitones = round(12 * math.log2(pitch)) if isinstance(pitch, (int, float)) and pitch > 0 and math.isfinite(pitch) else None
        offset_ms = round(delay * 1000) if isinstance(delay, (int, float)) and math.isfinite(delay) else None
        position = self.property("time-pos")
        eof = self.property("eof-reached", False)
        self._check_audio_progress(None if idle or paused or eof or self._route_blocked else position)
        return {"status": "idle" if idle else ("paused" if paused else "playing"),
                "lyrics_visible": self.property("sub-visibility", self._lyrics_visible),
                "available_vocal_modes": [mode for mode in VOCAL_MODES if mode in self.track_ids],
                "vocal_mode": self.vocal_mode, "position_s": position,
                "accompaniment_mode": self.accompaniment_mode,
                "duration_s": self.property("duration"), "eof": eof,
                "volume": max(0, min(130, self.property("volume", 100))),
                "pitch_semitones": semitones, "sync_offset_ms": offset_ms,
                "normalization_gain_db": self._normalization_gain_db,
                "fullscreen": self._fullscreen, "window_maximized": self._window_maximized,
                "headless": self.headless, "error": self.error}

    def _remember_window(self, *, read_scale: bool = True) -> None:
        """Retain native window changes only for rebuilding this player's process."""
        if not self.process or self.process.poll() is not None:
            return
        try:
            fullscreen = self.property("fullscreen")
            maximized = self.property("window-maximized")
            if type(fullscreen) is bool:
                self._fullscreen = fullscreen
            if type(maximized) is bool:
                self._window_maximized = maximized
            # current-window-scale waits for a video frame (~40 ms), too slow for the 0.5 s state poll.
            scale = self.property("current-window-scale") if read_scale else None
            if read_scale and not isinstance(scale, (int, float)):
                scale = self.property("window-scale")
            if type(scale) in (int, float) and math.isfinite(scale) and scale > 0:
                self._window_scale = scale
            # The OSD dimensions are the viewport, not the letterboxed video.
            # Never replace the last normal size with the full-screen/maximized
            # viewport; ordinary loads leave the surviving native window alone.
            if not self._fullscreen and not self._window_maximized:
                dimensions = self.property("osd-dimensions") or {}
                width, height = dimensions.get("w"), dimensions.get("h")
                if self.presentation.mode == "split":
                    content = self.presentation.normal_content_size()
                    width, height = content if content else (None, None)
                if type(width) is int and type(height) is int and width >= 160 and height >= 90:
                    self._window_geometry = (width, height)
        except (RuntimeError, OSError):
            pass

    def configure_controller(self, base_url: str) -> None:
        self.presentation.configure_controller(base_url)

    def set_presentation(self, mode: str) -> None:
        self._remember_window()
        self.presentation.set_mode(mode)
        if sys.platform == "darwin" and not self.headless and self.process and self.process.poll() is None:
            # Keep future song loads consistent with the bridge's current policy.
            self.command("set_property", "macos-app-activation-policy", "accessory" if mode == "split" else "regular")

    def close(self, *, keep_log: bool = False) -> None:
        if self.process and self.process.poll() is None:
            self._remember_window()
            try:
                self.command("quit")
                self.process.wait(timeout=5)
            except (RuntimeError, subprocess.TimeoutExpired, OSError):
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
        self.process = None
        if self._lifeline:
            self._lifeline.close()
            self._lifeline = None
        if self.socket_path is not None:
            self.socket_path.unlink(missing_ok=True)
        if self._socket_directory is not None:
            with suppress(OSError):
                self._socket_directory.rmdir()
            self.socket_path = self._socket_directory = None
        if self._log:
            self._log.close()
            self._log = None
        # These names are unique to this process, so nothing reads them again.
        for path in ((() if keep_log else (self.log_path,))
                     + (self.presentation.command_path, self.presentation.status_path)):
            path.unlink(missing_ok=True)
