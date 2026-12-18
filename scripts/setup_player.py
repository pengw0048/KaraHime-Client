"""Install the pinned upstream mpv macOS release inside this project."""

import errno
import hashlib
import json
import platform
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.parsers.expat import ExpatError

ROOT = Path(__file__).resolve().parents[1]
BUILDS = {
    "x86_64": ("mpv-v0.41.0-macos-15-intel.zip", "41003617ab4f7784394b5ddea7ce51b3e0838e8cfc8166ad1a378b2eda3b583c"),
    "arm64": ("mpv-v0.41.0-macos-14-arm.zip", "5c96f9b21355fc0a11d2e2161ad65f33031070e9fb3f6bd9865fb459b94587e6"),
}
BASE_URL = "https://karahime.space/downloads/dependencies/"
LSREGISTER = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"


def download_progress(downloaded: int, total: int, *, finished: bool = False) -> None:
    print("[Download] " + json.dumps({"downloaded_bytes": downloaded, "total_bytes": total,
                                    "finished": finished}), file=sys.stderr, flush=True)


def download(url: str, destination: Path) -> None:
    import requests

    temporary = destination.with_suffix(destination.suffix + ".partial")
    count = total = 0
    download_progress(count, total)
    try:
        with requests.get(url, stream=True, timeout=(15, 60)) as response:
            response.raise_for_status()
            total = int(response.headers.get("Content-Length", 0))
            download_progress(count, total)
            with temporary.open("wb") as output:
                for chunk in response.iter_content(1024 * 1024):
                    if chunk:
                        output.write(chunk)
                        count += len(chunk)
                        download_progress(count, total)
        temporary.replace(destination)
    finally:
        download_progress(count, total, finished=True)
        temporary.unlink(missing_ok=True)


def is_current_player(app: Path) -> bool:
    """Trust only the exact player build published by this installer."""
    try:
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        return (isinstance(info, dict) and info.get("KaraHimePlayerBuild") == BUILDS[platform.machine()][0]
                and (app / "Contents/MacOS/mpv").is_file())
    except (OSError, ValueError, TypeError, ExpatError):
        return False


def prepare_private_app(app: Path, *, build: str | None = None):
    """Keep the embedded player out of system file and URL associations."""
    plist_path = app / "Contents/Info.plist"
    original = plistlib.loads(plist_path.read_bytes())
    info = original.copy()
    for key in ("CFBundleDocumentTypes", "CFBundleURLTypes",
                "UTImportedTypeDeclarations", "UTExportedTypeDeclarations"):
        info.pop(key, None)
    # A shared io.mpv identity can redirect an existing standalone mpv default.
    info["CFBundleIdentifier"] = "local.karahime.player"
    if build is not None:
        info["KaraHimePlayerBuild"] = build
    if info != original:
        plist_path.write_bytes(plistlib.dumps(info, sort_keys=False))
    # Re-sign on retries too: a previous attempt may have failed after the edit.
    subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(app)], check=True)


def main():
    build, digest = BUILDS[platform.machine()]
    destination = ROOT / "data/tools/mpv"
    app = destination / "mpv.app"
    binary = app / "Contents/MacOS/mpv"
    if app.exists():
        # Remove this path's old claims before changing its bundle identity.
        try:
            subprocess.run([LSREGISTER, "-u", str(app)], check=True,
                           capture_output=True, text=True)
        except subprocess.CalledProcessError as error:
            # A cached bundle may never have been registered (application not found).
            output = (error.stdout or "") + "\n" + (error.stderr or "")
            if "-10814" not in output.split():
                raise
    if is_current_player(app):
        prepare_private_app(app)
        subprocess.run([str(binary), "--version"], check=True)
        return
    destination.mkdir(parents=True, exist_ok=True)
    archive = destination / "mpv-macos.zip"
    for attempt in range(3):
        try:
            download(BASE_URL + build, archive)
            with archive.open("rb") as source:
                if hashlib.file_digest(source, "sha256").hexdigest() == digest:
                    break
            if attempt == 2:
                raise RuntimeError("The player archive checksum does not match the pinned release")
        except OSError as error:
            if attempt == 2 or getattr(error, "errno", None) in {errno.ENOSPC, errno.EACCES}:
                raise
    # Publish only the sanitized bundle, never the upstream association claims.
    with tempfile.TemporaryDirectory(prefix=".mpv-install-", dir=destination) as staging:
        staged = Path(staging)
        subprocess.run(["ditto", "-x", "-k", str(archive), str(staged)], check=True)
        subprocess.run(["tar", "-xzf", str(staged / "mpv.tar.gz"), "-C", str(staged)], check=True)
        staged_app = staged / "mpv.app"
        prepare_private_app(staged_app, build=build)
        subprocess.run([str(staged_app / "Contents/MacOS/mpv"), "--version"], check=True)
        backup = staged / "previous.app"
        if app.exists():
            app.rename(backup)
        try:
            staged_app.rename(app)
        except OSError:
            if backup.exists():
                backup.rename(app)
            raise


if __name__ == "__main__":
    main()
