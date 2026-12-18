"""Install pinned runtime components in the user's Windows application directory."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

from bootstrap_runtime import NODE_VERSION, FFMPEG_BASE, download_with_fallback, log
from karoki.required_resources import finish_setup, setup_kind, setup_ready
from karoki.app_preferences import read_preferences

ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / "runtime"
BIN = RUNTIME / "bin"
CACHE = RUNTIME / "downloads"
PACKAGES = RUNTIME / "python/Lib/site-packages"
REQUIREMENTS = ROOT / "requirements.txt"
UV_VERSION = "0.13.0"
UV = (f"https://github.com/astral-sh/uv/releases/download/{UV_VERSION}/uv-x86_64-pc-windows-msvc.zip",
      "088962f9e7b7bd9ea740c04c650b2a21c8928c345bd99ac24350dc924dba656c")
SEVEN = ("https://github.com/ip7z/7zip/releases/download/26.06/7zr.exe",
         "e80db2dad715a6c5adabe292d31ed54e11f4e9b99ca349827b50573b175891bc")
MPV = ("https://github.com/shinchiro/mpv-winbuild-cmake/releases/download/20261210/mpv-x86_64-20261210-git-afd386480c.7z",
       "f91b579ecbbf620c7dcd4de100e5a79589fb5ea224e9d2e95c78c792d5eea63a")
FFMPEG = ("https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip",
          "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd")
NODE = (f"https://nodejs.org/dist/v{NODE_VERSION}/node-v{NODE_VERSION}-win-x64.zip",
        "158f7685b44de51f6c0df1d153526cbcd3e1bc739a8dfc607721cef75de9e541")
VULKAN = "0ddf3ef0d813a5e82251ca94c7ca8d1aec5210a209805c7fec910e7686e9e1f6"
NOTO = "https://raw.githubusercontent.com/notofonts/noto-cjk/f8d157532fbfaeda587e826d4cd5b21a49186f7c/"
FONTS = [
    ("Sans/OTF/SimplifiedChinese/NotoSansCJKsc-Bold.otf", "b5f0d1a190a7f9b43c310a8850630af12553df32c4c050543f9059732d9b4c0a"),
    ("Sans/OTF/Japanese/NotoSansCJKjp-Bold.otf", "e53dcb0dcb2922e45d01aae1ebd2f382bb81d4229b18b6b883bd170678af1f76"),
    ("Serif/OTF/SimplifiedChinese/NotoSerifCJKsc-Bold.otf", "8af07d4b6c2e82bcc72a30e066eaf295f11b9424f4aad2eaa9fe0e9c3b38fc73"),
    ("Sans/LICENSE", "6a73f9541c2de74158c0e7cf6b0a58ef774f5a780bf191f2d7ec9cc53efe2bf2"),
]


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def mirror_for(url, expected):
    name = url.split("/")[-1]
    if url in (MPV[0], FFMPEG[0]):
        return f"{FFMPEG_BASE}/{name}"
    if url == SEVEN[0]:
        return f"{FFMPEG_BASE}/windows/7zr-26.06.exe"
    if url.startswith(NOTO):
        return f"{FFMPEG_BASE}/windows/fonts/{expected[:12]}/{name}"
    if os.environ.get("KARAHIME_USE_CHINA_MIRROR") == "true":
        if url == UV[0]:
            return f"{FFMPEG_BASE}/uv-{UV_VERSION}-x86_64-pc-windows-msvc.zip"
        if url == NODE[0]:
            return f"https://cdn.npmmirror.com/binaries/node/v{NODE_VERSION}/{name}"
    return None


def part(index, total, name):
    print(f"[SetupPart] {index}/{total} {name}", file=sys.stderr, flush=True)


def fetch(url, expected):
    target = CACHE / url.split("/")[-1]
    if not target.exists() or digest(target) != expected:
        source = download_with_fallback(url, mirror_for(url, expected), target, expected, CACHE)
        log(f"Verified {source}")
    return target


def run(*args):
    subprocess.run(args, check=True, cwd=ROOT, stdout=sys.stderr, creationflags=subprocess.CREATE_NO_WINDOW)


def current(name, version):
    marker = RUNTIME / (name + ".json")
    if name == "packages" and not all((PACKAGES / entry).is_file() for entry in (
            "uvicorn/__init__.py", "fastapi/__init__.py", "onnxruntime/__init__.py",
            "playwright/__init__.py", "win32/win32cred.pyd")):
        return False
    try:
        state = json.loads(marker.read_text(encoding="utf-8"))
        if (state["version"] == version and state["files"]
                and all((RUNTIME / path).stat().st_size == size for path, size in state["files"].items())):
            return True
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return False


def component(name, version, install):
    """Commit each completed component separately so retries reuse successful steps."""
    marker = RUNTIME / (name + ".json")
    print("[Setup] Installing " + name, file=sys.stderr, flush=True)
    with tempfile.TemporaryDirectory(dir=RUNTIME, prefix="setup-") as stage:
        files = install(Path(stage))
        sizes = {str(path.relative_to(RUNTIME)): path.stat().st_size for path in files}
        if not sizes or not all(sizes.values()):
            raise RuntimeError(f"Incomplete {name} installation")
        pending = Path(stage) / "state.json"
        pending.write_text(json.dumps({"version": version, "files": sizes}), encoding="utf-8")
        pending.replace(marker)


def replace_tree(source, destination):
    # Keep the backup outside the temporary directory if rollback itself fails.
    previous = destination.with_name(destination.name + ".previous")
    if previous.exists():
        if not destination.exists():
            previous.replace(destination)
        else:
            shutil.rmtree(previous)
    if destination.exists():
        destination.replace(previous)
    try:
        source.replace(destination)
    except OSError:
        if previous.exists():
            previous.replace(destination)
        raise
    if previous.exists():
        shutil.rmtree(previous)


def packages(stage):
    part(1, 2, "uv")
    with zipfile.ZipFile(fetch(*UV)) as archive:
        tool = Path(archive.extract("uv.exe", stage))
    part(2, 2, "packages")
    target = stage / "packages"
    os.environ["UV_CACHE_DIR"] = str(CACHE / "uv")
    args = [sys.executable, "-X", "utf8", "uv_sync_progress.py", tool, "pip", "install", "--no-config", "--no-build", "--require-hashes", "--no-deps",
            "--python", sys.executable, "--target", target, "-r", REQUIREMENTS]
    if os.environ.get("KARAHIME_USE_CHINA_MIRROR") == "true":
        try:
            log("Using the Tsinghua PyPI mirror for locked Python packages.")
            run(*args, "--default-index", "https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple")
        except subprocess.CalledProcessError:
            log("Retrying Python packages from the standard index.")
            run(*args)
    else:
        run(*args)
    shutil.rmtree(target / "bin", ignore_errors=True)
    PACKAGES.parent.mkdir(parents=True, exist_ok=True)
    replace_tree(target, PACKAGES)
    # Record every installed distribution and its top-level module entry points.
    files = set(PACKAGES.glob("*.dist-info/METADATA"))
    for pattern in ("*/__init__.py", "*.py", "*.pyd", "win32/*.pyd"):
        files.update(path for path in PACKAGES.glob(pattern) if path.stat().st_size)
    return sorted(files)


def browser(stage):
    # A damaged Playwright directory may still carry its own completion marker.
    folder = stage / "browsers"
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(folder)
    args = [sys.executable, "-m", "playwright", "install", "chromium", "--only-shell"]
    if os.environ.get("KARAHIME_USE_CHINA_MIRROR") == "true":
        os.environ["PLAYWRIGHT_DOWNLOAD_HOST"] = FFMPEG_BASE + "/playwright"
        try:
            run(*args)
        except subprocess.CalledProcessError:
            log("Retrying Chromium from the standard Playwright CDN.")
            del os.environ["PLAYWRIGHT_DOWNLOAD_HOST"]
            run(*args)
    else:
        run(*args)
    loader = next(p for p in folder.rglob("vulkan-1.dll") if digest(p) == VULKAN)
    shell = next(folder.rglob("*headless*shell.exe"))
    shutil.copy2(loader, BIN)
    destination = RUNTIME / "browsers"
    replace_tree(folder, destination)
    return [BIN / loader.name, destination / loader.relative_to(folder), destination / shell.relative_to(folder)]


def media(stage):
    part(1, 2 + len(FONTS), "7-Zip")
    tool = fetch(*SEVEN)
    part(2, 2 + len(FONTS), "mpv")
    run(tool, "x", fetch(*MPV), "-o" + str(stage), "-y")
    files = [next(stage.rglob("mpv.exe")), *stage.rglob("*.dll")]
    return [Path(shutil.copy2(path, BIN)) for path in files]


def install_fonts(fonts):
    files = []
    for index, (name, expected) in enumerate(FONTS, 3):
        part(index, 2 + len(FONTS), Path(name).stem)
        files.append(Path(shutil.copy2(fetch(NOTO + name, expected), fonts)))
    return files


def extract(archive, names):
    if archive == NODE:
        part(2, 3, "Node.js")
    else:
        part(3, 3, "FFmpeg")
    with zipfile.ZipFile(fetch(*archive)) as source:
        for filename, output in names.items():
            member = next(n for n in source.namelist() if n.endswith("/" + filename))
            with source.open(member) as src, (BIN / output).open("wb") as dst:
                shutil.copyfileobj(src, dst)
    return [BIN / name for name in names.values()]


def main():
    prefs = read_preferences(ROOT)
    fonts = RUNTIME / "fonts"
    version = re.search(r"^playwright==(\S+)", REQUIREMENTS.read_text(encoding="utf-8"), re.M)[1]
    groups = [
        [("node", NODE[1], lambda _: extract(NODE, {"node.exe": "node.exe", "LICENSE": "node.LICENSE"})),
         ("ffmpeg", FFMPEG[1], lambda _: extract(FFMPEG, {n: n for n in ("ffmpeg.exe", "ffprobe.exe")}))],
        [("packages", digest(REQUIREMENTS) + sys.version.split()[0], packages)],
        [("browser", version + VULKAN, browser)],
        [("mpv", MPV[1], media),
         ("fonts", "".join(d for _, d in FONTS),
          lambda _: install_fonts(fonts))],
    ]
    pending = [[item for item in group if not current(*item[:2])] for group in groups]
    state = ROOT / "data/tools/setup-state.json"
    if "--check" in sys.argv:
        if not any(pending) and setup_ready(ROOT):
            return
        raise SystemExit(10 if setup_kind(ROOT) == "update" or prefs["onboarding_complete"] else 11)
    os.environ["KARAHIME_USE_CHINA_MIRROR"] = "true" if prefs.get("use_china_mirror") else "false"
    if not any(pending) and setup_ready(ROOT):
        return
    for path in RUNTIME.glob("setup-*"):
        if (re.fullmatch(r"setup-[a-z0-9_]{8}", path.name) and path.is_dir()
                and not path.is_symlink() and not path.is_junction()):
            shutil.rmtree(path)
    CACHE.mkdir(exist_ok=True)
    (BIN / "portable_config").mkdir(exist_ok=True)
    fonts.mkdir(exist_ok=True)
    state.parent.mkdir(parents=True, exist_ok=True)
    if state.exists():
        state.replace(state.with_name("setup-state.previous.json"))
    for step, group in enumerate(pending, 1):
        print(f"[SetupStage] {step}/6", file=sys.stderr, flush=True)
        for item in group:
            component(*item)
    print("[SetupStage] 5/6", file=sys.stderr, flush=True)
    run(sys.executable, "-m", "karoki.required_resources")
    shutil.rmtree(CACHE, ignore_errors=True)
    print("[SetupStage] 6/6", file=sys.stderr, flush=True)
    shell = next((RUNTIME / "browsers").rglob("*headless*shell.exe"))
    finish_setup(ROOT, shell, BIN / "mpv.exe", "ready" if (BIN / "microphone.exe").is_file() else "missing")


if __name__ == "__main__":
    if "--wait-for-job" in sys.argv:
        # .NET's redirected StreamWriter can emit a UTF-8 preamble on open or close.
        signal = sys.stdin.buffer.read(16)
        if signal.replace(b"\xef\xbb\xbf", b"") != b"\x01":
            raise SystemExit(f"Installer supervision failed ({signal.hex()})")
    main()
