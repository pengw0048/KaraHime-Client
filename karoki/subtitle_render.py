"""Render one styled subtitle in the resident presentation worker."""

from pathlib import Path


def render_styled_subtitles(document, backend, mode, target, settings, viewport_size, interface_language="zh"):
    from karoki.lyrics import end_of_lyrics_cue

    result = document.get("alternatives", {}).get(backend, document) if backend != "auto" else document
    target = Path(target)
    temporary = target.with_suffix(".partial.ass")
    cue = result.get("end_of_lyrics_cue") or end_of_lyrics_cue(document | result | {
        "acoustic_assessment": result.get("metrics") or result.get("acoustic_assessment")})
    metrics = result.get("metrics") or result.get("acoustic_assessment") or {}
    if backend == "auto" and not metrics:
        metrics = document.get("alternatives", {}).get(document.get("chosen_backend"), {}).get("metrics") or {}
    provisional = result.get("status") != "verified" and not metrics.get("acoustic_support_passed")
    if document.get("language") == "ja":
        from karoki.japanese_render import render_variant
        render_variant(result["lines"], mode, temporary, provisional, style=settings,
                       ending_cue=cue, viewport_size=viewport_size, interface_language=interface_language,
                       readings=document.get("readings") if result is document else None)
    else:
        from karoki.karaoke import write_ass
        write_ass(result["lines"], temporary, provisional, review_sweep=True, style=settings,
                  ending_cue=cue, viewport_size=viewport_size, language=document.get("language"),
                  interface_language=interface_language)
    temporary.replace(target)
    return str(target)
