"""Assemble the Windows x64 installer from the public client's allowlist."""
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib
import urllib.request
import zipfile

from PIL import Image

from package_mac import source_files

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "dist/windows"
APP = WORK / "app"
RUNTIME = APP / "runtime"
BIN = RUNTIME / "bin"
NATIVE = ROOT / "native/windows"
CACHE = ROOT / "dist/windows-downloads"
JSON = "https://raw.githubusercontent.com/nlohmann/json/v3.12.0/"


def fetch(url, digest):
    path = CACHE / ("bootstrap.exe" if "?" in url else url.split("/")[-1])
    if not path.exists():
        print("Fetching", path.name, flush=True)
        with urllib.request.urlopen(url, timeout=120) as source, path.open("wb") as output:
            shutil.copyfileobj(source, output)
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise RuntimeError(f"Checksum mismatch for {path.name}")
    return path


def run(*args, cwd=ROOT, **kwargs):
    subprocess.run(args, cwd=cwd, check=True, **kwargs)


def setup_files():
    run("uv", "export", "--locked", "--no-dev", "--no-emit-project", "--no-header",
        "--output-file", APP / "requirements.txt", stdout=subprocess.DEVNULL)
    shutil.copy2(NATIVE / "controls.js", APP)
    shutil.copy2(NATIVE / "runtime_setup.py", APP)
    shutil.copy2(NATIVE / "sitecustomize.py", APP)
    shutil.copy2(ROOT / "scripts/bootstrap_runtime.py", APP)
    shutil.copy2(ROOT / "scripts/uv_sync_progress.py", APP)
    shutil.copy2(ROOT / "uv.lock", APP)


def sources():
    for source in source_files(ROOT, windows=True):
        path = source.relative_to(ROOT)
        if path.parts[0] not in ("karoki", "web") and path.as_posix() not in ("LICENSE", "pyproject.toml", "scripts/probe_sources.py"):
            continue
        dest = APP / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / path, dest)
        if path.as_posix() in ("web/app.js", "web/subscription.js", "web/index.html", "web/i18n.js"):
            text = dest.read_text(encoding="utf-8").replace("Mac 钥匙串", "Windows 凭据管理器")
            text = text.replace("Mac's Keychain", "Windows Credential Manager").replace("macOS", "Windows")
            dest.write_text(re.sub(r"\bMac\b", "PC", text).replace("Finder", "Explorer"), encoding="utf-8")
    assert (APP / "karoki/__init__.py").is_file()
    # The uninstaller must be able to sign out even if Python has already been removed.
    sys.path.insert(0, str(ROOT))
    try:
        from karoki.subscription_client import WindowsCredentialStore
    finally:
        sys.path.pop(0)
    origin = "https://api.karahime.space"
    (APP / "edition.json").write_text(json.dumps({"cloud_url": origin}))
    target = WindowsCredentialStore(origin).target
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    (APP / "windows-version.txt").write_text(version, encoding="ascii")
    (WORK / "credential.iss").write_text(f'#define ReleaseVersion "{version}"\n#define CredentialTarget "{target}"\n', encoding="ascii")
    Image.open(APP / "web/assets/app-icon.png").save(WORK / "icon.ico", sizes=[(n, n) for n in (16, 32, 48, 64, 256)])


def native():
    sdk = fetch("https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.3537.50/microsoft.web.webview2.1.0.3537.50.nupkg",
                "5ea526bbd728adda0da4d31219267e96460494a427e4894c4e09d9f320f4b9aa")
    refs = []
    with zipfile.ZipFile(sdk) as archive:
        for name in ("lib/net462/Microsoft.Web.WebView2.Core.dll", "lib/net462/Microsoft.Web.WebView2.WinForms.dll",
                     "runtimes/win-x64/native/WebView2Loader.dll"):
            dest = APP / Path(name).name
            dest.write_bytes(archive.read(name))
            if name.startswith("lib/"):
                refs.append("/r:" + str(dest))
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    run(csc, "/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/codepage:65001",
        "/win32manifest:" + str(NATIVE / "app.manifest"),
        "/win32icon:" + str(WORK / "icon.ico"), "/out:" + str(APP / "KaraHime.exe"),
        "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll", "/r:System.IO.Compression.FileSystem.dll", "/r:System.Web.Extensions.dll",
        *refs, NATIVE / "Desktop.cs", NATIVE / "Maintenance.cs", NATIVE / "Setup.cs")
    fetch("https://raw.githubusercontent.com/mackron/miniaudio/0.11.23/miniaudio.h",
          "7e4f3f13c8fe66df2080ac3dd12a89193e3c2463cb7f067c798abd7331cd8ee6")
    fetch(JSON + "single_include/nlohmann/json.hpp", "aaf127c04cb31c406e5b04a63f1ae89369fccde6d8fa7cdda1ed4f32dfc5de63")
    shutil.copy2(fetch(JSON + "LICENSE.MIT", "46a65cffd1ea955132d95a8dd921640714a8d6b537d2e4e482d31145ae95b603"), BIN)
    shutil.copy2(fetch("https://msedge.sf.dl.delivery.mp.microsoft.com/filestreamingservice/files/6bc1cc9e-830a-4e02-b84e-12837808139d/MicrosoftEdgeWebview2Setup.exe",
                       "aa0d34bc63ae42c4f6164c2ee6ecfdf573004a2d073234ef23394a8d8ada2577"),
                 WORK / "WebView2Setup.exe")
    run("cl", "/nologo", "/std:c++17", "/EHsc", "/O2", "/MT", "/utf-8", "/I" + str(CACHE),
        "/Fe:" + str(BIN / "microphone.exe"), NATIVE / "microphone.cpp", "crypt32.lib", cwd=WORK)


if __name__ == "__main__":
    CACHE.mkdir(parents=True, exist_ok=True)
    BIN.mkdir(parents=True)
    sources()
    setup_files()
    native()
