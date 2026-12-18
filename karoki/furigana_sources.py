"""Fetch publisher-provided ruby for the lyric upload."""

from __future__ import annotations

from html.parser import HTMLParser
import re
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

_HOSTS = {"utaten.com", "www.utaten.com"}
_HAN = re.compile(r"[\u3005\u3006\u3400-\u9fff\U00020000-\U000313ff]")
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_USER_AGENT = "Karoki/0.1 (local karaoke reading verification)"


class _Node:
    def __init__(self, tag="", attrs=()):
        # A valueless attribute such as <div class> is reported with None.
        self.tag, self.attrs, self.children = tag, {name: value or "" for name, value in attrs}, []

    def has_class(self, value):
        return value in self.attrs.get("class", "").split()


class _Document(HTMLParser):
    def __init__(self, content):
        super().__init__(convert_charrefs=True)
        self.root = _Node()
        self.stack = [self.root]
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(_Node(tag, attrs))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                self.stack = self.stack[:index]
                break

    def handle_data(self, text):
        self.stack[-1].children.append(text)


def _nodes(node):
    yield node
    for child in node.children:
        if isinstance(child, _Node):
            yield from _nodes(child)


def _text(node, excluded=()):
    if node.tag in {"script", "style", "rt", "rp"} or any(node.has_class(value) for value in excluded):
        return ""
    return "".join(child if isinstance(child, str) else _text(child, excluded) for child in node.children)


def _kana(text):
    normalized = unicodedata.normalize("NFKC", text).strip()
    return "".join(chr(ord(char) - 0x60) if "ァ" <= char <= "ヶ" else char for char in normalized)


def parse_utaten_html(content: str, source_url: str) -> dict:
    """Read only the Japanese ruby container, never its romanized duplicate."""
    from karoki.lyrics import MAX_LYRIC_LINE_CHARS

    tree = _Document(content).root
    all_nodes = list(_nodes(tree))
    bodies = [node for node in all_nodes if node.has_class("hiragana")]
    heading = next((node for node in all_nodes if node.has_class("newLyricTitle__main")), None)
    artist = next((node for node in all_nodes if node.has_class("newLyricWork__name")), None)
    if len(bodies) != 1 or heading is None or artist is None:
        raise ValueError("Publisher Japanese lyric structure unavailable")
    source = {"provider": "utaten", "url": source_url,
              "title": _text(heading, ("newLyricTitle_afterTxt", "newLyricTitle__subTitle")).strip(),
              "artist": _text(artist).strip()}
    if not source["title"] or not source["artist"]:
        raise ValueError("Publisher song identity unavailable")
    lines, text, annotations = [], "", []

    def flush():
        nonlocal text, annotations
        left = len(text) - len(text.lstrip())
        stripped = text.strip()
        if stripped and len(stripped) <= MAX_LYRIC_LINE_CHARS:
            adjusted = [annotation | {"char_start": annotation["char_start"] - left,
                                      "char_end": annotation["char_end"] - left} for annotation in annotations]
            lines.append({"text": stripped, "annotations": adjusted})
        text, annotations = "", []

    def visit(node):
        nonlocal text
        if isinstance(node, str):
            text += node
            return
        if node.tag == "br":
            flush()
            return
        if node.tag in {"script", "style", "rp", "rt"} or node.has_class("rt"):
            return
        if node.has_class("ruby") or node.tag == "ruby":
            bases = [child for child in _nodes(node) if child.has_class("rb") or child.tag == "rb"]
            readings = [child for child in _nodes(node) if child.has_class("rt") or child.tag == "rt"]
            surface = _text(bases[0]) if len(bases) == 1 else _text(node, ("rt",))
            reading = _kana("".join(child if isinstance(child, str) else _text(child) for child in readings[0].children)) if len(readings) == 1 else ""
            start = len(text)
            text += surface
            if (_HAN.search(surface) and all(char.isalnum() for char in surface)
                    and re.fullmatch(r"[ぁ-ゖゝゞー]+", reading)):
                annotations.append({"surface": surface, "reading_hiragana": reading,
                                    "char_start": start, "char_end": len(text), "source": source_url})
            return
        if node.tag == "p":
            flush()
        for child in node.children:
            visit(child)
        if node.tag == "p":
            flush()

    for child in bodies[0].children:
        visit(child)
    flush()
    if not lines or not any(line["annotations"] for line in lines):
        raise ValueError("Publisher ruby unavailable")
    return {"source": source, "source_lines": lines,
            "annotations": [annotation | {"line_index": index} for index, line in enumerate(lines) for annotation in line["annotations"]]}


def _normalized_positions(text):
    # A half-width voiced mark belongs to the preceding kana. Normalize that
    # cluster together, retaining the original two-codepoint span.
    clusters = []
    for index, char in enumerate(text):
        if clusters and (unicodedata.combining(char) or char in "ﾞﾟ"):
            clusters[-1][1] = index + 1
            clusters[-1][2] += char
        else:
            clusters.append([index, index + 1, char])
    normalized, positions = "", []
    for start, end, cluster in clusters:
        for char in unicodedata.normalize("NFKC", cluster).casefold():
            if char.isalnum():
                normalized += char
                positions.append((start, end))
    return normalized, positions


def _safe_url(value):
    parsed = urlsplit(value)
    return (parsed.scheme == "https" and parsed.hostname in _HOSTS and not parsed.username and not parsed.password
            and parsed.port in (None, 443))


class _PublisherRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        if not _safe_url(new_url):
            raise ValueError("Publisher redirected outside approved host")
        return super().redirect_request(request, fp, code, message, headers, new_url)


def _fetch(url):
    if not _safe_url(url):
        raise ValueError("Unapproved publisher URL")
    with build_opener(_PublisherRedirect()).open(Request(url, headers={"User-Agent": _USER_AGENT}), timeout=12) as response:
        if not _safe_url(response.url):
            raise ValueError("Publisher redirected outside approved host")
        body = response.read(2_000_001)
        if len(body) > 2_000_000:
            raise ValueError("Publisher page exceeds size limit")
        return body.decode("utf-8"), response.url


def base_lyric_title(track: str) -> str:
    """Remove parenthesized presentation versions as in library title matching."""
    return re.sub(r"\([^)]*\)|（[^）]*）", "", str(track)).strip()


def _space_bilingual_title(text: str) -> re.Match | None:
    """Match a "中文 ENGLISH" song title whose tail is not a version label."""
    bilingual = re.fullmatch(r"([\u3040-\u30ff\u3400-\u9fff·・]+)\s+([A-Za-z][\x20-\x7e]*[A-Za-z.!?])", text.strip())
    if bilingual and not re.search(r"(?i)\b(?:live|cover|mv|hd|4k|official|ver(?:sion)?|remix|karaoke"
                                   r"|instrumental|acoustic)\b", bilingual[2]):
        return bilingual
    return None


def lyric_title_variants(track: str, bilingual: bool = False) -> list[str]:
    """Keep literal bilingual title parts; the first part is the query title."""
    base = base_lyric_title(track)
    parts = re.split(r"\s+[-–—/]\s+", base)
    if (len(parts) == 2 and any(re.search(r"[\u3040-\u30ff\u3400-\u9fff]", part) for part in parts)
            and any(re.fullmatch(r"[\x20-\x7e]+", part) for part in parts)):
        return list(dict.fromkeys([*parts, base]))
    # Only a credited song bracket splits "中文 ENGLISH"; a bare title may be "Artist Song".
    match = _space_bilingual_title(base) if bilingual else None
    if match:
        return list(dict.fromkeys([match[1], match[2], base]))
    return [base] if base else []


_FEATURE_CREDIT = re.compile(r"(?i)(?<![-–—/\s])\s+(?:feat\.?|ft\.|featuring)\s+(?:(?!\s[-–—/]|[-–—/]\s).)+$")
_LYRIC_TITLE_QUOTES = re.compile(r'''[「『"“”]([^」』"“”]+)[」』"“”]|(?<!\w)'([^\r\n]+?)'(?!\w)''')
# ASCII boundaries keep attached CJK labels while preserving English song words.
_QUOTED_PRESENTATION = re.compile(r"字幕|(?<![a-z])(?:4k|hd|(?:[23]d)?live|official)(?![a-z])|\bmv\b", re.I)


def _quoted_lyric_titles(title: str) -> list[str]:
    # A soundtrack's bracketed work title must not replace the song, including
    # after a theme label such as (Love Theme from "Titanic").
    unquoted = r"""(?:[^"“”「『'()（）\[\]]|(?<=\w)')*?\bfrom\b"""
    title = re.sub(rf"(?i)\({unquoted}[^)]*\)|（{unquoted}[^）]*）|\[{unquoted}[^]]*\]", "", title)
    return [match[1] or match[2] for match in _LYRIC_TITLE_QUOTES.finditer(title)]


def _promotion_lyric_track(title: str) -> str:
    match = re.match(r"^\s*(?:这才是|這才是)\s*《([^》]+)》", title)
    return match[1].strip() if match else ""


def _parenthesized_lyric_credit(title: str) -> tuple[str, str] | None:
    """Read a complete artist-song credit after a film presentation heading."""
    credits = []
    for parenthesis in re.finditer(r"\(([^()]*)\)|（([^（）]*)）", title):
        context = title[:parenthesis.start()] + title[parenthesis.end():]
        if not re.fullmatch(
                r"(?i)\s*(?:【[^】]+】\s*)?(?:映画|电影|電影)\s*"
                r"(?:『[^』]+』|「[^」]+」|《[^》]+》)\s*(?:music\s+video|mv)?\s*", context):
            continue
        credit = re.fullmatch(
            r"(?i)\s*([^「」『』()（）\[\]【】《》|｜:：]+?)\s*"
            r"(?:「([^「」]+)」|『([^『』]+)』)\s*(?:フル|full)?\s*",
            parenthesis[1] if parenthesis[1] is not None else parenthesis[2])
        if not credit:
            continue
        artist = credit[1].strip()
        if artist.casefold() in {"映画", "电影", "電影", "ドラマ", "アニメ", "movie", "film", "from"}:
            continue
        track = (credit[2] or credit[3]).strip()
        if artist and track:
            credits.append((track, artist))
    credits = list(dict.fromkeys(credits))
    return credits[0] if len(credits) == 1 else None


def _soundtrack_lyric_identity(title: str) -> tuple[str, str] | None:
    match = re.fullmatch(r"\s*(.+?)\s+[-–—]\s+(.+?)\s*\|\s*(.+?)\s+Soundtrack\s*", title, re.IGNORECASE)
    if match and _normalized_positions(match[1])[0] == _normalized_positions(match[3])[0]:
        # Repeated soundtrack context identifies the song before the credit.
        # An unrelated album heading cannot reverse an ordinary artist-title.
        return match[1].strip(), match[2].strip()
    theme = re.fullmatch(
        r"\s*([^《》|｜]+?)\s+[-–—]\s+([^《》|｜]+?)《[^》]+》\s*"
        r"(?:片[头頭尾](?:主题|主題)?曲|主题曲|主題曲|插曲)(?:\s*[|｜].*)?\s*", title)
    if theme:
        return theme[2].strip(), theme[1].strip()
    return None


def _lyric_title_heading(title: str) -> str:
    """Read a song heading before explicitly labeled video context."""
    title = re.sub(r"(?i)^\s*(?:MV|music\s+video)\s*[|｜]\s*", "", title)
    caption_heading = re.match(
        r"^\s*(.+?\s+[-–—]\s+[^\[【]+?)\s*[\[【](?:歌[词詞])?字幕[\]】]", title)
    if caption_heading:
        return caption_heading[1].strip()
    heading, separator, context = title.partition("|")
    if separator:
        match = re.fullmatch(r"(?i)\s*(.+?)\s+(?:\(song\)|\d+k\s+video)\s*", heading)
        if match:
            return match[1].strip()
        # A labeled OP/ED lyric-video tail describes the work, after a
        # conventional artist-song heading. Bare pipes can belong to a song.
        if (len(re.split(r"\s+[-–—]\s+", heading.strip())) == 2
                and not re.search(r'[「『"“”《》]', heading)
                and re.fullmatch(r"(?i)\s*[^|]+?\s+[-–—]\s+(?:special\s+)?"
                                 r"(?:(?:OP|ED)\s*\d*|opening|ending)(?:\s+theme)?(?:\s+full)?"
                                 r"\s+(?:lyrics?|music)\s+video(?:\s*\[[^]]*\])?\s*", context)):
            return heading.strip()
    return title


_BRACKET_PRESENTATION = (r"(?i)字幕|歌[词詞]|伴奏|カラオケ|[纯純]享|[现現][场場]|官方|翻唱|音[乐樂][剧劇]"
                         r"|电影|電影|电视剧|電視劇|动画|動畫|4k|hd|live|official|music|audio|mv")


def _credited_lyric_title(title: str) -> tuple[str, str] | None:
    """Recognize a song credit before presentation or labeled performance context."""
    title = re.sub(r"(?i)^\s*【(?:(?:单曲|單曲)?[纯純]享(?:版)?|[现現][场場]版|\d+k(?:修[复復])?|HD)】\s*", "", title)
    match = re.fullmatch(r"\s*([^《》]+?)《([^》]+)》(.*)", title)
    if not match:
        return None
    performer = match[1].strip().rstrip("-").strip()
    bracketed = re.fullmatch(r"【([\u3040-\u30ff\u3400-\u9fff·]{2,24})】", performer)
    if bracketed and not re.search(_BRACKET_PRESENTATION, bracketed[1]):
        performer = bracketed[1]
    if (not performer or re.search(r"[【】\[\]()（）|｜]", performer)
            or performer in {"电影", "電影", "电视剧", "電視劇", "动画", "動畫", "这才是", "這才是"}):
        return None
    presentation = r"(?:official\s+)?(?:(?:music|lyric)\s+)?(?:video|mv)"
    suffix = match[3]
    presentation_only = re.fullmatch(
        rf"(?i)\s*(?:(?:\([^)]*\)|（[^）]*）|[\[［]{presentation}[\]］]|{presentation}"
        # A bare "MV" already matches the presentation form above; one way per token keeps matching linear.
        r"|(?:超清|高清)MV(?:官方发布[~～]?)?|MV官方发布[~～]?|(?:官方(?:完整版)?|完整版)\s*MV"
        r"|(?<![a-z0-9])(?:hq|hd|[48]k)(?![a-z0-9])|高音[质質])\s*)*", suffix)
    performance_context = (re.fullmatch(r"[\u3040-\u30ff\u3400-\u9fff·/、&＆\s]{2,40}", performer)
                           and re.search(r"《[^》]+》\s*(?:第\s*\d+\s*期|I\s+AM\s+A\s+SINGER)", suffix, re.IGNORECASE)
                           and re.search(r"致敬|[单單]曲[纯純]享|第\s*\d+\s*期", suffix))
    if not (presentation_only or performance_context):
        return None
    return match[2].strip(), performer


def _bracketed_lyric_credit(title: str) -> tuple[str, str] | None:
    """Read a performer【song】credit followed only by a music-video label."""
    match = re.fullmatch(r"\s*([^【】《》「」『』\"“”\[\]［］()（）|｜]+?)\s*【([^【】]+)】\s*[-–—]?\s*(.+?)\s*", title)
    # Only the bilingual "Artist Name【歌名 Song】" shape tells the song side from the artist side.
    if (not match or re.search(_BRACKET_PRESENTATION, match[2]) or re.search(r"\s[-–—]|[-–—]\s", match[1])
            or re.fullmatch(_BRACKET_PRESENTATION, match[1].strip()) or not re.search(r"[A-Za-z]", match[1])
            or not _space_bilingual_title(match[2])):
        return None
    presentation = r"(?:official\s+)?(?:(?:music|lyric)\s+)?(?:video|mv)|(?:官方(?:完整版)?|完整版)\s*MV"
    if not re.fullmatch(rf"(?i)(?:(?:[\[［(（]\s*(?:{presentation})\s*[\]］)）]|{presentation})\s*)+", match[3]):
        return None
    return match[2].strip(), match[1].strip()


def _bilingual_pipe_lyric_credit(title: str) -> tuple[list[str], str] | None:
    """Keep bilingual song fields after a separate artist credit."""
    match = re.fullmatch(
        r"\s*([^|｜「」『』\"《》]+?)\s+[-–—]\s+"
        r"([^|｜「」『』\"《》]+)\s*[|｜]\s*([^|｜「」『』\"《》]+)\s*", title)
    if not match:
        return None
    tracks = [base_lyric_title(match[index]) for index in (2, 3)]
    context = (r"(?i)\b(?:video|soundtrack|credits?|cast|lyrics?|official|album|concert|live)\b"
               r"|映画|电影|電影|主題歌|主题曲|歌詞|歌词|字幕|出演|キャスト|コンサート")
    if (not all(tracks) or any(re.search(context, track) for track in tracks)
            or not any(re.fullmatch(r"[\x20-\x7e]+", track) for track in tracks)
            or not any(re.search(r"[\u3040-\u30ff\u3400-\u9fff]", track) for track in tracks)):
        return None
    return list(dict.fromkeys([*tracks, " | ".join(tracks)])), match[1].strip()


def _literal_lyric_headings(title: str) -> list[str]:
    """Read marked title fields without assigning contextual text to an artist."""
    bracket = re.match(r"^\s*【([^】]+)】", title)
    if bracket:
        # The triple separator explicitly separates a work heading from a song.
        parts = re.split(r"\s*(?:-{3,}|–{2,}|—{2,})\s*", bracket[1])
        if len(parts) == 2 and all(part.strip() for part in parts):
            return [parts[1].strip()]
        tail = title[bracket.end():]
        if (re.match(r"(?i)^\s*MV\s*[|｜]", tail)
                and re.search(r"片[头頭尾](?:主题|主題)?曲|主题曲|主題曲", tail)
                and not re.search(r"(?i)字幕|歌[词詞]|\bHD\b|\d+K|[纯純]享|[现現][场場]", bracket[1])):
            return [bracket[1].strip()]
    parts = [part.strip() for part in re.split(r"[|｜]", title)]
    if (len(parts) >= 3 and all(parts[:2])
            and all(re.match(r"(?i)^(?:hi[- ]?res|无损音频|無損音頻|出自|[选選]自)", part)
                    for part in parts[2:])
            and any(re.search(r"[\u3040-\u30ff\u3400-\u9fff]", part) for part in parts[:2])
            and any(re.fullmatch(r"[\x20-\x7e]+", part) for part in parts[:2])):
        return list(dict.fromkeys(parts[:2]))
    presentation = re.fullmatch(
        r"\s*([\u3040-\u30ff\u3400-\u9fff·]{1,40})[-–—]([\u3040-\u30ff\u3400-\u9fff·]{1,40})"
        r"\s+(?:(?:歌[词詞]|伴奏)\s*)+", title)
    if presentation:
        # No-space credits have no evidenced direction. Search both literal
        # fields as titles without promoting either one to a performer.
        return list(dict.fromkeys([presentation[1], presentation[2]]))
    return []


def _strip_lyric_presentation_suffix(title: str) -> str:
    """Strip explicit trailing lyric-display labels after a nonempty title."""
    match = re.search(r"(?i)\s+(?:(?:动态歌词|動態歌詞|拼音歌词|拼音歌詞)(?:\s+PINYIN(?:\s+LYRICS?)?)?"
                      r"|PINYIN\s+LYRICS?)\s*$", title)
    prefix = title[:match.start()].rstrip() if match else ""
    return prefix if prefix and not re.search(r"[-–—]\s*$", prefix) else title


def selected_lyric_identity(title: str, metadata: dict) -> tuple[str, str]:
    """Separate a selected song title from presentation tags and performer hints."""
    title = _lyric_title_heading(title)
    artist = metadata.get("furigana_artist") or metadata.get("artist") or metadata.get("creator") or ""
    if not isinstance(artist, str):
        artist = ""
    if not artist:
        topic = re.fullmatch(r"(.+?)\s+-\s+Topic", str(metadata.get("uploader") or ""), re.IGNORECASE)
        artist = topic[1].strip() if topic else ""
    literal_headings = _literal_lyric_headings(title)
    if literal_headings:
        track = metadata.get("track") or metadata.get("track_name") or literal_headings[0]
        return base_lyric_title(track), artist.strip()
    parenthesized_credit = _parenthesized_lyric_credit(title)
    if parenthesized_credit:
        track = metadata.get("track") or metadata.get("track_name") or parenthesized_credit[0]
        return base_lyric_title(track), (artist or parenthesized_credit[1]).strip()
    credited_title = _credited_lyric_title(title) or _bracketed_lyric_credit(title)
    if credited_title:
        track = metadata.get("track") or metadata.get("track_name") or credited_title[0]
        # A bilingual credit searches its first literal title, as below.
        return (lyric_title_variants(track, bilingual=True) or [""])[0], (artist or credited_title[1]).strip()
    soundtrack = _soundtrack_lyric_identity(title)
    if soundtrack and (not artist or _normalized_positions(artist)[0] != _normalized_positions(soundtrack[0])[0]):
        track = metadata.get("track") or metadata.get("track_name") or soundtrack[0]
        return base_lyric_title(track), (artist or soundtrack[1]).strip()
    promoted_track = _promotion_lyric_track(title)
    if promoted_track:
        track = metadata.get("track") or metadata.get("track_name") or promoted_track
        return base_lyric_title(track), artist.strip()
    bilingual_credit = _bilingual_pipe_lyric_credit(title)
    if bilingual_credit:
        track = metadata.get("track") or metadata.get("track_name") or bilingual_credit[0][0]
        return base_lyric_title(track), (artist or bilingual_credit[1]).strip()
    quoted = _quoted_lyric_titles(title)
    track = next((part.strip() for part in quoted if not _QUOTED_PRESENTATION.search(part)), "")
    if not track:
        track = str(metadata.get("track") or metadata.get("track_name") or "").strip()
    # A leading song heading supplies its title, not the following performer
    # prose. OP/ED separators instead identify a work heading before the song.
    heading = re.match(r"^\s*《([^》]+)》", title)
    song_heading = bool(heading and not re.match(
        r"(?i)^\s*(?:(?:OP|ED)\s*\d*|opening|ending)\s*-", title[heading.end():]))
    if song_heading and not track:
        track = heading[1].strip()
    cleaned = " ".join(re.sub(r"\([^)]*\)|（[^）]*）|\[[^]]*\]|［[^］]*］|【[^】]*】", " ", title).split())
    context_free = re.sub(r"《[^》]*》", "", cleaned)
    if context_free.strip():
        cleaned = context_free
    cleaned = _strip_lyric_presentation_suffix(cleaned)
    cleaned = re.sub(r"(?i)\bofficial\b|\bmusic\s+video\b|\blyrics?\b|\bmv\b|\b4k\b|\bhd\b", "", cleaned).strip(" -")
    parts = [part.strip() for part in re.split(r"\s+[-–—]\s*|\s*[-–—]\s+", cleaned) if part.strip()]
    if quoted and track:
        # Hyphens inside a quoted song cannot identify its performer. Only a
        # performer prefix outside the quoted title supplies that hint.
        quote = _LYRIC_TITLE_QUOTES.search(cleaned)
        before_quote = cleaned[:quote.start()] if quote else cleaned
        if not artist and re.search(r"\s+[-–—]\s*$", before_quote):
            prefix = before_quote.strip().rstrip("-–—").strip()
            credit = re.split(r"\s+[-–—]\s*|\s*[-–—]\s+", prefix)[-1].strip()
            if not re.fullmatch(r"(?i)(?:OP|ED)\s*\d*|opening|ending", credit):
                artist = credit
        elif not artist:
            # An uploader supplies evidence only when the title repeats its
            # name before the song, without introduction prose or other context.
            original_quote = _LYRIC_TITLE_QUOTES.search(title)
            uploader = metadata.get("uploader")
            prefix = title[:original_quote.start()].strip() if original_quote else ""
            prefix_identity = _normalized_positions(prefix)[0]
            presentation = r"(?:official\s+)?(?:(?:music|lyric)\s+)?(?:video|mv)"
            suffix = title[original_quote.end():] if original_quote else ""
            if (prefix_identity and isinstance(uploader, str)
                    and prefix_identity == _normalized_positions(uploader)[0]
                    and re.fullmatch(rf"(?i)\s*(?:(?:\({presentation}\)|\[{presentation}\]|{presentation})\s*)*", suffix)):
                artist = prefix
    theme_role = bool(parts and re.fullmatch(r"(?i)(?:OP|ED)\s*\d*|opening|ending", parts[0]))
    if len(parts) >= 2 and not (quoted and track) and not song_heading:
        # Concert descriptions can precede performer, original title and
        # translated title. The later translation must not replace the song.
        context = (len(parts[0].split()) > 1 and bool(re.search(
            r"(?i)\blive\b|\bconcert\b|\bperformance\b|ライブ|コンサート", parts[0])))
        first_track = 2 if context and len(parts) >= 3 else 1
        if (not track and len(parts) == 2 and artist
                and _normalized_positions(parts[-1])[0] == _normalized_positions(artist)[0]):
            # A known performer on the right disambiguates song - artist.
            track = parts[0]
        if not track:
            track = parts[first_track]
        if not artist and not theme_role:
            artist = parts[first_track - 1]
    prefix = re.match(r"^\s*【([^】]+)】", title)
    if (not artist and not theme_role and prefix and cleaned and len(prefix[1].strip()) <= 40
            and not re.search(_BRACKET_PRESENTATION, prefix[1])):
        artist = prefix[1].strip()
    if " - " in cleaned and not track:
        performer, bare_track = cleaned.split(" - ", 1)
        if not artist:
            artist = performer.strip()
        if _normalized_positions(performer)[0] == _normalized_positions(artist)[0]:
            cleaned = bare_track.strip()
    if not track:
        track = cleaned or (prefix[1].strip() if prefix else "")
    if not quoted and not (metadata.get("track") or metadata.get("track_name")):
        track = re.sub(r"\s+歌いました\s*$", "", track)
    track = _FEATURE_CREDIT.sub("", re.sub(r"\s*(?:完整版|完全版)\s*$", "", track).strip())
    variants = lyric_title_variants(track)
    return (variants[0] if variants else ""), artist.strip()


def lyric_title_candidates(title: str, metadata: dict) -> list[str]:
    """Retain literal title interpretations without turning a guessed credit into a constraint."""
    title = _lyric_title_heading(title)
    selected, _ = selected_lyric_identity(title, metadata)

    def unique(values):
        return list(dict.fromkeys(value.strip() for value in values if isinstance(value, str) and value.strip()))

    explicit = metadata.get("track") or metadata.get("track_name")
    parenthesized_credit = _parenthesized_lyric_credit(title)
    if parenthesized_credit:
        tracks = ([explicit] if isinstance(explicit, str) else []) + [parenthesized_credit[0]]
        return unique(value for track in tracks for value in lyric_title_variants(track))
    quoted = [part.strip() for part in _quoted_lyric_titles(title)
              if not _QUOTED_PRESENTATION.search(part)]
    if explicit or quoted:
        return unique(value for track in ([explicit] if isinstance(explicit, str) else []) + quoted
                      for value in lyric_title_variants(track))
    literal_headings = _literal_lyric_headings(title)
    if literal_headings:
        return unique(value for track in literal_headings for value in lyric_title_variants(track))
    credited_title = _credited_lyric_title(title) or _bracketed_lyric_credit(title)
    if credited_title:
        return lyric_title_variants(credited_title[0], bilingual=True)
    bilingual_credit = _bilingual_pipe_lyric_credit(title)
    if bilingual_credit:
        return bilingual_credit[0]

    cleaned = " ".join(re.sub(r"\([^)]*\)|（[^）]*）|\[[^]]*\]|［[^］]*］|【[^】]*】", " ", title).split())
    cleaned = _strip_lyric_presentation_suffix(cleaned)
    cleaned = re.sub(r"(?i)\bofficial\b|\bmusic\s+video\b|\blyrics?\b|\bmv\b|\b4k\b|\bhd\b", "", cleaned).strip(" -")
    cleaned = re.sub(r"\s+歌いました\s*$|\s*(?:完整版|完全版)\s*$", "", cleaned).strip()
    cleaned = _FEATURE_CREDIT.sub("", cleaned)
    parts = unique(re.split(r"\s+[-–—/]\s*|\s*[-–—/]\s+", cleaned))
    theme_role = bool(parts and re.fullmatch(r"(?i)(?:OP|ED)\s*\d*|opening|ending", parts[0]))
    concert = bool(len(parts) >= 3 and len(parts[0].split()) > 1 and re.search(
        r"(?i)\blive\b|\bconcert\b|\bperformance\b|ライブ|コンサート", parts[0]))
    if (_promotion_lyric_track(title) or _soundtrack_lyric_identity(title)
            or re.match(r"^\s*《", title) or theme_role or concert):
        return lyric_title_variants(selected)

    artist = metadata.get("furigana_artist") or metadata.get("artist") or metadata.get("creator") or ""
    if not isinstance(artist, str):
        artist = ""
    if not artist:
        topic = re.fullmatch(r"(.+?)\s+-\s+Topic", str(metadata.get("uploader") or ""), re.IGNORECASE)
        artist = topic[1].strip() if topic else ""
    artist_key = _normalized_positions(artist)[0]
    stripped = False
    while len(parts) > 1 and artist_key and _normalized_positions(parts[0])[0] == artist_key:
        parts.pop(0)
        stripped = True
    while len(parts) > 1 and artist_key and _normalized_positions(parts[-1])[0] == artist_key:
        parts.pop()
        stripped = True
    if stripped:
        cleaned = " - ".join(parts)
        if re.fullmatch(r"《[^》]+》", cleaned):
            return lyric_title_variants(selected)
    variants = lyric_title_variants(cleaned)
    # With a known performer, both bilingual fields describe the song. Without
    # that evidence keep the conventional parse first, but try either side.
    if stripped or artist_key and len(variants) > 1:
        return unique([*variants[:-1], *parts, cleaned] if len(variants) > 1 else [*parts, cleaned])
    return unique([selected, *parts, cleaned])


def _track(title, metadata):
    return selected_lyric_identity(title, metadata)[0]


def _search(track, artist=""):
    url = "https://utaten.com/search?" + urlencode({"title": track, "artist_name": artist, "sort": "popular_sort"})
    content, _ = _fetch(url)
    tree = _Document(content).root
    urls = []
    track_key = _normalized_positions(base_lyric_title(track))[0]
    # Search pages include recommendations outside the actual result titles.
    # Neither those links nor substring matches establish the requested song.
    for heading in _nodes(tree):
        if not heading.has_class("searchResult__title"):
            continue
        for node in _nodes(heading):
            value = urljoin("https://utaten.com", node.attrs.get("href", ""))
            # Result anchors append plain-text work notes that the detail
            # page separates into its excluded subtitle element.
            result_title = base_lyric_title(_text(node))
            if (node.tag == "a" and _normalized_positions(result_title)[0] == track_key
                    and _safe_url(value) and re.fullmatch(r"/lyric/[A-Za-z0-9_-]+/", urlsplit(value).path)):
                if value not in urls:
                    urls.append(value)
    return urls[:3]


def fetch_furigana_pages(title: str, metadata: dict) -> dict:
    """Fetch at most three public publisher pages in parallel; no cookies or browser fallback."""
    from concurrent.futures import ThreadPoolExecutor

    fetched = {"search_blocked": False, "diagnostics": [], "pages": []}
    candidates = []
    tracks = lyric_title_candidates(title, metadata)
    # Bilingual video titles can put a romanized alias in the conventional
    # song position. Search the retained Japanese title before that alias.
    tracks.sort(key=lambda track: not re.search(r"[\u3040-\u30ff\u3400-\u9fff]", track))
    track_keys = {_normalized_positions(track)[0] for track in tracks}
    try:
        for url in metadata.get("furigana_candidate_urls", []):
            if isinstance(url, str) and _safe_url(url) and re.fullmatch(r"/lyric/[A-Za-z0-9_-]+/", urlsplit(url).path):
                if url not in candidates:
                    candidates.append(url)
        if len(candidates) < 3:
            # A selected LRCLIB candidate may be a cover; its artist is not
            # evidence of the selected video's performer. Only an explicit
            # trusted publisher artist narrows this search.
            artist = metadata.get("furigana_artist") or ""
            searches = [(track, name) for track in tracks for name in dict.fromkeys((artist, ""))]
            for track, name in searches[:3]:
                for url in _search(track, name):
                    if url not in candidates:
                        candidates.append(url)
                if len(candidates) >= 3:
                    break
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as error:
        fetched["diagnostics"].append("Publisher search unavailable")
        fetched["search_blocked"] = isinstance(error, HTTPError) and error.code in (403, 429)

    def page(url):
        attempt = {"url": url, "status": "unavailable"}
        try:
            content, final_url = _fetch(url)
            document = parse_utaten_html(content, final_url)
            attempt.update(title=document["source"]["title"], artist=document["source"]["artist"])
            if _normalized_positions(document["source"]["title"])[0] not in track_keys:
                attempt["status"] = "title_mismatch"
            elif (metadata.get("furigana_artist")
                  and _normalized_positions(document["source"]["artist"])[0] != _normalized_positions(metadata["furigana_artist"])[0]):
                attempt["status"] = "artist_mismatch"
            else:
                attempt.update(status="fetched", document=document)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as error:
            if isinstance(error, HTTPError) and error.code in (403, 429):
                attempt["status"] = "blocked"
        return attempt

    if candidates:
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="furigana-page") as executor:
            fetched["pages"] = list(executor.map(page, candidates[:3]))
    return fetched
