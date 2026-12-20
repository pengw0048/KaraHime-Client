"""Connect real source probes, local preparation, queue, and one mpv player."""

from __future__ import annotations

import asyncio
import functools
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
import hashlib
import inspect
import json
import logging
import math
import os
from pathlib import Path
import random
import re
import secrets
import shutil
import signal
import sqlite3
import sys
import tempfile
import threading
import time
import uuid
from typing import get_args

from karoki.learning import CountMode
from karoki.recording_session import SONG_CHANGED_NOTICE

from karoki.player import MPV, MpvPlayer
from karoki.queue import KaraokeQueue
from karoki.url_sources import YOUTUBE_BOT_CHECK_MESSAGE
from karoki.audio_cache import VOCALS_OPUS

ROOT = Path(__file__).resolve().parents[1]
SUMMARY_S = 8.0  # seconds the scoring summary shows before the next song
JAPANESE_DISPLAYS = (("original", "原文"), ("ruby", "汉字注音"), ("hiragana", "平假名"),
                    ("romaji", "罗马音"), ("romaji_original", "罗马音＋原文"))
SEARCH_SOURCES = (("youtube", "YouTube"), ("bilibili", "哔哩哔哩"), ("youtube_music", "YouTube Music"))
# Phones share one provider search at a time (each up to 65 s). A search still waiting for its turn after
# this long answers busy, so the phone hears it before the controller's own request deadline.
SEARCH_QUEUE_WAIT_S = 45
SUBTITLE_RENDER_FAILED = "字幕样式无法应用，使用默认样式"
DOWNLOAD_CHOICES = (("360", "360p"), ("480", "480p"), ("720", "720p"),
                    ("1080", "1080p"), ("best", "最高可用"))
DOWNLOAD_ERRORS = {"HTTP_403": "下载被拒绝，请重试或选择其他版本。",
                   "TIMEOUT": "下载超过时间限制，请重试。", "STALL": "下载长时间没有进展，请重试。",
                   "NETWORK": "下载连接中断，请重试。", "BOT_CHECK": YOUTUBE_BOT_CHECK_MESSAGE}
CLOUD_ERRORS = {"UNAVAILABLE": "云端服务暂时不可用，请稍后重试。", "SIGNED_OUT": "请在主机上用邮箱登录。",
                "NOT_ENTITLED": "请在主机上登录并开通试用或订阅。",
                # The service's own words for a song it will not prepare.
                "audio_too_long": "这首歌超过 10 分钟，无法准备。", "audio_too_large": "这首歌的音频太大，无法准备。",
                "audio_unreadable": "这个版本的音频无法读取，请选择其他版本。",
                "rate_limited": "准备的歌曲太多，请稍后再试。", "upload_refused": "上传失败，请重试。",
                "download_refused": "下载结果失败，请重试。", "job_timeout": "云端处理超时，请重试。",
                "daily_limit": "今天准备的歌曲已达上限，请明天再试。",
                # The Mac could not reach the service, or a file did not arrive whole.
                **dict.fromkeys(("service_unreachable", "upload_failed", "download_failed"),
                                "无法连接云端服务，请检查网络后重试。"),
                # The job ran and did not finish this song.
                **dict.fromkeys(("job_failed", "pack_malformed", "upload_missing", "upload_hash_mismatch"),
                                "这首歌准备失败，请重试或选择其他版本。")}
# What the queue shows while the song's job runs.
CLOUD_STAGES = {"waiting": "正在重新连接", "upload": "正在上传", "starting": "等待云端处理",
                "running": "云端准备中", "waiting_download": "等待下载结果", "download": "正在下载结果"}


def cloud_step(stage, fraction):
    """Whole-song milestones. File transfers advance only within their own intervals."""
    label = CLOUD_STAGES.get(stage, "云端处理中")
    if stage == "upload":
        return label, 20 + int(5 * (fraction or 0))
    if stage in ("waiting_download", "download"):
        return label, 90 + int(9 * (fraction or 0))
    if stage == "running":
        percent = round(100 * fraction) if fraction else 25
        if percent >= 88:
            label = "正在保存结果"
        elif percent >= 80:
            label = "生成评分与学唱乐谱"
        elif percent >= 60:
            label = "对齐歌词与分析音高"
        elif percent >= 27:
            label = "正在分离人声"
        elif percent == 26:
            label = "读取云端音频"
        return label, percent
    return label, 25 if stage == "starting" else 0


# The queue shows only failure reasons the user can act on.
QUEUE_ERROR_HINTS = frozenset((*(DOWNLOAD_ERRORS[code] for code in ("TIMEOUT", "STALL", "NETWORK", "BOT_CHECK")),
                               *CLOUD_ERRORS.values()))


_LYRIC_DOCUMENTS = OrderedDict()
_LYRIC_DOCUMENTS_LOCK = threading.RLock()


def _durable_progress(progress):
    return {stage: {"state": value["state"]} for stage, value in progress.items()}


def _read_lyrics(path) -> dict:
    local = Path(path).resolve()
    with _LYRIC_DOCUMENTS_LOCK:
        try:
            stat = local.stat()
            # ctime and inode also detect rewrites/replacements that preserve mtime.
            identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            cached = _LYRIC_DOCUMENTS.get(local)
            if cached is not None and cached[0] == identity:
                return cached[1]
            document = json.loads(local.read_text())
        except (OSError, ValueError):
            _LYRIC_DOCUMENTS.pop(local, None)
            raise
        # Keep only recently shown documents; views hold summaries, not full documents.
        _LYRIC_DOCUMENTS[local] = (identity, document)
        _LYRIC_DOCUMENTS.move_to_end(local)
        while len(_LYRIC_DOCUMENTS) > 8:
            _LYRIC_DOCUMENTS.popitem(last=False)
        return document


def _retain_lyric_documents(root, paths) -> None:
    root = Path(root).resolve()
    retained = {Path(path).resolve() for path in paths if path}
    with _LYRIC_DOCUMENTS_LOCK:
        for path in list(_LYRIC_DOCUMENTS):
            if path.is_relative_to(root) and (path not in retained or not path.is_file()):
                del _LYRIC_DOCUMENTS[path]


class SearchBusy(RuntimeError):
    """Other phones' searches held the host's one search slot for SEARCH_QUEUE_WAIT_S."""


def asset_key(item: dict) -> str:
    provider = "youtube" if item["provider"] == "youtube_music" else item["provider"]
    return ":".join((provider, item["video_id"], item.get("subitem_id") or "single"))


def song_version(selected: dict) -> str:
    """Recover the search version label for previously saved recordings."""
    from karoki.search_ranking import version_kind
    metadata = {**selected.get("metadata", {}), **selected}
    marked = metadata.get("version_kind") or version_kind(metadata.get("title") or "")
    if marked in ("other", "original") and (metadata.get("media_kind") == "audio"
            or metadata.get("music_video_type") == "MUSIC_VIDEO_TYPE_OMV"):
        return "original"
    return marked


class Pipeline:
    def __init__(self, base_url: str, room_token: str | None = None, *, headless: bool = False):
        from karoki.policy_client import policy_from_environment
        self.policy = policy_from_environment()
        directory = ROOT / "data/controller"
        directory.mkdir(parents=True, exist_ok=True)
        database = directory / "queue.sqlite"
        first_run = not database.exists()
        self.queue = KaraokeQueue(database)
        self.db = sqlite3.connect(database, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS search_results (
                token TEXT PRIMARY KEY, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS assets (
                key TEXT PRIMARY KEY, selected TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'queued', stage TEXT NOT NULL DEFAULT '等待准备',
                media_path TEXT, instrumental_path TEXT, lyrics_path TEXT, ass_path TEXT,
                lyrics_status TEXT, last_error TEXT
            );
            CREATE TABLE IF NOT EXISTS item_assets (
                queue_id INTEGER PRIMARY KEY, asset_key TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS item_assets_by_asset ON item_assets(asset_key);
            CREATE TABLE IF NOT EXISTS control_requests (
                request_id TEXT PRIMARY KEY, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS presentation_settings (
                id INTEGER PRIMARY KEY CHECK(id = 1), mode TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS audio_settings (
                id INTEGER PRIMARY KEY CHECK(id = 1), sync_offset_ms INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS pitch_preferences (
                queue_id INTEGER PRIMARY KEY, semitones INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS subtitle_settings (
                id INTEGER PRIMARY KEY CHECK(id = 1), payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cache_settings (
                id INTEGER PRIMARY KEY CHECK(id = 1), max_gb INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS search_settings (
                id INTEGER PRIMARY KEY CHECK(id = 1), payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS download_settings (
                id INTEGER PRIMARY KEY CHECK(id = 1), payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scoring_settings (
                id INTEGER PRIMARY KEY CHECK(id = 1), enabled INTEGER NOT NULL, offset_ms INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS learn_settings (
                id INTEGER PRIMARY KEY CHECK(id = 1), payload TEXT NOT NULL
            );
        """)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(assets)")}
        if "progress" not in columns:
            self.db.execute("ALTER TABLE assets ADD COLUMN progress TEXT NOT NULL DEFAULT '{}'")
        if "lyrics_source_identity" not in columns:
            self.db.execute("ALTER TABLE assets ADD COLUMN lyrics_source_identity TEXT")
        if "concurrency" not in {row[1] for row in self.db.execute("PRAGMA table_info(download_settings)")}:
            self.db.execute("ALTER TABLE download_settings ADD COLUMN concurrency INTEGER NOT NULL DEFAULT 1")
        # Songs are prepared by the cloud job; the local separation tables are gone.
        for table in ("separation_settings", "accompaniment_candidates", "accompaniment_choices"):
            self.db.execute(f"DROP TABLE IF EXISTS {table}")
        self.player = MpvPlayer(headless=headless)
        configure_controller = getattr(self.player, "configure_controller", None)
        if configure_controller:
            configure_controller(base_url)
        # Existing installations without a saved row used separate windows.
        if first_run:
            self.db.execute("INSERT OR IGNORE INTO presentation_settings VALUES (1, 'split')")
        saved_presentation = self.db.execute("SELECT mode FROM presentation_settings WHERE id=1").fetchone()
        self.presentation_mode = saved_presentation[0] if saved_presentation and saved_presentation[0] in {"separate", "split"} else "separate"
        set_presentation = getattr(self.player, "set_presentation", None)
        if set_presentation:
            set_presentation(self.presentation_mode)
        self.join_url = base_url.rstrip("/") + "/"
        self.search_lock = asyncio.Lock()
        self.play_lock = asyncio.Lock()
        self._learn_lock = asyncio.Lock()
        self._active_downloads = {provider: 0 for provider, _ in SEARCH_SOURCES}
        self._download_waiters = {provider: set() for provider, _ in SEARCH_SOURCES}
        self._preparations_changed = asyncio.Event()
        self._extract_slot = asyncio.Lock()
        self._lyric_waiters = set()
        self._lyric_slot = asyncio.Lock()
        self._extract_waiters = set()
        self._result_slot = asyncio.Lock()
        self._result_waiters = set()
        self._upload_slot = asyncio.Lock()
        self._compute_slot = asyncio.Lock()
        self._compute_waiters = set()
        self._cloud_jobs = set()
        # The version the service makes results at, read once after start; None when it did not answer.
        self._result_version = None
        self._session_results = set()  # result directories installed since start: never outdated in this session
        self._normalization_slot = asyncio.Semaphore(1)
        self._upload_waiters = set()
        self.tasks = {}
        self._progress = {}
        self._song_percent = {}
        self._asset_views = {}
        self._shown_lyrics = None
        self._history_item = None
        self._control_requests = {}
        self._pending_preparations = set()
        self._preparation_failures = {}
        self._lyrics_retries = set()
        self._player_calls = set()
        self._worker_calls = set()
        self._process_calls = set()
        from karoki.preparation_process import ResidentPreparationProcess
        self._lyrics_process = ResidentPreparationProcess(ROOT)
        self._presentation_process = ResidentPreparationProcess(ROOT)
        self._version_watch = None
        self._native_player_lock = threading.RLock()
        # Searches and downloads fill the default thread pool; pause and skip must not wait behind them.
        self._player_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="karahime-player")
        self.driver = None
        self.route_driver = None
        self.player_state = {"status": "idle", "vocal_mode": "instrumental", "lyrics_visible": True}
        self.loaded_item = None
        self.scoring = None  # ScoringSession of the loaded song while scoring is on
        self._scoring_task = self._scoring_clock_task = None
        self._scoring_unavailable = None  # (item id, lyrics source) whose notes could not be written
        # (item id, lyrics source, monotonic time) before which a failed notes load waits
        self._scoring_retry = None
        self._failed_subtitle_renders = set()  # renders that failed for the loaded song; not repeated every tick
        self._summary = None  # scoring summary shown after a song ends on its own
        self.learning = None  # learn mode state for the current song
        self.loaded_assets = None
        self.loaded_lyrics_allowed = None  # allow_without_lyrics of the loaded song when its subtitles were chosen
        self.loaded_media_path = None
        self.loaded_instrumental_path = None
        self.loaded_subtitle_path = None
        self.loaded_subtitle_viewport_aspect = None
        self._profile_blocked = set()
        self._active_cache_paths = set()
        self._cache_ready = asyncio.Event()
        self._cache_ready.set()
        self._cache_inventory = None
        self._cache_inventory_lock = asyncio.Lock()
        self._cache_resource_revision = 0
        self._cache_inventory_revision = None
        self._cache_last_sweep = 0.0
        self._hud_signature = None
        self._hud_last_shown = 0.0
        self._idle_prompt_signature = None
        from karoki.cache import CacheManager
        self.cache = CacheManager(ROOT)
        self._closed = False
        self.microphone = None
        self.recording_session = None
        self._prune_runtime_records()
        self._import_probe_assets()
        self.db.execute("CREATE TABLE IF NOT EXISTS lyric_preferences (queue_id INTEGER PRIMARY KEY, backend TEXT NOT NULL)")
        # Product inference is fixed; legacy experimental choices cannot survive an upgrade.
        self.db.execute("DELETE FROM lyric_preferences")
        self.db.execute("CREATE TABLE IF NOT EXISTS japanese_preferences (queue_id INTEGER PRIMARY KEY, display_mode TEXT NOT NULL)")
        # The playback-screen setting was removed; people move the player window themselves.
        self.db.execute("DROP TABLE IF EXISTS display_settings")
        self.db.execute("CREATE TABLE IF NOT EXISTS japanese_settings (id INTEGER PRIMARY KEY CHECK(id=1), display_mode TEXT NOT NULL)")
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='play_history'").fetchone():
            self.db.execute("""CREATE TABLE play_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT, asset_key TEXT NOT NULL UNIQUE, last_played INTEGER NOT NULL)""")
            # Carry started plays over from queue rows before those rows are pruned below.
            hidden = "NOT EXISTS (SELECT 1 FROM hidden_history_items h WHERE h.queue_id=q.id)" if self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hidden_history_items'").fetchone() else "1"
            self.db.execute(f"""INSERT INTO play_history(asset_key,last_played)
                SELECT i.asset_key,MAX(q.id) FROM queue_items q JOIN item_assets i ON i.queue_id=q.id
                WHERE q.status IN ('playing','finished','skipped') AND {hidden}
                GROUP BY i.asset_key ORDER BY MAX(q.id)""")
            self.db.execute("DROP TABLE IF EXISTS hidden_history_items")
        # Finished, skipped and cancelled rows have no reader once history is recorded.
        # The newest row stays so SQLite never hands its ID to a new song that an old page may still target.
        self.db.execute("""DELETE FROM queue_items WHERE status NOT IN ('queued','playing')
            AND id < (SELECT MAX(id) FROM queue_items)""")
        for table in ("item_assets", "pitch_preferences", "lyric_preferences", "japanese_preferences"):
            self.db.execute(f"DELETE FROM {table} WHERE queue_id NOT IN (SELECT id FROM queue_items)")
        from karoki.idle_playback import IdlePlayback
        self.idle_playback = IdlePlayback(self, ROOT)
        for row in self.db.execute("SELECT * FROM assets").fetchall():
            self._publish_asset_view(row["key"], dict(row))

    def _prune_runtime_records(self, max_age_s: float = 14 * 86400) -> None:
        """Drop per-session tokens and old run reports that no cached song still needs."""
        # Search tokens and control request IDs only deduplicate within one controller session.
        self.db.execute("DELETE FROM search_results")
        self.db.execute("DELETE FROM control_requests")
        cutoff = time.time() - max_age_s
        # Saved playlist songs keep a search result whose report a later download still reads.
        tables = ["assets"] + (["playlist_songs"] if self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='playlist_songs'").fetchone() else [])
        referenced = {json.loads(row[0]).get("search_id") for table in tables
                      for row in self.db.execute(f"SELECT selected FROM {table}")}
        for path in (ROOT / "data/probes").glob("search-*"):
            run = re.match(r"search-\d{8}T\d{6}Z-[0-9a-f]{8}", path.name)
            try:
                if run and run[0] not in referenced and path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                pass
        # Worker logs and command/preparation failure logs share this directory.
        for path in (ROOT / "data/controller/logs").glob("*.log"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                pass

    def _restore_search_report(self, key: str, selected: dict) -> None:
        """Republish a lost run report as a one-result report from the saved result, as a URL import does."""
        identifier = selected.get("search_id")
        if not re.fullmatch(r"search-\d{8}T\d{6}Z-[0-9a-f]{8}", str(identifier)) or (
                ROOT / "data/probes" / f"{identifier}.json").is_file():
            return
        from scripts.probe_sources import run_id, timestamp
        identifier, provider = run_id("search"), selected["provider"]
        result = dict(selected, search_id=identifier, _index=1)
        report = {"schema_version": 1, "run_id": identifier, "created_at": timestamp(),
                  "query": selected.get("source_url"), "language": None, "origin": "restored",
                  "providers": {provider: {"provider": provider, "status": "PASS", "results": [result]}}}
        directory = ROOT / "data/probes"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{identifier}.json"
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(target)
        selected.update(search_id=identifier, _index=1)
        self.db.execute("UPDATE assets SET selected=? WHERE key=?", (json.dumps(selected), key))

    def _import_probe_assets(self) -> None:
        """Reuse recorded, fully validated local probe assets without faking jobs."""
        for path in (ROOT / "data/probes").glob("media-*.json"):
            try:
                report = json.loads(path.read_text())
                if report.get("full_media", {}).get("status") != "PASS":
                    continue
                selected = report["selected_result"]
                source_search = ROOT / "data/probes" / (selected["search_id"] + ".json")
                if not source_search.is_file():
                    continue
                search = json.loads(source_search.read_text())
                results = search["providers"][selected["provider"]]["results"]
                index = next((i for i, item in enumerate(results, 1) if
                              item["video_id"] == selected["video_id"] and
                              item.get("subitem_id") == selected.get("subitem_id")), None)
                if index is None:
                    continue
                selected["_index"] = index
                selected["language"] = search.get("language")
                selected["metadata"] = report.get("metadata", {})
                media = ROOT / report["full_media"]["path"]
                if not media.is_file():
                    continue
                self.db.execute("INSERT OR IGNORE INTO assets (key,selected,media_path) VALUES (?,?,?)",
                                (asset_key(selected), json.dumps(selected), str(media)))
                existing = self._asset(asset_key(selected))
                if not existing["media_path"] or not Path(existing["media_path"]).is_file():
                    self.db.execute("""UPDATE assets SET selected=?,media_path=?,instrumental_path=NULL,
                        lyrics_path=NULL,ass_path=NULL,lyrics_status=NULL,lyrics_source_identity=NULL,state='queued',stage='等待继续准备',last_error=NULL
                        WHERE key=?""", (json.dumps(selected), str(media), asset_key(selected)))
            except (AttributeError, KeyError, OSError, TypeError, ValueError):
                # An unreadable report must not stop the controller from starting.
                continue
        for path in sorted((ROOT / "data/probes").glob("transcription-*.json")):
            try:
                report = json.loads(path.read_text())
                result = report["result"]
                document_path = Path(result["path"])
                document = json.loads(document_path.read_text())
                ass = result.get("ass_path")
                from karoki.lyrics import has_reference_text
                if not has_reference_text(document):
                    continue
                if document.get("schema_version", 1) < 2 or not ass or not Path(ass).is_file():
                    continue
                status = document["status"]
                assets = self.db.execute("SELECT key,lyrics_path,ass_path FROM assets WHERE media_path=?", (report["media"],)).fetchall()
                for asset in assets:
                    if (asset["lyrics_path"] and Path(asset["lyrics_path"]).is_file()
                            and asset["ass_path"] and Path(asset["ass_path"]).is_file()):
                        continue
                    self.db.execute("""UPDATE assets SET lyrics_path=?,ass_path=?,lyrics_status=?,
                        state=?,stage=?,last_error=NULL WHERE key=?""",
                        (str(document_path), ass, status, "ready" if status == "verified" else "partial",
                         "可以唱", asset["key"]))
            except (KeyError, OSError, ValueError):
                continue

    def _asset(self, key: str) -> dict:
        row = self.db.execute("SELECT * FROM assets WHERE key=?", (key,)).fetchone()
        if row is None:
            raise KeyError("Song asset does not exist")
        asset = dict(row)
        if key in self._preparation_failures:
            asset.update(state="failed", stage="准备失败", last_error=self._preparation_failures[key])
        return asset

    def _update_asset(self, key: str, **fields) -> None:
        allowed = {"state", "stage", "media_path", "instrumental_path", "lyrics_path", "ass_path",
                   "lyrics_status", "lyrics_source_identity", "last_error", "progress"}
        if not set(fields).issubset(allowed):
            raise ValueError("Unknown asset update")
        self.db.execute("UPDATE assets SET " + ",".join(name + "=?" for name in fields) + " WHERE key=?",
                        (*fields.values(), key))
        if "state" in fields:
            self._preparation_failures.pop(key, None)
        if "progress" in fields:
            self._progress.pop(key, None)
        if "lyrics_path" in fields:
            self._retain_lyric_documents()
        resources = {"media_path", "instrumental_path", "lyrics_path", "ass_path", "lyrics_status", "lyrics_source_identity"}
        self._sync_items(key, refresh=bool(resources.intersection(fields)))

    def _asset_progress(self, asset: dict | None) -> dict:
        if asset is None:
            return {}
        live = getattr(self, "_progress", {})
        key = asset.get("key")
        if key in live:
            return dict(live[key])
        progress = json.loads(asset.get("progress") or "{}")
        for value in progress.values():
            # Only live progress can be running; a stored marker is from an interrupted or failed attempt.
            if value.get("state") == "running":
                value["state"] = "failed" if asset.get("state") == "failed" else "pending"
            state = value.get("state", "pending")
            value.setdefault("fraction", 1 if state in ("complete", "completed", "skipped", "review")
                             else 0 if state == "pending" else None)
            value.setdefault("detail", "")
        return progress

    def _publish_asset_view(self, key: str, asset: dict | None = None) -> dict:
        """Validate changed resources once; status readers use this published view."""
        from karoki.karaoke import RENDER_VERSION
        asset = asset or self._asset(key)
        files, identities = {}, {}
        for field in ("media_path", "instrumental_path", "lyrics_path", "ass_path"):
            path = asset[field]
            exists, nonempty, identity = False, False, (path, None)
            try:
                if path and Path(path).is_file():
                    info = Path(path).stat()
                    exists, nonempty = True, info.st_size > 0
                    identity = (path, info.st_mtime_ns, info.st_ctime_ns, info.st_size)
            except OSError:
                pass
            files[field] = {"exists": exists, "nonempty": nonempty}
            identities[field] = identity
        document = self._display_document(asset["lyrics_path"])
        backend_files = {backend: bool(isinstance(result.get("ass_path"), str) and Path(result["ass_path"]).is_file())
                         for backend, result in document.get("alternatives", {}).items()}
        # Views keep a summary only; full documents are read on demand for the song being shown.
        lyrics = {"has_lines": bool(document.get("lines")),
                  "has_text": any(isinstance(line, dict) and isinstance(line.get("text"), str) and line["text"].strip()
                                  for line in document.get("lines", [])),
                  "language": document.get("language"),
                  "availability_reason": document.get("availability_reason")}
        view = {"files": files, "lyrics": lyrics, "backend_files": backend_files,
                "asset_binding": tuple((field, asset.get(field)) for field in (
                    "media_path", "instrumental_path", "lyrics_path", "ass_path", "lyrics_status",
                    "lyrics_source_identity", "selected")),
                "media_identity": identities["media_path"],
                "japanese_variants": {backend: self._japanese_variants(document, backend)
                                      for backend in ("auto", *document.get("alternatives", {}))},
                "source_accompaniment": self._source_accompaniment(asset),
                "profile_matches": self._profile_matches(asset),
                # Scoring reads the written notes even before learn mode fetches the vocals.
                "vocal_pitch": bool(asset["lyrics_path"] and self._has_song_notes(asset)),
                "lyrics_reusable": bool(document and asset["lyrics_path"] and self._lyrics_binding_matches(asset)
                                         and self._saved_lyrics_usable(asset)),
                "signature": tuple(identities[field] for field in ("instrumental_path", "lyrics_path", "ass_path"))
                             + (asset["lyrics_status"], RENDER_VERSION)}
        self._asset_views[key] = view
        return view

    def _asset_view(self, asset: dict | None) -> dict:
        if asset is None:
            return {}
        view = getattr(self, "_asset_views", {}).get(asset["key"], {})
        if any(field in asset.keys() and asset[field] != value
               for field, value in view.get("asset_binding", ())):
            return self._publish_asset_view(asset["key"])
        return view

    def _song_availability(self, asset: dict | None) -> dict:
        view = self._asset_view(asset)
        files = view.get("files", {})
        local = files.get("media_path", {}).get("exists", False)
        complete = False
        if asset:
            unfinished = any(stage.get("state") in ("pending", "running")
                             or name != "lyrics" and stage.get("state") == "failed"
                             for name, stage in self._asset_progress(asset).items())
            complete = bool(asset["state"] in ("ready", "partial") and not unfinished
                            and all(files.get(field, {}).get("nonempty", False)
                                    for field in ("media_path", "instrumental_path"))
                            and not self._preparation_pending(asset["key"], asset)
                            and asset["key"] not in self._profile_blocked
                            and view.get("profile_matches")
                            and view.get("lyrics_reusable"))
        return {"local_available": local, "preparation_complete": complete}

    def _set_progress(self, key: str, stage: str, fraction: float | None = None,
                      detail: str = "", state: str = "running", **unused) -> None:
        stage = {"metadata": "download", "merge": "download", "verify": "download"}.get(stage, stage)
        if stage not in ("download", "separate", "lyrics"):
            return
        if fraction is not None and (not isinstance(fraction, (int, float)) or not math.isfinite(fraction)):
            return
        progress = (dict(self._progress[key]) if key in self._progress
                    else self._asset_progress(self._asset(key)))
        previous = progress.get(stage, {})
        if fraction is None and state == "running" and previous.get("state") == "running":
            fraction = previous.get("fraction")
        progress[stage] = {"state": state, "fraction": max(0, min(1, fraction)) if fraction is not None else None,
                           "detail": detail[:300]}
        if previous.get("state") != state:
            self.db.execute("UPDATE assets SET progress=? WHERE key=?", (json.dumps(_durable_progress(progress)), key))
        self._progress[key] = progress

    def _preparation_pending(self, key: str, asset: dict | None = None) -> bool:
        asset = asset or self._asset(key)
        task = self.tasks.get(key)
        return (key in self._pending_preparations or bool(task and not task.done())
                or asset["state"] in ("queued", "preparing"))

    def _sync_items(self, key: str, *, refresh: bool = True) -> None:
        asset = self._asset(key)
        view = {} if refresh else self._asset_view(asset)
        if refresh or not view:
            view = self._publish_asset_view(key, asset)
        files = view["files"]
        preparing = self._preparation_pending(key, asset)
        lyrics_complete = (asset["lyrics_status"] == "verified" and asset["lyrics_path"] and asset["ass_path"]
                           and view["lyrics"]["has_lines"]
                           and files["ass_path"]["exists"] and not preparing)
        for row in self.db.execute("SELECT i.queue_id,q.status FROM item_assets i JOIN queue_items q ON q.id=i.queue_id WHERE i.asset_key=?", (key,)).fetchall():
            for name, path in (("media", asset["media_path"]), ("instrumental", asset["instrumental_path"]),
                               ("lyrics", asset["lyrics_path"] if lyrics_complete else None)):
                field = {"media": "media_path", "instrumental": "instrumental_path", "lyrics": "lyrics_path"}[name]
                ready = bool(path and files[field]["exists"])
                if name == "instrumental" and row["status"] == "queued" and key in self._profile_blocked:
                    ready = False
                self.queue.set_asset_ready(row[0], name, ready)
            if row["status"] == "queued" and preparing:
                self.queue.allow_without_lyrics(row[0], False)
            elif not preparing and asset["state"] == "partial" and all(
                    files[field]["exists"] for field in ("media_path", "instrumental_path")):
                self.queue.allow_without_lyrics(row[0])

    async def start(self) -> None:
        # Reclaim unused cache before restoring playback or starting writers;
        # persisted current and queued recordings remain protected.
        async with self.play_lock:
            await self._cleanup_cache_locked(refresh_views=False)
        for key in self._ordered_preparation_keys():
            self._sync_items(key, refresh=False)
            if not self._asset_is_current(key):
                self._ensure_profile(key)  # a failed song still waits for its Retry
            else:
                # Verify the restored track first, so a rejected cache is rebuilt
                # with its lyrics instead of realigning lyrics against it.
                asset = self._current_playback_asset(key)
                if asset is None or self._missing_assets(asset) or not self._saved_lyrics_usable(asset):
                    self._schedule(key)
        await self._microphone().restore_output_route()
        await self._open_desktop_player()
        try:
            await self._microphone().restore_enabled_channels()
        except Exception:
            logging.getLogger(__name__).exception("Saved microphone channels could not be re-enabled")
        self.driver = asyncio.create_task(self._drive())
        self.route_driver = asyncio.create_task(self._watch_output_route())
        self._version_watch = asyncio.create_task(self._read_result_version())

    async def _watch_output_route(self) -> None:
        while not self._closed:
            try:
                await self._microphone().restore_output_route()
            except (OSError, ValueError, RuntimeError):
                pass
            await asyncio.sleep(2)

    def _lyrics_document(self, current: dict | None, remember: bool = True) -> tuple[dict, dict | None]:
        if not current:
            return {}, None
        row = self.db.execute("SELECT asset_key FROM item_assets WHERE queue_id=?", (current["id"],)).fetchone()
        if not row:
            return {}, None
        asset = self._asset(row[0])
        view = self._asset_view(asset)
        cached = self._shown_lyrics
        if cached and cached[0] is view:
            return cached[1], asset
        document = self._display_document(asset["lyrics_path"])
        if remember:  # one shown song is remembered; queued songs read theirs each time
            self._shown_lyrics = (view, document)
        return document, asset

    @staticmethod
    def _display_document(path) -> dict:
        from karoki.lyrics import has_reference_text
        from karoki.lyric_language import document_language
        try:
            document = _read_lyrics(path) if path else {}
        except (OSError, ValueError, TypeError):
            return {}
        if not isinstance(document, dict):
            return {}
        lines = document.get("lines", [])
        if not isinstance(lines, list) or any(
                not isinstance(line, dict) or not isinstance(line.get("units", []), list)
                or any(not isinstance(unit, dict) for unit in line.get("units", [])) for line in lines):
            return {}
        if not has_reference_text(document):
            return {"status": "unavailable", "source": {"kind": "none"}, "lines": [],
                    "availability_reason": document.get("availability_reason") or "no_reference_source"}
        # Older comparison caches may contain ASR wording beside a valid
        # reference. Only independently sourced or identical reference text
        # can remain a selectable display backend.
        recorded_alternatives = document.get("alternatives", {})
        if not isinstance(recorded_alternatives, dict):
            return {}
        reference = "".join(line["text"] for line in document["lines"]
                            if isinstance(line, dict) and isinstance(line.get("text"), str))
        alternatives = {}
        for name, result in recorded_alternatives.items():
            if not isinstance(result, dict) or not isinstance(result.get("lines", []), list):
                continue
            text = "".join(line["text"] for line in result.get("lines", [])
                           if isinstance(line, dict) and isinstance(line.get("text"), str))
            source = result.get("source") or {}
            if not isinstance(source, dict):
                continue
            if has_reference_text(result):
                alternatives[name] = result
            elif text and text == reference and not str(source.get("kind", "")).startswith("whisper"):
                alternatives[name] = result | {"source": document["source"]}
        return document | {"alternatives": alternatives, "language": document_language(document)}

    def _lyrics_backend_state(self, current: dict | None) -> dict:
        document, asset = self._lyrics_document(current)
        view = self._asset_view(asset)
        row = self.db.execute("SELECT backend FROM lyric_preferences WHERE queue_id=?", (current["id"],)).fetchone() if current else None
        selected = row[0] if row else "auto"
        alternatives = document.get("alternatives", {})
        if selected == "omni_ctc":
            selected = "mms_ctc" if "mms_ctc" in alternatives else "auto"
        if selected != "auto" and selected not in alternatives:
            selected = "auto"
        choices = [{"id": "auto", "label": "自动", "status": document.get("status", "unavailable"),
                    "summary": "使用已完成的字幕方案"}]
        for backend, label in (("mms_ctc", "声学对齐"), ("whisper_dtw", "DTW 高亮")):
            result = alternatives.get(backend)
            if result and view.get("backend_files", {}).get(backend):
                choices.append({"id": backend, "label": label, "status": result.get("status", "provisional"),
                                "summary": result.get("summary", "")})
        return {"backend_choices": choices, "lyrics_backend": selected,
                "lyrics_warning": None,
                **self._japanese_display_state(current, document, selected, asset)}

    def _japanese_preference(self, current: dict | None) -> str:
        shared = self.db.execute("SELECT display_mode FROM japanese_settings WHERE id=1").fetchone()
        if shared and shared[0] in dict(JAPANESE_DISPLAYS):
            return shared[0]
        row = self.db.execute("SELECT display_mode FROM japanese_preferences WHERE queue_id=?",
                              (current["id"],)).fetchone() if current else None
        return row[0] if row and row[0] in dict(JAPANESE_DISPLAYS) else "ruby"

    @staticmethod
    def _japanese_variants(document: dict, backend: str) -> dict:
        """Every display mode of a Japanese song whose result carries the lines' readings."""
        if document.get("language") != "ja" or backend != "auto" or not isinstance(document.get("readings"), dict):
            return {}
        return {mode: None for mode, _ in JAPANESE_DISPLAYS}

    def _japanese_subtitles(self, current: dict, document: dict, backend: str, path: str | None,
                            mode: str | None = None) -> str | None:
        explicit = mode is not None
        mode = mode or self._japanese_preference(current)
        variants = self._japanese_variants(document, backend)
        if explicit and (document.get("language") != "ja" or mode not in dict(JAPANESE_DISPLAYS)
                         or (mode != "original" and (not path or mode not in variants))):
            raise ValueError("This Japanese display mode is unavailable for the song")
        return path

    def _japanese_display_state(self, current: dict | None, document: dict, backend: str, asset: dict | None) -> dict:
        if not current or document.get("language") != "ja":
            return {"japanese_display_choices": [], "japanese_display": None}
        view = self._asset_view(asset)
        variants = view.get("japanese_variants", {}).get(backend, {})
        choices = [{"id": mode, "label": label} for mode, label in JAPANESE_DISPLAYS
                   if mode == "original" or mode in variants]
        preferred = self._japanese_preference(current)
        if backend == "auto":
            allowed = asset and document.get("lines") and (asset["lyrics_status"] == "verified" or current["allow_without_lyrics"])
            path = asset["ass_path"] if allowed and view.get("files", {}).get("ass_path", {}).get("exists") else None
        else:
            path = document.get("alternatives", {}).get(backend, {}).get("ass_path")
        selected = preferred if path and preferred in variants else "original"
        return {"japanese_display_choices": choices, "japanese_display": selected}

    async def _switch_lyrics_backend(self, backend: str, *, display_mode: str | None = None) -> None:
        # Legacy Omni preferences return to the fixed acoustic backend.
        # Existing documents retain their provenance until a new asset publishes.
        backend = "mms_ctc" if backend == "omni_ctc" else backend
        if backend not in ("auto", "mms_ctc", "whisper_dtw"):
            raise ValueError("Unknown lyric backend")
        current = self.queue.snapshot()["current"]
        if not current:
            raise ValueError("No song is playing")
        document, asset = self._lyrics_document(current)
        if backend == "auto":
            path = self._default_subtitles(current, asset)
        else:
            result = document.get("alternatives", {}).get(backend)
            if not result or not result.get("ass_path") or not Path(result["ass_path"]).is_file():
                raise ValueError("This lyric backend is unavailable for the song")
            if result.get("status") != "verified" and not current["allow_without_lyrics"] and document.get("status") != "verified":
                raise ValueError("Unverified lyrics require the song's explicit Sing anyway choice")
            path = result["ass_path"]
        path = self._japanese_subtitles(current, document, backend, path, display_mode)
        mode = display_mode or self._japanese_preference(current)
        if document.get("language") == "ja" and mode not in self._japanese_variants(document, backend):
            mode = "original"
        path = await self._styled_subtitles(current, document, backend, mode, path)
        await self._player_call(self.player.set_subtitles, path)
        self.loaded_subtitle_path = path
        self.db.execute("INSERT OR REPLACE INTO lyric_preferences VALUES (?,?)", (current["id"], backend))
        if display_mode is not None:
            self.db.execute("INSERT OR REPLACE INTO japanese_preferences VALUES (?,?)", (current["id"], display_mode))
            self.db.execute("INSERT OR REPLACE INTO japanese_settings VALUES (1,?)", (display_mode,))

    async def _switch_japanese_display(self, display_mode: str) -> None:
        if display_mode not in dict(JAPANESE_DISPLAYS):
            raise ValueError("Unknown Japanese display mode")
        current = self.queue.snapshot()["current"]
        if not current:
            raise ValueError("No song is playing")
        row = self.db.execute("SELECT backend FROM lyric_preferences WHERE queue_id=?", (current["id"],)).fetchone()
        await self._switch_lyrics_backend(row[0] if row else "auto", display_mode=display_mode)

    @staticmethod
    def _default_subtitles(current: dict, asset: dict | None) -> str | None:
        allowed = (asset and Pipeline._display_document(asset["lyrics_path"]).get("lines")
                   and (asset["lyrics_status"] == "verified" or current["allow_without_lyrics"]))
        return asset["ass_path"] if allowed and asset["ass_path"] and Path(asset["ass_path"]).is_file() else None

    def _schedule(self, key: str) -> None:
        if self._closed or key not in self._ordered_preparation_keys():
            return
        if self._asset_is_current(key) and key in self._profile_blocked and self._asset(key)["instrumental_path"]:
            return
        task = self.tasks.get(key)
        if task and not task.done():
            return
        self._pending_preparations.add(key)
        self._sync_items(key, refresh=False)
        self._dispatch_preparation()

    def _ordered_preparation_keys(self) -> list[str]:
        rows = self.db.execute("""SELECT i.asset_key FROM item_assets i JOIN queue_items q ON q.id=i.queue_id
            WHERE q.status IN ('playing','queued')
            ORDER BY CASE WHEN q.status='playing' THEN 0 ELSE 1 END,q.priority,q.id""").fetchall()
        return list(dict.fromkeys(row[0] for row in rows))

    def _reconcile_preparations(self) -> None:
        required = set(self._ordered_preparation_keys())
        self._pending_preparations.intersection_update(required)
        self._lyrics_retries.intersection_update(required)
        for key, task in self.tasks.items():
            if key not in required and not task.done() and not task.cancelling():
                task.cancel()
        self._preparations_changed.set()
        self._dispatch_preparation()

    def _dispatch_preparation(self) -> None:
        if self._closed or not self._cache_ready.is_set():
            return
        for key in self._ordered_preparation_keys():
            if (key not in self._pending_preparations
                    or self._asset_is_current(key) and key in self._profile_blocked and self._asset(key)["instrumental_path"]):
                continue
            previous = self.tasks.get(key)
            if previous and not previous.done():
                continue
            self._start_preparation(key)

    def _start_preparation(self, key, **options):
        self._pending_preparations.discard(key)
        task = asyncio.create_task(self._prepare(key, **options))
        self.tasks[key] = task
        task.add_done_callback(lambda finished: self._preparation_finished(key, finished))
        self._sync_items(key, refresh=False)
        return task

    def _preparation_finished(self, key: str, task: asyncio.Future) -> None:
        error = None if task.cancelled() else task.exception()
        if error is not None:
            logging.getLogger(__name__).error("Song preparation task failed", exc_info=error)
        if self.tasks.get(key) is not task:
            return
        cancelled = task.cancelled() or isinstance(task, asyncio.Task) and task.cancelling()
        if cancelled:
            self._lyrics_retries.discard(key)
        self._cache_last_sweep = 0
        self._cache_resource_revision += 1
        if self._closed:
            return
        if error is not None and not cancelled and self._asset(key)["state"] in ("queued", "preparing"):
            self._pending_preparations.discard(key)
            reason = "歌曲准备失败，请重试。"
            try:
                self._update_asset(key, state="failed", stage="准备失败", last_error=reason)
            except Exception:
                logging.getLogger(__name__).exception("Could not persist the preparation failure")
                self._preparation_failures[key] = reason
            self._dispatch_preparation()
            return
        self._sync_items(key, refresh=False)
        if self._asset(key)["state"] == "queued" and key in self._ordered_preparation_keys():
            self._ensure_profile(key, schedule=False)
            if self._asset(key)["state"] == "queued":
                self._pending_preparations.add(key)
        self._dispatch_preparation()

    def _asset_is_current(self, key):
        current = self.queue.snapshot()["current"]
        return bool(current and self._item_asset_key(current["id"]) == key)

    @staticmethod
    def _source_file_identity(path):
        local = Path(path).resolve()
        stat = local.stat()
        return {"path": str(local), "bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns}

    def _instrumental_check_cached(self, asset):
        from karoki.instrumental_detection import CHECK_POLICY, vocal_performance_title
        selected = json.loads(asset["selected"])
        detection = selected.get("instrumental_detection", {})
        if vocal_performance_title(selected.get("title", "")) and detection.get("skip_recommended"):
            return False
        if detection.get("check_policy") != CHECK_POLICY:
            return False
        try:
            current = self._source_file_identity(asset["media_path"])
            if detection.get("source_identity"):
                return detection["source_identity"] == current
            # Older reports have a path/byte count but no recorded modification
            # time. They cannot certify an unchanged same-size source rendition.
            return False
        except (OSError, TypeError, ValueError):
            return False

    def _checked_source(self, asset):
        detection = json.loads(asset["selected"]).get("instrumental_detection", {})
        return detection.get("status") == "probable_instrumental" and bool(detection.get("skip_recommended")) and self._instrumental_check_cached(asset)

    def _source_accompaniment(self, asset):
        """The media file itself is the accompaniment: the vocal check found no singer in it."""
        return bool(asset["media_path"] and asset["instrumental_path"] == asset["media_path"]
                    and Path(asset["media_path"]).is_file() and self._checked_source(asset))

    def _result_dir(self, asset) -> Path | None:
        return Path(asset["lyrics_path"]).parent if asset.get("lyrics_path") else None

    def _result(self, asset) -> dict | None:
        """The record of the asset's cloud result, when it was made for this media file by this client."""
        from karoki import cloud_result
        directory = self._result_dir(asset)
        if directory is None or not asset.get("media_path"):
            return None
        try:
            media = self._source_file_identity(asset["media_path"])
        except OSError:
            return None
        record = cloud_result.saved(directory)
        return record if cloud_result.current(record, media) else None

    def _outdated(self, asset) -> bool:
        """A saved result worth making again: the service's version has changed, or its lyric lookup failed.

        Asked only when a song enters the queue and once after start, so a song never changes while it waits.
        """
        from karoki.lyrics import reference_miss_needs_retry
        record, directory = self._result(asset), self._result_dir(asset)
        if record is None or str(directory) in self._session_results:
            return False
        if self._result_version is not None and record.get("version") != self._result_version:
            return True
        if asset["lyrics_status"] != "unavailable":
            return False
        try:
            return reference_miss_needs_retry(_read_lyrics(asset["lyrics_path"]))
        except (OSError, ValueError):
            return False

    def _profile_matches(self, asset):
        """The accompaniment is the current result's, or the media file itself after its vocal check."""
        if not asset["instrumental_path"] or self._result(asset) is None:
            return False
        return (self._source_accompaniment(asset)
                or Path(asset["instrumental_path"]) == self._result_dir(asset) / "instrumental.opus")

    def _current_playback_asset(self, key, *, preserve_loaded=False):
        """Require a current result before loading or refreshing its track."""
        asset = self._asset(key)
        if not asset["instrumental_path"]:
            return None
        if (preserve_loaded and self._asset_is_current(key)
                and self.loaded_instrumental_path == asset["instrumental_path"]
                and self.player.process and self.player.process.poll() is None):
            return asset
        if self._profile_matches(asset):
            return asset
        # A restored current item waits for a result of its media file rather than start another file's track.
        self._update_asset(key, instrumental_path=None, state="queued", stage="等待继续准备")
        self._profile_blocked.add(key)
        self._schedule(key)
        return None

    def _alignment_vocal_path(self, asset):
        """The result's vocal stem; a media file that is its own accompaniment has none."""
        if not asset.get("instrumental_path") or asset["instrumental_path"] == asset.get("media_path"):
            return None
        vocals = Path(asset["instrumental_path"]).with_name(VOCALS_OPUS)
        try:
            return str(vocals) if self._result(asset) and vocals.is_file() and vocals.stat().st_size else None
        except OSError:
            return None

    def _has_song_notes(self, asset) -> bool:
        """A separated song can be scored without downloading its vocal track."""
        return bool(asset.get("instrumental_path") and asset["instrumental_path"] != asset.get("media_path")
                    and self._result(asset) and (self._result_dir(asset) / "notes.json").is_file())

    def _saved_lyrics_usable(self, asset):
        """The lyrics are the current result's; a song without lyrics needs no subtitles."""
        if self._result(asset) is None or Path(asset["lyrics_path"]).name != "lyrics.json":
            return False
        if asset["lyrics_status"] == "unavailable":
            return True
        try:
            return bool(asset["ass_path"] and Path(asset["ass_path"]).stat().st_size)
        except OSError:
            return False

    def _lyrics_binding_matches(self, asset):
        return self._result(asset) is not None

    def _record_play_history(self) -> None:
        """Remember the started song; history keeps the 200 most recent recordings."""
        current = self.queue.snapshot()["current"]
        if not current or current["id"] == self._history_item:
            return
        row = self.db.execute("SELECT asset_key FROM item_assets WHERE queue_id=?", (current["id"],)).fetchone()
        if not row:
            return
        self._history_item = current["id"]
        self.db.execute("""INSERT INTO play_history(asset_key,last_played) VALUES (?,?)
            ON CONFLICT(asset_key) DO UPDATE SET last_played=excluded.last_played""", (row[0], time.time_ns()))
        self.db.execute("""DELETE FROM play_history WHERE id NOT IN
            (SELECT id FROM play_history ORDER BY last_played DESC LIMIT 200)""")

    def _touch_asset(self, key):
        asset = self._asset(key)
        self.cache.touch([asset[field] for field in ("media_path", "instrumental_path", "lyrics_path", "ass_path") if asset[field]])

    def _ensure_profile(self, key, *, schedule=True, entering=False):
        """Sync the song's queue items with its result and prepare it when needed.

        `entering`: the song enters the queue (or the app has just started), the moment an outdated result
        is made again and a failed song is tried again.
        """
        asset = self._asset(key)
        usable = self._profile_matches(asset) and self._saved_lyrics_usable(asset)
        if usable and entering and self._outdated(asset):
            self._lyrics_retries.add(key)
            usable = False
        if usable and key not in self._lyrics_retries:
            self._profile_blocked.discard(key)
            self._touch_asset(key)
        else:
            # A song marked to be prepared again; while it is being sung that waits for the performance to end.
            self._profile_blocked.add(key)
            if asset["state"] in ("ready", "partial") and not self._asset_is_current(key):
                self._update_asset(key, state="queued", stage="等待继续准备")
        self._sync_items(key)
        needs_prepare = key in self._profile_blocked or self._missing_assets(asset) or asset["state"] in ("queued", "preparing")
        # A failed song waits for its Retry or its next request: preparing it again spends the account's daily jobs.
        if (schedule and needs_prepare and not self._asset_is_current(key)
                and (entering or self._asset(key)["state"] != "failed")):
            self._schedule(key)
        return key not in self._profile_blocked

    def _ensure_queued_profiles(self, *, entering=False):
        self._reconcile_preparations()
        keys = dict.fromkeys(self._item_asset_key(item["id"]) for item in self.queue.snapshot()["items"]
                             if item["status"] == "queued")
        for key in keys:
            self._ensure_profile(key, entering=entering and self._asset(key)["state"] != "failed")

    def _release_playback_profile(self, item_id: int) -> None:
        """Recheck a deferred duplicate once its active performance has ended."""
        self._reconcile_preparations()
        key = self._item_asset_key(item_id)
        if self._asset_is_current(key):
            return
        if key in self._ordered_preparation_keys():
            self._ensure_profile(key)
            return
        asset = self._asset(key)
        # A rebuild deferred for a repeat that was then cancelled: the saved song stays playable.
        if (asset and key in self._profile_blocked and (asset["state"], asset["stage"]) == ("queued", "更新当前媒体的字幕")
                and self._profile_matches(asset) and not self._missing_assets(asset) and self._saved_lyrics_usable(asset)):
            self._profile_blocked.discard(key)
            self._update_asset(key, state="ready" if asset["lyrics_status"] == "verified" else "partial", stage="可以唱")
            self._sync_items(key)

    def _cache_busy(self):
        tasks = [*self.tasks.values(), *self._worker_calls, *self._player_calls]
        if self.recording_session is not None and getattr(self.recording_session, "_processing", None):
            tasks.append(self.recording_session._processing)
        return (not self._cache_ready.is_set() or bool(self._active_cache_paths)
                or any(not task.done() for task in tasks))

    def _protected_cache_paths(self):
        paths = set(self._active_cache_paths)
        if any(not task.done() for task in self.tasks.values()):
            # Source/full-separation CLIs allocate their run directories
            # internally. Keep those managed roots pinned until they exit.
            paths.add(ROOT / "data/media")
        snapshot = self.queue.snapshot()
        keys = {self._item_asset_key(item["id"]) for item in snapshot["items"] if item["status"] in ("queued", "playing")}
        keys.update(key for key, task in self.tasks.items() if not task.done())
        for key in keys:
            asset = self._asset(key)
            paths.update(asset[field] for field in ("media_path", "instrumental_path", "lyrics_path", "ass_path") if asset[field])
        for item in snapshot["items"]:
            if item["status"] in ("queued", "playing"):
                paths.add(str(ROOT / "data/controller/subtitles" / str(item["id"])))
        paths.update(path for path in (self.loaded_media_path, self.loaded_instrumental_path,
                                      self.loaded_subtitle_path) if path)
        return paths

    def _cache_max_gb(self):
        row = self.db.execute("SELECT max_gb FROM cache_settings WHERE id=1").fetchone()
        return row[0] if row else 20

    def _cache_public(self, result):
        public = {key: value for key, value in result.items() if not key.startswith("_")}
        if "_entries" in result:
            # Protection changes with the queue, even when file sizes do not.
            # Recompute it from the published inventory without touching disk.
            protected = {Path(os.path.abspath(path)) for path in self._protected_cache_paths()}
            ancestors = {ancestor for path in protected for ancestor in (path, *path.parents)}
            protected_bytes = 0
            for entry in result["_entries"]:
                group = Path(entry["path"])
                if group in ancestors or any(parent in protected for parent in group.parents):
                    protected_bytes += entry["size_bytes"]
            public.update(protected_bytes=protected_bytes, reclaimable_bytes=result["used_bytes"] - protected_bytes)
        return public | {
            "max_gb": self._cache_max_gb(), "max_bytes": self._cache_max_gb() * 1024**3, "busy": self._cache_busy(),
            "over_limit": result["used_bytes"] > self._cache_max_gb() * 1024**3}

    async def cache_state(self):
        async with self._cache_inventory_lock:
            revision = (self._cache_resource_revision, getattr(self.recording_session, "revision", 0))
            if self._cache_inventory is None or revision != self._cache_inventory_revision:
                self._cache_inventory = await self._thread_call(self.cache.inventory, self._protected_cache_paths())
                self._cache_inventory_revision = revision
            inventory = self._cache_inventory
        return self._cache_public(inventory)

    def _retain_lyric_documents(self):
        _retain_lyric_documents(ROOT, (row[0] for row in self.db.execute(
            "SELECT lyrics_path FROM assets WHERE lyrics_path IS NOT NULL")))

    def _reconcile_cache(self, *, refresh_views=True):
        changed = set()
        for row in self.db.execute("SELECT * FROM assets").fetchall():
            row = dict(row)
            missing = {field: None for field in ("media_path", "instrumental_path", "lyrics_path", "ass_path")
                       if row[field] and not Path(row[field]).is_file()}
            if missing:
                changed.add(row["key"])
                if "lyrics_path" in missing or "ass_path" in missing:
                    missing["lyrics_status"] = None
                progress = self._asset_progress(row)
                for stage, fields in (("download", ("media_path",)),
                                      ("separate", ("media_path", "instrumental_path")),
                                      ("lyrics", ("media_path", "lyrics_path", "ass_path"))):
                    if any(field in missing for field in fields):
                        progress.pop(stage, None)
                missing["progress"] = json.dumps(_durable_progress(progress))
                self._update_asset(row["key"], **missing, state="queued", stage="缓存已清理，下次点歌会重新准备")
        self._retain_lyric_documents()
        active = set(self._ordered_preparation_keys())
        for key in changed & active:
            self._ensure_profile(key, schedule=False)
            asset = self._asset(key)
            if not (self._asset_is_current(key) and key in self._profile_blocked and asset["instrumental_path"]):
                self._pending_preparations.add(key)
        if refresh_views:
            for row in self.db.execute("SELECT * FROM assets").fetchall():
                self._publish_asset_view(row["key"], dict(row))

    async def _cleanup_cache_locked(self, *, clear=False, refresh_views=True):
        if self._cache_busy():
            return (await self.cache_state()) | {"freed_bytes": 0, "removed_groups": 0}
        protected = self._protected_cache_paths()
        max_bytes = self._cache_max_gb() * 1024**3

        def cleanup():
            return self.cache.cleanup(protected, max_bytes=max_bytes, clear=clear)
        # New cache writers wait until deletion and the database reconciliation
        # finish. _thread_call drains cancellation before this gate can reopen.
        self._cache_ready.clear()
        result = None
        try:
            result = await self._thread_call(cleanup)
            async with self._cache_inventory_lock:
                self._cache_inventory = {key: value for key, value in result.items()
                                         if key not in {"freed_bytes", "removed_groups", "over_limit", "_deletion_attempted"}}
                self._cache_inventory_revision = (self._cache_resource_revision,
                                                   getattr(self.recording_session, "revision", 0))
        finally:
            try:
                # Construction already published the views when startup cleanup
                # leaves files intact. Reconciliation still repairs missing files.
                refresh_views = (refresh_views or result is None or result.get("_deletion_attempted", True)
                                 or bool(result["freed_bytes"]))
                self._reconcile_cache(refresh_views=refresh_views)
                self._cache_last_sweep = time.monotonic()
            finally:
                self._cache_ready.set()
                self._dispatch_preparation()
        return self._cache_public(result)

    async def set_cache_settings(self, max_gb):
        if type(max_gb) is not int or not 1 <= max_gb <= 500:
            raise ValueError("Cache size must be an integer between 1 and 500 GiB")
        self.db.execute("INSERT OR REPLACE INTO cache_settings VALUES (1,?)", (max_gb,))
        self._cache_last_sweep = 0
        if self.queue.snapshot()["current"] is not None:
            return (await self.cache_state()) | {"freed_bytes": 0, "removed_groups": 0}
        if self._cache_busy():
            return await self._cleanup_cache_locked()
        async with self.play_lock:
            if self.queue.snapshot()["current"] is None:
                return await self._cleanup_cache_locked()
        return (await self.cache_state()) | {"freed_bytes": 0, "removed_groups": 0}

    async def clear_cache(self):
        if self._cache_busy():
            return await self._cleanup_cache_locked(clear=True)
        async with self.play_lock:
            return await self._cleanup_cache_locked(clear=True)

    @staticmethod
    def _missing_assets(asset: dict) -> bool:
        fields = ["media_path", "instrumental_path"]
        if asset["lyrics_status"] == "verified":
            fields += ["lyrics_path", "ass_path"]
        return any(not asset[field] or not Path(asset[field]).is_file() for field in fields)

    async def _cli(self, script: str, *args: str, timeout: int, on_progress=None) -> str:
        # The Windows service is blocked reading its launcher's lifetime pipe.
        # A noninteractive probe must not inherit that pipe as its own stdin.
        process = await asyncio.create_subprocess_exec(sys.executable, str(ROOT / "scripts" / script), *args,
                                                      cwd=ROOT, stdin=asyncio.subprocess.DEVNULL,
                                                      stdout=asyncio.subprocess.PIPE,
                                                      stderr=asyncio.subprocess.STDOUT, start_new_session=True,
                                                      limit=1024 * 1024)
        if os.name == "nt":
            from karoki.windows_runtime import ProcessJob
            job = await ProcessJob.attach(process)
        chunks = []
        async def read():
            while line := await process.stdout.readline():
                text = line.decode(errors="replace")
                chunks.append(text)
                if on_progress and text.startswith("KAROKI_PROGRESS "):
                    try:
                        event = json.loads(text.removeprefix("KAROKI_PROGRESS "))
                        on_progress(event)
                    except (ValueError, TypeError, KeyError):
                        pass
            await process.wait()
        try:
            await asyncio.wait_for(read(), timeout)
        except BaseException:
            if process.returncode is None:
                try:
                    if os.name == "nt":
                        job.stop()
                    else:
                        os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await process.wait()
            raise
        finally:
            if os.name == "nt":
                job.stop()
        text = "".join(chunks)
        if process.returncode:
            # Detailed diagnostic output remains local; it is not a public API error.
            directory = ROOT / "data/controller/logs"
            directory.mkdir(parents=True, exist_ok=True)
            diagnostic = directory / (secrets.token_hex(8) + ".log")
            diagnostic.write_text(text, encoding="utf-8")
            from scripts.probe_sources import parse_progress_error
            error = RuntimeError("Local preparation command failed")
            if script == "probe_sources.py" and args[0] == "search":
                error = RuntimeError(f"Search process exited with code {process.returncode}, see logs/{diagnostic.name}")
                error.search_output = text
            error.error_code = parse_progress_error(text)
            raise error
        return text

    def _search_providers(self) -> tuple[str, ...]:
        row = self.db.execute("SELECT payload FROM search_settings WHERE id=1").fetchone()
        return tuple(json.loads(row[0])) if row else tuple(provider for provider, _ in SEARCH_SOURCES)

    async def search_settings(self) -> dict:
        return {"providers": list(self._search_providers()),
                "sources": [{"id": provider, "label": label} for provider, label in SEARCH_SOURCES]}

    async def app_preferences(self) -> dict:
        from karoki.app_preferences import read_preferences
        configured = self.db.execute("SELECT 1 FROM search_settings WHERE id=1").fetchone() is not None
        return read_preferences(ROOT) | {"providers": list(self._search_providers()), "sources_configured": configured}

    async def set_app_preferences(self, language: str | None = None, providers: list[str] | None = None,
                                  complete_onboarding: bool = False, use_china_mirror: bool | None = None) -> dict:
        """Save host preferences; `language=None` keeps the saved language."""
        from karoki.app_preferences import read_preferences, write_preferences
        previous = read_preferences(ROOT)
        language = previous["language"] if language is None else language
        if language not in {"zh", "en"}:
            raise ValueError("Choose a supported interface language")
        if complete_onboarding and providers is None:
            raise ValueError("Choose at least one video source before completing setup")
        if providers is not None:
            await self.set_search_settings(providers)
        write_preferences(ROOT, language,
                          onboarding_complete=previous["onboarding_complete"] or complete_onboarding,
                          use_china_mirror=use_china_mirror)
        return await self.app_preferences()

    async def set_search_settings(self, providers: list[str]) -> dict:
        known = {provider for provider, _ in SEARCH_SOURCES}
        if not isinstance(providers, list) or not providers or any(
                not isinstance(provider, str) or provider not in known for provider in providers):
            raise ValueError("Choose at least one known search provider")
        selected = [provider for provider, _ in SEARCH_SOURCES if provider in providers]
        self.db.execute("INSERT OR REPLACE INTO search_settings (id,payload) VALUES (1,?)", (json.dumps(selected),))
        return await self.search_settings()

    @staticmethod
    def _validate_download_profiles(profiles: dict) -> dict:
        providers = {provider for provider, _ in SEARCH_SOURCES}
        choices = {identifier for identifier, _ in DOWNLOAD_CHOICES}
        if (not isinstance(profiles, dict) or set(profiles) != providers
                or any(not isinstance(value, str) or value not in choices for value in profiles.values())):
            raise ValueError("Choose one supported video quality for every download provider")
        return {provider: profiles[provider] for provider, _ in SEARCH_SOURCES}

    def _download_profiles(self) -> dict:
        row = self.db.execute("SELECT payload FROM download_settings WHERE id=1").fetchone()
        return self._validate_download_profiles(json.loads(row[0])) if row else {
            provider: "720" for provider, _ in SEARCH_SOURCES}

    async def download_settings(self) -> dict:
        return {"profiles": self._download_profiles(),
                "concurrency": self._download_concurrency(),
                "choices": [{"id": identifier, "label": label} for identifier, label in DOWNLOAD_CHOICES]}

    def _download_concurrency(self) -> int:
        row = self.db.execute("SELECT concurrency FROM download_settings WHERE id=1").fetchone()
        return row[0] if row else 1

    async def set_download_settings(self, profiles: dict, concurrency: int | None = None) -> dict:
        selected = self._validate_download_profiles(profiles)
        if concurrency is None:
            concurrency = self._download_concurrency()
        if type(concurrency) is not int or not 1 <= concurrency <= 10:
            raise ValueError("Choose between 1 and 10 concurrent downloads per provider")
        self.db.execute("INSERT OR REPLACE INTO download_settings (id,payload,concurrency) VALUES (1,?,?)",
                        (json.dumps(selected), concurrency))
        self._preparations_changed.set()
        return await self.download_settings()

    @asynccontextmanager
    async def _download_slot(self, provider: str, key: str):
        waiting = self._download_waiters[provider]
        waiting.add(key)
        acquired = False
        try:
            while True:
                first = next((candidate for candidate in self._ordered_preparation_keys() if candidate in waiting), key)
                if self._active_downloads[provider] < self._download_concurrency() and first == key:
                    break
                self._preparations_changed.clear()
                await self._preparations_changed.wait()
            waiting.remove(key)
            self._active_downloads[provider] += 1
            acquired = True
            self._preparations_changed.set()
            yield
        finally:
            waiting.discard(key)
            if acquired:
                self._active_downloads[provider] -= 1
            self._preparations_changed.set()

    async def search(self, query: str, kind: str = "song") -> dict:
        if kind not in ("song", "instrumental"):
            raise ValueError("Unknown search kind")
        from scripts.probe_sources import public_error
        providers = list(self._search_providers())
        log = logging.getLogger(__name__)
        started = time.monotonic()
        log.info("Search requested, providers=%s, queued=%s", ",".join(providers), self.search_lock.locked())
        plan = await self._worker_call(self.policy.query_plan, query, providers, kind)
        reports = []
        try:
            await asyncio.wait_for(self.search_lock.acquire(), SEARCH_QUEUE_WAIT_S)
        except TimeoutError:
            raise SearchBusy("Another search is still running") from None
        try:
            # A query can start with "-" (-OZONE-), so it follows "--" and the extra query is joined to its option.
            log.info("Starting source probe after %.2fs", time.monotonic() - started)
            failure = None
            try:
                output = await self._cli("probe_sources.py", "search", "--extra-query=" + plan["extra_query"],
                                         "--providers", *providers, "--limit", str(plan["limit"]), "--timeout", "20",
                                         "--", plan["query"], timeout=65)
            except TimeoutError as error:
                raise RuntimeError("Search process timed out after 65 seconds") from error
            except RuntimeError as error:
                # An all-provider failure still writes reports before the nonzero exit.
                failure = error
                output = getattr(error, "search_output", "")
            ids = re.findall(r"^Search run: (search-\d{8}T\d{6}Z-[0-9a-f]{8})\r?$", output, re.M)
            for origin, identifier in zip(("main", "extra"), ids):
                path = ROOT / "data/probes" / (identifier + ".json")
                try:
                    report = json.loads(path.read_text(encoding="utf-8")) | {"query_origin": origin}
                except (OSError, ValueError) as error:
                    raise RuntimeError(f"Cannot read search report {path.name}") from error
                report["providers"] = {provider: result for provider, result in report["providers"].items()
                                       if provider in providers}
                for provider, result in report["providers"].items():
                    if result.get("status") != "PASS":
                        log.warning("Search %s %s %s HTTP=%s: %s", identifier, provider, result.get("status"),
                                    result.get("http_status"), public_error(result.get("error") or "No results").splitlines()[0])
                if any(provider.get("status") == "PASS" for provider in report["providers"].values()):
                    reports.append(report)
            if failure or not reports:
                reason = "No source succeeded" if ids else "No search report returned"
                raise RuntimeError(f"{reason} after {time.monotonic() - started:.2f}s") from failure
        finally:
            self.search_lock.release()
        log.info("Search received %d usable reports after %.2fs", len(reports), time.monotonic() - started)
        public = {"search_id": reports[0]["run_id"], "providers": {}}
        kept = {}
        for report in reports:
            for provider, result in report["providers"].items():
                source = public["providers"].setdefault(provider, {"status": "FAIL", "results": [], "error": "这个来源暂时搜不到，请稍后重试"})
                if result["status"] == "PASS":
                    source.update(status="PASS", error=None)
                position = 0
                for index, item in enumerate(result["results"], 1):
                    if item.get("provider") != provider or not self._search_result_allowed(item):
                        continue
                    position += 1
                    # Ranking needs every place a recording appeared, including the duplicates dropped here.
                    slot = [report["query_origin"], provider, position]
                    identity = asset_key(item)
                    if identity in kept:
                        kept[identity]["source_slots"].append(slot)
                        continue
                    token = secrets.token_urlsafe(24)
                    stored = dict(item, _index=index)
                    self.db.execute("INSERT INTO search_results (token,payload) VALUES (?,?)", (token, json.dumps(stored)))
                    from karoki.instrumental_detection import instrumental_hint
                    kept[identity] = {name: item.get(name) for name in (
                        "provider", "video_id", "subitem_id", "title", "uploader", "duration_ms", "thumbnail_url", "rank_in_provider",
                        "artists", "artist", "album", "media_kind", "music_video_type",
                    )} | {"result_token": token, "instrumental_hint": instrumental_hint(item)["hinted"], "source_slots": [slot]}
                    source["results"].append(kept[identity])
        from karoki.search_ranking import rerank_results
        public.update(await self._worker_call(rerank_results, query, public["providers"], kind))
        return public

    @staticmethod
    def _search_result_allowed(selected: dict) -> bool:
        from karoki.youtube_music import VIDEO_TYPES
        return selected.get("provider") != "youtube_music" or (
            selected.get("media_kind") == "video" and selected.get("music_video_type") in VIDEO_TYPES)

    async def enqueue(self, result_token: str, request_id: str) -> dict:
        await self._cache_ready.wait()
        row = self.db.execute("SELECT payload FROM search_results WHERE token=?", (result_token,)).fetchone()
        if row is None:
            raise ValueError("搜索结果已失效，请重新搜索")
        selected = json.loads(row[0])
        if not self._search_result_allowed(selected):
            raise ValueError("这个纯音频结果已停用，请重新搜索视频版本。")
        key = asset_key(selected)

        def attach(connection, item):
            # A queue row without its asset row would fail every later start, so both commit together.
            connection.execute("INSERT OR IGNORE INTO assets (key,selected) VALUES (?,?)", (key, json.dumps(selected)))
            connection.execute("INSERT OR IGNORE INTO item_assets (queue_id,asset_key) VALUES (?,?)", (item["id"], key))

        item = self.queue.enqueue(request_id=request_id, source=selected["provider"],
                                  url=selected["source_url"], title=selected["title"], attach=attach)
        self._touch_asset(key)
        self._ensure_profile(key, entering=True)
        return await self._public_item(item["id"])

    async def _public_item(self, item_id: int) -> dict:
        return self._public_queue_item(self.queue._get(item_id))

    def _item_asset_key(self, item_id: int) -> str:
        row = self.db.execute("SELECT asset_key FROM item_assets WHERE queue_id=?", (item_id,)).fetchone()
        if row is None:
            raise KeyError("Song not found")
        return row[0]

    async def _read_result_version(self) -> None:
        """Read the service's result version once; queued songs saved at another version are prepared again.

        Without an answer (offline, signed out) every saved result counts as current until the next start.
        """
        from karoki import cloud_song
        try:
            self._result_version = await asyncio.to_thread(lambda: cloud_song.current_version(**self._cloud()))
        except Exception as error:
            logging.getLogger(__name__).info("The result version could not be read: %r", error)
            return
        if not self._closed:
            self._ensure_queued_profiles(entering=True)

    @staticmethod
    def _cloud() -> dict:
        """The service's address and the account's credential; it reads the Keychain, so call it off the event loop."""
        from karoki import cloud_song
        from karoki.subscription_client import cloud_url, get_subscription_client
        token = get_subscription_client().token()
        if not token:
            raise cloud_song.CloudSongError("invalid_credential", 401)
        return {"base_url": cloud_url(), "token": token}

    @staticmethod
    def _lookup_metadata(selected):
        metadata = {**selected.get("metadata", {}), **selected}
        metadata.pop("instrumental_detection", None)  # the job checks the vocals itself
        metadata.pop("alignment_audio_path", None)
        return metadata

    def _can_prefetch_lyrics(self, key, asset, retry_lyrics):
        """Give earlier local preparations first use of the lyric worker."""
        if not retry_lyrics and self._profile_matches(asset) and self._saved_lyrics_usable(asset):
            return False
        for candidate in self._ordered_preparation_keys():
            if candidate == key:
                return True
            if candidate in self._cloud_jobs:
                continue
            task = self.tasks.get(candidate)
            if candidate in self._pending_preparations or (task and not task.done()):
                return False
        return False

    @asynccontextmanager
    async def _local_stage(self, key, slot, waiting):
        # Only the highest priority waiting song enters the lock, even after a reorder.
        acquired = False
        waiting.add(key)
        try:
            while slot.locked() or next(
                    (k for k in self._ordered_preparation_keys() if k in waiting), key) != key:
                self._preparations_changed.clear()
                await self._preparations_changed.wait()
            async with slot:
                waiting.remove(key)
                acquired = True
                yield
        finally:
            # A replacement lookup may already be waiting while stale prefetch drains.
            if not acquired:
                waiting.discard(key)
            self._preparations_changed.set()

    async def _lookup_pack(self, key, *args):
        async with self._local_stage(key, self._lyric_slot, self._lyric_waiters):
            await self._lyrics_call(*args)

    async def _prefetch_pack(self, key, selected):
        from karoki.lyric_pack import write_pack
        with tempfile.TemporaryDirectory(prefix="karahime-lyrics-") as folder:
            target = Path(folder) / "pack.json"
            await self._lookup_pack(key, write_pack, None, selected["title"], self._lookup_metadata(selected),
                                    Path(folder) / "retrieval", target)
            return await self._thread_call(lambda: json.loads(target.read_bytes()))

    async def _run_cloud_job(self, key, audio, directory, progress, check_cancelled):
        from karoki import cloud_song
        self._cloud_jobs.add(key)
        try:
            self._update_asset(key, stage="等待上传")
            async with self._local_stage(key, self._upload_slot, self._upload_waiters):
                options = dict(await self._thread_call(self._cloud), progress=progress, check_cancelled=check_cancelled)
                body, result = await self._thread_call(cloud_song.upload_inputs, audio, directory / "pack.json", **options)
            if result is None:
                self._update_asset(key, stage="等待云端处理")
                delay = 1
                while True:
                    async with self._local_stage(key, self._compute_slot, self._compute_waiters):
                        try:
                            result = await self._thread_call(cloud_song.compute, body, **options)
                            break
                        except cloud_song.CloudSongError as error:
                            if error.code != "capacity_busy":
                                raise
                        # Share the cooldown, then reselect the first song in the current queue.
                        self._update_asset(key, stage="云端繁忙，稍后重试")
                        await asyncio.sleep(random.uniform(delay * .7, delay * 1.3))
                        delay = min(delay * 2, cloud_song.MAX_BUSY_DELAY)
                        self._update_asset(key, stage="等待云端处理")
            self._update_asset(key, stage="等待下载结果")
            async with self._local_stage(key, self._result_slot, self._result_waiters):
                return await self._thread_call(cloud_song.download_result, body, result, directory, **options)
        finally:
            self._cloud_jobs.discard(key)

    async def _cloud_prepare(self, key: str, asset: dict, selected: dict, active_paths: list, prefetch=None) -> None:
        """Run the song's cloud job and make its result the asset's accompaniment and lyrics."""
        from karoki import cloud_result, cloud_song
        from karoki.lyric_pack import write_pack
        media, previous = Path(asset["media_path"]), self._result_dir(asset)
        duration = selected.get("duration_ms")
        if isinstance(duration, (int, float)) and duration > cloud_song.MAX_AUDIO_SECONDS * 1000:
            raise cloud_song.CloudSongError("audio_too_long")  # known from the search result: nothing is uploaded
        identity = self._source_file_identity(media)
        directory = ROOT / "data/assets/cloud" / secrets.token_hex(12)
        directory.mkdir(parents=True)
        active_paths.append(directory)
        self._active_cache_paths.add(directory)
        metadata = self._lookup_metadata(selected)

        async def extract():
            async with self._local_stage(key, self._extract_slot, self._extract_waiters):
                return await self._thread_call(cloud_song.extract_audio, media, directory / "audio.mka")

        async def prepare_pack():
            target = directory / "pack.json"
            if prefetch is not None:
                from karoki.lyric_pack import encode, finalize_duration
                task, measured = prefetch
                try:
                    pack = await task
                except Exception:
                    logging.exception("Early lyric lookup failed, retrying with downloaded media")
                else:
                    await self._thread_call(lambda: target.write_bytes(encode(finalize_duration(pack, measured))))
                    return
            await self._lookup_pack(key, write_pack, media, selected["title"], metadata, directory / "retrieval", target)

        loop, owner = asyncio.get_running_loop(), asyncio.current_task()
        scheduled = self.tasks.get(key) is owner

        shown = [None]
        started = time.monotonic()
        log = logging.getLogger(__name__)

        def check_cancelled():
            if self._closed or owner.cancelling() or owner.done() or scheduled and self.tasks.get(key) is not owner:
                raise asyncio.CancelledError

        def progress(stage, fraction=None):
            check_cancelled()
            # The job makes the accompaniment and the lyrics together; its files arrive last.
            event = ("lyrics", fraction) if stage == "download" else ("separate", fraction)

            def show():
                if self._closed:
                    return
                label, percent = cloud_step(stage, fraction)
                self._song_percent[key] = max(self._song_percent.get(key, 20), percent)
                if shown[0] != label:
                    shown[0] = label
                    log.info("Cloud job %s: %s at %d%%, elapsed %.2fs", directory.name, stage, percent,
                             time.monotonic() - started)
                    self._update_asset(key, stage=label)
                self._set_progress(key, *event)
            loop.call_soon_threadsafe(show)

        try:
            self._set_progress(key, "separate", None)
            self._set_progress(key, "lyrics", 0, "正在找歌词")
            # Reading the audio out of the media file and looking the lyrics up overlap; the job needs both.
            # Both finish before an error leaves: the directory is released only when nothing writes into it.
            audio, packed = await asyncio.gather(
                extract(),
                prepare_pack(),
                return_exceptions=True)
            for outcome in (audio, packed):
                if isinstance(outcome, BaseException):
                    raise outcome
            self._set_progress(key, "lyrics", 0)
            self._song_percent[key] = 20
            log.info("Audio and lyrics ready for %s after %.2fs, early lookup=%s",
                     directory.name, time.monotonic() - started, prefetch is not None)
            result = await self._run_cloud_job(key, audio, directory, progress, check_cancelled)
            if self._source_file_identity(media) != identity:
                raise RuntimeError("The media file changed while its song was prepared")
            self._song_percent[key] = 99
            self._update_asset(key, stage="校验并保存")
            await self._thread_call(cloud_result.install, directory, media=identity, audio=result["audio"],
                                    pack=result["pack"], version=result["version"],
                                    separation=result.get("separation"))
            audio.unlink()
            await self._thread_call(shutil.rmtree, directory / "retrieval", True)
            detection = cloud_result.detection(directory, identity)
            status = _read_lyrics(directory / "lyrics.json")["status"]
        except BaseException:
            # A job that did not finish leaves nothing behind; both inputs have stopped writing by now.
            await asyncio.shield(self._thread_call(shutil.rmtree, directory, True))
            raise
        self._session_results.add(str(directory))
        selected["instrumental_detection"] = detection
        self.db.execute("UPDATE assets SET selected=? WHERE key=?", (json.dumps(selected), key))
        subtitles = directory / "lyrics.ass"
        # A media file with no singer in it is its own accompaniment.
        instrumental = media if self._checked_source(self._asset(key)) else directory / "instrumental.opus"
        self._update_asset(key, instrumental_path=str(instrumental), lyrics_path=str(directory / "lyrics.json"),
                           ass_path=str(subtitles) if subtitles.is_file() else None, lyrics_status=status,
                           lyrics_source_identity=json.dumps(identity))
        # A paused player can still be using the old track during practice recovery.
        if (previous and previous != directory and previous.parent == directory.parent
                and not self._asset_is_current(key)
                and not (self.loaded_instrumental_path and Path(self.loaded_instrumental_path).parent == previous)):
            await self._thread_call(shutil.rmtree, previous, True)

    async def _prepare(self, key: str, *, recover_vocals=False) -> None:
        retry_lyrics = recover_vocals or key in self._lyrics_retries
        self._lyrics_retries.discard(key)
        active_stage = "download"
        version = None
        active_paths = []
        normalization_task = lookup = prefetch = early_metadata = None

        def download_progress(event):
            nonlocal lookup, early_metadata
            from karoki.cloud_song import MAX_AUDIO_SECONDS
            metadata = event.pop("media_metadata", None)
            self._set_progress(key, **event)
            if lookup is not None or not metadata or metadata.get("identity_check") != "PASS":
                return
            if not self._can_prefetch_lyrics(key, asset, retry_lyrics):
                return
            seconds = metadata.get("duration_seconds")
            if isinstance(seconds, (int, float)) and 0 < seconds <= MAX_AUDIO_SECONDS:
                early_metadata = metadata
                lookup = asyncio.create_task(self._prefetch_pack(key, selected | {"metadata": metadata}))

        try:
            await self._cache_ready.wait()
            self._progress.pop(key, None)
            asset = self._asset(key)
            selected = json.loads(asset["selected"])
            self._update_asset(key, state="preparing", stage="获取媒体", last_error=None)
            if not asset["media_path"] or not Path(asset["media_path"]).is_file():
                self._update_asset(key, stage="等待下载")
                self._set_progress(key, "download", None, state="pending")
                self._restore_search_report(key, selected)
                async with self._download_slot(selected["provider"], key):
                    self._update_asset(key, stage="获取媒体")
                    self._set_progress(key, "download", None)
                    output = await self._cli("probe_sources.py", "media", selected["search_id"], "--provider",
                                             selected["provider"], "--index", str(selected["_index"]),
                                             "--max-height", self._download_profiles()[selected["provider"]], timeout=1800,
                                             on_progress=download_progress)
                match = re.search(r"Media run: (media-\d{8}T\d{6}Z-[0-9a-f]{8})", output)
                if not match:
                    raise RuntimeError("Media report is missing")
                report = json.loads((ROOT / "data/probes" / (match[1] + ".json")).read_text())
                selected["metadata"] = report.get("metadata", {})
                if lookup is not None:
                    # A retry may have selected different metadata. Only tolerate provider rounding.
                    measured = float(report["full_media"]["ffprobe"]["format"]["duration"])
                    from karoki.lyric_pack import reusable_duration
                    if early_metadata == selected["metadata"] and reusable_duration(early_metadata, measured):
                        prefetch = lookup, measured
                    else:
                        lookup.cancel()
                selected.pop("instrumental_detection", None)
                self.db.execute("UPDATE assets SET selected=? WHERE key=?", (json.dumps(selected), key))
                # A re-acquired recording may have been edited by its source
                # while keeping the same video ID. Derived tracks/timelines
                # must belong to this file, not a previous cached rendition.
                self._update_asset(key, media_path=str(ROOT / report["full_media"]["path"]),
                                   instrumental_path=None, lyrics_path=None, ass_path=None, lyrics_status=None, lyrics_source_identity=None)
            self._set_progress(key, "download", 1, state="complete")
            self._song_percent[key] = 15
            asset = self._asset(key)
            media_path = Path(asset["media_path"])
            active_paths.append(media_path)
            self._active_cache_paths.add(media_path)
            # Source loudness is independent of model work and queue admission.
            normalization_task = asyncio.create_task(self._normalization_gain(str(media_path)))
            asset = self._asset(key)
            active_stage = "separate"
            if retry_lyrics or not (self._profile_matches(asset) and self._saved_lyrics_usable(asset)):
                if (not recover_vocals and self._asset_is_current(key) and asset["instrumental_path"]
                        and Path(asset["instrumental_path"]).is_file()):
                    # The song being sung keeps its track and lyrics; it is prepared again after the performance.
                    if retry_lyrics:
                        self._lyrics_retries.add(key)
                    self._profile_blocked.add(key)
                    self._update_asset(key, state="queued", stage="更新当前媒体的字幕")
                    return
                self._update_asset(key, stage="准备音频和歌词")
                await self._cloud_prepare(key, asset, selected, active_paths, prefetch)
                self._lyrics_retries.discard(key)  # a request made during the job asks for no second one
            if not normalization_task.done():
                self._update_asset(key, stage="分析音量")
            await asyncio.shield(normalization_task)
            asset = self._asset(key)
            self._profile_blocked.discard(key)
            self._touch_asset(key)
            self._set_progress(key, "separate", 1, state="skipped" if asset["instrumental_path"] == asset["media_path"] else "complete")
            self._set_progress(key, "lyrics", 1, state="complete")
            self._update_asset(key, state="ready" if asset["lyrics_status"] == "verified" else "partial", stage="可以唱",
                               last_error=None)
        except asyncio.CancelledError:
            asset = self._asset(key)
            if self._profile_matches(asset) and self._saved_lyrics_usable(asset):
                # The earlier result is whole: the song stays as it was before this preparation.
                self._profile_blocked.discard(key)
                self._update_asset(key, state="ready" if asset["lyrics_status"] == "verified" else "partial", stage="可以唱")
            else:
                self._update_asset(key, state="queued", stage="等待继续准备")
            raise
        except Exception as error:
            self._set_progress(key, active_stage, None, state="failed")
            try:
                directory = ROOT / "data/controller/logs"
                directory.mkdir(parents=True, exist_ok=True)
                (directory / (secrets.token_hex(8) + ".log")).write_text(repr(error))
            except OSError:
                # A missing diagnostic copy must not leave the song looking
                # like it is still preparing, without an error or Retry.
                pass
            asset = self._asset(key)
            # A song whose earlier result is still whole stays singable with it.
            has_stems = self._profile_matches(asset) and Path(asset["instrumental_path"]).is_file()
            sung = has_stems and asset["lyrics_status"] == "verified" and self._saved_lyrics_usable(asset)
            reason = (DOWNLOAD_ERRORS.get(getattr(error, "error_code", None), "这个版本下载失败，请重试或选择其他版本。")
                      if active_stage == "download" else "准备失败，请重试或选择其他版本。")
            if isinstance(error, TimeoutError) and active_stage == "download":
                reason = DOWNLOAD_ERRORS["TIMEOUT"]
            # Worker errors arrive as PreparationProcessError naming the original type.
            error_type = getattr(error, "error_type", type(error).__name__)
            if error_type in ("PolicyServiceError", "SubscriptionError", "CloudSongError"):
                from karoki.subscription_client import subscription_access
                reason = CLOUD_ERRORS.get(getattr(error, "code", None), CLOUD_ERRORS["UNAVAILABLE"])
                try:
                    if getattr(error, "status", None) in (401, 402):
                        reason = CLOUD_ERRORS["SIGNED_OUT" if error.status == 401 else "NOT_ENTITLED"]
                    access = await asyncio.to_thread(subscription_access)
                    if not access["entitled"]:
                        reason = CLOUD_ERRORS["SIGNED_OUT" if access.get("reason") == "signed_out" else "NOT_ENTITLED"]
                except Exception:
                    logging.getLogger(__name__).warning("Subscription access could not be read", exc_info=True)
            if has_stems:
                # Singable as before, and not prepared again this session unless Retry asks.
                self._profile_blocked.discard(key)
                self._lyrics_retries.discard(key)
                self._session_results.add(str(self._result_dir(asset)))
            self._update_asset(key, state="ready" if sung else "partial" if has_stems else "failed",
                               stage="可以唱" if sung else "歌词暂不可用" if has_stems else "准备失败",
                               last_error=None if sung else reason)
        finally:
            try:
                background_tasks = [task for task in (normalization_task, lookup) if task is not None]
                if background_tasks:
                    for task in background_tasks:
                        if not task.done():
                            task.cancel()
                    drain = asyncio.gather(*background_tasks, return_exceptions=True)
                    cancelled = False
                    while not drain.done():
                        try:
                            await asyncio.shield(drain)
                        except asyncio.CancelledError:
                            cancelled = True
                    if cancelled:
                        raise asyncio.CancelledError
            finally:
                self._song_percent.pop(key, None)
                self._active_cache_paths.difference_update(active_paths)
                self._preparations_changed.set()

    async def _load_current(self, *, refresh_assets: bool = True) -> None:
        snapshot = self.queue.snapshot()
        current = snapshot["current"]
        if current is None:
            if self.loaded_item is not None:
                await self._player_call(self.player.stop)
                # Returning from a requested song starts a fresh demo session.
                self.idle_playback._set_paused(False)
                self.loaded_item = self.loaded_assets = None
                self.loaded_media_path = self.loaded_instrumental_path = self.loaded_subtitle_path = None
            await self.idle_playback.tick()
            await self._update_idle_prompt()
            return
        self.idle_playback.release()
        self.idle_playback.drop_recording()
        await self._update_idle_prompt()
        recovering = self.loaded_item == current["id"]
        if recovering and self.player.process and self.player.process.poll() is None:
            if refresh_assets:
                await self._refresh_current_assets(current)
            return
        key = self.db.execute("SELECT asset_key FROM item_assets WHERE queue_id=?", (current["id"],)).fetchone()[0]
        asset = self._current_playback_asset(key)
        if asset is None:
            failed = self._asset(key)
            if failed["state"] == "failed" and not self._preparation_pending(key, failed):
                # Its repair failed, so it can neither load nor reach EOF. Return
                # it to the waiting list, which offers Retry, and let ready songs start.
                if self.queue.requeue(snapshot["generation"]):
                    await self._load_current(refresh_assets=refresh_assets)
            return
        self._publish_asset_view(key, asset)
        # A per-song waiver can preview aligned reference text, never an ASR
        # transcript in place of missing original lyrics.
        subtitles = self._default_subtitles(current, asset)
        resume = snapshot["resume"]
        if recovering and self.player_state.get("status") in ("playing", "paused"):
            resume = {"position_s": self.player_state.get("position_s") or resume["position_s"],
                      "paused": self.player_state["status"] == "paused",
                      "vocal_mode": self.player_state.get("vocal_mode", resume["vocal_mode"]),
                      "volume": self.player_state.get("volume", resume["volume"])}
        mode = "original" if self._source_accompaniment(asset) else resume["vocal_mode"]
        if mode == "pure_instrumental":
            mode = "instrumental"
        await self._player_call(self.player.load, asset["media_path"], asset["instrumental_path"], subtitles,
                                resume_at=resume["position_s"], paused=resume["paused"],
                                vocal_mode=mode,
                                volume=resume["volume"],
                                normalization_gain_db=await self._normalization_gain(asset["media_path"]),
                                **self._audio_preferences(current["id"]))
        self.loaded_item = current["id"]
        self._failed_subtitle_renders.clear()
        self.loaded_media_path = asset["media_path"]
        self.loaded_instrumental_path = asset["instrumental_path"]
        self.loaded_subtitle_path = subtitles
        self.loaded_subtitle_viewport_aspect = None
        self.loaded_assets = self._asset_signature(asset)
        self.loaded_lyrics_allowed = current["allow_without_lyrics"]
        self._touch_asset(key)
        show_no_lyrics = getattr(self.player, "show_no_lyrics", None)
        if callable(show_no_lyrics):
            try:
                await self._player_call(show_no_lyrics, True)
            except (RuntimeError, OSError, ValueError):
                # Cosmetic output must not reject a successfully loaded song.
                pass
        preference = self.db.execute("SELECT backend FROM lyric_preferences WHERE queue_id=?", (current["id"],)).fetchone()
        japanese = self.db.execute("SELECT display_mode FROM japanese_preferences WHERE queue_id=?", (current["id"],)).fetchone()
        if preference or japanese:
            try:
                await self._switch_lyrics_backend(preference[0] if preference else "auto")
            except (ValueError, OSError, RuntimeError):
                self.db.execute("DELETE FROM lyric_preferences WHERE queue_id=?", (current["id"],))
                try:
                    await self._switch_lyrics_backend("auto")
                except (ValueError, OSError, RuntimeError):
                    document, _ = self._lyrics_document(current)
                    raw = self._japanese_subtitles(current, document, "auto", subtitles)
                    await self._player_call(self.player.set_subtitles, raw)
                    self.loaded_subtitle_path = raw
                    self.loaded_subtitle_viewport_aspect = None
        else:
            await self._switch_lyrics_backend("auto")

        # Natural advancement runs scoring before the next player poll.
        self.player_state = await self._player_call(self.player.state)

    def _asset_signature(self, asset: dict) -> tuple:
        return self._asset_view(asset).get("signature", ())

    async def _refresh_current_assets(self, current: dict) -> None:
        if self._current_playback_asset(self._item_asset_key(current["id"]), preserve_loaded=True) is None:
            return
        document, asset = self._lyrics_document(current)
        signature = self._asset_signature(asset)
        viewport_aspect = None
        if document.get("lines") and self.loaded_subtitle_path:
            width, height = await self._subtitle_viewport_size()
            viewport_aspect = round(width / height, 4)
        # Finishing preparation can allow provisional lyrics without changing any file.
        allowed = current["allow_without_lyrics"]
        if (signature == self.loaded_assets and viewport_aspect == self.loaded_subtitle_viewport_aspect
                and allowed == self.loaded_lyrics_allowed):
            return
        if self.loaded_assets is not None and signature[0] != self.loaded_assets[0]:
            was_source_accompaniment = self.loaded_instrumental_path == self.loaded_media_path
            if self.recording_session is not None and (await self.recording_session.state())["status"] == "recording":
                self.player_state = await self._player_call(self.player.state)
                await self.recording_session.observe(self._recording_context())
                await self.recording_session.stop(notice="伴奏方案已切换，本次录音已结束。")
            await self._player_call(self.player.set_instrumental, asset["instrumental_path"])
            self.loaded_instrumental_path = asset["instrumental_path"]
            if self._source_accompaniment(asset):
                await self._player_call(self.player.set_vocal_mode, "original")
            elif was_source_accompaniment:
                await self._player_call(self.player.set_vocal_mode, "instrumental")
        preference = self.db.execute("SELECT backend FROM lyric_preferences WHERE queue_id=?", (current["id"],)).fetchone()
        backend = preference[0] if preference else "auto"
        try:
            await self._switch_lyrics_backend(backend)
        except ValueError:
            await self._switch_lyrics_backend("auto")
        self.loaded_assets = signature
        self.loaded_lyrics_allowed = allowed
        if viewport_aspect is None:
            self.loaded_subtitle_viewport_aspect = None

    def _checkpoint(self) -> None:
        snapshot = self.queue.snapshot()
        if (not snapshot["current"] or self.loaded_item != snapshot["current"]["id"]
                or self.player_state.get("status") not in ("playing", "paused")):
            return
        resume = snapshot["resume"]
        self.queue.save_playback(snapshot["generation"],
                                 position_s=self.player_state.get("position_s") or 0,
                                 paused=self.player_state["status"] == "paused",
                                 vocal_mode=self.player_state.get("vocal_mode", resume["vocal_mode"]),
                                 volume=self.player_state.get("volume", resume["volume"]))

    async def _screen_feedback(self, text):
        from karoki.app_preferences import read_preferences
        from karoki.localization import translate_feedback
        text = translate_feedback(text, read_preferences(ROOT)["language"])
        function = getattr(self.player, "show_osd", None)
        if callable(function):
            try:
                await self._player_call(function, text)
            except (RuntimeError, OSError, ValueError):
                # Cosmetic output must not undo an accepted playback command.
                pass

    async def _update_idle_prompt(self):
        function = getattr(self.player, "show_idle_prompt", None)
        if not callable(function):
            return
        preview = self.idle_playback.current
        showing = getattr(self.player, "showing_idle_image", None)
        stage = callable(showing) and showing() is True
        enabled = self.queue.snapshot()["current"] is None and (preview is not None or stage)
        # Each native load clears the HUD prompt, so key it to the load, not the repeated video.
        signature = (preview["playback_id"] if preview else "idle-image",
                     id(getattr(self.player, "process", None))) if enabled else None
        if signature == self._idle_prompt_signature:
            return
        try:
            await self._player_call(function, enabled)
        except (RuntimeError, OSError, ValueError):
            pass
        self._idle_prompt_signature = signature

    async def _show_now_next(self):
        from karoki.app_preferences import read_preferences
        language = read_preferences(ROOT)["language"]
        set_language = getattr(self.player, "set_interface_language", None)
        language_session = (language, id(getattr(self.player, "process", None)))
        if callable(set_language) and language_session != getattr(self, "_interface_language", None):
            try:
                await self._player_call(set_language, language)
            except (RuntimeError, OSError, ValueError):
                pass
            else:
                self._interface_language = language_session
                self._hud_signature = None
                self._idle_prompt_signature = None
        await self._update_idle_prompt()
        function = getattr(self.player, "show_now_next", None)
        if not callable(function):
            return
        snapshot = self.queue.snapshot()
        current = snapshot["current"]
        if current is None:
            if self._hud_signature is not None:
                try:
                    await self._player_call(function, "")
                except (RuntimeError, OSError, ValueError):
                    pass
            self._hud_signature = None
            return
        if self.loaded_item != current["id"]:
            return
        waiting = [item for item in snapshot["items"] if item["status"] == "queued"]
        following = next((item for item in waiting if item["ready"]), None)
        signature = (current["id"], current["title"], following["id"] if following else None,
                     following["title"] if following else None)
        now = time.monotonic()
        periodic = self.player_state.get("status") == "playing" and now - self._hud_last_shown >= 45
        if signature == self._hud_signature and not periodic:
            return
        try:
            await self._player_call(function, current["title"], following["title"] if following else None)
        except (RuntimeError, OSError, ValueError):
            pass
        self._hud_signature, self._hud_last_shown = signature, now

    async def _drive(self) -> None:
        while not self._closed:
            try:
                async with self.play_lock:
                    self._reconcile_preparations()
                    self.queue.start_next()
                    self._record_play_history()
                    # Read EOF before refreshing the completed song's assets.
                    await self._load_current(refresh_assets=False)
                    if self.queue.snapshot()["current"] is not None:
                        self.player_state = await self._player_call(self.player.state)
                    if self.recording_session is not None:
                        await self.recording_session.observe(self._recording_context())
                    self._checkpoint()
                    snapshot = self.queue.snapshot()
                    # A new current item may still be waiting for its cache;
                    # EOF then belongs to the previously loaded song.
                    eof = bool(snapshot["current"] and self.loaded_item == snapshot["current"]["id"]
                               and self.player_state.get("eof")
                               and not (self.learning and self.learning["item_id"] == snapshot["current"]["id"]))
                    if eof and self.recording_session is not None:
                        await self.recording_session.stop()
                    if eof and await self._hold_for_summary(snapshot["current"]):
                        pass  # the next song waits while the stage shows the scoring summary
                    elif eof:
                        self.queue.finish(snapshot["generation"])
                        self._record_play_history()
                        self._release_playback_profile(snapshot["current"]["id"])
                        self._cache_last_sweep = 0
                        await self._load_current()
                    elif snapshot["current"]:
                        await self._refresh_current_assets(snapshot["current"])
                    await self._show_now_next()
                    await self._sync_scoring()
                    # Preparation completion and playback transitions mark the
                    # inventory dirty; unchanged playback needs no file sweep.
                    waiting = self.queue.snapshot()
                    ready_song = any(item["status"] == "queued" and item["ready"] for item in waiting["items"])
                    if (self._cache_last_sweep == 0 and waiting["current"] is None
                            and not ready_song and not self._cache_busy()):
                        await self._cleanup_cache_locked()
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.getLogger(__name__).exception("Playback driver iteration failed")
                self.player_state = {"status": "failed", "vocal_mode": self.player.vocal_mode,
                                     "lyrics_visible": self.player_state.get("lyrics_visible", True),
                                     "error": "播放中断，请切歌"}
            await asyncio.sleep(0.5)

    def _public_queue_item(self, item: dict, *, asset_fields=None) -> dict:
        key_row = self.db.execute("SELECT asset_key FROM item_assets WHERE queue_id=?", (item["id"],)).fetchone()
        public = {name: item[name] for name in (
            "id", "title", "source", "status", "media_ready", "instrumental_ready", "lyrics_ready",
            "allow_without_lyrics", "ready", "priority",
        )}
        item_fields = set(public)
        if key_row and asset_fields is not None and key_row[0] in asset_fields:
            return public | asset_fields[key_row[0]]
        asset = self._asset(key_row[0]) if key_row else None
        view = self._asset_view(asset)
        public.update({"prepare_state": asset["state"] if asset else "queued",
                       "stage": asset["stage"] if asset else "等待准备",
                       "last_error": asset["last_error"] if asset else None,
                       "error_hint": asset["last_error"] if asset and asset["last_error"] in QUEUE_ERROR_HINTS else None,
                       "lyric_has_text": False})
        if asset and asset["state"] == "preparing":
            key = asset["key"]
            download = self._progress.get(key, {}).get("download", {}).get("fraction") or 0
            public["prepare_percent"] = self._song_percent.get(key, int(15 * download))
        metadata = json.loads(asset["selected"]) if asset else {}
        public.update({name: metadata.get(name) for name in (
            "thumbnail_url", "artist", "album", "uploader", "duration_ms", "media_kind")})
        from karoki.instrumental_detection import instrumental_hint
        public["instrumental_hint"] = instrumental_hint(metadata)["hinted"]
        public["instrumental_detection"] = (metadata.get("instrumental_detection") or {}).get("status")
        public["source_accompaniment"] = view.get("source_accompaniment", False)
        public["version_kind"] = song_version(metadata)
        if asset and asset["lyrics_path"]:
            lyrics = view.get("lyrics", {})
            public["lyric_has_text"] = lyrics.get("has_text", False)
            public["lyrics_reason"] = lyrics.get("availability_reason") or (
                "provisional_alignment" if lyrics.get("has_lines") and asset["lyrics_status"] != "verified" else None)
        public.update(self._song_availability(asset))
        if key_row and asset_fields is not None:
            asset_fields[key_row[0]] = {name: value for name, value in public.items() if name not in item_fields}
        return public

    async def state(self) -> dict:
        snapshot = self.queue.snapshot()
        asset_fields = {}
        items = [self._public_queue_item(item, asset_fields=asset_fields) for item in snapshot["items"]
                 if item["status"] in ("queued", "playing")]
        current_id = snapshot["current"]["id"] if snapshot["current"] else None
        current = next((i for i in items if i["id"] == current_id), None)
        if current:
            current["language"] = self._lyrics_document(current)[0].get("language")
        lyric_lines = self._lyric_lines(current)
        player = self.player_state
        if current and current_id != self.loaded_item:
            # The queue advances before the new track finishes loading.
            player = player | {"pitch_semitones": self._audio_preferences(current_id)["pitch_semitones"]}
        return {"generation": snapshot["generation"], "current": current,
                "idle_preview": self.idle_playback.current,
                "items": items, "player": player, "join_url": self.join_url,
                "song_availability": {key: {name: fields[name] for name in (
                    "local_available", "preparation_complete")}
                    for key, fields in asset_fields.items()},
                "lyric_lines": lyric_lines,
                "notes_available": bool(lyric_lines and self._asset_view(self._lyrics_document(current)[1]).get("vocal_pitch")),
                "lyric_ending_cue": self._lyric_ending_cue(current),
                "scoring": {"enabled": self._scoring_settings()["enabled"], "status": self._scoring_status()},
                "learning": ({name: self.learning.get(name) for name in ("item_id", "status")}
                             | {"running": bool(self.learning.get("runner") and self.learning["runner"].running)}) if self.learning else None,
                **self._lyrics_backend_state(current)}

    def _audio_preferences(self, item_id: int) -> dict:
        pitch = self.db.execute("SELECT semitones FROM pitch_preferences WHERE queue_id=?", (item_id,)).fetchone()
        sync = self.db.execute("SELECT sync_offset_ms FROM audio_settings WHERE id=1").fetchone()
        return {"pitch_semitones": pitch[0] if pitch else 0, "sync_offset_ms": sync[0] if sync else 0}

    async def _normalization_gain(self, media_path: str) -> float:
        from karoki.loudness import prepare_loudness
        # Measurement can overlap model work, but only one source is decoded
        # at a time. Worker cancellation drains its thread before releasing.
        async with self._normalization_slot:
            report = await self._worker_call(prepare_loudness, media_path)
        return report["gain_db"]

    def _subtitle_preferences(self) -> dict:
        from karoki.subtitle_style import validate_style
        row = self.db.execute("SELECT payload FROM subtitle_settings WHERE id=1").fetchone()
        settings = json.loads(row[0]) if row else {}
        # Lift previously valid small sizes into the new selectable range.
        if type(settings.get("font_size")) is int and 36 <= settings["font_size"] < 48:
            settings["font_size"] = 48
        return validate_style(settings)

    async def subtitle_style(self) -> dict:
        from karoki.subtitle_style import available_fonts
        return {"style": self._subtitle_preferences(), "fonts": available_fonts(),
                "japanese_display": self._japanese_preference(None)}

    async def _subtitle_viewport_size(self) -> tuple[int, int]:
        function = getattr(self.player, "subtitle_viewport_size", None)
        return await self._player_call(function) if callable(function) else (1920, 1080)

    async def _styled_subtitles(self, current, document, backend, mode, path, *, style=None):
        if path is None:
            return path
        settings = style or self._subtitle_preferences()
        result = document.get("alternatives", {}).get(backend, document) if backend != "auto" else document
        if not result.get("lines"):
            return path
        target = ROOT / "data/controller/subtitles" / str(current["id"]) / f"{backend}-{mode}.ass"
        target.parent.mkdir(parents=True, exist_ok=True)
        viewport_size = await self._subtitle_viewport_size()
        from karoki.app_preferences import read_preferences
        from karoki.subtitle_render import render_styled_subtitles
        self.loaded_subtitle_viewport_aspect = round(viewport_size[0] / viewport_size[1], 4)
        render = (current["id"], path, backend, mode, json.dumps(settings, sort_keys=True), tuple(viewport_size))
        if render in self._failed_subtitle_renders:
            return path
        try:
            await self._worker_call(render_styled_subtitles, document, backend, mode, target, settings, viewport_size,
                                    read_preferences(ROOT)["language"])
        except (ValueError, RuntimeError, OSError):
            # The lyrics checked at preparation show in the default style, and the screen says so.
            # Another style or window size renders again; the next load of a song tries afresh.
            logging.getLogger(__name__).exception("Styled subtitles could not be rendered for item %s", current["id"])
            self._failed_subtitle_renders.add(render)
            await self._screen_feedback(SUBTITLE_RENDER_FAILED)
            return path
        return str(target)

    async def set_subtitle_style(self, style: dict, generation: int, request_id: str,
                                 japanese_display: str | None = None) -> dict:
        from karoki.subtitle_style import validate_style
        settings = validate_style(style)
        if japanese_display is not None and japanese_display not in dict(JAPANESE_DISPLAYS):
            raise ValueError("Unknown Japanese display mode")
        async with self.play_lock:
            payload = json.dumps(["subtitle_style", generation, settings]
                                 + ([japanese_display] if japanese_display is not None else []), sort_keys=True)
            previous = self.db.execute("SELECT payload FROM control_requests WHERE request_id=?", (request_id,)).fetchone()
            if previous:
                if previous[0] != payload:
                    raise ValueError("Control request ID was reused with different parameters")
                return await self.subtitle_style()
            snapshot = self.queue.snapshot()
            if generation != snapshot["generation"]:
                return await self.subtitle_style()
            if snapshot["current"]:
                current = snapshot["current"]
                document, asset = self._lyrics_document(current)
                selected = self.db.execute("SELECT backend FROM lyric_preferences WHERE queue_id=?", (current["id"],)).fetchone()
                backend = selected[0] if selected else "auto"
                base = self._default_subtitles(current, asset) if backend == "auto" else document.get("alternatives", {}).get(backend, {}).get("ass_path")
                # Use the requested or saved display mode; a variant that
                # failed at preparation falls back to the original text.
                mode = japanese_display or self._japanese_preference(current)
                if document.get("language") == "ja" and mode not in self._japanese_variants(document, backend):
                    mode = "original"
                path = await self._styled_subtitles(current, document, backend, mode, base, style=settings)
                await self._player_call(self.player.set_subtitles, path)
                self.loaded_subtitle_path = path
            self.db.execute("INSERT OR REPLACE INTO subtitle_settings VALUES (1,?)", (json.dumps(settings),))
            if japanese_display is not None:
                self.db.execute("INSERT OR REPLACE INTO japanese_settings VALUES (1,?)", (japanese_display,))
            self.db.execute("INSERT INTO control_requests VALUES (?,?)", (request_id, payload))
        return await self.subtitle_style()

    def _lyric_lines(self, current: dict | None) -> list[dict]:
        document, _ = self._lyrics_document(current)
        preference = self.db.execute("SELECT backend FROM lyric_preferences WHERE queue_id=?", (current["id"],)).fetchone() if current else None
        selected = preference[0] if preference else "auto"
        result = document.get("alternatives", {}).get(selected, document) if selected != "auto" else document
        # The phone only needs timing to offer skipping an interlude or ending.
        return [{"index": index, "start_ms": line["start_ms"], "end_ms": line["end_ms"]}
                for index, line in enumerate(result.get("lines", []))
                if isinstance(line.get("text"), str) and isinstance(line.get("start_ms"), (int, float))
                and isinstance(line.get("end_ms"), (int, float))
                and math.isfinite(line["start_ms"] + line["end_ms"]) and 0 <= line["start_ms"] <= line["end_ms"]]

    def _lyric_ending_cue(self, current: dict | None) -> dict | None:
        from karoki.lyrics import end_of_lyrics_cue
        document, _ = self._lyrics_document(current)
        preference = self.db.execute("SELECT backend FROM lyric_preferences WHERE queue_id=?", (current["id"],)).fetchone() if current else None
        result = document.get("alternatives", {}).get(preference[0], document) if preference and preference[0] != "auto" else document
        return result.get("end_of_lyrics_cue") or end_of_lyrics_cue(document | result | {
            "acoustic_assessment": result.get("metrics") or result.get("acoustic_assessment")})

    async def control(self, action: str, generation: int | None = None, vocal_mode: str | None = None,
                      position_s: float | None = None, volume: float | None = None,
                      request_id: str | None = None, backend: str | None = None, display_mode: str | None = None,
                      pitch_semitones: int | None = None, sync_offset_ms: int | None = None,
                      line_index: int | None = None, lyrics_visible: bool | None = None,
                      idle_playback_id: str | None = None) -> dict:
        async with self.play_lock:
            if self.learning is not None and action in ("pause", "resume") and generation == self.queue.snapshot()["generation"]:
                # In learn mode play/pause (room, media keys) starts and pauses the learn run itself.
                async with self._learn_lock:  # after a learn control or exit under way; learn mode may be gone then
                    learning = self.learning
                    runner = learning and learning.get("runner")
                    if action == "resume" and runner is not None:
                        self._start_learn_run(runner)
                    elif action == "pause":
                        await self._stop_learn_run()
                if learning is not None:
                    return await self.state()
                # Learn mode closed meanwhile: play and pause control the song again.
            payload = json.dumps([action, generation, vocal_mode, position_s, volume, backend, idle_playback_id]
                                 + ([display_mode] if display_mode is not None else [])
                                 + ([lyrics_visible] if lyrics_visible is not None else [])
                                 + ([pitch_semitones, sync_offset_ms, line_index] if any(value is not None for value in (pitch_semitones, sync_offset_ms, line_index)) else []))
            if request_id:
                previous = self._control_requests.get(request_id)
                if previous is not None:
                    if previous != payload:
                        raise ValueError("Control request ID was reused with different parameters")
                    return await self.state()
            current = self.queue.snapshot()
            if generation != current["generation"]:
                return await self.state()
            if self._summary is not None:
                self._summary["until"] = 0  # any control of the current song dismisses the summary
            if (self.learning is not None and self.learning.get("task") is not None
                    and action in {"skip", "pause", "resume", "vocal_mode", "restart", "seek", "lyric_seek", "next_lyric"}):
                await self._stop_learn_run()  # the player is the user's again; volume and display keep the run going
            # Idle rotation leaves the queue generation unchanged. Bind song
            # controls to the successful load, including when an asset repeats.
            if action in {"pause", "resume", "skip", "lyrics_visibility", "seek"}:
                if current["current"] is not None:
                    if idle_playback_id is not None:
                        return await self.state()
                else:
                    idle = self.idle_playback.current
                    if not idle_playback_id or not idle or idle_playback_id != idle["playback_id"]:
                        return await self.state()
            if current["current"] is None and action != "lyrics_visibility":
                if action not in {"pause", "resume", "skip", "volume", "seek"}:
                    return await self.state()
                await self.idle_playback.control(action, volume, position_s)
                await self._update_idle_prompt()
                self.player_state = await self._player_call(self.player.state)
                feedback = {"pause": "暂停", "resume": "继续", "skip": "切歌", "seek": "跳转"}
                if action == "volume":
                    feedback[action] = f"音量 {volume:g}"
                await self._screen_feedback(feedback[action])
                if request_id:
                    self._control_requests[request_id] = payload
                return await self.state()
            if action == "skip":
                if self.learning is not None:
                    await self._exit_learning()  # restore the song being left before the next one loads
                if self.recording_session is not None:
                    await self.recording_session.stop(notice=SONG_CHANGED_NOTICE)
                self.queue.skip(generation)
                self._record_play_history()
                self._release_playback_profile(current["current"]["id"])
                self._cache_last_sweep = 0
                await self._load_current()
            elif action in ("pause", "resume"):
                await self._player_call(self.player.pause, action == "pause")
            elif action == "vocal_mode":
                if vocal_mode not in ("original", "instrumental"):
                    raise ValueError("Requested audio mode is not available")
                key = self._item_asset_key(current["current"]["id"])
                source_accompaniment = self._asset_view(self._asset(key)).get("source_accompaniment", False)
                await self._player_call(self.player.set_vocal_mode,
                                        "original" if source_accompaniment else vocal_mode)
            elif action == "restart":
                self.queue.restart(generation)
                await self._seek_scored_playback(0)
            elif action == "seek":
                await self._seek_scored_playback(position_s)
            elif action == "volume":
                await self._player_call(self.player.set_volume, volume)
            elif action == "lyrics_visibility":
                await self._player_call(self.player.set_lyrics_visible, lyrics_visible)
            elif action == "pitch":
                await self._player_call(self.player.set_pitch, pitch_semitones)
                self.db.execute("INSERT OR REPLACE INTO pitch_preferences VALUES (?,?)", (current["current"]["id"], pitch_semitones))
            elif action == "audio_sync":
                await self._player_call(self.player.set_audio_sync, sync_offset_ms)
                self.db.execute("INSERT OR REPLACE INTO audio_settings VALUES (1,?)", (sync_offset_ms,))
            elif action in ("lyric_seek", "next_lyric"):
                lyrics = self._lyric_lines(current["current"])
                if not lyrics:
                    raise ValueError("这首歌暂时没有可跳转的歌词时间。")
                if action == "lyric_seek":
                    line = next((line for line in lyrics if line["index"] == line_index), None)
                    if line is None:
                        raise ValueError("歌词行已改变，请刷新后重试。")
                    target = max(0, line["start_ms"] / 1000 - 1)
                    await self._seek_scored_playback(target)
                else:
                    player = await self._player_call(self.player.state)
                    position = player.get("position_s")
                    known_position = type(position) in (int, float) and math.isfinite(position) and position >= 0
                    clock = position * 1000 if known_position else 0
                    active = any(line["start_ms"] <= clock < line["end_ms"] for line in lyrics)
                    line = next((line for line in sorted(lyrics, key=lambda row: row["start_ms"])
                                 if line["start_ms"] > clock), None)
                    cue = self._lyric_ending_cue(current["current"])
                    ending = (line is None and cue and cue.get("kind") == "section_end"
                              and type(cue.get("start_ms")) in (int, float) and math.isfinite(cue["start_ms"])
                              and clock >= cue["start_ms"])
                    gap = line is not None and line["start_ms"] - clock > 3000
                    if not known_position or active or not (gap or ending):
                        # A stale click must not cut sung words or turn a later
                        # retry into a different interlude navigation request.
                        self.player_state = player
                        if request_id:
                            self._control_requests[request_id] = payload
                        return await self.state()
                    if line is None:
                        if self.recording_session is not None:
                            await self.recording_session.stop(notice=SONG_CHANGED_NOTICE)
                        self.queue.skip(generation)
                        self._record_play_history()
                        self._release_playback_profile(current["current"]["id"])
                        self._cache_last_sweep = 0
                        await self._load_current()
                    else:
                        start = line["start_ms"] / 1000
                        await self._seek_scored_playback(start - 3)
            elif action == "lyrics_backend":
                await self._switch_lyrics_backend(backend)
            elif action == "japanese_display":
                await self._switch_japanese_display(display_mode)
            else:
                raise ValueError("Unknown playback action")
            self.player_state = await self._player_call(self.player.state)
            if self.recording_session is not None:
                await self.recording_session.observe(self._recording_context())
            self._checkpoint()
            feedback = {"skip": "切歌", "pause": "暂停", "resume": "继续", "restart": "重唱",
                        "seek": "跳转", "lyric_seek": "跳转歌词", "next_lyric": "跳过间奏",
                        "vocal_mode": "原唱" if vocal_mode == "original" else "伴奏",
                        "lyrics_visibility": "歌词已显示" if lyrics_visible else "歌词已隐藏"}
            if action == "vocal_mode" and source_accompaniment:
                feedback[action] = "伴奏版本"
            if action == "pitch":
                tone = pitch_semitones / 2
                feedback[action] = "原调" if tone == 0 else f"升降调 {tone:+g} 全音"
            elif action == "volume":
                feedback[action] = f"音量 {volume:g}"
            if action in feedback:
                await self._screen_feedback(feedback[action])
            await self._show_now_next()
            if request_id:
                self._control_requests[request_id] = payload
        return await self.state()

    async def prioritize(self, item_id: int) -> dict:
        self.queue.prioritize(item_id)
        self._preparations_changed.set()
        await self._screen_feedback("顶歌")
        await self._show_now_next()
        return await self.state()

    async def reorder(self, item_ids: list[int]) -> dict:
        self.queue.reorder(item_ids)
        self._preparations_changed.set()
        await self._show_now_next()
        return await self.state()

    async def retry(self, item_id: int) -> dict:
        row = self.db.execute("SELECT status FROM queue_items WHERE id=?", (item_id,)).fetchone()
        if row is None:
            raise KeyError(item_id)
        if row[0] != "queued":
            raise ValueError("Only waiting songs can be retried")
        key = self.db.execute("SELECT asset_key FROM item_assets WHERE queue_id=?", (item_id,)).fetchone()[0]
        task = self.tasks.get(key)
        if task and not task.done():
            return await self.state()
        asset = self._asset(key)
        # A song whose files are all there but whose lyrics cannot be read is prepared again too.
        if (asset["state"] == "ready" and not self._missing_assets(asset)
                and self._asset_view(asset).get("lyrics", {}).get("has_lines")):
            return await self.state()
        if not self._missing_assets(asset):
            self._lyrics_retries.add(key)
        self._update_asset(key, state="queued", stage="等待重试", last_error=None)
        self._schedule(key)
        return await self.state()

    def _microphone(self):
        if self.microphone is None:
            from karoki.microphone import DualMicrophoneManager
            self.microphone = DualMicrophoneManager(recording_root=ROOT / "data/recordings",
                                                     settings_path=ROOT / "data/controller/microphones.json")
        return self.microphone

    def _recording(self):
        if self.recording_session is None:
            from karoki.recording_session import RecordingSession
            self.recording_session = RecordingSession(root=ROOT / "data/recordings", microphone_manager=self._microphone(),
                mpv_path=MPV)
        return self.recording_session

    def _recording_context(self) -> dict:
        snapshot = self.queue.snapshot()
        current = snapshot["current"]
        context = {"generation": snapshot["generation"], "item_id": current["id"] if current else None,
                   "title": current["title"] if current else "", "player": dict(self.player_state),
                   "monotonic_ns": time.monotonic_ns()}
        if current:
            row = self.db.execute("SELECT asset_key FROM item_assets WHERE queue_id=?", (current["id"],)).fetchone()
            asset = self._asset(row[0])
            loaded = self.loaded_item == current["id"]
            context.update(media_path=self.loaded_media_path if loaded else asset["media_path"],
                           instrumental_path=self.loaded_instrumental_path if loaded else asset["instrumental_path"])
        return context

    async def recording_state(self) -> dict:
        state = await self._recording().state()
        return state | {"can_start": bool(state.get("can_start") and self.queue.snapshot()["current"] is not None)}

    async def recording_control(self, action: str, generation: int, request_id: str) -> dict:
        async with self.play_lock:
            payload = json.dumps(["recording", action, generation])
            previous = self.db.execute("SELECT payload FROM control_requests WHERE request_id=?", (request_id,)).fetchone()
            if previous:
                if previous[0] != payload:
                    raise ValueError("Control request ID was reused with different parameters")
                return await self.recording_state()
            session = self._recording()
            if action == "start":
                if self.learning is not None:
                    raise ValueError("Leave learn mode before recording the song")
                if generation != self.queue.snapshot()["generation"] or self.queue.snapshot()["current"] is None:
                    return await self.recording_state()
                self.player_state = await self._player_call(self.player.state)
                result = await session.start(self._recording_context())
            elif action == "stop":
                if generation != (await session.state()).get("generation"):
                    return await self.recording_state()
                self.player_state = await self._player_call(self.player.state)
                await session.observe(self._recording_context())
                result = await session.stop()
            else:
                raise ValueError("Unknown recording action")
            self.db.execute("INSERT INTO control_requests VALUES (?,?)", (request_id, payload))
            return result

    async def recording_audio(self, recording_id: str):
        return await self._recording().audio(recording_id)

    async def recordings(self):
        return {"recordings": await self._recording().history()}

    async def delete_recording(self, recording_id: str) -> dict:
        async with self.play_lock:
            if (self.idle_playback.current or {}).get("recording_id") == recording_id:
                raise ValueError("Stop this recording on the player before deleting it")
            await self._recording().delete(recording_id)
        return await self.recordings()

    async def play_recording(self, recording_id: str) -> dict:
        async with self.play_lock:
            if self.queue.snapshot()["current"] is not None:
                raise ValueError("Finish the current song before playing a recording")
            path, title = await self._recording().audio(recording_id)
            self.idle_playback.play_recording(recording_id, path, title)
            await self._load_current()
            current = self.idle_playback.current
            if not current or current.get("recording_id") != recording_id:
                raise RuntimeError("The player could not open the recording")
        return await self.state()

    async def reveal_recording(self, recording_id: str) -> dict:
        path = await self._recording().location(recording_id)
        if os.name == "nt":
            import subprocess
            subprocess.Popen(["explorer.exe", "/select,", str(path)])
            return {"revealed": True}
        process = await asyncio.create_subprocess_exec("open", "-R", str(path), stdin=asyncio.subprocess.DEVNULL,
                                                       stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        if await asyncio.wait_for(process.wait(), 10):
            raise RuntimeError("Finder could not show the recording")
        return {"revealed": True}

    async def microphone_state(self) -> dict:
        return await self._microphone().state()

    async def microphone_control(self, action: str, **parameters) -> dict:
        if action == "gain":
            # Older controllers may still send an input gain adjustment. Use the system input level.
            return await self.microphone_state()
        return await self._microphone().control(action, **parameters)

    async def presentation(self) -> dict:
        return {"mode": self.presentation_mode,
                "available": not getattr(self.player, "headless", False) and callable(getattr(self.player, "set_presentation", None))}

    async def set_presentation(self, mode: str) -> dict:
        if mode not in {"separate", "split"}:
            raise ValueError("Unknown player presentation mode")
        async with self.play_lock:
            await self._player_call(self.player.set_presentation, mode)
            self.db.execute("INSERT OR REPLACE INTO presentation_settings VALUES (1,?)", (mode,))
            self.presentation_mode = mode
            await self._open_desktop_player()
        return await self.presentation()

    async def _open_desktop_player(self) -> None:
        """Open the idle stage in either desktop layout, including with an empty queue."""
        start = getattr(self.player, "start", None)
        if getattr(self.player, "headless", False) or not callable(start):
            return
        try:
            await self._player_call(start)
        except (RuntimeError, OSError):
            logging.getLogger(__name__).exception("The desktop player could not open")

    async def clear_queue(self) -> dict:
        self.queue.clear_waiting()
        self._reconcile_preparations()
        await self._screen_feedback("清空候场")
        await self._show_now_next()
        return await self.state()

    async def cancel(self, item_id: int) -> dict:
        self.queue.cancel(item_id)
        self._reconcile_preparations()
        await self._screen_feedback("取消点歌")
        await self._show_now_next()
        return await self.state()

    async def close(self) -> None:
        self._closed = True

        async def finish(action, *args, **kwargs):
            try:
                result = action(*args, **kwargs)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                name = getattr(action, "__qualname__", type(action).__qualname__)
                logging.getLogger(__name__).exception("Shutdown step failed: %s", name)

        await finish(self._exit_learning)
        await finish(self._stop_scoring)
        if self.driver:
            self.driver.cancel()
        if self.route_driver:
            self.route_driver.cancel()
        if self._version_watch:
            self._version_watch.cancel()
        for task in list(self.tasks.values()):
            task.cancel()
        await asyncio.gather(*(list(self.tasks.values())
                              + [task for task in (self.driver, self.route_driver, self._version_watch)
                                 if task]), return_exceptions=True)
        await asyncio.gather(*list(self._player_calls), return_exceptions=True)
        for task in list(self._process_calls):
            task.cancel()
        await asyncio.gather(*list(self._worker_calls), return_exceptions=True)
        await asyncio.gather(*(finish(process.close) for process in (
            self._lyrics_process, self._presentation_process)))
        if self.recording_session is not None:
            await finish(self.recording_session.close)
        if self.microphone is not None:
            await finish(self.microphone.close)
        await finish(self._player_call, self.player.close)
        await finish(self._player_executor.shutdown, wait=False)
        await finish(self.queue.close)
        await finish(self.db.close)
        _retain_lyric_documents(ROOT, ())

    def _scoring_settings(self) -> dict:
        row = self.db.execute("SELECT enabled, offset_ms FROM scoring_settings WHERE id=1").fetchone()
        return {"enabled": bool(row[0]), "offset_ms": int(row[1])} if row else {"enabled": False, "offset_ms": 0}

    def _scoring_status(self) -> str:
        if not self._scoring_settings()["enabled"]:
            return "off"
        current = self.queue.snapshot()["current"]
        if current is None:
            return "idle"
        source = self._notes_source(current)
        if self._scoring_unavailable == (current["id"], source):
            return "unavailable"
        if self._scoring_retry is not None and self._scoring_retry[:2] == (current["id"], source):
            return "retrying"
        session = self.scoring
        if session is None or session.item_id != current["id"]:
            return "preparing"
        managers = self.microphone.channel_managers() if self.microphone is not None else {}
        return "ready" if any(m._status.get("pitch_streaming") for m in managers.values()) else "no_microphone"

    async def scoring_state(self) -> dict:
        return {**self._scoring_settings(), "status": self._scoring_status()}

    async def set_scoring(self, enabled: bool | None = None, offset_ms: int | None = None) -> dict:
        settings = self._scoring_settings()
        if enabled is not None:
            settings["enabled"] = bool(enabled)
        if enabled:
            self._scoring_retry = None  # turning scoring on retries the notes now
        if offset_ms is not None:
            if type(offset_ms) is not int or not -500 <= offset_ms <= 500:
                raise ValueError("Scoring offset must be between -500 and 500 ms")
            settings["offset_ms"] = offset_ms
        self.db.execute("INSERT OR REPLACE INTO scoring_settings(id, enabled, offset_ms) VALUES (1, ?, ?)",
                        (int(settings["enabled"]), settings["offset_ms"]))
        if self.scoring is not None:
            self.scoring.offset_s = settings["offset_ms"] / 1000
        if not settings["enabled"] and self.learning is None:  # learn mode keeps its own session
            await self._stop_scoring()
        return await self.scoring_state()

    async def _sync_scoring(self) -> None:
        """Run a scoring session for the loaded, playing song while scoring is on."""
        current = self.queue.snapshot()["current"]
        if self.learning is not None:
            if current is None or current["id"] != self.learning["item_id"]:
                await self._exit_learning(song_changed=self.loaded_item != self.learning["item_id"])
            else:
                if self.scoring is not None:
                    self.scoring.set_transpose(self.player_state.get("pitch_semitones") or 0)
                await self._ensure_pitch_streaming()
                return
        active = (self._scoring_settings()["enabled"] and current is not None and self.loaded_item == current["id"]
                  and self.player_state.get("status") in ("playing", "paused"))
        if not active:
            await self._stop_scoring()
            return
        summary = self._summary
        if summary is not None and summary["item_id"] == current["id"] and time.monotonic() < summary["until"]:
            return  # the song ended; its summary is showing
        session, source = self.scoring, self._notes_source(current)
        if session is not None and (session.item_id != current["id"] or session.source != source):
            await self._stop_scoring()
            session = None
        if session is None:
            retry = self._scoring_retry
            waiting = retry is not None and retry[:2] == (current["id"], source) and time.monotonic() < retry[2]
            if (self._scoring_unavailable != (current["id"], source) and not waiting
                    and (self._scoring_task is None or self._scoring_task.done())):
                self._scoring_task = asyncio.create_task(self._start_scoring(current))
            return
        session.set_transpose(self.player_state.get("pitch_semitones") or 0)
        await self._ensure_pitch_streaming()

    async def _ensure_pitch_streaming(self) -> None:
        """Stream pitch from every enabled microphone into the current session."""
        session = self.scoring
        if session is None or self.microphone is None:
            return
        for channel, manager in self.microphone.channel_managers().items():
            if not manager._status["running"]:
                continue
            # Set the sink even when the stream is on: a failed stop leaves it on with no sink.
            if getattr(manager.pitch_sink, "func", None) != session.add:
                manager.pitch_sink = functools.partial(session.add, channel)
            if not manager._status.get("pitch_streaming"):
                await manager.set_pitch_streaming(True)

    def _notes_source(self, current: dict) -> tuple:
        """The shown lyrics a session's notes come from: backend choice and the lyrics file's path and mtime."""
        preference = self.db.execute("SELECT backend FROM lyric_preferences WHERE queue_id=?", (current["id"],)).fetchone()
        row = self.db.execute("SELECT a.lyrics_path FROM item_assets i JOIN assets a ON a.key=i.asset_key WHERE i.queue_id=?",
                              (current["id"],)).fetchone()
        path = row[0] if row else None
        try:
            mtime = Path(path).stat().st_mtime_ns if path else None
        except OSError:
            mtime = None
        return preference[0] if preference else "auto", path, mtime

    def _shown_document(self, current: dict, remember: bool = True) -> tuple[dict, dict | None, str, str | None]:
        """The shown lyrics document, its asset, the chosen backend, and the vocal stem."""
        document, asset = self._lyrics_document(current, remember)
        preference = self.db.execute("SELECT backend FROM lyric_preferences WHERE queue_id=?", (current["id"],)).fetchone()
        selected = preference[0] if preference else "auto"
        document = document.get("alternatives", {}).get(selected, document) if selected != "auto" else document
        return document, asset, selected, (self._alignment_vocal_path(asset) if asset else None)

    async def _song_notes(self, current: dict) -> tuple[dict | None, dict, dict | None]:
        """The written notes of the shown lyrics, the shown document, and the asset (None notes when the song has none)."""
        from karoki import cloud_result
        document, asset, selected, _ = self._shown_document(current)
        notes = None
        if asset and document.get("lines") and selected == "auto" and self._has_song_notes(asset):
            notes = await asyncio.to_thread(cloud_result.notes, self._result_dir(asset))
        return notes, document, asset

    async def _start_scoring(self, current: dict) -> None:
        from karoki.scoring_session import ScoringSession
        source = self._notes_source(current)
        try:
            notes, _, _ = await self._song_notes(current)
        except Exception as error:
            logging.getLogger(__name__).exception("Song notes could not be written")
            if isinstance(error, ValueError):  # the notes file is not valid JSON
                self._scoring_unavailable = (current["id"], source)
                return
            # A passing failure keeps the song scorable.
            self._scoring_retry = (current["id"], source, time.monotonic() + 30)
            return
        latest = self.queue.snapshot()["current"]
        if (latest is None or latest["id"] != current["id"] or not self._scoring_settings()["enabled"]
                or self.learning is not None):
            return
        if notes is None:
            self._scoring_unavailable = (current["id"], source)
            return
        session = ScoringSession(current["id"], notes, transpose=self.player_state.get("pitch_semitones") or 0,
                                 offset_s=self._scoring_settings()["offset_ms"] / 1000)
        session.source = source
        self._summary = None  # a new run of the song gets its own summary
        self._scoring_retry = None  # the retry worked: the status follows the session again
        self.scoring = session
        self._scoring_clock_task = asyncio.create_task(self._scoring_clock(session))

    async def _scoring_clock(self, session) -> None:
        while self.scoring is session:
            take = session.takes
            try:
                # audio-pts is the song second being heard; time-pos follows the video and audio-delay.
                position, stamp = await self._player_call(self._stamped_property, "audio-pts")
                if not isinstance(position, (int, float)):
                    position, stamp = await self._player_call(self._stamped_property, "time-pos")
                    if isinstance(position, (int, float)):
                        position -= (self.player_state.get("sync_offset_ms") or 0) / 1000
                paused = await self._player_call(self.player.property, "pause", True)
            except (RuntimeError, OSError):
                position, paused, stamp = None, True, time.monotonic()
            # The whole poll (including fallback position and pause) must belong to one take.
            if self.scoring is session and take == session.takes:
                session.sample_clock(stamp, position if isinstance(position, (int, float)) else None, not paused)
            await asyncio.sleep(0.05)

    def _stamped_property(self, name: str) -> tuple:
        """A player property and the monotonic time it was read, timed after the player lock is held."""
        before = time.monotonic()
        value = self.player.property(name)
        return value, (before + time.monotonic()) / 2

    async def _stop_scoring(self) -> None:
        session, self.scoring = self.scoring, None
        for task in (self._scoring_task, self._scoring_clock_task):
            if task is not None and task is not asyncio.current_task() and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        self._scoring_task = self._scoring_clock_task = None
        if session is not None and self.microphone is not None:
            for manager in self.microphone.channel_managers().values():
                manager.pitch_sink = None
                await manager.set_pitch_streaming(False)

    async def _hold_for_summary(self, current: dict) -> bool:
        """At a natural end, keep the finished song current while its scoring summary shows."""
        summary = self._summary
        if summary is None or summary["item_id"] != current["id"]:
            session = self.scoring
            result = session.summary() if session is not None and session.item_id == current["id"] else None
            await self._stop_scoring()
            if result is None:
                return False
            self._summary = summary = {"item_id": current["id"], "title": current["title"], **result,
                                       "until": time.monotonic() + SUMMARY_S}
        return time.monotonic() < summary["until"]

    def _learn_settings(self) -> dict:
        from karoki.learning import default_steps, validate_steps
        row = self.db.execute("SELECT payload FROM learn_settings WHERE id=1").fetchone()
        try:
            saved = json.loads(row[0]) if row else {}
            bars = saved.get("bars", 0)
            count = saved.get("count_in", False if row else "smart")
            preferred = bars or saved.get("preferred_bars", 4)
            return {"steps": validate_steps(saved.get("steps", default_steps())),
                    "count_in": count if count in get_args(CountMode) else count is True,
                    "preferred_bars": preferred if type(preferred) is int and 1 <= preferred <= 10000 else 4,
                    "bars": bars if type(bars) is int and 0 <= bars <= 10000 else 0,
                    "padded": saved.get("padded") is True, "auto_next": saved.get("auto_next", True) is not False}
        except (ValueError, TypeError, KeyError, AttributeError):
            return {"steps": validate_steps(default_steps()), "bars": 0, "preferred_bars": 4,
                    "count_in": False, "padded": False, "auto_next": True}

    def _save_learn_settings(self, settings: dict) -> None:
        self.db.execute("INSERT OR REPLACE INTO learn_settings(id, payload) VALUES (1, ?)", (json.dumps(settings),))

    def _learn_state(self) -> dict | None:
        learning = self.learning
        if learning is None:
            return None
        runner = learning.get("runner")
        managers = self.microphone.channel_managers().values() if self.microphone is not None else []
        state = {"item_id": learning["item_id"], "status": learning["status"], "phase": learning.get("phase"),
                 "error": learning.get("error"), "download_percent": learning.get("download_percent"),
                 "sheet_id": learning.get("sheet_id"), "microphones": sum(bool(m._status["running"]) for m in managers)}
        if runner is not None:
            state.update(bars=learning.get("bars", 0), max_bars=learning.get("max_bars", 0),
                         preferred_bars=learning.get("preferred_bars", 4),
                         count_in=runner.count_in, count_beats=runner.count_beats(runner.line),
                         line=runner.line, lines=len(runner.lines), running=runner.running, padded=runner.padded,
                         auto_next=runner.auto_next, steps=runner.steps, step=runner.current["id"] if runner.current else None,
                         note=runner.note, scores={str(k): round(v) for k, v in runner.scores.items()})
            if self.scoring is not None:
                state["line_notes"] = self.scoring.line_notes(runner.line)
        return state

    async def learn_state(self) -> dict:
        return {"learning": self._learn_state()}

    async def learn(self, action: str, line: int | None = None, steps: list | None = None,
                    padded: bool | None = None, auto_next: bool | None = None, count_in: bool | CountMode | None = None,
                    bars: int | None = None) -> dict:
        """Learn mode controls: enter, exit, select, start, stop, next, previous, steps, settings."""
        async with self._learn_lock:  # one control at a time: a double click must not race the run it restarts
            return await self._learn_action(action, line, steps, padded, auto_next, count_in, bars)

    async def _learn_action(self, action: str, line: int | None, steps: list | None, padded: bool | None,
                            auto_next: bool | None, count_in: bool | CountMode | None, bars: int | None) -> dict:
        from karoki.learning import validate_steps
        if action == "enter":
            await self._enter_learning()
        elif self.learning is None:
            raise ValueError("Learn mode is not open")
        elif action == "exit":
            await self._leave_learning()
        elif action == "retry" and self.learning["status"] == "download_failed":
            current = self.queue.snapshot()["current"]
            if current and current["id"] == self.learning["item_id"] == self.loaded_item:
                self.learning["status"] = "preparing"
                self.learning["prepare"] = asyncio.create_task(self._prepare_learning(current))
        elif action in ("select", "next", "previous"):
            runner = self.learning.get("runner")
            if runner is None:
                raise ValueError("Learn mode is still preparing")
            target = line if action == "select" else runner.line + (1 if action == "next" else -1)
            if type(target) is not int or not 0 <= target < len(runner.lines):
                raise ValueError("Choose a line of this song")
            task = self.learning.get("task")
            running = task is not None and not task.done()
            await self._stop_learn_run()
            self.learning.pop("anchor", None)
            runner.line = target
            await self._learn_cue(target)
            if running:  # a running practice starts the new line from its first step; a paused one stays paused
                self._start_learn_run(runner)
        elif action == "start":
            runner = self.learning.get("runner")
            if runner is None:
                raise ValueError("Learn mode is still preparing")
            self._start_learn_run(runner)
        elif action == "stop":
            await self._stop_learn_run()
        elif action in ("steps", "settings"):
            settings = self._learn_settings()
            runner = self.learning.get("runner")
            if steps is not None:
                # A removed running step's id is never given to a new step, which the run would take for it.
                settings["steps"] = validate_steps(steps, after=runner.last_id if runner is not None else 0)
            if count_in is not None:
                settings["count_in"] = count_in
            if padded is not None:
                settings["padded"] = bool(padded)
            if auto_next is not None:
                settings["auto_next"] = bool(auto_next)
            regroup = bars is not None and bars != self.learning.get("bars")
            if regroup:
                if runner is None or type(bars) is not int or not 0 <= bars <= self.learning["max_bars"]:
                    raise ValueError("Choose a valid number of measures")
                notes, sheet = self._practice_material(bars)
                task = self.learning.get("task")
                running = task is not None and not task.done()
                current = runner.lines[runner.line]
                position = self.learning.get("anchor", current["start"])
                if running and self.scoring.clock:
                    position = min(current["end"], max(position, self.scoring.clock[1]))
                await self._stop_learn_run()
                self.learning["anchor"] = position
                self.scoring.regroup(notes)
                runner.lines = notes["lines"]
                runner.scores.clear()
                runner.line = min(range(len(runner.lines)), key=lambda i: (
                    max(runner.lines[i]["start"] - position, position - runner.lines[i]["end"], 0), -i))
                self._set_practice_sheet(sheet, bars)
                settings["bars"] = bars
                if bars:
                    settings["preferred_bars"] = self.learning["preferred_bars"] = bars
            self._save_learn_settings(settings)
            if runner is not None:
                runner.count_in = settings["count_in"]
                runner.padded, runner.auto_next = settings["padded"], settings["auto_next"]
                if steps is not None:
                    runner.set_steps(settings["steps"])
                if regroup:
                    await self._learn_cue(runner.line)
                    if running:
                        self._start_learn_run(runner)
        else:
            raise ValueError("Unknown learn action")
        return await self.learn_state()

    async def _enter_learning(self) -> None:
        current = self.queue.snapshot()["current"]
        if current is None or self.loaded_item != current["id"]:
            raise ValueError("Play a song before opening learn mode")
        if self.learning is not None and self.learning["item_id"] == current["id"]:
            return
        await self._leave_learning()
        # Set before any wait so the drive loop never starts song scoring meanwhile.
        self.learning = learning = {"item_id": current["id"], "status": "preparing", "vocal_mode": self.player.vocal_mode}
        if self.recording_session is not None:
            await self.recording_session.stop()  # learning never records the whole song
        await self._stop_scoring()
        self._summary = None
        await self._player_call(self.player.pause, True)
        if callable(getattr(self.player, "set_video", None)):
            await self._player_call(self.player.set_video, False)  # the learn page covers the video
            # An audio-only song keeps its canvas, so its video still runs and leads the audio by audio-delay.
            learning["canvas"] = bool(await self._player_call(self.player.property, "lavfi-complex", ""))
        if self.learning is learning:
            learning["prepare"] = asyncio.create_task(self._prepare_learning(current))

    async def _download_learn_vocals(self, learning, asset):
        """Only learn mode needs the isolated voice. Leaving it must not wait on the network."""
        from karoki import cloud_song
        learning["status"] = "downloading"
        learning.pop("download_percent", None)
        directory = self._result_dir(asset)
        key = (self._result(asset) or {}).get("separation")
        loop = asyncio.get_running_loop()

        def progress(fraction):
            if self.learning is not learning:
                raise asyncio.CancelledError
            loop.call_soon_threadsafe(learning.update, {"download_percent": min(99, int(fraction * 100))})

        await asyncio.to_thread(lambda: cloud_song.download_vocals(key, directory / VOCALS_OPUS, progress, **self._cloud()))

    async def _recover_learning(self, current, learning, asset):
        """Rejoin the ordinary preparation queue once, while the player is paused."""
        key = self._item_asset_key(current["id"])
        learning.update(status="rebuilding", download_percent=None)
        task = self.tasks.get(key)
        owned = not task or task.done()
        if owned:
            task = self._start_preparation(key, recover_vocals=True)
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            # Exit immediately. The queue owns any remaining thread and temporary files.
            if asyncio.current_task().cancelling():
                if owned:
                    task.cancel()
                raise
            learning["status"] = "download_failed"
            return
        except Exception:
            logging.getLogger(__name__).exception("Practice preparation failed")
            learning["status"] = "download_failed"
            return
        if self.learning is not learning:
            return
        if self._result_dir(self._asset(key)) == self._result_dir(asset):
            learning["status"] = "download_failed"
            return
        # The new result can have different lyrics, notes, sheet and separation key.
        await self._prepare_learning(current, recover=False)

    async def _prepare_learning(self, current: dict, *, recover=True) -> None:
        from karoki.learning import LearnRunner, measure_grid
        from karoki.scoring_session import ScoringSession
        from karoki import cloud_result, cloud_song
        learning = self.learning
        try:
            document, asset, selected, vocals = self._shown_document(current)
            loaded = None
            if asset and document.get("lines") and selected == "auto" and self._has_song_notes(asset):
                loaded = await asyncio.to_thread(cloud_result.learning, self._result_dir(asset))
            if loaded is None:
                learning["status"] = "unavailable"
                return
            notes, sheet = loaded
        except Exception:
            logging.getLogger(__name__).exception("Learn mode could not be prepared")
            learning["status"] = "failed"
            return
        if self.learning is not learning:
            return
        if not vocals:
            try:
                await self._download_learn_vocals(learning, asset)
            except cloud_song.CloudSongError as error:
                if error.status in (401, 402):
                    learning["status"] = "cloud"
                elif error.status == 404 or error.code == "vocals_unavailable":
                    if recover and self.learning is learning:
                        return await self._recover_learning(current, learning, asset)
                    learning["status"] = "vocals_unavailable"
                else:
                    learning["status"] = "download_failed"
                return
            except Exception:
                logging.getLogger(__name__).exception("Learn mode could not fetch the vocal track")
                learning["status"] = "download_failed"
                return
            if self.learning is not learning:
                return
        settings = self._learn_settings()
        duration = self.player_state.get("duration_s") or (notes["lines"][-1]["end"] + 5 if notes["lines"] else 0)
        learning.update(notes=notes, original_sheet=sheet, duration=float(duration), max_bars=len(measure_grid(sheet)))
        learning["preferred_bars"] = settings["preferred_bars"]
        bars = min(settings["bars"], learning["max_bars"])
        try:
            notes, sheet = self._practice_material(bars)
        except ValueError:
            # A saved preference must not prevent lyric practice on a song with unusable timing.
            learning["max_bars"] = bars = 0
        session = ScoringSession(current["id"], notes, transpose=self.player_state.get("pitch_semitones") or 0,
                                 offset_s=self._scoring_settings()["offset_ms"] / 1000)
        session.learning = True
        self.scoring = session
        self._scoring_clock_task = asyncio.create_task(self._scoring_clock(session))
        await self._ensure_pitch_streaming()
        if self.learning is not learning:
            return
        runner = LearnRunner(notes["lines"], float(duration), self._LearnActions(self), steps=settings["steps"],
                             count_in=settings["count_in"], padded=settings["padded"], auto_next=settings["auto_next"])
        learning.update(status="ready", runner=runner)
        self._set_practice_sheet(sheet, bars)
        await self._learn_cue(0)

    def _practice_material(self, bars: int) -> tuple[dict, dict]:
        from karoki.learning import bar_practice
        notes, sheet = self.learning["notes"], self.learning["original_sheet"]
        return bar_practice(notes, sheet, self.learning["duration"], bars) if bars else (notes, sheet)

    def _set_practice_sheet(self, sheet: dict, bars: int) -> None:
        self.learning["runner"].sheet = sheet
        self.learning.update(sheet=sheet, bars=bars, take=None,
                             sheet_id=hashlib.sha256(json.dumps(sheet, sort_keys=True).encode()).hexdigest()[:16])

    async def _learn_cue(self, index: int) -> None:
        """Paused at the start of a line, so the sheet shows it."""
        runner = self.learning["runner"]
        start, _ = runner.bounds(index)
        await self._player_call(self.player.pause, True)
        await self._learn_seek(start)

    async def _seek_scored_playback(self, position: float) -> None:
        session = self.scoring
        previous = session.song_time(time.monotonic(), compensate=False) if session is not None else None
        await self._player_call(self.player.seek, position)
        if session is not None and session is self.scoring:
            offset = (self.player_state.get("sync_offset_ms") or 0) / 1000
            session.seek(time.monotonic(), max(0.0, position - offset), previous)

    async def _learn_seek(self, start: float) -> None:
        """Seek so the audio plays from song second `start`: a seek moves video time, and while a video runs (an
        audio-only song's canvas) mpv plays the audio from that time minus audio-delay."""
        if self.learning.get("canvas"):
            start = max(0.0, start + (self.player_state.get("sync_offset_ms") or 0) / 1000)
        await self._seek_scored_playback(start)

    def _start_learn_run(self, runner) -> None:
        task = self.learning.get("task")
        if task is None or task.done():  # runner.running is set only once the task runs
            self.learning.pop("error", None)
            self.learning.pop("anchor", None)
            self.learning["task"] = asyncio.create_task(self._learn_run(runner))

    async def _learn_run(self, runner) -> None:
        learning = self.learning
        try:
            await runner.run()
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.getLogger(__name__).exception("Learn run failed")
            if learning is not None and self.learning is learning:
                learning["error"] = "run_failed"
        finally:
            if learning is not None and self.learning is learning:
                learning["phase"] = None

    async def _stop_learn_run(self, *, pause: bool = True) -> None:
        learning = self.learning
        task = learning.get("task") if learning else None
        if task is not None and not task.done() and task is not asyncio.current_task():
            if not task.cancelling():  # a second cancel would interrupt the run's own clean-up
                task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        if learning is not None:
            learning["task"] = None
            learning["phase"] = None
            if self.scoring is not None:
                self.scoring.judge_line = None
            if pause:
                with suppress(RuntimeError, OSError):
                    await self._player_call(self.player.pause, True)

    async def _exit_learning(self, *, song_changed: bool = False) -> None:
        """Leave learn mode once a learn control under way is done, so none resumes into a closed learn mode."""
        learning = self.learning
        async with self._learn_lock:
            if self.learning is learning:  # not a learn mode entered meanwhile
                await self._leave_learning(song_changed=song_changed)

    async def _leave_learning(self, *, song_changed: bool = False) -> None:
        """Leave learn mode, holding the learn lock; after a song change the player already holds the next song, so
        leave it alone."""
        learning, self.learning = self.learning, None
        if learning is None:
            return
        self.learning = learning  # the run stops while learning is still current
        await self._stop_learn_run(pause=not song_changed)
        self.learning = None
        prepare = learning.get("prepare")
        if prepare is not None and not prepare.done():
            prepare.cancel()
            with suppress(asyncio.CancelledError):
                await prepare
        await self._stop_scoring()
        if song_changed:
            shutil.rmtree(ROOT / "data/recordings/learn", ignore_errors=True)
            return
        with suppress(RuntimeError, OSError, ValueError):
            if callable(getattr(self.player, "set_video", None)):
                await self._player_call(self.player.set_video, True)
            await self._player_call(self.player.end_take)
            if learning.get("vocal_mode") in self.player.track_ids:
                await self._player_call(self.player.set_vocal_mode, learning["vocal_mode"])
        shutil.rmtree(ROOT / "data/recordings/learn", ignore_errors=True)

    async def _learn_play(self, start: float, end: float, phase: str, *, line: int | None = None) -> None:
        """Play start..end and pause; returns at the end of the segment or when playback stops."""
        session = self.scoring
        self.learning["phase"] = phase
        await self._learn_seek(start)
        sought = time.monotonic()
        if session is not None and line is not None:
            session.start_line(line)
        await self._player_call(self.player.pause, False)
        settle_until = None
        try:
            stalled = None
            while True:
                await asyncio.sleep(0.05)
                if session is None or self.scoring is not session:
                    break  # no session clock to follow
                clock = session.clock
                if clock is None or clock[0] <= sought:
                    continue  # wait for a clock sample taken after the seek
                position = session.song_time(time.monotonic(), compensate=False)
                if clock[2]:
                    self.learning["play_clock"] = clock  # replay places the take by this playing sample
                if position is not None and position >= end:
                    if line is not None and clock[2]:
                        settle_until = session.finish_line_playback(end, clock)
                    break
                stalled = None if clock[2] else stalled or time.monotonic()
                if stalled is not None and time.monotonic() - stalled > 0.8:
                    break  # paused elsewhere or the song ended
        finally:
            self.learning and self.learning.update(phase=None)
            with suppress(RuntimeError, OSError):
                await self._player_call(self.player.pause, True)
        if settle_until is not None:
            await asyncio.sleep(max(0.0, settle_until - time.monotonic()))

    class _LearnActions:
        """Run learning steps on the local player and microphones."""

        def __init__(self, pipeline):
            self.pipeline = pipeline

        def changed(self) -> None:
            pass

        def _asset(self) -> dict:
            return self.pipeline._lyrics_document(self.pipeline.queue.snapshot()["current"])[1] or {}

        async def _track(self, base: str | None, start: float, end: float, take: dict) -> Path | None:
            """The accompaniment of this segment with the singer's take mixed in, for replay."""
            from karoki.learning import mix_segment
            if not base:
                return None
            folder = ROOT / "data/recordings/learn"
            folder.mkdir(parents=True, exist_ok=True)
            output = folder / f"{uuid.uuid4().hex}.replay.flac"
            await asyncio.to_thread(mix_segment, base, start, end, str(output), take=take["path"], take_start=take["start"],
                                    semitones=self.pipeline.player_state.get("pitch_semitones") or 0,
                                    gain_db=self.pipeline.player_state.get("normalization_gain_db") or 0.0)
            return output

        async def _guide(self, start: float, end: float, guide: float) -> Path:
            """The accompaniment of this segment with the song's vocals at `guide` percent, to sing along to."""
            from karoki.learning import mix_segment
            pipeline, asset = self.pipeline, self._asset()
            vocals = pipeline._alignment_vocal_path(asset)
            folder = ROOT / "data/recordings/learn"
            folder.mkdir(parents=True, exist_ok=True)
            output = folder / f"{uuid.uuid4().hex}.guide.flac"
            await asyncio.to_thread(mix_segment, asset["instrumental_path"], start, end, str(output), take=vocals,
                                    take_start=0.0, gain_db=pipeline.player_state.get("normalization_gain_db") or 0.0,
                                    take_scale=guide / 100)
            return output

        async def _play(self, start: float, end: float, phase: str, track: Path | None,
                        *, line: int | None = None, **take) -> None:
            pipeline = self.pipeline
            if track is not None:
                await pipeline._player_call(pipeline.player.play_take, track, **take)
            try:
                await pipeline._learn_play(start, end, phase, line=line)
            finally:
                if track is not None:
                    with suppress(RuntimeError, OSError):
                        await pipeline._player_call(pipeline.player.end_take)

        async def play(self, line: int, start: float, end: float, vocal: str) -> None:
            pipeline = self.pipeline
            if vocal in pipeline.player.track_ids:
                await pipeline._player_call(pipeline.player.set_vocal_mode, vocal)
            await self._play(start, end, "listen", None)

        async def vocals(self, line: int, start: float, end: float, volume: float) -> None:
            """The separated vocals alone, at `volume` percent of the song's normalized level."""
            pipeline, asset = self.pipeline, self._asset()
            track = Path(pipeline._alignment_vocal_path(asset))
            await self._play(start, end, "vocals", track, scale=volume / 100,
                             gain_db=pipeline.player_state.get("normalization_gain_db") or 0.0)

        async def melody(self, line: int, start: float, end: float) -> None:
            """The accompaniment while the stage page sounds the written notes on the player's output."""
            pipeline = self.pipeline
            if "instrumental" in pipeline.player.track_ids:
                await pipeline._player_call(pipeline.player.set_vocal_mode, "instrumental")
            await self._play(start, end, "melody", None)

        async def sing(self, line: int, start: float, end: float, guide: float) -> float | None:
            pipeline = self.pipeline
            pipeline.learning["take"] = None  # Never replay an earlier attempt after a failed capture.
            session = pipeline.scoring
            if "instrumental" in pipeline.player.track_ids:
                await pipeline._player_call(pipeline.player.set_vocal_mode, "instrumental")
            track = await self._guide(start, end, guide) if guide > 0 else None
            channel = next((number for number, manager in (pipeline.microphone.channel_managers().items()
                            if pipeline.microphone else []) if manager._status["running"]), None)
            take = None
            if channel is not None:
                take = ROOT / "data/recordings/learn" / f"{uuid.uuid4().hex}.wav"
                starting = asyncio.create_task(pipeline.microphone.start_recording(take, channel=channel))
                try:
                    await asyncio.shield(starting)
                except (RuntimeError, ValueError, OSError, asyncio.TimeoutError):
                    logging.getLogger(__name__).warning("Learn recording unavailable, continuing with scoring", exc_info=True)
                    take = None
                except asyncio.CancelledError:
                    # A line change can arrive between record_start and its native reply.
                    # Only a successful start gives us a recording to stop.
                    with suppress(RuntimeError, ValueError, OSError, asyncio.TimeoutError):
                        await starting
                        await asyncio.shield(pipeline.microphone.stop_recording(channel=channel))
                    raise
            completed = False
            try:
                await self._play(start, end, "sing", track, line=line)
                completed = True
            finally:
                score = session.end_line(line, time.monotonic(), completed=completed)
                capture = None
                if take is not None:
                    with suppress(RuntimeError, ValueError, OSError, asyncio.TimeoutError):
                        # Shielded: a second stop of the run must not leave the microphone recording.
                        capture = await asyncio.shield(pipeline.microphone.stop_recording(channel=channel))
            if take is not None:
                start_ns = (capture or {}).get("start_monotonic_ns")
                if (not take.is_file() or type(start_ns) is not int or not capture.get("finalized")
                        or capture.get("interrupted") or not capture.get("frames")):
                    logging.getLogger(__name__).warning("Incomplete learn recording, skipping replay")
                    return score
                begin = session.song_time(start_ns / 1e9, clock=pipeline.learning.get("play_clock"))
                if begin is None:
                    logging.getLogger(__name__).warning("No learn recording clock, skipping replay")
                    return score
                pipeline.learning["take"] = {"line": line, "path": str(take), "start": begin}
            return score

        async def replay(self, line: int, start: float, end: float) -> None:
            take = self.pipeline.learning.get("take")
            if not take or take["line"] != line:
                return
            track = await self._track(self._asset().get("instrumental_path"), start, end, take)
            if track is not None:
                await self._play(start, end, "replay", track)

    async def stage_frame(self, cursor: int | None = None, notes_id: str | None = None,
                          sheet_id: str | None = None) -> dict:
        """Playback clock, scoring lane, line results and learn mode for the stage layer over the video."""
        frame = {"item_id": self.loaded_item, "t": None, "playing": False, "scoring": {"status": self._scoring_status()}}
        learn = self._learn_state()
        if learn is not None:
            frame["learn"] = learn
            if learn.get("sheet_id") and learn["sheet_id"] != sheet_id:
                frame["learn"]["sheet"] = self.learning["sheet"]
            frame["scoring"]["status"] = "learning"
        summary = self._summary
        if summary is not None and time.monotonic() < summary["until"]:
            frame["summary"] = {"title": summary["title"], "score": summary["score"], "grade": summary["grade"],
                                "metrics": summary["metrics"], "lines": summary["lines"],
                                "remaining": round(summary["until"] - time.monotonic(), 2), "seconds": SUMMARY_S}
            frame["scoring"]["status"] = "summary"
        session = self.scoring
        if session is not None and session.item_id == self.loaded_item:
            now = time.monotonic()
            if session.clock is not None:
                # `age` lets the page advance the sampled position to when it reads the frame.
                frame.update(t=session.clock[1], playing=session.clock[2], age=round(now - session.clock[0], 3))
            frame["scoring"].update(session.stage(cursor, now), notes_id=session.notes_id)
            if notes_id != session.notes_id:
                frame["scoring"]["notes"] = session.notes
        return frame

    async def _player_call(self, function, *args, **kwargs):
        def invoke():
            # Keep the whole native operation serialized even if its caller
            # is cancelled while the underlying IPC call is still running.
            with self._native_player_lock:
                return function(*args, **kwargs)
        task = asyncio.get_running_loop().run_in_executor(self._player_executor, invoke)
        self._player_calls.add(task)
        task.add_done_callback(self._player_calls.discard)
        # Cancelling a coroutine cannot stop a native call already running in
        # its thread. Keep that call tracked until close() can drain it.
        return await asyncio.shield(task)

    async def _lyrics_call(self, function, *args, **kwargs):
        return await self._process_call(self._lyrics_process, function.__name__, *args, **kwargs)

    async def _worker_call(self, function, *args, **kwargs):
        if (function.__module__, function.__name__) in {
                ("karoki.search_ranking", "rerank_results"),
                ("karoki.subtitle_render", "render_styled_subtitles")}:
            return await self._process_call(self._presentation_process, function.__name__, *args, **kwargs)
        # Network/file waits and ffmpeg wrappers do not need another interpreter.
        return await self._thread_call(function, *args, **kwargs)

    async def _process_call(self, worker, function, *args, **kwargs):
        task = asyncio.create_task(worker.call(function, *args, **kwargs))
        self._worker_calls.add(task)
        self._process_calls.add(task)
        task.add_done_callback(self._worker_calls.discard)
        task.add_done_callback(self._process_calls.discard)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            task.cancel()
            drain = asyncio.gather(task, return_exceptions=True)
            while not drain.done():
                try:
                    await asyncio.shield(drain)
                except asyncio.CancelledError:
                    continue
            raise

    async def _thread_call(self, function, *args, **kwargs):
        task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
        self._worker_calls.add(task)
        task.add_done_callback(self._worker_calls.discard)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # Keep the caller's model slot and cache paths until its own
            # non-cancellable thread exits, even after repeated cancellation.
            drain = asyncio.gather(task, return_exceptions=True)
            while not drain.done():
                try:
                    await asyncio.shield(drain)
                except asyncio.CancelledError:
                    continue
            raise


def make_pipeline(base_url: str, room_token: str | None = None, *, headless: bool = False) -> Pipeline:
    return Pipeline(base_url, room_token, headless=headless)
