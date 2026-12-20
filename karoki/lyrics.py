from __future__ import annotations
import base64
import html
import json
import math
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
import threading
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from uuid import uuid4
from scripts.probe_sources import public_error
from karoki.lyric_catalogues import retrieve_catalogue_references as retrieve_catalogue_references  # lyric_prefetch calls it through this module
_ARTIST_LOOKUP_LOCK = threading.Lock()
USER_AGENT = "Karoki/0.1 (local karaoke lyric verification)"
REFERENCE_RETRIEVAL_VERSION = "reference-retrieval-v22"
MAX_LYRIC_LINE_CHARS = 2048
LRCLIB_MAX_RESPONSE_BYTES = 2_000_000
NATIVE_SUBTITLE_LANGUAGES = "en.*,fr.*,ja.*,zh.*,yue.*"
INDEPENDENT_LYRIC_KINDS = frozenset({"provider_subtitle", "lrclib_lrc", "lrclib_plain", "kugou_lrc", "publisher_plain",
                                   "catalogue_plain", "youtube_music_lrc", "youtube_music_plain"})


def retrieve_youtube_music(title: str, metadata: dict, duration: float,
                           output_dir: Path) -> tuple[list[dict], list[str]]:
    """Load client-only network dependencies only when retrieving lyrics."""
    from karoki.lyric_youtube_music import retrieve_youtube_music as retrieve
    return retrieve(title, metadata, duration, output_dir)


def has_reference_text(document: dict) -> bool:
    """Display text requires independent provenance, regardless of status or policy markers."""
    if not isinstance(document, dict) or not isinstance(document.get("source"), dict):
        return False
    if document["source"].get("kind") not in INDEPENDENT_LYRIC_KINDS:
        return False
    lines = document.get("lines")
    return isinstance(lines, list) and any(isinstance(line, dict) and isinstance(line.get("text"), str)
                                         and any(char.isalnum() for char in line["text"]) for line in lines)


@lru_cache(maxsize=1)
def _chinese_converter():
    try:
        from opencc import OpenCC
        return OpenCC("t2s")
    except ImportError:
        return None


def normalize_text(text: str) -> str:
    # Latin diacritics fold away (é -> e); kana voicing marks are outside this range and stay.
    text = unicodedata.normalize("NFC", "".join(
        char for char in unicodedata.normalize("NFKD", text) if not "\u0300" <= char <= "\u036f")).casefold()
    converter = _chinese_converter()
    if converter is not None:
        text = converter.convert(text)
    return "".join(char for char in text if char.isalnum())


def _save_json(path: Path, value: dict | list) -> None:
    temporary = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def reference_miss_needs_retry(document: dict) -> bool:
    """Retry a miss caused by a failed lyric service, and an older miss once new sources are available."""
    if not (document.get("status") == "unavailable" and not document.get("lines")):
        return False
    reason = document.get("availability_reason")
    return reason == "unavailable_service" or (
        reason == "no_reference_source" and document.get("reference_retrieval_version") != REFERENCE_RETRIEVAL_VERSION)


def parse_lrc(text: str, duration_seconds: float) -> list[dict]:
    events = []
    for raw in text.splitlines():
        if len(raw) > MAX_LYRIC_LINE_CHARS:
            continue
        stamps = re.findall(r"\[(\d+):(\d{2})(?:[.:](\d{1,3}))?\]", raw)
        body = re.sub(r"\[\d+:\d{2}(?:[.:]\d{1,3})?\]", "", raw).strip()
        # Enhanced LRC word stamps are timing hints, not sung text. They can sit
        # inside a CJK run or a word, so only the source's own spaces separate words.
        body = " ".join(re.sub(r"<\d+:\d{2}(?:[.:]\d{1,3})?>", "", body).split())
        for minutes, seconds, fraction in stamps:
            start = (int(minutes) * 60 + int(seconds)) * 1000
            start += round(float("0." + (fraction or "0")) * 1000)
            if 0 <= start < duration_seconds * 1000:
                events.append((start, body))
    events.sort(key=lambda item: item[0])
    lines = []
    later_start = group_start = None
    duration_ms = round(duration_seconds * 1000)
    for start, body in reversed(events):
        # Empty events still end the preceding group, even though they produce no line.
        if start != group_start:
            later_start, group_start = group_start, start
        end = min(later_start if later_start is not None else start + 6000, duration_ms)
        if body and end > start:
            lines.append({"start_ms": start, "end_ms": end, "text": body, "timing_source": "lrclib_lrc"})
    return lines[::-1]
_VTT_CLASS_SPAN = re.compile(r"<c\.([^>]+)>(.*?)</c>", re.DOTALL)
_INLINE_KANA_READING = re.compile(r"([\u3400-\u9fff々]+)[(（]([ぁ-ゖ]+)[)）]")


def _highlight_prefix(raw):
    for style, span in _VTT_CLASS_SPAN.findall(raw):
        text = html.unescape(re.sub(r"<[^>]*>", "", span)).replace("\u200b", "").lstrip()
        if text:
            return style, text
    return None


def _caption_readings(line):
    """Retain attached kana glosses as ruby on a karaoke redraw."""
    text, readings, pieces, cursor, removed = line["text"], [], [], 0, 0
    for match in _INLINE_KANA_READING.finditer(text):
        left = match.start() - removed
        pieces.append(text[cursor:match.end(1)])
        readings.append({"char_start": left, "char_end": left + len(match[1]), "surface": match[1],
                         "reading_hiragana": match[2], "source": "provider_subtitle"})
        cursor = match.end()
        removed += match.end() - match.end(1)
    return line | {"text": "".join([*pieces, text[cursor:]]), "furigana": readings} if readings else line


def parse_subtitles(text: str, duration_seconds: float) -> list[dict]:
    def stamp(value: str) -> int:
        parts = value.replace(",", ".").split(":")
        seconds = float(parts[-1]) + int(parts[-2]) * 60
        if len(parts) == 3:
            seconds += int(parts[0]) * 3600
        return round(seconds * 1000)

    cues, seen = [], set()
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        rows = block.splitlines()
        for index, row in enumerate(rows):
            if len(row) > MAX_LYRIC_LINE_CHARS:
                continue
            match = re.search(r"((?:\d{2}:)?\d{2}:\d{2}[.,]\d{3})\s+-->\s+((?:\d{2}:)?\d{2}:\d{2}[.,]\d{3})", row)
            if match is None:
                continue
            raw = "\n".join(rows[index + 1:])
            if len(raw) > MAX_LYRIC_LINE_CHARS:
                break
            styled = "<c." in raw
            body = html.unescape(re.sub(r"<[^>]*>", "", raw))
            if styled:
                body = "\n".join(part.replace("\u200b", "").strip() for part in body.splitlines())
            body = body.strip()
            start, end = stamp(match[1]), min(stamp(match[2]), round(duration_seconds * 1000))
            lane = row[match.end():].strip()
            key = (start, end, body, lane)
            if body and 0 <= start < end and key not in seen:
                seen.add(key)
                cues.append((start, end, body, lane, _highlight_prefix(raw) if styled else None))
            break

    # A redraw advances the same highlighted prefix without changing the
    # visible text or its lane. A highlight reset starts a new occurrence.
    lines, active, redrawn = [], {}, set()
    for start, end, body, lane, prefix in sorted(cues, key=lambda cue: cue[0]):
        prior = active.get(lane)
        if prefix and prior:
            index, prior_prefix = prior
            previous = lines[index]
            if (previous["text"] == body and previous["end_ms"] == start and prefix[0] == prior_prefix[0]
                    and len(prefix[1]) > len(prior_prefix[1]) and prefix[1].startswith(prior_prefix[1])):
                previous["end_ms"] = end
                active[lane] = (index, prefix)
                redrawn.add(index)
                continue
        active[lane] = (len(lines), prefix) if prefix else None
        lines.append({"start_ms": start, "end_ms": end, "text": body, "timing_source": "provider_subtitle"})
    return [_caption_readings(line) if index in redrawn else line for index, line in enumerate(lines)]


def _named_title(title):
    from karoki.furigana_sources import _credited_lyric_title
    credited = _credited_lyric_title(str(title))
    if credited:
        return credited[1], credited[0]
    cleaned = re.sub(r"^(?:(?:【[^】]*】|\[[^]]*\])\s*)+", "", str(title)).strip()
    match = re.match(r"([\u3040-\u30ff\u3400-\u9fff·]{2,24})(?:\s*[（(][^）)]*[）)])?\s*《([^》]+)》", cleaned)
    if match and match[1] not in ("电影", "電影", "电视剧", "電視劇", "动画", "動畫", "这才是", "這才是"):
        return match[1], match[2].strip()
    return None


def _metadata_lyric_artist(metadata: dict) -> str | None:
    artist = metadata.get("artist") or metadata.get("creator")
    if isinstance(artist, str) and artist.strip():
        return artist.strip()
    topic = re.fullmatch(r"(.+?)\s+-\s+Topic", str(metadata.get("uploader") or ""), re.IGNORECASE)
    if topic:
        return topic[1].strip()
    return None


def lyric_artist(metadata: dict) -> str | None:
    artist = _metadata_lyric_artist(metadata)
    if artist:
        return artist
    named = _named_title(metadata.get("title", ""))
    if named:
        return named[0]
    from karoki.furigana_sources import selected_lyric_identity
    return selected_lyric_identity(str(metadata.get("title") or ""), metadata)[1] or None


def lyric_queries(title: str, metadata: dict) -> list[str]:
    from karoki.furigana_sources import _lyric_title_heading
    title = _lyric_title_heading(title)
    named = _named_title(title)
    if named:
        artist, track = lyric_artist(metadata) or named[0], metadata.get("track") or metadata.get("track_name") or named[1]
        contexts = [value for value in re.findall(r"《([^》]+)》", title) if normalize_text(value) != normalize_text(track)]
        return list(dict.fromkeys([f"{artist} {track}", track] + [f"{track} {value}" for value in contexts]))[:3]
    from karoki.furigana_sources import (selected_lyric_identity, _literal_lyric_headings, _promotion_lyric_track,
                                        _quoted_lyric_titles, _soundtrack_lyric_identity)
    literal_headings = _literal_lyric_headings(title)
    if literal_headings and not (metadata.get("track") or metadata.get("track_name")):
        return literal_headings[:3]
    selected_track, selected_artist = selected_lyric_identity(title, metadata)
    if _promotion_lyric_track(title) or (selected_track and re.match(r"^\s*《", title)
                                       and not selected_artist):
        return list(dict.fromkeys([f"{selected_artist} {selected_track}".strip(), selected_track]))
    if selected_track and not selected_artist and _quoted_lyric_titles(title):
        return [selected_track]
    if (selected_track and not selected_artist and re.search(r"(?i)\b(?:OP|ED)\s*\d*\s*-", title)):
        # An anime heading describes the work; OP/ED identifies a role, not
        # the song's artist. Search the song after that role separator first.
        return [selected_track]
    if selected_artist and selected_track and (" - " not in title or _soundtrack_lyric_identity(title)):
        contexts = [value for value in re.findall(r"《([^》]+)》", title)
                    if normalize_text(value) != normalize_text(selected_track)]
        return list(dict.fromkeys([f"{selected_artist} {selected_track}", selected_track] +
                                  [f"{selected_track} {value}" for value in contexts]))[:3]
    cleaned = re.sub(r"\([^)]*\)|（[^）]*）|\[[^]]*\]|［[^］]*］", "", title)
    cleaned = re.sub(r"(?i)\bofficial\b|\bmusic\s+video\b|\blyrics?\b|\bmv\b|\b4k\b|\bhd\b", "", cleaned).strip(" -")
    queries = []
    track = metadata.get("track") or metadata.get("track_name")
    artist = lyric_artist(metadata)
    if track:
        queries.append(f"{artist or ''} {track}".strip())
    elif artist and cleaned:
        queries.append(cleaned if normalize_text(cleaned).startswith(normalize_text(artist)) else f"{artist} {cleaned}")
    for bracket in re.findall(r"[【「『]([^】」』]+)[】」』]", title):
        if re.search(r"(?i)字幕|4K|HD|live|official", bracket):
            continue
        main_script = re.match(r"[\u3040-\u30ff\u3400-\u9fff]+", bracket)
        queries.append(main_script[0] if main_script else bracket)
    queries.append(cleaned)
    if " - " in cleaned:
        queries.append(cleaned.split(" - ", 1)[1].strip())
    elif artist:
        context = re.search(r"《([^》]+)》", title)
        if context:
            queries.append(f"{cleaned} {context[1]}")
    return list(dict.fromkeys(query for query in queries if query))[:3]


def _unsupported_lrc_offset(text):
    for raw in re.findall(r"(?i)\[offset:([^]]*)\]", text):
        try:
            if int(raw.strip()) != 0:
                return True
        except ValueError:
            return True
    return False


def _track_aliases(track: str) -> set[str]:
    """Keep explicit original/translated titles, without fuzzy identity matches."""
    from karoki.furigana_sources import lyric_title_variants
    return {normalize_text(value) for value in lyric_title_variants(track)} - {""}


def _reference_track_names(title: str, metadata: dict) -> list[str]:
    from karoki.furigana_sources import lyric_title_candidates
    verified_metadata = metadata.get("metadata") if isinstance(metadata.get("metadata"), dict) else {}
    titles = [title, str(metadata.get("title") or ""), str(verified_metadata.get("title") or "")]
    names = [str(metadata.get("track") or metadata.get("track_name") or "")]
    for value in titles:
        if value:
            names.extend(lyric_title_candidates(value, metadata))
    # A title side that equals a known performer is a credit, not a song (unless the song is self-titled).
    from karoki.furigana_sources import selected_lyric_identity
    performers = {normalize_text(value) for value in (_metadata_lyric_artist(metadata), metadata.get("uploader"))
                  if isinstance(value, str)} - {""}
    track = normalize_text(selected_lyric_identity(title, metadata)[0])
    def credit(name):
        sides = {normalize_text(side) for side in re.split(r"\s+[-–—]\s+", name)}
        return bool(sides & performers) and track not in (sides & performers)
    return list(dict.fromkeys(name for name in names if name and not credit(name)))


def _bound_video_title(metadata: dict) -> str:
    verified = metadata.get("metadata")
    if (isinstance(verified, dict) and verified.get("identity_check") == "PASS"
            and metadata.get("video_id") and verified.get("id") == metadata["video_id"]):
        return str(verified.get("title") or "")
    return ""


def _explicit_cover(title: str, metadata: dict) -> bool:
    titles = [title, str(metadata.get("title") or ""), _bound_video_title(metadata)]
    return any(re.search(r"(?i)[(\[（【][^)\]）】]*\bcover\b[^)\]）】]*[)\]）】]"
                         r"|\s[-–—]\s+(?:\w+\s+)?cover\s*$|\bcover\s+by\b|歌ってみた|カバー|翻唱", value) for value in titles)
_BRACKETED = re.compile(r"[(（\[【][^()（）\[\]【】]*[)）\]】]")


def _catalogue_heading(text: str, track: str) -> bool:
    """Whether a line reads "Title (notes) - Credit" in either order; the credited side is not checked."""
    def base(value):
        while (stripped := _BRACKETED.sub(" ", value)) != value:
            value = stripped
        return normalize_text(value)
    title, sides = base(track), re.split(r"\s+[-–—]\s+", text)
    return bool(title) and len(sides) == 2 and title in {base(side) for side in sides}


def _strip_lyric_credits(lines: list[dict], track: str, artist: str) -> list[dict]:
    """Remove explicit source credits, never ASR-derived or guessed lyric words."""
    lines = [line for line in lines if len(line["text"]) <= MAX_LYRIC_LINE_CHARS]
    credit = re.compile(r"(?i)^\s*[(（]?\s*(?:(?:作词|作詞|作曲|编曲|編曲|演唱|词|詞|曲|歌手"
                        r"|制作人|人声(?:录音[棚师])?|木吉他|电吉他|架子鼓|乐队|乐器录音[棚师]|混音师|母带制作|出品)"
                        r"(?:\s+(?:lyricist|composer|arranger|producer|vocal artist|acoustic guitar|electric guitar"
                        r"|drums|orchestra|vocal recording (?:studio|engineer)|instrumental recording (?:studio|engineer)"
                        r"|mixing engineer|mastering engineer|produced by))?\s*[:：∶]"
                        r"|(?:lyrics? by|music by|synced by)\s+"
                        r"|(?:(?:lyrics?|music|words|written|composed|arranged|produced|mixed|mastered|recorded|engineered"
                        r"|programmed)\s+(?:by|at)|(?:[a-z]+\s+)?(?:producer|engineer|assistant|arranger|composer|lyricist))\s*[:：∶])")
    # Without an artist a header is just the title, which is often the first sung line.
    headers = ({normalize_text(f"{artist} {track}"), normalize_text(f"{track} {artist}")}
               if normalize_text(artist) else set()) - {""}
    presentation = re.compile(r"(?i)[(（]\s*(?:live(?:\s+(?:version|performance))?"
                              r"|[现現][场場](?:演出)?(?:版(?:本)?)?"
                              r"|《[^《》()（）]+》\s*(?:[电電][视視][剧劇]|[电電]影|[动動][画畫]|[游遊][戏戲])?"
                              r"\s*(?:片[头頭尾](?:主[题題])?|主[题題]|插)曲)\s*[)）]")

    # QQ Music heads its text "Title - Artist (Alias)": only a group after the credited artist is an alias.
    alias = re.compile(r"(.*\S)\s*[(（][^()（）]*[)）]\s*")

    def title_header(index, text):
        named = index == 0 and alias.fullmatch(presentation.sub("", text))
        return index < 3 and (normalize_text(text) in headers
                              or normalize_text(presentation.sub("", text)) in headers
                              or bool(named and track.strip() and artist.strip()
                                      and re.search(r"[-–—]", named[1])
                                      and normalize_text(named[1]) == normalize_text(f"{track} {artist}")))

    production = re.compile(r"(?i)^\s*(?:吉他|bass|[贝貝][斯司]|鼓|[弦絃][乐樂](?:[编編][写寫](?:[、/／,，][监監][制製])?|[录錄]音)?"
                            r"|人[声聲](?:[录錄]音(?:[师師]|棚|室)?|[编編][辑輯])|配唱|[合和][声聲](?:[编編][写寫]|演唱)?|和音"
                            r"|混音[、/／,，]母[带帶]|[录錄]音(?:[师師]|棚|室|助理|工程[师師]?)?|混音(?:工程[师師]?)?|母[带帶](?:[处處]理)?(?:工程[师師]?)?"
                            r"|[监監][制製]|(?:制作)?[统統][筹籌]|音[乐樂][总總][监監]|[键鍵][盘盤]"
                            r"|(?:[词詞]|曲|[录錄]音作品(?:及\s*MV)?)?版[权權](?:管理)?方?"
                            r"|(?:[联聯]合|音[乐樂])?出品(?:人|方|[监監][制製])?|[发發]行|sp|op|publisher|特[别別][鸣鳴][谢謝])\s*[:：∶]\s*\S")
    # Catalogue copyright notices (未经著作权人许可 不得翻唱 翻录或使用) are never sung.
    notice = re.compile(r"未[经經].{0,16}?[许許]可.{0,24}?不得.{0,24}?(?:翻唱|翻[录錄]|使用)")
    # Nor is a catalogue's instrumental placeholder (纯音乐，请欣赏) standing in for absent words.
    instrumental = re.compile(r"\s*(?:此歌曲[为為][没沒]有填[词詞]的)?[纯純]音[乐樂][，,、\s]*[请請]您?欣[赏賞][。.!！]?\s*")

    def placeholder(text):
        return notice.search(text) or instrumental.fullmatch(text)
    preamble_end, known_credits, heading = 0, 0, False
    for index, line in enumerate(lines[:32]):
        if title_header(index, line["text"]):
            heading = heading or bool(track.strip() and artist.strip())
        elif credit.match(line["text"]):
            known_credits += 1
        elif (not production.match(line["text"]) and not placeholder(line["text"])
              and not _catalogue_heading(line["text"], track)):
            break
        preamble_end = index + 1
    # A heading credited to other performers is dropped within the leading credit rows but does not anchor production-role removal.
    heading_rows = preamble_end
    if not heading and known_credits < 2:
        preamble_end = 0
    return [line for index, line in enumerate(lines) if not credit.match(line["text"])
            and not placeholder(line["text"]) and not title_header(index, line["text"])
            and not (index < heading_rows and _catalogue_heading(line["text"], track)) and index >= preamble_end]


def _lyric_artist_credit_names(credit: str) -> set[str]:
    return {normalize_text(name) for featured in _artist_credit_names(credit)
            for name in re.split(r"[/、,&＆;；]", featured)} - {""}


def _lyric_artist_credit_matches(selected: str, retrieved: str) -> bool:
    """Require every selected performer when a reference adds credit names."""
    if normalize_text(selected) == normalize_text(retrieved):
        return True
    selected_names = _lyric_artist_credit_names(selected)
    retrieved_names = _lyric_artist_credit_names(retrieved)
    return bool(selected_names) and selected_names <= retrieved_names


def _verified_recording_lyric_identity(title: str, metadata: dict) -> tuple[str, str] | None:
    """Constrain a bound video only when its performer/title order has evidence."""
    verified = metadata.get("metadata")
    if (not isinstance(verified, dict) or verified.get("identity_check") != "PASS"
            or not metadata.get("video_id") or verified.get("id") != metadata["video_id"]):
        return None
    from karoki.furigana_sources import (base_lyric_title, _credited_lyric_title, _quoted_lyric_titles, _soundtrack_lyric_identity,
                                        _lyric_title_heading, _strip_lyric_presentation_suffix, selected_lyric_identity)
    verified_title = str(verified.get("title") or "")
    recording_title = _lyric_title_heading(verified_title)
    # A quoted title can establish its performer when the bound uploader
    # repeats the prefix, even if the search result used a different channel name.
    track, artist = selected_lyric_identity(recording_title, {
        "uploader": verified.get("uploader") or metadata.get("uploader")})
    selected_track, _ = selected_lyric_identity(title, metadata)
    # A presentation suffix such as "Official Video" is not a song or credit.
    # The downloaded title may add performers, but cannot change song identity.
    if not artist or not (_track_aliases(track) & _track_aliases(selected_track)):
        return None
    # Verifying a video's identity does not disambiguate a plain A - B heading.
    # Without independent credit or presentation evidence, retain both literal
    # title interpretations through the ordinary inferred-performer fallback.
    known_artist = _metadata_lyric_artist(metadata)
    uploaders = [verified.get("uploader"), metadata.get("uploader")]
    credit_evidence = (known_artist and _lyric_artist_credit_matches(artist, known_artist)
                       or any(isinstance(uploader, str) and normalize_text(uploader) == normalize_text(artist)
                              for uploader in uploaders))
    # A separate bare catalogue title can corroborate the song side even when
    # its performer credit conflicts with the selected video's explicit credit.
    catalog_evidence = normalize_text(base_lyric_title(title)) == normalize_text(track)
    explicit_identity = (_credited_lyric_title(recording_title) or _soundtrack_lyric_identity(recording_title)
                         or any(_track_aliases(track) & _track_aliases(quoted)
                                for quoted in _quoted_lyric_titles(recording_title)))
    presentation = (_strip_lyric_presentation_suffix(recording_title) != recording_title
                    or re.search(r"[\[【](?:歌[词詞])?字幕[\]】]", verified_title)
                    or re.search(r"(?i)\b(?:official\s+(?:(?:music|lyric)\s+)?(?:video|mv)|hd|4k)\b", recording_title)
                    or re.search(r"(?i)[\[【(（]\s*(?:live(?:\s+(?:at|in|from)\b[^\]】)）]*)?"
                                 r"|现场|現場|ライブ)\s*[\]】)）]", recording_title))
    if not (credit_evidence or catalog_evidence or explicit_identity or presentation):
        return None
    return track, artist


def _bound_music_performance(title: str, metadata: dict) -> bool:
    """Recognize a credited music-show performance on the selected bound video."""
    from karoki.furigana_sources import _credited_lyric_title
    recording_title = _bound_video_title(metadata)
    if not recording_title or not _verified_recording_lyric_identity(title, metadata):
        return False
    return bool(_credited_lyric_title(recording_title) and re.search(
        r"《[^》]+》\s*(?:第\s*\d+\s*期|I\s+AM\s+A\s+SINGER)",
        recording_title.partition("》")[2], re.IGNORECASE))
_ROW_TITLE_SUFFIX = re.compile(
    r"(?i)\s+[-–—]\s+(?:(?:\d{4}\s+)?remaster(?:ed)?(?:\s+\d{4})?(?:\s+version)?|radio\s+edit|single\s+version"
    r"|album\s+version|mono|stereo|edit)\s*$|\s+(?:feat\.?|ft\.|featuring)\s+.+$")


def _reference_identity_match(track: str, artist: str, targets: set[str], artist_names: list[str]) -> dict:
    """Count separate exact metadata fields, never occurrences of a shared token."""
    track = re.sub(r"\([^)]*\)|（[^）]*）|\[[^]]*\]", "", str(track))
    # Catalogue rows append release labels and guests that are not part of the song title.
    track = _ROW_TITLE_SUFFIX.sub("", track)
    matches = {"track": bool(_track_aliases(track) & targets),
               "artist": bool(artist_names) and any(_lyric_artist_credit_matches(name, artist) for name in artist_names)}
    return {"identity_matches": matches, "identity_score": sum(matches.values())}


def _recording_version(text: str, artist: str = "", *, album: bool = False) -> str | None:
    """Read explicit version qualifiers, without treating an artist or title as a tag."""
    text = unicodedata.normalize("NFKC", str(text))
    qualifiers = re.findall(r"[\(\[【]([^\)\]】]+)[\)\]】]", text)
    qualifiers.extend(part for part in re.split(r"\s*[-–—]\s+", text)[1:]
                      if normalize_text(part) != normalize_text(artist))
    if album or re.match(r"(?i)^live\s+(?:at|in|from)\b", text):
        qualifiers.append(text)
    live = any(re.search(r"(?i)^\s*live(?:\s*$|\s+(?:at|in|from|version|edition)\b)"
                         r"|\bconcert\b|演唱[会會]|现场|現場|ライブ|コンサート", value) for value in qualifiers)
    studio = any(re.search(r"(?i)^\s*studio(?:\s+(?:version|recording|album))?\s*$|录音室|錄音室", value)
                 for value in qualifiers)
    if live and studio:
        return None
    if live:
        return "live"
    # A live qualifier takes precedence over a music video's presentation tag.
    if studio or re.search(r"(?i)\bofficial\s+(?:music\s+video|mv)\b", text):
        return "non_live"
    return None


def _selected_recording_version(title: str, metadata: dict) -> dict:
    """Prefer the downloaded title only when it belongs to the selected video."""
    selected_title, source = str(metadata.get("title") or title), "selected_title"
    verified = metadata.get("metadata")
    if (isinstance(verified, dict) and verified.get("identity_check") == "PASS"
            and metadata.get("video_id") and verified.get("id") == metadata["video_id"]
            and verified.get("title")):
        selected_title, source = str(verified["title"]), "verified_video_title"
    artist = lyric_artist(metadata | {"title": selected_title}) or ""
    return {"version": _recording_version(selected_title, artist), "title": selected_title, "source": source}


def retrieve_lrclib(title: str, metadata: dict, duration: float, output_dir: Path) -> tuple[list[dict], list[str]]:
    candidates, seen, warnings, raw_results = [], set(), [], []
    identity_assessments = []
    selected_version = _selected_recording_version(title, metadata)
    queries = lyric_queries(title, metadata)
    # Track-name search produces different candidates from free-text search;
    # this matters for short Japanese titles with many cover recordings.
    track_names = _reference_track_names(title, metadata)
    if metadata.get("track") or metadata.get("track_name"):
        track_names.append(metadata.get("track") or metadata.get("track_name"))
    named = _named_title(title)
    if named:
        track_names.append(named[1])
    from karoki.furigana_sources import _literal_lyric_headings, selected_lyric_identity
    _, selected_artist = selected_lyric_identity(title, metadata)
    brackets = [] if _literal_lyric_headings(title) else re.findall(r"[【「『]([^】」』]+)[】」』]", title)
    for bracket in brackets:
        if re.search(r"(?i)字幕|4K|HD|live|official", bracket):
            continue
        if selected_artist and normalize_text(bracket) == normalize_text(selected_artist):
            continue
        primary = re.match(r"[\u3040-\u30ff\u3400-\u9fff]+", bracket)
        track_names.append(primary[0] if primary else bracket)
    artist = lyric_artist(metadata | {"title": metadata.get("title") or title})
    if artist and not track_names:
        bare_queries = lyric_queries(title, {})
        if bare_queries:
            track_names.append(bare_queries[0])
    artist_names = [artist] if artist else []
    recording_identity = _verified_recording_lyric_identity(title, metadata)
    if recording_identity:
        recording_track, recording_artist = recording_identity
        track_names.insert(0, recording_track)
        artist_names = list(dict.fromkeys([recording_artist, *artist_names]))
    aliases = metadata.get("artist_aliases")
    if isinstance(aliases, (list, tuple)):
        seen_artists = {normalize_text(value) for value in artist_names}
        for alias in aliases:
            if not isinstance(alias, str) or not normalize_text(alias) or normalize_text(alias) in seen_artists:
                continue
            artist_names.append(alias.strip())
            seen_artists.add(normalize_text(alias))
    accepted_artists = {normalize_text(value) for value in artist_names}
    # Ambiguous search alternatives must not expand a bound recording's song identity.
    matching_tracks = [recording_identity[0]] if recording_identity else track_names
    targets = set().union(*(_track_aliases(track) for track in matching_tracks)) if matching_tracks else set()
    converter = _chinese_converter()
    if (converter is not None and str(metadata.get("language") or "").split("-", 1)[0] != "ja"
            and not any(re.search(r"[\u3040-\u30ff]", track) for track in track_names)):
        # Search services need literal aliases even though matching already
        # normalizes traditional and simplified characters equivalently.
        track_names = list(dict.fromkeys(value for track in track_names
                                        for value in (track, converter.convert(track))))
        queries = list(dict.fromkeys(value for query in queries
                                    for value in (query, converter.convert(query))))
    track_names = list(dict.fromkeys(track_names))
    searches = [{"track_name": track, **({"artist_name": credit} if credit else {})}
                for credit in artist_names or [None] for track in track_names]
    searches += [{"q": query} for query in queries]
    if recording_identity:
        # Search labels can name another recording. Give both evidenced
        # credits a turn, then gather same-title rows under the same filter.
        searches = [{"track_name": recording_track, "artist_name": credit} for credit in artist_names[:2]]
        searches += [{"track_name": recording_track}, {"q": f"{recording_artist} {recording_track}"}]
    inferred_artist = bool(artist and not _metadata_lyric_artist(metadata) and not recording_identity)
    cover = _explicit_cover(title, metadata) or _bound_music_performance(title, metadata)
    fallback_tracks = []
    if cover and track_names:
        # Covers and bound show performances can reuse independent text,
        # but never another performer's clock without recording verification.
        selected_track, _ = selected_lyric_identity(title, metadata)
        fallback_tracks = [selected_track or track_names[0]]
        targets = _track_aliases(fallback_tracks[0])
    elif recording_identity and not _metadata_lyric_artist(metadata):
        # A bound video title can establish the song without establishing
        # catalogue artist aliases. Borrow only that song's independent text.
        fallback_tracks = [recording_track]
    elif inferred_artist and track_names and len(_lyric_artist_credit_names(artist)) == 1:
        # A guessed performer must not exclude the other side of an ambiguous
        # title. Keep exact-title fallbacks within the four-request budget.
        fallback_tracks = track_names[:3]
    requests = [(parameters, False) for parameters in searches[:4 - len(fallback_tracks)]]
    requests.extend(({"track_name": track}, True) for track in fallback_tracks)
    for parameters, title_only in requests:
        if title_only and any(candidate["identity_match_basis"] == "track_and_artist" for candidate in candidates):
            break
        try:
            url = "https://lrclib.net/api/search?" + urllib.parse.urlencode(parameters)
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            for attempt in range(2):
                try:
                    with urllib.request.urlopen(request, timeout=20) as response:
                        body = response.read(LRCLIB_MAX_RESPONSE_BYTES + 1)
                    if len(body) > LRCLIB_MAX_RESPONSE_BYTES:
                        raise ValueError("LRCLIB search response exceeds size limit")
                    rows = json.loads(body)
                    break
                except urllib.error.HTTPError as error:
                    if error.code != 429 or attempt:
                        raise
                    try:
                        retry_after = float((error.headers or {}).get("Retry-After", "1"))
                    except (TypeError, ValueError):
                        retry_after = 1
                    if not math.isfinite(retry_after):
                        retry_after = 1
                    time.sleep(min(3, max(0, retry_after)))
            if not isinstance(rows, list):
                raise ValueError("Expected LRCLIB candidate list")
            raw_results.append({"parameters": parameters, "candidates": rows})
            accepted_count = 0
            scored_rows = [(row, _reference_identity_match(str(row.get("trackName") or ""),
                str(row.get("artistName") or ""), targets, artist_names)) for row in rows]
            for row, identity in sorted(scored_rows, key=lambda item: item[1]["identity_score"], reverse=True):
                if row.get("id") in seen or not (row.get("syncedLyrics") or row.get("plainLyrics")):
                    continue
                versions = {_recording_version(row.get("trackName") or "", str(row.get("artistName") or "")),
                            _recording_version(row.get("albumName") or "", album=True)} - {None}
                version = {"selected": selected_version,
                           "candidate": next(iter(versions)) if len(versions) == 1 else None}
                assessment = {"parameters": parameters, "id": row.get("id"), "track": row.get("trackName"),
                              "artist": row.get("artistName"), "album": row.get("albumName"),
                              "recording_version": version, **identity, "status": "no_lyric_lines"}
                identity_assessments.append(assessment)
                if targets and not identity["identity_matches"]["track"]:
                    assessment["status"] = "rejected_track"
                    warnings.append("LRCLIB candidate rejected: track title differs from the selected song")
                    continue
                if accepted_artists and not title_only and not identity["identity_matches"]["artist"]:
                    assessment["status"] = "rejected_artist"
                    warnings.append("LRCLIB candidate rejected: named performer differs from the selected song")
                    continue
                if selected_version["version"] and version["candidate"] and selected_version["version"] != version["candidate"]:
                    assessment["status"] = "rejected_recording_version"
                    warnings.append("LRCLIB candidate rejected: explicit recording version differs from the selected recording")
                    continue
                seen.add(row.get("id"))
                synced, plain = row.get("syncedLyrics"), row.get("plainLyrics")
                track, credit = str(row.get("trackName") or ""), str(row.get("artistName") or "")
                lines = []
                if isinstance(synced, str) and synced:
                    lines = _strip_lyric_credits(
                        parse_lrc(synced, max(duration, float(row.get("duration") or duration))), track, credit)
                has_timing = bool(lines)
                if not has_timing and isinstance(plain, str):
                    lines = _strip_lyric_credits([
                        {"text": text.strip(), "start_ms": 0, "end_ms": round(duration * 1000),
                         "timing_source": "untimed_library_text"}
                        for text in plain.splitlines() if len(text) <= MAX_LYRIC_LINE_CHARS and text.strip()
                    ], track, credit)
                text_only_reference = title_only and (cover or bool(recording_identity))
                if text_only_reference:
                    lines = [{"text": line["text"], "start_ms": 0, "end_ms": round(duration * 1000),
                              "timing_source": "untimed_library_text"} for line in lines]
                if lines:
                    candidates.append({
                        "kind": "lrclib_lrc" if has_timing and not text_only_reference else "lrclib_plain", "id": row.get("id"),
                        "track": row.get("trackName"), "artist": row.get("artistName"), "album": row.get("albumName"),
                        "duration": None if text_only_reference else row.get("duration"), "lines": lines,
                        "recording_version": version,
                        "identity_matched": True,
                        "identity_match_basis": "track_only" if title_only or not accepted_artists else "track_and_artist",
                        **identity,
                        "unsupported_lrc_offset": has_timing and not text_only_reference and _unsupported_lrc_offset(synced),
                        **({"requires_acoustic_verification": True} if title_only or not accepted_artists else {}),
                    })
                    assessment["status"] = "accepted"
                    accepted_count += 1
                    if accepted_count >= 30:
                        break
        except Exception as exc:
            detail = f"HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
            warnings.append(f"LRCLIB retrieval failed: {detail}")
    _save_json(output_dir / "lrclib-candidates.json", raw_results)
    _save_json(output_dir / "lrclib-identity-assessment.json", identity_assessments)
    candidates.sort(key=lambda candidate: candidate["identity_score"], reverse=True)
    return candidates, warnings


def _publisher_warning(error: Exception) -> str:
    """Only "retrieval failed:" marks a service to try again; a page with an unexpected structure is not one."""
    outcome = "page rejected" if type(error) is ValueError else "retrieval failed"
    return f"Publisher lyric {outcome}: {type(error).__name__}"


def retrieve_publisher_reference(title: str, metadata: dict, duration: float,
                                 output_dir: Path) -> tuple[list[dict], list[str]]:
    """Retrieve matched publisher text and readings, never another recording's clock."""
    from karoki.furigana_sources import _fetch, _search, parse_utaten_html, selected_lyric_identity
    tracks = _reference_track_names(title, metadata)
    _, artist = selected_lyric_identity(title, metadata)
    recording_identity = _verified_recording_lyric_identity(title, metadata)
    if recording_identity:
        track, artist = recording_identity
        tracks = [track]
    if not tracks:
        return [], []
    track = tracks[0]
    targets = set().union(*(_track_aliases(value) for value in tracks))
    attempts, warnings, candidates = [], [], []
    artist_names, artist_evidence = {artist} if artist else set(), None
    if artist and len(re.findall(r"[\u3040-\u30ff]", track)) >= 3 and re.fullmatch(r"[\x20-\x7e]+", artist):
        artist_names, artist_evidence = _publisher_artist_aliases(artist, output_dir)
    search_names = list(dict.fromkeys((artist_evidence.get("canonical_name") if artist_evidence else artist, artist)))
    inferred_artist = bool(artist and not (metadata.get("furigana_artist") or _metadata_lyric_artist(metadata))
                           and not recording_identity)
    cover = _explicit_cover(title, metadata) or _bound_music_performance(title, metadata)
    if cover:
        selected_track, _ = selected_lyric_identity(title, metadata)
        targets = _track_aliases(selected_track or track)
        searches = [(track, search_names[0], False), (selected_track or track, "", True)]
    elif inferred_artist:
        searches = [(track, search_names[0], False)] + [(value, "", True) for value in tracks[:3]]
    else:
        searches = [(value, name, not artist_names) for name in search_names for value in tracks][:4]
    documents, accepted = {}, set()
    for query, name, title_only in searches:
        if any(candidate["identity_match_basis"] == "track_and_artist" for candidate in candidates):
            break
        try:
            urls = _search(query, name)
        except Exception as error:
            warnings.append(_publisher_warning(error))
            continue
        # Leave publisher-page budget for the cover's exact-title fallback.
        for url in (urls[:1] if cover and not title_only else urls):
            if url in accepted or url not in documents and len(documents) >= 3:
                continue
            attempt = {"url": url, "track": query, "artist": name, "status": "unavailable"}
            try:
                if url not in documents:
                    # Cache rejected pages too: a guessed credit may be removed
                    # on the next query, without spending another page request.
                    documents[url] = None
                    content, final_url = _fetch(url)
                    documents[url] = parse_utaten_html(content, final_url)
                document = documents[url]
                if document is None:
                    continue
                source = document["source"]
                if not (_track_aliases(source["title"]) & targets):
                    attempt["status"] = "title_mismatch"
                elif not title_only and not any(_lyric_artist_credit_matches(value, source["artist"])
                                               for value in artist_names):
                    attempt["status"] = "artist_mismatch"
                else:
                    document_path = output_dir / ("publisher-source.json" if not candidates else f"publisher-source-{len(candidates)}.json")
                    _save_json(document_path, document)
                    lines = [{"text": line["text"], "furigana": line["annotations"],
                              "start_ms": 0, "end_ms": round(duration * 1000),
                              "timing_source": "untimed_publisher_text"} for line in document["source_lines"]]
                    candidates.append({"kind": "publisher_plain", "provider": source["provider"],
                                       "url": source["url"], "track": source["title"], "artist": source["artist"],
                                       "language": "ja", "duration": None,
                                       "source_document_path": str(document_path),
                                       "identity_matched": True,
                                       "identity_match_basis": "track_only" if title_only else "track_and_artist",
                                       "identity_evidence": "Exact retrieved title; recording acoustic verification required",
                                       "artist_identity": None if title_only else artist_evidence,
                                       "timing_provenance": "Untimed publisher text; full-recording bounds are search windows only",
                                       **({"requires_acoustic_verification": True} if title_only else {}),
                                       "lines": lines})
                    accepted.add(url)
                    attempt["status"] = "matched_identity"
            except Exception as error:
                warnings.append(_publisher_warning(error))
            attempts.append(attempt)
            if candidates and not title_only:
                break
    _save_json(output_dir / "publisher-retrieval.json", {"track": track, "artist": artist, "attempts": attempts})
    return candidates, warnings


def _artist_credit_names(credit: str) -> list[str]:
    """Match named performers in standard feature credits, never substrings."""
    return [name.strip() for name in re.split(r"(?i)\s+(?:feat\.?|ft\.?|featuring)\s+", credit)
            if name.strip()]


def _publisher_artist_aliases(artist: str, output_dir: Path) -> tuple[set[str], dict | None]:
    """Expand a unique exact MusicBrainz artist identity, not a fuzzy search hit."""
    # Concurrent publisher lookups share one request and its cache file, as they did when sequential.
    with _ARTIST_LOOKUP_LOCK:
        return _publisher_artist_lookup(artist, output_dir)


def _publisher_artist_lookup(artist: str, output_dir: Path) -> tuple[set[str], dict | None]:
    path = output_dir / "publisher-artist.json"
    if path.is_file():
        try:
            cached = json.loads(path.read_text())
            if cached.get("query") == artist and cached.get("status") == "matched":
                return set(cached["names"]), cached["evidence"]
        except (ValueError, OSError, KeyError, TypeError):
            pass
    escaped = artist.replace("\\", "\\\\").replace('"', '\\"')
    parameters = {"query": f'artist:"{escaped}" OR alias:"{escaped}" OR sortname:"{escaped}"',
                  "fmt": "json", "limit": 5}
    url = "https://musicbrainz.org/ws/2/artist/?" + urllib.parse.urlencode(parameters)
    matches = []
    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=12) as response:
            body = response.read(500_001)
        if len(body) > 500_000:
            raise ValueError("Artist lookup exceeds size limit")
        for row in json.loads(body).get("artists", []):
            names = {row.get("name"), row.get("sort-name")}
            for alias in row.get("aliases", []) or []:
                if alias.get("type") in (None, "Artist name"):
                    names.update((alias.get("name"), alias.get("sort-name")))
            names = {name for name in names if isinstance(name, str) and name.strip()}
            if normalize_text(artist) in {normalize_text(name) for name in names}:
                matches.append((row, names))
    except Exception:
        return {artist}, None
    if len(matches) != 1:
        return {artist}, None
    row, names = matches[0]
    evidence = {"provider": "musicbrainz", "url": "https://musicbrainz.org/artist/" + row["id"],
                "selected_name": artist, "canonical_name": row["name"]}
    _save_json(path, {"status": "matched", "query": artist, "names": sorted(names), "evidence": evidence})
    return names | {artist}, evidence


def retrieve_kugou(title: str, metadata: dict, duration: float, output_dir: Path) -> tuple[list[dict], list[str]]:
    """Bounded public Kugou lyric lookup, with exact-title candidates when unnamed."""
    metadata_artist = _metadata_lyric_artist(metadata)
    recording_identity = _verified_recording_lyric_identity(title, metadata)
    artist = lyric_artist(metadata | {"title": metadata.get("title") or title})
    queries = lyric_queries(title, {})
    named = _named_title(title)
    from karoki.furigana_sources import selected_lyric_identity
    track = metadata.get("track") or metadata.get("track_name") or (named[1] if named else None) or (
        selected_lyric_identity(title, metadata)[0]) or (
        queries[-1] if queries and " - " in queries[0] else (queries[0] if queries else ""))
    if not track:
        return [], []
    # This is already the fallback source. A title-derived performer must not
    # prevent retrieving text that the selected recording can independently test.
    search_artists = [metadata_artist] if metadata_artist else [None]
    if recording_identity and not metadata_artist:
        track, artist = recording_identity
        search_artists.insert(0, artist)
    report, candidates, warnings = {"artist": artist, "track": track, "candidates": []}, [], []
    download_count, downloaded = 0, set()

    def request(endpoint, parameters):
        url = "https://lyrics.kugou.com/" + endpoint + "?" + urllib.parse.urlencode(parameters)
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=20) as response:
            return json.load(response)

    # Kugou finds Latin titles only as "artist - track", so that form follows the usual keyword.
    # A title-derived performer appears only in that fallback and never becomes a required singer match.
    searches = []
    for search_artist in search_artists:
        named = search_artist or artist
        keywords = [f"{search_artist} {track}"] if search_artist else [track] + ([f"{artist} {track}"] if artist else [])
        if named and re.search(r"[A-Za-z]", track):
            keywords.append(f"{named} - {track}")
        searches += [(search_artist, keyword) for keyword in keywords]
    for search_artist, keyword in searches:
        try:
            converter = _chinese_converter()
            if converter is not None:
                keyword = converter.convert(keyword)
            result = request("search", {"ver": 1, "man": "yes", "client": "pc", "keyword": keyword,
                                        "duration": round(duration * 1000)})
            for row in result.get("candidates", [])[:10]:
                if (not re.fullmatch(r"\d{1,15}", str(row.get("id") or ""))
                        or str(row["id"]) in downloaded
                        or normalize_text(row.get("song", "")) != normalize_text(track)
                        or (search_artist and normalize_text(row.get("singer", "")) != normalize_text(search_artist))):
                    continue
                item = {key: row.get(key) for key in ("id", "song", "singer", "duration")}
                report["candidates"].append(item)
                # Small MV intros/outros do not invalidate exact-artist lyric text.
                # This tolerance never authorizes another recording's timestamps.
                if abs(float(row.get("duration") or 0) / 1000 - duration) > max(6, duration * .04):
                    item["status"] = "duration_mismatch"
                    continue
                if download_count >= 2:
                    break
                download_count += 1
                downloaded.add(str(row["id"]))
                # One unusable download must not hide the keyword's next row.
                try:
                    payload = request("download", {"ver": 1, "client": "pc", "id": row["id"], "accesskey": row["accesskey"],
                                                   "fmt": "lrc", "charset": "utf8"})
                    text = base64.b64decode(payload["content"], validate=True).decode("utf-8-sig")
                    path = output_dir / ("kugou-" + str(row["id"]) + ".lrc")
                    path.write_text(text, encoding="utf-8")
                    lines = parse_lrc(text, duration)
                    # Timed authorship headers are not sung words and must not become
                    # forced-alignment targets in the quiet lead-in.
                    lines = _strip_lyric_credits(lines, track, str(row.get("singer") or artist or ""))
                    if lines:
                        candidates.append({"kind": "kugou_lrc", "id": row["id"], "track": row["song"], "artist": row["singer"],
                                           "duration": float(row["duration"]) / 1000, "path": str(path), "lines": lines,
                                           "provider": "kugou", "source_url": "https://lyrics.kugou.com/search",
                                           "identity_match_basis": "track_and_artist" if search_artist else "track_only",
                                           **({"requires_acoustic_verification": True} if recording_identity and not metadata_artist else {}),
                                           "unsupported_lrc_offset": _unsupported_lrc_offset(text)})
                        item["status"] = "retrieved"
                except Exception as error:
                    warnings.append(f"Public Kugou lyric retrieval failed: {type(error).__name__} (download)")
                    item.update(status="download_failed", error=type(error).__name__)
                    continue
                if len(candidates) >= 2:
                    break
        except Exception as error:
            warnings.append(f"Public Kugou lyric retrieval failed: {type(error).__name__}")
            report["error"] = type(error).__name__
        if candidates or download_count >= 2:
            break
    _save_json(output_dir / "kugou-candidates.json", report)
    # Equivalent exact-artist/duration candidates may omit the vocalized
    # ending. Prefer the complete text, not a few milliseconds closer metadata.
    candidates.sort(key=lambda candidate: len(normalize_text("".join(line["text"] for line in candidate["lines"]))), reverse=True)
    return candidates, warnings


def retrieve_subtitles(metadata: dict, duration: float, output_dir: Path) -> tuple[list[dict], list[str]]:
    candidates, warnings = [], []
    local_paths = metadata.get("subtitle_paths", [])
    if isinstance(local_paths, str):
        local_paths = [local_paths]
    subtitle_dir = output_dir / "provider-subtitles"
    if metadata.get("source_url") and not local_paths:
        subtitle_dir.mkdir(exist_ok=True)
        manifest_path = subtitle_dir / "source.json"
        manifest = {}
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                pass
        cached_dir = None
        if manifest.get("source_url") == metadata["source_url"] and manifest.get("completed"):
            # The directory name is generated here, never taken as an
            # arbitrary filesystem path from external provider metadata.
            directory = str(manifest.get("directory", ""))
            if re.fullmatch(r"source-[a-f0-9]{12}", directory) and (subtitle_dir / directory).is_dir():
                cached_dir = subtitle_dir / directory
                local_paths = list(cached_dir.glob("*.vtt")) + list(cached_dir.glob("*.srt"))
        # An older complete query supplies fallback files but still needs the new language query.
        if cached_dir is None or manifest.get("languages") != NATIVE_SUBTITLE_LANGUAGES:
            retrieval_dir = subtitle_dir / f"source-{uuid4().hex[:12]}"
            retrieval_dir.mkdir(exist_ok=True)
            progress_prefix = f"{retrieval_dir.name} "
            command = [
                sys.executable, "-m", "yt_dlp", "--skip-download", "--write-subs", "--part",
                "--progress", "--newline", "--progress-template",
                f"download:{progress_prefix}%(progress.status)s %(progress.filename)j",
                "--no-write-auto-subs", "--sub-langs", NATIVE_SUBTITLE_LANGUAGES,
                "--sub-format", "vtt/srt/best", "--retries", "1", "--socket-timeout", "12",
                "--no-playlist", "-o", str(retrieval_dir / "provider.%(ext)s"), metadata["source_url"],
            ]
            node_path = shutil.which("node")
            if node_path:
                command[3:3] = ["--js-runtimes", f"node:{node_path}"]
            try:
                result = subprocess.run(command, capture_output=True, text=True, timeout=70)
                sanitized = "\n".join(public_error(line) for line in (result.stdout + result.stderr).splitlines())
                (retrieval_dir / "retrieval.log").write_text(sanitized + "\n", encoding="utf-8")
                if result.returncode:
                    warnings.append(f"Native provider subtitle retrieval failed: exit status {result.returncode}")
                if not result.returncode or cached_dir is None:
                    _save_json(manifest_path, {"source_url": metadata["source_url"], "directory": retrieval_dir.name,
                                              "languages": NATIVE_SUBTITLE_LANGUAGES,
                                              "completed": result.returncode == 0})
                retrieved = list(retrieval_dir.glob("*.vtt")) + list(retrieval_dir.glob("*.srt"))
                if result.returncode:
                    # A final-looking file alone does not prove it was fully written.
                    finished_prefix = f"{progress_prefix}finished "
                    finished = {line[len(finished_prefix):] for line in result.stdout.splitlines()
                                if line.startswith(finished_prefix)}
                    retrieved = [path for path in retrieved if json.dumps(str(path)) in finished]
                    local_paths = list({path.name: path for path in [*local_paths, *retrieved]}.values())
                else:
                    local_paths = retrieved
            except (OSError, subprocess.TimeoutExpired) as error:
                warnings.append(f"Native provider subtitle retrieval failed: {type(error).__name__}")
    for raw_path in local_paths:
        path = Path(raw_path)
        if not path.is_file():
            continue
        lines = parse_subtitles(path.read_text(encoding="utf-8-sig"), duration)
        if lines:
            language_match = re.search(r"\.([a-z]{2,3})(?:-[^.]+)?\.(?:vtt|srt)$", path.name, re.IGNORECASE)
            candidates.append({"kind": "provider_subtitle", "path": str(path), "duration": duration, "lines": lines,
                               "language": language_match[1].lower() if language_match else None})
    return candidates, warnings


def _duration(path: Path) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, check=True, timeout=30,
    )
    value = float(json.loads(result.stdout)["format"]["duration"])
    if value <= 0:
        raise ValueError("Audio duration must be positive")
    return value


def _display_character_coverage(lines: list[dict]) -> dict:
    """Count unsupported original characters without assigning them timings."""
    weighted, total, fractions, partial = 0.0, 0, [], []
    for index, line in enumerate(lines):
        fraction = line.get("alignment_confidence", {}).get("supported_display_character_fraction", 1)
        if not isinstance(fraction, (int, float)) or not math.isfinite(fraction) or not 0 <= fraction <= 1:
            fraction = 0
        weight = max(1, sum(char.isalnum() for char in line.get("text", "")))
        weighted += fraction * weight
        total += weight
        fractions.append(fraction)
        if fraction < 1:
            partial.append(index)
    return {"supported_display_character_fraction": weighted / max(1, total),
            "minimum_line_supported_character_fraction": min(fractions, default=0),
            "partially_supported_lines": partial,
            "unsupported_display_character_count": round(total - weighted)}


def reference_language(candidate: dict, declared_language: str | None = None) -> str:
    from karoki.lyric_language import detect_language
    language = detect_language("\n".join(line["text"] for line in candidate["lines"]),
                               fallback=candidate.get("language") or "en")
    # Script detection cannot distinguish Cantonese from Mandarin. Preserve
    # an explicit Cantonese selection for the native original-script aligner.
    return "yue" if declared_language == "yue" and language == "zh" else language


def _in_song_language(candidate: dict, language: str) -> bool:
    """Text in the song's language, including English-majority J-pop and C-pop."""
    from karoki.lyric_language import carries_song_script
    if reference_language(candidate, language) == language:
        return True
    return carries_song_script("".join(line["text"] for line in candidate["lines"]), language)
_SOUND_DESCRIPTION = re.compile(
    r"(?i)(?:(?:gentle|soft|quiet|upbeat|instrumental|guitar|piano|background|slow|energetic|rhythmic|"
    r"ambient|relaxing|steady|tense|somber)\s+)*"
    r"(?:(?:(?:electric|acoustic|bass)\s+)?(?:guitar|piano|synth)(?:\s+(?:solo|music|riff))?|"
    r"(?:rock|disco)\s+music|cymbal\s+crash|music|applause|laughter|silence|音楽|音乐|掌声|拍手|"
    r"audience\s+cheers|banging|car\s+crashing|children\s+laughing|doorknob\s+rattling|grunts\s+softly|"
    r"rain\s+pattering|snorting|thunder\s+crashing|tires\s+screeching|water\s+splashing)(?:\s+continues)?")


def clean_reference_annotations(lines: list[dict], *, native_captions=False) -> dict:
    """Separate explicit score annotations from unchanged reference evidence.

    Bare capitalized role names need repeated role-switching structure. Ordinary
    capitalized lyrics and sung vocalizations are retained. Short score-word
    alternatives produce two unselected text candidates, never a serial path.
    """
    if not isinstance(lines, list) or any(not isinstance(line, dict) or not isinstance(line.get("text"), str)
                                          for line in lines):
        raise ValueError("Reference lines must contain original Unicode text")
    original = deepcopy(lines)
    roles = {"phantom", "christine", "raoul", "both", "all", "ensemble", "chorus", "choir",
             "background", "narrator", "male", "female", "man", "woman", "boy", "girl",
             "singer", "soloist", "soprano", "alto", "tenor", "bass", "男声", "女声", "合唱", "旁白",
             "男", "女", "合", "男女"}
    section_words = (r"(?:intro|outro|verse|chorus|pre[- ]chorus|post[- ]chorus|bridge|interlude|instrumental|solo"
                     r"|hook|refrain|(?:instrumental\s+)?break)(?:\s*\d+)?")
    sections = re.compile(r"(?i)" + section_words + r"|spoken|dialogue|speaking|singing|间奏|前奏|尾奏|对白")
    # A section header may name its performers, as in [Chorus: A & B].
    credited_section = re.compile(r"(?i)" + section_words + r"\s*[:：]\s*\S.*")
    # These are also sung words: '(Break) it down' is lyric text, while '[Hook] ...' and a lone '(Hook)' are headers.
    sung_section = re.compile(r"(?i)(?:hook|refrain|break)(?:\s*\d+)?")
    tag_pattern = re.compile(r"^\s*[\[(（【]([^\])）】]+)[\])）】]\s*")

    def name(value):
        return " ".join(value.strip().rstrip(":：").split()).casefold()

    # Explicit speaker/section credits can establish other names without a
    # language model or a guess from capitalization alone.
    for line in original:
        tag = tag_pattern.match(line["text"])
        if tag:
            credit = re.fullmatch(r"(?i)(speaker|singer|voice|verse\s*\d*|chorus)\s*[:：]\s*(.+)", tag[1])
            if credit and re.fullmatch(r"[^\W\d_]+(?:[ -][^\W\d_]+){0,2}", credit[2]):
                roles.add(name(credit[2]))

    def role(value):
        return all(name(part) in roles for part in re.split(r"(?i)\s+(?:and|with)\s+|\s*[&＆,/、]\s*", value))

    def annotation(value):
        if sections.fullmatch(value.strip()) or _SOUND_DESCRIPTION.fullmatch(value.strip()):
            return "section_or_sound"
        if role(value):
            return "speaker"
        if re.fullmatch(r"(?i)(speaker|singer|voice|verse\s*\d*|chorus)\s*[:：]\s*(.+)", value.strip()):
            credit = re.split(r"[:：]", value, maxsplit=1)[1]
            if role(credit):
                return "speaker"
        if credited_section.fullmatch(value.strip()):
            return "section_or_sound"
        return None

    counts = Counter(name(line["text"]) for line in original
                     if line["text"].strip().isupper() and role(line["text"]))
    repeated_role_switches = sum(count >= 2 for count in counts.values()) >= 2
    retained, alternate_lines, annotations, ambiguous, slash_rows, reading_diagnostics = [], [], [], [], [], []
    unparenthesized_lines, parenthetical_rows = [], []
    inline_parenthetical = re.compile(r"\s*[(（](?P<body>[^()（）]*)[)）]")

    def unparenthesize(text, positions):
        """Drop parenthesised lyrics that follow sung text in the same row, such as a counter-voice."""
        kept, removed = [], []
        cursor = 0
        for match in inline_parenthetical.finditer(text):
            before = text[:match.start()]
            reading = re.fullmatch(r"[ぁ-ゖ]+", match["body"]) and re.search(r"[\u3400-\u9fff々]$", before)
            if (sum(char.isalnum() for char in match["body"]) < 2 or not any(char.isalnum() for char in before)
                    or reading):
                continue
            kept.extend(range(cursor, match.start()))
            removed.append(match[0].strip())
            cursor = match.end()
        kept.extend(range(cursor, len(text)))
        while kept and text[kept[-1]].isspace():
            kept.pop()
        return "".join(text[i] for i in kept), [positions[i] for i in kept], removed

    pronouns = r"(?:i|me|my|mine|you|your|yours|we|us|our|ours|he|him|his|she|her|hers|they|them|their|theirs)"
    words = r"(?:" + pronouns + r"|there|here)"
    alternatives = re.compile(r"(?i)\b(?P<primary>" + words + r")(?:\s*/\s*(?P<slash>" + words +
                              r")\b|\s*[（(]\s*(?P<parenthetical>" + words + r")\s*[）)])")

    def is_alternative(match):
        left = name(match["primary"])
        right = name(match["slash"] or match["parenthetical"])
        return left != right and ({left, right} == {"there", "here"}
                                  or re.fullmatch(pronouns, left) and re.fullmatch(pronouns, right))

    def branch(text, matches, alternate, source_offset):
        pieces, positions, cursor = [], [], 0
        for match in matches:
            chosen = ("slash" if match["slash"] else "parenthetical") if alternate else "primary"
            pieces.extend((text[cursor:match.start()], match[chosen]))
            positions.extend(range(source_offset + cursor, source_offset + match.start()))
            positions.extend(range(source_offset + match.start(chosen), source_offset + match.end(chosen)))
            cursor = match.end()
        positions.extend(range(source_offset + cursor, source_offset + len(text)))
        return "".join(pieces) + text[cursor:], positions

    def map_readings(line, positions, index, variant):
        if not isinstance(line.get("furigana"), list):
            return line
        inverse = {source_position: position for position, source_position in enumerate(positions)}
        kept = []
        for number, reading in enumerate(line["furigana"]):
            left, right = (reading.get("char_start"), reading.get("char_end")) if isinstance(reading, dict) else (None, None)
            valid = (type(left) is int and type(right) is int and 0 <= left < right <= len(original[index]["text"]))
            mapped = [inverse.get(position) for position in range(left, right)] if valid else []
            if (mapped and None not in mapped and mapped == list(range(mapped[0], mapped[0] + len(mapped)))):
                kept.append(reading | {"char_start": mapped[0], "char_end": mapped[-1] + 1})
            else:
                reading_diagnostics.append({"source_line_index": index, "branch": variant, "reading_index": number,
                                            "char_start": left, "char_end": right,
                                            "reason": "source_span_removed_or_split" if valid else "invalid_source_span"})
        return line | {"furigana": kept}

    def discard_annotation_readings(source, index):
        for number, reading in enumerate(source.get("furigana") or []):
            if isinstance(reading, dict):
                reading_diagnostics.append({"source_line_index": index, "branch": "all", "reading_index": number,
                                            "char_start": reading.get("char_start"), "char_end": reading.get("char_end"),
                                            "reason": "annotation_line_removed"})

    for index, source in enumerate(original):
        text, cleaned = source["text"], source["text"]
        source_offset = 0
        tag = tag_pattern.match(text)
        kind = annotation(tag[1]) if tag else None
        # In closed captions a speaker label can precede the music marker on the same or a separate line.
        if (native_captions and tag and not kind and re.fullmatch(r"\[[^\W\d_]+(?:[ -][^\W\d_]+){0,2}\]", tag[0].strip())
                and re.match(r"[♪♫]\s*\w", text[tag.end():])):
            kind = "speaker"
        if (kind and tag[0].lstrip()[0] in "(（" and sung_section.fullmatch(tag[1].strip())
                and any(char.isalnum() for char in text[tag.end():])):
            kind = None
        bare_role = repeated_role_switches and text.strip().isupper() and role(text)
        if tag and kind:
            cleaned = text[tag.end():]
            source_offset = tag.end()
            annotations.append({"source_line_index": index, "text": tag[0].strip(), "kind": kind})
        elif bare_role:
            annotations.append({"source_line_index": index, "text": text, "kind": "speaker"})
            discard_annotation_readings(source, index)
            continue
        else:
            prefix = re.match(r"^\s*([^:：]+)[:：]\s*", text)
            if prefix and role(prefix[1]):
                cleaned = text[prefix.end():]
                source_offset = prefix.end()
                annotations.append({"source_line_index": index, "text": prefix[0].strip(), "kind": "speaker"})
        if not any(char.isalnum() for char in cleaned):
            # Music-note or punctuation rows ('♪', '[♪♪♪]', '…') have nothing to sing or align.
            if cleaned.strip():
                annotations.append({"source_line_index": index, "text": cleaned.strip(), "kind": "no_spoken_text"})
            discard_annotation_readings(source, index)
            continue
        matches = [match for match in alternatives.finditer(cleaned) if is_alternative(match)]
        (main, main_positions), (other, other_positions) = (branch(cleaned, matches, False, source_offset),
                                                          branch(cleaned, matches, True, source_offset))
        # The raw source line keeps its own key: display code reads "original_text" as the
        # pre-conversion text that unit and reading offsets index, which is the cleaned text.
        line = source | {"text": main, "reference_source_text": text, "source_line_index": index}
        retained.append(map_readings(line, main_positions, index, "primary"))
        alternate_lines.append(map_readings(line | {"text": other}, other_positions, index, "alternate"))
        bare, bare_positions, removed = unparenthesize(main, main_positions)
        unparenthesized_lines.append(map_readings(line | {"text": bare}, bare_positions, index, "unparenthesized"))
        if removed:
            parenthetical_rows.append({"source_line_index": index, "removed": removed})
        if matches:
            details = [{"text": match[0], "kind": "slash" if match["slash"] else "parenthetical",
                        "primary": match["primary"], "alternate": match["slash"] or match["parenthetical"],
                        "char_start": source_offset + match.start(), "char_end": source_offset + match.end()}
                       for match in matches]
            record = {"source_line_index": index, "original_text": text, "alternatives": details,
                      "text_alternatives": [main, other], "selection": "unselected",
                      "reason": "Competing score words need selected-recording evidence"}
            ambiguous.append(record)
            if any(match["slash"] for match in matches):
                slash_rows.append(record)
    variants = [{"branch": "primary", "lines": retained}]
    if ambiguous:
        variants.append({"branch": "alternate", "lines": alternate_lines})
    else:
        reading_diagnostics = [record for record in reading_diagnostics if record["branch"] != "alternate"]
    # A recording may leave out the parenthesised voice, or sing it over the main line.
    if parenthetical_rows:
        variants.append({"branch": "unparenthesized", "lines": unparenthesized_lines})
    else:
        reading_diagnostics = [record for record in reading_diagnostics if record["branch"] != "unparenthesized"]
    return {"original_lines": original, "lines": retained, "alignment_lines": retained,
            "alignment_variants": variants,
            "diagnostics": {"annotations": annotations, "ambiguous_slash_lines": slash_rows,
                            "text_alternatives": ambiguous, "parenthetical_lyrics": parenthetical_rows,
                            "removed_furigana_spans": reading_diagnostics,
                            "repeated_role_switches": repeated_role_switches}}
_JAPANESE_EXTRA_KANJI = frozenset("𠮟剝頰塡")  # 2010 jōyō kanji outside cp932


def _non_japanese_han(char: str) -> bool:
    """A Han character that Japanese text does not use (outside cp932 and the 2010 jōyō additions)."""
    if not ("\u3400" <= char <= "\u9fff" or "\U00020000" <= char <= "\U000313ff") or char in _JAPANESE_EXTRA_KANJI:
        return False
    try:
        char.encode("cp932")
    except UnicodeEncodeError:
        return True
    return False


@lru_cache(maxsize=1)
def _japanese_script_map() -> dict:
    """Traditional characters map through OpenCC JPVariants; simplified ones through STCharacters first."""
    import opencc

    directory = Path(opencc.__file__).resolve().parent / "dictionary"

    def table(name):
        rows = {}
        for line in (directory / name).read_text(encoding="utf-8").splitlines():
            key, _, values = line.partition("\t")
            if len(key) == 1 and values:
                rows[key] = values.split(" ")
        return rows

    simplified, japanese = table("STCharacters.txt"), table("JPVariants.txt")
    mapping = {}
    for char in set(simplified) | set(japanese):
        if not _non_japanese_han(char):
            continue
        forms = japanese.get(char) or [japanese.get(form, [form])[0] for form in simplified.get(char, [])]
        forms = {form for form in forms if len(form) == 1 and form != char and not _non_japanese_han(form)}
        if len(forms) == 1:
            mapping[char] = forms.pop()
    return mapping


def repair_japanese_script(candidate: dict) -> dict:
    """Replace Chinese-only Han characters in Japanese text with their one Japanese form, character for character."""
    if not any(re.search(r"[\u3040-\u30ff]", line["text"]) for line in candidate["lines"]):
        return candidate
    # A kana phrase or a U+30FB/U+30FC mark inside a Chinese text does not make it Japanese, but
    # English-majority J-pop that is aligned as Japanese (_in_song_language) is repaired too.
    if reference_language(candidate) == "zh" or not _in_song_language(candidate, "ja"):
        return candidate
    mapping, repairs, lines = _japanese_script_map(), [], []
    for index, line in enumerate(candidate["lines"]):
        fixed = "".join(mapping.get(char, char) for char in line["text"])
        repairs.extend({"line_index": index, "char_index": offset, "from": old, "to": new}
                       for offset, (old, new) in enumerate(zip(line["text"], fixed)) if old != new)
        lines.append(line | {"text": fixed} if fixed != line["text"] else line)
    return candidate | {"lines": lines, "script_repairs": repairs} if repairs else candidate


def make_reference_variants(candidate: dict) -> list[dict]:
    """Keep ordinary candidates intact; preserve score evidence on cleaned variants."""
    candidate = repair_japanese_script(candidate)
    cleaned = clean_reference_annotations(candidate["lines"], native_captions=candidate.get("kind") == "provider_subtitle")
    diagnostics = cleaned["diagnostics"]
    if not diagnostics["annotations"] and not diagnostics["text_alternatives"] and not diagnostics["parenthetical_lyrics"]:
        return [candidate]
    return [candidate | {"lines": variant["lines"],
                         "reference_original_lines": cleaned["original_lines"],
                         "reference_annotations": diagnostics,
                         "reference_variant": variant["branch"]}
            for variant in cleaned["alignment_variants"]]


def end_of_lyrics_cue(document: dict) -> dict | None:
    """Announce the displayed timeline's end; require full coverage to skip an outro."""
    if not has_reference_text(document):
        return None
    lines = document["lines"]
    duration = document.get("duration_seconds")
    if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
        return None
    duration_ms, previous = round(duration * 1000), -1
    for line in lines:
        if not isinstance(line, dict):
            return None
        start, end = line.get("start_ms"), line.get("end_ms")
        if (type(start) is not int or type(end) is not int or not 0 <= start < end <= duration_ms or start < previous
                or any(type(unit.get("end_ms")) is not int or unit["end_ms"] > end for unit in line.get("units", []))):
            return None
        previous = start
    final_end = max(line["end_ms"] for line in lines)
    if final_end >= duration_ms:
        return None
    source = document["source"]
    reference = document.get("reference_timeline") or {}
    original = reference.get("lines", [])
    acoustic = document.get("acoustic_assessment") or {}
    complete = (document.get("status") == "verified" and reference.get("source") == source and original
                and [normalize_text(line["text"]) for line in lines] == [normalize_text(line["text"]) for line in original]
                and not acoustic.get("omitted_source_lines")
                and acoustic.get("supported_display_character_fraction", 1) >= 1
                and not _display_character_coverage(lines)["partially_supported_lines"])
    return {"kind": "section_end" if complete else "display_end",
            "start_ms": final_end, "end_ms": duration_ms, "text": "本段歌词结束",
            "basis": "complete_reference_timeline" if complete else "displayed_reference_timeline",
            "remaining_vocals": "not_measured"}
