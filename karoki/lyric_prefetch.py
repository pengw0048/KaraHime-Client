from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor, wait
from copy import deepcopy
import json
from pathlib import Path
import re
SOURCE_TIMEOUT_SECONDS = 20


def _checked_instrumental(metadata):
    return (isinstance(metadata.get("instrumental_detection"), dict)
            and metadata["instrumental_detection"].get("skip_recommended") is True)


def retrieve_recording_references(title, metadata, duration, output_dir):
    """Fetch only references tied to the selected video, without a title guess."""
    from karoki import lyrics
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="recording-reference") as executor:
        music = executor.submit(lyrics.retrieve_youtube_music, title, deepcopy(metadata), duration, output_dir)
        subtitles = executor.submit(lyrics.retrieve_subtitles, deepcopy(metadata), duration, output_dir)
        music, music_warnings = music.result()
        subtitles, subtitle_warnings = subtitles.result()
    return {"music": music, "subtitles": subtitles,
            "music_warnings": music_warnings, "subtitle_warnings": subtitle_warnings}


def retrieve_initial_references(title, metadata, duration, output_dir, *, recording_references=None):
    """Run the three independent providers together, preserving result priority."""
    from karoki import lyrics
    if recording_references is not None:
        library, library_warnings = lyrics.retrieve_lrclib(title, deepcopy(metadata), duration, output_dir)
        return (recording_references["music"] + library, recording_references["subtitles"],
                [*library_warnings, *recording_references["music_warnings"],
                 *recording_references["subtitle_warnings"]])
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="lyric-reference") as executor:
        library = executor.submit(lyrics.retrieve_lrclib, title, deepcopy(metadata), duration, output_dir)
        music = executor.submit(lyrics.retrieve_youtube_music, title, deepcopy(metadata), duration, output_dir)
        subtitles = executor.submit(lyrics.retrieve_subtitles, deepcopy(metadata), duration, output_dir)
        library, library_warnings = library.result()
        music, music_warnings = music.result()
        subtitles, subtitle_warnings = subtitles.result()
    return music + library, subtitles, [*library_warnings, *music_warnings, *subtitle_warnings]


def retrieve_rule_reference_sources(media_path, title, metadata, duration, output_dir, *,
                                    recording_references=None, initial_references=None, early_marumaru=False):
    """Search every title-derived source at once, without ASR or acoustic work."""
    from karoki import lyrics
    checked_instrumental = _checked_instrumental(metadata)
    executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="lyric-rule-source")
    jobs = {executor.submit(lyrics.retrieve_kugou, title, deepcopy(metadata), duration, output_dir): "KuGou"}
    if not checked_instrumental:
        jobs[executor.submit(lyrics.retrieve_catalogue_references, title, deepcopy(metadata), duration,
                             output_dir)] = "Catalogue"
    marumaru = None
    if (early_marumaru and not checked_instrumental and (media_path is None or Path(media_path).is_file())
            and _selection_language_hints(title, metadata)[1]):
        # Used only if the language checks below ask for marumaru; the lookup itself does not depend on them.
        # A song that becomes Japanese only through its library text gets the late lookup instead.
        from karoki.marumaru import retrieve_marumaru_reference
        marumaru = executor.submit(retrieve_marumaru_reference, title, deepcopy(metadata), duration, output_dir)
    library, subtitles, warnings = (initial_references if initial_references is not None else
                                   retrieve_initial_references(title, metadata, duration, output_dir,
                                                               recording_references=recording_references))
    candidates = library + subtitles
    done, late = wait(jobs, timeout=SOURCE_TIMEOUT_SECONDS)
    executor.shutdown(wait=False)
    for job, name in jobs.items():
        try:
            if job in late:
                raise TimeoutError
            extra, retrieval_warnings = job.result()
        except Exception as error:
            warnings.append(f"{name} lyric retrieval failed: {type(error).__name__}")
            continue
        candidates.extend(extra)
        warnings.extend(retrieval_warnings)
    return _finish_reference_sources(media_path, title, metadata, duration, output_dir, library, subtitles,
                                     candidates, warnings, True, True, marumaru=marumaru)


def _selection_language_hints(title, metadata):
    """The song language and Japanese hint from metadata and title script, before any lyric text."""
    from karoki import lyrics
    from karoki.furigana_sources import selected_lyric_identity

    hint = str(metadata.get("language") or "auto").split("-", 1)[0].casefold()
    declared_hint = hint
    selected_track, selected_artist = selected_lyric_identity(title, metadata)
    # A Japanese performer can release English lyrics; title script owns this hint.
    if hint == "auto" and len(re.findall(r"[\u3040-\u30ff]", selected_track)) >= 3:
        hint = "ja"
    japanese_hint = (hint == "ja" or (declared_hint == "auto" and
                     (bool(re.search(r"[\u3040-\u30ff]", title + selected_artist + lyrics._bound_video_title(metadata)))
                      or (bool(re.match(r"^\s*【", title)) and bool(re.search(r"[\u3400-\u9fff]", selected_artist))
                          and bool(re.search(r"[A-Za-z]", selected_track))))))
    return hint, japanese_hint


def _library_language(candidate):
    """A confidently classified language, or the candidate's own declared one; otherwise unknown."""
    from karoki.lyric_language import detect_language
    return detect_language("\n".join(line["text"] for line in candidate["lines"]),
                           fallback=candidate.get("language") or "unknown")


def _finish_reference_sources(media_path, title, metadata, duration, output_dir, library, subtitles,
                              candidates, warnings, kugou_searched, catalogues_searched, *, marumaru=None):
    from karoki import lyrics

    checked_instrumental = _checked_instrumental(metadata)
    hint, japanese_hint = _selection_language_hints(title, metadata)
    selected_language_hint = hint
    if hint == "auto" and library:
        # Romaji or pinyin that the classifier cannot place says nothing about the song's language and
        # must not filter out the song's own script; the first classified text decides instead.
        languages = [language for language in map(_library_language, library) if language != "unknown"]
        if languages:
            hint = "ja" if japanese_hint and "ja" in languages else languages[0]
            japanese_hint = japanese_hint or hint == "ja"
    if (not checked_instrumental and japanese_hint and (lyrics._explicit_cover(title, metadata)
            or not any(lyrics.reference_language(candidate) == "ja" for candidate in candidates))):
        publisher, retrieval_warnings = lyrics.retrieve_publisher_reference(title, metadata, duration, output_dir)
        candidates.extend(publisher)
        warnings.extend(retrieval_warnings)
        if publisher:
            hint = "ja"
    if not checked_instrumental and japanese_hint and (media_path is None or Path(media_path).is_file()):
        from karoki.marumaru import retrieve_marumaru_reference
        # A lookup started early with the same arguments is reused.
        publisher, retrieval_warnings = (marumaru.result() if marumaru is not None else
                                         retrieve_marumaru_reference(title, metadata, duration, output_dir))
        candidates.extend(publisher)
        warnings.extend(retrieval_warnings)
    return {"candidates": candidates, "warnings": warnings, "hint": hint,
            "selected_language_hint": selected_language_hint,
            "kugou_searched": kugou_searched, "catalogues_searched": catalogues_searched,
            "model_primary": False, "rules_fallback_searched": True}


def plan_identity_metadata(metadata, plan):
    """Fill a missing track and artist from the model search plan for furigana lookups."""
    candidates = (plan or {}).get("candidates") or []
    if (plan or {}).get("status") != "ok" or not candidates:
        return metadata
    hint, filled = candidates[0], dict(metadata)
    if not any(isinstance(metadata.get(key), str) and metadata[key].strip() for key in ("track", "track_name")):
        filled["track"] = hint["track"]
    if hint["artists"] and not any(isinstance(metadata.get(key), str) and metadata[key].strip()
                                   for key in ("furigana_artist", "artist", "creator")):
        filled["furigana_artist"] = hint["artists"][0]
    return filled


def youtube_music_identity(title, output_dir):
    """YouTube Music's own credit for an official audio track or music video, or None."""
    from karoki import lyrics
    try:
        report = json.loads((Path(output_dir) / "youtube-music-retrieval.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    recording = report.get("recording") if isinstance(report, dict) else None
    if not isinstance(recording, dict) or not isinstance(recording.get("title"), str):
        return None
    name, kind = recording["title"].strip(), recording.get("video_type")
    if kind == "MUSIC_VIDEO_TYPE_OMV":
        # An official video often keeps its raw upload title, which is not a song name.
        if (lyrics.normalize_text(name) == lyrics.normalize_text(title)
                or re.search(r"[【】\[\]]|official|music video|\bm/?v\b|lyric", name, re.IGNORECASE)):
            return None
    elif kind != "MUSIC_VIDEO_TYPE_ATV":
        return None
    track = re.split(r"\s+[-–—]\s+", name)[0].strip()
    artist = str(recording.get("artist") or "").split(" / ")[0].strip()
    return {"track": track, "artists": [artist] if artist else []} if track else None


def retrieve_reference_sources(media_path, title, metadata, duration, output_dir):
    """Name the song from the plan and the video's own credit, then search all sources together."""
    from karoki.lyric_search import request_search_plan, retrieve_plan_references, retrieve_query_references
    from karoki import lyrics

    if _checked_instrumental(metadata):
        return retrieve_rule_reference_sources(media_path, title, metadata, duration, output_dir)
    empty = {"plan": None, "candidates": [], "warnings": []}
    early = ThreadPoolExecutor(max_workers=2, thread_name_prefix="lyric-early-publisher")
    marumaru = furigana = None
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="lyric-search-plan") as executor:
        plan = executor.submit(request_search_plan, title, deepcopy(metadata))
        recording = executor.submit(retrieve_recording_references, title, deepcopy(metadata), duration, output_dir)
        plan = plan.result()
        planned = plan.get("status") == "ok" and bool(plan.get("candidates"))
        names = [title, str(metadata.get("artist") or "")] + ([
            name for query in plan["candidates"] for name in [query["track"], *query["artists"]]] if planned else [])
        if planned and re.search(r"[\u3040-\u30ff]", "".join(names)):
            # Japanese publisher lookups need only the plan's song identity, so they overlap the lyric searches.
            from karoki.furigana_sources import fetch_furigana_pages
            from karoki.marumaru import retrieve_marumaru_reference
            identity = plan_identity_metadata(metadata, plan)
            furigana = early.submit(fetch_furigana_pages, title, deepcopy(identity))
            if (media_path is None or Path(media_path).is_file()):
                marumaru = early.submit(retrieve_marumaru_reference, title, deepcopy(identity), duration, output_dir)
        # The plan's searches start now; YouTube Music's own credit joins them if it names another song.
        search = (executor.submit(retrieve_plan_references, plan, title, deepcopy(metadata), duration, output_dir)
                  if planned else None)
        # When inference is unavailable, retain the original three-source overlap.
        library = (executor.submit(lyrics.retrieve_lrclib, title, deepcopy(metadata), duration, output_dir)
                   if not planned else None)
        recording = recording.result()
        if library is not None:
            library, library_warnings = library.result()
            initial = (recording["music"] + library, recording["subtitles"],
                       [*library_warnings, *recording["music_warnings"], *recording["subtitle_warnings"]])
        else:
            library, library_warnings, initial = [], [], None
        try:
            model = search.result() if search else empty | {"plan": plan}
        except Exception:
            model = empty | {"plan": plan}
    official = youtube_music_identity(title, output_dir)
    named = {lyrics.normalize_text(query["track"]) for query in plan.get("candidates", [])[:3]} if planned else set()
    if official and lyrics.normalize_text(official["track"]) not in named:
        try:
            extra, messages = retrieve_query_references(
                [official], title, deepcopy(metadata), duration, Path(output_dir) / "model-search",
                {"provider": "youtube_music"}, first_index=3)
            model = model | {"candidates": model["candidates"] + extra, "warnings": model["warnings"] + messages}
        except Exception:
            pass
    active = planned or official is not None
    try:
        if not active or not (model["candidates"] or recording["music"] or recording["subtitles"]):
            if marumaru is not None:
                # The rule lookup writes the same marumaru files with other metadata.
                wait([marumaru])
            result = retrieve_rule_reference_sources(media_path, title, metadata, duration, output_dir,
                                                     recording_references=recording, initial_references=initial)
        else:
            # Without a plan, the title-rule LRCLIB texts have already arrived; they can carry an
            # artist match and a timed guide that the official-name query discards.
            library = recording["music"] + model["candidates"] + library
            subtitles = recording["subtitles"]
            warnings = [*model["warnings"], *library_warnings, *recording["music_warnings"],
                        *recording["subtitle_warnings"]]
            identity = plan_identity_metadata(metadata, plan if planned else {
                "status": "ok", "candidates": [official], "attempts": 0})
            # KuGou and the catalogues were searched in the same round as LRCLIB.
            result = _finish_reference_sources(media_path, title, identity, duration, output_dir,
                                               library, subtitles, library + subtitles, warnings, True, True,
                                               marumaru=marumaru)
            result.update(model_primary=True, rules_fallback_searched=False)
        result.update(model_search_plan=model["plan"], recording_references=recording)
        if furigana is not None:
            try:
                result["furigana_pages"] = furigana.result()
            except Exception:
                pass  # prepare_lyrics then fetches the pages itself, as before
    finally:
        early.shutdown(wait=False, cancel_futures=True)
    return result
