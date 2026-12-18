"""The lyric lookup overlaps reading the audio, and a stopped song keeps its files until both finish."""

import asyncio
import json
import threading

import pytest

from karoki import cloud_result, cloud_song, lyric_pack
from test_pipeline import lyric_fixture, pipeline as pipeline, seed


def unprepared_song(pipeline, monkeypatch, name):
    """A queued song whose media is downloaded and whose cloud job has not run."""
    item, key, *_ = seed(pipeline, name)
    pipeline._update_asset(key, instrumental_path=None, lyrics_path=None, lyrics_status=None, state="queued")

    async def no_normalization(path):
        return 0

    monkeypatch.setattr(pipeline, "_normalization_gain", no_normalization)
    monkeypatch.setattr(pipeline, "_cloud", lambda: {"base_url": "http://cloud.test", "token": "fixture"})
    return item, key


def finished_job(audio, pack, directory, *, progress, base_url, token, check_cancelled, **kwargs):
    """Download a result without lyrics, as the finished job does."""
    assert audio.is_file() and pack.is_file()
    for stem in cloud_result.STEMS:
        (directory / stem).write_bytes(b"temporary test fixture stem")
    (directory / "lyrics.json").write_text(json.dumps(lyric_fixture({"status": "unavailable", "lines": []})))
    (directory / "check.json").write_text(json.dumps({"status": "not_instrumental", "skip_recommended": False}))
    return {"audio": {}, "pack": {}, "version": "fixture"}


def test_lyric_lookup_overlaps_audio_extraction_and_the_job_waits_for_both(pipeline, monkeypatch):
    async def scenario():
        _, key = unprepared_song(pipeline, monkeypatch, "first")
        extract_entered, lookup_entered = threading.Event(), threading.Event()
        calls = []

        def extract(media, target):
            extract_entered.set()
            assert lookup_entered.wait(3)
            target.write_bytes(b"temporary test fixture audio")
            calls.append("extract")
            return target

        def lookup(media, title, metadata, output_dir, target):
            lookup_entered.set()
            assert extract_entered.wait(3)
            target.write_text("{}")
            calls.append("lookup")

        def job(*args, **kwargs):
            assert sorted(calls) == ["extract", "lookup"]
            calls.append("job")
            return finished_job(*args, **kwargs)

        monkeypatch.setattr(cloud_song, "extract_audio", extract)
        monkeypatch.setattr(lyric_pack, "write_pack", lookup)
        monkeypatch.setattr(cloud_song, "download_result", job)
        pipeline._schedule(key)
        await pipeline.tasks[key]
        assert calls[-1] == "job"
        asset = pipeline._asset(key)
        assert asset["state"] == "partial" and asset["lyrics_status"] == "unavailable" and asset["last_error"] is None
        assert pipeline._saved_lyrics_usable(asset) and not pipeline._active_cache_paths
        await pipeline.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("stop", ["cancel", "extract_error"])
def test_lyric_lookup_drains_before_releasing_cache_paths(pipeline, monkeypatch, stop):
    async def scenario():
        item, key = unprepared_song(pipeline, monkeypatch, "first")
        lookup_entered, lookup_release, lookup_finished = (threading.Event() for _ in range(3))
        extract_release = threading.Event()
        paths = []

        def extract(media, target):
            assert lookup_entered.wait(3)
            if stop == "extract_error":
                raise RuntimeError("Controlled audio failure")
            assert extract_release.wait(3)
            return target

        def lookup(media, title, metadata, output_dir, target):
            paths.append(target.parent)
            lookup_entered.set()
            assert lookup_release.wait(3)
            (target.parent / "late-reference.json").write_text("{}")
            lookup_finished.set()

        def no_job(*args, **kwargs):
            pytest.fail("A stopped song must not start its job")

        monkeypatch.setattr(cloud_song, "extract_audio", extract)
        monkeypatch.setattr(lyric_pack, "write_pack", lookup)
        monkeypatch.setattr(cloud_song, "download_result", no_job)
        pipeline._schedule(key)
        task = pipeline.tasks[key]
        try:
            assert await asyncio.to_thread(lookup_entered.wait, 3)
            if stop == "cancel":
                await pipeline.cancel(item["id"])
            await asyncio.wait({task}, timeout=.1)
            assert not task.done()
            assert paths[0] in pipeline._active_cache_paths
            assert paths[0] in pipeline._protected_cache_paths()
            assert not lookup_finished.is_set()
        finally:
            lookup_release.set()
            extract_release.set()
        await asyncio.gather(task, return_exceptions=True)
        assert lookup_finished.is_set()
        assert paths[0] not in pipeline._active_cache_paths
        if stop == "cancel":
            assert task.cancelled()
        else:
            assert pipeline._asset(key)["state"] == "failed"
        await pipeline.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("case", ["rounded", "different", "retry", "failed", "cancel"])
def test_lookup_during_download_uses_only_matching_media(pipeline, monkeypatch, case):
    from karoki import pipeline as module

    async def scenario():
        _, key = unprepared_song(pipeline, monkeypatch, "x")
        pipeline._update_asset(key, media_path=None)
        entered = threading.Event()
        calls, folders = [], []
        metadata = {"identity_check": "PASS", "duration_seconds": 180, "id": "x" * 11}

        def lookup(media, title, info, output_dir, target):
            calls.append(media)
            if media is None:
                folders.append(target.parent)
                assert info["metadata"] == metadata
                entered.set()
                if case == "failed":
                    raise RuntimeError("temporary lookup failure")
            target.write_text(json.dumps({"sources": {"duration": 180 if media is None else measured}}))

        measured = 185 if case == "different" else 179.8

        async def download(*args, on_progress, **kwargs):
            on_progress({"stage": "download", "media_metadata": metadata})
            assert await asyncio.to_thread(entered.wait, 3)
            if case == "cancel":
                raise asyncio.CancelledError
            media = module.ROOT / "data/new.mp4"
            media.write_bytes(b"media")
            report = {"metadata": metadata if case != "retry" else dict(metadata, title="new recording"),
                      "full_media": {"path": "data/new.mp4", "ffprobe": {"format": {"duration": str(measured)}}}}
            path = module.ROOT / "data/probes/media-20261215T194336Z-861f8c9a.json"
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps(report))
            return "Media run: " + path.stem

        def extract(media, target):
            target.write_bytes(b"test audio")
            return target

        def job(audio, pack, directory, **kwargs):
            assert json.loads(pack.read_bytes())["sources"]["duration"] == measured
            return finished_job(audio, pack, directory, **kwargs)

        monkeypatch.setattr(pipeline, "_cli", download)
        monkeypatch.setattr(cloud_song, "extract_audio", extract)
        monkeypatch.setattr(lyric_pack, "write_pack", lookup)
        monkeypatch.setattr(cloud_song, "download_result", job)
        pipeline._schedule(key)
        if case == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await pipeline.tasks[key]
        else:
            await pipeline.tasks[key]
            assert pipeline._asset(key)["state"] == "partial", pipeline._asset(key)["last_error"]
        assert calls == ([None] if case in ("rounded", "cancel") else [None, module.ROOT / "data/new.mp4"])
        assert not folders[0].exists() and not pipeline._active_cache_paths
        await pipeline.close()

    asyncio.run(scenario())


def test_early_lookup_yields_to_prior_work_and_skips_reusable_results(pipeline, monkeypatch):
    async def scenario():
        _, first = unprepared_song(pipeline, monkeypatch, "a")
        _, later = unprepared_song(pipeline, monkeypatch, "b")
        _, cached, *_ = seed(pipeline, "c", verified=True)
        allowed = pipeline._can_prefetch_lyrics
        assert allowed(first, pipeline._asset(first), False)
        pipeline._pending_preparations.add(first)
        assert not allowed(later, pipeline._asset(later), False)
        pipeline._pending_preparations.remove(first)
        pipeline.tasks[first] = asyncio.get_running_loop().create_future()
        assert not allowed(later, pipeline._asset(later), False)
        pipeline.tasks.pop(first).set_result(None)
        assert allowed(later, pipeline._asset(later), False)
        assert not allowed(cached, pipeline._asset(cached), False)
        assert allowed(cached, pipeline._asset(cached), True)
        await pipeline.close()

    asyncio.run(scenario())
