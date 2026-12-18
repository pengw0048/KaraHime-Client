"""Read anonymous playlist metadata for a one-time local import."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import re
import time
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, build_opener

from karoki.url_sources import (
    BILIBILI_HOSTS, SHORT_HOSTS, YOUTUBE_HOSTS, ShortLinkUnavailable, YouTubeBotCheck,
    _NoRedirect, _expand_short, _one_shared_url, _parts, _yt_dlp_metadata,
)


IMPORT_LIMIT = 500
INVALID_LINK = "请粘贴 YouTube 歌单或哔哩哔哩收藏夹的分享链接。"
UNREADABLE_PLAYLIST = "无法读取歌单。请检查链接及可见性，或稍后重试。"
UNREADABLE_FOLDER = "无法读取 B 站收藏夹。请检查链接及公开设置，或稍后重试。"
UNREADABLE_SHORT_LINK = "B 站短链接暂时无法读取。请稍后重试，或粘贴收藏夹的网页地址。"
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
BLOCKED_AVAILABILITY = {"private", "premium_only", "subscriber_only", "needs_auth"}
BILIBILI_FOLDER_HOSTS = BILIBILI_HOSTS | {"space.bilibili.com"}
BILIBILI_FOLDER_ID = r"[1-9][0-9]{0,18}"


@dataclass(frozen=True)
class PlaylistImport:
    provider: str
    name: str
    entries: list[dict]
    songs: list[dict]
    truncated: bool
    missing_count: int


def parse_playlist_url(text: str) -> tuple[str, str]:
    """Accept a specific shared playlist or folder, discarding tracking parameters."""
    try:
        link = _one_shared_url(text)
        if not link:
            raise ValueError
        url = _parts(link, extra_hosts=BILIBILI_FOLDER_HOSTS)
        if url.hostname in SHORT_HOSTS:
            link = _expand_short(link, destination_hosts=BILIBILI_FOLDER_HOSTS)
            url = _parts(link, extra_hosts=BILIBILI_FOLDER_HOSTS)
        if url.hostname in BILIBILI_FOLDER_HOSTS:
            return "bilibili", _bilibili_folder_id(url)
        if url.hostname not in YOUTUBE_HOSTS:
            raise ValueError
        path = url.path.rstrip("/")
        params = parse_qs(url.query, keep_blank_values=True)
        if url.hostname == "youtu.be":
            if not re.fullmatch(r"/[A-Za-z0-9_-]{11}", path):
                raise ValueError
        elif path != "/playlist" and not (
                path == "/watch" and len(params.get("v", [])) == 1 and VIDEO_ID.fullmatch(params["v"][0])):
            raise ValueError
        lists = params.get("list", [])
        if len(lists) != 1 or not re.fullmatch(r"PL[A-Za-z0-9_-]{1,150}", lists[0]):
            raise ValueError
    except ShortLinkUnavailable:
        raise ValueError(UNREADABLE_SHORT_LINK) from None
    except ValueError:
        raise ValueError(INVALID_LINK) from None
    return ("youtube_music" if url.hostname == "music.youtube.com" else "youtube"), lists[0]


def _bilibili_folder_id(url) -> str:
    if url.hostname == "space.bilibili.com":
        params = parse_qs(url.query, keep_blank_values=True)
        folders = params.get("fid", [])
        if (re.fullmatch(r"/[1-9][0-9]{0,18}/favlist/?", url.path) and len(folders) == 1
                and re.fullmatch(BILIBILI_FOLDER_ID, folders[0]) and params.get("ctype", ["11"]) == ["11"]
                and params.get("ftype", ["create"]) in (["create"], ["collect"])):
            return folders[0]
    else:
        match = re.fullmatch(rf"/(?:medialist/detail|list)/ml({BILIBILI_FOLDER_ID})/?", url.path)
        if match:
            return match[1]
    raise ValueError


def _read_bilibili_folder(identifier: str, *, limit: int) -> dict:
    opener = build_opener(_NoRedirect())
    page_size = 20
    expires = time.monotonic() + 25
    rows = []
    info = {}
    for page in range(1, math.ceil(limit / page_size) + 1):
        remaining = expires - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Bilibili folder lookup timed out")
        query = urlencode({"media_id": identifier, "pn": page, "ps": page_size})
        request = Request(f"https://api.bilibili.com/x/v3/fav/resource/list?{query}",
                          headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"})
        with opener.open(request, timeout=min(5, remaining)) as response:
            payload = response.read(1024 ** 2 + 1)
        if len(payload) > 1024 ** 2:
            raise ValueError
        document = json.loads(payload)
        if document["code"] != 0:
            raise ValueError
        data = document["data"]
        meta = data["info"]
        if str(meta["id"]) != identifier or meta.get("attr", 0) & 1:
            raise ValueError
        if page == 1:
            info = meta
        entries = data["medias"]
        if entries is not None and not isinstance(entries, list):
            raise ValueError
        rows.extend(entries or [])
        if not data["has_more"] or len(rows) >= limit:
            break
    return {"id": identifier, "title": info.get("title"), "entries": rows[:limit],
            "playlist_count": info.get("media_count")}


def _label(value, limit: int = 300) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _youtube_video(row: dict, title: str) -> dict | None:
    identifier = row.get("id")
    duration = row.get("duration")
    if (row.get("ie_key") != "Youtube" or not isinstance(identifier, str) or not VIDEO_ID.fullmatch(identifier)
            or not title or row.get("availability") in BLOCKED_AVAILABILITY
            or row.get("live_status") in ("is_live", "is_upcoming", "post_live")
            or isinstance(duration, bool) or not isinstance(duration, (int, float))
            or not math.isfinite(duration) or duration <= 0):
        return None
    return {"provider": "youtube", "video_id": identifier, "subitem_id": None,
            "source_url": f"https://www.youtube.com/watch?v={identifier}", "title": title,
            "media_kind": "video", "duration_ms": round(duration * 1000),
            "uploader": _label(row.get("uploader") or row.get("channel")) or None,
            "thumbnail_url": f"https://i.ytimg.com/vi/{identifier}/hqdefault.jpg"}


def _music_track(row: dict, title: str) -> tuple[dict | None, str]:
    from karoki.youtube_music import VIDEO_TYPES, _normalize_videos

    identifier = row.get("videoId")
    if not title or row.get("isAvailable") is False or not isinstance(identifier, str) or not VIDEO_ID.fullmatch(identifier):
        return None, "unavailable"
    if row.get("videoType") == "MUSIC_VIDEO_TYPE_ATV":
        return None, "needs_video"
    if row.get("videoType") not in VIDEO_TYPES:
        # Other Music entries import as their plain YouTube video.
        names = " / ".join(artist["name"].strip() for artist in row.get("artists") or [] if isinstance(artist, dict)
                           and isinstance(artist.get("name"), str) and artist["name"].strip())
        video = _youtube_video({"ie_key": "Youtube", "id": identifier, "duration": row.get("duration_seconds"),
                                "uploader": names or None}, title)
        return video, "ready" if video else "unavailable"
    videos = _normalize_videos([row], None, 1)
    return (videos[0], "ready") if videos else (None, "unavailable")


def _bilibili_track(row: dict, title: str) -> tuple[dict | None, str]:
    if not title or row.get("attr") != 0:
        return None, "unavailable"
    if row.get("type") == 12:
        return None, "needs_video"
    identifier, duration = row.get("bvid"), row.get("duration")
    if (row.get("type") != 2 or not isinstance(identifier, str) or not re.fullmatch(r"BV[0-9A-Za-z]{10}", identifier)
            or type(duration) is not int or duration <= 0):
        return None, "unavailable"
    first_part_only = type(row.get("page")) is int and row["page"] > 1
    uploader = row.get("upper")
    thumbnail = None
    try:
        cover = urlsplit(_label(row.get("cover"), 2048))
        if cover.hostname and cover.hostname.endswith(".hdslb.com") and cover.scheme in ("http", "https", ""):
            thumbnail = f"https://{cover.hostname}{cover.path}"
    except ValueError:
        pass
    return {"provider": "bilibili", "video_id": identifier, "subitem_id": "p1",
            "source_url": f"https://www.bilibili.com/video/{identifier}/?p=1", "title": title,
            "media_kind": "video", "duration_ms": None if first_part_only else duration * 1000,
            "uploader": _label(uploader.get("name")) if isinstance(uploader, dict) else None,
            "thumbnail_url": thumbnail}, "first_part" if first_part_only else "ready"


def read_shared_playlist(url: str) -> PlaylistImport:
    return read_playlist(*parse_playlist_url(url))


def read_playlist(provider: str, identifier: str) -> PlaylistImport:
    """Use the source in the share link to preserve each entry's media type."""
    try:
        if provider == "youtube_music":
            from karoki.youtube_music import read_playlist_tracks

            document = read_playlist_tracks(identifier, limit=IMPORT_LIMIT + 1)
            rows = document["tracks"]
            total = document.get("trackCount")
        else:
            if provider == "bilibili":
                document = _read_bilibili_folder(identifier, limit=IMPORT_LIMIT + 1)
            else:
                document = _yt_dlp_metadata(f"https://www.youtube.com/playlist?list={identifier}",
                                            "--flat-playlist", "--playlist-end", str(IMPORT_LIMIT + 1))
            rows = document["entries"]
            total = document.get("playlist_count")
        name = _label(document.get("title"), 80).rstrip()
        if document.get("id") not in (None, identifier) or not name or not isinstance(rows, list):
            raise ValueError
    except YouTubeBotCheck:
        raise
    except Exception:
        # Provider errors can contain unlisted URLs. Keep those details out of the response and host log.
        raise ValueError(UNREADABLE_FOLDER if provider == "bilibili" else UNREADABLE_PLAYLIST) from None

    entries, songs, seen = [], [], set()
    for row in rows[:IMPORT_LIMIT]:
        row = row if isinstance(row, dict) else {}
        title = _label(row.get("title"))
        if provider == "youtube_music":
            selected, status = _music_track(row, title)
        elif provider == "bilibili":
            selected, status = _bilibili_track(row, title)
        else:
            selected = _youtube_video(row, title)
            status = "ready" if selected else "unavailable"
        if selected:
            video_id = selected["video_id"]
            if video_id in seen:
                status = "duplicate"
            else:
                seen.add(video_id)
                songs.append({**selected, "title": title})
        entries.append({"title": title, "status": status})
    upstream_count = max(len(rows), total) if type(total) is int else len(rows)
    missing_count = max(0, min(IMPORT_LIMIT, upstream_count) - len(entries))
    return PlaylistImport(provider, name, entries, songs, upstream_count > IMPORT_LIMIT, missing_count)
