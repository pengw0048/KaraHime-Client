"""Retrieve independent lyric text from the public lyrics.ovh API."""

from __future__ import annotations

import json
import math
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request


def retrieve_ovh_references(title: str, metadata: dict, duration: float,
                            output_dir: Path) -> tuple[list[dict], list[str]]:
    """Try one exact title/artist pair; a response never proves recording identity."""
    from karoki.furigana_sources import selected_lyric_identity
    from karoki.lyric_catalogues import _plain_lines
    from karoki.lyrics import _metadata_lyric_artist, _save_json

    if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
        return [], []
    track, inferred_artist = selected_lyric_identity(title, metadata)
    artist = _metadata_lyric_artist(metadata) or inferred_artist
    if not track or not artist or len(track) > 256 or len(artist) > 256:
        return [], []
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    url = "https://api.lyrics.ovh/v1/" + urllib.parse.quote(artist, safe="") + "/" + urllib.parse.quote(track, safe="")
    diagnostic = {"provider": "lyrics_ovh", "track": track, "artist": artist,
                  "url": url, "status": "searching"}
    candidates, warnings = [], []
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "Karoki/0.1 (lyric text verification)"})
        with urllib.request.urlopen(request, timeout=8) as response:
            body = response.read(2_000_001)
        if len(body) > 2_000_000:
            raise ValueError("Lyric response exceeds size limit")
        document = json.loads(body)
        if not isinstance(document, dict) or not isinstance(document.get("lyrics"), str):
            raise ValueError("Expected lyric text response")
        lines = _plain_lines(document["lyrics"], duration, track, artist)
        if not lines:
            diagnostic["status"] = "no_lyric_lines"
        else:
            path = Path(output_dir) / "catalogue-lyrics-ovh.json"
            candidate = {"kind": "catalogue_plain", "provider": "lyrics_ovh", "track": track,
                         "artist": artist, "duration": None, "source_url": url, "url": url,
                         "path": str(path), "source_document_path": str(path),
                         "identity_matched": True, "identity_match_basis": "track_only",
                         "identity_matches": {"track": True, "artist": False}, "identity_score": 1,
                         "requires_acoustic_verification": True,
                         "timing_provenance": "Untimed API text; requested names are search hypotheses only",
                         "lines": lines}
            _save_json(path, {"source": {key: value for key, value in candidate.items() if key != "lines"},
                              "source_lines": lines})
            candidates.append(candidate)
            diagnostic.update(status="accepted", source_document_path=str(path), line_count=len(lines))
    except urllib.error.HTTPError as error:
        diagnostic.update(status="no_results" if error.code == 404 else "failed", http_status=error.code)
        if error.code != 404:
            warnings.append(f"lyrics.ovh lyric retrieval failed: HTTP {error.code}")
    except (OSError, ValueError, TypeError) as error:
        diagnostic.update(status="failed", error=type(error).__name__)
        warnings.append(f"lyrics.ovh lyric retrieval failed: {type(error).__name__}")
    _save_json(Path(output_dir) / "lyrics-ovh-retrieval.json", diagnostic)
    return candidates, warnings
