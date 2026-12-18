"""Real temporary-file coverage for the bounded disposable-cache boundary."""

from contextlib import contextmanager
from functools import wraps
import os
from pathlib import Path
import shutil

import pytest

from karoki.cache import CacheManager, DEFAULT_MAX_BYTES


def group(root: Path, relative: str, size: int, used: int = 100) -> Path:
    directory = root / relative
    directory.mkdir(parents=True)
    (directory / "asset.bin").write_bytes(b"x" * size)
    os.utime(directory, ns=(used, used))
    return directory


def test_inventory_missing_data_is_empty_and_creates_nothing(tmp_path):
    manager = CacheManager(tmp_path / "missing")
    state = manager.inventory()
    assert state == {"used_bytes": 0, "protected_bytes": 0, "reclaimable_bytes": 0,
                     "entries": 0, "model_bytes": 0, "recording_bytes": 0,
                     "research_bytes": 0, "_entries": []}
    assert manager.cleanup()["removed_groups"] == 0
    assert not (tmp_path / "missing").exists()


def test_fixed_groups_and_excluded_storage_have_separate_counts(tmp_path):
    managed = [group(tmp_path, "data/media/run-1", 10),
               group(tmp_path, "data/assets/lyrics/run-1", 11),
               group(tmp_path, "data/controller/comparison-audio/40", 12),
               group(tmp_path, "data/controller/subtitles/41", 13)]
    kept = [group(tmp_path, "data/models/mms", 17),
            group(tmp_path, "data/recordings/take-1", 19),
            group(tmp_path, "data/probes/experiment", 23),
            group(tmp_path, "data/tools/runtime", 29),
            group(tmp_path, "data/browser/session", 31),
            group(tmp_path, "data/controller/subtitles/not-a-queue-id", 37)]
    database = tmp_path / "data/controller/queue.sqlite"
    database.write_bytes(b"database preserved")
    token = tmp_path / "data/controller/token"
    token.write_bytes(b"token preserved")
    stray = tmp_path / "data/media/direct-file.wav"
    stray.write_bytes(b"not a managed run directory")
    manager = CacheManager(tmp_path)
    state = manager.inventory()
    assert (state["used_bytes"], state["entries"], state["protected_bytes"], state["reclaimable_bytes"]) == (46, 4, 0, 46)
    assert (state["model_bytes"], state["recording_bytes"], state["research_bytes"]) == (17, 19, 23)
    assert {entry["path"] for entry in state["_entries"]} == {str(path.resolve()) for path in managed}
    assert manager.cleanup()["removed_groups"] == 0
    cleared = manager.cleanup(clear=True)
    assert cleared["freed_bytes"] == 46 and cleared["removed_groups"] == 4
    assert cleared["used_bytes"] == 0 and cleared["over_limit"] is False
    assert all(not path.exists() for path in managed)
    assert all((path / "asset.bin").exists() for path in kept)
    assert database.read_bytes() == b"database preserved" and token.read_bytes() == b"token preserved"
    assert stray.exists()
    assert (cleared["model_bytes"], cleared["recording_bytes"], cleared["research_bytes"]) == (17, 19, 23)


def test_idle_preview_subtitles_are_counted_touched_and_cleared_unless_loaded(tmp_path):
    idle = group(tmp_path, "data/controller/subtitles/idle-youtube:zL9urqmPLvg:single", 10, 100)
    loaded = group(tmp_path, "data/controller/subtitles/idle-bilibili:BV1hA411n7rg:p2", 20, 200)
    unmanaged = group(tmp_path, "data/controller/comparison-audio/idle-youtube:zL9urqmPLvg:single", 30, 300)
    manager = CacheManager(tmp_path)
    state = manager.inventory(protected_paths=[loaded / "auto-ruby.ass"])
    assert {entry["path"] for entry in state["_entries"]} == {str(idle.resolve()), str(loaded.resolve())}
    assert (state["used_bytes"], state["protected_bytes"]) == (30, 20)
    assert manager.touch([idle / "auto-original.ass", unmanaged / "asset.bin"]) == 1
    assert idle.stat().st_mtime_ns > 100 and unmanaged.stat().st_mtime_ns == 300
    cleared = manager.cleanup(protected_paths=[loaded / "auto-ruby.ass"], clear=True)
    assert not idle.exists() and loaded.exists() and unmanaged.exists()
    assert (cleared["freed_bytes"], cleared["removed_groups"], cleared["used_bytes"]) == (10, 1, 20)


def test_lru_removes_only_enough_oldest_groups_to_meet_limit(tmp_path):
    oldest = group(tmp_path, "data/media/oldest", 10, 100)
    middle = group(tmp_path, "data/assets/separation/middle", 20, 200)
    newest = group(tmp_path, "data/assets/lyrics/newest", 30, 300)
    result = CacheManager(tmp_path).cleanup(max_bytes=40)
    assert not oldest.exists() and not middle.exists() and newest.exists()
    assert result["freed_bytes"] == 30 and result["removed_groups"] == 2
    assert result["used_bytes"] == result["reclaimable_bytes"] == 30
    assert result["over_limit"] is False


@pytest.mark.parametrize("max_bytes,protected,clear", [(20, False, False), (0, True, False), (0, True, True)])
def test_cleanup_without_removal_only_inventories_once(tmp_path, monkeypatch, max_bytes, protected, clear):
    managed = group(tmp_path, "data/media/kept", 10)
    manager = CacheManager(tmp_path)
    original = manager.inventory
    calls = 0

    def inventory(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(manager, "inventory", inventory)
    result = manager.cleanup(protected_paths=[managed] if protected else [], max_bytes=max_bytes, clear=clear)
    assert calls == 1
    assert managed.exists()
    assert (result["used_bytes"], result["freed_bytes"], result["removed_groups"]) == (10, 0, 0)
    assert result["_deletion_attempted"] is False
    assert result["protected_bytes"] == (10 if protected else 0)
    assert result["over_limit"] is (max_bytes < 10)


@pytest.mark.parametrize("protect_as", ["file", "missing_descendant", "ancestor"])
def test_protected_paths_keep_whole_groups_even_when_over_limit(tmp_path, protect_as):
    protected = group(tmp_path, "data/assets/lyrics/active", 20, 100)
    disposable = group(tmp_path, "data/media/old", 10, 200)
    path = {"file": protected / "asset.bin", "missing_descendant": protected / "future.ass",
            "ancestor": tmp_path / "data/assets"}[protect_as]
    manager = CacheManager(tmp_path)
    state = manager.inventory(protected_paths=[path])
    assert (state["protected_bytes"], state["reclaimable_bytes"]) == (20, 10)
    result = manager.cleanup(protected_paths=(value for value in [path]), max_bytes=5, clear=True)
    assert protected.exists() and not disposable.exists()
    assert result["used_bytes"] == result["protected_bytes"] == 20
    assert result["reclaimable_bytes"] == 0 and result["over_limit"] is True


def test_touch_updates_group_lru_without_changing_source_file_identity(tmp_path):
    touched = group(tmp_path, "data/media/reused", 20, 100)
    other = group(tmp_path, "data/media/other", 10, 200)
    source = touched / "asset.bin"
    os.utime(source, ns=(42, 42))
    before = source.stat()
    manager = CacheManager(tmp_path)
    assert manager.touch([source, source, "data/media/reused/future.wav"]) == 1
    after = source.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    assert touched.stat().st_mtime_ns > other.stat().st_mtime_ns
    result = manager.cleanup(max_bytes=20)
    assert touched.exists() and not other.exists() and result["freed_bytes"] == 10


def test_touch_ignores_unmanaged_or_parent_paths(tmp_path):
    managed = group(tmp_path, "data/media/run", 10, 100)
    models = group(tmp_path, "data/models/mms", 11, 200)
    recordings = group(tmp_path, "data/recordings/take", 12, 300)
    research = group(tmp_path, "data/probes/report", 13, 400)
    outside = group(tmp_path.parent, tmp_path.name + "-outside-touch", 14, 500)
    manager = CacheManager(tmp_path)
    assert manager.touch([tmp_path, tmp_path / "data", models / "asset.bin",
                          recordings, research, outside / "asset.bin"]) == 0
    assert managed.stat().st_mtime_ns == 100
    assert [path.stat().st_mtime_ns for path in (models, recordings, research, outside)] == [200, 300, 400, 500]


@pytest.mark.parametrize("relative", ["data/media/run", "data/assets/lyrics/run",
                                    "data/assets/separation/run", "data/assets/custom/run",
                                    "data/controller/comparison-audio/40", "data/controller/subtitles/41"])
def test_touch_targets_supported_groups_without_scanning_other_assets(tmp_path, monkeypatch, relative):
    managed = group(tmp_path, relative, 10, 100)
    manager = CacheManager(tmp_path)

    def unexpected_scan():
        pytest.fail("Touching known paths must not scan all cache groups")

    monkeypatch.setattr(manager, "_groups", unexpected_scan)
    assert manager.touch([managed, managed / "asset.bin", managed / "nested/future.wav"]) == 1
    assert managed.stat().st_mtime_ns > 100


def test_touch_ignores_group_parents_nondecimal_controller_groups_and_files(tmp_path):
    managed = group(tmp_path, "data/assets/lyrics/run", 10, 100)
    invalid = group(tmp_path, "data/controller/subtitles/not-a-queue-id", 10, 200)
    direct = tmp_path / "data/assets/direct-file"
    direct.write_bytes(b"not a managed directory")
    os.utime(direct, ns=(300, 300))
    manager = CacheManager(tmp_path)
    assert manager.touch([managed.parent, tmp_path / "data/media", invalid / "asset.bin",
                          tmp_path / "data/controller/subtitles", direct,
                          direct / "future.wav", tmp_path / "data/media/missing/future.wav"]) == 0
    assert managed.stat().st_mtime_ns == 100
    assert invalid.stat().st_mtime_ns == 200
    assert direct.stat().st_mtime_ns == 300


@pytest.mark.parametrize("replace_ancestor", [False, True])
def test_touch_rejects_symlinks_replaced_after_path_validation(tmp_path, monkeypatch, replace_ancestor):
    managed = group(tmp_path, "data/assets/lyrics/run", 10, 100)
    outside = group(tmp_path.parent, tmp_path.name + "-outside-touch-race", 100, 200)
    moved = tmp_path / "preserved-before-touch"
    manager = CacheManager(tmp_path)
    original = manager._parent_fd

    @contextmanager
    def parent_fd(path):
        replaced = managed.parent if replace_ancestor else managed
        replaced.rename(moved)
        replaced.symlink_to(outside, target_is_directory=True)
        with original(path) as descriptor:
            yield descriptor

    monkeypatch.setattr(manager, "_parent_fd", parent_fd)
    assert manager.touch([managed / "asset.bin"]) == 0
    assert outside.stat().st_mtime_ns == 200
    assert (outside / "asset.bin").read_bytes() == b"x" * 100


def test_symlink_roots_groups_and_internal_links_never_follow_outside(tmp_path):
    outside = group(tmp_path.parent, tmp_path.name + "-outside", 1000)
    data = tmp_path / "data"
    data.mkdir()
    (data / "media").symlink_to(outside, target_is_directory=True)
    assets = data / "assets"
    assets.mkdir()
    (assets / "linked-kind").symlink_to(outside, target_is_directory=True)
    kind = assets / "lyrics"
    kind.mkdir()
    (kind / "linked-group").symlink_to(outside, target_is_directory=True)
    managed = group(tmp_path, "data/assets/lyrics/real", 10)
    (managed / "outside-folder").symlink_to(outside, target_is_directory=True)
    (managed / "outside-file").symlink_to(outside / "asset.bin")
    controller = data / "controller"
    controller.mkdir()
    (controller / "subtitles").symlink_to(outside, target_is_directory=True)
    manager = CacheManager(tmp_path)
    state = manager.inventory()
    assert state["entries"] == 1 and state["used_bytes"] == 10
    assert manager.touch([managed / "outside-folder/asset.bin", kind / "linked-group"]) == 0
    assert manager.cleanup(clear=True)["removed_groups"] == 1
    assert not managed.exists() and (outside / "asset.bin").read_bytes() == b"x" * 1000
    assert (data / "media").is_symlink() and (kind / "linked-group").is_symlink()


def test_symlink_data_root_is_not_scanned_or_removed(tmp_path):
    outside = group(tmp_path.parent, tmp_path.name + "-outside-data", 100)
    (outside / "media/run").mkdir(parents=True)
    (outside / "media/run/audio").write_bytes(b"outside data")
    (tmp_path / "data").symlink_to(outside, target_is_directory=True)
    manager = CacheManager(tmp_path)
    assert manager.inventory()["used_bytes"] == 0
    assert manager.cleanup(clear=True)["removed_groups"] == 0
    assert (outside / "media/run/audio").read_bytes() == b"outside data"


def test_permission_failure_does_not_stop_other_groups_or_invent_freed_bytes(tmp_path, monkeypatch):
    denied = group(tmp_path, "data/media/denied", 10, 100)
    allowed = group(tmp_path, "data/media/allowed", 20, 200)
    original = shutil.rmtree

    @wraps(original)
    def remove(path, *args, **kwargs):
        if path == "denied":
            raise PermissionError("Isolated simulated permission failure")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", remove)
    result = CacheManager(tmp_path).cleanup(max_bytes=0)
    assert denied.exists() and not allowed.exists()
    assert (result["freed_bytes"], result["removed_groups"], result["used_bytes"]) == (20, 1, 10)
    assert result["over_limit"] is True


def test_clear_recomputes_after_partial_removal_error(tmp_path, monkeypatch):
    partial = group(tmp_path, "data/media/partial", 10)
    (partial / "remaining.bin").write_bytes(b"remain")
    original = shutil.rmtree

    @wraps(original)
    def remove(path, *args, **kwargs):
        if path == "partial":
            (partial / "asset.bin").unlink()
            raise PermissionError("Isolated partial cleanup failure")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", remove)
    result = CacheManager(tmp_path).cleanup(clear=True, max_bytes=0)
    assert partial.exists() and result["used_bytes"] == 6
    assert result["freed_bytes"] == 10 and result["removed_groups"] == 0
    assert result["_deletion_attempted"] is True
    assert result["reclaimable_bytes"] == 6 and result["over_limit"] is True


def test_group_removed_before_cleanup_is_skipped_and_not_counted_as_freed(tmp_path, monkeypatch):
    vanished = group(tmp_path, "data/media/vanished", 10, 100)
    remaining = group(tmp_path, "data/media/remaining", 20, 200)
    manager = CacheManager(tmp_path)
    original = manager.inventory
    first = True

    def inventory(*args, **kwargs):
        nonlocal first
        state = original(*args, **kwargs)
        if first:
            first = False
            shutil.rmtree(vanished)
        return state

    monkeypatch.setattr(manager, "inventory", inventory)
    result = manager.cleanup(max_bytes=20)
    assert remaining.exists()
    assert result["used_bytes"] == 20 and result["over_limit"] is False
    assert result["freed_bytes"] == 0 and result["removed_groups"] == 0


def test_replaced_group_symlink_is_skipped_without_claiming_outside_bytes(tmp_path, monkeypatch):
    managed = group(tmp_path, "data/media/replaced", 10)
    outside = group(tmp_path.parent, tmp_path.name + "-outside-replaced", 100)
    moved = tmp_path / "preserved-after-rename"
    manager = CacheManager(tmp_path)
    original = manager._parent_fd

    @contextmanager
    def parent_fd(path):
        managed.rename(moved)
        managed.symlink_to(outside, target_is_directory=True)
        with original(path) as descriptor:
            yield descriptor

    monkeypatch.setattr(manager, "_parent_fd", parent_fd)
    result = manager.cleanup(clear=True)
    assert result["freed_bytes"] == result["removed_groups"] == 0
    assert result["used_bytes"] == 0 and result["entries"] == 0
    assert (moved / "asset.bin").read_bytes() == b"x" * 10
    assert (outside / "asset.bin").read_bytes() == b"x" * 100


@pytest.mark.parametrize("limit", [-1, True, 1.5, float("inf"), "20"])
def test_invalid_limit_has_no_filesystem_side_effect(tmp_path, limit):
    preserved = group(tmp_path, "data/media/run", 10)
    with pytest.raises(ValueError):
        CacheManager(tmp_path).cleanup(max_bytes=limit, clear=True)
    assert preserved.exists()


def test_default_limit_is_twenty_gib_and_clear_requires_boolean(tmp_path):
    assert DEFAULT_MAX_BYTES == 20 * 1024 ** 3
    preserved = group(tmp_path, "data/media/run", 10)
    with pytest.raises(ValueError):
        CacheManager(tmp_path).cleanup(clear="false")
    assert preserved.exists()


def test_nested_junction_is_not_counted_or_protected(tmp_path, monkeypatch):
    manager = CacheManager(tmp_path)
    folder = group(tmp_path, "data/media/song", 27)
    junction = group(folder, "external", 400)
    monkeypatch.setattr(Path, "is_junction", lambda path: path == junction)
    assert manager._bytes(folder) == 27
    assert not manager._paths([junction / "asset.bin"])
