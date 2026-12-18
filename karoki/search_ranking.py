"""Merge real source candidates in the sources' own order and move unusable rows down."""

from __future__ import annotations

from functools import lru_cache, reduce
from itertools import groupby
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


@lru_cache(maxsize=1)
def _normalizer():
    try:
        from opencc import OpenCC
        return OpenCC("t2s")
    except ImportError:
        return None


def normalized(text: str) -> str:
    text = unicodedata.normalize("NFC", "".join(char for char in unicodedata.normalize("NFKD", str(text or ""))
                                                 if not "\u0300" <= char <= "\u036f")).casefold()
    converter = _normalizer()
    if converter:
        text = converter.convert(text)
    return " ".join(re.findall(r"[\w]+", text, re.UNICODE))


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


def _lexical(query: str, title: str, performer: str = "", credits: str = "") -> float:
    query = normalized(_ACCOMPANIMENT.sub(" ", query))
    title = normalized(title)
    if not query: return 0.0
    if len(query) > 1 and ((" " + query + " ") in (" " + title + " ") or (not query.isascii() and query in title)):
        return 1.0
    tokens = query.split()

    def found(token, text):
        if len(token) == 1 and not token.isascii():
            # A one-kanji song name must be a separate title, not part of another name.
            return bool(re.search(rf"(?<!\w){re.escape(token)}(?!\w)", text))
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", text)) if token.isascii() else token in text

    # A catalogue performer written only in another script ("Jay Chou" for 周杰伦)
    # can neither confirm nor refute a missing query word in this script. Once the
    # query already names that performer, a missing word is the song and counts.
    performer = normalized(performer)
    scripts = {char.isascii() for char in performer.replace(" ", "")}
    if any(found(token, performer) for token in tokens): scripts = set()
    # A credit the query names (channel, catalogue artist) can stand in for the performer's words,
    # never for the song: it counts once another query word is in the title, or the query is only that name.
    credits = normalized(credits)
    credited = {token for token in tokens if credits and found(token, credits)}
    if not (credited >= set(tokens) or any(found(token, title) for token in tokens if token not in credited)):
        credited = set()
    hits = neutral = 0
    for token in tokens:
        hit = found(token, title) or token in credited
        hits += hit
        # A version word or number ("live", "2004") names the recording, never the performer.
        neutral += (not hit and len(scripts) == 1 and token.isascii() not in scripts
                    and not token.isdigit() and version_kind(token) == "other")
    return hits / (len(tokens) - neutral) if hits else 0.0


def _segmented(query: str, texts) -> str:
    """Split unspaced CJK query words ("周杰伦晴天") where the candidates write the same words apart."""
    titles = [set(normalized(text).split()) for text in texts]
    words = set().union(*titles)
    parts = []
    for token in query.split():
        # A lone character in an unrelated title is no evidence ("晴天" is not "晴" + "天"): a split
        # with one-character pieces needs one candidate writing all its pieces, else only longer ones split.
        for shortest in (1, 2):
            # cover[end]: the fewest known words spelling token[:end], never the whole token itself.
            cover = [[]] + [None] * len(token)
            for end in range(1, len(token) + 1):
                for start in range(end - shortest + 1):
                    piece = token[start:end]
                    if (cover[start] is not None and piece != token and piece in words
                            # Never split inside a Latin word or number.
                            and not (start and token[start - 1].isascii() and token[start].isascii())
                            and (cover[end] is None or len(cover[start]) + 1 < len(cover[end]))):
                        cover[end] = cover[start] + [piece]
            if not cover[-1] or min(map(len, cover[-1])) > 1 or any(set(cover[-1]) <= title for title in titles):
                break
        parts += cover[-1] if cover[-1] and not token.isascii() else [token]
    return " ".join(parts)


def _artist_text(item: dict) -> str:
    """Catalogue performers are separate from a video's upload channel."""
    artist = item.get("artist")
    if isinstance(artist, str) and artist.strip():
        return artist.strip()
    if item.get("media_kind") == "audio" or item.get("music_video_type") == "MUSIC_VIDEO_TYPE_OMV":
        return " / ".join(artist["name"] for artist in item.get("artists") or []
                          if isinstance(artist, dict) and isinstance(artist.get("name"), str))
    return ""


_CHANNEL_LABEL = re.compile(r"音[乐樂]台?|[频頻]道|官方(?:[频頻]道)?|music|channel|official|tv|台")
_CHANNEL_SUFFIX = re.compile(r"(?:\s*official)?(?:\s*youtube)?\s*(?:channel|vevo)$|\s*official$")


def _named_credits(query: str, item: dict) -> str:
    """The upload channel and catalogue performers that the normalized query itself names."""
    named = []
    # "Taylor Swift - Topic", "Ayase / YOASOBI" and "milet Official YouTube Channel" name their performers.
    names = re.split(r"\s+-\s+|[/,、&]", item.get("uploader") or "") + re.split(r"[/,、&]", _artist_text(item))
    for name in names:
        pieces = []
        for word in _CHANNEL_SUFFIX.sub("", normalized(name)).split():
            runs = ["".join(chars) for _, chars in groupby(word, key=str.isascii)]
            # "Mayday五月天" writes one name twice; "Lemon音乐" is a name plus a label and stays whole.
            pieces += [word] if any(_CHANNEL_LABEL.fullmatch(run) for run in runs) else runs
        # "周杰倫 Jay Chou" writes one name in two scripts; either writing names it.
        for _, words in groupby(pieces, key=str.isascii):
            words = " ".join(words)
            if len(words) > 1 and (f" {words} " in f" {query} " if words.isascii() else words in query):
                named.append(words)
    return " ".join(named)


# Pipeline.SEARCH_SOURCES order; ranking runs in its own process without importing the pipeline.
SOURCES = ("youtube", "bilibili", "youtube_music")


def rerank_results(query: str, providers: dict, kind: str = "song") -> dict:
    """Interleave each source's own order, then move wrong songs, tutorials and long shows down."""
    started = time.monotonic()
    # Pipeline.search has already filtered and deduplicated the rows.
    results = [item for group in providers.values() for item in group["results"]]
    instrumental = kind == "instrumental"
    # Interleave the sources by position, the query that asks for this kind (typed song or
    # accompaniment) first; a recording several sources returned takes its best place.
    primary = "extra" if instrumental else "main"
    ordered = sorted(results, key=lambda item: min((origin != primary, position, SOURCES.index(provider))
                                                   for origin, provider, position in item["source_slots"]))
    query_normalized = normalized(_ACCOMPANIMENT.sub(" ", query))
    texts = [f"{item.get('title') or ''} {item.get('uploader') or ''} {_artist_text(item)}" for item in ordered]
    lexical_query = _segmented(query_normalized, texts) if ordered else ""
    query_tokens = query_normalized.split()
    # version_kind reads NFKC text, so query words are removed from the same full-width-folded title.
    query_words = set(re.findall(r"[a-z0-9']+", unicodedata.normalize("NFKC", query).casefold()))
    query_runs = re.findall(r"[\u3040-\u30ff\u3400-\u9fff]{2,}", unicodedata.normalize("NFKC", query))
    minimum_lexical = .8 if len(query_tokens) >= 2 and all(token.isascii() for token in query_tokens) else .4
    tiered = []
    for item in ordered:
        title = str(item.get("title") or "")
        # A channel name is no evidence of the song ("Lemon Music" uploading another song for "Lemon").
        credits = _named_credits(query_normalized, item)
        lexical = max(_lexical(text, title, _artist_text(item), credits) for text in (query, lexical_query))
        match = lexical >= minimum_lexical
        # Words the singer typed are part of the requested song ("Cover Me Up", "Live Forever"), not version tags.
        marked = version_kind(re.sub(r"[A-Za-z0-9']+", lambda word: " " if word[0].casefold() in query_words else word[0],
                                     reduce(lambda text, run: text.replace(run, " "), query_runs,
                                            unicodedata.normalize("NFKC", title))))
        version = ("original" if marked in ("other", "original") and (item.get("media_kind") == "audio"
                   or item.get("music_video_type") == "MUSIC_VIDEO_TYPE_OMV") else marked)
        duration = item.get("duration_ms")
        unusable = version in ("tutorial", "commentary", "collection") or (
            isinstance(duration, (int, float)) and duration > 1_200_000)
        # Wrong songs last, then unusable videos; accompaniments first when asked for; a title naming
        # every query word before one naming only some ("周杰伦 七里香" for "周杰伦 晴天"). Source
        # order, including which query a row came from, decides only within a tier.
        tier = (not match, unusable, instrumental and version != "instrumental", lexical < 1)
        tiered.append((tier, {**item, "version_kind": version, "relevance_match": match}))
    # A stable sort keeps the sources' interleaved order inside each tier.
    tiered.sort(key=lambda entry: entry[0])
    return {"results": [item for _, item in tiered], "ranking": {
        "method": "source_order", "candidate_count": len(results),
        "elapsed_ms": round((time.monotonic() - started) * 1000, 2)}}
