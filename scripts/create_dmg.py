# /// script
# requires-python = ">=3.12"
# dependencies = ["dmgbuild==1.6.7"]
# ///
"""Create a drag-to-Applications disk image from a completed, signed app."""

from __future__ import annotations

import argparse
from pathlib import Path
import signal
import subprocess
import tempfile


def verify_app(app: Path) -> None:
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)


def create_dmg(app: Path, output: Path) -> dict:
    from dmgbuild import build_dmg

    app, output = app.resolve(), output.resolve()
    if not (app / "Contents/MacOS/KaraHime").is_file():
        raise ValueError("Supply a completed KaraHime.app")
    if output.suffix != ".dmg" or output.is_relative_to(app):
        raise ValueError("The output must be a .dmg outside the application bundle")
    verify_app(app)
    output.parent.mkdir(parents=True, exist_ok=True)
    mounted_devices = set()

    def progress(event):
        if event.get("type") != "command::finished" or event.get("ret"):
            return
        if event.get("command") == "hdiutil::attach":
            mounted_devices.update(entity["dev-entry"] for entity in event["output"]["system-entities"]
                                   if entity.get("mount-point"))
        elif event.get("command") == "hdiutil::detach":
            mounted_devices.clear()

    def verify_contents(mount_point, settings):
        mounted = Path(mount_point)
        if not (mounted / "Applications").is_symlink() or (mounted / "Applications").readlink() != Path("/Applications"):
            raise ValueError("The disk image is missing the Applications shortcut")
        verify_app(mounted / "KaraHime.app")

    # Keep the old output intact until the image and copied app are verified.
    with tempfile.TemporaryDirectory(prefix="karahime-dmg-", dir=output.parent) as staging:
        temporary = Path(staging) / output.name
        try:
            build_dmg(str(temporary), "KaraHime", settings={
                "format": "UDZO", "filesystem": "HFS+",
                "files": [(str(app), "KaraHime.app")],
                "symlinks": {"Applications": "/Applications"},
                "background": "builtin-arrow",
                "window_rect": ((160, 160), (640, 280)),
                "icon_locations": {"KaraHime.app": (160, 120), "Applications": (480, 120)},
                "icon_size": 96, "text_size": 14,
                "default_view": "icon-view", "arrange_by": None,
                "show_toolbar": False, "show_status_bar": False, "show_sidebar": False,
                "create_hook": verify_contents,
            }, callback=progress)
            subprocess.run(["hdiutil", "verify", str(temporary)], check=True, stdout=subprocess.DEVNULL)
            temporary.replace(output)
        finally:
            # Also covers interruption or an error after dmgbuild's own cleanup.
            for device in mounted_devices:
                subprocess.run(["hdiutil", "detach", "-force", device],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"path": str(output), "bytes": output.stat().st_size}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, required=True, help="Completed and signed KaraHime.app")
    parser.add_argument("--output", type=Path, required=True, help="Destination .dmg")
    args = parser.parse_args()

    def interrupted(signum, frame):
        raise InterruptedError("Disk image creation interrupted")

    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, interrupted)
    result = create_dmg(args.app, args.output)
    print(f"Created {result['path']} ({result['bytes']} bytes)")


if __name__ == "__main__":
    main()
