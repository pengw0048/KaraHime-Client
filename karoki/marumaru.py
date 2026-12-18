"""Bounded public Marumaru original-text/ruby lookup; never import foreign clocks."""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urljoin, urlsplit, parse_qs
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from karoki.furigana_sources import (
    _Document, _nodes, _text, _kana, _normalized_positions, selected_lyric_identity,
)

_HOSTS = {"marumaru-x.com", "www.marumaru-x.com"}
_BASE = "https://www.marumaru-x.com/"
_MAX_BYTES = 2_000_000
_TIMEOUT_SECONDS = 12
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_SONG_PATH = re.compile(r"/japanese-song/play-[A-Za-z0-9]{1,64}/?")
_SEARCH_PATH = re.compile(r"/japanese-song/search-singer(?:-popular)?/([^/]+)")
_USER_AGENT = "Karoki/0.1 (local karaoke lyric verification)"
_INLINE_READING = re.compile(r"([\u3400-\u9fff々]+)[(（]([ぁ-ゖァ-ヶ][ぁ-ゖァ-ヶー]*)[)）]")


def _normalized(value):
    return _normalized_positions(value)[0]


def _safe_url(value, *, song_only=False):
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or parsed.hostname not in _HOSTS or parsed.username or parsed.password
                or parsed.port not in (None, 443) or parsed.query or parsed.fragment):
            return False
        if _SONG_PATH.fullmatch(parsed.path):
            return True
        match = _SEARCH_PATH.fullmatch(parsed.path)
        singer = unquote(match[1]) if match else ""
        return (not song_only and bool(singer) and len(singer) <= 120
                and not any(char in singer for char in "/\\?#") and not any(ord(char) < 32 for char in singer))
    except (TypeError, ValueError):
        return False


class _Redirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        if not _safe_url(new_url):
            raise ValueError("Marumaru redirected outside approved pages")
        return super().redirect_request(request, fp, code, message, headers, new_url)


def _fetch(url):
    if not _safe_url(url):
        raise ValueError("Unapproved Marumaru URL")
    # No cookie jar, session credentials, browser or challenge fallback.
    with build_opener(_Redirect()).open(Request(url, headers={"User-Agent": _USER_AGENT}), timeout=_TIMEOUT_SECONDS) as response:
        if not _safe_url(response.url):
            raise ValueError("Marumaru redirected outside approved pages")
        body = response.read(_MAX_BYTES + 1)
        if len(body) > _MAX_BYTES:
            raise ValueError("Marumaru page exceeds size limit")
        return body.decode("utf-8"), response.url


def _inline_readings(text, annotations, source_url):
    """Move a kana reading in parentheses right after a kanji run onto that run as its ruby."""
    matches = [match for match in _INLINE_READING.finditer(text)
               if re.fullmatch(r"[ぁ-ゖゝゞー]+", _kana(match[2]))]
    if not matches:
        return text, annotations

    def shift(position):
        return position - sum(match.end() - match.end(1) for match in matches if match.end() <= position)

    kept = [annotation for annotation in annotations
            if not any(annotation["char_start"] < match.end() and match.start(1) < annotation["char_end"]
                       for match in matches)]
    added = [{"surface": match[1], "reading_hiragana": _kana(match[2]), "char_start": match.start(1),
              "char_end": match.end(1), "source": source_url} for match in matches]
    moved = sorted((annotation | {"char_start": shift(annotation["char_start"]),
                                  "char_end": shift(annotation["char_start"]) + annotation["char_end"] - annotation["char_start"]}
                    for annotation in kept + added), key=lambda annotation: annotation["char_start"])
    cuts = [0, *(position for match in matches for position in (match.end(1), match.end())), len(text)]
    return "".join(text[cuts[index]:cuts[index + 1]] for index in range(0, len(cuts), 2)), moved


def parse_marumaru_html(content: str, source_url: str) -> dict:
    """Select only p.lyrics-source[lang=ja], including original English choruses."""
    if not _safe_url(source_url, song_only=True):
        raise ValueError("Unapproved Marumaru song page")
    nodes = list(_nodes(_Document(content).root))
    headings = [node for node in nodes if node.tag == "h2" and node.attrs.get("lang", "").lower() == "ja"
                and (node.has_class("card-title") or node.has_class("song-name"))]
    artist_nodes = [node for node in nodes if node.tag == "h3" and node.attrs.get("lang", "").lower() == "ja"
                    and node.has_class("card-subtitle")]
    titles = {_text(node).strip() for node in headings if _text(node).strip()}
    artists = {_text(node).strip() for node in artist_nodes if _text(node).strip()}
    if len({_normalized(value) for value in titles}) != 1 or len({_normalized(value) for value in artists}) != 1:
        raise ValueError("Marumaru song identity unavailable or conflicting")
    title, artist = next(iter(titles)), next(iter(artists))
    for node in nodes:
        expected = title if node.attrs.get("id") == "song-title" else artist if node.attrs.get("id") == "song-singer" else None
        if expected and _normalized(_text(node).strip()) != _normalized(expected):
            raise ValueError("Marumaru song identity conflicts with lyric heading")
    video_ids = {node.attrs["data-video-id"] for node in nodes if node.attrs.get("id") == "player"
                 and _VIDEO_ID.fullmatch(node.attrs.get("data-video-id", ""))}
    if len(video_ids) > 1:
        raise ValueError("Marumaru embedded recording identity conflicts")
    source = {"provider": "marumaru", "url": source_url, "title": title, "artist": artist,
              "embedded_video_id": next(iter(video_ids), None)}
    lines = []
    for paragraph in nodes:
        if (paragraph.tag != "p" or not paragraph.has_class("lyrics-source")
                or paragraph.attrs.get("lang", "").lower() != "ja"):
            continue
        pieces, annotations = [], []
        def visit(node):
            if isinstance(node, str):
                pieces.append(node)
                return
            if node.tag in {"script", "style", "rt", "rp"}:
                return
            if node.tag == "ruby":
                bases = [child for child in _nodes(node) if child.tag == "rb"]
                readings = [child for child in _nodes(node) if child.tag == "rt"]
                surface = _text(bases[0]) if len(bases) == 1 else _text(node)
                # _text(rt) intentionally excludes readings. Visit its children.
                reading = _kana("".join(child if isinstance(child, str) else _text(child)
                                        for child in readings[0].children)) if len(readings) == 1 else ""
                start = sum(map(len, pieces))
                pieces.append(surface)
                if surface and all(char.isalnum() for char in surface) and re.fullmatch(r"[ぁ-ゖゝゞー]+", reading):
                    annotations.append({"surface": surface, "reading_hiragana": reading, "char_start": start,
                                        "char_end": start + len(surface), "source": source_url})
                return
            if node.tag == "br":
                pieces.append(" ")
                return
            for child in node.children:
                visit(child)
        for child in paragraph.children:
            visit(child)
        original, annotations = _inline_readings("".join(pieces), annotations, source_url)
        left = len(original) - len(original.lstrip())
        text = original.strip()
        if text:
            lines.append({"text": text, "annotations": [annotation | {
                "char_start": annotation["char_start"] - left, "char_end": annotation["char_end"] - left}
                for annotation in annotations]})
    if not lines or not any(re.search(r"[\u3040-\u30ff\u3400-\u9fff]", line["text"]) for line in lines):
        raise ValueError("Marumaru Japanese original lyrics unavailable")
    return {"source": source, "source_lines": lines,
            "annotations": [annotation | {"line_index": index}
                            for index, line in enumerate(lines) for annotation in line["annotations"]]}


def _selected_identity(title, metadata):
    metadata = dict(metadata)
    if not metadata.get("artist") and isinstance(metadata.get("artists"), list) and len(metadata["artists"]) == 1:
        metadata["artist"] = metadata["artists"][0]
    track, artist = selected_lyric_identity(title, metadata)
    aliases = {track}
    aliases.update(str(metadata[key]).strip() for key in ("track", "track_name") if isinstance(metadata.get(key), str))
    aliases.update(re.findall(r"[「『《]([^」』》]+)[」』》]", title))
    cleaned = re.sub(r"\([^)]*\)|（[^）]*）|\[[^]]*\]|【[^】]*】", "", title)
    cleaned = re.sub(r"(?i)\bofficial\b|\bmusic\s+video\b|\blyrics?\b|\bmv\b|\b4k\b|\bhd\b", "", cleaned).strip(" -")
    for part in re.split(r"\s+[-–—|]\s*|\s*[-–—|]\s+", cleaned):
        part = part.strip()
        if part and _normalized(part) != _normalized(artist) and not re.search(r"(?i)\blive\b|\bconcert\b|\bperformance\b", part):
            aliases.add(part)
    return {_normalized(alias) for alias in aliases if alias}, artist


def _selected_video_id(metadata):
    provider = str(metadata.get("provider", ""))
    value = metadata.get("video_id")
    if provider in ("", "youtube", "youtube_music") and isinstance(value, str) and _VIDEO_ID.fullmatch(value):
        return value
    try:
        url = urlsplit(metadata.get("source_url", ""))
        if url.scheme in ("https", "http") and not url.username and not url.password:
            if url.hostname in {"www.youtube.com", "youtube.com", "music.youtube.com", "m.youtube.com"} and url.path == "/watch":
                value = parse_qs(url.query).get("v", [None])[0]
            elif url.hostname == "youtu.be":
                value = url.path.strip("/")
            else:
                value = None
            return value if isinstance(value, str) and _VIDEO_ID.fullmatch(value) else None
    except (TypeError, ValueError):
        pass
    return None


def _search_links(content, base_url, aliases, video_id):
    nodes = list(_nodes(_Document(content).root))
    # Public pages declare a site-root base; their links omit a leading slash.
    site_root = urljoin(base_url, "/")
    ranked = []
    for card in (node for node in nodes if node.has_class("song-list-root")):
        children = list(_nodes(card))
        titles = {_normalized(_text(node).strip()) for node in children if node.tag == "h2" and node.has_class("card-title")}
        exact_video = any(re.search(r"/vi/" + re.escape(video_id) + r"/", node.attrs.get("src", ""))
                          for node in children if node.tag == "img") if video_id else False
        if not exact_video and not (titles & aliases):
            continue
        for node in children:
            url = urljoin(site_root, node.attrs.get("href", ""))
            if node.tag == "a" and _safe_url(url, song_only=True):
                ranked.append((not exact_video, url))
    urls = list(dict.fromkeys(url for _, url in sorted(ranked)))
    popular = next((urljoin(site_root, node.attrs.get("href", "")) for node in nodes if node.tag == "a"
                    and "/search-singer-popular/" in node.attrs.get("href", "")
                    and _safe_url(urljoin(site_root, node.attrs.get("href", "")))), None)
    return urls, popular


def _save(path, document):
    temporary = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def retrieve_marumaru_reference(title: str, metadata: dict, duration: float,
                                output_dir: str | Path) -> tuple[list[dict], list[str]]:
    """At most two artist index pages and three song pages; original text only."""
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration <= 0:
        raise ValueError("Reference duration must be finite and positive")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    aliases, artist = _selected_identity(title, metadata)
    artist_names, artist_evidence = {artist} if artist else set(), None
    if artist and re.fullmatch(r"[\x20-\x7e]+", artist) and any(re.search(r"[\u3040-\u30ff]{3,}", alias) for alias in aliases):
        from karoki.lyrics import _publisher_artist_aliases
        artist_names, artist_evidence = _publisher_artist_aliases(artist, output_dir)
    video_id = _selected_video_id(metadata)
    attempts, warnings, urls, candidates = [], [], [], []
    for key in ("marumaru_candidate_urls", "furigana_candidate_urls"):
        values = metadata.get(key, [])
        if not isinstance(values, (list, tuple)):
            continue
        for value in values:
            if isinstance(value, str) and _safe_url(value, song_only=True) and value not in urls:
                urls.append(value)
    blocked = False
    if not urls and artist and aliases:
        names = list(dict.fromkeys((artist_evidence.get("canonical_name") if artist_evidence else artist, artist)))
        searches = [_BASE + "japanese-song/search-singer/" + quote(name, safe="") for name in names]
        search = searches.pop(0)
        for _ in range(2):
            try:
                content, final_url = _fetch(search)
                found, popular = _search_links(content, final_url, aliases, video_id)
                attempts.append({"url": final_url, "stage": "artist_search", "status": "matched_links" if found else "no_matching_links"})
                urls.extend(url for url in found if url not in urls)
                if urls:
                    break
                if popular and popular != search:
                    search = popular
                elif searches:
                    search = searches.pop(0)
                else:
                    break
            except Exception as error:
                blocked = isinstance(error, HTTPError) and error.code in (403, 429)
                warnings.append("Marumaru lyric retrieval blocked" if blocked else f"Marumaru lyric retrieval failed: {type(error).__name__}")
                attempts.append({"url": search, "stage": "artist_search", "status": "blocked" if blocked else "unavailable"})
                break
    for url in ([] if blocked else urls[:3]):
        attempt = {"url": url, "stage": "song", "status": "unavailable"}
        try:
            content, final_url = _fetch(url)
            document = parse_marumaru_html(content, final_url)
            source = document["source"]
            title_match = _normalized(source["title"]) in aliases
            credits = {_normalized(name.strip()) for name in re.split(r"(?i)\s+(?:feat\.?|ft\.?|featuring)\s+", source["artist"])}
            artist_match = bool(artist and {_normalized(name) for name in artist_names} & credits)
            video_match = bool(video_id and source["embedded_video_id"] == video_id)
            if not title_match:
                attempt["status"] = "title_mismatch"
            elif not (artist_match or video_match):
                attempt["status"] = "artist_or_recording_mismatch"
            else:
                document_path = output_dir / "marumaru-source.json"
                _save(document_path, document)
                lines = [{"text": line["text"], "furigana": line["annotations"], "start_ms": 0,
                          "end_ms": round(duration * 1000), "timing_source": "untimed_publisher_text"}
                         for line in document["source_lines"]]
                candidates.append({"kind": "publisher_plain", "provider": "marumaru", "url": source["url"],
                                   "track": source["title"], "artist": source["artist"], "language": "ja", "duration": None,
                                   "source_document_path": str(document_path), "embedded_video_id": source["embedded_video_id"],
                                   "identity_matched": True,
                                   "identity_evidence": {"exact_title_alias": True, "exact_selected_artist": artist_match,
                                                         "same_selected_video": video_match},
                                   "timing_provenance": "Untimed publisher text; full-recording bounds are search windows only",
                                   "lines": lines})
                attempt["status"] = "matched_identity"
                attempts.append(attempt)
                break
        except Exception as error:
            blocked = isinstance(error, HTTPError) and error.code in (403, 429)
            attempt["status"] = "blocked" if blocked else "unavailable"
            warnings.append("Marumaru lyric retrieval blocked" if blocked else f"Marumaru lyric retrieval failed: {type(error).__name__}")
        attempts.append(attempt)
        if blocked:
            break
    _save(output_dir / "marumaru-retrieval.json", {"selected_title_aliases": sorted(aliases), "selected_artist": artist,
                                                "selected_video_id": video_id, "attempts": attempts})
    return candidates, warnings
