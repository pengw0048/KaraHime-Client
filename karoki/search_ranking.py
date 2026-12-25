"""Interleave platform rankings and put likely backing tracks last."""

from __future__ import annotations

from functools import reduce
import re
import time
import unicodedata

_ACCOMPANIMENT = re.compile(
    r"(?<![无無])伴奏|无人声|無人聲|卡拉\s*OK|カラオケ|オフボーカル|"
    r"(?<![a-z])(?:off[ -]?vocals?|no\s+vocals?|instrumental|karaoke)(?![a-z])", re.I)
_INSTRUMENTAL_TITLE = re.compile(r"纯音乐|純音樂|器乐曲|器樂曲|二胡奏者|(?:钢琴|鋼琴|大提琴|小提琴)曲|\b(?:piano|cello|violin)\s+(?:solo|instrumental)\b", re.I)
_COLLECTION = re.compile(r"全场|全場|全集|整张|整張|整专辑|整專輯|原卡专辑|原卡專輯|合集|直播录像|直播錄像|full\s*(?:album|concert|musical|show)|complete\s*(?:album|musical)|livestream|live\s*stream", re.I)
_PREVIEW = re.compile(r"预告|預告|试听|試聽|片段|teaser|trailer|preview|short\s*version|digest|ダイジェスト", re.I)
# English markers may touch CJK text, but must not match inside English words.
_COVER = re.compile(r"翻唱|(?<![a-z])cover(?![a-z])|カバー|歌ってみ(?:た|ました)(?!\s*(?:用|向け))", re.I)
_LIVE = re.compile(r"现场|現場|演唱会|演唱會|(?<![a-z])(?:[23]d)?live(?![a-z]|2d)|ライブ", re.I)
_OFFICIAL = re.compile(r"官方|(?<![a-z])official(?![a-z])", re.I)
_MV = re.compile(r"(?<![a-z])MV(?![a-z])|music\s*video|lyrics?\s*video|" + _OFFICIAL.pattern + r"|原唱|original\s*(?:broadway\s*)?cast\s*recording", re.I)
_TUTORIAL = re.compile(r"鼓[谱譜]|(?:drum|piano|guitar)[ -]?(?:sheet|tabs?|tutorial|playthrough)|tutorial|教程|教[学學]|学唱歌|學唱歌|零(?:基础|基礎)[^|\n]{0,24}(?:学|學|唱)|lesson|レッスン|楽譜|樂譜", re.I)
_COMMENTARY = re.compile(r"纪录片|紀錄片|\bdocumentary\b|(?:歌曲|民歌|老歌).{0,40}(?:前世|起源|来历|來歷)|(?:解读|解讀|讲述|講述).{0,20}(?:歌曲|民歌)", re.I)


def version_kind(title: str) -> str:
    # Full-width labels ("【ＭＶ】", "ｃｏｖｅｒ") are the same marks as their ASCII forms.
    title = unicodedata.normalize("NFKC", title)
    if _COLLECTION.search(title): return "collection"
    if _TUTORIAL.search(title): return "tutorial"
    if _COMMENTARY.search(title): return "commentary"
    from karoki.instrumental_detection import instrumental_performance_title, vocal_performance_title
    vocals = vocal_performance_title(title)
    if vocals and _COVER.search(title): return "cover"
    if not vocals and (instrumental_performance_title(title) or _ACCOMPANIMENT.search(title)
                       or _INSTRUMENTAL_TITLE.search(title)): return "instrumental"
    if _PREVIEW.search(title): return "preview"
    if _COVER.search(title): return "cover"
    if _LIVE.search(title): return "live"
    if _MV.search(title): return "original"
    return "other"


SOURCES = ("youtube", "bilibili", "youtube_music")


def rerank_results(query: str, providers: dict) -> dict:
    """Preserve the best source position of each deduplicated recording."""
    started = time.monotonic()
    # Pipeline.search has already filtered and deduplicated the rows.
    results = [item for group in providers.values() for item in group["results"]]
    # version_kind reads NFKC text, so query words are removed from the same full-width-folded title.
    query_words = set(re.findall(r"[a-z0-9']+", unicodedata.normalize("NFKC", query).casefold()))
    query_runs = re.findall(r"[\u3040-\u30ff\u3400-\u9fff]{2,}", unicodedata.normalize("NFKC", query))
    ranked = []
    for item in results:
        title = str(item.get("title") or "")
        # Words the singer typed are part of the requested song ("Cover Me Up", "Live Forever"), not version tags.
        marked = version_kind(re.sub(r"[A-Za-z0-9']+", lambda word: " " if word[0].casefold() in query_words else word[0],
                                     reduce(lambda text, run: text.replace(run, " "), query_runs,
                                            unicodedata.normalize("NFKC", title))))
        version = ("original" if marked in ("other", "original") and (item.get("media_kind") == "audio"
                   or item.get("music_video_type") == "MUSIC_VIDEO_TYPE_OMV") else marked)
        backing = version == "instrumental" or bool(item.get("instrumental_hint"))
        position = min((rank, SOURCES.index(provider)) for _, provider, rank in item["source_slots"])
        ranked.append(((backing, position), {**item, "version_kind": version}))
    ranked.sort(key=lambda entry: entry[0])
    return {"results": [item for _, item in ranked], "ranking": {
        "method": "source_order", "candidate_count": len(results),
        "elapsed_ms": round((time.monotonic() - started) * 1000, 2)}}
