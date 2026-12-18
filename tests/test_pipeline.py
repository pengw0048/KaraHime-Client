"""Pipeline regressions use temporary assets and an explicit fixture player."""

import asyncio
import json

import pytest

import karoki.pipeline as module


def lyric_fixture(document):
    """Declare independent lyric provenance in synthetic pipeline protocols."""
    from karoki.lyrics import REFERENCE_RETRIEVAL_VERSION
    document = dict(document)
    document.setdefault("reference_retrieval_version", REFERENCE_RETRIEVAL_VERSION)
    document.setdefault("source", {"kind": "provider_subtitle"})
    document.setdefault("lyric_text_policy_version", "reference-only-v1")
    if document.get("status") in {"verified", "provisional"} and not document.get("lines"):
        document["lines"] = [{"text": "Independent fixture lyrics", "start_ms": 1000, "end_ms": 2000}]
    for result in document.get("alternatives", {}).values():
        result.setdefault("source", document["source"])
        result.setdefault("lines", document.get("lines", []))
    return document


class FixtureProcess:
    def __init__(self):
        self.alive = True

    def poll(self):
        return None if self.alive else 1


class FixturePlayer:
    def __init__(self, **kwargs):
        self.process = None
        self.vocal_mode = "instrumental"
        self.accompaniment_mode = "instrumental"
        self.loads = []
        self.modes = []
        self.pauses = []
        self.closed = False
        self.position_s = 0
        self.paused = False
        self.volume = 50
        self.pitch_semitones = 0
        self.sync_offset_ms = 0
        self.normalization_gain_db = 0
        self.seeks = []
        self.volumes = []
        self.subtitles = []
        self.instrumentals = []
        self.pure_instrumental_path = None
        self.pure_instrumentals = []
        self.screen_messages = []
        self.title_messages = []

    def load(self, media, instrumental, subtitles=None, *, resume_at=0, paused=False,
             vocal_mode="instrumental", volume=50, pitch_semitones=0, sync_offset_ms=0, normalization_gain_db=0,
             pure_instrumental=None, accompaniment_mode="instrumental"):
        self.loads.append((media, instrumental, subtitles, resume_at))
        self.process = FixtureProcess()
        self.vocal_mode = "instrumental"
        self.accompaniment_mode = accompaniment_mode if pure_instrumental else "instrumental"
        self.closed = False
        self.position_s = resume_at
        self.pure_instrumental_path = pure_instrumental
        self.set_vocal_mode(vocal_mode)
        self.pause(paused)
        self.set_volume(volume)
        self.set_pitch(pitch_semitones)
        self.set_audio_sync(sync_offset_ms)
        self.normalization_gain_db = normalization_gain_db

    def set_vocal_mode(self, mode):
        if mode == "pure_instrumental" and not self.pure_instrumental_path:
            raise ValueError("Fixture pure instrumental is missing")
        self.modes.append(mode)
        self.vocal_mode = mode
        if mode != "original":
            self.accompaniment_mode = mode

    def pause(self, paused):
        self.pauses.append(paused)
        self.paused = paused

    def seek(self, position_s):
        self.seeks.append(position_s)
        self.position_s = position_s

    def set_volume(self, volume):
        self.volumes.append(volume)
        self.volume = volume

    def set_pitch(self, semitones):
        if type(semitones) is not int or not -6 <= semitones <= 6:
            raise ValueError("Invalid fixture pitch")
        self.pitch_semitones = semitones

    def set_audio_sync(self, offset_ms):
        if type(offset_ms) is not int or not -500 <= offset_ms <= 500:
            raise ValueError("Invalid fixture synchronization offset")
        self.sync_offset_ms = offset_ms

    def show_osd(self, text, duration_ms=2200):
        self.screen_messages.append(text)

    def show_now_next(self, current_title, next_title=None, duration_ms=5000):
        self.title_messages.append((current_title,next_title))

    def set_subtitles(self, path):
        if path is not None and not module.Path(path).is_file():
            raise ValueError("Fixture subtitle is missing")
        self.subtitles.append(path)

    def set_instrumental(self, path):
        if not module.Path(path).is_file():
            raise ValueError("Fixture accompaniment is missing")
        self.instrumentals.append(path)

    def set_pure_instrumental(self, path):
        if path is not None and not module.Path(path).is_file():
            raise ValueError("Fixture pure instrumental is missing")
        self.pure_instrumentals.append(path)
        self.pure_instrumental_path = path
        if path is None and self.accompaniment_mode == "pure_instrumental":
            self.accompaniment_mode = "instrumental"
        if path is None and self.vocal_mode == "pure_instrumental":
            self.set_vocal_mode("instrumental")

    def video_size(self):
        return (1920, 1080)

    def state(self):
        alive = self.process is not None and self.process.poll() is None
        return {"status": ("paused" if self.paused else "playing") if alive else "idle",
                "vocal_mode": self.vocal_mode, "eof": False, "position_s": self.position_s,
                "accompaniment_mode": self.accompaniment_mode,
                "available_vocal_modes": ["original", *(["pure_instrumental"] if self.pure_instrumental_path else []), "instrumental"],
                "volume": self.volume, "duration_s": 100,
                "pitch_semitones": self.pitch_semitones, "sync_offset_ms": self.sync_offset_ms}

    def stop(self):
        if self.process:
            self.process.alive = False

    def close(self):
        self.stop()
        self.closed = True


def result_fixture(pipeline, media, name, document=None, *, notes=False, version=None):
    """An installed cloud result for `media`: stems, lyrics, vocal check, record, and subtitles when it has lines."""
    from karoki import cloud_result
    directory = module.ROOT / "data/assets/cloud" / name
    directory.mkdir(parents=True, exist_ok=True)
    document = lyric_fixture(document or {"status": "unavailable", "lines": []})
    for stem in cloud_result.STEMS:
        (directory / stem).write_bytes(b"temporary test fixture " + stem.encode())
    (directory / "lyrics.json").write_text(json.dumps(document))
    (directory / "check.json").write_text(json.dumps({"status": "not_instrumental", "skip_recommended": False}))
    if document.get("lines"):
        (directory / "lyrics.ass").write_text("test fixture rendered subtitles")
    if notes:
        written = {"version": "fixture", "tuning": 0.0, "keys": [], "lines": [], "notes": [{"start": 1.0, "end": 2.0, "midi": 60}]}
        (directory / "notes.json").write_text(json.dumps({"key": "fixture", "notes": written}))
        (directory / "sheet.json").write_text(json.dumps({"key": "fixture", "sheet": {"version": "fixture", "lines": []}}))
    (directory / cloud_result.RECORD).write_text(json.dumps({
        "client_version": cloud_result.CLIENT_VERSION, "version": version,
        "media": pipeline._source_file_identity(media), "audio": {}, "pack": {}}))
    return directory


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    from karoki import cloud_song
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "MpvPlayer", FixturePlayer)

    def unreachable(**cloud):
        raise cloud_song.CloudSongError("service_unreachable")

    # Every pipeline of the test, reopened ones too, reads no credential and reaches no service.
    monkeypatch.setattr(module.Pipeline, "_cloud", staticmethod(
        lambda: {"base_url": "http://localhost:8080", "token": "fixture-token"}))
    monkeypatch.setattr(cloud_song, "current_version", unreachable)
    monkeypatch.setattr(cloud_song, "upload_inputs", lambda audio, pack, **kwargs: (audio, pack))
    instance = module.Pipeline("http://localhost:8080", "fixture-token")
    monkeypatch.setattr(instance, "_worker_call", instance._thread_call)
    monkeypatch.setattr(instance, "_lyrics_call", instance._thread_call)
    yield instance
    if not instance._closed:
        asyncio.run(instance.close())


def seed(pipeline, name, *, verified=False):
    """A queued song with an installed result; returns its item, asset key, media, subtitles and selection."""
    media = module.ROOT / "data" / f"{name}.mp4"
    media.write_bytes(b"temporary test fixture media")
    directory = result_fixture(pipeline, media, name, {"status": "verified"} if verified else None)
    selected = {"provider": "youtube", "video_id": name * 11, "subitem_id": None,
                "source_url": f"https://www.youtube.com/watch?v={name * 11}", "title": name,
                "search_id": "fixture-search", "_index": 1}
    key = module.asset_key(selected)
    item = pipeline.queue.enqueue(request_id=name, source="youtube", url=selected["source_url"], title=name)
    ass = directory / "lyrics.ass" if verified else None
    pipeline.db.execute(
        """INSERT INTO assets
           (key,selected,state,media_path,instrumental_path,lyrics_path,ass_path,lyrics_status)
           VALUES (?,?,?,?,?,?,?,?)""",
        (key, json.dumps(selected), "ready" if verified else "partial", str(media), str(directory / "instrumental.opus"),
         str(directory / "lyrics.json"), str(ass) if ass else None, "verified" if verified else "unavailable"),
    )
    pipeline.db.execute("INSERT INTO item_assets VALUES (?,?)", (item["id"], key))
    if not verified:
        pipeline.queue.allow_without_lyrics(item["id"])
    pipeline._sync_items(key)
    return item, key, media, ass, selected

@pytest.mark.parametrize("skip", [True, False])
def test_cloud_preparation_installs_the_result_and_a_source_without_a_singer_is_its_own_accompaniment(
        pipeline, monkeypatch, skip):
    from karoki import cloud_song, instrumental_detection, lyric_pack

    async def scenario():
        item, key, media, _, selected = seed(pipeline, "Source")
        pipeline._update_asset(key, instrumental_path=None, lyrics_path=None, lyrics_status=None)

        def extract_audio(source, target):
            assert source == media
            target.write_bytes(b"Extracted audio fixture")
            return target

        def write_pack(source, title, metadata, retrieval, target):
            assert source == media and title == selected["title"] and "instrumental_detection" not in metadata
            retrieval.mkdir()
            target.write_text("{}")

        def prepare(audio, pack, directory, *, progress, base_url, token, check_cancelled, **kwargs):
            assert audio.is_file() and pack.is_file() and directory in pipeline._active_cache_paths
            progress("running")
            progress("download", .5)
            (directory / "instrumental.opus").write_bytes(b"Downloaded stem fixture")
            (directory / "lyrics.json").write_text(json.dumps(lyric_fixture({"status": "verified", "language": "en"})))
            (directory / "check.json").write_text(json.dumps({
                "status": "probable_instrumental" if skip else "not_instrumental", "skip_recommended": skip,
                "check_policy": instrumental_detection.CHECK_POLICY}))
            return {"audio": {"sha256": "audio"}, "pack": {"sha256": "pack"}, "version": "v1",
                    "separation": "a" * 64}

        async def gain(path):
            return 0

        monkeypatch.setattr(cloud_song, "extract_audio", extract_audio)
        monkeypatch.setattr(lyric_pack, "write_pack", write_pack)
        monkeypatch.setattr(cloud_song, "download_result", prepare)
        monkeypatch.setattr(pipeline, "_normalization_gain", gain)
        await pipeline._prepare(key)
        asset = pipeline._asset(key)
        assert asset["lyrics_path"], [log.read_text() for log in (module.ROOT / "data/controller/logs").glob("*.log")]
        directory = module.Path(asset["lyrics_path"]).parent
        assert directory.parent == module.ROOT / "data/assets/cloud" and directory not in pipeline._active_cache_paths
        assert asset["instrumental_path"] == (str(media) if skip else str(directory / "instrumental.opus"))
        assert asset["ass_path"] == str(directory / "lyrics.ass") and "Independent fixture lyrics" in (
            directory / "lyrics.ass").read_text()
        assert asset["state"] == "ready" and asset["lyrics_status"] == "verified"
        assert pipeline._result(asset)["version"] == "v1"
        assert pipeline._result(asset)["separation"] == "a" * 64
        assert not (directory / "vocals.opus").exists()
        assert pipeline._profile_matches(asset) and pipeline._saved_lyrics_usable(asset)
        assert not (directory / "audio.mka").exists() and not (directory / "retrieval").exists()
        assert json.loads(asset["selected"])["instrumental_detection"]["skip_recommended"] is skip
        assert pipeline.queue.snapshot()["items"][0]["ready"]
        assert pipeline._asset_progress(asset)["separate"]["state"] == ("skipped" if skip else "complete")

    asyncio.run(scenario())
