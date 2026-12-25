from copy import deepcopy

import pytest

from karoki import search_ranking as ranking


def item(title, identifier, duration=200000, **fields):
    return {"title": title, "video_id": identifier, "duration_ms": duration,
            "result_token": "token-" + identifier, "thumbnail_url": "https://example.test/image", **fields}


def rank(query, providers):
    """Number each provider's rows as its typed-query list, as Pipeline.search does."""
    return ranking.rerank_results(query, {provider: {"results": [
        {**row, "source_slots": row.get("source_slots", [["main", provider, position]])}
        for position, row in enumerate(group["results"], 1)]} for provider, group in providers.items()})


def ids(result):
    return [row["video_id"] for row in result["results"]]


def test_sources_are_interleaved_by_their_own_order_without_changing_input():
    providers = {"bilibili": {"results": [item("Song Artist MV", "bili-1"), item("Song Artist", "bili-2")]},
                 "youtube_music": {"results": [item("Song Artist", "music-1", media_kind="video",
                                                    music_video_type="MUSIC_VIDEO_TYPE_OMV")]},
                 "youtube": {"results": [item("Song Artist cover", "yt-1"), item("Song Artist Official MV", "yt-2"),
                                         item("Song Artist live", "yt-3")]}}
    original = deepcopy(providers)
    result = rank("Song Artist", providers)
    assert ids(result) == ["yt-1", "bili-1", "music-1", "yt-2", "bili-2", "yt-3"]
    assert result["ranking"]["method"] == "source_order" and result["ranking"]["candidate_count"] == 6
    assert result["results"][0]["result_token"] == "token-yt-1"
    assert providers == original


def test_a_recording_several_sources_returned_takes_its_best_place():
    shared = item("Song Artist", "same", media_kind="video", music_video_type="MUSIC_VIDEO_TYPE_OMV",
                  source_slots=[["main", "youtube_music", 2], ["main", "youtube", 1]])
    providers = {"youtube_music": {"results": [item("Song Artist MV", "music-1", media_kind="video",
                                                     music_video_type="MUSIC_VIDEO_TYPE_UGC"), shared]},
                 "bilibili": {"results": [item("Song Artist", "bili-1")]}}
    assert ids(rank("Song Artist", providers)) == ["same", "bili-1", "music-1"]


@pytest.mark.parametrize("query", ["晴天", "晴天 伴奏"])
def test_platform_order_is_preserved_for_all_versions(query):
    providers = {"youtube": {"results": [
        item("晴天 伴奏", "backing"), item("Sunny Day", "translated"),
        item("晴天 教程", "tutorial"), item("晴天", "exact"), item("合集", "collection", 1300000)]},
        "bilibili": {"results": [item("晴天 歌ってみた カラオケ", "sung"),
                                item("晴天 Off Vocal", "off"), item("晴天", "flag", instrumental_hint=True)]}}
    assert ids(rank(query, providers)) == [
        "backing", "sung", "translated", "off", "tutorial", "flag", "exact", "collection"]


@pytest.mark.parametrize("title", ["無伴奏合唱 鴻雁", "Song Karaoke sung live", "糸 カラオケ音源で歌ってみた"])
def test_vocal_versions_keep_their_position(title):
    assert ids(rank("Song", {"youtube": {"results": [item(title, "first"), item("Song", "second")]}})) == [
        "first", "second"]


def test_twenty_results_remain_available_after_ranking():
    providers = {"youtube": {"results": [item("Song version " + str(index), str(index)) for index in range(20)]}}
    assert len(rank("Song", providers)["results"]) == 20


@pytest.mark.parametrize('song', ['Alive', 'ALIVE', 'Deliver', 'Livewire', 'Discover', 'Officially Yours', 'Recover', 'Unofficial', 'River'])
def test_version_markers_do_not_match_inside_english_song_words(song):
    assert ranking.version_kind(song) == 'other'
    assert rank(song, {'youtube': {'results': [item(song, 'literal')]}})['results'][0]['version_kind'] == 'other'


@pytest.mark.parametrize('title,expected', [
    ('Alive (Live)', 'live'),
    ('Discover - Cover', 'cover'),
    ('Officially Yours (Official MV)', 'original'),
    ('糸LIVE', 'live'),
    ('糸Cover', 'cover'),
    ('糸Official', 'original'),
    ('糸Official4K', 'original'),
    ('Iofi Sings Anata no Utahime 【Iofi 3DLIVE BDAY 2024】', 'live'),
    ('Song [2DLive]', 'live'),
    ('Song [2D LIVE]', 'live'),
    ('Song [3d live]', 'live'),
    ('Song [3dLiVe]', 'live'),
])
def test_version_markers_preserve_separate_labels_and_cjk_dirty_titles(title, expected):
    assert ranking.version_kind(title) == expected


@pytest.mark.parametrize("title", ["Song Instrumental Cover", "糸 ピアノ弾いてみた カバー", "Song Piano Cover",
                                   "Song off vocal版", "Song (オフボーカル)"])
def test_explicit_backing_tracks_and_instrument_covers_are_instrumental(title):
    assert ranking.version_kind(title) == "instrumental"


def test_affirmative_singing_alone_does_not_relabel_an_original_or_live_performance_as_cover():
    assert ranking.version_kind("Song Official MV Sung by the original artist") == "original"
    assert ranking.version_kind("Song Karaoke sung live by the original artist") == "live"
    assert ranking.version_kind("糸 カラオケ音源で歌ってみた") == "cover"


def test_instrument_or_past_life_words_alone_do_not_classify_a_singing_mv_as_explainer():
    assert ranking.version_kind("呼斯楞《鸿雁》原唱 MV 二胡现场加入") == "live"
    assert ranking.version_kind("Artist《前世》Official MV") == "original"


@pytest.mark.parametrize("title", ["东方合唱团 无伴奏合唱《鸿雁》", "無伴奏合唱 鴻雁"])
def test_acappella_is_a_singing_version_and_has_no_instrumental_marker(title):
    assert ranking.version_kind(title) == "other"
    assert ranking._ACCOMPANIMENT.search(title) is None


@pytest.mark.parametrize(("query", "title", "kind"), [
    ("cover me up jason isbell", "Jason Isbell - Cover Me Up (Official Video)", "original"),
    ("live forever oasis", "Oasis - Live Forever (Official Video)", "original"),
    ("oasis wonderwall", "Oasis - Wonderwall (Live at Knebworth)", "live")])
def test_words_from_the_query_are_not_version_tags(query, title, kind):
    result = rank(query, {"youtube": {"results": [item(title, "x")]}})["results"][0]
    assert result["version_kind"] == kind


@pytest.mark.parametrize(("title", "expected"), [
    ("晴天 Cover版", "cover"), ("晴天 LIVE版", "live"), ("晴天 MV版", "original"), ("周杰伦晴天MV高清", "original"),
    ("【ＭＶ】晴天", "original"), ("晴天 ｃｏｖｅｒ", "cover"), ("晴天 ＬＩＶＥ", "live"),
    ("MVP", "other"), ("AMV 晴天", "other"), ("Livewire", "other"), ("Discovery", "other"),
])
def test_version_labels_touching_cjk_or_in_full_width_are_recognised(title, expected):
    assert ranking.version_kind(title) == expected


def test_full_width_query_words_in_the_title_are_still_not_version_tags():
    title = "Jason Isbell - Ｃｏｖｅｒ Ｍｅ Ｕｐ (Official Video)"
    result = rank("cover me up jason isbell", {"youtube": {"results": [item(title, "x")]}})
    assert result["results"][0]["version_kind"] == "original"


@pytest.mark.parametrize("title", ["【Live2D】晴天 MV", "Live2D 晴天"])
def test_a_live2d_tag_is_not_a_live_recording(title):
    assert ranking.version_kind(title) != "live"
