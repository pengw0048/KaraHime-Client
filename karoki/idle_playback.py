"""Play prepared cached music videos while the karaoke room is idle."""

from __future__ import annotations

from urllib.parse import quote
import json
import math
from pathlib import Path
import random
import secrets
import subprocess


class IdlePlayback:
    """Called under Pipeline.play_lock; never creates queue or preparation work."""

    def __init__(self, pipeline, root: Path):
        self.pipeline = pipeline
        self._input_root = Path(root).absolute()
        self.root = Path(root).resolve()
        self.db = pipeline.db
        self.paused = False
        self._current = None
        self._media_path = None
        self._loaded_identity = None
        self._last_key = None
        self._volume = None
        self._video_cache = {}
        self._remaining = []
        self._known_keys = set()
        self._subtitle_signature = None
        self._recording = None

    @property
    def current(self) -> dict | None:
        return self._current | {"paused": self.paused} if self._current else None

    def release(self) -> None:
        """Relinquish metadata; the Pipeline's next load owns the native player."""
        self._current = self._media_path = self._loaded_identity = None
        self._subtitle_signature = None

    def play_recording(self, recording_id: str, path: Path, title: str) -> None:
        """Play a saved take ahead of the MV rotation until it ends or a song starts."""
        self._recording = {"recording_id": recording_id, "path": str(path), "title": title}
        self.paused = False
        self.release()

    def drop_recording(self) -> None:
        self._recording = None

    async def _load_recording(self) -> dict | None:
        recording = self._recording
        try:
            await self.pipeline._player_call(self.pipeline.player.load, recording["path"], recording["path"], None,
                paused=False, vocal_mode="original", volume=self._volume,
                pitch_semitones=0, sync_offset_ms=0, normalization_gain_db=0.0)
        except (OSError, ValueError, RuntimeError):
            self._recording = None
            return None
        self._current = {"id": None, "asset_key": None, "playback_id": secrets.token_urlsafe(18),
                         "recording_id": recording["recording_id"], "title": recording["title"],
                         "source": "recording", "provider": "recording", "media_kind": "recording"}
        self._media_path = recording["path"]
        self._loaded_identity = None
        self.pipeline.loaded_item = self.pipeline.loaded_assets = None
        self.pipeline.loaded_media_path = self.pipeline.loaded_instrumental_path = recording["path"]
        self.pipeline.loaded_subtitle_path = None
        self.pipeline.loaded_subtitle_viewport_aspect = None
        self.pipeline.player_state = await self.pipeline._player_call(self.pipeline.player.state)
        return self.current

    def _set_paused(self, paused: bool) -> None:
        self.paused = paused

    def _identity(self, path) -> tuple | None:
        try:
            path = Path(path).resolve()
            if not path.is_relative_to(self.root / "data/media") or not path.is_file():
                return None
            stat = path.stat()
            return (str(path), stat.st_size, stat.st_mtime_ns) if stat.st_size else None
        except (TypeError, OSError, ValueError):
            return None

    @staticmethod
    def _probe_video(path: str) -> bool:
        try:
            result = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                     "stream=codec_type:stream_disposition=attached_pic", "-of", "json", path],
                                    capture_output=True, text=True, check=True, timeout=10)
            streams = json.loads(result.stdout).get("streams", [])
            return any(row.get("codec_type") == "audio" for row in streams) and any(
                row.get("codec_type") == "video" and not row.get("disposition", {}).get("attached_pic")
                for row in streams)
        except (OSError, subprocess.SubprocessError, ValueError):
            return False

    async def _is_video(self, identity: tuple) -> bool:
        if identity not in self._video_cache:
            self._video_cache[identity] = await self.pipeline._worker_call(self._probe_video, identity[0])
        return self._video_cache[identity]

    def _candidates(self, retry_key: str | None = None) -> list[tuple]:
        candidates = []
        for row in self.db.execute("SELECT * FROM assets WHERE media_path IS NOT NULL ORDER BY key"):
            try:
                row = dict(row)
                if not self.pipeline._song_availability(row)["preparation_complete"]:
                    continue
                selected = json.loads(row["selected"])
                if not isinstance(selected, dict):
                    continue
                if selected.get("provider") not in {"youtube", "youtube_music", "bilibili"}:
                    continue
                if not self.pipeline._search_result_allowed(selected) or selected.get("media_kind") == "audio":
                    continue
                view = self.pipeline._asset_view(row)
                identity = view.get("media_identity")
                media = Path(identity[0]) if identity and identity[0] else None
                if media is None or not any(media.is_relative_to(root / "data/media")
                                            for root in (self.root, self._input_root)):
                    continue
                if (identity and view.get("files", {}).get("media_path", {}).get("nonempty")
                        and self._video_cache.get(identity) is not False):
                    candidates.append((row["key"], selected, identity))
            except (ValueError, TypeError):
                continue
        by_key = {row[0]: row for row in candidates}
        keys = set(by_key)
        self._remaining = [key for key in self._remaining if key in keys]
        added = sorted(keys - self._known_keys)
        random.shuffle(added)
        self._remaining.extend(added)
        self._known_keys = keys
        if not self._remaining:
            self._remaining = sorted(keys)
            random.shuffle(self._remaining)
        if len(self._remaining) > 1 and self._remaining[0] == self._last_key:
            self._remaining[0], self._remaining[1] = self._remaining[1], self._remaining[0]
        ordered = [by_key[key] for key in self._remaining]
        if retry_key in by_key:
            ordered = [by_key[retry_key]] + [row for row in ordered if row[0] != retry_key]
        return ordered

    def _owner_volume(self, state: dict) -> float:
        for volume in (state.get("volume"), self._volume, self.pipeline.queue.snapshot().get("resume", {}).get("volume"), 100):
            if type(volume) in (int, float) and math.isfinite(volume) and 0 <= volume <= 130:
                return volume

    async def _refresh_subtitles(self) -> None:
        """Render cached reference lyrics; never prepare or realign an idle MV."""
        if not self._current:
            return
        try:
            await self._render_cached_subtitles()
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError):
            # Broken or disappearing presentation caches must not stop the MV.
            self._subtitle_signature = None
            if self.pipeline.loaded_subtitle_path is not None:
                try:
                    await self.pipeline._player_call(self.pipeline.player.set_subtitles, None)
                except (OSError, ValueError, RuntimeError):
                    pass
            self.pipeline.loaded_subtitle_path = None

    async def _render_cached_subtitles(self) -> None:
        asset = self.pipeline._asset(self._current["asset_key"])
        view = self.pipeline._asset_view(asset)
        lyrics = view.get("lyrics", {})
        # Partial cached reference lyrics use the same fallback as ordinary
        # playback. This synthetic ID only names the presentation ASS cache.
        current = {"id": "idle-" + quote(self._current["asset_key"], safe=""), "allow_without_lyrics": True}
        path = asset["ass_path"] if (lyrics.get("has_lines")
            and view.get("files", {}).get("ass_path", {}).get("exists")) else None
        mode = self.pipeline._japanese_preference(None)
        variants = view.get("japanese_variants", {}).get("auto", {})
        if lyrics.get("language") == "ja" and mode not in variants:
            mode = "original"
        settings = self.pipeline._subtitle_preferences()
        viewport = await self.pipeline._subtitle_viewport_size() if path else None
        signature = (self.pipeline._asset_signature(asset), path, mode,
                     json.dumps(settings, sort_keys=True), viewport)
        if signature == self._subtitle_signature:
            return
        try:
            document = self.pipeline._display_document(asset["lyrics_path"])
            styled = await self.pipeline._styled_subtitles(current, document, "auto", mode, path, style=settings)
        except (OSError, ValueError, RuntimeError):
            # A presentation failure must not interrupt the cached music video.
            styled = path
        if styled is not None or self.pipeline.loaded_subtitle_path is not None:
            await self.pipeline._player_call(self.pipeline.player.set_subtitles, styled)
        self.pipeline.loaded_subtitle_path = styled
        self._subtitle_signature = signature

    async def tick(self, *, skipped: bool = False) -> dict | None:
        """Keep, replace or stop the preview; ``skipped`` means the released MV still plays."""
        if self.pipeline._closed:
            return None
        if self.pipeline.queue.snapshot()["current"] is not None:
            self.release()
            return None
        state = await self.pipeline._player_call(self.pipeline.player.state)
        self.pipeline.player_state = state
        self._volume = self._owner_volume(state)
        # keep-open pauses on the last frame at EOF. That is a completed MV,
        # not a request to pause the random rotation permanently.
        if self._current and not state.get("eof") and state.get("status") in ("playing", "paused"):
            self._set_paused(state["status"] == "paused")
        ended_recording = bool(self._current and self._current["media_kind"] == "recording")
        if ended_recording:
            if (self._recording and self._recording["recording_id"] == self._current["recording_id"]
                    and not state.get("eof") and state.get("status") in ("playing", "paused")):
                return self.current
            # A finished or failed take hands the player back to the MV rotation.
            self._recording = None
            self.release()
        if self._current is None and self._recording:
            loaded = await self._load_recording()
            if loaded or self.pipeline._closed:
                return loaded
        retry_key = None
        view = None
        if self._current:
            try:
                view = self.pipeline._asset_view(self.pipeline._asset(self._current["asset_key"]))
            except (KeyError, TypeError):
                # A removed library row does not invalidate an owned native MV.
                pass
        if self._current and (view is None or view.get("media_identity") == self._loaded_identity):
            if ((state.get("status") == "paused" and not state.get("eof")) or (self.paused and state.get("eof"))
                    or (state.get("status") == "playing" and not state.get("eof"))):
                await self._refresh_subtitles()
                return self.current
            if not state.get("eof"):
                retry_key = self._current["asset_key"]
        previous = self._current is not None or ended_recording or skipped
        self.release()
        candidates = self._candidates(retry_key)
        for key, selected, identity in candidates:
            if key in self._remaining:
                self._remaining.remove(key)
            # Validate the chosen resource at the actual load boundary, while
            # unchanged playback follows the Pipeline's published asset view.
            identity = self._identity(identity[0])
            view = self.pipeline._publish_asset_view(key)
            published_identity = view.get("media_identity")
            if not identity or not self.pipeline._song_availability(self.pipeline._asset(key))["preparation_complete"]:
                continue
            if not await self._is_video(published_identity):
                continue
            if self.pipeline._closed or self.pipeline.queue.snapshot()["current"] is not None:
                return None
            try:
                gain = await self.pipeline._normalization_gain(identity[0])
                if self.pipeline._closed or self.pipeline.queue.snapshot()["current"] is not None:
                    return None
                if not self.pipeline._song_availability(self.pipeline._asset(key))["preparation_complete"]:
                    continue
                await self.pipeline._player_call(self.pipeline.player.load, identity[0], identity[0], None,
                    paused=self.paused, vocal_mode="original", volume=self._volume,
                    pitch_semitones=0, sync_offset_ms=0,
                    normalization_gain_db=gain)
            except (OSError, ValueError, RuntimeError):
                continue
            if self.pipeline._closed:
                return None
            metadata = selected.get("metadata") or {}
            fields = ("artist", "artists", "album", "uploader", "thumbnail_url", "duration_ms", "source_url",
                      "video_id", "subitem_id")
            self._current = {name: selected.get(name) or metadata.get(name) for name in fields}
            self._current.update(id=None, asset_key=key, playback_id=secrets.token_urlsafe(18),
                                 title=selected.get("title") or metadata.get("title") or "已缓存 MV",
                                 source=selected["provider"], provider=selected["provider"], media_kind="video")
            self._media_path = identity[0]
            self._loaded_identity = published_identity
            self._last_key = key
            self.pipeline.loaded_item = self.pipeline.loaded_assets = None
            self.pipeline.loaded_media_path = self.pipeline.loaded_instrumental_path = identity[0]
            self.pipeline.loaded_subtitle_path = None
            self.pipeline.loaded_subtitle_viewport_aspect = None
            await self._refresh_subtitles()
            self.pipeline.player_state = await self.pipeline._player_call(self.pipeline.player.state)
            return self.current
        if previous:
            await self.pipeline._player_call(self.pipeline.player.stop)
            self.pipeline.loaded_media_path = self.pipeline.loaded_instrumental_path = self.pipeline.loaded_subtitle_path = None
            self.pipeline.player_state = await self.pipeline._player_call(self.pipeline.player.state)
        return None

    async def control(self, action: str, volume: float | None = None, position_s: float | None = None) -> dict | None:
        if action not in {"pause", "resume", "skip", "volume", "seek"}:
            raise ValueError("Unsupported idle playback control")
        if self.pipeline._closed or self.pipeline.queue.snapshot()["current"] is not None:
            return None
        if action in {"pause", "resume"}:
            self._set_paused(action == "pause")
            if self._current:
                try:
                    await self.pipeline._player_call(self.pipeline.player.pause, self.paused)
                except (RuntimeError, OSError):
                    pass
        elif action == "volume":
            if type(volume) not in (int, float) or not math.isfinite(volume) or not 0 <= volume <= 130:
                raise ValueError("Idle volume must be between 0 and 130")
            if self._current is None:
                return None
            self._volume = volume
            await self.pipeline._player_call(self.pipeline.player.set_volume, volume)
        elif action == "seek":
            if not self._current or self._current["media_kind"] != "recording":
                raise ValueError("Only a played recording can seek while idle")
            if type(position_s) not in (int, float) or not math.isfinite(position_s) or position_s < 0:
                raise ValueError("Seek position must be a finite non-negative number")
            await self.pipeline._player_call(self.pipeline.player.seek, position_s)
        else:
            if self._current and self._current["media_kind"] == "recording":
                self._recording = None  # The next tick hands the player back.
            elif self._current:
                # Without a loadable replacement, the skipped MV must still stop.
                self.release()
                return await self.tick(skipped=True)
        return await self.tick()
