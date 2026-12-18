from copy import deepcopy

import pytest

from karoki import search_ranking as ranking


def item(title, identifier, duration=200000, **fields):
    return {"title": title, "video_id": identifier, "duration_ms": duration,
            "result_token": "token-" + identifier, "thumbnail_url": "https://example.test/image", **fields}


def rank(query, providers, kind="song"):
    """Number each provider's rows as its typed-query list, as Pipeline.search does."""
    return ranking.rerank_results(query, {provider: {"results": [
        {**row, "source_slots": row.get("source_slots", [["main", provider, position]])}
        for position, row in enumerate(group["results"], 1)]} for provider, group in providers.items()}, kind)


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


def test_wrong_songs_go_last_and_tutorials_collections_and_long_shows_before_them():
    providers = {"youtube": {"results": [item("Adele Someone Like You Official", "wrong", uploader="Adele"),
                                         item("Adele Rolling in the Deep guitar tutorial", "tutorial"),
                                         item("Adele Rolling in the Deep full concert", "concert"),
                                         item("Adele Rolling in the Deep", "long", 1_500_000),
                                         item("Adele Rolling in the Deep Cover", "cover")]},
                 "bilibili": {"results": [item("Adele Rolling in the Deep 现场", "live")]}}
    result = rank("Adele Rolling in the Deep", providers)
    assert ids(result) == ["live", "cover", "tutorial", "concert", "long", "wrong"]
    rows = {row["video_id"]: row for row in result["results"]}
    assert rows["wrong"]["relevance_match"] is False and rows["cover"]["version_kind"] == "cover"
    assert rows["tutorial"]["version_kind"] == "tutorial" and rows["concert"]["version_kind"] == "collection"


def test_a_song_search_takes_typed_query_rows_before_accompaniment_rows_within_a_tier():
    providers = {"youtube": {"results": [
        item("米津玄師 Lemon カラオケ", "extra-1", source_slots=[["extra", "youtube", 1]]),
        item("米津玄師 Lemon", "main-2", source_slots=[["main", "youtube", 2]]),
        item("米津玄師 Lemon MV", "main-1", source_slots=[["main", "youtube", 1]]),
        item("米津玄師 Flamingo", "main-partial", source_slots=[["main", "youtube", 3]])]}}
    result = rank("米津玄師 Lemon", providers)
    # A complete match from the accompaniment query precedes a typed-query row matching only some words.
    assert ids(result) == ["main-1", "main-2", "extra-1", "main-partial"]
    assert result["results"][-1]["relevance_match"] is True


def test_an_accompaniment_search_leads_with_the_accompaniment_query_and_matching_accompaniments():
    providers = {"youtube": {"results": [
        item("Song Artist Official MV", "main-1", source_slots=[["main", "youtube", 1]]),
        item("Song Artist Off Vocal", "main-2", source_slots=[["main", "youtube", 2]]),
        item("Song Artist Official MV", "extra-1", source_slots=[["extra", "youtube", 1]]),
        item("Song Artist カラオケ", "extra-2", source_slots=[["extra", "youtube", 2]])]}}
    result = rank("Song Artist", providers, kind="instrumental")
    assert ids(result) == ["extra-2", "main-2", "extra-1", "main-1"]
    assert [row["version_kind"] for row in result["results"][:2]] == ["instrumental"] * 2


def test_a_sung_karaoke_title_is_a_cover_and_not_an_accompaniment():
    title = "NGT48『Maxとき315号』生音風 カラオケ音源 で 女性 が歌ってみた Cover Songs 【歌詞付き】【MV】"
    assert ranking.version_kind(title) == "cover"
    providers = {"youtube": {"results": [item(title, "sung"), item("NGT48 Maxとき315号 カラオケ Off Vocal 歌詞付き", "backing")]}}
    assert ids(rank("NGT48 Maxとき315号", providers, kind="instrumental")) == ["backing", "sung"]


def test_twenty_results_remain_available_after_ranking():
    providers = {"youtube": {"results": [item("Song version " + str(index), str(index)) for index in range(20)]}}
    assert len(rank("Song", providers)["results"]) == 20


def test_catalogue_artist_establishes_a_match_and_another_song_by_that_artist_does_not():
    def omv(title, identifier, artist):
        return item(title, identifier, music_video_type="MUSIC_VIDEO_TYPE_OMV", artist=artist,
                    artists=[{"name": artist}], uploader=None, media_kind="video")
    for query, artist, wrong, right in (("beyond 海阔天空", "Beyond", "光辉岁月", "海阔天空"),
                                        ("jay chou 晴天", "Jay Chou", "七里香", "晴天 - Sunny Day"),
                                        ("周杰伦 晴天", "Jay Chou", "七里香", "晴天 - Sunny Day"),
                                        ("周杰伦 mojito", "周杰倫", "晴天", "Mojito")):
        result = rank(query, {"youtube_music": {"results": [omv(wrong, "wrong", artist), omv(right, "right", artist)]}})
        assert ids(result) == ["right", "wrong"], query
        assert [row["relevance_match"] for row in result["results"]] == [True, False]
        assert result["results"][0]["version_kind"] == "original"


def test_unspaced_cjk_query_matches_like_the_spaced_query():
    # Another song by the artist names only some query words, so it follows the complete matches.
    rows = [item("周杰伦 七里香", "other", uploader="fan"),
            item("周杰倫 Jay Chou【晴天 Sunny Day】Official MV", "official", uploader="周杰倫 Jay Chou"),
            item("周杰伦晴天 无损音质", "lossless", uploader="someone"),
            item("【周杰伦】晴天 MV", "bracket", uploader="fan")]

    def matched(query):
        return [(row["video_id"], row["relevance_match"]) for row in rank(query, {"youtube": {"results": rows}})["results"]]

    assert matched("周杰伦晴天") == matched("周杰伦 晴天") == [
        ("official", True), ("lossless", True), ("bracket", True), ("other", True)]
    joined = [item("中島みゆき糸MV", "joined"), item("【カラオケ】糸 / 中島みゆき", "apart")]
    assert all(row["relevance_match"] for row in rank("中島みゆき糸", {"youtube": {"results": joined}})["results"])
    assert ranking._segmented("周杰伦晴天", ["【周杰伦】晴天 MV"]) == "周杰伦 晴天"
    assert ranking._segmented("ラムジplanet", ["ラムジ PLANET Lyric Video"]) == "ラムジ planet"
    # Without candidates that write the words apart, or for Latin words, the query stays as typed.
    assert ranking._segmented("周杰伦晴天", ["周杰伦晴天 无损音质"]) == "周杰伦晴天"
    assert ranking._segmented("loveyou", ["love you"]) == "loveyou"


def test_single_characters_standing_alone_in_unrelated_titles_do_not_split_a_song_name():
    rows = [item("晴天 MV", "song", uploader="x"), item("天 天 向上", "days", uploader="y"),
            item("晴 雨", "weather", uploader="z")]
    result = {row["video_id"]: row for row in rank("晴天", {"youtube": {"results": rows}})["results"]}
    assert [result[name]["relevance_match"] for name in ("song", "days", "weather")] == [True, False, False]
    assert ranking._segmented("晴天", ["天 天 向上", "晴 雨"]) == "晴天"
    assert ranking._segmented("小幸运", ["小 宇宙", "幸运 星"]) == "小幸运"
    # One title writing every piece apart still splits a one-kanji song from its artist, even beside the joined form.
    titles = ["中島みゆき糸 MV", "【カラオケ】糸 / 中島みゆき"]
    assert ranking._segmented(ranking.normalized("中島みゆき糸"), titles) == ranking.normalized("中島みゆき 糸")
    assert ranking._segmented("周杰伦晴天", ["周杰伦 稻香", "晴天 cover"]) == "周杰伦 晴天"


@pytest.mark.parametrize(("query", "wrong", "right"), [
    ("十年 陈奕迅", item("陈奕迅 - 浮夸", "wrong", uploader="十年老歌"), item("陈奕迅《十年》", "right", uploader="fan")),
    ("晴天", item("周杰伦 - 七里香", "wrong", uploader="晴天音乐台"), item("周杰伦 - 晴天", "right", uploader="fan")),
    ("Lemon", item("YOASOBI - 夜に駆ける", "wrong", uploader="Lemon Music"),
     item("米津玄師 Lemon カラオケ", "right", uploader="karaoke")),
])
def test_an_upload_channel_named_like_the_query_does_not_make_another_song_match(query, wrong, right):
    assert ids(rank(query, {"youtube": {"results": [wrong, right]}})) == ["right", "wrong"]


def test_a_credit_the_query_names_confirms_the_performer_but_not_another_song():
    rows = [item("浮夸 MV", "other-song", uploader="陈奕迅"), item("十年 MV", "song", uploader="陈奕迅 Eason Chan")]
    result = {row["video_id"]: row for row in rank("陈奕迅 十年", {"youtube": {"results": rows}})["results"]}
    assert result["song"]["relevance_match"] is True and result["other-song"]["relevance_match"] is False
    # A query that is only the performer's name still matches the performer's videos.
    assert all(row["relevance_match"] for row in rank("陈奕迅", {"youtube": {"results": rows}})["results"])
    assert ranking._lexical("十年 陈奕迅", "浮夸", credits="陈奕迅") == 0
    assert ranking._lexical("十年 陈奕迅", "十年", credits="陈奕迅") == 1
    assert ranking._lexical("十年 陈奕迅", "浮夸 陈奕迅") == .5


@pytest.mark.parametrize(("query", "official"), [
    ("taylor swift shake it off", item("Shake It Off", "official", uploader="Taylor Swift - Topic")),
    ("bliss milet", item("bliss", "official", uploader="milet Official YouTube Channel")),
    ("五月天 倔强", item("倔强", "official", uploader="Mayday五月天")),
])
def test_an_artist_channel_with_a_label_or_second_script_still_names_the_performer(query, official):
    assert rank(query, {"youtube": {"results": [official]}})["results"][0]["relevance_match"] is True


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



def test_ugc_channel_names_are_not_inferred_as_song_performers():
    video = item("Different song", "ugc", provider="youtube_music", media_kind="video",
                 music_video_type="MUSIC_VIDEO_TYPE_UGC", artists=[{"name": "Adele"}], uploader=None)
    assert ranking._artist_text(video) == ""



def test_instrument_or_past_life_words_alone_do_not_classify_a_singing_mv_as_explainer():
    assert ranking.version_kind("呼斯楞《鸿雁》原唱 MV 二胡现场加入") == "live"
    assert ranking.version_kind("Artist《前世》Official MV") == "original"


@pytest.mark.parametrize("title", ["东方合唱团 无伴奏合唱《鸿雁》", "無伴奏合唱 鴻雁"])
def test_acappella_is_a_singing_version_and_has_no_instrumental_marker(title):
    assert ranking.version_kind(title) == "other"
    assert ranking._ACCOMPANIMENT.search(title) is None

def test_single_kanji_is_not_a_substring_song_identity():
    assert ranking._lexical("糸", "心の糸") == 0
    assert ranking._lexical("糸", "【カラオケ】糸 / 中島みゆき") == 1



@pytest.mark.parametrize(("query", "title", "kind"), [
    ("cover me up jason isbell", "Jason Isbell - Cover Me Up (Official Video)", "original"),
    ("live forever oasis", "Oasis - Live Forever (Official Video)", "original"),
    ("oasis wonderwall", "Oasis - Wonderwall (Live at Knebworth)", "live")])
def test_words_from_the_query_are_not_version_tags(query, title, kind):
    result = rank(query, {"youtube": {"results": [item(title, "x")]}})["results"][0]
    assert result["version_kind"] == kind



def test_only_a_performer_in_another_script_leaves_a_missing_query_word_neutral():
    assert ranking._lexical("周杰伦 晴天", "晴天 - Sunny Day Jay Chou", "Jay Chou") == 1
    assert ranking._lexical("jay chou mojito", "Mojito 周杰倫", "周杰倫") == 1
    assert ranking._lexical("周杰伦 晴天", "晴天 五月天", "五月天") == .5
    assert ranking._lexical("周杰伦 晴天", "晴天 G.E.M. 邓紫棋", "G.E.M. 邓紫棋") == .5
    assert ranking._lexical("周杰伦 晴天", "七里香 Jay Chou", "Jay Chou") == 0
    assert ranking._lexical("周杰伦 晴天", "晴天 - Sunny Day") == .5


def test_a_version_word_or_number_is_never_neutral():
    assert ranking._lexical("晴天 live", "晴天", "周杰倫") == .5
    assert ranking._lexical("晴天 2004", "晴天", "周杰倫") == .5


def test_a_query_naming_the_performer_still_requires_the_song_in_another_script():
    # The artist words already match the performer, so the missing word is the song title.
    assert round(ranking._lexical("jay chou 晴天", "七里香 Jay Chou", "Jay Chou"), 3) == .667
    assert ranking._lexical("beyond 海阔天空", "光辉岁月 Beyond", "Beyond") == .5
    assert ranking._lexical("周杰伦 mojito", "晴天 周杰倫", "周杰倫") == .5
    assert ranking._lexical("beyond 海阔天空", "海阔天空 Beyond", "Beyond") == 1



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



def test_a_slash_separated_channel_names_each_performer():
    row = item("夜に駆ける", "official", uploader="Ayase / YOASOBI")
    assert rank("yoasobi", {"youtube": {"results": [row]}})["results"][0]["relevance_match"] is True


@pytest.mark.parametrize("title", ["【Live2D】晴天 MV", "Live2D 晴天"])
def test_a_live2d_tag_is_not_a_live_recording(title):
    assert ranking.version_kind(title) != "live"


@pytest.mark.parametrize(("query", "uploader", "title"), [
    ("十年 陈奕迅", "十年 老歌", "陈奕迅 - 浮夸"), ("晴天", "晴天 音乐台", "周杰伦 - 七里香"),
    ("lemon", "Lemon音乐", "YOASOBI - 夜に駆ける"), ("lemon", "Lemon Music", "YOASOBI - 夜に駆ける"),
])
def test_a_spaced_or_labelled_channel_name_is_not_split_into_a_credit(query, uploader, title):
    assert ranking._named_credits(ranking.normalized(query), {"uploader": uploader}) == ""
