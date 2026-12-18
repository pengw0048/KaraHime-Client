"""Own the native monitor process; inventory and construction never record audio."""

from __future__ import annotations

import asyncio
import base64
from contextlib import suppress
import json
import logging
import math
import os
from pathlib import Path
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
MONITOR_INPUT_TRANSPORTS = ("Built-in", "USB", "Bluetooth", "WASAPI")
MONITOR_OUTPUT_TRANSPORTS = ("Built-in", "USB", "HDMI", "DisplayPort", "Bluetooth", "WASAPI")
ACK_TIMEOUT_S = 3
STATUS_MISSES = 3
INVENTORY_MISSES = 3
DEFAULT_SETTINGS = {"gain": 1.0, "monitor_gain": 1.0, "reverb": 0.0, "delay_ms": 0.0,
                    "muted": True, "enabled": False, "input_uid": None}
EFFECT_LIMITS = {"gain": 1, "monitor_gain": 1, "reverb": 100, "delay_ms": 250}


def _supported_input(device):
    return bool(device and device.get("transport") in MONITOR_INPUT_TRANSPORTS
                and device.get("input", {}).get("channels", 0) > 0)


def _supported_output(device):
    return bool(device and device.get("transport") in MONITOR_OUTPUT_TRANSPORTS
                and device.get("output", {}).get("channels", 0) > 0)


def _validate_control(action, input_device_id, output_device_id, gain, reverb, delay_ms, monitor_gain=None):
    if action == "monitor_volume":
        action = "monitor_gain"
    if action not in ("output", "enable", "disable", "mute", "unmute", "gain", "monitor_gain", "reverb", "delay"):
        raise ValueError("Unknown microphone action")
    if action != "enable" and input_device_id is not None:
        raise ValueError("Only enable accepts an input device")
    if action not in ("enable", "output") and output_device_id is not None:
        raise ValueError("Only enable and output accept an output device")
    if action == "enable" and (type(input_device_id) is not int or input_device_id <= 0):
        raise ValueError("An explicit input device ID is required")
    if output_device_id is not None and (type(output_device_id) is not int or output_device_id <= 0):
        raise ValueError("Output device ID must be positive")
    effects = {"gain": (gain, 1), "monitor_gain": (monitor_gain, 1), "reverb": (reverb, 100), "delay": (delay_ms, 250)}
    for effect, (value, maximum) in effects.items():
        if effect != action and value is not None:
            raise ValueError(f"Only {effect} accepts its effect value")
        if effect == action and (isinstance(value, bool) or not isinstance(value, (int, float))
                                or not math.isfinite(value) or not 0 <= value <= maximum):
            raise ValueError(f"{effect} must be finite and between zero and {maximum}")
    return effects


def _write_private_json(path: Path, value, prefix: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=prefix, delete=False) as output:
        temporary = Path(output.name)
        if os.name != "nt":
            os.fchmod(output.fileno(), 0o600)
        json.dump(value, output)
        output.write("\n")
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _valid_settings(raw) -> dict:
    """Saved channel settings with each invalid field reset to its default."""
    settings = dict(DEFAULT_SETTINGS)
    if not isinstance(raw, dict):
        return settings
    for key in ("monitor_gain", "reverb", "delay_ms"):
        maximum = EFFECT_LIMITS[key]
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and 0 <= value <= maximum:
            settings[key] = float(value)
    for key in ("muted", "enabled"):
        if type(raw.get(key)) is bool:
            settings[key] = raw[key]
    if settings["monitor_gain"] == 0:
        # Older versions stored silence as a zero gain, independently of the mute switch.
        settings.update(muted=True, monitor_gain=DEFAULT_SETTINGS["monitor_gain"])
    if isinstance(raw.get("input_uid"), str) and raw["input_uid"]:
        settings["input_uid"] = raw["input_uid"]
    return settings


def default_helper() -> Path:
    """The helper shipped in the running app, like the player bridge, so an update replaces it; the copy
    setup made in data/tools is kept only for development checkouts."""
    if os.name == "nt":
        return ROOT / "runtime/bin/microphone.exe"
    bundle = os.environ.get("KARAHIME_APP_BUNDLE")
    bundled = Path(bundle) / "Contents/Resources/karoki-mic-helper" if bundle else ROOT / "KaraHime.app/Contents/Resources/karoki-mic-helper"
    return bundled if os.access(bundled, os.X_OK) else ROOT / "data/tools/karoki-mic-helper"


class MicrophoneManager:
    def __init__(self, helper_path: str | Path | None = None, *, output_router=None, route_path: str | Path | None = None,
                 recording_root: str | Path | None = None, _shared_route=None):
        self.helper_path = Path(helper_path or default_helper())
        self.output_router = output_router
        self.route_path = Path(route_path or ROOT / "data/controller/audio-route.json")
        self.recording_root = Path(recording_root or ROOT / "data/recordings").resolve()
        self._shared_route = _shared_route
        self._capture = None
        self.last_capture = None
        self._output_uid = None
        self._output_name = None
        self._route_loaded = False
        self._route_inventory_signature = None
        self._route_status = "NOT_CONFIGURED"
        self._route_error = None
        self._process = None
        self._reader = self._stderr = self._watcher = None
        self._pitch_fd = None
        self.pitch_sink = None  # called with (host seconds, samples) while pitch streaming is on
        self._started = None
        self._acks = asyncio.Queue()
        self._control_lock = asyncio.Lock()
        self._command_lock = asyncio.Lock()
        self._inventory_lock = asyncio.Lock()
        self._route_lock = asyncio.Lock()
        self._inventory_time = 0.0
        self._inventory = {}
        self._inventory_failures = 0
        self._inventory_failed = 0.0
        self._native_error = ""
        # The owner's last choices; settings_changed persists them.
        self._settings = dict(DEFAULT_SETTINGS)
        self.settings_changed = None
        self._unmute_on_start = False
        self._status = {"status": "disabled", "running": False, "muted": True, "gain": 1.0,
                        "monitor_gain": 1.0, "reverb": 0.0, "delay_ms": 0.0, "recording": False,
                        "input_device_id": None, "output_device_id": None, "pitch_streaming": False,
                        "route_status": "NOT_TESTED", "last_error": None,
                        "acoustic_end_to_end_latency": "NOT_MEASURED"}

    async def _read_inventory(self, *, fresh=False):
        if self._shared_route is not None:
            await self._shared_route._read_inventory(fresh=fresh)
            self._inventory = self._shared_route._inventory
            self._inventory_time = self._shared_route._inventory_time
            return
        async with self._inventory_lock:
            if not fresh and self._inventory and time.monotonic() - max(self._inventory_time, self._inventory_failed) < 2:
                return
            process = None
            try:
                process = await asyncio.create_subprocess_exec(
                    str(self.helper_path), "--list", "--json", stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                stdout, _ = await asyncio.wait_for(process.communicate(), 8)
                if process.returncode:
                    raise RuntimeError("Native inventory failed")
                inventory = json.loads(stdout)
                if inventory.get("mode") != "list_only" or inventory.get("audio_started") is not False:
                    raise RuntimeError("Unexpected native inventory report")
                inventory["monitor_output_present"] = any(_supported_output(device) for device in inventory.get("devices", []))
                inventory["monitor_input_present"] = any(_supported_input(device) for device in inventory.get("devices", []))
                self._inventory = inventory
                self._inventory_failures = 0
            except asyncio.CancelledError:
                if process and process.returncode is None:
                    process.kill()
                    await process.communicate()
                raise
            except (OSError, ValueError, RuntimeError, asyncio.TimeoutError):
                if process and process.returncode is None:
                    process.kill()
                    await process.wait()
                self._inventory_failures += 1
                # One failed listing does not prove that every device left. Keep the last good inventory and
                # its time, so routes and lines stay as they are until failures persist.
                if (self._inventory.get("devices") and not self._inventory.get("inventory_error")
                        and self._inventory_failures < INVENTORY_MISSES):
                    self._inventory_failed = time.monotonic()
                    return
                self._inventory = {"devices": [], "microphone_authorization": "unknown",
                                   "usb_microphone_present": False, "hdmi_or_displayport_output_present": False,
                                   "monitor_output_present": False,
                                   "monitor_input_present": False,
                                   "inventory_error": "麦克风功能暂时不可用，请在主机重新启动应用。"}
            self._inventory_time = time.monotonic()

    async def state(self, *, refresh=True):
        if refresh:
            await self._read_inventory()
            await self.restore_output_route(refresh_inventory=False)
        if self._process is not None and not any(_supported_input(device) and device.get("id") == self._status["input_device_id"]
                                                for device in self._inventory.get("devices", [])):
            await self._stop(status="blocked", reason="input_unavailable",
                             error="所选输入设备已断开，监听已关闭；重新选择后启用。")
        public = {**self._status, **{key: self._inventory.get(key) for key in (
            "devices", "microphone_authorization", "usb_microphone_present", "hdmi_or_displayport_output_present", "monitor_output_present", "monitor_input_present")}}
        public.update(playback_route_status=self._route_status, output_device_name=self._output_name,
                      playback_route_error=self._route_error,
                      output_mode="device" if self._output_uid not in (None, "auto") else "auto")
        public["enabled"] = public["running"] or public["status"] == "starting"
        if not public["running"] and public["status"] != "starting":
            if self._inventory.get("inventory_error"):
                public.update(status="blocked", route_status="BLOCKED", last_error=self._inventory["inventory_error"])
            elif not public["monitor_input_present"] or not public["monitor_output_present"]:
                public.update(status="blocked", route_status="BLOCKED", last_error="请选择可用的麦克风和输出设备后启用监听。")
        return public

    def selected_output_uid(self):
        """Private bridge value; never add this to room state or logs."""
        return None if self._output_uid == "auto" else self._output_uid

    def _default_output_id(self):
        device_id = self._inventory.get("default_output_device_id")
        return device_id if type(device_id) is int and device_id > 0 else None

    def apply_settings(self, settings: dict):
        self._settings = _valid_settings(settings)
        self._status.update({key: self._settings[key] for key in EFFECT_LIMITS})

    def _remember(self, **changes):
        self._settings.update(changes)
        if self.settings_changed is not None:
            try:
                self.settings_changed()
            except OSError:
                logging.getLogger(__name__).exception("Microphone settings could not be saved")

    async def _resolve_device(self, device_id, flag="--resolve-output"):
        process = await asyncio.create_subprocess_exec(
            str(self.helper_path), flag, str(device_id),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(), 8)
        except asyncio.CancelledError:
            if process.returncode is None:
                process.kill()
                await process.communicate()
            raise
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            raise RuntimeError("Private device resolution timed out") from None
        report = json.loads(stdout) if not process.returncode else {}
        if not isinstance(report, dict) or report.get("device_id") != device_id or not isinstance(report.get("uid"), str) or not report["uid"]:
            raise RuntimeError("Private device resolution failed")
        return report["uid"]

    async def _route_player(self, uid):
        if self.output_router is None:
            raise RuntimeError("Player output routing is unavailable")
        if await self.output_router(uid) is False:
            raise RuntimeError("Player output routing was not confirmed")

    def _save_route(self, uid, name):
        _write_private_json(self.route_path, {"uid": uid, "name": name}, ".audio-route-")

    async def restore_output_route(self, *, refresh_inventory=True):
        if self._shared_route is not None:
            owner = self._shared_route
            self._output_uid, self._output_name = owner._output_uid, owner._output_name
            self._route_status, self._route_error = owner._route_status, owner._route_error
            self._status["output_device_id"] = owner._status["output_device_id"]
            return
        async with self._route_lock:
            await self._restore_output_route(refresh_inventory=refresh_inventory)

    async def _restore_output_route(self, *, refresh_inventory=True):
        if refresh_inventory:
            # Background route checks share the two-second status inventory.
            await self._read_inventory()
        if self.output_router is None:
            self._route_status = "DEFAULT"
            self._status["output_device_id"] = self._default_output_id()
            return
        if not self._route_loaded:
            self._route_loaded = True
            try:
                route = json.loads(self.route_path.read_text())
                if not isinstance(route.get("uid"), str) or not route["uid"]:
                    raise ValueError("Invalid private route")
                self._output_uid = route["uid"]
                self._output_name = route.get("name") if isinstance(route.get("name"), str) else None
            except FileNotFoundError:
                self._route_status = "DEFAULT"
                self._status["output_device_id"] = self._default_output_id()
                return
            except (OSError, ValueError):
                self._route_status = "BLOCKED"
                self._route_error = "已保存的输出设置无法读取，请重新选择输出设备。"
                with suppress(Exception):
                    await self._route_player(None)
                return
        if self._output_uid is None:
            if self._route_status == "DEFAULT":
                self._status["output_device_id"] = self._default_output_id()
            return
        devices = [device for device in self._inventory.get("devices", []) if _supported_output(device)]
        # Re-resolve after every fresh inventory, even if a hot-plug reused both
        # the numeric ID and display name. Only the private UID is identity.
        signature = self._inventory_time
        if signature == self._route_inventory_signature:
            return
        self._route_inventory_signature = signature
        if self._output_uid == "auto":
            try:
                if self._route_status != "DEFAULT":
                    await self._route_player("auto")
                self._route_status, self._route_error = "DEFAULT", None
                self._status["output_device_id"] = self._default_output_id()
            except Exception:
                self._route_status = "BLOCKED"
                self._route_error = "系统默认输出暂时无法使用，请检查声音设置。"
            return
        matched = None
        for device in devices:
            try:
                if await self._resolve_device(device["id"]) == self._output_uid:
                    matched = device
                    break
            except (OSError, ValueError, RuntimeError):
                continue
        if matched is None:
            try:
                if self._route_status != "FALLBACK":
                    await self._route_player("auto")
                self._route_status = "FALLBACK"
                self._route_error = "所选输出设备未连接，已使用系统默认输出。"
                self._status["output_device_id"] = self._default_output_id()
            except Exception:
                self._route_status = "BLOCKED"
                self._route_error = "系统默认输出暂时无法使用，请检查声音设置。"
            return
        try:
            if self._route_status != "CONNECTED" or self._status["output_device_id"] != matched["id"]:
                await self._route_player(self._output_uid)
            self._route_status, self._route_error = "CONNECTED", None
            self._status["output_device_id"] = matched["id"]
            self._output_name = matched["name"]
        except Exception:
            self._route_status = "BLOCKED"
            self._route_error = "所选输出设备暂时无法使用，请检查连接后重新选择。"
            with suppress(Exception):
                await self._route_player(None)

    async def _select_output(self, selected_output):
        if self._shared_route is not None:
            owner = self._shared_route
            if owner._route_status not in ("CONNECTED", "DEFAULT", "FALLBACK") or owner._status["output_device_id"] != selected_output["id"]:
                raise RuntimeError("Shared player output route was not confirmed")
            await self.restore_output_route(refresh_inventory=False)
            return
        async with self._route_lock:
            try:
                uid = await self._resolve_device(selected_output["id"])
                await self._route_player(uid)
                self._save_route(uid, selected_output["name"])
                self._output_uid, self._output_name = uid, selected_output["name"]
                self._route_loaded = True
                self._route_inventory_signature = self._inventory_time
                self._route_status, self._route_error = "CONNECTED", None
            except Exception:
                self._output_uid, self._output_name = None, None
                self._route_loaded = True
                self._route_status = "BLOCKED"
                self._route_error = "所选输出设备暂时无法使用，请检查连接后重新选择。"
                self._status["output_device_id"] = None
                with suppress(Exception):
                    await self._route_player(None)
                raise

    async def _select_default_output(self):
        async with self._route_lock:
            await self._route_player("auto")
            self._save_route("auto", "System default")
            self._output_uid, self._output_name = "auto", "System default"
            self._route_loaded = True
            self._route_inventory_signature = self._inventory_time
            self._route_status, self._route_error = "DEFAULT", None
            self._status["output_device_id"] = self._default_output_id()

    async def control(self, action, *, input_device_id=None, output_device_id=None, gain=None, reverb=None, delay_ms=None, monitor_gain=None):
        effects = _validate_control(action, input_device_id, output_device_id, gain, reverb, delay_ms, monitor_gain)
        async with self._control_lock:
            if action == "output":
                await self._read_inventory(fresh=True)
                await self._stop(status="disabled", reason="output_changed")
                if output_device_id is None:
                    await self._select_default_output()
                else:
                    device = next((device for device in self._inventory.get("devices", [])
                                   if device["id"] == output_device_id and _supported_output(device)), None)
                    if device is None:
                        raise ValueError("Selected output device is unavailable")
                    await self._select_output(device)
                    self._status["output_device_id"] = output_device_id
            elif action == "disable":
                await self._stop(status="disabled", reason="disabled")
                self._unmute_on_start = False
                self._remember(enabled=False)
            elif action == "enable":
                await self._read_inventory(fresh=True)
                use_saved_output = output_device_id is None
                if use_saved_output:
                    await self.restore_output_route(refresh_inventory=False)
                    output_device_id = self._status["output_device_id"]
                devices = {item["id"]: item for item in self._inventory.get("devices", [])}
                selected_input, selected_output = devices.get(input_device_id), devices.get(output_device_id)
                supported = _supported_input(selected_input) and _supported_output(selected_output)
                if not supported:
                    if self._process:
                        await self._stop(status="blocked")
                    self._status.update(status="blocked", muted=True, route_status="BLOCKED",
                                        last_error="请选择已连接的输入和输出设备，监听没有启动。")
                    return await self.state()
                await self._stop(status="disabled", reason="input_changed" if self._status["input_device_id"] != input_device_id else "re_enabled")
                try:
                    if not use_saved_output or self._shared_route is not None:
                        await self._select_output(selected_output)
                except Exception:
                    if self._process:
                        await self._stop(status="blocked")
                    self._status.update(status="blocked", muted=True, route_status="BLOCKED",
                                        last_error="伴奏未能切换到所选输出设备，麦克风监听没有启动。")
                    return await self.state()
                saved = self._settings
                self._status.update(status="starting", muted=True, recording=False,
                                    **{key: saved[key] for key in EFFECT_LIMITS}, input_device_id=input_device_id,
                                    output_device_id=output_device_id, route_status="NOT_TESTED", last_error=None)
                self._native_error = ""
                try:
                    read_fd, write_fd = (None, None) if os.name == "nt" else os.pipe()
                    try:
                        process = await asyncio.create_subprocess_exec(
                            str(self.helper_path), "--monitor", "--input", str(input_device_id), "--output", str(output_device_id),
                            "--recording-root", str(self.recording_root), *(("--pitch-fd", str(write_fd)) if write_fd is not None else ()),
                            "--gain", str(saved["gain"]), "--monitor-gain", str(saved["monitor_gain"]),
                            "--reverb", str(saved["reverb"]), "--delay", str(saved["delay_ms"]), pass_fds=(write_fd,) if write_fd is not None else (),
                            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                    except BaseException:  # a failed or cancelled spawn
                        if read_fd is not None:
                            os.close(read_fd)
                        raise
                    finally:
                        if write_fd is not None:
                            os.close(write_fd)
                    if read_fd is not None:
                        self._watch_pitch(read_fd)
                    self._process = process
                    self._started = asyncio.get_running_loop().create_future()
                    self._acks = asyncio.Queue()
                    self._reader = asyncio.create_task(self._read_reports(process))
                    self._stderr = asyncio.create_task(self._drain_stderr(process))
                    self._watcher = asyncio.create_task(self._watch(process))
                except OSError:
                    self._status.update(status="blocked", route_status="BLOCKED", last_error="麦克风监听无法启动，请在主机重新启动应用。")
                else:
                    # Mute is independent of enable: monitoring returns to the owner's last mute choice once verified.
                    self._unmute_on_start = not saved["muted"]
                    try:
                        self._remember(enabled=True, input_uid=await self._resolve_device(input_device_id, "--resolve-input"))
                    except (OSError, ValueError, RuntimeError, AttributeError):
                        self._remember(enabled=True, input_uid=None)
            elif self._process and self._status["running"]:
                if action in ("mute", "unmute", "monitor_volume"):
                    self._unmute_on_start = False  # before the send, so a pending startup unmute cannot follow it
                try:
                    if action == "monitor_volume":
                        if monitor_gain > 0:
                            await self._send(f"monitor_gain {float(monitor_gain)}")
                        muted = monitor_gain == 0
                        if self._status["muted"] != muted:
                            await self._send("mute" if muted else "unmute")
                    else:
                        await self._send(action + " " + str(float(effects[action][0])) if action in effects else action)
                except (OSError, RuntimeError, asyncio.TimeoutError):
                    await self._stop(status="blocked", error="监听已关闭，请检查设备连接后重新启用。")
                else:
                    if action in ("mute", "unmute"):
                        self._remember(muted=action == "mute")
                    elif action == "monitor_volume":
                        self._remember(muted=self._status["muted"], monitor_gain=round(self._status["monitor_gain"], 4))
                    else:
                        field = "delay_ms" if action == "delay" else action
                        self._remember(**{field: round(self._status[field], 4)})
            else:
                self._status["last_error"] = "请先选择麦克风和输出设备，启用监听后再调节。"
        return await self.state()

    async def _drain_stderr(self, process):
        # Native errors stay private; the controller receives concise room text.
        while chunk := await process.stderr.read(4096):
            self._native_error = (self._native_error + chunk.decode(errors="replace"))[-4000:]

    def _startup_error(self):
        if "aggregate" in self._native_error or "channel map" in self._native_error or "channel mapping" in self._native_error:
            return "所选麦克风与输出设备未连接成功，请重新选择设备。"
        if "shared I/O AudioUnit" in self._native_error:
            return "无法同时使用所选麦克风与输出设备，请重新选择设备。"
        if "did not retain both explicit devices" in self._native_error:
            return "所选麦克风或输出设备未连接成功，监听已关闭。"
        if "Microphone permission" in self._native_error:
            return "主机尚未允许使用麦克风，请完成授权后重新启用。"
        if "device selection failed" in self._native_error:
            return "麦克风与输出设备的连接失败，请重新启用。"
        return self._status.get("last_error") or "监听未能启动，请检查主机麦克风授权后重新启用。"

    async def _read_reports(self, process):
        try:
            while line := await process.stdout.readline():
                try:
                    report = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    continue
                if self._process is not process:
                    continue
                if report.get("event") == "pitch":
                    if self.pitch_sink is not None:
                        import numpy as np
                        try:
                            samples = np.frombuffer(base64.b64decode(report["pcm"]), dtype="<f4")
                            self.pitch_sink(float(report["start"]), samples)
                        except Exception:
                            logging.getLogger(__name__).exception("Microphone pitch could not be scored")
                            self.pitch_sink = None
                    continue
                if isinstance(report.get("capture"), dict):
                    self._capture = report["capture"]
                    self._status["recording"] = bool(self._capture.get("recording"))
                    if not self._status["recording"] and self._capture.get("path"):
                        self.last_capture = dict(self._capture)
                event = report.get("event")
                if event == "started":
                    if (report.get("input_device_id") != self._status["input_device_id"]
                            or report.get("output_device_id") != self._status["output_device_id"]
                            or report.get("muted") is not True or report.get("running") is not True):
                        self._status.update(status="blocked", running=False, muted=True, route_status="BLOCKED",
                                            last_error="麦克风实际路由与所选设备不一致，监听已关闭。")
                        process.stdin.close()
                        continue
                    self._status.update(status="muted", running=True, muted=True,
                                        gain=float(report.get("gain", self._status["gain"])),
                                        monitor_gain=float(report.get("monitor_gain", 1)),
                                        reverb=float(report.get("reverb", 0)), delay_ms=float(report.get("delay_ms", 0)),
                                        route_status="VERIFIED", last_error=None)
                    for key in ("input_presentation_latency_seconds", "output_presentation_latency_seconds"):
                        self._status[key] = report.get(key)
                    if not self._started.done():
                        self._started.set_result(True)
                elif event in ("route_changed", "error") or report.get("running") is False:
                    self._status.update(status="blocked", running=False, muted=True, route_status="BLOCKED",
                                        last_error="音频设备发生变化，监听已关闭；检查连接后重新启用。")
                    process.stdin.close()
                elif event == "state":
                    self._status.update(running=True, muted=bool(report["muted"]), gain=float(report.get("gain", self._status["gain"])),
                                        monitor_gain=float(report.get("monitor_gain", self._status["monitor_gain"])),
                                        reverb=float(report.get("reverb", self._status["reverb"])),
                                        delay_ms=float(report.get("delay_ms", self._status["delay_ms"])),
                                        status="muted" if report["muted"] else "monitoring")
                if report.get("command"):
                    self._acks.put_nowait(report)
        finally:
            if self._process is process:
                if self._status["recording"] and self._capture:
                    self.last_capture = {**self._capture, "recording": False, "finalized": False,
                                         "interrupted": True, "interruption_reason": "helper_closed"}
                    self._capture = self.last_capture
                self._status["recording"] = False
                self._status.update(running=False, muted=True)
                if self._status["status"] != "blocked":
                    self._status.update(status="blocked", route_status="BLOCKED", last_error="麦克风监听已停止，请检查主机授权和设备连接。")
                if self._started and not self._started.done():
                    self._started.set_result(False)
                self._acks.put_nowait({"event": "closed"})

    async def _send(self, command):
        async with self._command_lock:
            process = self._process
            if not process or process.returncode is not None:
                raise RuntimeError("Monitor is not running")
            process.stdin.write((command + "\n").encode())
            await process.stdin.drain()
            while True:
                report = await asyncio.wait_for(self._acks.get(), ACK_TIMEOUT_S)
                if report.get("event") in ("closed", "error"):
                    raise RuntimeError("Native monitor stopped")
                if report.get("command") == command.split()[0]:
                    return report

    async def _watch(self, process):
        try:
            started = await asyncio.wait_for(self._started, 60)
            if not started:
                raise RuntimeError("Monitor did not start")
            async with self._control_lock:
                if self._unmute_on_start and self._process is process:
                    self._unmute_on_start = False
                    await self._send("unmute")
            misses = 0
            while self._process is process:
                await asyncio.sleep(1)
                try:
                    await self._send("status")
                    misses = 0
                except asyncio.TimeoutError:
                    # A busy helper can miss one ack; stop only when it stays silent.
                    misses += 1
                    if misses >= STATUS_MISSES:
                        raise
        except (OSError, RuntimeError, asyncio.TimeoutError):
            async with self._control_lock:
                if self._process is process:
                    error = self._startup_error()
                    await self._stop(status="blocked", error=error, expected=process)

    def _watch_pitch(self, descriptor: int) -> None:
        from karoki.live_pitch import PacketReader

        os.set_blocking(descriptor, False)
        reader = PacketReader()

        def readable():
            try:
                data = os.read(descriptor, 65536)
            except BlockingIOError:
                return
            except OSError:
                data = b""
            if not data:
                self._close_pitch()
                return
            for start, samples in reader.feed(data):
                if self.pitch_sink is not None:
                    try:
                        self.pitch_sink(start, samples)
                    except Exception:
                        logging.getLogger(__name__).exception("Microphone pitch could not be scored")
                        self.pitch_sink = None  # scoring attaches a new sink; this one is not retried every packet

        self._close_pitch()
        self._pitch_fd = descriptor
        asyncio.get_running_loop().add_reader(descriptor, readable)

    def _close_pitch(self) -> None:
        if self._pitch_fd is None:
            return
        with suppress(RuntimeError, ValueError):
            asyncio.get_running_loop().remove_reader(self._pitch_fd)
        with suppress(OSError):
            os.close(self._pitch_fd)
        self._pitch_fd = None

    async def set_pitch_streaming(self, enabled: bool) -> bool:
        """Stream the dry input for scoring; never enables the microphone itself."""
        if not self._status["running"] or self._status.get("pitch_streaming", False) == enabled:
            return bool(self._status.get("pitch_streaming"))
        try:
            report = await self._send("pitch_start" if enabled else "pitch_stop")
        except (OSError, RuntimeError, asyncio.TimeoutError):
            return False
        self._status["pitch_streaming"] = bool(report.get("pitch_streaming"))
        return self._status["pitch_streaming"]

    async def start_recording(self, path: str | Path) -> dict:
        """Internal API: record an already-enabled channel, never enable it."""
        destination = Path(path)
        if not destination.is_absolute():
            raise ValueError("Recording destination must be an absolute internal path")
        destination = destination.resolve()
        if not destination.is_relative_to(self.recording_root) or destination.suffix.lower() not in (".wav", ".caf"):
            raise ValueError("Recording destination must be a PCM WAV or CAF in the local recording directory")
        async with self._control_lock:
            if not self._process or not self._status["running"]:
                raise RuntimeError("Explicitly enable this microphone before recording")
            if self._status["recording"]:
                raise RuntimeError("This microphone is already recording")
            if destination.exists():
                raise ValueError("Recording destination already exists")
            destination.parent.mkdir(parents=True, exist_ok=True)
            encoded = base64.b64encode(str(destination).encode("utf-8")).decode("ascii")
            report = await self._send("record_start " + encoded)
            capture = report.get("capture")
            if not isinstance(capture, dict) or not capture.get("recording"):
                raise RuntimeError("Native microphone recording did not start")
            return dict(capture)

    async def stop_recording(self) -> dict | None:
        async with self._control_lock:
            if self._process and self._status["running"] and self._status["recording"]:
                report = await self._send("record_stop")
                capture = report.get("capture")
                if not isinstance(capture, dict) or capture.get("recording"):
                    raise RuntimeError("Native microphone recording was not finalized")
                return dict(capture)
            return dict(self.last_capture) if self.last_capture else None

    def capture_state(self) -> dict | None:
        """Private capture metadata for local export; excludes no timestamps."""
        capture = self._capture if self._capture and self._capture.get("path") else self.last_capture
        return dict(capture) if capture else None

    async def _stop(self, *, status, error=None, expected=None, reason=None):
        process = self._process
        if expected is not None and process is not expected:
            return
        if process and process.returncode is None and self._status["recording"]:
            with suppress(OSError, RuntimeError, asyncio.TimeoutError):
                await self._send("record_stop " + (reason or status))
            if self._status["recording"] and self._capture:
                self.last_capture = {**self._capture, "recording": False, "finalized": False,
                                     "interrupted": True, "interruption_reason": reason or status}
                self._capture = self.last_capture
        self._process = None
        tasks = [task for task in (self._watcher, self._reader, self._stderr) if task and task is not asyncio.current_task()]
        if self._watcher and self._watcher is not asyncio.current_task():
            self._watcher.cancel()
        if process:
            if process.stdin and not process.stdin.is_closing():
                process.stdin.write(b"mute\nquit\n")
                with suppress(OSError, RuntimeError):
                    await process.stdin.drain()
                process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), 2)
            except asyncio.TimeoutError:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 2)
                except asyncio.TimeoutError:
                    process.kill()
                    await process.wait()
        for task in tasks:
            if not task.done():
                task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        self._reader = self._stderr = self._watcher = None
        self._close_pitch()
        self._status.update(status=status, running=False, muted=True, recording=False, pitch_streaming=False,
                            route_status="BLOCKED" if status == "blocked" else "NOT_TESTED", last_error=error)

    async def close(self):
        async with self._control_lock:
            await self._stop(status="disabled", reason="closed")


class DualMicrophoneManager:
    """Two independent native input owners with a shared output route."""

    def __init__(self, helper_path=None, *, output_router=None, route_path=None, recording_root=None, settings_path=None):
        self._route = MicrophoneManager(helper_path, output_router=output_router, route_path=route_path,
                                        recording_root=recording_root)
        self._channels = {number: MicrophoneManager(helper_path, route_path=route_path, recording_root=recording_root,
                                                    _shared_route=self._route) for number in (1, 2)}
        self._lock = asyncio.Lock()
        self.settings_path = Path(settings_path) if settings_path else None
        if self.settings_path is not None:
            try:
                saved = json.loads(self.settings_path.read_text()).get("channels", {})
            except (OSError, ValueError, AttributeError):
                saved = {}
            for number, manager in self._channels.items():
                manager.apply_settings(saved.get(str(number)) if isinstance(saved, dict) else None)
                manager.settings_changed = self._save_settings

    def _save_settings(self):
        channels = {str(number): {name: value for name, value in manager._settings.items() if name != "gain"}
                    for number, manager in self._channels.items()}
        _write_private_json(self.settings_path, {"channels": channels}, ".microphones-")

    async def restore_enabled_channels(self):
        """Re-enable the channels that were on at the last quit, when their saved input is connected."""
        async with self._lock:
            await self._route._read_inventory(fresh=True)
            await self._check_route(refresh_inventory=False)
            await self._restore_enabled_channels()

    async def _restore_enabled_channels(self):
        wanted = {number: manager._settings["input_uid"] for number, manager in self._channels.items()
                  if manager._settings["enabled"] and manager._settings["input_uid"] and manager._process is None}
        devices = self._route._inventory.get("devices", [])
        selected_output = next((device for device in devices if device["id"] == self._route._status["output_device_id"]), None)
        if not wanted or self._route._route_status not in ("CONNECTED", "DEFAULT") or not _supported_output(selected_output):
            return
        connected = {}
        for device in devices:
            if set(wanted.values()) <= connected.keys():
                break
            if _supported_input(device):
                with suppress(OSError, ValueError, RuntimeError, AttributeError):
                    connected[await self._route._resolve_device(device["id"], "--resolve-input")] = device["id"]
        in_use = {manager._status["input_device_id"] for manager in self._channels.values() if manager._process is not None}
        for number, uid in wanted.items():
            input_device_id = connected.get(uid)
            if input_device_id is None or input_device_id in in_use:
                continue
            manager = self._channels[number]
            with suppress(OSError, ValueError, RuntimeError):
                await manager.control("enable", input_device_id=input_device_id)
            if manager._process is not None:
                in_use.add(input_device_id)

    @staticmethod
    def _channel_number(channel):
        if type(channel) is not int or channel not in (1, 2):
            raise ValueError("Microphone channel must be one or two")
        return channel

    def selected_output_uid(self):
        return self._route.selected_output_uid()

    def channel_managers(self) -> dict:
        """Channel number to its input owner, for live pitch scoring."""
        return dict(self._channels)

    async def _stop_all(self, *, status="disabled", reason="output_changed", error=None):
        for manager in self._channels.values():
            # An output change turns a line off as the owner sees it; an unavailable output keeps it for restore.
            if reason == "output_changed" and manager._process is not None:
                manager._remember(enabled=False)
            await manager._stop(status=status, reason=reason, error=error)

    async def _check_route(self, *, refresh_inventory):
        follows_system = self._route.output_router is None and self._route._route_status == "DEFAULT"
        previous_output = self._route._status["output_device_id"]
        await self._route.restore_output_route(refresh_inventory=refresh_inventory)
        current_output = self._route._status["output_device_id"]
        if follows_system and current_output != previous_output:
            for manager in self._channels.values():
                async with manager._control_lock:
                    if manager._process is not None:
                        await manager._stop(status="blocked", reason="output_unavailable",
                                            error="音频输出已更改，麦克风监听暂时不可用。")
            await self._restore_enabled_channels()
            return
        output_changed = any(manager._process is not None and
                             manager._status["output_device_id"] != current_output
                             for manager in self._channels.values())
        if output_changed or self._route._route_status not in ("CONNECTED", "DEFAULT", "FALLBACK", "NOT_CONFIGURED"):
            error = "音频设备发生变化，监听已关闭；检查连接后重新启用。" if output_changed else None
            await self._stop_all(status="blocked", reason="output_unavailable", error=error)

    async def restore_output_route(self, *, refresh_inventory=True):
        async with self._lock:
            await self._check_route(refresh_inventory=refresh_inventory)

    async def state(self):
        async with self._lock:
            await self._route._read_inventory()
            await self._check_route(refresh_inventory=False)
            shared = await self._route.state(refresh=False)
            channels = []
            for number, manager in self._channels.items():
                channel = await manager.state()
                channel.pop("devices", None)
                channels.append({"channel": number, **channel})
            # Legacy top-level controls describe channel one; route/device
            # inventory and the explicit output selection remain shared.
            shared.update(channels[0])
            shared.pop("channel", None)
            shared["channels"] = channels
            shared["usb_microphone_count"] = sum(device.get("transport") == "USB" and
                                                 device.get("input", {}).get("channels", 0) > 0
                                                 for device in shared.get("devices", []))
            shared["dual_usb_microphones_present"] = shared["usb_microphone_count"] >= 2
            shared["microphone_input_count"] = sum(_supported_input(device) for device in shared.get("devices", []))
            return shared

    async def control(self, action, *, channel=1, input_device_id=None, output_device_id=None,
                      gain=None, reverb=None, delay_ms=None, monitor_gain=None):
        number = self._channel_number(channel)
        _validate_control(action, input_device_id, output_device_id, gain, reverb, delay_ms, monitor_gain)
        if self._route.output_router is None:
            # Older controllers may still send a separate output selection or an output hint when enabling.
            if action == "output":
                return await self.state()
            output_device_id = None
        parameters = dict(input_device_id=input_device_id, output_device_id=output_device_id,
                          gain=gain, reverb=reverb, delay_ms=delay_ms, monitor_gain=monitor_gain)
        async with self._lock:
            manager = self._channels[number]
            if action == "output":
                await self._route._read_inventory(fresh=True)
                selected_output = next((device for device in self._route._inventory.get("devices", [])
                                        if device["id"] == output_device_id and _supported_output(device)), None)
                if output_device_id is not None and selected_output is None:
                    raise ValueError("Selected output device is unavailable")
                await self._stop_all(reason="output_changed")
                if output_device_id is None:
                    await self._route._select_default_output()
                else:
                    await self._route._select_output(selected_output)
                    self._route._status["output_device_id"] = output_device_id
            elif action == "enable":
                await self._route._read_inventory(fresh=True)
                await self._check_route(refresh_inventory=False)
                if any(other._status["input_device_id"] == input_device_id and
                       (other._process is not None or other._status["running"])
                       for key, other in self._channels.items() if key != number):
                    raise ValueError("Each enabled channel requires a different input device")
                devices = {device["id"]: device for device in self._route._inventory.get("devices", [])}
                use_saved_output = output_device_id is None
                if use_saved_output:
                    output_device_id = self._route._status["output_device_id"]
                selected_output = devices.get(output_device_id)
                valid_output = _supported_output(selected_output)
                if not _supported_input(devices.get(input_device_id)):
                    await manager.control(action, **parameters)
                elif not valid_output and use_saved_output:
                    await manager._stop(status="blocked", reason="output_unavailable",
                                        error="当前输出不支持麦克风监听，请在系统声音设置里切换输出设备。")
                elif selected_output is None:
                    # A stale page's device ID; the shared route keeps its saved device and fallback.
                    await manager._stop(status="blocked", reason="output_unavailable",
                                        error="请选择已连接的输出设备，监听没有启动。")
                elif not valid_output:
                    await self._stop_all(status="blocked", reason="output_unavailable")
                    self._route._output_uid = None
                    self._route._route_loaded = True
                    self._route._route_status = "BLOCKED"
                    self._route._route_error = "请选择已连接的输出设备，监听没有启动。"
                    self._route._status["output_device_id"] = None
                    with suppress(Exception):
                        await self._route._route_player(None)
                else:
                    changing = not use_saved_output and (self._route._status["output_device_id"] != output_device_id
                                                         or self._route._route_status != "CONNECTED")
                    if changing:
                        await self._stop_all(reason="output_changed")
                        try:
                            await self._route._select_output(selected_output)
                            self._route._status["output_device_id"] = output_device_id
                        except Exception:
                            await self._stop_all(status="blocked", reason="output_unavailable")
                    if self._route._route_status in ("CONNECTED", "DEFAULT", "FALLBACK"):
                        await manager.control(action, **(parameters | {"output_device_id": output_device_id}))
                        uid = manager._settings["input_uid"] if manager._process is not None else None
                        for other in self._channels.values():
                            if other is not manager and uid and other._settings["input_uid"] == uid and other._settings["enabled"]:
                                other._remember(enabled=False)
            else:
                await manager.control(action, **parameters)
        return await self.state()

    async def start_recording(self, path, *, channel=1):
        async with self._lock:
            return await self._channels[self._channel_number(channel)].start_recording(path)

    async def stop_recording(self, *, channel=1):
        async with self._lock:
            return await self._channels[self._channel_number(channel)].stop_recording()

    def capture_state(self, *, channel=1):
        return self._channels[self._channel_number(channel)].capture_state()

    async def close(self):
        async with self._lock:
            for manager in self._channels.values():
                await manager.close()
            await self._route.close()
