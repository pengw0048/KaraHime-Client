"""Playlist links and provider results are bound to exact recordings."""

import io
import json
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from karoki import playlist_import
from karoki import youtube_music


PLAYLIST_ID = "PLsingers_Here-0123"
VIDEO_ID = "abcdefghijk"


@pytest.mark.parametrize(("url", "provider"), [
    (f"https://www.youtube.com/playlist?list={PLAYLIST_ID}&si=ignored", "youtube"),
    (f"\nhttps://music.youtube.com/playlist?list={PLAYLIST_ID}&amp;si=ignored\n", "youtube_music"),
    (f"https://m.youtube.com/watch?v={VIDEO_ID}&list={PLAYLIST_ID}&index=3", "youtube"),
    (f"https://youtu.be/{VIDEO_ID}?si=ignored&list={PLAYLIST_ID}", "youtube"),
    (f"https://music.youtube.com/watch?v={VIDEO_ID}&list={PLAYLIST_ID}", "youtube_music"),
    (f"歌单分享「想唱的歌」 https://www.youtube.com/playlist?list={PLAYLIST_ID}。", "youtube"),
])
def test_playlist_link_preserves_source_and_only_playlist_identity(url, provider):
    assert playlist_import.parse_playlist_url(url) == (provider, PLAYLIST_ID)


@pytest.mark.parametrize("url", [
    f"http://www.youtube.com/playlist?list={PLAYLIST_ID}",
    f"https://music.youtube.com.evil.test/playlist?list={PLAYLIST_ID}",
    f"https://www.youtube.com@127.0.0.1/playlist?list={PLAYLIST_ID}",
    f"https://user@www.youtube.com/playlist?list={PLAYLIST_ID}",
    f"https://@www.youtube.com/playlist?list={PLAYLIST_ID}",
    f"https://www.youtube.com:8443/playlist?list={PLAYLIST_ID}",
    f"https://www.youtube.com/redirect?list={PLAYLIST_ID}",
    f"https://www.youtube.com/playlist?list={PLAYLIST_ID}&list=",
    f"https://www.youtube.com/watch?v={VIDEO_ID}",
    f"https://www.youtube.com/watch?v=wrong&list={PLAYLIST_ID}",
    f"https://youtu.be/extra/{VIDEO_ID}?list={PLAYLIST_ID}",
    "https://music.youtube.com/playlist?list=LM",
    "https://www.youtube.com/playlist?list=WL",
    "https://www.youtube.com/playlist?list=RDabcdefghijk",
    "https://music.youtube.com/playlist?list=OLAK5uy_album",
    f"https://www.youtube.com/playlist?list={PLAYLIST_ID} https://space.bilibili.com/1/favlist?fid=123",
])
def test_non_shareable_collections_and_non_playlist_links_are_rejected(url):
    with pytest.raises(ValueError, match=playlist_import.INVALID_LINK):
        playlist_import.parse_playlist_url(url)


@pytest.mark.parametrize("url", [
    "https://space.bilibili.com/123456/favlist?fid=1234506&ftype=create&spm_id_from=333",
    "https://space.bilibili.com/987654/favlist/?fid=1234506&ftype=collect&ctype=11",
    "https://www.bilibili.com/medialist/detail/ml1234506?from=share",
    "https://m.bilibili.com/list/ml1234506?oid=654321",
    "【想唱的歌】\nhttps://www.bilibili.com/list/ml1234506 点击查看",
])
def test_bilibili_folder_links_identify_one_collection(url):
    assert playlist_import.parse_playlist_url(url) == ("bilibili", "1234506")


@pytest.mark.parametrize("url", [
    "https://space.bilibili.com/123456/favlist",
    "https://space.bilibili.com/123456/favlist?fid=1234506&fid=456",
    "https://space.bilibili.com/123456/favlist?fid=1234506&ctype=21&ftype=collect",
    "https://space.bilibili.com/123456/lists/1234506?type=season",
    "https://space.bilibili.com.evil.test/123456/favlist?fid=1234506",
    "https://www.bilibili.com/watchlater/#/list",
    "https://www.bilibili.com/video/BV1ob411y7L9/?p=2",
    "https://www.bilibili.com/list/ml1234506/related",
])
def test_bilibili_explicit_folder_is_required(url):
    with pytest.raises(ValueError, match=playlist_import.INVALID_LINK):
        playlist_import.parse_playlist_url(url)


@pytest.mark.parametrize(("destination", "expected"), [
    ("https://space.bilibili.com/123456/favlist?fid=1234506", ("bilibili", "1234506")),
    ("https://www.bilibili.com/list/ml1234506?track=1", ("bilibili", "1234506")),
    ("https://www.bilibili.com/video/BV1ob411y7L9/", None),
    ("https://www.bilibili.com.evil.test/list/ml1234506", None),
    ("https://127.0.0.1/list/ml1234506", None),
])
def test_short_link_resolves_only_to_an_allowed_folder(monkeypatch, destination, expected):
    from karoki import url_sources

    calls = []

    def open_redirect(request, *, timeout):
        calls.append((request.get_method(), request.full_url))
        return SimpleNamespace(getcode=lambda: 302, close=lambda: None, headers={"Location": destination})

    monkeypatch.setattr(url_sources.urllib.request, "build_opener", lambda *_: SimpleNamespace(open=open_redirect))
    url = "【想唱的歌-哔哩哔哩】 https://b23.tv/ShortShare?tracking=ignored。"
    if expected:
        assert playlist_import.parse_playlist_url(url) == expected
    else:
        with pytest.raises(ValueError, match=playlist_import.INVALID_LINK):
            playlist_import.parse_playlist_url(url)
    assert calls == [("HEAD", "https://b23.tv/ShortShare")]


def test_bilibili_import_reads_pages_and_pins_the_first_part(monkeypatch):
    first = {"type": 2, "attr": 0, "title": "Multi-part live performance", "bvid": "BV1ob411y7L9",
             "duration": 2000, "page": 4, "cover": "http://i0.hdslb.com/cover/first.jpg?tracking=ignored"}
    second = {"type": 2, "attr": 0, "title": "Single MV", "bvid": "BV1W65a6KE7x", "duration": 134, "page": 1}
    rows = [[first, {**first, "attr": 9, "title": "Deleted"}],
            [second, first, {"type": 12, "attr": 0, "title": "Audio"}]]
    calls = []

    def open_page(request, *, timeout):
        url = urlsplit(request.full_url)
        assert (url.scheme, url.netloc, url.path) == ("https", "api.bilibili.com", "/x/v3/fav/resource/list")
        params = parse_qs(url.query)
        assert params["media_id"] == ["1234506"] and params["ps"] == ["20"]
        assert not request.get_header("Cookie")
        index = int(params["pn"][0]) - 1
        calls.append(index)
        document = {"code": 0, "data": {"info": {"id": 1234506, "title": "想唱的歌", "attr": 22, "media_count": 5},
                                           "medias": rows[index], "has_more": index == 0}}
        return io.BytesIO(json.dumps(document).encode())

    monkeypatch.setattr(playlist_import, "build_opener", lambda *_: SimpleNamespace(open=open_page))
    preview = playlist_import.read_shared_playlist("https://www.bilibili.com/list/ml1234506")
    assert calls == [0, 1]
    assert preview.provider == "bilibili"
    assert preview.name == "想唱的歌"
    assert [row["status"] for row in preview.entries] == ["first_part", "unavailable", "ready", "duplicate", "needs_video"]
    assert [song["video_id"] for song in preview.songs] == [first["bvid"], second["bvid"]]
    assert [song["duration_ms"] for song in preview.songs] == [None, 134000]
    assert all(song["subitem_id"] == "p1" for song in preview.songs)
    assert preview.songs[0]["source_url"] == "https://www.bilibili.com/video/BV1ob411y7L9/?p=1"
    assert preview.songs[0]["thumbnail_url"] == "https://i0.hdslb.com/cover/first.jpg"


@pytest.mark.parametrize("document", [
    {"code": -403, "data": None},
    {"code": 0, "data": {"info": {"id": 1234506, "title": "Private", "attr": 1}}},
    {"code": 0, "data": {"info": {"id": 9876543, "title": "Wrong folder", "attr": 0}}},
])
def test_bilibili_rejects_private_or_mismatched_folder_responses(monkeypatch, document):
    monkeypatch.setattr(playlist_import, "build_opener", lambda *_: SimpleNamespace(
        open=lambda *_, **__: io.BytesIO(json.dumps(document).encode())))
    with pytest.raises(ValueError, match=playlist_import.UNREADABLE_FOLDER):
        playlist_import.read_playlist("bilibili", "1234506")


def test_youtube_preview_preserves_order_and_omits_duplicates_and_unavailable_videos(monkeypatch):
    first = {"id": VIDEO_ID, "ie_key": "Youtube", "title": "First live performance", "duration": 123}
    last = {**first, "id": "abcdefghijm", "title": "Second recording"}
    entries = [
        first,
        {**first, "title": "Repeated title for the same ID"},
        {**first, "id": "abcdefghijl", "title": "Private video", "availability": "private"},
        {**first, "id": "abcdefghijn", "title": "Upcoming stream", "live_status": "is_upcoming"},
        {**first, "id": "abcdefghijo", "title": "Deleted video", "duration": None},
        last,
        {**last, "id": "abcdefghijp", "title": "Beyond limit"},
    ]
    monkeypatch.setattr(playlist_import, "IMPORT_LIMIT", 6)

    def metadata(url, *flags):
        assert url == f"https://www.youtube.com/playlist?list={PLAYLIST_ID}"
        assert flags == ("--flat-playlist", "--playlist-end", "7")
        return {"id": PLAYLIST_ID, "title": "   Songs   to sing ", "entries": entries}

    monkeypatch.setattr(playlist_import, "_yt_dlp_metadata", metadata)
    preview = playlist_import.read_playlist("youtube", PLAYLIST_ID)
    assert preview.name == "Songs to sing"
    assert preview.truncated
    assert [entry["status"] for entry in preview.entries] == [
        "ready", "duplicate", "unavailable", "unavailable", "unavailable", "ready",
    ]
    assert [song["video_id"] for song in preview.songs] == [first["id"], last["id"]]
    assert preview.songs[0]["source_url"] == f"https://www.youtube.com/watch?v={VIDEO_ID}"


def test_music_preview_preserves_mv_types_and_identifies_audio_only(monkeypatch):
    tracks = [
        {"videoId": VIDEO_ID, "title": "Studio version", "videoType": "MUSIC_VIDEO_TYPE_ATV"},
        {"videoId": "abcdefghijl", "title": "Official MV", "videoType": "MUSIC_VIDEO_TYPE_OMV"},
        {"videoId": "abcdefghijm", "title": "Live cover", "videoType": "MUSIC_VIDEO_TYPE_UGC"},
        {"videoId": "abcdefghijn", "title": "Podcast", "videoType": "MUSIC_VIDEO_TYPE_PODCAST_EPISODE",
         "duration_seconds": 68},
        {"videoId": "abcdefghijo", "title": "Removed", "videoType": "MUSIC_VIDEO_TYPE_OMV", "isAvailable": False},
        {"videoId": "abcdefghijp", "title": "Untyped MV", "videoType": None, "duration": "4:04",
         "duration_seconds": 244, "artists": [{"name": "Singer"}, {"name": " "}, {"name": "Band"}]},
        {"videoId": "abcdefghijq", "title": "Untimed", "videoType": "MUSIC_VIDEO_TYPE_OFFICIAL_SOURCE_MUSIC",
         "duration": "4:04"},
    ]
    monkeypatch.setattr(youtube_music, "read_playlist_tracks", lambda identifier, *, limit: {
        "id": identifier, "title": "Mixed playlist", "tracks": tracks, "trackCount": 8,
    })
    preview = playlist_import.read_playlist("youtube_music", PLAYLIST_ID)
    assert [row["status"] for row in preview.entries] == [
        "needs_video", "ready", "ready", "ready", "unavailable", "ready", "unavailable",
    ]
    assert [(song["video_id"], song["provider"]) for song in preview.songs] == [
        ("abcdefghijl", "youtube_music"), ("abcdefghijm", "youtube_music"),
        ("abcdefghijn", "youtube"), ("abcdefghijp", "youtube"),
    ]
    assert preview.songs[0]["source_url"] == "https://music.youtube.com/watch?v=abcdefghijl"
    untyped = preview.songs[3]
    assert untyped["source_url"] == "https://www.youtube.com/watch?v=abcdefghijp"
    assert untyped["duration_ms"] == 244000 and untyped["uploader"] == "Singer / Band"
    assert preview.songs[2]["uploader"] is None
    assert preview.missing_count == 1


def test_provider_errors_do_not_disclose_an_unlisted_identifier(monkeypatch):
    def denied(url, *options):
        raise RuntimeError(f"Cannot read {url}")

    monkeypatch.setattr(playlist_import, "_yt_dlp_metadata", denied)
    with pytest.raises(ValueError, match=playlist_import.UNREADABLE_PLAYLIST) as error:
        playlist_import.read_playlist("youtube", PLAYLIST_ID)
    assert PLAYLIST_ID not in str(error.value)


def test_youtube_network_check_keeps_its_guidance(monkeypatch):
    from karoki import url_sources

    process = SimpleNamespace(returncode=1, communicate=lambda *, timeout: (
        "", f"ERROR: [youtube:tab] {PLAYLIST_ID}: Sign in to confirm you’re not a bot."))
    monkeypatch.setattr(url_sources.subprocess, "Popen", lambda *args, **kwargs: process)
    with pytest.raises(url_sources.YouTubeBotCheck) as error:
        playlist_import.read_playlist("youtube", PLAYLIST_ID)
    assert str(error.value) == url_sources.YOUTUBE_BOT_CHECK_MESSAGE


@pytest.mark.parametrize("failure", [OSError("offline"), TimeoutError("slow")])
def test_unreachable_short_link_asks_for_a_retry(monkeypatch, failure):
    from karoki import url_sources

    def unreachable(request, *, timeout):
        raise failure

    monkeypatch.setattr(url_sources.urllib.request, "build_opener", lambda *_: SimpleNamespace(open=unreachable))
    with pytest.raises(ValueError) as error:
        playlist_import.parse_playlist_url("https://b23.tv/ShortShare")
    assert str(error.value) == playlist_import.UNREADABLE_SHORT_LINK


@pytest.mark.parametrize(("statuses", "expected"), [
    ((404,), playlist_import.INVALID_LINK),
    ((408,), playlist_import.UNREADABLE_SHORT_LINK),
    ((429,), playlist_import.UNREADABLE_SHORT_LINK),
    ((503,), playlist_import.UNREADABLE_SHORT_LINK),
    ((405, 503), playlist_import.UNREADABLE_SHORT_LINK),
])
def test_short_link_distinguishes_invalid_links_from_http_failures(monkeypatch, statuses, expected):
    from karoki import url_sources

    replies = iter(statuses)
    methods = []

    def answer(request, *, timeout):
        methods.append(request.get_method())
        raise HTTPError(request.full_url, next(replies), "fixture response", {}, None)

    monkeypatch.setattr(url_sources.urllib.request, "build_opener", lambda *_: SimpleNamespace(open=answer))
    with pytest.raises(ValueError) as error:
        playlist_import.parse_playlist_url("https://b23.tv/ShortShare")
    assert str(error.value) == expected
    assert methods == (["HEAD", "GET"] if len(statuses) == 2 else ["HEAD"])
