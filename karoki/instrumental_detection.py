from __future__ import annotations
import re
from karoki.job_versions import CHECK_POLICY as CHECK_POLICY
_SINGING_TITLE = re.compile(
    r"歌ってみ(?:た|ました)(?!\s*(?:用|向け))|歌い(?:ました|ます)|歌った|弾き語り|翻唱|"
    r"\b(?:vocal|singing)\s+cover\b|\b(?:sang|sung)\b", re.I)
_COVER_TITLE = re.compile(r"\bcover\b|カバー", re.I)
_INSTRUMENT_PERFORMANCE = re.compile(
    r"弾いてみ(?:た|ました)|吹いてみ(?:た|ました)|演奏してみ(?:た|ました)|"
    r"\b(?:piano|guitar|violin|cello|flute|sax(?:ophone)?)\s+(?:solo|cover)\b", re.I)
_NONVOCAL_TITLE = re.compile(
    r"\binstrumental\b|\boff[ -]?vocal\b|\b(?:no|without)\s+vocals?\b|"
    r"纯音乐|純音[楽樂]|无人声|無人聲", re.I)


def vocal_performance_title(title: str) -> bool:
    """Affirmative singing outweighs a backing-track mention in a title."""
    return bool(_SINGING_TITLE.search(title) or (_COVER_TITLE.search(title)
                and not _NONVOCAL_TITLE.search(title) and not _INSTRUMENT_PERFORMANCE.search(title)))


def instrumental_performance_title(title: str) -> bool:
    """An instrument cover is not evidence of a vocal cover."""
    return bool(_INSTRUMENT_PERFORMANCE.search(title)) and not vocal_performance_title(title)


def instrumental_hint(metadata: dict) -> dict:
    """A title is a search hint, never proof that voices are absent."""
    title = str(metadata.get("title") or "").strip()
    if vocal_performance_title(title):
        return {"hinted": False, "reasons": [], "title_is_only_a_hint": True}
    hints = []
    if metadata.get("is_instrumental") is True or metadata.get("instrumental") is True:
        hints.append("provider_instrumental_flag")
    marker = re.compile(r"\binstrumental\b|\bkaraoke\b|\boff[ -]?vocal\b|伴奏(?:版)?|纯音乐|純音楽|カラオケ", re.I)
    unaccompanied = re.search(r"(?:无|無)\s*伴奏|\bacappella\b|\ba[\s-]+cappella\b", title, re.I)
    remaining = marker.sub("", title)
    # A song can itself be named "Instrumental" or "伴奏". Require actual
    # other title text; free-text descriptions do not grant automatic trust.
    # Unaccompanied singing contains vocals. Its title does not establish an
    # instrumental hint; explicit provider flags retain their own semantics.
    if not unaccompanied and re.sub(r"[\W_]", "", remaining) and marker.search(title):
        hints.append("title_marker")
    if not unaccompanied and instrumental_performance_title(title):
        hints.append("instrument_performance")
    return {"hinted": bool(hints), "reasons": hints, "title_is_only_a_hint": True}
