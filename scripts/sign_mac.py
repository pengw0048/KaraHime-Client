"""Sign and notarize a universal Mac app and disk image with your own credentials."""
import os
import json
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
SIGNER = os.environ["KARAHIME_SIGNER"]
NOTARY_PROFILE = os.environ["KARAHIME_NOTARY_PROFILE"]
CLOUD_URL = "https://api.karahime.space"
FEED_URL = "https://karahime.space/site-assets/appcast.xml"


def version() -> str:
    return tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]


def archive_name(value: str) -> str:
    return f"KaraHime-commercial-{value}-mac-universal.dmg"


def run(*args, **kwargs) -> subprocess.CompletedProcess:
    print("+", " ".join(str(arg) for arg in args), flush=True)
    return subprocess.run([str(arg) for arg in args], check=True, **kwargs)


def output(*args) -> str:
    return subprocess.run([str(arg) for arg in args], check=True, capture_output=True, text=True).stdout


def notarize(path: Path, receipt: Path) -> None:
    result = output("xcrun", "notarytool", "submit", path, "--keychain-profile", NOTARY_PROFILE,
                    "--wait", "--output-format", "json")
    receipt.write_text(result)
    status = json.loads(result).get("status")
    if status != "Accepted":
        raise SystemExit(f"Notarization of {path.name} returned {status}; see {receipt}")


def check_bundle(app: Path, value: str) -> None:
    configuration = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    assert configuration["CFBundleShortVersionString"] == configuration["CFBundleVersion"] == value
    assert configuration["LSMinimumSystemVersion"] == "15.0"
    assert configuration["SUFeedURL"] == FEED_URL
    for binary in ("MacOS/KaraHime", "Resources/karoki-mic-helper", "Resources/karahime-titlebar.dylib",
                   "Frameworks/Sparkle.framework/Sparkle"):
        architectures = output("xcrun", "lipo", "-archs", app / "Contents" / binary).split()
        assert {"arm64", "x86_64"} <= set(architectures), binary
    project = app / "Contents/Resources/project"
    assert json.loads((project / "edition.json").read_text()) == {"cloud_url": CLOUD_URL}
    for path in ("data", ".git", ".venv", "scripts/sign_mac.py"):
        assert not (project / path).exists(), path


def sign(app: Path, stage: Path, value: str) -> None:
    """Sign nested code inside out; only the app and microphone helper carry the audio-input entitlement."""
    entitlements = stage / "audio-input.entitlements"
    entitlements.write_bytes(plistlib.dumps({"com.apple.security.device.audio-input": True}))
    resources = app / "Contents/Resources"
    framework = app / "Contents/Frameworks/Sparkle.framework"
    sparkle = framework / "Versions/B"
    microphone = resources / "karoki-mic-helper"
    for target in (sparkle / "XPCServices/Downloader.xpc", sparkle / "XPCServices/Installer.xpc",
                   sparkle / "Autoupdate", sparkle / "Updater.app", framework,
                   resources / "karahime-titlebar.dylib", microphone, app):
        flags = ["--entitlements", entitlements] if target in (app, microphone) else ["--preserve-metadata=entitlements"]
        run("codesign", "--force", "--sign", SIGNER, "--options", "runtime", "--timestamp", *flags, target)
    run("codesign", "--verify", "--deep", "--strict", app)
    check_bundle(app, value)


def verify_dmg(dmg: Path, signed_app: Path, value: str) -> dict:
    run("hdiutil", "verify", dmg, capture_output=True)
    run("codesign", "--verify", "--strict", dmg)
    run("xcrun", "stapler", "validate", dmg, capture_output=True)
    run("spctl", "--assess", "--type", "open", "--context", "context:primary-signature", "--verbose=2", dmg)
    with tempfile.TemporaryDirectory(prefix="karahime-mount-") as point:
        mount = Path(point)
        run("hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", mount, dmg, capture_output=True)
        try:
            app = mount / "KaraHime.app"
            assert (mount / "Applications").readlink() == Path("/Applications")
            check_bundle(app, value)
            project = app / "Contents/Resources/project"
            manifest = json.loads((project / ".karahime-bundle.json").read_text())["files"]
            for name in manifest:
                assert (project / name).read_bytes() == (signed_app / "Contents/Resources/project" / name).read_bytes(), name
            run("codesign", "--verify", "--deep", "--strict", app)
            run("xcrun", "stapler", "validate", app, capture_output=True)
            gatekeeper = subprocess.run(["spctl", "--assess", "--type", "execute", "--verbose=4", str(app)],
                                        check=True, capture_output=True, text=True).stderr.strip()
            return {"version": value, "matched_bundle_files": len(manifest), "gatekeeper": gatekeeper}
        finally:
            run("hdiutil", "detach", mount, capture_output=True)


def clean_tree() -> None:
    if output("git", "-C", ROOT, "status", "--porcelain"):
        raise SystemExit("Commit or set aside local changes first; the release must match a commit")


def build() -> None:
    value = version()
    clean_tree()
    # Installs run `uv sync --locked`; a lock that names another project version breaks every one.
    run("uv", "lock", "--check", cwd=ROOT)
    stage = ROOT / "data/releases" / value
    stage.mkdir(parents=True, exist_ok=True)
    # publish trusts this receipt, so a build that fails later must not leave the previous one behind.
    (stage / "dmg-verification.json").unlink(missing_ok=True)
    app, package, final = stage / "KaraHime.app", stage / "package.zip", stage / "final"
    shutil.rmtree(app, ignore_errors=True)
    shutil.rmtree(final, ignore_errors=True)
    run("sh", ROOT / "scripts/build_launcher.sh", app, "public")
    run(sys.executable, ROOT / "scripts/package_mac.py", "--app", app,
        "--cloud-url", CLOUD_URL, "--output", package)
    run("ditto", "-x", "-k", package, final)
    signed = final / "KaraHime.app"
    sign(signed, stage, value)
    notary = stage / f"KaraHime-{value}-app-notary.zip"
    run("ditto", "-c", "-k", "--keepParent", signed, notary)
    notarize(notary, stage / "app-notarization.json")
    run("xcrun", "stapler", "staple", signed)
    run("xcrun", "stapler", "validate", signed)
    run("spctl", "--assess", "--type", "execute", "--verbose=4", signed)
    dmg = ROOT / "dist" / archive_name(value)
    run("uv", "run", "--script", ROOT / "scripts/create_dmg.py", "--app", signed, "--output", dmg)
    run("codesign", "--force", "--sign", SIGNER, "--timestamp", dmg)
    notarize(dmg, stage / "dmg-notarization.json")
    run("xcrun", "stapler", "staple", dmg)
    (stage / "dmg-verification.json").write_text(json.dumps(verify_dmg(dmg, signed, value), indent=2) + "\n")


if __name__ == "__main__":
    build()
