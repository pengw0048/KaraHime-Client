import json

import pytest

from karoki import lyric_pack


def _sources(directory):
    document = directory / "publisher" / "page.json"
    document.parent.mkdir(parents=True)
    document.write_text('{"lines": ["歌"]}', encoding="utf-8")
    return {"candidates": [{"kind": "publisher_plain", "lines": [{"text": "歌"}], "source_document_path": str(document)}],
            "warnings": [], "hint": "ja", "selected_language_hint": "auto", "duration": 200.5,
            "description_references": {"candidates": [], "warnings": []}}


def test_two_retrievals_in_different_directories_give_the_same_bytes(tmp_path):
    packs = []
    for name in ("first", "second"):
        folder = tmp_path / name
        sources = _sources(folder)
        (folder / "publisher" / "index.json").write_text(json.dumps(
            {"path": str(folder / "publisher" / "page.json"), "source_document_path": str(folder / "publisher" / "page.json")}))
        sources["candidates"][0]["index"] = str(folder / "publisher" / "index.json")
        packs.append(lyric_pack.build("歌", {}, sources, folder))
    assert lyric_pack.encode(packs[0]) == lyric_pack.encode(packs[1]) and str(tmp_path) not in json.dumps(packs[0])
    index = json.loads(packs[0]["files"]["publisher/index.json"])
    assert index["path"] == lyric_pack.FILE_PREFIX + "publisher/page.json"


def test_two_selections_of_one_video_give_the_same_pack(tmp_path):
    song = {"video_id": "v", "uploader": "u", "metadata": {"title": "歌", "elapsed_seconds": 1.2}}
    first = song | {"search_id": "a", "_index": 0, "rank_in_provider": 1, "thumbnail_url": "https://a/t.jpg"}
    # A selection restored from a saved probe carries the search's language, which the app never sets.
    second = song | {"search_id": "b", "_index": 5, "rank_in_category": 2, "search_filter": "songs", "language": None,
                     "recommended_from": "x", "metadata": {"title": "歌", "elapsed_seconds": 3.4}}
    sources = _sources(tmp_path)
    packs = [lyric_pack.build("歌", metadata, sources, tmp_path) for metadata in (first, second)]
    assert lyric_pack.encode(packs[0]) == lyric_pack.encode(packs[1])
    assert packs[0]["metadata"] == {"video_id": "v", "uploader": "u", "metadata": {"title": "歌"}}


def test_a_source_whose_file_is_outside_the_retrieval_directory_is_not_packed(tmp_path):
    sources = _sources(tmp_path / "client")
    sources["candidates"][0]["source_document_path"] = __file__
    with pytest.raises(ValueError):
        lyric_pack.build("歌", {}, sources, tmp_path / "client")


def test_the_random_name_of_a_subtitle_directory_does_not_change_the_pack(tmp_path):
    packs = []
    for name in ("source-0123456789ab", "source-ba9876543210"):
        root = tmp_path / name[-4:]
        subtitles = root / name / "subtitles.vtt"
        subtitles.parent.mkdir(parents=True)
        subtitles.write_text("WEBVTT", encoding="utf-8")
        sources = _sources(root)
        sources["candidates"].append({"kind": "provider_subtitles", "lines": [{"text": "歌"}], "path": str(subtitles)})
        packs.append(lyric_pack.build("歌", {}, sources, root))
    assert json.dumps(packs[0], sort_keys=True) == json.dumps(packs[1], sort_keys=True)
    path = packs[0]["sources"]["candidates"][1]["path"]
    assert packs[0]["files"][path.removeprefix(lyric_pack.FILE_PREFIX)] == "WEBVTT"


@pytest.mark.parametrize("measured", [179.8, 180.2, 180.0])
def test_prefetch_and_normal_lookup_give_identical_files_for_upload(tmp_path, monkeypatch, measured):
    from karoki import lyric_catalogues, lyrics

    def retrieve(media, title, metadata, directory, *, duration):
        assert duration == 180
        directory.mkdir()
        lines = lyric_catalogues._plain_lines("A lyric line\nAnother line", duration, "Song", "Singer")
        doc = directory / "catalogue.json"
        doc.write_text(json.dumps({"source_lines": lines}))
        track = directory / "native.vtt"
        track.write_text("WEBVTT\n\n02:55.000 --> 03:00.150\nReal cue\n")
        return {"duration": duration, "candidates": [
            {"kind": "catalogue_plain", "lines": lines, "source_document_path": str(doc)},
            {"kind": "provider_subtitle", "duration": duration, "path": str(track),
             "lines": lyrics.parse_subtitles(track.read_text(), duration)}],
            "rule_sources": {"candidates": [{"lines": lines}]}}

    monkeypatch.setattr(lyric_pack, "retrieve", retrieve)
    monkeypatch.setattr(lyrics, "_duration", lambda _: measured)
    info = {"metadata": {"identity_check": "PASS", "duration_seconds": 180}}
    early, normal = tmp_path / "early.json", tmp_path / "normal.json"
    lyric_pack.write_pack(None, "Song", info, tmp_path / "first", early)
    lyric_pack.write_pack(tmp_path / "video", "Song", info, tmp_path / "second", normal)
    pack = lyric_pack.finalize_duration(json.loads(early.read_bytes()), measured)
    sources = pack["sources"]
    rows = sources["candidates"][0]["lines"]
    assert rows and all(line["end_ms"] == round(measured * 1000) for line in rows)
    assert rows == json.loads(pack["files"]["catalogue.json"])["source_lines"]
    assert rows == sources["rule_sources"]["candidates"][0]["lines"]
    assert sources["candidates"][1]["lines"] == lyrics.parse_subtitles(pack["files"]["native.vtt"], measured)
    actual = lyric_pack.encode(pack)
    assert actual == normal.read_bytes()
