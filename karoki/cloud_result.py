"""One song's cloud result on disk: the downloaded files, the base subtitles and a record of what they belong to."""
from __future__ import annotations

import json
from pathlib import Path

CLIENT_VERSION = 2  # bump it when what install() writes changes; saved results are then prepared again
RECORD = "result.json"
STEMS = ("instrumental.opus", "vocals.opus")
REQUIRED = (STEMS[0], "lyrics.json", "check.json")


def install(directory: Path, *, media: dict, audio: dict, pack: dict, version: str | None,
            separation: str | None = None) -> dict:
    """Render the base subtitles beside the downloaded files and record the media, inputs and versions."""
    directory = Path(directory)
    document = json.loads((directory / "lyrics.json").read_text(encoding="utf-8"))
    if document.get("lines"):
        from karoki.subtitle_render import render_styled_subtitles
        render_styled_subtitles(document, "auto", "original", directory / "lyrics.ass", None, None)
    record = {"client_version": CLIENT_VERSION, "version": version, "media": media, "audio": audio, "pack": pack}
    if separation:
        record["separation"] = separation
    partial = directory / (RECORD + ".part")
    partial.write_text(json.dumps(record), encoding="utf-8")
    partial.replace(directory / RECORD)
    return record


def saved(directory) -> dict | None:
    """The record of an installed result whose files are all there."""
    directory = Path(directory)
    try:
        record = json.loads((directory / RECORD).read_text(encoding="utf-8"))
        if not isinstance(record, dict) or any(not (directory / name).stat().st_size for name in REQUIRED):
            return None
    except (OSError, ValueError):
        return None
    return record


def current(record: dict | None, media: dict) -> bool:
    """Whether the result was made for this media file by this client."""
    return bool(record and record.get("client_version") == CLIENT_VERSION and record.get("media") == media)


def detection(directory, media: dict) -> dict:
    """The vocal check, bound to the media file it was made for."""
    return json.loads((Path(directory) / "check.json").read_text(encoding="utf-8")) | {"source_identity": media}


def notes(directory) -> dict | None:
    """The written notes, or None for a song without any."""
    try:
        written = json.loads((Path(directory) / "notes.json").read_text(encoding="utf-8"))["notes"]
        return written if written["notes"] else None
    except (FileNotFoundError, ValueError, KeyError, TypeError):  # no notes, or a file that is not notes
        return None


def learning(directory) -> tuple[dict, dict] | None:
    """The notes and the sheet learn mode shows, or None for a song without notes."""
    written = notes(directory)
    try:
        sheet = json.loads((Path(directory) / "sheet.json").read_text(encoding="utf-8"))["sheet"]
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        return None
    return (written, sheet) if written else None
