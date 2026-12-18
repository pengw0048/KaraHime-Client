from __future__ import annotations
import json
import math
import re
_SOURCE_FIELDS = {"video_title", "catalog_title", "catalog_artists", "uploader"}
DESCRIPTION_LIMIT = 1200
TAG_COUNT, TAG_LIMIT, COLLECTION_LIMIT = 16, 64, 256
_STATUSES = {"ok", "timeout", "unavailable", "invalid_response", "service_error"}
_USAGE_FIELDS = {"prompt_tokens", "completion_tokens", "cost", "cached_tokens", "cache_write_tokens"}


def _finite_nonnegative(value):
    if type(value) not in (int, float) or value < 0:
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _name(value, limit=256):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("Invalid lyric search name")
    return value.strip()


def validate_sources(value: dict) -> dict:
    """Accept the normal search fields and bounded optional description, tag and collection evidence."""
    if (not isinstance(value, dict) or not _SOURCE_FIELDS <= value.keys()
            or value.keys() - _SOURCE_FIELDS - {"description", "tags", "collection"}):
        raise ValueError("Invalid lyric search metadata fields")
    result = {}
    for name, limit in (("video_title", 4096), ("catalog_title", 4096), ("uploader", 512)):
        item = value[name]
        if not isinstance(item, str) or len(item) > limit:
            raise ValueError("Invalid lyric search metadata text")
        result[name] = item
    artists = value["catalog_artists"]
    if not isinstance(artists, list) or len(artists) > 16:
        raise ValueError("Invalid lyric search artist credits")
    result["catalog_artists"] = [_name(name) for name in artists]
    if "tags" in value:
        tags = value["tags"]
        if not isinstance(tags, list) or not tags or len(tags) > TAG_COUNT:
            raise ValueError("Invalid lyric search tags")
        result["tags"] = [_name(tag, TAG_LIMIT) for tag in tags]
    if "collection" in value:
        result["collection"] = _name(value["collection"], COLLECTION_LIMIT)
    if "description" in value:
        result["description"] = _name(value["description"], DESCRIPTION_LIMIT)
    if not result["video_title"].strip() and not result["catalog_title"].strip():
        raise ValueError("Lyric search requires a title")
    if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > 16_384:
        raise ValueError("Lyric search metadata exceeds size limit")
    return result


def bounded_video_description(value) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"https?://[^\s<>]+", "[link]", value, flags=re.IGNORECASE).strip()[:DESCRIPTION_LIMIT].strip()


def bounded_video_labels(tags, collection) -> dict:
    """Keep the uploader's tags and collection title within the lyric search bounds."""
    kept = []
    for tag in tags if isinstance(tags, list) else []:
        tag = tag.strip() if isinstance(tag, str) else ""
        if tag and len(tag) <= TAG_LIMIT and tag not in kept:
            kept.append(tag)
    collection = collection.strip() if isinstance(collection, str) else ""
    return {"tags": kept[:TAG_COUNT], "collection": collection[:COLLECTION_LIMIT].strip()}


def selected_recording(metadata: dict) -> dict:
    """The selected recording's canonical identity; ValueError unless it matches the stored ids."""
    from scripts.probe_sources import canonical_identity

    provider, url = metadata.get("provider"), metadata.get("source_url")
    if not isinstance(provider, str) or not isinstance(url, str):
        raise ValueError("Selected recording has no source identity")
    selected = {"provider": provider, **canonical_identity(provider, url)}
    if (selected["video_id"], selected.get("subitem_id")) != (metadata.get("video_id"), metadata.get("subitem_id")):
        raise ValueError("Selected recording identity does not match its source URL")
    return selected


def _verified_download(metadata: dict) -> dict:
    """The selected recording's download metadata when its extracted identity matches, else {}."""
    from scripts.probe_sources import verify_extracted_identity

    bound = metadata.get("metadata")
    if not isinstance(bound, dict) or bound.get("identity_check") != "PASS":
        return {}
    try:
        verify_extracted_identity(selected_recording(metadata), bound)
    except (KeyError, RuntimeError, TypeError, ValueError):
        return {}
    return bound


def sources_from_metadata(title: str, metadata: dict) -> dict:
    """Project selected-video evidence without forwarding media, lyrics, or secrets."""
    from karoki.lyrics import _bound_video_title, _metadata_lyric_artist

    if not isinstance(title, str) or not isinstance(metadata, dict):
        raise ValueError("Invalid lyric search input")
    catalog = metadata.get("title")
    catalog = catalog if isinstance(catalog, str) and catalog.strip() else title
    artist = _metadata_lyric_artist(metadata)
    uploader = metadata.get("uploader")
    download = _verified_download(metadata)
    # A Bilibili part's downloaded title adds the part name, which is often the song.
    downloaded = download.get("title") if isinstance(download.get("title"), str) else ""
    labels = bounded_video_labels(download.get("tags"), download.get("collection"))
    # A credit over the artist limit is dropped and the uploader is cut to its limit.
    return validate_sources({"video_title": _bound_video_title(metadata) or downloaded.strip() or title,
                             "catalog_title": catalog,
                             "catalog_artists": [artist] if artist and len(artist) <= 256 else [],
                             "uploader": uploader[:512] if isinstance(uploader, str) else ""}
                            | {name: value for name, value in labels.items() if value})


def validate_candidates(value: dict) -> list[dict]:
    """Return bounded query hints; these do not establish recording identity."""
    if not isinstance(value, dict) or set(value) != {"candidates"}:
        raise ValueError("Invalid lyric search candidate fields")
    candidates = value["candidates"]
    if not isinstance(candidates, list) or len(candidates) > 3:
        raise ValueError("Too many lyric search candidates")
    result = []
    for candidate in candidates:
        if not isinstance(candidate, dict) or set(candidate) != {"track", "artists"}:
            raise ValueError("Invalid lyric search candidate")
        artists = candidate["artists"]
        if not isinstance(artists, list) or len(artists) > 6:
            raise ValueError("Invalid lyric search artist hints")
        result.append({"track": _name(candidate["track"]), "artists": [_name(name) for name in artists]})
    return result


def validate_plan(value: dict) -> dict:
    """Validate a best-effort service result before using any search hints."""
    required = {"status", "candidates", "attempts"}
    optional = {"model", "prompt_version", "elapsed_seconds", "usage"}
    if (not isinstance(value, dict) or not required <= value.keys()
            or value.keys() - required - optional or not isinstance(value["status"], str)
            or value["status"] not in _STATUSES
            or type(value["attempts"]) is not int or not 0 <= value["attempts"] <= 3):
        raise ValueError("Invalid lyric search service result")
    candidates = validate_candidates({"candidates": value["candidates"]})
    if value["status"] != "ok" and candidates:
        raise ValueError("Failed lyric search cannot supply candidates")
    result = {"status": value["status"], "candidates": candidates, "attempts": value["attempts"]}
    for field in ("model", "prompt_version"):
        if field in value:
            if not isinstance(value[field], str) or len(value[field]) > 256:
                raise ValueError("Invalid lyric search service metadata")
            result[field] = value[field]
    if "elapsed_seconds" in value:
        elapsed = value["elapsed_seconds"]
        if not _finite_nonnegative(elapsed) or elapsed > 60:
            raise ValueError("Invalid lyric search elapsed time")
        result["elapsed_seconds"] = elapsed
    if "usage" in value:
        usage = value["usage"]
        if (not isinstance(usage, dict) or usage.keys() - _USAGE_FIELDS
                or any(not _finite_nonnegative(number) for number in usage.values())):
            raise ValueError("Invalid lyric search usage")
        result["usage"] = dict(usage)
    return result
