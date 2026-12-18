"""Resolve explicitly shared provider videos without opening a browser."""

from __future__ import annotations

import html
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urljoin, urlsplit
import urllib.request


YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}
BILIBILI_HOSTS = {"bilibili.com", "www.bilibili.com", "m.bilibili.com", "mobile.bilibili.com"}
SHORT_HOSTS = {"b23.tv", "www.b23.tv"}
REDIRECT_TIMEOUT = 15
MAX_REDIRECTS = 4
SHORT_LINK_TIMEOUT = "短链接解析超时，请改用完整视频链接。"
SHORT_LINK_UNREACHABLE = "短链接暂时无法读取，请稍后重试或使用完整链接。"
METADATA_TIMEOUT = 30


class ShortLinkUnavailable(ValueError):
    """The short-link service could not answer reliably."""


def _parts(url: str, *, extra_hosts=frozenset()):
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.hostname not in YOUTUBE_HOSTS | BILIBILI_HOSTS | SHORT_HOSTS | extra_hosts
                or parsed.username is not None or parsed.password is not None or parsed.port not in (None, 443)
                or re.search(r"[\x00-\x20\x7f]", url)):
            raise ValueError
        return parsed
    except ValueError:
        raise ValueError("请使用 YouTube 或哔哩哔哩的 HTTPS 视频链接。") from None


def _canonical(url: str) -> dict:
    parsed = _parts(url)
    query = parse_qs(parsed.query)
    if parsed.hostname in YOUTUBE_HOSTS:
        if parsed.hostname == "youtu.be":
            identity = parsed.path.strip("/")
        elif parsed.path.rstrip("/") == "/watch" and len(query.get("v", [])) == 1:
            identity = query["v"][0]
        else:
            # /live/<id> is the share link of a past stream; resolve_url still refuses current or upcoming ones.
            match = re.fullmatch(r"/(?:shorts|embed|live|v)/([A-Za-z0-9_-]{11})/?", parsed.path)
            identity = match[1] if match else ""
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", identity):
            raise ValueError("请提供单个 YouTube 视频链接。")
        return {"provider": "youtube", "video_id": identity, "subitem_id": None,
                "source_url": f"https://www.youtube.com/watch?v={identity}"}
    if parsed.hostname in BILIBILI_HOSTS:
        match = re.fullmatch(r"/video/(BV[0-9A-Za-z]{10}|[aA][vV][0-9]+)/?", parsed.path)
        parts = query.get("p", ["1"])
        if not match or len(parts) != 1 or not re.fullmatch(r"[1-9][0-9]{0,3}", parts[0]):
            raise ValueError("请提供哔哩哔哩视频链接，分集编号需在 1–9999 之间。")
        identity = match[1]
        if identity[:2].lower() == "av":
            identity = "av" + identity[2:]
        part = parts[0]
        return {"provider": "bilibili", "video_id": identity, "subitem_id": f"p{part}",
                "source_url": f"https://www.bilibili.com/video/{identity}/?p={part}"}
    raise ValueError("短链接尚未解析为视频。")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _expand_short(url: str, *, destination_hosts=BILIBILI_HOSTS) -> str:
    opener = urllib.request.build_opener(_NoRedirect())
    deadline = time.monotonic() + REDIRECT_TIMEOUT
    seen = set()
    for _ in range(MAX_REDIRECTS):
        parsed = _parts(url)
        if parsed.hostname not in SHORT_HOSTS or not re.fullmatch(r"/[A-Za-z0-9]{1,32}/?", parsed.path):
            raise ValueError("这个哔哩哔哩短链接无法解析为视频。")
        url = f"https://{parsed.hostname}{parsed.path}"
        if url in seen:
            raise ValueError("短链接重复跳转，请改用完整视频链接。")
        seen.add(url)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ShortLinkUnavailable(SHORT_LINK_TIMEOUT)
        try:
            try:
                response = opener.open(urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"}),
                                       timeout=min(5, remaining))
            except HTTPError as error:
                response = error
            if response.getcode() == 405:
                response.close()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ShortLinkUnavailable(SHORT_LINK_TIMEOUT)
                try:
                    response = opener.open(urllib.request.Request(url, method="GET", headers={"User-Agent": "Mozilla/5.0"}),
                                           timeout=min(5, remaining))
                except HTTPError as error:
                    response = error
            try:
                status = response.getcode()
                if status in (408, 429) or 500 <= status < 600:
                    raise ShortLinkUnavailable(SHORT_LINK_UNREACHABLE)
                if status not in (301, 302, 303, 307, 308) or not response.headers.get("Location"):
                    raise ValueError("短链接未返回视频地址，请改用完整链接。")
                destination = urljoin(url, response.headers["Location"])
            finally:
                response.close()
            target = _parts(destination, extra_hosts=destination_hosts)
            if target.hostname in destination_hosts:
                return destination
            if target.hostname not in SHORT_HOSTS:
                raise ValueError("短链接没有指向哔哩哔哩视频。")
            url = destination
        except OSError:
            raise ShortLinkUnavailable(SHORT_LINK_UNREACHABLE) from None
    raise ValueError("短链接跳转过多，请改用完整视频链接。")


def _one_shared_url(text: str) -> str | None:
    if not isinstance(text, str):
        return None
    urls = re.findall(r"https?://[^\s<>\"'「」【】]+", html.unescape(text))
    return urls[0].rstrip(".,，。!！;；:：)）]}") if len(urls) == 1 else None


def parse_url(text: str) -> dict:
    """Parse one shared URL; only b23 expansion performs bounded HTTP requests."""
    if not isinstance(text, str) or not text.strip() or len(text) > 8192:
        raise ValueError("请粘贴一个视频链接。")
    url = _one_shared_url(text)
    if not url:
        raise ValueError("请只提供一个 YouTube 或哔哩哔哩视频链接。")
    if _parts(url).hostname in SHORT_HOSTS:
        url = _expand_short(url)
    return _canonical(url)


# YouTube asks some networks (often shared company or datacenter IPs) to sign in before any download.
YOUTUBE_BOT_CHECK = re.compile(r"(?i)confirm you.?re not a bot")
YOUTUBE_BOT_CHECK_MESSAGE = "YouTube 要求验证当前网络。请换个网络（例如手机热点）后重试，或改用哔哩哔哩的版本。"


class YouTubeBotCheck(ValueError):
    """YouTube requested verification for the current network."""


def _read_metadata(url: str) -> dict:
    return _yt_dlp_metadata(url, "--no-playlist")


def _yt_dlp_metadata(url: str, *options: str) -> dict:
    command = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-cache-dir", "--no-plugin-dirs",
               *options, "--skip-download", "--dump-single-json",
               "--quiet", "--no-warnings", "--socket-timeout", "10", "--retries", "0",
               "--extractor-retries", "0"]
    node = shutil.which("node")
    if node:
        command.extend(["--js-runtimes", f"node:{node}"])
    command.append(url)
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, start_new_session=True)
    if os.name == "nt":
        from karoki.windows_runtime import ProcessJob
        try:
            job = ProcessJob(process.pid)
        except Exception:
            process.kill()
            process.communicate()
            raise
    try:
        output, errors = process.communicate(timeout=METADATA_TIMEOUT)
    except subprocess.TimeoutExpired:
        try:
            if os.name == "nt":
                job.stop()
            else:
                os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.communicate()
        raise ValueError("读取视频信息超时，请稍后重试。") from None
    finally:
        if os.name == "nt":
            job.stop()
    if process.returncode and YOUTUBE_BOT_CHECK.search(errors or ""):
        raise YouTubeBotCheck(YOUTUBE_BOT_CHECK_MESSAGE)
    if process.returncode or len(output) > 12 * 1024 ** 2:
        raise ValueError("暂时无法读取这个视频，请检查链接或稍后重试。")
    try:
        document = json.loads(output)
        if not isinstance(document, dict):
            raise ValueError
        return document
    except (ValueError, TypeError):
        raise ValueError("视频来源没有返回有效信息，请稍后重试。") from None


def resolve_url(text: str, root: Path) -> dict:
    """Read real metadata and publish a native one-result search report."""
    from scripts.probe_sources import run_id, timestamp, verify_extracted_identity
    identity = parse_url(text)
    try:
        info = _read_metadata(identity["source_url"])
    except OSError:
        raise ValueError("视频信息服务暂不可用，请稍后重试。") from None
    if info.get("_type") in ("playlist", "multi_video") or info.get("entries") is not None:
        raise ValueError("请提供单个视频，不能导入播放列表。")
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        raise ValueError("暂不支持直播或尚未开始的视频。")
    try:
        verify_extracted_identity(identity, info)
    except RuntimeError:
        raise ValueError("来源返回了其他视频或分集，请改用完整视频链接。") from None
    if identity["provider"] == "bilibili" and identity["video_id"].startswith("av"):
        # Search results name the same video by its verified BV ID; share one recording identity.
        video_id = re.fullmatch(r"(BV[0-9A-Za-z]{10})(?:_p[1-9]\d*)?", info["id"])[1]
        identity |= {"video_id": video_id,
                     "source_url": f"https://www.bilibili.com/video/{video_id}/?p={identity['subitem_id'][1:]}"}
    title = " ".join(str(info.get("title") or "").split())
    duration = info.get("duration")
    if (not title or isinstance(duration, bool) or not isinstance(duration, (int, float))
            or not math.isfinite(duration) or duration <= 0):
        raise ValueError("视频缺少完整的标题或时长信息，请换一个链接。")
    identifier = run_id("search")
    thumbnail = str(info.get("thumbnail") or "")
    picture = urlsplit(thumbnail)
    thumbnail = (f"https://{picture.netloc}{picture.path}" if picture.scheme == "https"
                 and not picture.username and not picture.password else None)
    selected = identity | {"title": title, "uploader": info.get("uploader") or info.get("channel"),
                           "duration_ms": round(duration * 1000), "thumbnail_url": thumbnail,
                           "search_id": identifier, "_index": 1, "rank_in_provider": 1, "media_kind": "video"}
    for name in ("artist", "artists", "album", "track"):
        if info.get(name):
            selected[name] = info[name]
    selected["metadata"] = {"status": "PASS", "identity_check": "PASS", "id": info["id"],
                            "title": title, "duration_seconds": duration, "uploader": selected["uploader"]}
    report = {"schema_version": 1, "run_id": identifier, "created_at": timestamp(),
              "query": identity["source_url"], "language": None, "origin": "direct_url",
              "providers": {identity["provider"]: {"provider": identity["provider"], "status": "PASS",
                            "results": [selected], "ordering": "Explicitly shared recording; verified extractor identity"}}}
    directory = Path(root).resolve() / "data/probes"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{identifier}.json"
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(target)
    return selected
