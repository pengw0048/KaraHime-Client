"""A song's cloud result on disk: install, the validity record, and what it holds."""
import json

import pytest

from karoki import cloud_result

MEDIA = {"path": "/media/song.mkv", "bytes": 10, "mtime_ns": 5}
LINE = {"text": "Hello world", "start_ms": 1000, "end_ms": 2000, "units": [
    {"text": "Hello", "start_ms": 1000, "end_ms": 1500, "char_start": 0, "char_end": 5},
    {"text": "world", "start_ms": 1500, "end_ms": 2000, "char_start": 6, "char_end": 11}]}


def downloaded(directory, document, *, notes=None):
    for name in cloud_result.STEMS:
        (directory / name).write_bytes(b"stem")
    (directory / "lyrics.json").write_text(json.dumps(document))
    (directory / "check.json").write_text(json.dumps({"status": "not_instrumental", "skip_recommended": False}))
    if notes is not None:
        (directory / "notes.json").write_text(json.dumps({"key": "k", "notes": {"notes": notes}}))
        (directory / "sheet.json").write_text(json.dumps({"key": "k", "sheet": {"lines": []}}))
    return cloud_result.install(directory, media=MEDIA, audio={"sha256": "a"}, pack={"sha256": "p"}, version="v1")


def test_install_renders_subtitles_and_records_what_the_result_belongs_to(tmp_path):
    record = downloaded(tmp_path, {"status": "verified", "language": "en", "lines": [LINE]})
    assert "Hello" in (tmp_path / "lyrics.ass").read_text(encoding="utf-8")
    assert cloud_result.saved(tmp_path) == record
    assert record == {"client_version": cloud_result.CLIENT_VERSION, "version": "v1", "media": MEDIA,
                      "audio": {"sha256": "a"}, "pack": {"sha256": "p"}}
    assert cloud_result.detection(tmp_path, MEDIA)["source_identity"] == MEDIA


def test_a_song_without_lyrics_gets_no_subtitles_and_no_notes(tmp_path):
    downloaded(tmp_path, {"status": "unavailable", "lines": []})
    assert not (tmp_path / "lyrics.ass").exists()
    assert cloud_result.saved(tmp_path) is not None
    assert cloud_result.notes(tmp_path) is None and cloud_result.learning(tmp_path) is None


@pytest.mark.parametrize("change,valid", [
    ({}, True),
    ({"media": MEDIA | {"mtime_ns": 6}}, False),
    ({"client": cloud_result.CLIENT_VERSION + 1}, False),
])
def test_a_result_is_current_for_its_media_and_the_client_version(tmp_path, monkeypatch, change, valid):
    downloaded(tmp_path, {"status": "unavailable", "lines": []})
    monkeypatch.setattr(cloud_result, "CLIENT_VERSION", change.get("client", cloud_result.CLIENT_VERSION))
    record = cloud_result.saved(tmp_path)
    assert record["version"] == "v1" and cloud_result.current(record, change.get("media", MEDIA)) is valid


def test_a_result_with_a_missing_file_is_not_saved(tmp_path):
    downloaded(tmp_path, {"status": "unavailable", "lines": []})
    (tmp_path / "instrumental.opus").unlink()
    assert cloud_result.saved(tmp_path) is None
    assert not cloud_result.current(None, MEDIA)


def test_notes_and_sheet_load_only_when_the_song_has_notes(tmp_path):
    note = {"start": 1.0, "end": 2.0, "midi": 60}
    downloaded(tmp_path, {"status": "verified", "language": "en", "lines": [LINE]}, notes=[note])
    assert cloud_result.notes(tmp_path) == {"notes": [note]}
    assert cloud_result.learning(tmp_path) == ({"notes": [note]}, {"lines": []})
    (tmp_path / "notes.json").write_text(json.dumps({"key": "k", "notes": {"notes": []}}))
    assert cloud_result.notes(tmp_path) is None and cloud_result.learning(tmp_path) is None
