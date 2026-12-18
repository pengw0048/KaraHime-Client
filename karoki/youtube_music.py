"""Anonymous YouTube Music video search and discovery."""

import math
import re
import time
from urllib.parse import urlsplit

import requests
from ytmusicapi import YTMusic

VIDEO_TYPES = frozenset({"MUSIC_VIDEO_TYPE_OMV", "MUSIC_VIDEO_TYPE_UGC"})
CHART_TITLES = {
    "TW": "Top 100 Music Videos Taiwan",
    "HK": "Top 100 Music Videos Hong Kong",
    "JP": "Top 100 Music Videos Japan",
    "US": "Top 100 Music Videos United States",
    "FR": "Top 100 Music Videos France",
}


class _TimedSession(requests.Session):
    def __init__(self, timeout, *, budget=None):
        super().__init__()
        self.timeout = timeout
        self.deadline = time.monotonic() + budget if budget is not None else None

    def request(self, method, url, **kwargs):
        timeout = self.timeout
        if self.deadline is not None:
            timeout = min(timeout, self.deadline - time.monotonic())
            if timeout <= 0:
                raise requests.Timeout("Playlist lookup timed out")
        kwargs.setdefault("timeout", timeout)
        return super().request(method, url, **kwargs)


def read_playlist_tracks(identifier: str, *, limit: int) -> dict:
    with _TimedSession(5, budget=25) as session:
        return YTMusic(requests_session=session).get_playlist(identifier, limit=limit)


def normalize_results(rows, category, search_id, limit):
    if category != "videos":
        return []
    return _normalize_videos(rows, search_id, min(5, max(1, limit)))


def _normalize_videos(rows, search_id, limit, *, exclude=()):
    results, seen = [], set(exclude)
    for rank, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            continue
        video_type = row.get("videoType")
        if video_type not in VIDEO_TYPES:
            continue
        identifier = row.get("videoId")
        title = " ".join(str(row.get("title") or "").split())
        if (not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", identifier)
                or not title or identifier in seen or row.get("isAvailable") is False):
            continue
        artists = [{"name": artist["name"].strip(), "id": artist.get("id")}
                   for artist in row.get("artists") or [] if isinstance(artist, dict)
                   and isinstance(artist.get("name"), str) and artist["name"].strip()]
        duration = row.get("duration_seconds")
        if not isinstance(duration, (int, float)) or isinstance(duration, bool) or not math.isfinite(duration) or duration <= 0:
            parts = str(row.get("duration") or "").split(":")
            duration = 0
            if len(parts) in (2, 3) and all(part.isdigit() for part in parts) and all(int(part) < 60 for part in parts[1:]):
                for part in parts:
                    duration = duration * 60 + int(part)
        thumbnail = None
        for image in reversed(row.get("thumbnails") or []):
            if not isinstance(image, dict):
                continue
            parsed = urlsplit(str(image.get("url") or ""))
            if parsed.scheme == "https" and parsed.hostname and not parsed.username:
                thumbnail = f"https://{parsed.netloc}{parsed.path}"
                break
        album = row.get("album")
        album = {key: album.get(key) for key in ("name", "id")} if isinstance(album, dict) else None
        names = " / ".join(artist["name"] for artist in artists) or None
        catalog_artist = video_type == "MUSIC_VIDEO_TYPE_OMV"
        seen.add(identifier)
        results.append({"provider": "youtube_music", "video_id": identifier, "subitem_id": None,
            "source_url": f"https://music.youtube.com/watch?v={identifier}", "title": title,
            "artists": artists, "artist": names if catalog_artist else None,
            "uploader": None if catalog_artist else names, "album": album, "music_video_type": video_type, "media_kind": "video",
            "duration_ms": round(duration * 1000) if duration > 0 else None,
            "thumbnail_url": thumbnail, "rank_in_category": rank, "search_filter": "videos", "search_id": search_id})
        if len(results) >= limit:
            break
    return results


def _category(query, category, limit, timeout):
    # No auth file, OAuth, browser cookies, account, or persistent session.
    with _TimedSession(timeout) as session:
        return YTMusic(requests_session=session).search(query, filter=category, limit=limit)


def search(query, search_id, *, limit=5, timeout=20):
    count = min(5, max(1, limit))
    try:
        results = normalize_results(_category(query, "videos", count, timeout), "videos", search_id, count)
        category = {"status": "PASS" if results else "NO_RESULTS", "count": len(results)}
    except Exception as error:
        results = []
        category = {"status": "FAIL", "count": 0, "error": type(error).__name__}
    results.sort(key=lambda row: (row["music_video_type"] != "MUSIC_VIDEO_TYPE_OMV", row["rank_in_category"]))
    for rank, row in enumerate(results, 1):
        row["rank_in_provider"] = rank
    return {"provider": "youtube_music", "status": "PASS" if results else "FAIL", "results": results,
            "categories": {"videos": category}, "ranking_basis": "Official music videos first, then user-uploaded videos; audio-only and unknown video types excluded"}


def recommendations(video_id, *, limit=30, timeout=12):
    """Return related recordings in provider order without requesting playback."""
    source_url = None
    try:
        if not isinstance(video_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            raise ValueError("Invalid video ID")
        source_url = f"https://music.youtube.com/watch?v={video_id}"
        count = min(30, max(1, limit))
        with _TimedSession(timeout) as session:
            report = YTMusic(requests_session=session).get_watch_playlist(videoId=video_id, limit=count + 1)
        rows = report.get("tracks")
        if not isinstance(rows, list):
            raise ValueError("Missing watch playlist tracks")
        # The watch endpoint uses different names from search and playlist rows.
        mapped = [row | {"duration": row.get("length"), "thumbnails": row.get("thumbnail")}
                  for row in rows if isinstance(row, dict)]
        results = _normalize_videos(mapped, None, count, exclude=(video_id,))
        for rank, result in enumerate(results, 1):
            result["rank_in_provider"] = rank
        return {"status": "PASS" if results else "NO_RESULTS", "results": results, "source_url": source_url}
    except Exception as error:
        return {"status": "FAIL", "results": [], "source_url": source_url, "error": type(error).__name__}


def charts(country, *, limit=30, timeout=12):
    """Read the real regional video chart, preserving upstream rank gaps."""
    source_url = None
    title = CHART_TITLES.get(country) if isinstance(country, str) else None
    try:
        if title is None:
            raise ValueError("Unsupported chart country")
        count = min(30, max(1, limit))
        with _TimedSession(timeout) as session:
            client = YTMusic(requests_session=session)
            available = client.get_charts(country).get("videos")
            if not isinstance(available, list):
                raise ValueError("Missing video charts")
            playlist = next((row for row in available if isinstance(row, dict) and row.get("title") == title), None)
            playlist_id = playlist.get("playlistId") if playlist else None
            if not isinstance(playlist_id, str) or not re.fullmatch(r"PL[A-Za-z0-9_-]{1,150}", playlist_id):
                raise ValueError("Missing regional video chart")
            source_url = f"https://music.youtube.com/playlist?list={playlist_id}"
            report = client.get_playlist(playlist_id, limit=count)
        if report.get("title") != title or not isinstance(report.get("tracks"), list):
            raise ValueError("Unexpected regional video chart")
        results = _normalize_videos(report["tracks"], None, count)
        for rank, result in enumerate(results, 1):
            result["chart_rank"] = result["rank_in_category"]
            result["rank_in_provider"] = rank
        return {"status": "PASS" if results else "NO_RESULTS", "results": results,
                "title": title, "source_url": source_url}
    except Exception as error:
        return {"status": "FAIL", "results": [], "title": title,
                "source_url": source_url, "error": type(error).__name__}
