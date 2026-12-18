from __future__ import annotations
import hashlib
import json
import re
import shutil
from copy import deepcopy
from pathlib import Path
PACK_VERSION = 1
FILE_PREFIX = "pack-file:"
MAX_PACK_BYTES = 8_000_000
PATH_KEYS = ("path", "source_document_path")  # where a source names a file; in a pack these are embedded files only


def _walk(value, replace, key=None):
    """Replace every string; `replace` gets the string and the dict key it sits under."""
    if isinstance(value, dict):
        return {name: _walk(item, replace, name) for name, item in value.items()}
    if isinstance(value, list):
        return [_walk(item, replace, key) for item in value]
    return replace(value, key) if isinstance(value, str) else value


def reusable_duration(metadata, measured):
    reported = (metadata or {}).get("duration_seconds")
    return (type(reported) in (int, float) and reported > 0 and metadata.get("identity_check") == "PASS"
            and abs(reported - measured) <= 1)


def finalize_duration(pack, measured):
    """Apply the file clock to generated windows and their embedded source documents."""
    from karoki.lyrics import parse_subtitles

    sources = pack["sources"]
    reported = sources["duration"]
    sources["duration"] = measured
    if reported == measured:
        return pack

    def update(value):
        if isinstance(value, list):
            for item in value:
                update(item)
        elif isinstance(value, dict):
            if value.get("timing_source") in ("untimed_library_text", "untimed_publisher_text"):
                value["end_ms"] = round(measured * 1000)
            elif value.get("kind") == "provider_subtitle" and value.get("duration") == reported:
                value["duration"] = measured
                text = pack["files"].get(value.get("path", "").removeprefix(FILE_PREFIX))
                if text and "lines" in value:
                    value["lines"] = parse_subtitles(text.lstrip("\ufeff"), measured)
            for item in value.values():
                update(item)

    update(sources)
    for name, text in pack.get("files", {}).items():
        if name.endswith(".json"):
            document = json.loads(text)
            update(document)
            pack["files"][name] = json.dumps(document, ensure_ascii=False, sort_keys=True)
    return pack


def retrieve(media_path, title, metadata, output_dir, *, duration=None) -> dict:
    """Run every lookup the lyric flow can ask for, so the flow itself needs no network."""
    from karoki import lyrics
    from karoki.furigana_sources import fetch_furigana_pages
    from karoki.lyric_prefetch import (plan_identity_metadata, retrieve_reference_sources,
                                       retrieve_rule_reference_sources)
    from karoki.lyric_search import retrieve_description_references

    # During a verified download only the provider's duration is available.
    media_path = Path(media_path).resolve() if media_path is not None else None
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    if duration is None:
        duration = lyrics._duration(media_path) if media_path is not None else metadata["metadata"]["duration_seconds"]
    sources = retrieve_reference_sources(media_path, title, deepcopy(metadata), duration, output_dir)
    if sources.get("model_primary") and not sources.get("rules_fallback_searched", False):
        rules = output_dir / "rule-sources"
        if (output_dir / "publisher-artist.json").is_file():
            rules.mkdir(exist_ok=True)
            shutil.copyfile(output_dir / "publisher-artist.json", rules / "publisher-artist.json")
        sources["rule_sources"] = retrieve_rule_reference_sources(
            media_path, title, deepcopy(metadata), duration, rules,
            recording_references=deepcopy(sources.get("recording_references")), early_marumaru=True)
    variants = [variant for candidate in sources["candidates"] if candidate.get("kind") in lyrics.INDEPENDENT_LYRIC_KINDS
                for variant in lyrics.make_reference_variants(candidate)]
    japanese = [variant for variant in variants if lyrics.reference_language(variant) == "ja"]
    if (japanese and sources.get("furigana_pages") is None
            and not any(variant["kind"] == "publisher_plain" for variant in japanese)):
        sources["furigana_pages"] = fetch_furigana_pages(
            title, plan_identity_metadata(metadata, sources.get("model_search_plan")))
    sources["description_references"] = retrieve_description_references(
        title, deepcopy(metadata), duration, output_dir, sources.get("model_search_plan"))
    return sources | {"duration": duration}
PER_REQUEST = frozenset(("search_id", "_index", "rank_in_provider", "rank_in_category", "recommended_from",
                         "search_filter", "thumbnail_url", "elapsed_seconds", "language"))


def _song_metadata(metadata: dict) -> dict:
    kept = {key: deepcopy(value) for key, value in metadata.items() if key not in PER_REQUEST}
    if isinstance(kept.get("metadata"), dict):
        kept["metadata"] = _song_metadata(kept["metadata"])
    return kept


def build(title, metadata, sources, output_dir) -> dict:
    """Embed the files the sources point at; paths under output_dir become keys."""
    output_dir, files = Path(output_dir).resolve(), {}

    def embed(value, name=None, strict=True):
        path = Path(value)
        if not path.is_absolute() or output_dir not in path.parents or not path.is_file():
            if strict and name in PATH_KEYS:
                raise ValueError(f"A lyric source names a file outside its retrieval: {value}")
            return value
        text = path.read_text(encoding="utf-8")
        # Subtitles are saved under a random directory name; the content names it, so equal files give equal packs.
        key = re.sub(r"(?<![^/])source-[0-9a-f]{12}(?=/)", "source-" + hashlib.sha256(text.encode()).hexdigest()[:12],
                     path.relative_to(output_dir).as_posix())
        if key not in files:
            files[key] = text
            if path.suffix == ".json":
                # A saved document names its own files by path; as keys, two retrievals give the same bytes.
                files[key] = json.dumps(_walk(json.loads(text), lambda item, under: embed(item, under, False)),
                                        ensure_ascii=False, sort_keys=True)
        return FILE_PREFIX + key

    document = json.loads(json.dumps(sources, ensure_ascii=False, allow_nan=False))
    # A plan's timing and cost differ on every call and decide nothing.
    for plan in (document.get("model_search_plan"), (document.get("description_references") or {}).get("plan")):
        if isinstance(plan, dict):
            plan.pop("elapsed_seconds", None), plan.pop("usage", None)
    pack = {"pack_version": PACK_VERSION, "title": title, "metadata": _song_metadata(metadata),
            "sources": _walk(document, embed), "files": files}
    if len(json.dumps(pack, ensure_ascii=False, allow_nan=False).encode("utf-8")) > MAX_PACK_BYTES:
        raise ValueError("Lyric candidate pack is too large")
    return pack


def write_pack(media_path, title, metadata, output_dir, target) -> str:
    """Retrieve a song's sources and write its pack to `target`."""
    from karoki import lyrics

    target = Path(target)
    measured = lyrics._duration(media_path) if media_path is not None else None
    # Use identical inputs for catalogue queries regardless of when the download finishes.
    reported = metadata.get("metadata")
    duration = reported["duration_seconds"] if measured is None or reusable_duration(reported, measured) else measured
    sources = retrieve(media_path, title, metadata, output_dir, duration=duration)
    pack = build(title, metadata, sources, output_dir)
    target.write_bytes(encode(finalize_duration(pack, measured) if measured is not None else pack))
    return str(target)


def encode(pack) -> bytes:
    """The bytes a client uploads; equal packs give equal bytes."""
    return json.dumps(pack, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
