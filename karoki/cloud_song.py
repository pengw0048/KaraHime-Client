"""Prepare one song on the cloud: upload its audio and lyric pack, wait for the job, download the results."""
from __future__ import annotations

import hashlib
import random
import subprocess
import tempfile
import time
from pathlib import Path

from karoki.cloud_result import REQUIRED

MAX_AUDIO_BYTES = 64 * 1024 * 1024
MAX_AUDIO_SECONDS = 600
JOB_DEADLINE = 1800
REQUEST_ATTEMPTS = 3
RECONNECT_SECONDS = 90
MAX_BUSY_DELAY = 8
# Learn mode fetches the separate vocal track later.
FILES = (*REQUIRED, "notes.json", "sheet.json")


class CloudSongError(RuntimeError):
    """The service refused or failed the song; `code` is the service's own word for it."""

    def __init__(self, code: str, status: int | None = None):
        super().__init__(code)
        self.code, self.status = code, status


def extract_audio(media: Path, target: Path) -> Path:
    """Copy the first audio stream into `target`; one download always gives the same bytes."""
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(media), "-map", "0:a:0", "-vn", "-c:a", "copy",
                    "-fflags", "+bitexact", "-map_metadata", "-1", "-f", "matroska", str(target)],
                   check=True, timeout=300)
    return target


def _digest(path: Path) -> dict:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return {"sha256": digest.hexdigest(), "bytes": path.stat().st_size}


def _session():
    import requests
    return requests.Session()


def _call(session, method, url, token, body=None):
    import requests
    try:
        response = session.request(method, url, json=body, headers={"Authorization": "Bearer " + token},
                                   timeout=20, allow_redirects=False)
    except requests.RequestException:
        raise CloudSongError("service_unreachable") from None
    try:
        answer = response.json()
    except ValueError:  # not the service: a proxy's page, or a captive portal
        answer = None
    if response.status_code >= 300 or not isinstance(answer, dict):
        code = (answer.get("detail") or answer.get("error")) if isinstance(answer, dict) else None
        if response.status_code < 300:
            code = "service_unreachable"
        if response.status_code == 401 and code == "invalid_credential":
            from karoki.subscription_client import get_subscription_client
            get_subscription_client().reject_session(token)
        raise CloudSongError(code if isinstance(code, str) else f"http_{response.status_code}", response.status_code)
    return answer


def _request(call, progress, check_cancelled):
    """Retry transient transport failures only. Capacity is handled by the local queue."""
    deadline = time.monotonic() + RECONNECT_SECONDS
    delay, attempts = 1, 0
    while True:
        check_cancelled()
        attempts += 1
        try:
            return call()
        except CloudSongError as error:
            reconnect = (error.code in ("service_unreachable", "rate_limited")
                         or error.status in (502, 503, 504) and error.code not in ("upload_refused", "download_refused"))
            transient = error.status in (408, 500, 502, 503, 504) or error.code in ("upload_failed", "download_failed")
            wait = random.uniform(.7 * delay, 1.3 * delay)
            if reconnect:
                if time.monotonic() + wait >= deadline:
                    raise
            elif not transient or attempts >= REQUEST_ATTEMPTS:
                raise
        progress("waiting")
        delay = min(delay * 2, MAX_BUSY_DELAY)
        while wait > 0:
            check_cancelled()
            time.sleep(min(.1, wait))
            wait -= .1


class _Reading:
    """A file that reports each read, so an upload shows its progress and stops when the song is cancelled."""

    def __init__(self, path, tick):
        self.stream, self.len, self.sent, self.tick = open(path, "rb"), path.stat().st_size, 0, tick

    def read(self, size=-1):
        self.tick(self.sent / self.len)
        chunk = self.stream.read(size)
        self.sent += len(chunk)
        return chunk


def _upload(session, target, path, tick):
    import requests
    reading = _Reading(path, tick)
    try:
        response = session.put(target["url"], data=reading, timeout=600,
                               headers=target["headers"] | {"Content-Length": str(reading.len)})
    except requests.RequestException:
        raise CloudSongError("upload_failed") from None
    finally:
        reading.stream.close()
    if response.status_code >= 300:
        raise CloudSongError("upload_refused", response.status_code)


def _download(session, item, path, tick):
    """Download one result file; it is kept only when its size and SHA-256 are what the service recorded."""
    import requests
    digest, size = hashlib.sha256(), 0
    # A killed process cannot clean up its own download. Leave recent concurrent attempts alone.
    for old in path.parent.glob(f"{path.name}.*.part"):
        try:
            if old.stat().st_mtime < time.time() - 86400:
                old.unlink()
        except OSError:
            pass
    partial = None
    try:
        with session.get(item["url"], timeout=600, stream=True) as response:
            if response.status_code >= 300:
                raise CloudSongError("download_refused", response.status_code)
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", suffix=".part", delete=False) as stream:
                partial = Path(stream.name)
                for chunk in response.iter_content(128 << 10):
                    stream.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                    tick(size / max(item["bytes"], 1))
        if size != item["bytes"] or digest.hexdigest() != item["sha256"]:
            raise CloudSongError("download_failed")
        partial.replace(path)
    except requests.RequestException:
        raise CloudSongError("download_failed") from None
    finally:
        if partial is not None:
            partial.unlink(missing_ok=True)


def download_vocals(key, path, progress, *, base_url, token):
    """Get a fresh URL for this exact separation without submitting a job."""
    if not key:
        raise CloudSongError("vocals_unavailable")
    session = _session()
    item = _call(session, "GET", f"{base_url}/v2/vocals/{key}", token)
    progress(0)
    _download(session, item, path, progress)


def current_version(*, base_url: str, token: str) -> str:
    """The version the service makes results at now; asked once, so a start without the service does not wait."""
    return _call(_session(), "GET", base_url + "/v2/version", token)["version"]


def _poll(session, url, token, check_cancelled):
    # Only this read may outlive cancellation. It owns no output files or UI callbacks.
    from concurrent.futures import Future, wait
    from threading import Thread

    result = Future()

    def read():
        try:
            result.set_result(_call(session, "GET", url, token))
        except BaseException as error:
            result.set_exception(error)

    Thread(target=read, daemon=True).start()
    while not result.done():
        wait([result], timeout=.2)
        check_cancelled()
    return result.result()


def upload_inputs(audio, pack, *, base_url, token, progress, check_cancelled):
    """Sign and upload missing inputs without creating work on the GPU service."""
    if audio.stat().st_size > MAX_AUDIO_BYTES:
        raise CloudSongError("audio_too_large")
    session = _session()
    body = {"audio": _digest(audio), "pack": _digest(pack)}
    signed = _request(lambda: _call(session, "POST", base_url + "/v3/uploads", token, body),
                      progress, check_cancelled)
    if signed.get("state") == "done":
        return body, signed
    uploads = [(kind, path) for kind, path in (("audio", audio), ("pack", pack)) if kind in signed["uploads"]]
    total = sum(body[kind]["bytes"] for kind, _ in uploads) or 1
    done = 0
    for kind, path in uploads:
        def send():
            _upload(session, signed["uploads"][kind], path,
                    lambda fraction: progress("upload", (done + fraction * body[kind]["bytes"]) / total))
        _request(send, progress, check_cancelled)
        done += body[kind]["bytes"]
    return body, None


def compute(body, *, base_url, token, progress, check_cancelled):
    """A lost connection or cancelled client never cancels an accepted computation."""
    from urllib.parse import urlencode
    session = _session()
    url = base_url + "/v3/jobs"
    result = _request(lambda: _call(session, "POST", url, token, body), progress, check_cancelled)
    job = result.get("job")
    deadline = time.monotonic() + JOB_DEADLINE
    while result["state"] not in ("done", "failed"):
        if time.monotonic() >= deadline:
            raise CloudSongError("job_timeout")
        percent = result.get("percent")
        progress(result["state"], percent / 100 if type(percent) is int and 25 <= percent <= 89 else None)
        if not result.get("revision") or not job:
            raise CloudSongError("service_unreachable")
        poll_url = f"{url}/{job}?" + urlencode({"after": result["revision"]})
        result = _request(lambda: _poll(session, poll_url, token, check_cancelled), progress, check_cancelled)
    if result["state"] == "failed":
        raise CloudSongError(result.get("error") or "job_failed")
    return result | {"job": job}


def download_result(body, submitted, output_dir, *, base_url, token, progress, check_cancelled):
    session = _session()
    result_id = submitted.get("job")
    wanted = {name: item for name, item in (submitted.get("files") or {}).items() if name in FILES}
    if not set(REQUIRED) <= set(wanted):
        raise CloudSongError("job_failed")
    output_dir.mkdir(parents=True, exist_ok=True)
    progress("download", 0)
    files, total = {}, sum(item["bytes"] for item in wanted.values()) or 1
    done = 0
    refreshed = None
    for name, item in sorted(wanted.items()):
        def receive():
            def tick(fraction):
                progress("download", (done + fraction * item["bytes"]) / total)
            # Keep the original size and digest even when renewing signed URLs.
            target = item if refreshed is None else item | {"url": refreshed[name]["url"]}
            _download(session, target, output_dir / name, tick)

        try:
            _request(receive, progress, check_cancelled)
        except CloudSongError as error:
            if refreshed is not None or error.code != "download_refused" or error.status != 403:
                raise
            def renew():
                if result_id:
                    return _call(session, "GET", f"{base_url}/v3/jobs/{result_id}", token)
                return _call(session, "POST", base_url + "/v3/uploads", token, body)
            fresh = _request(renew, progress, check_cancelled)
            if fresh.get("state") != "done":
                raise
            refreshed = fresh.get("files") or {}
            if not wanted.keys() <= refreshed.keys():
                raise CloudSongError("download_failed")
            _request(receive, progress, check_cancelled)
        files[name], done = output_dir / name, done + item["bytes"]
    vocals = submitted["files"].get("vocals.opus", {})
    return {"files": files, "cached": not result_id, "version": submitted.get("version"),
            "separation": vocals.get("separation"), **body}
