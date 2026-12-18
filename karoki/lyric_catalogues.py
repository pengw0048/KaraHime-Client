from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
import html
import json
import math
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request
from karoki.furigana_sources import selected_lyric_identity
_USER_AGENT = "Karoki/0.1 (local karaoke lyric verification)"
_TIMESTAMP = re.compile(r"\[(\d+):(\d{2})(?:[.:](\d{1,3}))?\]")
_ENHANCED_TIMESTAMP = re.compile(r"<\d+:\d{2}(?:[.:]\d{1,3})?>")
_PROVIDERS = ("netease", "qq")
_LABELS = {"netease": "NetEase", "qq": "QQ Music"}


class _APIError(ValueError):
    def __init__(self, code):
        self.code = code if isinstance(code, (int, float, str)) else None
        super().__init__("Catalogue API returned an unsuccessful code")


def _fetch_json(url: str, provider: str) -> dict:
    referer = "https://music.163.com/" if provider == "netease" else "https://y.qq.com/"
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT, "Referer": referer})
    with urllib.request.urlopen(request, timeout=10) as response:
        body = response.read(2_000_001)
    if len(body) > 2_000_000:
        raise ValueError("Catalogue response exceeds size limit")
    document = json.loads(body)
    if not isinstance(document, dict):
        raise ValueError("Expected catalogue response object")
    expected = 200 if provider == "netease" else 0
    if document.get("code") != expected:
        raise _APIError(document.get("code"))
    if provider == "qq" and document.get("retcode", 0) != 0:
        raise _APIError(document["retcode"])
    return document


def _search_url(provider: str, query: str) -> str:
    if provider == "netease":
        return "https://music.163.com/api/search/get?" + urllib.parse.urlencode(
            {"s": query, "type": 1, "limit": 20, "offset": 0})
    return "https://c.y.qq.com/soso/fcgi-bin/client_search_cp?" + urllib.parse.urlencode(
        {"w": query, "format": "json", "p": 1, "n": 20})


def _lyric_url(provider: str, identifier: str | int) -> str:
    if provider == "netease":
        return "https://music.163.com/api/song/lyric?" + urllib.parse.urlencode(
            {"id": identifier, "lv": -1, "kv": -1, "tv": -1})
    return "https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg?" + urllib.parse.urlencode(
        {"songmid": identifier, "format": "json", "nobase64": 1})


def _search_rows(provider: str, document: dict) -> list[dict]:
    if provider == "netease":
        result = document.get("result")
        # NetEase omits songs rather than returning [] for an empty search.
        if not isinstance(result, dict):
            raise ValueError("Expected NetEase search result")
        rows = result.get("songs", [])
    else:
        data = document.get("data")
        song = data.get("song") if isinstance(data, dict) else None
        if not isinstance(song, dict):
            raise ValueError("Expected QQ Music song result")
        rows = song.get("list", [])
    if not isinstance(rows, list):
        raise ValueError("Expected catalogue song list")
    candidates = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        identifier = row.get("id" if provider == "netease" else "songmid")
        track = row.get("name" if provider == "netease" else "songname")
        artists = row.get("artists" if provider == "netease" else "singer")
        if (type(identifier) not in (int, str) or not str(identifier).strip()
                or not isinstance(track, str) or not track.strip() or not isinstance(artists, list)):
            continue
        names = [value["name"].strip() for value in artists
                 if isinstance(value, dict) and isinstance(value.get("name"), str) and value["name"].strip()]
        original_duration = row.get("duration" if provider == "netease" else "interval")
        if type(original_duration) in (int, float) and math.isfinite(original_duration) and original_duration > 0:
            original_duration /= 1000 if provider == "netease" else 1
        else:
            original_duration = None
        candidates.append({"id": identifier, "track": track.strip(), "artist": " / ".join(names),
                           "original_duration": original_duration})
    return candidates


def _plain_lines(text: str, duration: float, track: str, artist: str, *, require_stamps: bool = False) -> list[dict]:
    from karoki.lyrics import MAX_LYRIC_LINE_CHARS, _strip_lyric_credits

    events, plain = [], []
    for raw in html.unescape(text).splitlines():
        if len(raw) > MAX_LYRIC_LINE_CHARS:
            continue
        stamps = _TIMESTAMP.findall(raw)
        body = _ENHANCED_TIMESTAMP.sub("", _TIMESTAMP.sub("", raw)).strip()
        if not body or re.fullmatch(r"\[[a-zA-Z][^\]]*:[^\]]*\]", body):
            continue
        if not any(char.isalnum() for char in body):
            continue
        if stamps:
            for minutes, seconds, fraction in stamps:
                stamp = int(minutes) * 60 + int(seconds) + float("0." + (fraction or "0"))
                events.append((stamp, body))
        elif not require_stamps:
            plain.append(body)
    # Multiple LRC timestamps encode repeated occurrences of the same words.
    # They determine text order only; every resulting line is deliberately untimed.
    texts = [body for _, body in sorted(events, key=lambda event: event[0])] if events else plain
    lines = [{"text": body, "start_ms": 0, "end_ms": round(duration * 1000),
              "timing_source": "untimed_library_text"} for body in texts]
    return _strip_lyric_credits(lines, track, artist)


def _failure(error: Exception) -> tuple[dict, str]:
    diagnostic = {"error": type(error).__name__}
    description = type(error).__name__
    if isinstance(error, urllib.error.HTTPError):
        diagnostic["http_status"] = error.code
        description = f"HTTP {error.code}"
    elif isinstance(error, _APIError):
        diagnostic["api_code"] = error.code
        description = f"API code {error.code}"
    return diagnostic, description


def _retrieve_primary_catalogues(title: str, metadata: dict, duration: float,
                                output_dir: Path) -> tuple[list[dict], list[str]]:
    """Search each public catalogue once, then fetch at most two exact-title texts."""
    from karoki.lyrics import (_lyric_artist_credit_matches, _metadata_lyric_artist,
                               _save_json, _track_aliases, normalize_text)

    track, inferred_artist = selected_lyric_identity(title, metadata)
    targets = _track_aliases(track)
    if not targets:
        return [], []
    explicit_artist = metadata.get("furigana_artist")
    if not isinstance(explicit_artist, str) or not explicit_artist.strip():
        explicit_artist = _metadata_lyric_artist(metadata)
    artist_names = [explicit_artist.strip()] if explicit_artist else []
    aliases = metadata.get("artist_aliases")
    if explicit_artist and isinstance(aliases, (list, tuple)):
        artist_names += [alias.strip() for alias in aliases if isinstance(alias, str) and alias.strip()]
    artist_names = list(dict.fromkeys(artist_names))
    query = f"{track} {explicit_artist}".strip() if explicit_artist else track
    candidates, warnings, assessments = [], [], []
    output_dir.mkdir(parents=True, exist_ok=True)

    def retrieve(provider):
        found, messages = [], []
        assessment = {"provider": provider, "query": query, "candidates": [], "status": "searching"}
        try:
            rows = _search_rows(provider, _fetch_json(_search_url(provider, query), provider))
        except Exception as error:
            diagnostic, description = _failure(error)
            assessment.update(status="search_failed", **diagnostic)
            messages.append(f"{_LABELS[provider]} lyric retrieval failed: {description} (search)")
            return found, messages, assessment
        assessment["status"] = "searched" if rows else "no_results"
        eligible, seen = [], set()
        for row in rows:
            attempt = row | {"status": "rejected_track"}
            assessment["candidates"].append(attempt)
            if normalize_text(row["track"]) not in targets:
                continue
            artist_match = bool(artist_names) and any(
                _lyric_artist_credit_matches(name, row["artist"]) for name in artist_names)
            if artist_names and not artist_match:
                attempt["status"] = "rejected_artist"
                continue
            if row["id"] in seen:
                attempt["status"] = "duplicate"
                continue
            seen.add(row["id"])
            attempt["status"] = "eligible"
            # A title-derived bilingual credit is a hint, never an artist alias.
            preference = bool(inferred_artist) and normalize_text(inferred_artist) == normalize_text(row["artist"])
            eligible.append((preference, row, attempt))
        eligible.sort(key=lambda item: item[0], reverse=True)
        for _, row, attempt in eligible[:2]:
            url = _lyric_url(provider, row["id"])
            try:
                document = _fetch_json(url, provider)
                if provider == "netease":
                    lrc = document.get("lrc")
                    text = lrc.get("lyric", "") if isinstance(lrc, dict) else ""
                else:
                    text = document.get("lyric", "")
                if not isinstance(text, str):
                    raise ValueError("Expected original catalogue lyric text")
                lines = _plain_lines(text, duration, row["track"], row["artist"])
                if not lines:
                    attempt["status"] = "no_lyric_lines"
                    continue
                source_url = (f"https://music.163.com/#/song?id={urllib.parse.quote(str(row['id']))}"
                              if provider == "netease" else
                              f"https://y.qq.com/n/ryqq/songDetail/{urllib.parse.quote(str(row['id']), safe='')}")
                candidate = {"kind": "catalogue_plain", "provider": provider, **row,
                             "duration": None, "source_url": source_url, "url": source_url,
                             "identity_matched": True,
                             "identity_match_basis": "track_and_artist" if artist_names else "track_only",
                             "identity_matches": {"track": True, "artist": bool(artist_names)},
                             "identity_score": 2 if artist_names else 1,
                             "timing_provenance": "Untimed catalogue text; full-recording bounds are search windows only",
                             **({"requires_acoustic_verification": True} if not artist_names else {}),
                             "lines": lines}
                found.append((candidate, text, attempt))
            except Exception as error:
                diagnostic, description = _failure(error)
                if provider == "qq" and diagnostic.get("api_code") == -1901:
                    attempt.update(status="no_lyric", **diagnostic)  # QQ Music has no lyric for this song
                    continue
                attempt.update(status="lyric_failed", **diagnostic)
                messages.append(f"{_LABELS[provider]} lyric retrieval failed: {description} (download)")
        return found, messages, assessment

    # Run independent catalogues concurrently. Publish in the original order so
    # response speed changes neither candidate priority nor packed file names.
    with ThreadPoolExecutor(max_workers=len(_PROVIDERS), thread_name_prefix="lyric-catalogue") as pool:
        for found, messages, assessment in pool.map(retrieve, _PROVIDERS):
            assessments.append(assessment)
            warnings.extend(messages)
            for candidate, text, attempt in found:
                path = output_dir / f"catalogue-{candidate['provider']}-{len(candidates)}.json"
                candidate.update(path=str(path), source_document_path=str(path))
                _save_json(path, {"source": {key: value for key, value in candidate.items() if key != "lines"},
                                  "source_lines": candidate["lines"], "original_lrc": text})
                candidates.append(candidate)
                attempt.update(status="accepted", source_document_path=str(path), line_count=len(candidate["lines"]))
    _save_json(output_dir / "catalogue-retrieval.json", {
        "track": track, "artist": explicit_artist, "artist_aliases": artist_names,
        "inferred_artist": inferred_artist, "providers": assessments})
    return candidates, warnings


def _supplementary_references(title, metadata, duration, output_dir):
    from karoki.lyric_jlyric import retrieve_jlyric_references
    from karoki.lyric_ovh import retrieve_ovh_references

    candidates, warnings = [], []
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="lyric-catalogue") as executor:
        jobs = [(name, executor.submit(retrieve, title, metadata, duration, output_dir))
                for name, retrieve in (("J-Lyric", retrieve_jlyric_references),
                                       ("lyrics.ovh", retrieve_ovh_references))]
        for name, job in jobs:
            try:
                extra, messages = job.result()
                candidates.extend(extra)
                warnings.extend(messages)
            except Exception as error:
                warnings.append(f"{name} lyric retrieval failed: {type(error).__name__}")
    return candidates, warnings


def retrieve_catalogue_references(title: str, metadata: dict, duration: float,
                                  output_dir: Path) -> tuple[list[dict], list[str]]:
    """Use additional independent text sources when both primary catalogues miss."""
    candidates, warnings = _retrieve_primary_catalogues(title, metadata, duration, output_dir)
    if not candidates:
        extra, messages = _supplementary_references(title, metadata, duration, output_dir)
        candidates.extend(extra)
        warnings.extend(messages)
    return candidates, warnings
