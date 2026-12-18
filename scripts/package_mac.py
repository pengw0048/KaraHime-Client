"""Package a standalone universal Mac app with embedded source, never user data."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
EXCLUDED_PARTS = {"data", ".venv", ".git", ".pytest_cache", "__pycache__", "dist", "tmp", "temp", ".cache", ".wrangler", "node_modules", "keys", ".ssh"}
BUNDLE_MANIFEST = ".karahime-bundle.json"
EXCLUDED_NAMES = {".DS_Store", "room-token", "room-token.txt", "secrets.json", "credentials.json", "edition.json", BUNDLE_MANIFEST}
RUNTIME_MODULES = frozenset("""
__init__ app_preferences audio_cache cache cloud_result cloud_song controller discovery file_lock
furigana_sources holiday_catalogs idle_playback inspiration_catalogs instrumental_detection japanese
japanese_render job_versions karaoke launcher learning library live_pitch localization loudness
lyric_catalogues lyric_jlyric lyric_language lyric_ovh lyric_pack lyric_prefetch lyric_search
lyric_search_contract lyric_youtube_music lyrics marumaru microphone omni_display pipeline player
playlist_import policy_client policy_protocol preparation_process preparation_worker presentation
queue reading_timing recording_session required_resources scoring scoring_session search_ranking
shortcuts subscription_client subtitle_render subtitle_style syllables url_sources version
windows_desktop windows_runtime youtube_music
""".split())
RUNTIME_SCRIPTS = {
    "scripts/manage.sh", "scripts/runtime_env.sh", "scripts/setup.sh", "scripts/bootstrap.sh",
    "scripts/bootstrap_runtime.py", "scripts/uv_sync_progress.py",
    "scripts/setup_player.py", "scripts/build_mic_helper.sh", "scripts/build_player_bridge.sh",
    "scripts/probe_sources.py",
}


def source_files(root: Path, *, windows=False) -> list[Path]:
    tracked = subprocess.check_output(["git", "ls-files", "--cached", "-z"], cwd=root)
    files = []
    for entry in tracked.decode().split("\0"):
        if not entry:
            continue
        relative = Path(entry)
        if not (entry in RUNTIME_SCRIPTS or entry in {"LICENSE", "pyproject.toml", "uv.lock"}
                or entry == "karoki/karahime_hud.lua"
                or (relative.parent == Path("karoki") and relative.suffix == ".py" and relative.stem in RUNTIME_MODULES)
                or (relative.parts[0] == "web" and (len(relative.parts) == 2 or relative.parts[1] == "assets"))
                or relative.parts[:2] in {("native", "player"), ("native", "mic-helper")}):
            continue
        if windows and entry == "karoki/launcher.py":
            continue
        if not windows and entry in {"karoki/windows_desktop.py", "karoki/windows_runtime.py"}:
            continue
        path = root / relative
        if (not EXCLUDED_PARTS.intersection(relative.parts) and relative.name not in EXCLUDED_NAMES
                and not relative.name.startswith(".env") and relative.suffix.lower() not in {".pem", ".key", ".p12", ".pfx", ".pyc", ".zip", ".log", ".tmp"}
                and path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root.resolve())):
            files.append(path)
    return files


def package(root: Path, app: Path, output: Path, *, cloud_url: str) -> dict:
    root, app = root.resolve(), app.resolve()
    # Test builds may use the local cloud server over loopback HTTP.
    sys.path.insert(0, str(ROOT))
    from karoki.subscription_client import SubscriptionError, validate_cloud_url
    try:
        configuration = {"cloud_url": validate_cloud_url(cloud_url if isinstance(cloud_url, str) else "")}
    except SubscriptionError:
        raise ValueError("The app requires an HTTPS cloud origin or a loopback HTTP origin") from None
    executable = app / "Contents/MacOS/KaraHime"
    if not executable.is_file() or not (app / "Contents/Info.plist").is_file():
        raise ValueError("Build KaraHime.app before packaging")
    sources = source_files(root)
    if not (root / "karoki/pipeline.py") in sources or not (root / "scripts/manage.sh") in sources:
        raise ValueError("The source package is missing the service or bootstrap entry point")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".partial")
    try:
        with tempfile.TemporaryDirectory(prefix="karahime-package-") as staging:
            staged_app = Path(staging) / "KaraHime.app"
            shutil.copytree(app, staged_app, symlinks=True)
            (staged_app / "Contents/Resources/karahime-lyric-title").unlink(missing_ok=True)
            project = staged_app / "Contents/Resources/project"
            if project.is_symlink() or project.is_file():
                project.unlink()
            elif project.exists():
                shutil.rmtree(project)
            project.mkdir(parents=True)
            for path in sources:
                destination = project / path.relative_to(root)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, destination)
            (project / "edition.json").write_text(json.dumps(configuration, indent=2) + "\n", encoding="utf-8")
            bundled_files = sorted([path.relative_to(root).as_posix() for path in sources] + ["edition.json"])
            (project / BUNDLE_MANIFEST).write_text(json.dumps({"files": bundled_files}, indent=2) + "\n", encoding="utf-8")
            prepare_app_icon(root, staged_app)
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                for path in sorted(staged_app.rglob("*")):
                    if path.is_symlink():
                        # Versioned frameworks rely on these links at load time.
                        info = zipfile.ZipInfo(str(Path("KaraHime.app") / path.relative_to(staged_app)))
                        info.create_system = 3
                        info.external_attr = path.lstat().st_mode << 16
                        archive.writestr(info, os.readlink(path).encode("utf-8"))
                    elif path.is_file():
                        archive.write(path, str(Path("KaraHime.app") / path.relative_to(staged_app)))
        temporary.replace(output)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return {"path": str(output), "source_files": len(sources), "bytes": output.stat().st_size}


def prepare_app_icon(root: Path, app: Path) -> None:
    subprocess.run(["xcrun", "swift", str(ROOT / "scripts/build_app_icon.swift"),
                    str(root / "web/assets/app-icon.png"), str(app / "Contents/Resources")], check=True)
    # Replacing resources invalidates the original resource seal; sign the staged copy.
    subprocess.run(["codesign", "--force", "--sign", "-", str(app)], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, default=ROOT / "KaraHime.app")
    parser.add_argument("--output", type=Path, default=ROOT / "dist/KaraHime-mac-universal.zip")
    parser.add_argument("--cloud-url", required=True,
                        help="HTTPS service origin, or http://127.0.0.1:8090 for a test build using the local cloud server")
    args = parser.parse_args()
    result = package(ROOT, args.app, args.output, cloud_url=args.cloud_url)
    print(f"Packaged {result['source_files']} source files into {result['path']} ({result['bytes']} bytes)")


if __name__ == "__main__":
    main()
