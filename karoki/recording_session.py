"""Preserve native microphone PCM and render one observed song offline."""

from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import math
from pathlib import Path
import re
import shutil
import sys
import time
import uuid

from karoki.loudness import audio_filter


MODE_SOURCES = {"original": "media_path", "pure_instrumental": "pure_instrumental_path",
                "instrumental": "instrumental_path"}
SONG_CHANGED_NOTICE = "已切换歌曲，本次录音已结束。"
PAUSE_LIMIT_S = 30 * 60  # a take paused this long has been forgotten; it ends so the capture stops growing
PAUSE_LIMIT_NOTICE = "暂停超过 30 分钟，本次录音已结束。"
NOTHING_PLAYED = "录音期间歌曲一直暂停，没有可保存的内容。"


class _NothingPlayed(ValueError):
    pass


class RecordingSession:
    def __init__(self, *, root: Path, microphone_manager, mpv_path: Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.microphones = microphone_manager
        self.mpv_path = Path(mpv_path).resolve()
        self._lock = asyncio.Lock()
        self._manifest = None
        self._events = []
        self._processing = None
        self._closed = False
        self._manifests = {}
        self.revision = 0
        # Interrupted sessions retain their raw files and timeline. Reopening
        # never upgrades an unfinalized native capture to a complete performance.
        manifests = []
        for path in self.root.glob("*/manifest.json"):
            with suppress(ValueError, OSError, KeyError, TypeError):
                if path.is_symlink():
                    raise ValueError("Recording manifest must be a local file")
                document = json.loads(path.read_text())
                directory = self._directory(document["recording_id"])
                if path.parent.resolve() != directory or path.parent.name != document["recording_id"]:
                    raise ValueError("Recording manifest directory is invalid")
                self._summary(document)
                if document.get("status") in ("recording", "processing"):
                    document.update(status="failed", last_error="录音被中断，原始文件已保留。", interruption_reason="host_restarted",
                                    interrupted=True, notice="录音被中断，原始文件已保留。")
                    self._save(document)
                elif document.get("status") == "ready" and not self._export_available(document):
                    document.update(status="failed", last_error="导出文件已不可用，原始录音仍保留。")
                    self._save(document)
                elif document.get("status") == "ready" and document.get("sources"):
                    self._release_sources(document)  # takes exported before sources were released
                else:
                    self._publish(document)
                manifests.append(document)
        if manifests:
            self._manifest = max(manifests, key=lambda document: document.get("created_at_ns", 0))

    def _directory(self, identifier):
        if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier):
            raise ValueError("Recording identifier is invalid")
        directory = (self.root / identifier).resolve()
        if directory.parent != self.root:
            raise ValueError("Recording directory is invalid")
        return directory

    def _save(self, document=None):
        document = document or self._manifest
        directory = self._directory(document["recording_id"])
        temporary = directory / "manifest.json.tmp"
        temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n")
        temporary.replace(directory / "manifest.json")
        self._publish(document)

    def _publish(self, document):
        self._summary(document)
        self._manifests[document["recording_id"]] = dict(document)
        self.revision += 1

    def _release_sources(self, document):
        """An exported take no longer needs the song copies it was mixed from; failed takes keep them."""
        directory = self._directory(document["recording_id"])
        kept = {}
        for key, value in document.get("sources", {}).items():
            path = Path(value)
            try:
                if path.parent == directory and path.name.startswith("source-") and not path.is_symlink():
                    path.unlink(missing_ok=True)
            except OSError:
                kept[key] = value  # tried again on the next start
        document["sources"] = kept
        try:
            self._save(document)
        except OSError:
            self._publish(document)

    async def delete(self, recording_id):
        """Remove a finished take and every file in its folder."""
        async with self._lock:
            directory = self._directory(recording_id)
            document = self._manifests.get(recording_id)
            if document is None or not directory.is_dir() or directory.is_symlink():
                raise ValueError("Recording is unavailable")
            # Archiving and releasing sources run after a take is published as ready.
            archiving = (self._processing and not self._processing.done()
                         and self._manifest and self._manifest["recording_id"] == recording_id)
            if document["status"] in ("recording", "processing") or archiving:
                raise ValueError("Finish the recording before deleting it")
            await asyncio.to_thread(shutil.rmtree, directory)
            del self._manifests[recording_id]
            if self._manifest and self._manifest["recording_id"] == recording_id:
                self._manifest = None
            self.revision += 1

    def _export_available(self, document):
        directory = self._directory(document["recording_id"])
        output = (directory / "performance.m4a").resolve()
        return output.parent == directory and output.is_file()

    @staticmethod
    def _context(context):
        player = context.get("player", {})
        timestamp = context.get("monotonic_ns")
        generation, item = context.get("generation"), context.get("item_id")
        if type(timestamp) is not int or timestamp < 0 or type(generation) is not int or not item:
            raise ValueError("An observed current song and monotonic timestamp are required")
        state = {key: player.get(key) for key in (
            "position_s", "status", "vocal_mode", "volume", "pitch_semitones", "sync_offset_ms")}
        gain = player.get("normalization_gain_db", 0.0)
        audio_filter(gain)
        state["normalization_gain_db"] = float(gain)
        if state["status"] in ("playing", "paused"):
            for field, lower, upper in (("position_s", 0, float("inf")), ("volume", 0, 130),
                                       ("pitch_semitones", -6, 6), ("sync_offset_ms", -500, 500)):
                value = state[field]
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not lower <= value <= upper:
                    raise ValueError("Actual player settings are required for recording")
            if type(state["pitch_semitones"]) is not int or type(state["sync_offset_ms"]) is not int:
                raise ValueError("Actual pitch and synchronization settings are required")
            if state["vocal_mode"] not in MODE_SOURCES:
                raise ValueError("Actual vocal mode is required for recording")
        return {"generation": generation, "item_id": item, "monotonic_ns": timestamp, "player": state}

    def _append(self, event):
        if self._events and event["monotonic_ns"] < self._events[-1]["monotonic_ns"]:
            raise ValueError("Playback observations must be chronological")
        self._events.append(event)
        path = self._directory(self._manifest["recording_id"]) / "timeline.jsonl"
        with path.open("a") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")

    async def start(self, context):
        async with self._lock:
            if self._closed or self._manifest and self._manifest["status"] in ("recording", "processing"):
                raise ValueError("A recording session is already active or the controller is closed")
            event = self._context(context)
            if event["player"]["status"] not in ("playing", "paused"):
                raise ValueError("A current playable song is required for recording")
            state = await self.microphones.state()
            channels = [entry["channel"] for entry in state.get("channels", [])
                        if entry.get("running") and entry.get("channel") in (1, 2) and not entry.get("recording")]
            if not channels:
                raise ValueError("Explicitly enable a microphone before recording")
            sources = {}
            source_keys = ["media_path", "instrumental_path"]
            if context.get("pure_instrumental_path") is not None or event["player"]["vocal_mode"] == "pure_instrumental":
                source_keys.append("pure_instrumental_path")
            for key in source_keys:
                value = context.get(key)
                path = Path(value).resolve() if value and Path(value).is_absolute() else None
                if not path or not path.is_file():
                    raise ValueError("The current local song files are unavailable")
                sources[key] = path
            identifier = uuid.uuid4().hex
            directory = self._directory(identifier)
            directory.mkdir(mode=0o700)
            self._manifest = {
                "recording_id": identifier, "created_at_ns": time.time_ns(), "status": "recording",
                "generation": event["generation"], "item_id": event["item_id"],
                "title": self._title(context.get("title", "Performance")), "duration_s": 0,
                "sources": {}, "channels": channels, "captures": [], "last_error": None,
                "timeline": "timeline.jsonl", "capture_stage": "post_gain_reverb_delay_pre_monitor_mute",
            }
            self._events = []
            self._save()
            started = []
            try:
                for key, path in sources.items():
                    target = directory / {"media_path": "source-media", "instrumental_path": "source-instrumental",
                                          "pure_instrumental_path": "source-pure-instrumental"}[key]
                    target = target.with_suffix(path.suffix)
                    # A separate file also survives later cache rewrites in
                    # place, which a hard link would continue to share.
                    await asyncio.to_thread(shutil.copy2, path, target)
                    self._manifest["sources"][key] = str(target)
                self._append(event)
                self._manifest["requested_monotonic_ns"] = time.monotonic_ns()
                for channel in channels:
                    started.append(channel)
                    capture = await self.microphones.start_recording(directory / f"mic-{channel}.wav", channel=channel)
                    self._manifest["captures"].append({"channel": channel, **capture})
                self._save()
            except BaseException:
                for channel in started:
                    with suppress(Exception):
                        capture = await self.microphones.stop_recording(channel=channel)
                        if capture:
                            self._manifest["captures"] = [entry for entry in self._manifest["captures"] if entry["channel"] != channel]
                            self._manifest["captures"].append({"channel": channel, **capture})
                self._manifest.update(status="failed", last_error="录音未能开始，已有原始文件已保留。")
                self._save()
                raise
        return await self.state()

    async def observe(self, context):
        async with self._lock:
            if not self._manifest or self._manifest["status"] != "recording":
                return
            # Restarting the same song advances generation but remains one take.
            if context.get("item_id") != self._manifest["item_id"]:
                await self._stop_locked(notice=SONG_CHANGED_NOTICE)
                return
            event = self._context(context)
            self._append(event)
            paused = self._paused_since(self._events)
            if paused is not None and (event["monotonic_ns"] - paused) / 1e9 >= PAUSE_LIMIT_S:
                await self._stop_locked(notice=PAUSE_LIMIT_NOTICE)
                return
            if event["generation"] != self._manifest["generation"]:
                self._manifest["generation"] = event["generation"]
                self._save()
            for channel in self._manifest["channels"]:
                capture = self.microphones.capture_state(channel=channel)
                if capture and (capture.get("interrupted") or not capture.get("recording", False)):
                    await self._stop_locked()
                    break

    async def stop(self, *, notice=None):
        async with self._lock:
            if self._manifest and self._manifest["status"] == "recording":
                await self._stop_locked(notice=notice)
        return await self.state()

    async def _stop_locked(self, *, notice=None):
        captures = []
        interrupted = False
        for channel in self._manifest["channels"]:
            try:
                capture = await self.microphones.stop_recording(channel=channel)
            except Exception:
                capture = self.microphones.capture_state(channel=channel)
                expected = self._directory(self._manifest["recording_id"]) / f"mic-{channel}.wav"
                # The helper can finalize this take's file and still report the stop command as failed.
                if not (capture and capture.get("finalized") and not capture.get("recording")
                        and Path(capture.get("path") or "").resolve() == expected):
                    capture = {**(capture or {}), "finalized": False, "interrupted": True,
                               "interruption_reason": "native_finalize_failed"}
            if capture:
                captures.append({"channel": channel, **capture})
                interrupted = interrupted or capture.get("interrupted", False) or not capture.get("finalized", False)
            else:
                interrupted = True
        self._manifest["captures"] = captures
        self._manifest["interrupted"] = interrupted
        interruption_notice = "录音中途有麦克风断开，导出保留可用片段。" if interrupted else None
        self._manifest["notice"] = " ".join(value for value in (notice, interruption_notice) if value) or None
        starts = [entry.get("start_monotonic_ns") for entry in captures if type(entry.get("start_monotonic_ns")) is int]
        ends = [entry.get("end_monotonic_ns") for entry in captures if type(entry.get("end_monotonic_ns")) is int]
        if starts and ends:
            self._manifest["duration_s"] = max(0, (max(ends) - min(starts)) / 1e9)
        if not captures:
            self._manifest.update(status="failed", last_error="录音被中断，原始文件已保留。")
            self._save()
            return
        self._manifest["status"] = "processing"
        self._save()
        self._processing = asyncio.create_task(self._process(self._manifest, list(self._events)))

    async def state(self):
        document = self._manifest or {}
        status = document.get("status", "idle")
        channels = [] if self._closed or status in ("recording", "processing") else (await self.microphones.state()).get("channels", [])
        can_start = not self._closed and status not in ("recording", "processing") and any(
            entry.get("running") and not entry.get("recording") for entry in channels)
        duration = document.get("duration_s", 0)
        if status == "recording":
            starts = []
            for channel in document["channels"]:
                capture = self.microphones.capture_state(channel=channel)
                if capture and type(capture.get("start_monotonic_ns")) is int:
                    starts.append(capture["start_monotonic_ns"])
            beginning = min(starts) if starts else document.get("requested_monotonic_ns")
            # The clock stops while the song is paused, as the take does.
            duration = sum(end - start for start, end in self._playing_spans(
                self._events, beginning, time.monotonic_ns())) if beginning is not None else 0
        identifier = document.get("recording_id")
        return {"status": status, "duration_s": round(duration, 3), "recording_id": identifier,
                "can_start": bool(can_start), "last_error": document.get("last_error"),
                "generation": document.get("generation"),
                "interrupted": document.get("interrupted", False), "notice": document.get("notice"),
                "audio_url": f"/api/recordings/{identifier}/audio" if status == "ready" else None}

    @staticmethod
    def _title(value):
        return re.sub(r"[\x00-\x1f\x7f/\\]", " ", str(value)).strip()[:120] or "Performance"

    async def history(self):
        """List preserved local takes without exposing capture or source paths."""
        return self._history()

    def _summary(self, document):
        identifier, status = document["recording_id"], document["status"]
        duration, created = document.get("duration_s", 0), document["created_at_ns"]
        if (status not in ("idle", "recording", "processing", "ready", "failed")
                or isinstance(duration, bool) or not isinstance(duration, (int, float))
                or not math.isfinite(duration) or duration < 0 or type(created) is not int or created < 0):
            raise ValueError("Recording summary is invalid")
        notice = document.get("notice")
        return {"recording_id": identifier, "title": self._title(document.get("title", "Performance")),
                "status": status, "duration_s": round(duration, 3), "created_at_ns": created,
                "interrupted": bool(document.get("interrupted", False)),
                "notice": notice if isinstance(notice, str) else None,
                "audio_url": f"/api/recordings/{identifier}/audio" if status == "ready" else None}

    def _history(self):
        recordings = [self._summary(document) for document in self._manifests.values()]
        return sorted(recordings, key=lambda entry: entry["created_at_ns"], reverse=True)

    async def audio(self, recording_id):
        directory = self._directory(recording_id)
        try:
            manifest_path = directory / "manifest.json"
            if manifest_path.is_symlink() or directory.name != recording_id:
                raise ValueError("Recording audio is unavailable")
            document = json.loads(manifest_path.read_text())
            output = (directory / "performance.m4a").resolve()
            if (document.get("recording_id") != recording_id or document.get("status") != "ready"
                    or output.parent != directory or not output.is_file()):
                raise ValueError("Recording audio is unavailable")
        except (OSError, ValueError, KeyError, TypeError):
            published = self._manifests.get(recording_id)
            if published and published["status"] == "ready":
                failed = published | {"status": "failed", "last_error": "导出文件已不可用，原始录音仍保留。"}
                self._publish(failed)
                if self._manifest and self._manifest["recording_id"] == recording_id:
                    self._manifest = failed
            raise ValueError("Recording audio is unavailable") from None
        return output, self._title(document.get("title", "Performance"))

    async def location(self, recording_id):
        """Return the export when present, otherwise the take's folder."""
        directory = self._directory(recording_id)
        if recording_id not in self._manifests or not directory.is_dir() or directory.is_symlink():
            raise ValueError("Recording folder is unavailable")
        output = directory / "performance.m4a"
        return output if output.is_file() and not output.is_symlink() else directory

    async def close(self):
        async with self._lock:
            self._closed = True
            if self._manifest and self._manifest["status"] == "recording":
                await self._stop_locked()
            processing = self._processing
        if processing:
            await asyncio.shield(processing)

    @staticmethod
    async def _run(arguments, *, timeout=120, stderr=False):
        process = await asyncio.create_subprocess_exec(*map(str, arguments), stdin=asyncio.subprocess.DEVNULL,
                                                      stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            stdout, errors = await asyncio.wait_for(process.communicate(), timeout)
        except BaseException:
            if process.returncode is None:
                process.kill()
            await process.wait()
            raise
        if process.returncode:
            # Internal diagnostics stay in the private manifest, never API state.
            raise RuntimeError(errors.decode(errors="replace")[-2000:] or "Offline audio command failed")
        return errors if stderr else stdout

    async def _probe(self, path):
        document = json.loads(await self._run([
            "ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
            "stream=sample_rate,duration:format=duration", "-of", "json", path,
        ], timeout=30))
        stream = document["streams"][0]
        duration = float(stream.get("duration") or document["format"]["duration"])
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("Captured audio duration is invalid")
        return duration, int(stream["sample_rate"])

    @staticmethod
    def _paused_since(events):
        """When the current pause began, or None while playing."""
        since = None
        for event in events:
            since = None if event["player"]["status"] == "playing" else since if since is not None else event["monotonic_ns"]
        return since

    @staticmethod
    def _playing_spans(events, beginning, ending):
        """Seconds from the take's start while the song played; a paused song pauses the take too."""
        spans = []
        for index, event in enumerate(events):
            start = max(beginning, event["monotonic_ns"])
            end = min(ending, events[index + 1]["monotonic_ns"] if index + 1 < len(events) else ending)
            if end <= start or event["player"]["status"] != "playing":
                continue
            span = ((start - beginning) / 1e9, (end - beginning) / 1e9)
            if spans and abs(spans[-1][1] - span[0]) < 1e-9:
                spans[-1] = (spans[-1][0], span[1])
            else:
                spans.append(span)
        return spans

    @staticmethod
    def _segments(events, beginning, ending):
        """Merge normal progress observations; preserve every control boundary."""
        groups = []
        for event in events:
            state = event["player"]
            signature = tuple(state[key] for key in ("status", "vocal_mode", "volume", "pitch_semitones", "sync_offset_ms")) + (
                state.get("normalization_gain_db", 0.0),)
            if groups:
                anchor = groups[-1]["first"]
                delta = (event["monotonic_ns"] - anchor["monotonic_ns"]) / 1e9
                expected = anchor["player"]["position_s"]
                if isinstance(expected, (int, float)) and state["status"] == "playing":
                    expected += delta
                position = state["position_s"]
                if (signature == groups[-1]["signature"] and isinstance(position, (int, float))
                        and isinstance(expected, (int, float)) and abs(position - expected) <= 0.18):
                    continue
            groups.append({"first": event, "signature": signature})
        segments = []
        for index, group in enumerate(groups):
            event, state = group["first"], group["first"]["player"]
            start = max(beginning, event["monotonic_ns"])
            end = min(ending, groups[index + 1]["first"]["monotonic_ns"] if index + 1 < len(groups) else ending)
            if end <= start or state["status"] != "playing" or state["volume"] == 0:
                continue
            source = state["position_s"] + (start - event["monotonic_ns"]) / 1e9 - state["sync_offset_ms"] / 1000
            if source < 0:
                start += round(-source * 1e9)
                source = 0
            if end > start:
                segments.append({"offset_s": (start - beginning) / 1e9, "duration_s": (end - start) / 1e9,
                                 "source_s": source, "vocal_mode": state["vocal_mode"], "volume": state["volume"],
                                 "pitch_semitones": state["pitch_semitones"], "sync_offset_ms": state["sync_offset_ms"],
                                 "normalization_gain_db": state.get("normalization_gain_db", 0.0)})
        return segments

    async def _process(self, document, events):
        directory = self._directory(document["recording_id"])
        try:
            captures = []
            for capture in document["captures"]:
                try:
                    channel = capture["channel"]
                    path = Path(capture["path"]).resolve()
                    expected = directory / f"mic-{channel}.wav"
                    if path != expected or not path.is_file() or not capture.get("finalized"):
                        raise ValueError("Captured audio path or finalization is invalid")
                    start, end = capture["start_monotonic_ns"], capture["end_monotonic_ns"]
                    frames, rate = capture["frames"], capture["sample_rate_hz"]
                    if (any(type(value) is not int or value < 0 for value in (start, end, frames))
                            or isinstance(rate, bool) or not isinstance(rate, (int, float))
                            or not math.isfinite(rate) or rate <= 0 or frames == 0):
                        raise ValueError("Captured audio timestamps are unavailable")
                    duration = frames / rate
                    probed_duration, probed_rate = await self._probe(path)
                    if (abs((end - start) / 1e9 - duration) > 0.02 or abs(probed_duration - duration) > 0.02
                            or probed_rate != rate):
                        raise ValueError("Native timestamps and captured audio disagree")
                    captures.append(capture)
                except (KeyError, TypeError, ValueError, RuntimeError, OSError) as error:
                    capture["validation_error"] = str(error)
                    document.update(interrupted=True, notice="部分录音无法可靠对齐，导出仅保留可用麦克风片段。")
            if not captures:
                raise ValueError("No finalized microphone audio has reliable timestamps")
            beginning = min(entry["start_monotonic_ns"] for entry in captures)
            ending = max(entry["end_monotonic_ns"] for entry in captures)
            if not events or events[0]["monotonic_ns"] > beginning:
                raise ValueError("The playback timeline does not cover recording start")
            duration = (ending - beginning) / 1e9
            inputs = [(Path(entry["path"]), (entry["start_monotonic_ns"] - beginning) / 1e9,
                       entry["frames"] / entry["sample_rate_hz"]) for entry in captures]
            segments = self._segments(events, beginning, ending)
            # The take keeps only the time the song played: a paused song pauses voice and backing alike.
            spans = self._playing_spans(events, beginning, ending)
            kept = sum(end - start for start, end in spans)
            if kept <= 0:
                raise _NothingPlayed("The song never played during this take")
            document["render_segments"] = segments
            document["playing_spans"] = spans
            document["duration_s"] = kept
            self._save(document)
            source_durations = {}
            for index, segment in enumerate(segments):
                key = MODE_SOURCES.get(segment["vocal_mode"])
                value = document["sources"].get(key)
                if value is None:
                    raise ValueError("The preserved source for this audio mode is unavailable")
                source = Path(value).resolve()
                if source.parent != directory or not source.is_file():
                    raise ValueError("Preserved song source is unavailable")
                if key not in source_durations:
                    source_durations[key] = (await self._probe(source))[0]
                length = min(segment["duration_s"], source_durations[key] - segment["source_s"])
                if length <= 0:
                    continue
                target = directory / f"backing-{index:04d}.wav"
                # Native mpv pitch uses its bundled Rubber Band implementation.
                # Null video and PCM file output never open a speaker or window.
                await self._run([
                    self.mpv_path, "--no-config", "--load-scripts=no", "--no-terminal", "--vo=null",
                    *(["--macos-app-activation-policy=prohibited"] if sys.platform == "darwin" else []),
                    "--audio-display=no", "--ao=pcm", f"--ao-pcm-file={target}", "--audio-format=float",
                    "--audio-samplerate=48000", "--speed=1", f"--pitch={2 ** (segment['pitch_semitones'] / 12)}",
                    f"--volume={segment['volume']}", "--audio-delay=0", f"--start={segment['source_s']}",
                    "--af=" + audio_filter(segment.get("normalization_gain_db", 0.0)),
                    f"--length={length}", source,
                ], timeout=max(120, length * 4))
                if not target.is_file() or target.stat().st_size <= 44:
                    raise ValueError("Offline backing audio was not rendered")
                inputs.append((target, segment["offset_s"], length))
            arguments = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
            filters, labels = [], []
            for index, (path, offset, length) in enumerate(inputs):
                arguments.extend(["-i", path])
                label = f"a{index}"
                filters.append(f"[{index}:a]atrim=duration={length},asetpts=PTS-STARTPTS,aresample=48000,"
                               f"aformat=sample_fmts=fltp:channel_layouts=stereo,adelay={round(offset * 48000)}S:all=1[{label}]")
                labels.append(f"[{label}]")
            # ffmpeg cannot parse more than about 100 terms in one sum, so the terms are summed in groups.
            terms = [f"between(t,{start:.6f},{end:.6f})" for start, end in spans]
            playing = "+".join("(" + "+".join(terms[index:index + 50]) + ")" for index in range(0, len(terms), 50))
            filters.append("".join(labels) + f"amix=inputs={len(inputs)}:duration=longest:dropout_transition=0:normalize=0,"
                           f"alimiter=limit=0.98:level=0:latency=1,apad,atrim=duration={duration},asetpts=PTS-STARTPTS,"
                           # Millisecond frames, so the paused cuts land within a millisecond.
                           f"asetnsamples=n=48,aselect='{playing}',asetpts=N/SR/TB[out]")
            output = directory / "performance.m4a"
            await self._run(arguments + ["-filter_complex", ";".join(filters), "-map", "[out]", "-c:a", "aac",
                                         "-b:a", "192k", "-movflags", "+faststart", output], timeout=max(120, duration * 4))
            output_duration, _ = await self._probe(output)
            if abs(output_duration - kept) > 0.1:
                raise ValueError("Export duration differs from the native capture timeline")
            await self._run(["ffmpeg", "-nostdin", "-v", "error", "-i", output, "-f", "null", "-"], timeout=max(120, duration * 2))
            document.update(status="ready", last_error=None)
        except Exception as error:
            document.update(status="failed", processing_error=str(error),
                            last_error=NOTHING_PLAYED if isinstance(error, _NothingPlayed) else "导出失败，原始录音已保留。")
            if isinstance(error, _NothingPlayed):
                document["duration_s"] = 0
        self._save(document)
        for path in directory.glob("backing-*.wav"):
            with suppress(OSError):
                path.unlink()
        if document["status"] == "ready":
            await self._archive_captures(document)
            self._release_sources(document)

    async def _archive_captures(self, document):
        """Replace validated float WAV captures with 24-bit FLAC when no sample exceeds full scale."""
        directory = self._directory(document["recording_id"])
        for capture in document["captures"]:
            source = directory / f"mic-{capture.get('channel')}.wav"
            target = source.with_suffix(".flac")
            temporary = directory / f"{target.name}.tmp"
            if capture.get("validation_error") or Path(capture.get("path", "")).resolve() != source or not source.is_file():
                continue
            try:
                report = (await self._run(["ffmpeg", "-nostdin", "-v", "info", "-i", source, "-af",
                                           "astats=measure_perchannel=none:measure_overall=Peak_level",
                                           "-f", "null", "-"], timeout=120, stderr=True)).decode(errors="replace")
                peak = re.findall(r"Peak level dB: (-?inf|-?[0-9.]+)", report)
                if not peak or float(peak[-1]) > 0:
                    continue
                await self._run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", source, "-c:a", "flac",
                                 "-sample_fmt", "s32", "-bits_per_raw_sample", "24", "-f", "flac", temporary], timeout=300)
                duration, rate = await self._probe(temporary)
                if abs(duration - capture["frames"] / capture["sample_rate_hz"]) > 0.02 or rate != capture["sample_rate_hz"]:
                    raise ValueError("Archived capture differs from the native capture")
                temporary.replace(target)
                capture["path"] = str(target)
                self._save(document)
                source.unlink()
            except (OSError, ValueError, RuntimeError, KeyError, TypeError, ZeroDivisionError, asyncio.TimeoutError) as error:
                capture["archive_error"] = str(error)
                with suppress(OSError):
                    temporary.unlink()
                self._save(document)
