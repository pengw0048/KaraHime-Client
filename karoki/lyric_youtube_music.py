"""Retrieve YouTube Music lyrics for the selected video without borrowing its clock."""

from dataclasses import asdict, is_dataclass
import html
import math
from pathlib import Path
import re

from ytmusicapi import YTMusic

from karoki.youtube_music import _TimedSession
from scripts.probe_sources import canonical_identity


def _recording(row):
    artists = [artist["name"].strip() for artist in row.get("artists") or []
               if isinstance(artist, dict) and isinstance(artist.get("name"), str)
               and artist["name"].strip()]
    length = row.get("length")
    duration = None
    if isinstance(length, str) and re.fullmatch(r"\d+(?::[0-5]\d){1,2}", length):
        duration = 0
        for part in length.split(":"):
            duration = duration * 60 + int(part)
        duration = duration or None
    return {"video_id": row["videoId"],
            "title": row.get("title") if isinstance(row.get("title"), str) else None,
            "artist": " / ".join(artists), "duration": duration}


def _lyric_rows(document):
    """Keep only lyric response fields, never account or watch-list metadata."""
    raw = document.get("lyrics")
    if isinstance(raw, str):
        return [{"text": body} for body in raw.splitlines()]
    if not isinstance(raw, list):
        raise ValueError("Expected YouTube Music lyric text or lines")
    rows = []
    for line in raw:
        if is_dataclass(line) and not isinstance(line, type):
            line = asdict(line)
        if not isinstance(line, dict):
            continue
        row = {"text": line.get("text") if isinstance(line.get("text"), str) else None}
        for key in ("start_time", "end_time", "id"):
            value = line.get(key)
            row[key] = value if type(value) in (int, float, str, bool, type(None)) else None
            if isinstance(row[key], float) and not math.isfinite(row[key]):
                row[key] = None
        rows.append(row)
    return rows


def _lines(rows, timed, duration, recording_duration):
    from karoki.lyrics import MAX_LYRIC_LINE_CHARS

    duration_ms = round(duration * 1000)
    recording_ms = round(recording_duration * 1000) if recording_duration else None
    lines, previous, invalid_clock = [], -1, False
    for row in rows:
        text = row.get("text")
        if not isinstance(text, str) or len(text) > MAX_LYRIC_LINE_CHARS:
            continue
        body = html.unescape(text).strip()
        if not any(char.isalnum() for char in body):
            continue
        start, end = row.get("start_time"), row.get("end_time")
        if timed and (type(start) is not int or type(end) is not int
                      or not 0 <= start < end or start < previous
                      or recording_ms is not None and end > recording_ms):
            invalid_clock = True
        if type(start) is int:
            previous = start
        lines.append({"text": body, "start_ms": start, "end_ms": end,
                      "timing_source": "youtube_music_lrc"})
    if not timed or invalid_clock:
        lines = [line | {"start_ms": 0, "end_ms": duration_ms,
                         "timing_source": "untimed_library_text"} for line in lines]
    return lines, bool(timed and not invalid_clock), invalid_clock


def retrieve_youtube_music(title: str, metadata: dict, duration: float,
                           output_dir: Path) -> tuple[list[dict], list[str]]:
    """Read only the selected video's lyric tab using an anonymous short-lived session."""
    from karoki.furigana_sources import selected_lyric_identity
    from karoki.lyrics import _save_json, _strip_lyric_credits

    provider, video_id = metadata.get("provider"), metadata.get("video_id")
    if provider not in ("youtube", "youtube_music"):
        return [], []
    if not isinstance(video_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        return [], []
    if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
        return [], ["YouTube Music lyric retrieval skipped: invalid recording duration"]
    try:
        if metadata.get("source_url"):
            identity = canonical_identity(provider, metadata["source_url"])
            if identity["video_id"] != video_id:
                raise ValueError("Selected video ID and URL disagree")
    except (TypeError, ValueError):
        return [], ["YouTube Music lyric retrieval skipped: selected recording identity mismatch"]

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    report = {"provider": "youtube_music", "video_id": video_id, "status": "retrieving"}
    candidates, warnings = [], []
    try:
        with _TimedSession(10) as session:
            client = YTMusic(requests_session=session)
            watch = client.get_watch_playlist(videoId=video_id, limit=1)
            if not isinstance(watch, dict) or not isinstance(watch.get("tracks"), list):
                raise ValueError("Expected YouTube Music watch tracks")
            selected = next((row for row in watch["tracks"]
                             if isinstance(row, dict) and row.get("videoId") == video_id), None)
            if selected is not None:
                # The official name and video type are song identity hints even without lyrics.
                report["recording"] = _recording(selected) | {"video_type": selected.get("videoType")}
            if selected is None:
                report["status"] = "recording_not_returned"
            elif not watch.get("lyrics"):
                report["status"] = "no_lyrics"
            else:
                browse_id = watch["lyrics"]
                if not isinstance(browse_id, str) or not re.fullmatch(r"MPLYt[A-Za-z0-9_-]+", browse_id):
                    raise ValueError("Expected YouTube Music lyric browse ID")
                report.update(browse_id=browse_id)
                document = client.get_lyrics(browse_id, timestamps=True)
                if document is None:
                    document = client.get_lyrics(browse_id, timestamps=False)
                if document is None:
                    report["status"] = "no_lyrics"
                elif not isinstance(document, dict):
                    raise ValueError("Expected YouTube Music lyric response")
                else:
                    rows = _lyric_rows(document)
                    attribution = document.get("source")
                    attribution = attribution if isinstance(attribution, str) else None
                    upstream_timed = document.get("hasTimestamps") is True
                    lines, timed, invalid_clock = _lines(rows, upstream_timed, duration,
                                                        report["recording"]["duration"])
                    track, artist = selected_lyric_identity(title, metadata)
                    lines = _strip_lyric_credits(lines, track, artist)
                    report.update(status="accepted" if lines else "no_lyric_lines",
                                  has_timestamps=timed, upstream_has_timestamps=upstream_timed,
                                  clock_rejected=invalid_clock, attribution=attribution, line_count=len(lines))
                    if lines:
                        path = output_dir / "youtube-music-lyrics.json"
                        source_url = f"https://music.youtube.com/watch?v={video_id}"
                        candidate = {"kind": "youtube_music_lrc" if timed else "youtube_music_plain",
                                     "provider": "youtube_music", "id": video_id, "browse_id": browse_id,
                                     "source_url": source_url, "attribution": attribution,
                                     "track": track, "artist": artist,
                                     "duration": report["recording"]["duration"] if timed else None,
                                     "recording": report["recording"], "identity_matched": True,
                                     "identity_match_basis": "selected_video_id",
                                     "requires_acoustic_verification": True,
                                     "path": str(path), "lines": lines}
                        _save_json(path, {"source": {key: value for key, value in candidate.items() if key != "lines"},
                                          "source_lines": lines,
                                          "upstream": {"lyrics": rows, "source": attribution,
                                                       "hasTimestamps": upstream_timed}})
                        candidates.append(candidate)
    except Exception as error:
        report.update(status="retrieval_failed", error_type=type(error).__name__)
        warnings.append(f"YouTube Music lyric retrieval failed: {type(error).__name__}")
    _save_json(output_dir / "youtube-music-retrieval.json", report)
    return candidates, warnings
