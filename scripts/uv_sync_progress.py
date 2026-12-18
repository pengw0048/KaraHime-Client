"""Run a uv command and report wheel download progress as [Download] lines."""

import json
import os
import platform
import re
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path
from urllib.parse import unquote, urlsplit

UNCACHED = re.compile(r"Identified uncached distribution: (\S+)==(\S+)")
REQUEST = re.compile(r"Sending fresh GET request for: (\S+)")


def compatible(filename: str) -> bool:
    python, abi, platforms = filename[:-4].split("-")[-3:]
    def supported(tag: str) -> bool:
        if sys.platform == "win32":
            return tag == "win_amd64"
        return tag.startswith("macosx") and tag.endswith((platform.machine(), "universal2"))

    if not any(p == "any" or supported(p) for p in platforms.split(".")):
        return False
    tags = python.split(".")
    if abi == "abi3":
        return any(re.fullmatch(r"cp3\d+", t) and int(t[3:]) <= 12 for t in tags)
    return any(t in {"py3", "cp312", "py312"} for t in tags)


def artifact_name(url: str) -> str:
    return unquote(urlsplit(url).path.rsplit("/", 1)[-1])


def lock_index(lock: Path) -> tuple[dict, dict]:
    """Map artifact filenames to (name, version, size, kind) and packages to an estimated size."""
    urls, estimates = {}, {}
    for package in tomllib.loads(lock.read_text(encoding="utf-8")).get("package", []):
        key = (package["name"], package.get("version"))
        sizes = []
        for wheel in package.get("wheels", []):
            urls[artifact_name(wheel["url"])] = (*key, wheel.get("size", 0), "wheel")
            if compatible(artifact_name(wheel["url"])):
                sizes.append(wheel.get("size", 0))
        if sdist := package.get("sdist"):
            urls[artifact_name(sdist["url"])] = (*key, sdist.get("size", 0), "sdist")
        estimates[key] = max(sizes) if sizes else (package.get("sdist") or {}).get("size", 0)
    return urls, estimates


def cached(cache: Path, filename: str, name: str, version: str, kind: str) -> bool:
    if kind == "sdist":
        directory, entry = "sdists", f"{name}/{version}/revision.http"
    else:
        stem = filename[:-4].split("-", 1)[1]
        directory, entry = "wheels", f"{name}/{stem}.http"
    return any(next(cache.glob(f"{directory}-v*/{scope}/{entry}"), None) is not None
               for scope in ("pypi", "index/*"))


def report(downloaded: int, total: int, finished: bool = False) -> None:
    print("[Download] " + json.dumps({"downloaded_bytes": downloaded, "total_bytes": total,
                                    "finished": finished}), file=sys.stderr, flush=True)


def main(command: list[str]) -> int:
    cache = Path(os.environ.get("UV_CACHE_DIR") or subprocess.run(
        ["uv", "cache", "dir"], capture_output=True, text=True, check=True).stdout.strip())
    urls, estimates = lock_index(Path("uv.lock"))
    uncached, requested, lock = set(), {}, threading.Lock()
    process = subprocess.Popen([*command, "-v"], stderr=subprocess.PIPE, text=True, errors="replace")

    def read() -> None:
        for line in process.stderr:
            if not line.startswith("DEBUG "):
                sys.stderr.write(line)
                sys.stderr.flush()
            elif match := UNCACHED.search(line):
                with lock:
                    uncached.add(match.groups())
            elif (match := REQUEST.search(line)) and (filename := artifact_name(match[1])) in urls:
                with lock:
                    requested[filename] = urls[filename]

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    last = None
    while process.poll() is None:
        time.sleep(1)
        with lock:
            exact = {(name, version): size for name, version, size, _ in requested.values()}
            total = sum(exact.get(key, estimates.get(key, 0)) for key in uncached)
            done = sum(size for filename, (name, version, size, kind) in requested.items()
                       if cached(cache, filename, name, version, kind))
        if total and (done, total) != last:
            report(min(done, total), total)
            last = done, total
    reader.join()
    if process.returncode == 0 and last:
        report(last[1], last[1], finished=True)
    return process.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
