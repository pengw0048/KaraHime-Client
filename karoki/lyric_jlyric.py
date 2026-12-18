"""Retrieve bounded, independently credited Japanese lyric text from J-Lyric."""

from __future__ import annotations

import math
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request

from karoki.furigana_sources import (
    _Document, _nodes, _text, lyric_title_candidates, selected_lyric_identity,
)
from karoki.marumaru import _inline_readings

_ORIGIN = "https://j-lyric.net"
_MAX_BYTES = 2_000_000
_SONG_PATH = re.compile(r"/artist/a[0-9a-f]{1,12}/l[0-9a-f]{1,12}\.html")
_JAPANESE_OR_HAN = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _song_url(value: str) -> str | None:
    url = urllib.parse.urljoin(_ORIGIN + "/", value)
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc != "j-lyric.net"
            or parsed.query or parsed.fragment or not _SONG_PATH.fullmatch(parsed.path)):
        return None
    return url


def _fetch(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc != "j-lyric.net"
            or (parsed.path != "/search.php" and _song_url(url) != url)):
        raise ValueError("Unsupported J-Lyric URL")
    request = urllib.request.Request(url, headers={
        "User-Agent": "Karoki/0.1 (local karaoke lyric verification)",
        "Referer": _ORIGIN + "/",
    })
    with urllib.request.build_opener(_NoRedirect()).open(request, timeout=8) as response:
        body = response.read(_MAX_BYTES + 1)
    if len(body) > _MAX_BYTES:
        raise ValueError("J-Lyric response exceeds size limit")
    return body.decode("utf-8-sig")


def _search_links(content: str) -> list[tuple[str, str]]:
    """Return each song link once with its anchor text, which J-Lyric sets to the full song title."""
    nodes = list(_nodes(_Document(content).root))
    if not any(node.tag == "h1" and "検索結果" in _text(node) for node in nodes):
        raise ValueError("J-Lyric search structure unavailable")
    links = {}
    for node in nodes:
        if node.tag == "a" and (url := _song_url(node.attrs.get("href", ""))):
            links.setdefault(url, _text(node).strip())
    return list(links.items())


def _parse_page(content: str) -> tuple[str, str, str]:
    nodes = list(_nodes(_Document(content).root))
    bodies = [node for node in nodes if node.tag == "p" and node.attrs.get("id") == "Lyric"]
    headings = [match[1] for node in nodes if node.tag == "h2"
                and (match := re.fullmatch(r"「(.+)」歌詞", _text(node).strip()))]
    if len(bodies) != 1 or len(headings) != 1:
        raise ValueError("J-Lyric song structure unavailable")
    containers = [node for node in nodes if node.tag == "div" and node.has_class("lbdy")
                  and bodies[0] in _nodes(node)]
    if len(containers) != 1:
        raise ValueError("J-Lyric lyric container unavailable")
    artists = [_text(node).strip()[2:].strip() for node in _nodes(containers[0])
               if node.tag == "p" and _text(node).strip().startswith("歌：")]
    if len(artists) != 1 or not artists[0]:
        raise ValueError("J-Lyric song artist unavailable")
    fragments = []

    def visit(node):
        if isinstance(node, str):
            fragments.append(node)
        elif node.tag == "br":
            fragments.append("\n")
        elif node.tag not in {"script", "style", "rt", "rp"}:
            for child in node.children:
                visit(child)

    visit(bodies[0])
    return headings[0].strip(), artists[0], "".join(fragments)


def _failure(error: Exception) -> tuple[dict, str]:
    diagnostic = {"error": type(error).__name__}
    description = type(error).__name__
    if isinstance(error, urllib.error.HTTPError):
        diagnostic["http_status"] = error.code
        description = f"HTTP {error.code}"
    return diagnostic, description


def retrieve_jlyric_references(title: str, metadata: dict, duration: float,
                               output_dir: Path) -> tuple[list[dict], list[str]]:
    """Search once and inspect at most two same-host pages for untimed text."""
    from karoki.lyric_catalogues import _plain_lines
    from karoki.lyrics import (
        _lyric_artist_credit_matches, _metadata_lyric_artist, _save_json,
        _track_aliases, normalize_text,
    )

    if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
        raise ValueError("Duration must be positive and finite")
    # An uploader, including a Topic channel, is not a supplied performer credit.
    identity_metadata = {key: value for key, value in metadata.items() if key != "uploader"}
    track, inferred_artist = selected_lyric_identity(title, identity_metadata)
    explicit_artist = metadata.get("furigana_artist")
    if not isinstance(explicit_artist, str) or not explicit_artist.strip():
        explicit_artist = _metadata_lyric_artist(identity_metadata) or ""
    explicit_artist = explicit_artist.strip()
    language = str(metadata.get("language") or "").lower().split("-")[0]
    if not track or (language != "ja" and not _JAPANESE_OR_HAN.search(title + explicit_artist)):
        return [], []
    targets = set().union(*(_track_aliases(value) for value in
                            [track, *lyric_title_candidates(title, identity_metadata)]))
    artist_names = [explicit_artist] if explicit_artist else []
    aliases = metadata.get("artist_aliases")
    if explicit_artist and isinstance(aliases, (list, tuple)):
        artist_names += [alias.strip() for alias in aliases if isinstance(alias, str) and alias.strip()]
    artist_names = list(dict.fromkeys(artist_names))
    # A catalogue's romanized artist may differ from the page's Japanese credit.
    # Given aliases remain strict local filters, without prefiltering them away.
    query_artist = explicit_artist if len(artist_names) <= 1 else ""
    query = {"kt": track, "ct": 2, "ka": query_artist, "ca": 2, "kl": "", "cl": 2}
    output_dir.mkdir(parents=True, exist_ok=True)
    report = {"provider": "jlyric", "track": track, "artist": explicit_artist,
              "artist_aliases": artist_names, "status": "searching", "candidates": []}
    candidates, warnings = [], []
    try:
        links = _search_links(_fetch(_ORIGIN + "/search.php?" + urllib.parse.urlencode(query)))
        report["status"] = "searched" if links else "no_results"
    except (OSError, ValueError, UnicodeError) as error:
        diagnostic, description = _failure(error)
        report.update(status="search_failed", **diagnostic)
        warnings.append(f"J-Lyric lyric retrieval failed: {description} (search)")
        links = []
    # The title search matches partially (白日 also finds 白日のもと and 告白日記), so only
    # links whose title is a target spend the two-page budget.
    links = [url for url, link_title in links if normalize_text(link_title) in targets]
    for url in links[:2]:
        attempt = {"url": url}
        report["candidates"].append(attempt)
        try:
            source_track, source_artist, text = _parse_page(_fetch(url))
            attempt.update(track=source_track, artist=source_artist)
            if normalize_text(source_track) not in targets:
                attempt["status"] = "rejected_track"
                continue
            if artist_names and not any(_lyric_artist_credit_matches(name, source_artist)
                                        for name in artist_names):
                attempt["status"] = "rejected_artist"
                continue
            lines = _plain_lines(text, duration, source_track, source_artist)
            # J-Lyric writes readings inline (案山子(かかし)); they are ruby, not sung words.
            for index, line in enumerate(lines):
                bare, readings = _inline_readings(line["text"], [], url)
                if readings:
                    lines[index] = line | {"text": bare, "furigana": readings}
            if not lines:
                attempt["status"] = "no_lyric_lines"
                continue
            path = output_dir / f"catalogue-jlyric-{len(candidates)}.json"
            candidate = {
                "kind": "catalogue_plain", "provider": "jlyric", "id": urllib.parse.urlsplit(url).path,
                "track": source_track, "artist": source_artist, "duration": None,
                "original_duration": None, "source_url": url, "url": url,
                "path": str(path), "source_document_path": str(path), "identity_matched": True,
                "identity_match_basis": "track_and_artist" if artist_names else "track_only",
                "identity_matches": {"track": True, "artist": bool(artist_names)},
                "identity_score": 2 if artist_names else 1, "requires_acoustic_verification": True,
                "timing_provenance": "Untimed catalogue text; full-recording bounds are search windows only",
                "lines": lines,
            }
            _save_json(path, {"source": {key: value for key, value in candidate.items() if key != "lines"},
                              "source_lines": lines})
            candidates.append(candidate)
            attempt.update(status="accepted", source_document_path=str(path), line_count=len(lines))
        except (OSError, ValueError, UnicodeError) as error:
            diagnostic, description = _failure(error)
            attempt.update(status="lyric_failed", **diagnostic)
            warnings.append(f"J-Lyric lyric retrieval failed: {description} (download)")
    candidates.sort(key=lambda candidate: normalize_text(candidate["artist"]) != normalize_text(inferred_artist))
    _save_json(output_dir / "jlyric-retrieval.json", report)
    return candidates, warnings
