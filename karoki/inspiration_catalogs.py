"""Read song ideas from public karaoke collections without playback credentials."""

from __future__ import annotations

from html.parser import HTMLParser
import json
import time
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen


COLLECTIONS = {
    "classics": ("卡拉 OK 经典", "https://www.karafun.com/karaoke/playlist/karaoke-classics-68/"),
    "party": ("派对嗨歌", "https://www.karafun.com/karaoke/playlist/dance-party-5/"),
    "duets": ("情歌对唱", "https://www.karafun.com/karaoke/playlist/love-duets-76/"),
    "english": ("英文怀旧", "https://www.karafun.com/karaoke/playlist/80s-english-hits-70/"),
    "french": ("法国精选", "https://www.karafun.com/karaoke/playlist/made-in-france-42/"),
    "anime": ("日语动漫", "https://www.joysound.com/web/karaoke/ranking/anime/weekly"),
}
_MAX_BYTES = 2_000_000
_MAX_PAGES = 4
_MAX_FETCH_SECONDS = 25


def _text(value):
    return " ".join(value.split()) if isinstance(value, str) else ""


def _song(title, artist):
    title, artist = _text(title), _text(artist)
    if not title or not artist:
        return None
    return {"title": title, "artist": artist, "query": f"{title} {artist}"}


class _KaraFunSongs(HTMLParser):
    """Only paired title/artist anchors inside each catalogue song row count."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.songs = []
        self.depth = 0
        self.row_depth = None
        self.row = {}
        self.field = None
        self.parts = []
        self.next_page = None

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        if tag == "a" and "next" in (attributes.get("rel") or "").split():
            self.next_page = attributes.get("href")
        if tag == "div":
            self.depth += 1
            if self.row_depth is None and "song" in classes:
                self.row_depth = self.depth
                self.row = {}
        if tag == "a" and self.row_depth is not None:
            if "text-label-title" in classes:
                self.field = "title"
            elif "text-label-subtitle" in classes:
                self.field = "artist"
            else:
                self.field = None
            self.parts = []

    def handle_data(self, data):
        if self.field is not None:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.field is not None:
            self.row[self.field] = "".join(self.parts)
            self.field = None
        if tag == "div":
            if self.row_depth == self.depth:
                song = _song(self.row.get("title"), self.row.get("artist"))
                if song:
                    self.songs.append(song)
                self.row_depth = None
                self.field = None
            self.depth -= 1


class _JsonLdScripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []
        self.parts = None

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("type") == "application/ld+json":
            self.parts = []

    def handle_data(self, data):
        if self.parts is not None:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.parts is not None:
            self.scripts.append("".join(self.parts))
            self.parts = None


def _item_lists(value):
    if isinstance(value, dict):
        if value.get("@type") == "ItemList":
            yield value
        for child in value.values():
            yield from _item_lists(child)
    elif isinstance(value, list):
        for child in value:
            yield from _item_lists(child)


def _joysound_songs(document):
    parser = _JsonLdScripts()
    parser.feed(document)
    songs = []
    for script in parser.scripts:
        try:
            data = json.loads(script)
        except ValueError:
            continue
        for listing in _item_lists(data):
            for entry in listing.get("itemListElement", []):
                item = entry.get("item") if isinstance(entry, dict) else None
                if not isinstance(item, dict) or item.get("@type") != "MusicRecording":
                    continue
                artists = item.get("byArtist")
                if isinstance(artists, dict):
                    artists = [artists]
                artist = " / ".join(_text(person.get("name")) for person in artists or []
                                    if isinstance(person, dict) and _text(person.get("name")))
                song = _song(item.get("name"), artist)
                if song:
                    songs.append(song)
    return songs


def _next_karafun_page(href, source_url, page_number):
    """Follow the site's next link only within this configured playlist."""
    source = urlsplit(source_url)
    candidate = urlsplit(urljoin(source_url, href))
    if ((candidate.scheme, candidate.netloc, candidate.path) != (source.scheme, source.netloc, source.path)
            or candidate.fragment or candidate.query != f"page={page_number}"):
        return None
    return candidate.geturl()


def fetch_collection(source_id, *, timeout=10, limit=100):
    """Read up to 100 genuine songs from a bounded public catalogue traversal."""
    metadata = COLLECTIONS.get(source_id)
    if metadata is None:
        return {"id": source_id, "title": "", "status": "FAIL", "songs": [], "source_url": None}
    title, url = metadata
    report = {"id": source_id, "title": title, "status": "FAIL", "songs": [], "source_url": url}
    selected, seen = [], set()
    try:
        limit = max(1, min(100, limit))
        deadline = time.monotonic() + _MAX_FETCH_SECONDS
        next_url = url
        for page_number in range(1, _MAX_PAGES + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return report | {"songs": selected}
            request = Request(next_url, headers={"User-Agent": "Karoki/0.1 Song-Inspiration"})
            with urlopen(request, timeout=min(timeout, remaining)) as response:
                raw = response.read(_MAX_BYTES + 1)
            if len(raw) > _MAX_BYTES:
                return report | {"songs": selected}
            document = raw.decode("utf-8")
            if source_id == "anime":
                songs = _joysound_songs(document)
                next_page = None
            else:
                parser = _KaraFunSongs()
                parser.feed(document)
                songs, next_page = parser.songs, parser.next_page
            for song in songs:
                identity = (song["title"].casefold(), song["artist"].casefold())
                if identity in seen:
                    continue
                seen.add(identity)
                selected.append(song)
                if len(selected) >= limit:
                    return report | {"status": "PASS", "songs": selected}
            if not next_page:
                break
            next_url = _next_karafun_page(next_page, url, page_number + 1)
            if next_url is None or page_number == _MAX_PAGES:
                return report | {"songs": selected}
        return report | {"status": "PASS" if selected else "NO_RESULTS", "songs": selected}
    except Exception:
        # Upstream markup and network errors must not expose response bodies or URLs.
        return report | {"songs": selected}
