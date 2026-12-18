"""Persistent song lists and exact-recording requeue, independent of media files."""

from __future__ import annotations

from contextlib import contextmanager
import asyncio
import json
from pathlib import Path
import secrets
import time

from karoki.pipeline import asset_key, song_version


class LibraryError(ValueError):
    """A safe, user-facing library error."""


class LibraryBusy(LibraryError):
    """A temporary limit on concurrent library operations."""


class SongLibrary:
    def __init__(self, pipeline, root: Path | None = None):
        from karoki.pipeline import ROOT
        self.pipeline = pipeline
        self.db = pipeline.db
        self.root = root or ROOT
        self._legacy_requests = {}  # (request ID, av key) -> the BV recording key its lookup proved
        self._url_slots = asyncio.Semaphore(2)
        self._playlist_imports_running = 0
        self._playlist_previews = {}
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS playlists (
                id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, created_at_ns INTEGER NOT NULL,
                import_token TEXT
            );
            CREATE TABLE IF NOT EXISTS playlist_songs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, playlist_id INTEGER NOT NULL,
                asset_key TEXT NOT NULL, selected TEXT NOT NULL, position INTEGER NOT NULL DEFAULT 0,
                UNIQUE(playlist_id,asset_key)
            );
        """)
        if "import_token" not in {row[1] for row in self.db.execute("PRAGMA table_info(playlists)")}:
            self.db.execute("ALTER TABLE playlists ADD COLUMN import_token TEXT")
        self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS playlists_by_import_token ON playlists(import_token) "
                        "WHERE import_token IS NOT NULL")
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(playlist_songs)")}
        if "position" not in columns:
            with self._transaction():
                self.db.execute("ALTER TABLE playlist_songs ADD COLUMN position INTEGER NOT NULL DEFAULT 0")
                self.db.execute("UPDATE playlist_songs SET position=id")

    @contextmanager
    def _transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def annotate_search(self, document):
        for result in document.get("results", []):
            key = asset_key(result)
            result["asset_key"] = key
            row = self.db.execute("SELECT * FROM assets WHERE key=?", (key,)).fetchone()
            result.update(self.pipeline._song_availability(dict(row) if row else None))
            result["version_kind"] = song_version(result)
        return document

    def annotate_state(self, document):
        keys = {row[0]: row[1] for row in self.db.execute("SELECT queue_id,asset_key FROM item_assets")}
        for item in document.get("items", []):
            item["asset_key"] = keys.get(item["id"])
        availability = dict(document.get("song_availability", {}))
        for row in self.db.execute("SELECT * FROM assets"):
            if row["key"] not in availability:
                availability[row["key"]] = self.pipeline._song_availability(dict(row))
        document["song_availability"] = availability
        idle = document.get("idle_preview")
        if idle:
            row = self.db.execute("SELECT selected FROM assets WHERE key=?", (idle["asset_key"],)).fetchone()
            if row:
                idle["version_kind"] = song_version(json.loads(row["selected"]))
        return document

    def _public_song(self, row):
        selected = json.loads(row["selected"])
        asset_row = self.db.execute("SELECT * FROM assets WHERE key=?", (row["asset_key"],)).fetchone()
        asset = dict(asset_row) if asset_row else None
        if asset:
            live = json.loads(asset["selected"])
            selected = {**selected, **live, "metadata": {**selected.get("metadata", {}), **live.get("metadata", {})}}
        metadata = selected.get("metadata", {})
        fields = ("title", "provider", "video_id", "subitem_id", "source_url", "artist", "artists", "album",
                  "uploader", "thumbnail_url", "duration_ms", "version_kind", "media_kind", "music_video_type", "instrumental_hint")
        song = {name: selected.get(name) or metadata.get(name) for name in fields}
        song.update(id=row["id"], asset_key=row["asset_key"])
        song.update(self.pipeline._song_availability(asset), version_kind=song_version(selected))
        return song

    def state(self):
        lists = []
        for row in self.db.execute("SELECT * FROM playlists ORDER BY id"):
            songs = [self._public_song(song) for song in self.db.execute(
                "SELECT * FROM playlist_songs WHERE playlist_id=? ORDER BY position,id", (row["id"],))]
            lists.append({"id": row["id"], "name": row["name"], "songs": songs})
        history = self._history_rows()
        if history:
            lists.append({"id": "history", "name": "唱过的歌", "system": True,
                          "songs": [self._public_song(row) for row in history]})
        return {"playlists": lists}

    def _history_rows(self):
        return self.db.execute("""SELECT h.id,h.asset_key,a.selected FROM play_history h
            JOIN assets a ON a.key=h.asset_key ORDER BY h.last_played DESC""").fetchall()

    def remove_history(self, song_id):
        if not self.db.execute("DELETE FROM play_history WHERE id=?", (song_id,)).rowcount:
            raise KeyError("History song not found")
        return self.state()

    async def enqueue_history(self, request_id, song_id=None):
        rows = self._history_rows()
        if song_id is not None:
            selected = next((row for row in rows if row['id'] == song_id), None)
            if selected is None:
                raise KeyError("History song not found")
            return await self._enqueue(json.loads(selected['selected']), request_id)
        return await self._enqueue_many(rows, lambda row: f"{request_id}:history:s{row['id']}")

    def _playlist(self, playlist_id):
        row = self.db.execute("SELECT * FROM playlists WHERE id=?", (playlist_id,)).fetchone()
        if row is None:
            raise KeyError("Playlist not found")
        return row

    def create(self, name):
        name = name.strip()
        if not name or len(name) > 80:
            raise LibraryError("歌单名称需要 1–80 个字符。")
        self.db.execute("INSERT INTO playlists(name,created_at_ns) VALUES (?,?)", (name, time.time_ns()))
        return self.state()

    async def preview_import(self, url):
        from karoki.playlist_import import read_shared_playlist

        # A closed dialog may leave its network worker finishing in the background.
        if self._playlist_imports_running >= 2:
            raise LibraryError("正在读取另一张歌单，请稍后重试。")
        self._playlist_imports_running += 1
        try:
            preview = await self.pipeline._worker_call(read_shared_playlist, url)
        except ValueError as error:
            raise LibraryError(str(error)) from None
        finally:
            self._playlist_imports_running -= 1

        now = time.monotonic()
        self._playlist_previews = {key: value for key, value in self._playlist_previews.items() if value[0] > now}
        if len(self._playlist_previews) >= 16:
            self._playlist_previews.pop(next(iter(self._playlist_previews)))
        token = secrets.token_urlsafe(24)
        self._playlist_previews[token] = (now + 900, preview)
        return {"import_token": token, "provider": preview.provider, "name": preview.name, "entries": preview.entries,
                "song_count": len(preview.songs), "truncated": preview.truncated, "missing_count": preview.missing_count}

    def save_import(self, token):
        from scripts.probe_sources import run_id

        with self._transaction():
            saved = self.db.execute("SELECT id FROM playlists WHERE import_token=?", (token,)).fetchone()
            if saved:
                playlist_id = saved["id"]
            else:
                record = self._playlist_previews.get(token)
                if not record or record[0] <= time.monotonic():
                    raise LibraryError("歌单预览已过期，请重新预览。")
                _, preview = record
                if not preview.songs:
                    raise LibraryError("这张歌单没有可导入的视频。")
                # Preparation restores a native report on first use. Save the receipt with the list itself.
                search_id = run_id("search")
                playlist_id = self.db.execute("INSERT INTO playlists(name,created_at_ns,import_token) VALUES (?,?,?)",
                                              (preview.name, time.time_ns(), token)).lastrowid
                self.db.executemany("INSERT INTO playlist_songs(playlist_id,asset_key,selected,position) VALUES (?,?,?,?)",
                                   ((playlist_id, asset_key(song), json.dumps(dict(song, search_id=search_id, _index=1)), position)
                                    for position, song in enumerate(preview.songs)))
        self._playlist_previews.pop(token, None)
        return {**self.state(), "imported_playlist_id": playlist_id}

    def delete(self, playlist_id):
        self._playlist(playlist_id)
        self.db.execute("DELETE FROM playlist_songs WHERE playlist_id=?", (playlist_id,))
        self.db.execute("DELETE FROM playlists WHERE id=?", (playlist_id,))
        return self.state()

    def _selected_queue(self, item_id):
        row = self.db.execute("""SELECT a.selected FROM assets a JOIN item_assets i ON a.key=i.asset_key
                              WHERE i.queue_id=?""", (item_id,)).fetchone()
        if row is None:
            raise KeyError("Song not found")
        return json.loads(row[0])

    def add(self, playlist_id, *, result_token=None, queue_item_id=None, history_id=None):
        self._playlist(playlist_id)
        if sum(value is not None for value in (result_token, queue_item_id, history_id)) != 1:
            raise LibraryError("请选择一首歌曲。")
        if result_token is not None:
            row = self.db.execute("SELECT payload FROM search_results WHERE token=?", (result_token,)).fetchone()
            if row is None:
                raise LibraryError("搜索结果已失效，请重新搜索。")
            selected = json.loads(row[0])
        elif history_id is not None:
            row = next((row for row in self._history_rows() if row["id"] == history_id), None)
            if row is None:
                raise KeyError("History song not found")
            selected = json.loads(row["selected"])
        else:
            selected = self._selected_queue(queue_item_id)
        if not self.pipeline._search_result_allowed(selected):
            raise LibraryError("请从当前视频搜索结果加入歌单。")
        self.db.execute("""INSERT INTO playlist_songs(playlist_id,asset_key,selected,position)
                           VALUES (?,?,?,(SELECT COALESCE(MAX(position),-1)+1 FROM playlist_songs WHERE playlist_id=?))
                           ON CONFLICT(playlist_id,asset_key) DO NOTHING""",
                        (playlist_id, asset_key(selected), json.dumps(selected), playlist_id))
        return self.state()

    def remove(self, playlist_id, song_id):
        self._playlist(playlist_id)
        row = self.db.execute("SELECT id FROM playlist_songs WHERE id=? AND playlist_id=?", (song_id, playlist_id)).fetchone()
        if row is None:
            raise KeyError("Playlist song not found")
        self.db.execute("DELETE FROM playlist_songs WHERE id=? AND playlist_id=?", (song_id, playlist_id))
        return self.state()

    def reorder(self, playlist_id, song_ids):
        with self._transaction():
            self._playlist(playlist_id)
            existing = {row[0] for row in self.db.execute(
                "SELECT id FROM playlist_songs WHERE playlist_id=?", (playlist_id,))}
            if len(song_ids) != len(existing) or set(song_ids) != existing:
                raise LibraryError("歌单内容已变化，请刷新后重新排序。")
            self.db.executemany("UPDATE playlist_songs SET position=? WHERE id=? AND playlist_id=?",
                                ((position, song_id, playlist_id) for position, song_id in enumerate(song_ids)))
        return self.state()

    def _existing_request(self, request_id, recording_key):
        existing = self.db.execute("""SELECT q.id,a.asset_key FROM queue_items q
                                  LEFT JOIN item_assets a ON a.queue_id=q.id WHERE q.request_id=?""",
                                   (request_id,)).fetchone()
        if existing and existing[1] != recording_key:
            raise LibraryError("这次请求已用于另一首歌曲，请重新操作。")
        return existing[0] if existing else None

    async def _enqueue(self, selected, request_id):
        existing = self._existing_request(request_id, asset_key(selected))
        if existing is not None:
            return await self.pipeline._public_item(existing)
        token = secrets.token_urlsafe(18)
        self.db.execute("INSERT INTO search_results(token,payload) VALUES (?,?)", (token, json.dumps(selected)))
        return await self.pipeline.enqueue(token, request_id)

    async def _enqueue_many(self, rows, request_id):
        items, skipped = [], []
        for row in rows:
            selected = json.loads(row["selected"])
            if not self.pipeline._search_result_allowed(selected):
                # Retired discovery results can remain in historical lists.
                # They must not abort valid requests after partially enqueuing a list.
                skipped.append({"id": row["id"], "title": selected.get("title"), "reason": "disabled_source_result"})
            else:
                items.append(await self._enqueue(selected, request_id(row)))
            # Enqueueing cached songs may perform no asynchronous I/O. Keep
            # playback controls and state polling responsive throughout a batch.
            await asyncio.sleep(0)
        return {"items": items, "skipped": skipped}

    async def requeue(self, item_id, request_id):
        return await self._enqueue(self._selected_queue(item_id), request_id)

    async def enqueue_idle(self, request_id, recording_key):
        """Bind a new request to the displayed idle MV; retries keep their song."""
        async with self.pipeline.play_lock:
            existing = self._existing_request(request_id, recording_key)
            if existing is not None:
                return await self.pipeline._public_item(existing)
            preview = self.pipeline.idle_playback.current
            if (self.pipeline.queue.snapshot()["current"] is not None or not preview
                    or preview["asset_key"] != recording_key):
                raise LibraryError("这首自动播放的 MV 已更换，请重新点“唱这首”。")
            row = self.db.execute("SELECT selected,media_path FROM assets WHERE key=?", (recording_key,)).fetchone()
            try:
                media = Path(row["media_path"]).resolve() if row else None
                usable = (media and media.is_relative_to(self.root.resolve() / "data/media")
                          and media.is_file() and media.stat().st_size > 0
                          and media == Path(self.pipeline.loaded_media_path).resolve())
            except (OSError, TypeError, ValueError):
                usable = False
            if not usable:
                raise LibraryError("这首 MV 的缓存已不可用，请等自动播放更换歌曲。")
            selected = json.loads(row["selected"])
            if asset_key(selected) != recording_key:
                raise LibraryError("这首自动播放的 MV 已更换，请重新点“唱这首”。")
            return await self._enqueue(selected, request_id)

    async def enqueue_song(self, playlist_id, song_id, request_id):
        self._playlist(playlist_id)
        row = self.db.execute("SELECT selected FROM playlist_songs WHERE id=? AND playlist_id=?", (song_id, playlist_id)).fetchone()
        if row is None:
            raise KeyError("Playlist song not found")
        return await self._enqueue(json.loads(row[0]), request_id)

    async def enqueue_playlist(self, playlist_id, request_id):
        self._playlist(playlist_id)
        songs = self.db.execute("SELECT id,selected FROM playlist_songs WHERE playlist_id=? ORDER BY position,id", (playlist_id,)).fetchall()
        # Stable entry IDs make a repeated batch request reuse its queue items.
        return await self._enqueue_many(songs, lambda row: f"{request_id}:p{playlist_id}:s{row['id']}")

    async def enqueue_url(self, url, request_id):
        if self._url_slots.locked():
            raise LibraryBusy("正在读取其他视频链接，请稍后重试。")
        async with self._url_slots:
            return await self._enqueue_url(url, request_id)

    async def _enqueue_url(self, url, request_id):
        from karoki.url_sources import parse_url, resolve_url
        try:
            identity = await self.pipeline._worker_call(parse_url, url)
        except (ValueError, RuntimeError, OSError) as error:
            raise LibraryError("无法读取播放地址，请使用 YouTube 或哔哩哔哩的单个视频链接。") from error
        # A legacy Bilibili av link learns its BV recording identity from the metadata lookup;
        # _enqueue checks a repeated request against that identity, which a resent request reuses.
        legacy = identity["provider"] == "bilibili" and identity["video_id"].startswith("av")
        resolved = self._legacy_requests.get((request_id, asset_key(identity))) if legacy else asset_key(identity)
        existing = self._existing_request(request_id, resolved) if resolved else None
        if existing is not None:
            return await self.pipeline._public_item(existing)
        try:
            row = self.db.execute("SELECT selected FROM assets WHERE key=?", (asset_key(identity),)).fetchone()
            selected = json.loads(row[0]) if row else None
            if selected is None or not self.pipeline._search_result_allowed(selected):
                selected = await self.pipeline._worker_call(resolve_url, url, self.root)
                if legacy:
                    self._legacy_requests[request_id, asset_key(identity)] = asset_key(selected)
                    if len(self._legacy_requests) > 256:
                        del self._legacy_requests[next(iter(self._legacy_requests))]
        except (ValueError, RuntimeError, OSError) as error:
            from karoki.url_sources import YOUTUBE_BOT_CHECK_MESSAGE
            if str(error) == YOUTUBE_BOT_CHECK_MESSAGE:
                raise LibraryError(YOUTUBE_BOT_CHECK_MESSAGE) from error
            raise LibraryError("无法读取播放地址，请使用 YouTube 或哔哩哔哩的单个视频链接。") from error
        return await self._enqueue(selected, request_id)
