"""Read maintained song ideas from the official public Holiday KTV rankings."""

import json
import time
from urllib.parse import unquote
from urllib.request import Request, urlopen


API_URL = "https://www.holiday.com.tw/Ashx/SongInfo.ashx"
COLLECTIONS = {
    "holiday-mandarin-top": {
        "title": "国语热门",
        "ltype": "tc",
        "source_url": "https://www.holiday.com.tw/SongInfo/SongList.aspx?st=top&lt=tc",
    },
    "holiday-mandarin-new": {
        "title": "国语新歌排行",
        "ltype": "nc",
        "source_url": "https://www.holiday.com.tw/SongInfo/SongList.aspx?st=top&lt=nc",
    },
}
MAX_RESPONSE_BYTES = 512 * 1024


def _read_page(ltype, page, timeout):
    # This is the read-only request used by the site's public SongList script.
    request = Request(API_URL,
        data=json.dumps([{"m": "top", "ltype": ltype, "page": page}]).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
                 "User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=timeout) as response:
        if response.geturl() != API_URL:
            raise ValueError("Unexpected catalogue response URL")
        payload = response.read(MAX_RESPONSE_BYTES + 1)
    if len(payload) > MAX_RESPONSE_BYTES:
        raise ValueError("Catalogue response too large")
    decoded = json.loads(payload)
    if (not isinstance(decoded, list) or len(decoded) != 1 or not isinstance(decoded[0], dict)
            or decoded[0].get("Ok") != "1" or not isinstance(decoded[0].get("DataList"), list)):
        raise ValueError("Unexpected catalogue response")
    return decoded[0]


def _text(value):
    if not isinstance(value, str):
        return ""
    return " ".join(unquote(value, errors="strict").split())


def _period(report):
    start, end = _text(report.get("sdate")), _text(report.get("edate"))
    return {"start": start, "end": end} if start and end else None


def fetch_collection(source_id, *, timeout=10, limit=100):
    """Return song metadata for searching available versions, without playback."""
    collection = COLLECTIONS.get(source_id) if isinstance(source_id, str) else None
    response = {"id": source_id, "title": collection["title"] if collection else None,
                "status": "FAIL", "songs": [],
                "source_url": collection["source_url"] if collection else None}
    try:
        if collection is None:
            raise ValueError("Unsupported collection")
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise ValueError("Invalid catalogue limit")
        count = min(100, limit)
        deadline = time.monotonic() + 25
        first = _read_page(collection["ltype"], 1, timeout)
        rows = list(first["DataList"])
        period = _period(first)
        pages = first.get("Page")
        max_page = pages[0].get("MaxPage") if isinstance(pages, list) and pages and isinstance(pages[0], dict) else 1
        page_count = min(5, max_page) if isinstance(max_page, int) and not isinstance(max_page, bool) and max_page > 1 else 1
        for page in range(2, page_count + 1):
            if len(rows) >= count or not rows:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Catalogue pagination timed out")
            following = _read_page(collection["ltype"], page, min(timeout, remaining))
            if _period(following) != period:
                raise ValueError("Catalogue changed during pagination")
            if not following["DataList"]:
                break
            rows.extend(following["DataList"])
        songs, seen = [], set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            title, artist = _text(row.get("songname")), _text(row.get("singer"))
            key = (title.casefold(), artist.casefold())
            if not title or not artist or key in seen:
                continue
            seen.add(key)
            songs.append({"title": title, "artist": artist, "query": f"{title} {artist}"})
            if len(songs) == count:
                break
        if rows and not songs:
            raise ValueError("Catalogue contains no usable song metadata")
        response.update(status="PASS" if songs else "NO_RESULTS", songs=songs)
        if period:
            response["period"] = period
    except Exception as error:
        # Upstream messages and exception details can contain URLs or private data.
        response["error"] = type(error).__name__
    return response
