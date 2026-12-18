#!/usr/bin/env python3
"""Install bounded, project-local macOS media and JavaScript runtimes."""

from __future__ import annotations

import argparse
import errno
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

NODE_VERSION = "24.21.0"
NODE_URL = "https://nodejs.org/dist/v{version}/{name}.tar.gz"
NODE_MIRROR = "https://cdn.npmmirror.com/binaries/node/v{version}/{name}.tar.gz"
NODE_BUILDS = {
    "x86_64": ("x64", "1462cb3b3046b815cf8ea436d3da450ec1a9f11dac7e5a46b0ada5305d7e8097"),
    "arm64": ("arm64", "bed7eea5325e1108f32ce5228ddd6a5f0f08a499ee42aa7442aea583702f6057"),
}
FFMPEG_VERSION = "9.0.2"
FFMPEG_BASE = "https://downloads.karahime.space/dependencies"
FFMPEG_SHA256 = {
    # https://ffmpeg.martin-riedl.de/info/detail/macos/amd64/1789931006_9.0.2
    "x86_64": {
        "ffmpeg": "7c6b4125b191cbf773832dc51f424cf2b6bb7da43007d1e066f95909e47cacd4",
        "ffprobe": "2322438ed2f6319a691291b247d09c69dcaa3a982460d1f269a7e1af335cfdfd",
    },
    # https://ffmpeg.martin-riedl.de/info/detail/macos/arm64/1789931890_9.0.2
    "arm64": {
        "ffmpeg": "c8ed4c4e6978a03c485edbfe4e0a5dc2380f8a30bba5150531b31b094492d924",
        "ffprobe": "fcbe839537485eaee7a7a8bc5cbc0f90d53617e80943e8a5b2e31cb851197ea6",
    },
}
MAX_DOWNLOAD_BYTES = 150 * 1024 * 1024
PROGRESS_INTERVAL_SECONDS = 0.25
PROGRESS_RECORDS = 200


class IncompleteDownload(ValueError):
    pass


def log(message: str) -> None:
    print(f"[Setup] {message}", file=sys.stderr, flush=True)


def download_progress(downloaded: int, total: int, *, finished: bool = False) -> None:
    print("[Download] " + json.dumps({"downloaded_bytes": downloaded, "total_bytes": total,
                                    "finished": finished}), file=sys.stderr, flush=True)


def download(url: str, destination: Path, *, partial: Path | None = None, expected: str | None = None) -> None:
    temporary = partial if partial is not None else destination.with_suffix(destination.suffix + ".partial")
    try:
        count = temporary.stat().st_size if partial is not None else 0
    except FileNotFoundError:
        count = 0
    if count > MAX_DOWNLOAD_BYTES:
        temporary.unlink()
        count = 0
    total = 0
    announced = reported = time.monotonic()
    download_progress(count, total)
    try:
        user_agent = ("KaraHime/1.0 (+https://karahime.space)"
                      if urllib.parse.urlparse(url).hostname == "downloads.karahime.space" else "KaraHime-Setup")
        headers = {"User-Agent": user_agent, "Accept-Encoding": "identity"}
        if count:
            headers["Range"] = f"bytes={count}-"
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=30) as response:
            length = int(response.headers.get("Content-Length", 0))
            if response.status == 200:
                count = 0  # The server can ignore Range and return the whole archive.
                total = length
            elif response.status == 206 and count:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                if not match or response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    temporary.unlink(missing_ok=True)
                    raise IncompleteDownload("Unexpected Content-Range for runtime archive")
                start, end, total = map(int, match.groups())
                if start != count or end != total - 1 or start > end or (length and length != total - count):
                    temporary.unlink(missing_ok=True)
                    raise IncompleteDownload("Unexpected Content-Range for runtime archive")
            else:
                temporary.unlink(missing_ok=True)
                raise IncompleteDownload("Unexpected response status for runtime archive")
            download_progress(count, total)
            if total > MAX_DOWNLOAD_BYTES:
                temporary.unlink(missing_ok=True)
                raise ValueError("Runtime archive exceeds the setup download limit")
            # A slow transfer writes one record per byte step, however long it takes.
            step = (total or MAX_DOWNLOAD_BYTES) // PROGRESS_RECORDS
            reported_count = count
            # Preserve received bytes even if a later socket read stalls.
            read = getattr(response, "read1", response.read)
            with temporary.open("ab" if count else "wb") as output:
                while block := read(1024 * 1024):
                    count += len(block)
                    if count > MAX_DOWNLOAD_BYTES or (total and count > total):
                        temporary.unlink(missing_ok=True)
                        raise ValueError("Runtime download exceeded its size limit")
                    output.write(block)
                    at = time.monotonic()
                    if at - reported >= PROGRESS_INTERVAL_SECONDS and count - reported_count >= step:
                        download_progress(count, total)
                        reported, reported_count = at, count
                        if at - announced >= 1:
                            suffix = f" / {total / 1_000_000:.0f} MB" if total else " MB"
                            log(f"Downloading {destination.name}: {count / 1_000_000:.0f}{suffix}")
                            announced = at
        if not count or (total and count != total):
            raise IncompleteDownload("Runtime archive download is incomplete")
        if expected is not None:
            with temporary.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            if digest != expected:
                temporary.unlink()
                if response.status == 206:
                    raise IncompleteDownload(f"{destination.name} checksum mismatch after resuming")
                raise ValueError(f"{destination.name} checksum mismatch")
        temporary.replace(destination)
    except urllib.error.HTTPError as error:
        if error.code == 416 and partial is not None:
            temporary.unlink(missing_ok=True)
        raise
    finally:
        download_progress(count, total, finished=True)
        if partial is None:
            temporary.unlink(missing_ok=True)


def download_verified(url: str, archive: Path, expected: str, *, staging: Path | None = None) -> None:
    # A partial belongs to this exact source and pinned archive, not to the
    # installer invocation or another URL serving the same runtime.
    identity = hashlib.sha256(f"{url}\n{expected}".encode()).hexdigest()
    partial = (staging or archive.parent) / f".{archive.name}.{identity}.partial"
    for attempt in range(3):
        try:
            download(url, archive, partial=partial, expected=expected)
            break
        except (OSError, http.client.HTTPException, IncompleteDownload) as error:
            if attempt == 2 or getattr(error, "errno", None) in {errno.ENOSPC, errno.EACCES}:
                raise
            log(f"Retrying {archive.name} after an interrupted download.")
    for obsolete in partial.parent.glob(f".{archive.name}.*.partial"):
        if re.fullmatch(r"[0-9a-f]{64}", obsolete.name.removeprefix(f".{archive.name}.").removesuffix(".partial")):
            try:
                obsolete.unlink(missing_ok=True)
            except OSError:
                log(f"Could not remove an obsolete partial download for {archive.name}.")


def download_with_fallback(upstream: str, mirror: str | None, archive: Path, expected: str, staging: Path) -> str:
    """Both sources must provide the exact same pinned archive."""
    if mirror:
        try:
            download_verified(mirror, archive, expected, staging=staging)
            return mirror
        except (OSError, ValueError, http.client.HTTPException) as error:
            log(f"Retrying {archive.name} from {urllib.parse.urlparse(upstream).hostname}: {error}")
    download_verified(upstream, archive, expected, staging=staging)
    return upstream


def check(binary: Path, *arguments: str) -> str:
    result = subprocess.run([str(binary), *arguments], capture_output=True, text=True,
                            check=True, timeout=30)
    return result.stdout.splitlines()[0] if result.stdout else ""


def install_node(runtime: Path) -> dict:
    node_root = runtime / "node"
    if node_root.is_symlink():
        raise ValueError("The project-local Node directory cannot be a symlink")
    binary = node_root / "bin/node"
    arch, digest = NODE_BUILDS[platform.machine()]
    name = f"node-v{NODE_VERSION}-darwin-{arch}"
    upstream = NODE_URL.format(version=NODE_VERSION, name=name)
    source_url = upstream
    cached = binary.is_file() and (node_root / "lib/node_modules/npm/bin/npm-cli.js").is_file()
    if cached:
        try:
            cached = check(binary, "--version") == f"v{NODE_VERSION}"
        except (OSError, subprocess.SubprocessError):
            cached = False
    if not cached:
        log(f"Downloading project-local Node.js {NODE_VERSION} LTS and npm.")
        with tempfile.TemporaryDirectory(prefix="node-install-", dir=runtime) as work:
            work = Path(work)
            archive = work / "node.tar.gz"
            mirror = None
            if os.environ.get("KARAHIME_USE_CHINA_MIRROR") == "true":
                mirror = NODE_MIRROR.format(version=NODE_VERSION, name=name)
            source_url = download_with_fallback(upstream, mirror, archive, digest, runtime)
            with tarfile.open(archive) as compressed:
                compressed.extractall(work, filter="data")
            extracted = work / name
            if check(extracted / "bin/node", "--version") != f"v{NODE_VERSION}":
                raise ValueError("Node archive does not contain the expected runtime")
            if not (extracted / "lib/node_modules/npm/bin/npm-cli.js").is_file():
                raise ValueError("Node archive does not include npm")
            if node_root.exists():
                shutil.rmtree(node_root)
            extracted.replace(node_root)
    for name in ("node", "npm", "npx"):
        link = runtime / "bin" / name
        expected = Path("../node/bin") / name
        if link.is_symlink() and os.readlink(link) == str(expected):
            continue
        link.unlink(missing_ok=True)
        link.symlink_to(expected)
    return {"version": NODE_VERSION, "source_url": source_url, "cached": cached, "path": str(binary)}


def install_ffmpeg_tool(runtime: Path, name: str) -> dict:
    if name not in {"ffmpeg", "ffprobe"}:
        raise ValueError("Unsupported media tool")
    destination = runtime / "bin" / name
    if destination.is_symlink():
        raise ValueError("The project-local media binary cannot be a symlink")
    machine = platform.machine()
    url = f"{FFMPEG_BASE}/{name}-{FFMPEG_VERSION}-macos-{machine}.zip"
    cached = destination.is_file()
    if cached:
        try:
            check(destination, "-version")
        except (OSError, subprocess.SubprocessError):
            cached = False
    if not cached:
        log(f"Downloading project-local {name} {FFMPEG_VERSION} for {machine}.")
        with tempfile.TemporaryDirectory(prefix=f"{name}-install-", dir=runtime) as work:
            archive = Path(work) / f"{name}.zip"
            download_verified(url, archive, FFMPEG_SHA256[machine][name], staging=runtime)
            with zipfile.ZipFile(archive) as compressed:
                members = [member for member in compressed.infolist() if member.filename == name]
                if len(members) != 1 or members[0].is_dir() or members[0].file_size > MAX_DOWNLOAD_BYTES:
                    raise ValueError("Media archive does not contain the expected standalone binary")
                mode = members[0].external_attr >> 16
                if mode & 0o170000 == 0o120000:
                    raise ValueError("Media archive binary cannot be a symlink")
                binary = Path(work) / name
                with compressed.open(members[0]) as source, binary.open("wb") as output:
                    shutil.copyfileobj(source, output)
            binary.chmod(0o755)
            check(binary, "-version")
            binary.replace(destination)
    return {"version": FFMPEG_VERSION, "source_url": url, "cached": cached, "path": str(destination),
            "publisher": "Martin Riedl static macOS builds"}


def bootstrap(root: Path) -> dict:
    if platform.system() != "Darwin" or platform.machine() not in NODE_BUILDS:
        raise RuntimeError("Automatic runtime setup requires an Apple Silicon or Intel Mac")
    import fcntl

    runtime = root.resolve() / "data/tools/runtime"
    if not runtime.resolve().is_relative_to(root.resolve()) or (runtime / "bin").is_symlink():
        raise ValueError("Runtime installation must remain inside the project directory")
    (runtime / "bin").mkdir(parents=True, exist_ok=True)
    # The launcher locks the full setup, but this script is also a direct entry
    # point. Keep all shared partials, cleanup, and installed binaries under one lock.
    with (runtime / "bootstrap.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # Remove staging directories a killed installer left; a symlink is never followed.
        for leftover in runtime.iterdir():
            if (re.fullmatch(r"(node|ffmpeg|ffprobe)-install-[a-z0-9_]{8}", leftover.name)
                    and not leftover.is_symlink() and leftover.is_dir()):
                try:
                    shutil.rmtree(leftover)
                except OSError:
                    log(f"Could not remove the leftover staging directory {leftover.name}.")
        report = {"schema_version": 1, "node": install_node(runtime),
                  "ffmpeg": install_ffmpeg_tool(runtime, "ffmpeg"),
                  "ffprobe": install_ffmpeg_tool(runtime, "ffprobe")}
        (runtime / "sources.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    log("Local JavaScript and media runtimes are ready.")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    try:
        bootstrap(args.root)
    except (OSError, ValueError, RuntimeError, http.client.HTTPException, subprocess.SubprocessError, tarfile.TarError, zipfile.BadZipFile) as exc:
        log(f"Runtime setup failed: {exc}")
        raise SystemExit(1) from None
