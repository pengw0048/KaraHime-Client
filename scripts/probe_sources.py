#!/usr/bin/env python3
"""Real site search and selected-item media probes; all assets stay in data/.

Examples:
  .venv/bin/python scripts/probe_sources.py search 'Aimer カタオモイ' --limit 5 --language ja
  .venv/bin/python scripts/probe_sources.py media SEARCH_RUN_ID --provider youtube --index 1

Upstream APIs: https://playwright.dev/python/docs/api/class-browsertype
and https://github.com/yt-dlp/yt-dlp#embedding-yt-dlp
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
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
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
DATA = ROOT / "data"
PROBES = DATA / "probes"
PROVIDERS = ("youtube", "bilibili", "youtube_music")
SELECTORS = {
    "youtube": "ytd-video-renderer",
    "bilibili": ".bili-video-card, .video-list-item, .video-item",
}

# Read only result-card fields, never save page DOM, cookies, or request headers.
CARD_FIELDS = r"""cards => cards.map(card => {
  const youtube = card.tagName.toLowerCase() === 'ytd-video-renderer';
  const anchor = card.querySelector(youtube ? 'a#video-title' : 'a[href*="/video/"]');
  const title = card.querySelector('h3, .bili-video-card__info--tit');
  const uploader = card.querySelector(youtube ? '#channel-name a' :
    '.bili-video-card__info--author, .up-name, .up-name a');
  const duration = card.querySelector(youtube ? 'ytd-thumbnail-overlay-time-status-renderer' :
    '.bili-video-card__stats__duration, .so-imgTag_rb, .duration');
  const img = card.querySelector('img');
  return {url: anchor?.href, title: anchor?.getAttribute('title') || title?.innerText || anchor?.innerText,
    uploader: uploader?.innerText, duration: duration?.innerText,
    thumbnail: img?.currentSrc || img?.src};
})"""


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def run_id(kind: str) -> str:
    return f"{kind}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}"


def public_error(error: Any) -> str:
    """Keep useful failure text without persisting signed URLs or credentials."""
    message = re.sub(r"\x1b\[[0-9;]*m", "", str(error))
    message = re.sub(r"https?://\S+", "[URL omitted]", message)
    message = re.sub(r"""(?i)\b((?:proxy-)?authorization|(?:set-)?cookie)["']?[ \t]*[:=][ \t]*(?:"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'|[^\r\n]*)""",
                     r"\1=[redacted]", message)
    message = re.sub(r"""(?i)((?<![a-z0-9_-])[a-z0-9_-]*(?:token|cookie|signature|password|secret)|\b(?:sig|api_key|sessdata))["']?[ \t]*[:=][ \t]*(?:"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'|[^\s,;]+)""",
                     r"\1=[redacted]", message)
    return message[:1200]


def duration_ms(value: Any) -> int | None:
    text = re.sub(r"\s+", "", str(value or ""))
    if not re.fullmatch(r"\d{1,3}:\d{2}(?::\d{2})?", text):
        return None
    parts = [int(part) for part in text.split(":")]
    if any(part >= 60 for part in parts[1:]):
        return None
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + part
    return seconds * 1000


def canonical_identity(provider: str, url: str) -> dict[str, Any]:
    """Whitelist site identities and remove tracking/playlist URL parameters."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.port not in (None, 443) or parsed.username or parsed.password:
        raise ValueError("A provider result must be an HTTPS site URL without credentials")
    query = parse_qs(parsed.query)
    if provider == "youtube_music" and parsed.hostname == "music.youtube.com":
        identity = query.get("v", [""])[0]
        if parsed.path != "/watch" or not re.fullmatch(r"[A-Za-z0-9_-]{11}", identity):
            raise ValueError("Not a supported YouTube Music recording result")
        return {"video_id": identity, "subitem_id": None, "source_url": f"https://music.youtube.com/watch?v={identity}"}
    if provider == "youtube" and parsed.hostname in ("www.youtube.com", "youtube.com", "m.youtube.com"):
        identity = query.get("v", [""])[0]
        if parsed.path != "/watch" or not re.fullmatch(r"[A-Za-z0-9_-]{11}", identity):
            raise ValueError("Not a supported YouTube video result")
        return {"video_id": identity, "subitem_id": None, "source_url": f"https://www.youtube.com/watch?v={identity}"}
    if provider == "bilibili" and parsed.hostname in ("www.bilibili.com", "bilibili.com"):
        match = re.fullmatch(r"/(?:(?:zh-Hans|zh-Hant)/)?video/(BV[0-9A-Za-z]{10}|av\d+)/?", parsed.path)
        if not match:
            raise ValueError("Not a supported Bilibili video result")
        part = query.get("p", ["1"])[0]
        if not re.fullmatch(r"[1-9]\d{0,3}", part):
            raise ValueError("Invalid Bilibili part identity")
        identity = match.group(1)
        return {"video_id": identity, "subitem_id": f"p{part}", "source_url": f"https://www.bilibili.com/video/{identity}/?p={part}"}
    raise ValueError("Result URL does not belong to the requested provider")


def normalize_cards(provider: str, cards: list[dict[str, Any]], search_id: str, limit: int) -> list[dict[str, Any]]:
    results = []
    seen = set()
    for rank, card in enumerate(cards, 1):
        try:
            identity = canonical_identity(provider, str(card.get("url") or ""))
        except ValueError:
            continue
        title = " ".join(str(card.get("title") or "").split())
        key = (identity["video_id"], identity["subitem_id"])
        if not title or key in seen:
            continue
        seen.add(key)
        thumbnail = str(card.get("thumbnail") or "")
        # Signed thumbnail parameters and inline image data are unnecessary here.
        image_url = urlsplit(thumbnail)
        thumbnail = f"https://{image_url.netloc}{image_url.path}" if image_url.scheme == "https" and not image_url.username else None
        results.append({"provider": provider, **identity, "title": title,
                        "uploader": " ".join(str(card.get("uploader") or "").split()) or None,
                        "duration_ms": duration_ms(card.get("duration")), "thumbnail_url": thumbnail,
                        "rank_in_provider": rank, "search_id": search_id})
        if len(results) == limit:
            break
    return results


def save_report(report: dict[str, Any]) -> Path:
    PROBES.mkdir(parents=True, exist_ok=True)
    path = PROBES / f"{report['run_id']}.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    temporary.replace(path)
    return path


@contextmanager
def browser_lock():
    from karoki.file_lock import lock_exclusive

    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / "browser.lock").open("a") as lock:
        try:
            lock_exclusive(lock, blocking=False)
        except BlockingIOError as error:
            raise RuntimeError("The dedicated browser profile is in use; close the other source probe") from error
        yield


async def search_provider(context: Any, provider: str, args: argparse.Namespace, search_id: str) -> dict[str, Any]:
    started = time.monotonic()
    deadline = started + args.timeout
    report: dict[str, Any] = {"provider": provider, "status": "FAIL", "results": []}
    page = await context.new_page()
    try:
        if provider == "youtube":
            url = "https://www.youtube.com/results?" + urlencode({"search_query": args.query})
        else:
            url = "https://search.bilibili.com/all?" + urlencode({"keyword": args.query})
        response = await page.goto(url, wait_until="domcontentloaded", timeout=args.timeout * 1000)
        report["http_status"] = response.status if response else None
        if response and response.status >= 400:
            raise RuntimeError(f"Search navigation returned HTTP {response.status}")
        if provider == "youtube":
            consent = page.get_by_role("button", name="Accept all", exact=True)
            if await consent.count():
                await consent.first.click(timeout=3000)
        remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
        await page.locator(SELECTORS[provider]).first.wait_for(state="visible", timeout=remaining_ms)
        cards_locator = page.locator(SELECTORS[provider])
        count = await cards_locator.count()
        # Visiting each card activates the platform's lazy thumbnail loading;
        # jumping directly to the last one can leave intermediate covers empty.
        for index in range(min(args.limit, count)):
            if deadline - time.monotonic() < 1:
                break
            # Hidden placeholders and reflowing cards must not block usable results.
            await cards_locator.evaluate_all(
                "(cards, i) => cards[i]?.scrollIntoView({block: 'nearest', behavior: 'instant'})", index)
            await page.wait_for_timeout(150)
        # Leave time to collect results even when the first card appeared late.
        if deadline - time.monotonic() >= 1:
            await page.wait_for_timeout(750)
        cards = await page.locator(SELECTORS[provider]).evaluate_all(CARD_FIELDS)
        report["results"] = normalize_cards(provider, cards, search_id, args.limit)
        if not report["results"]:
            raise RuntimeError("Result cards were present but no valid video identities could be parsed")
        report["status"] = "PASS"
        report["ordering"] = "site DOM order; no cross-provider ranking"
    except Exception as error:
        report["error"] = public_error(error)
        # No whole-page DOM or network traces: a local screenshot is enough for selector diagnosis.
        diagnostic = PROBES / f"{search_id}-{provider}-failure.png"
        try:
            PROBES.mkdir(parents=True, exist_ok=True)
            await page.screenshot(path=str(diagnostic), full_page=False, timeout=3000)
            report["diagnostic_screenshot"] = str(diagnostic.relative_to(ROOT))
        except Exception:
            pass
    finally:
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        await page.close()
    return report


async def search(args: argparse.Namespace) -> int:
    queries = list(dict.fromkeys([args.query, *([args.extra_query] if getattr(args, "extra_query", None) else [])]))
    selected = getattr(args, "providers", None)
    if selected is None:
        selected = PROVIDERS if args.provider == "all" else (args.provider,)
    if not selected or any(provider not in PROVIDERS for provider in selected):
        raise ValueError("Choose at least one known search provider")
    providers = tuple(provider for provider in PROVIDERS if provider in selected)
    reports = [{"schema_version": 1, "run_id": run_id("search"), "created_at": timestamp(),
                "query": query, "language": args.language, "providers": {}} for query in queries]
    browser_providers = tuple(provider for provider in providers if provider != "youtube_music")

    async def music_search(report):
        started = time.monotonic()
        try:
            from karoki.youtube_music import search as public_search
            report["providers"]["youtube_music"] = await asyncio.wait_for(
                asyncio.to_thread(public_search, report["query"], report["run_id"], limit=args.limit, timeout=args.timeout), args.timeout)
        except Exception as error:
            report["providers"]["youtube_music"] = {"provider": "youtube_music", "status": "FAIL", "results": [],
                "error": f"Source timeout after {args.timeout} seconds" if isinstance(error, TimeoutError) else public_error(error)}
        report["providers"]["youtube_music"]["elapsed_seconds"] = round(time.monotonic() - started, 3)

    music_tasks = [asyncio.create_task(music_search(report)) for report in reports] if "youtube_music" in providers else []
    try:
        if not browser_providers:
            await asyncio.gather(*music_tasks)
            music_tasks = []
            outcomes = [_finish_search(report) for report in reports]
            return 0 if 0 in outcomes else 1
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(DATA / "browsers"))
        from playwright.async_api import async_playwright

        with browser_lock():
            async with async_playwright() as playwright:
                context = await playwright.chromium.launch_persistent_context(
                    str(DATA / "browser"), headless=not args.headed, viewport={"width": 1440, "height": 1000},
                    timeout=30000, accept_downloads=False,
                )
                try:
                    # Two bounded query variants share one browser lifecycle.
                    # Each keeps its own native report and download index.
                    jobs = [(report, provider, argparse.Namespace(**(vars(args) | {"query": report["query"]})))
                            for report in reports for provider in browser_providers]
                    responses = await asyncio.gather(*(asyncio.wait_for(
                        search_provider(context, provider, query_args, report["run_id"]), args.timeout)
                        for report, provider, query_args in jobs), return_exceptions=True)
                    for (report, provider, _), response in zip(jobs, responses):
                        report["providers"][provider] = response if isinstance(response, dict) else {
                            "provider": provider, "status": "FAIL", "results": [],
                            "error": f"Source timeout after {args.timeout} seconds" if isinstance(response, TimeoutError) else public_error(response)}
                finally:
                    await context.close()
    except Exception as error:
        for report in reports:
            for provider in browser_providers:
                report["providers"].setdefault(provider, {"provider": provider, "status": "BLOCKED", "results": [],
                                                          "error": public_error(error)})
    if music_tasks:
        await asyncio.gather(*music_tasks)
    outcomes = [_finish_search(report) for report in reports]
    return 0 if 0 in outcomes else 1


def _finish_search(report):
    identifier = report["run_id"]
    path = save_report(report)
    print(f"Search run: {identifier}")
    for provider, result in report["providers"].items():
        print(f"{provider}: {result['status']} ({len(result['results'])} results)")
        for index, item in enumerate(result["results"], 1):
            rank_label = "provider rank" if provider == "youtube_music" else "site rank"
            print(f"  {index}. [{rank_label} {item['rank_in_provider']}] {item['title']} ({item['video_id']}, {item['subitem_id'] or 'single'})")
        if result.get("error"):
            print(f"  {result['error']}")
    print(f"Report: {path.relative_to(ROOT)}")
    return 0 if any(result["status"] == "PASS" for result in report["providers"].values()) else 1


def selected_result(identifier: str, provider: str, index: int, part: int | None = None) -> dict[str, Any]:
    if not re.fullmatch(r"search-\d{8}T\d{6}Z-[0-9a-f]{8}", identifier):
        raise ValueError("Supply a saved search run ID, not a URL or file path")
    report = json.loads((PROBES / f"{identifier}.json").read_text())
    source = report["providers"].get(provider, {})
    if source.get("status") != "PASS":
        raise ValueError("This provider has no successful results in the saved run")
    results = source["results"]
    if not 1 <= index <= len(results):
        raise ValueError("Selected index is outside this provider's saved results")
    result = dict(results[index - 1])
    identity = canonical_identity(provider, result["source_url"])
    if identity["video_id"] != result["video_id"] or identity["subitem_id"] != result.get("subitem_id"):
        raise ValueError("Stored source identity and URL disagree")
    if part is not None:
        if provider != "bilibili" or not 1 <= part <= 9999:
            raise ValueError("Part selection is only supported for Bilibili and must be positive")
        identity = canonical_identity(provider, f"https://www.bilibili.com/video/{result['video_id']}/?p={part}")
    result.update(identity)
    return result


class ProbeLogger:
    def __init__(self):
        self.messages: list[str] = []

    def debug(self, message: str):
        pass

    def warning(self, message: str):
        if len(self.messages) < 12:
            self.messages.append(public_error(message))

    def error(self, message: str):
        self.warning(message)


class MediaFailure(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def error_code(error: Exception) -> str:
    if isinstance(error, MediaFailure):
        return error.code
    text = str(error)
    from karoki.url_sources import YOUTUBE_BOT_CHECK
    if YOUTUBE_BOT_CHECK.search(text):
        return "BOT_CHECK"
    match = re.search(r"(?:HTTP (?:Error |error )?|status(?: code)?[: ]+)([45]\d\d)", text, re.I)
    if match:
        return f"HTTP_{match.group(1)}"
    if isinstance(error, (subprocess.TimeoutExpired, TimeoutError)) or "timed out" in text.lower():
        return "TIMEOUT"
    if any(word in text.lower() for word in ("connection", "network", "unable to download", "incomplete read", "more expected")):
        return "NETWORK"
    return "MEDIA_INVALID"


def parse_progress_error(output: str) -> str | None:
    """Read only allowlisted error codes from the structured child output."""
    code = None
    for line in output.splitlines():
        if not line.startswith("KAROKI_PROGRESS ") or len(line) > 8192:
            continue
        try:
            event = json.loads(line.removeprefix("KAROKI_PROGRESS "))
        except (ValueError, TypeError):
            continue
        if not isinstance(event, dict) or event.get("stage") != "download":
            continue
        candidate = event.get("error_code")
        if isinstance(candidate, str) and re.fullmatch(r"HTTP_[45]\d\d|TIMEOUT|STALL|NETWORK|MEDIA_INVALID|MISSING_DEPENDENCY|BOT_CHECK", candidate):
            code = candidate
        elif event.get("operation") == "verify" and event.get("fraction") == 1:
            code = None
    return code


class DownloadProgress:
    """Emit safe progress and bound extraction, transfer, and postprocessing."""

    def __init__(self, timeout: float, stall_timeout: float, *, audio_only=False):
        self.started = self.activity = time.monotonic()
        self.timeout, self.stall_timeout = timeout, stall_timeout
        self.operation = "metadata"
        self.streams: dict[str, dict] = {}
        self.fraction = 0.0
        self.last_emit = 0.0
        self.audio_only = audio_only

    def emit(self, detail: str, *, fraction=None, force=False, **values):
        now = time.monotonic()
        if not force and now - self.last_emit < 0.5:
            return
        self.last_emit = now
        event = {"stage": "download", "operation": self.operation,
                 "fraction": fraction, "detail": detail, **values}
        print("KAROKI_PROGRESS " + json.dumps(event, allow_nan=False), flush=True)

    def phase(self, operation: str, detail: str, **values):
        self.operation = operation
        self.activity = time.monotonic()
        self.emit(detail, fraction=self.fraction if operation != "metadata" else None, force=True, **values)

    def prepare(self, info: dict, **values):
        formats = info.get("requested_formats") or [info]
        self.streams = {str(fmt.get("format_id") or index): {
            "downloaded": 0, "total": fmt.get("filesize") or fmt.get("filesize_approx"),
        } for index, fmt in enumerate(formats)}
        self.phase("download", "Downloading selected recording", **values)

    def hook(self, event: dict):
        if event.get("status") not in ("downloading", "finished"):
            return
        key = str(event.get("info_dict", {}).get("format_id") or event.get("filename") or "unknown")
        stream = self.streams.setdefault(key, {"downloaded": 0, "total": None})
        downloaded = event.get("downloaded_bytes") or 0
        if downloaded > stream["downloaded"]:
            self.activity = time.monotonic()
            stream["downloaded"] = downloaded
        total = event.get("total_bytes") or event.get("total_bytes_estimate")
        if total:
            stream["total"] = total
        if event["status"] == "finished":
            stream["total"] = stream["downloaded"] or stream["total"]
            self.activity = time.monotonic()
        done = sum(item["downloaded"] for item in self.streams.values())
        total = sum(item["total"] or 0 for item in self.streams.values()) if all(item["total"] for item in self.streams.values()) else None
        if total:
            # A stream reaching 100% still needs its other stream and verification.
            self.fraction = max(self.fraction, min(0.99, done / total))
        values = {"downloaded_bytes": done, "total_bytes": total}
        for source, destination in (("speed", "speed_bps"), ("eta", "eta_s")):
            number = event.get(source)
            if isinstance(number, (int, float)) and math.isfinite(number) and number >= 0:
                values[destination] = round(number, 2)
        if total and values.get("speed_bps", 0) > 0:
            values["eta_s"] = round(max(0, total - done) / values["speed_bps"])
        self.emit("Downloading selected recording", fraction=self.fraction if total else None,
                  force=event["status"] == "finished", **values)

    def postprocessor_hook(self, event: dict):
        if event.get("status") == "started":
            self.phase("merge", "Finishing downloaded audio" if self.audio_only else "Merging completed audio and video")

    def check(self, *_):
        now = time.monotonic()
        if now - self.started >= self.timeout:
            raise MediaFailure("TIMEOUT", f"Media preparation exceeded {self.timeout:g} seconds")
        if now - self.activity >= self.stall_timeout:
            raise MediaFailure("STALL", f"No media progress for {self.stall_timeout:g} seconds")

    @contextmanager
    def watch(self):
        if os.name == "nt":
            # This is a dedicated download subprocess. Kill only this job on a blocked read.
            import threading
            done = threading.Event()

            def watchdog():
                while not done.wait(1):
                    try:
                        self.check()
                    except MediaFailure as failure:
                        self.emit("Media preparation failed", force=True, error_code=error_code(failure))
                        os._exit(1)

            threading.Thread(target=watchdog, daemon=True).start()
            try:
                yield
            finally:
                done.set()
            return
        previous = signal.getsignal(signal.SIGALRM)
        timer = signal.getitimer(signal.ITIMER_REAL)
        signal.signal(signal.SIGALRM, self.check)
        signal.setitimer(signal.ITIMER_REAL, 1, 1)
        try:
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
            signal.setitimer(signal.ITIMER_REAL, *timer)


def completed_media_file(directory: Path) -> Path:
    """Only the final output basename counts; fragments and temporary merges do not."""
    files = [path for path in directory.iterdir()
             if path.name in {f"media.{ext}" for ext in ("mkv", "mp4", "webm", "mov", "m4a", "opus")}
             and path.is_file() and not path.is_symlink() and path.stat().st_size > 0]
    if len(files) != 1:
        raise MediaFailure("MEDIA_INVALID", "Expected one completed, merged media file")
    return files[0]


def validate_media_duration(probe: dict, expected: Any) -> float:
    measured = float(probe.get("format", {}).get("duration", 0))
    if not math.isfinite(measured) or measured <= 0:
        raise MediaFailure("MEDIA_INVALID", "ffprobe did not report a finite positive media duration")
    if expected is not None:
        expected = float(expected)
        if not math.isfinite(expected) or expected <= 0:
            raise MediaFailure("MEDIA_INVALID", "Selected media metadata has an invalid duration")
        if abs(measured - expected) > max(2, expected * .02):
            raise MediaFailure("MEDIA_INVALID", "Downloaded duration disagrees with the selected media metadata")
    for stream in probe.get("streams", []):
        duration = stream.get("duration_seconds")
        if stream.get("codec_type") in ("audio", "video") and duration is not None:
            duration = float(duration)
            if not math.isfinite(duration) or duration <= 0 or measured - duration > max(2, measured * .02):
                raise MediaFailure("MEDIA_INVALID", "An audio or video stream is shorter than the complete recording")
    return measured


def parse_max_height(value: int | str) -> int | str:
    if value == "best":
        return value
    if (type(value) is int and value in (360, 480, 720, 1080)) or (
            isinstance(value, str) and value in ("360", "480", "720", "1080")):
        return int(value)
    raise ValueError("Video height must be 360, 480, 720, 1080, or best")


def download_format(provider: str, max_height: int | str, *, alternate: bool = False, audio_only: bool = False) -> str:
    max_height = parse_max_height(max_height)
    if audio_only:
        return "ba[protocol=m3u8_native]/bestaudio" if alternate else "bestaudio"
    cap = "" if max_height == "best" else f"[height<={max_height}]"
    base = f"bv*{cap}+ba/b{cap}"
    if alternate and provider in ("youtube", "youtube_music"):
        # Public HLS and HTTPS formats are alternative encodings of this same ID.
        return (f"bv*{cap}[protocol=m3u8_native]+ba[protocol=m3u8_native]/"
                f"b{cap}[protocol=m3u8_native]/" + base)
    return base


def bilibili_backup_formats(formats: list[dict], play_info: dict) -> list[dict]:
    """Use only alternate CDN URLs supplied for this encoding by the source API."""
    dash = play_info.get("dash") or {}
    streams = [*(dash.get("video") or []), *(dash.get("audio") or []),
               *((dash.get("dolby") or {}).get("audio") or [])]
    if (dash.get("flac") or {}).get("audio"):
        streams.append(dash["flac"]["audio"])
    backups = {}
    for stream in streams:
        primary = stream.get("baseUrl") or stream.get("base_url")
        if not isinstance(primary, str) or not primary:
            continue
        for url in stream.get("backupUrl") or stream.get("backup_url") or []:
            try:
                parsed = urlsplit(url)
                port = parsed.port
            except (TypeError, ValueError):
                continue
            if (parsed.scheme == "https" and parsed.hostname and port in (None, 443)
                    and not parsed.username and not parsed.password and parsed.hostname != urlsplit(primary or "").hostname):
                backups[primary] = url
                break
    return [{**fmt, "url": backups[fmt["url"]]} if fmt.get("url") in backups else fmt for fmt in formats]


def configure_bilibili_backup(downloader: Any) -> None:
    extractor = downloader.get_info_extractor("BiliBili")
    original = extractor.extract_formats
    extractor.extract_formats = lambda info: bilibili_backup_formats(original(info), info)


def configure_bilibili_page(downloader: Any, source_url: str) -> dict[str, str]:
    """Read the localized page when the default page is a shell; return a dict that receives the collection title."""
    canonical = canonical_identity("bilibili", source_url)["source_url"]
    localized = canonical.replace("/video/", "/zh-Hans/video/", 1)
    extractor = downloader.get_info_extractor("BiliBili")
    original = extractor._download_webpage_handle
    labels: dict[str, str] = {}

    def webpage(url, video_id, *args, **kwargs):
        page, handle = original(url, video_id, *args, **kwargs)
        if url != source_url or not page:
            return page, handle
        state = extractor._search_json(r"window\.__INITIAL_STATE__\s*=", page, "initial state", video_id, default=None)
        risk = extractor._search_json(r"\bwindow\._riskdata_\s*=", page, "risk", video_id, default={})
        if not state and not risk.get("v_voucher"):
            extractor.report_warning("Default Bilibili page has no video state; reading the same recording's localized page")
            page, _ = original(localized, video_id, *args, **kwargs)
            state = extractor._search_json(r"window\.__INITIAL_STATE__\s*=", page or "", "initial state", video_id,
                                           default=None)
        # Only the collection's own title; its episode list names other recordings.
        video = state.get("videoData") if isinstance(state, dict) else None
        season = video.get("ugc_season") if isinstance(video, dict) else None
        title = season.get("title") if isinstance(season, dict) else None
        labels["collection"] = title if isinstance(title, str) else ""
        # Keep the canonical handle so older extractors accept the URL. The
        # extracted BV/av identity and part are still verified before download.
        return page, handle

    extractor._download_webpage_handle = webpage
    return labels


def verify_extracted_identity(selected: dict[str, Any], info: dict[str, Any]) -> None:
    """Refuse extractor redirects to a different recording or Bilibili part."""
    extracted = str(info.get("id") or "")
    if selected["provider"] in ("youtube", "youtube_music"):
        matches = extracted == selected["video_id"]
    else:
        match = re.fullmatch(r"(BV[0-9A-Za-z]{10})(?:_p([1-9]\d*))?", extracted)
        part = int(selected["subitem_id"][1:])
        extracted_part = int(match.group(2) or "1") if match else None
        if selected["video_id"].startswith("av"):
            # The pinned Bilibili extractor resolves legacy av URLs to BV IDs and
            # supplies an exact aid/part alias in _old_archive_ids.
            alias = f"bilibili {selected['video_id'][2:]}_part{part}"
            matches = bool(match and alias in (info.get("_old_archive_ids") or []) and extracted_part == part)
        else:
            matches = bool(match and match.group(1) == selected["video_id"] and extracted_part == part)
    if not matches:
        raise RuntimeError("Extractor returned a different source identity or part; refusing to change the selected recording")


def summarize_ffprobe(path: Path, *, require_video: bool = True) -> dict[str, Any]:
    completed = subprocess.run([
        "ffprobe", "-v", "error", "-show_entries",
        "format=duration,start_time,format_name,size:stream=index,codec_type,codec_name,time_base,start_pts,start_time,duration,sample_rate,channels,width,height:stream_tags=DURATION",
        "-of", "json", str(path),
    ], capture_output=True, text=True, timeout=60)
    if completed.returncode:
        raise RuntimeError(public_error(completed.stderr))
    data = json.loads(completed.stdout)
    required = {"audio", "video"} if require_video else {"audio"}
    if not required.issubset({stream["codec_type"] for stream in data.get("streams", [])}):
        raise RuntimeError("Selected full media file is missing a required audio or video stream")
    for stream in data["streams"]:
        duration = stream.get("duration")
        tag = stream.get("tags", {}).get("DURATION")
        if duration is not None:
            stream["duration_seconds"] = float(duration)
        elif tag and re.fullmatch(r"\d+:\d{2}:\d{2}(?:\.\d+)?", tag):
            hours, minutes, seconds = tag.split(":")
            stream["duration_seconds"] = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
        else:
            stream["duration_seconds"] = None
    return data


def media(args: argparse.Namespace) -> int:
    selected = selected_result(args.search_id, args.provider, args.index, args.part)
    audio_only = selected["provider"] == "youtube_music" and selected.get("media_kind") == "audio"
    identifier = run_id("media")
    started = time.monotonic()
    report: dict[str, Any] = {"schema_version": 1, "run_id": identifier, "created_at": timestamp(),
                              "selected_result": selected, "status": "FAIL", "metadata": {"status": "NOT_TESTED"},
                              "full_media": {"status": "NOT_TESTED"},
                              "attempts": []}
    logger = ProbeLogger()
    progress = DownloadProgress(getattr(args, "timeout", 1650), getattr(args, "stall_timeout", 90), audio_only=audio_only)
    try:
        for executable in ("ffmpeg", "ffprobe", "node"):
            if not shutil.which(executable):
                report["status"] = "BLOCKED"
                raise MediaFailure("MISSING_DEPENDENCY", f"Missing required executable: {executable}")
        import yt_dlp

        directory = DATA / "media" / identifier
        directory.mkdir(parents=True, exist_ok=True)
        options = {
            "merge_output_format": "mkv",
            "outtmpl": str(directory / "media.%(ext)s"), "noplaylist": True,
            "quiet": True, "no_warnings": False, "logger": logger, "noprogress": True,
            "socket_timeout": 25, "retries": 1, "fragment_retries": 1,
            "continuedl": True, "skip_unavailable_fragments": False, "http_chunk_size": 1024 * 1024,
            "progress_hooks": [progress.hook], "postprocessor_hooks": [progress.postprocessor_hook],
            "js_runtimes": {"node": {"path": shutil.which("node")}},
            "writesubtitles": False, "writeautomaticsub": False, "writethumbnail": False,
        }
        max_height = parse_max_height(getattr(args, "max_height", 720))
        with progress.watch():
            download_started = time.monotonic()
            for attempt in range(2):
                progress.phase("metadata", "Reading selected recording metadata" if attempt == 0 else "Refreshing metadata for one bounded retry")
                options["format"] = download_format(selected["provider"], max_height, alternate=attempt == 1, audio_only=audio_only)
                try:
                    with yt_dlp.YoutubeDL(options) as downloader:
                        if selected["provider"] == "bilibili":
                            page_labels = configure_bilibili_page(downloader, selected["source_url"])
                        if attempt and selected["provider"] == "bilibili":
                            configure_bilibili_backup(downloader)
                        metadata_started = time.monotonic()
                        info = downloader.extract_info(selected["source_url"], download=False)
                        if info is None or info.get("_type") in ("playlist", "multi_video") or info.get("entries") is not None:
                            raise RuntimeError("Extractor returned a playlist; refusing to download an unselected collection")
                        verify_extracted_identity(selected, info)
                        if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
                            raise RuntimeError("Live and upcoming streams are outside this full-song probe")
                        report["metadata"] = {"status": "PASS", "identity_check": "PASS", "title": info.get("title"), "id": info.get("id"),
                                              "duration_seconds": info.get("duration"), "uploader": info.get("uploader"),
                                              "subtitle_languages": sorted((info.get("subtitles") or {}).keys()),
                                              "automatic_caption_languages": sorted((info.get("automatic_captions") or {}).keys()),
                                              "elapsed_seconds": round(time.monotonic() - metadata_started, 3)}
                        from karoki.lyric_search_contract import bounded_video_description, bounded_video_labels
                        report["metadata"]["description"] = bounded_video_description(info.get("description"))
                        if selected["provider"] == "bilibili":
                            report["metadata"].update(bounded_video_labels(info.get("tags"), page_labels.get("collection")))
                        formats = info.get("requested_formats") or [info]
                        report["attempts"].append({"attempt": attempt + 1, "format_ids": [fmt.get("format_id") for fmt in formats],
                                                   "protocols": [fmt.get("protocol") for fmt in formats]})
                        progress.prepare(info, media_metadata=report["metadata"])
                        processed = downloader.process_ie_result(info, download=True)
                        verify_extracted_identity(selected, processed)
                    break
                except Exception as error:
                    code = error_code(error)
                    if report["attempts"] and report["attempts"][-1]["attempt"] == attempt + 1:
                        report["attempts"][-1].update(error_code=code, error=public_error(error))
                    deadline = isinstance(error, MediaFailure) and code == "TIMEOUT"
                    if attempt or deadline or code not in ("HTTP_403", "HTTP_429", "HTTP_500", "HTTP_502", "HTTP_503", "STALL", "NETWORK", "TIMEOUT"):
                        raise
                    progress.emit("Transfer interrupted; retrying the same recording once", force=True, error_code=code)
                    if selected["provider"] == "bilibili" and code in ("HTTP_403", "NETWORK", "STALL", "TIMEOUT"):
                        max_height = 480 if max_height == "best" else min(max_height, 480)
            progress.check()
            progress.phase("verify", "Checking completed audio and duration" if audio_only else "Checking completed audio, video, and duration")
            completed_file = completed_media_file(directory)
            probe = summarize_ffprobe(completed_file, require_video=False) if audio_only else summarize_ffprobe(completed_file)
            measured_duration = validate_media_duration(probe, info.get("duration"))
            report["full_media"] = {"status": "PASS", "path": str(completed_file.relative_to(ROOT)), "ffprobe": probe,
                                    "media_kind": "audio" if audio_only else "video",
                                    "elapsed_seconds": round(time.monotonic() - download_started, 3)}
            report["status"] = "PASS"
            progress.emit("Complete recording verified", fraction=1.0, force=True)
    except Exception as error:
        report["error"] = public_error(error)
        report["error_code"] = error_code(error)
        progress.emit("Media preparation failed", force=True, error_code=report["error_code"])
        stage = "full_media" if report["metadata"]["status"] == "PASS" else "metadata"
        report[stage] = {**report[stage], "status": "BLOCKED" if report["status"] == "BLOCKED" else "FAIL",
                         "error": report["error"], "error_code": report["error_code"]}
    report["warnings"] = logger.messages
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    path = save_report(report)
    print(f"Media run: {identifier}: {report['status']}")
    print(f"Selected: {selected['provider']} {selected['video_id']} {selected['subitem_id'] or 'single'} — {selected['title']}")
    if report["full_media"]["status"] == "PASS":
        print(f"Media: {report['full_media']['path']}")
        print(f"Duration: {report['full_media']['ffprobe']['format']['duration']} seconds")
    if report.get("error"):
        print(report["error"])
    for warning in report["warnings"]:
        print(f"Warning: {warning}")
    print(f"Report: {path.relative_to(ROOT)}")
    return 0 if report["status"] == "PASS" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    search_parser = commands.add_parser("search", help="Read real platform search results in site order")
    search_parser.add_argument("query")
    search_parser.add_argument("--extra-query", help="Search one additional query in the same browser lifecycle")
    provider_options = search_parser.add_mutually_exclusive_group()
    provider_options.add_argument("--provider", choices=("all", *PROVIDERS), default="all")
    provider_options.add_argument("--providers", nargs="+", choices=PROVIDERS,
                                  help="Search only these sources")
    search_parser.add_argument("--limit", type=int, choices=range(1, 21), default=5)
    search_parser.add_argument("--language", choices=("zh", "ja", "en", "fr"))
    search_parser.add_argument("--timeout", type=int, choices=range(5, 61), default=25)
    search_parser.add_argument("--headed", action="store_true", help="Show the dedicated application browser")
    media_parser = commands.add_parser("media", help="Download only a selected result from a saved search")
    media_parser.add_argument("search_id")
    media_parser.add_argument("--provider", choices=PROVIDERS, required=True)
    media_parser.add_argument("--index", type=int, required=True, help="1-based index displayed by search")
    media_parser.add_argument("--part", type=int, help="Select a Bilibili subitem; default is the result's original p")
    media_parser.add_argument("--timeout", type=int, metavar="SECONDS", default=1650,
                              help="Total media preparation deadline in seconds")
    media_parser.add_argument("--stall-timeout", type=int, metavar="SECONDS", default=90,
                              help="Seconds without transfer progress before one bounded retry")
    media_parser.add_argument("--max-height", type=parse_max_height, choices=(360, 480, 720, 1080, "best"), default=720,
                              help="Maximum video height; preserves the selected recording identity")
    args = parser.parse_args()
    if args.command == "search":
        if not 1 <= len(args.query.strip()) <= 300:
            parser.error("query must contain 1–300 characters")
        # The application's bounded accompaniment suffix follows a valid
        # 300-character query; it must not invalidate that original request.
        if args.extra_query is not None and not 1 <= len(args.extra_query.strip()) <= 320:
            parser.error("extra query must contain 1–320 characters")
    if args.command == "media" and not (30 <= args.timeout <= 3600 and 10 <= args.stall_timeout <= 300):
        parser.error("media timeout must be 30–3600 seconds and stall timeout 10–300 seconds")
    try:
        return asyncio.run(search(args)) if args.command == "search" else media(args)
    except (ValueError, FileNotFoundError, KeyError, json.JSONDecodeError) as error:
        print(f"Invalid selection: {public_error(error)}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
