from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor, wait
import json
import math
import time
from pathlib import Path
import urllib.parse
import urllib.request


def _request_plan(policy, sources: dict) -> dict:
    from karoki.lyric_search_contract import validate_plan
    from karoki.policy_client import PolicyServiceError

    for attempt in range(2):
        try:
            return validate_plan(policy.lyric_search_plan(sources))
        except PolicyServiceError as error:
            if getattr(error, "status", None) == 429:
                # Planning quotas do not send Retry-After. Try again on a later preparation.
                break
            if not getattr(error, "retryable", False):
                raise
            if not attempt:
                time.sleep(1)
    return {"status": "unavailable", "candidates": [], "attempts": 0}


def request_search_plan(title: str, metadata: dict) -> dict:
    """Allow rules to supplement a temporarily unavailable search plan."""
    from karoki.lyric_search_contract import sources_from_metadata
    from karoki.policy_client import policy_from_environment

    return _request_plan(policy_from_environment(), sources_from_metadata(title, metadata))


def plan_retrieval_warnings(plan: dict) -> list[str]:
    status = plan.get("status")
    if status in ("timeout", "service_error", "unavailable"):
        return [f"Lyric search plan retrieval failed: {status}"]
    return []


def _library_rows(track, artist=None):
    from karoki.lyrics import LRCLIB_MAX_RESPONSE_BYTES, USER_AGENT

    parameters = {"track_name": track}
    if artist:
        parameters["artist_name"] = artist
    url = "https://lrclib.net/api/search?" + urllib.parse.urlencode(parameters)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=8) as response:
        body = response.read(LRCLIB_MAX_RESPONSE_BYTES + 1)
    if len(body) > LRCLIB_MAX_RESPONSE_BYTES:
        raise ValueError("Lyric search response exceeds size limit")
    document = json.loads(body)
    if not isinstance(document, list):
        raise ValueError("Expected lyric search results")
    rows = []
    for row in document[:100]:
        if (not isinstance(row, dict) or type(row.get("id")) not in (int, str)
                or not isinstance(row.get("trackName"), str) or not isinstance(row.get("artistName"), str)):
            continue
        synced, plain = row.get("syncedLyrics"), row.get("plainLyrics")
        plain = plain if isinstance(plain, str) else ""
        synced = synced if isinstance(synced, str) else ""
        if not (synced or plain):
            continue
        rows.append({"id": row["id"], "track": row["trackName"], "artist": row["artistName"],
                     "album": row.get("albumName"), "text": plain, "synced_text": synced,
                     "url": "https://lrclib.net/api/get/" + urllib.parse.quote(str(row["id"]), safe="")})
    return rows


def _retrieve_query(query, selected_title, metadata, duration, output_dir, provenance, *, description_hint=False,
                    providers=("lrclib", "netease", "qq"), supplementary=True):
    """One search per catalogue and at most two distinct texts for this name."""
    from karoki import lyric_catalogues as catalogues, lyrics

    track = query["track"]
    targets = lyrics._track_aliases(track)
    selected_version = lyrics._selected_recording_version(selected_title, metadata)
    recording = lyrics._verified_recording_lyric_identity(selected_title, metadata)
    artist = recording[1] if recording else lyrics._metadata_lyric_artist(metadata)
    preferred_artists = [artist] if artist else query["artists"]
    if description_hint and query["artists"]:
        # A credited original singer is useful for fetching text for a cover.
        # The candidate still requires evidence from the selected recording.
        preferred_artists = query["artists"]
        artist = preferred_artists[0]

    def artist_matches(row):
        return any(lyrics._lyric_artist_credit_matches(name, row["artist"]) for name in preferred_artists)

    candidates, attempts, warnings, seen = [], [], [], set()
    lookups = [("lrclib", artist), ("netease", None), ("qq", None)]
    if artist:
        lookups.append(("lrclib", None))
    lookups = [lookup for lookup in lookups if lookup[0] in providers]
    preferred_count = 0
    for provider, artist_filter in lookups:
        if provider == "lrclib" and artist and not artist_filter and (preferred_count or len(candidates) >= 2):
            continue
        attempt = {"provider": provider, "track": track, "status": "searching", "candidates": []}
        if artist_filter:
            attempt["artist_filter"] = artist_filter
        attempts.append(attempt)
        try:
            if provider == "lrclib":
                rows = _library_rows(track, artist_filter) if artist_filter else _library_rows(track)
            else:
                rows = catalogues._search_rows(provider, catalogues._fetch_json(
                    catalogues._search_url(provider, track), provider))
            attempt["status"] = "searched" if rows else "no_results"
            rows.sort(key=artist_matches, reverse=True)
            eligible = 0
            for row in rows:
                assessment = {"id": row["id"], "track": row["track"], "artist": row["artist"],
                              "status": "rejected_track"}
                attempt["candidates"].append(assessment)
                if not lyrics._track_aliases(row["track"]) & targets:
                    continue
                version = lyrics._recording_version(row["track"], row["artist"])
                if selected_version["version"] and version and selected_version["version"] != version:
                    assessment["status"] = "rejected_recording_version"
                    continue
                preferred = artist_matches(row)
                if not preferred and len({key for key, _ in seen}) >= 2:
                    break
                # LRCLIB includes text in the search response. Other catalogues
                # need separate text requests, even for duplicate or empty rows.
                if provider != "lrclib" and eligible >= 2:
                    break
                eligible += 1
                try:
                    if provider == "lrclib":
                        text, url = row["text"], row["url"]
                    else:
                        document = catalogues._fetch_json(catalogues._lyric_url(provider, row["id"]), provider)
                        if provider == "netease":
                            lrc = document.get("lrc")
                            text = lrc.get("lyric", "") if isinstance(lrc, dict) else ""
                            url = "https://music.163.com/#/song?id=" + urllib.parse.quote(str(row["id"]), safe="")
                        else:
                            text = document.get("lyric", "")
                            url = "https://y.qq.com/n/ryqq/songDetail/" + urllib.parse.quote(str(row["id"]), safe="")
                    if not isinstance(text, str):
                        raise ValueError("Expected independent lyric text")
                    lines = []
                    if provider == "lrclib" and row.get("synced_text"):
                        lines = catalogues._plain_lines(row["synced_text"], duration, row["track"], row["artist"],
                                                       require_stamps=True)
                    if not lines:
                        lines = catalogues._plain_lines(text, duration, row["track"], row["artist"])
                    if len(lines) > 10_000 or sum(len(line["text"]) for line in lines) > 24_000:
                        assessment["status"] = "too_much_lyric_text"
                        continue
                    key = lyrics.normalize_text("".join(line["text"] for line in lines))
                    if not key or (key, preferred) in seen or (key, True) in seen:
                        assessment["status"] = "duplicate" if key else "no_lyric_lines"
                        continue
                    seen.add((key, preferred))
                    path = output_dir / f"{provider}-{len(candidates)}.json"
                    candidate = {"kind": "lrclib_plain" if provider == "lrclib" else "catalogue_plain",
                                 "provider": provider, "id": row["id"], "track": row["track"],
                                 "artist": row["artist"], "duration": None, "url": url, "source_url": url,
                                 "path": str(path), "source_document_path": str(path),
                                 "identity_matched": True, "identity_match_basis": "track_only",
                                 "identity_matches": {"track": True, "artist": False}, "identity_score": 1,
                                 "requires_acoustic_verification": True,
                                 "search_artist_match": preferred,
                                 "recording_version": {"selected": selected_version, "candidate": version},
                                 "timing_provenance": "Independent model-query text; source timestamps discarded",
                                 "title_inference": provenance | {"title": track}, "lines": lines}
                    lyrics._save_json(path, {"source": {key: value for key, value in candidate.items() if key != "lines"},
                                             "source_lines": lines})
                    candidates.append(candidate)
                    preferred_count += preferred or not preferred_artists
                    assessment.update(status="accepted", line_count=len(lines))
                    if preferred_count >= 2:
                        break
                except Exception as error:
                    diagnostic, _ = catalogues._failure(error)
                    assessment.update(status="lyric_failed", **diagnostic)
            if preferred_count >= 2:
                break
        except Exception as error:
            diagnostic, description = catalogues._failure(error)
            attempt.update(status="search_failed", **diagnostic)
            warnings.append(f"Model-query {provider} lyric retrieval failed: {description}")
    # A same-title hit must not exhaust the budget before a better credit has
    # had a chance in the other catalogues. Prefer the better credit when the
    # same words appear in both tiers.
    distinct = {}
    for item in sorted(candidates, key=lambda item: item["search_artist_match"], reverse=True):
        text = lyrics.normalize_text("".join(line["text"] for line in item["lines"]))
        distinct.setdefault(text, item)
    candidates = list(distinct.values())[:2]
    # Existing supplementary adapters are still useful when these catalogues miss entirely.
    if supplementary and not candidates:
        from karoki.lyric_jlyric import retrieve_jlyric_references
        from karoki.lyric_ovh import retrieve_ovh_references

        plain_metadata = {"title": track, "track": track}
        if metadata.get("language"):
            plain_metadata["language"] = metadata["language"]
        for retrieve, lookup_title in ((retrieve_jlyric_references, track),
                                       (retrieve_ovh_references, f"{query['artists'][0]} - {track}"
                                        if query["artists"] else track)):
            try:
                extra, messages = retrieve(lookup_title, plain_metadata, duration, output_dir)
                warnings.extend(messages)
                for candidate in extra[:2 - len(candidates)]:
                    lines = candidate.get("lines")
                    if (not isinstance(lines, list) or len(lines) > 10_000
                            or any(not isinstance(line, dict) or not isinstance(line.get("text"), str)
                                   for line in lines)
                            or sum(len(line["text"]) for line in lines) > 24_000):
                        continue
                    candidate.update(identity_match_basis="track_only", identity_score=1,
                                     identity_matches={"track": True, "artist": False},
                                     requires_acoustic_verification=True,
                                     title_inference=provenance | {"title": track})
                    if candidate.get("path"):
                        lyrics._save_json(Path(candidate["path"]), {
                            "source": {key: value for key, value in candidate.items() if key != "lines"},
                            "source_lines": candidate["lines"]})
                    candidates.append(candidate)
                if len(candidates) == 2:
                    break
            except Exception as error:
                warnings.append(f"Model-query supplementary lyric retrieval failed: {type(error).__name__}")
    lyrics._save_json(output_dir / "retrieval.json", {"query": query, "providers": attempts,
                                                      "candidate_count": len(candidates)})
    return candidates, warnings


def _retrieve_kugou_query(query, selected_title, metadata, duration, output_dir, provenance):
    """KuGou under a searched name; like the other catalogues, the name grants no song identity."""
    from karoki import lyrics

    # The query's artist narrows the search only when no artist is credited already.
    named = metadata | {"track": query["track"]}
    if query["artists"] and not lyrics._metadata_lyric_artist(metadata):
        named["artist"] = query["artists"][0]
    candidates, warnings = lyrics.retrieve_kugou(selected_title, named, duration, output_dir)
    for candidate in candidates:
        artist_match = candidate.get("identity_match_basis") == "track_and_artist"
        candidate.update(identity_matched=True, identity_match_basis="track_only",
                         identity_matches={"track": True, "artist": False}, identity_score=1,
                         requires_acoustic_verification=True, search_artist_match=artist_match,
                         title_inference=provenance | {"title": query["track"]})
    return candidates, warnings
SLOW_SOURCE_GRACE_SECONDS = 1.5


def retrieve_query_references(queries, title, metadata, duration, directory, provenance, *, timeout=20,
                              first_index=0):
    """Search every song name in every lyric source at once; a slow source cannot hold the round."""
    executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="lyric-source")
    jobs = {}
    for index, query in enumerate(queries, first_index):
        query_dir = Path(directory) / f"query-{index}"
        for provider in ("lrclib", "netease", "qq"):
            (query_dir / provider).mkdir(parents=True, exist_ok=True)
            jobs[executor.submit(_retrieve_query, query, title, metadata, duration, query_dir / provider,
                                 provenance, providers=(provider,), supplementary=False)] = (index, provider)
        (query_dir / "kugou").mkdir(parents=True, exist_ok=True)
        jobs[executor.submit(_retrieve_kugou_query, query, title, metadata, duration, query_dir / "kugou",
                             provenance)] = (index, "kugou")
    # QQ answers slowest and rarely wins; once the other sources answer, it gets a short grace period.
    started = time.monotonic()
    fast = [job for job, (_, provider) in jobs.items() if provider != "qq"]
    wait(fast, timeout=timeout)
    wait(jobs, timeout=max(0, min(SLOW_SOURCE_GRACE_SECONDS, timeout - (time.monotonic() - started))))
    late = {job for job in jobs if not job.done()}
    executor.shutdown(wait=False, cancel_futures=True)
    candidates, warnings, found = [], [], set()
    for job, (index, provider) in jobs.items():
        if job in late:
            warnings.append(f"Model-query {provider} lyric retrieval did not answer in time")  # a late source, by design
            continue
        try:
            extra, messages = job.result()
        except Exception as error:
            warnings.append(f"Model-query {provider} lyric retrieval failed: {type(error).__name__}")
            continue
        candidates.extend(extra)
        warnings.extend(messages)
        if extra:
            found.add(index)
    for index, query in enumerate(queries, first_index):
        if index not in found:
            extra, messages = _retrieve_query(query, title, metadata, duration, Path(directory) / f"query-{index}",
                                              provenance, providers=(), supplementary=True)
            candidates.extend(extra)
            warnings.extend(messages)
    candidates.sort(key=lambda item: item.get("search_artist_match", False), reverse=True)
    return candidates, warnings


def retrieve_plan_references(plan, title, metadata, duration, output_dir, extra_queries=()):
    """Search the plan's song names, plus other trusted names such as YouTube Music's own credit."""
    from karoki import lyrics

    if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
        raise ValueError("Recording duration must be positive and finite")
    directory = Path(output_dir) / "model-search"
    directory.mkdir(parents=True, exist_ok=True)
    lyrics._save_json(directory / "plan.json", plan)
    queries, names = [], set()
    for query in [*extra_queries, *(plan["candidates"] if plan.get("status") == "ok" else [])]:
        key = lyrics.normalize_text(query["track"])
        if key and key not in names and len(queries) < 3:
            names.add(key)
            queries.append(query)
    if not queries:
        return {"plan": plan, "candidates": [], "warnings": []}
    provenance = {"provider": "openrouter", "model": plan.get("model", ""),
                  "prompt_version": plan.get("prompt_version", "")}
    candidates, warnings = retrieve_query_references(queries, title, metadata, duration, directory, provenance)
    return {"plan": plan, "candidates": candidates, "warnings": warnings}


def _selected_description(metadata):
    from karoki.lyric_search_contract import bounded_video_description, selected_recording
    from karoki.lyrics import _bound_video_title
    from karoki.url_sources import _read_metadata
    from scripts.probe_sources import verify_extracted_identity

    bound = metadata.get("metadata")
    if not isinstance(bound, dict):
        bound = {}
    if _bound_video_title(metadata) and "description" in bound:
        return bounded_video_description(bound["description"])
    try:
        selected = selected_recording(metadata)
        if bound.get("identity_check") == "PASS" and "description" in bound:
            verify_extracted_identity(selected, bound)
            return bounded_video_description(bound["description"])
        info = _read_metadata(selected["source_url"])
        verify_extracted_identity(selected, info)
        return bounded_video_description(info.get("description"))
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return ""


def retrieve_description_references(title, metadata, duration, output_dir, previous_plan):
    """Supplement the original plan with at most two description-backed lookups."""
    from karoki import lyrics
    from karoki.lyric_search_contract import sources_from_metadata
    from karoki.policy_client import policy_from_environment

    empty = {"candidates": [], "warnings": []}
    policy = policy_from_environment()
    description = _selected_description(metadata)
    if not description:
        return empty
    sources = sources_from_metadata(title, metadata) | {"description": description}
    plan = _request_plan(policy, sources)
    if plan["status"] != "ok":
        return empty | {"plan": plan, "warnings": plan_retrieval_warnings(plan)}

    directory = Path(output_dir) / "description-search"
    directory.mkdir(parents=True, exist_ok=True)
    lyrics._save_json(directory / "plan.json", plan)
    previous = (previous_plan or {}).get("candidates", [])
    evidence = lyrics.normalize_text(description)
    evidence_lines = [lyrics.normalize_text(line) for line in description.splitlines()]
    previous_titles = set().union(*(lyrics._track_aliases(row["track"]) for row in previous))
    known_names = {lyrics.normalize_text(name) for row in previous for name in row["artists"]}
    known_names.update(lyrics.normalize_text(name) for name in sources["catalog_artists"])
    queries = []
    for query in plan["candidates"]:
        aliases = lyrics._track_aliases(query["track"])
        matching = [row for row in previous if aliases & lyrics._track_aliases(row["track"])]
        if matching:
            old_artists = {lyrics.normalize_text(name) for row in matching for name in row["artists"]}
            artists = [name for name in query["artists"] if (key := lyrics.normalize_text(name))
                       and key in evidence and key not in old_artists]
            if not artists:
                continue
        else:
            # A separate song in an album tracklist is not an alias of the
            # selected song. Only add a new title when the description puts it
            # alongside a previous title, or the original plan had no title.
            if not any(any(alias in line for alias in aliases)
                       and (not previous_titles or any(old in line for old in previous_titles))
                       for line in evidence_lines):
                continue
            artists = [name for name in query["artists"] if (key := lyrics.normalize_text(name))
                       and (key in known_names or key in evidence)]
        next_query = {"track": query["track"], "artists": artists}
        if next_query not in queries:
            queries.append(next_query)
    provenance = {"provider": "openrouter", "model": plan.get("model", ""),
                  "prompt_version": plan.get("prompt_version", ""), "evidence": "video_description"}
    candidates, warnings = [], []
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="description-lyric-query") as executor:
        jobs = []
        for index, query in enumerate(queries[:2]):
            query_dir = directory / f"query-{index}"
            query_dir.mkdir(exist_ok=True)
            jobs.append(executor.submit(_retrieve_query, query, title, metadata, duration, query_dir, provenance,
                                        description_hint=True))
        for job in jobs:
            extra, messages = job.result()
            candidates.extend(extra)
            warnings.extend(messages)
    return {"plan": plan, "queries": queries[:2], "candidates": candidates, "warnings": warnings}
