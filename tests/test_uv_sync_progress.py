import json
import platform
import subprocess
import sys

import pytest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WHEEL = f"https://files.example/pkg/demo_lib-1.0-cp312-cp312-macosx_11_0_{platform.machine()}.whl"
OTHER = "https://files.example/pkg/demo_lib-1.0-cp312-cp312-manylinux_2_17_x86_64.whl"
SDIST = "https://files.example/pkg/plain-2.0.tar.gz"


@pytest.mark.parametrize("mirrored", [False, True])
def test_reports_download_bytes_and_propagates_exit_code(tmp_path, mirrored):
    (tmp_path / "uv.lock").write_text(f"""
[[package]]
name = "demo-lib"
version = "1.0"
wheels = [{{ url = "{WHEEL}", size = 300 }}, {{ url = "{OTHER}", size = 900 }}]

[[package]]
name = "plain"
version = "2.0"
sdist = {{ url = "{SDIST}", size = 100 }}
""")
    scope = "index/mirror-hash" if mirrored else "pypi"
    source = "mirror.example" if mirrored else "files.example"
    cache = tmp_path / "cache"
    fake = tmp_path / "fake_uv.py"
    fake.write_text(f"""
import sys, time
from pathlib import Path
cache = Path({str(cache)!r})
print("DEBUG Identified uncached distribution: demo-lib==1.0", file=sys.stderr, flush=True)
print("DEBUG Identified uncached distribution: plain==2.0", file=sys.stderr, flush=True)
print("DEBUG Sending fresh GET request for: {WHEEL.replace("files.example", source)}", file=sys.stderr, flush=True)
time.sleep(1.5)
(cache / "wheels-v7/{scope}/demo-lib").mkdir(parents=True)
(cache / "wheels-v7/{scope}/demo-lib/1.0-cp312-cp312-macosx_11_0_{platform.machine()}.http").touch()
print("DEBUG Sending fresh GET request for: {SDIST.replace("files.example", source)}", file=sys.stderr, flush=True)
time.sleep(1.5)
(cache / "sdists-v10/{scope}/plain/2.0").mkdir(parents=True)
(cache / "sdists-v10/{scope}/plain/2.0/revision.http").touch()
print("Installed 2 packages", file=sys.stderr, flush=True)
time.sleep(1.2)
sys.exit(int(sys.argv[-2]))
""")
    for code in (0, 3):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/uv_sync_progress.py"), sys.executable, str(fake), str(code)],
            cwd=tmp_path, env={"UV_CACHE_DIR": str(cache)}, capture_output=True, text=True, timeout=30)
        lines = result.stderr.splitlines()
        progress = [json.loads(line[11:]) for line in lines if line.startswith("[Download] ")]
        assert result.returncode == code
        assert "Installed 2 packages" in lines and not any(line.startswith("DEBUG") for line in lines)
        assert {"downloaded_bytes": 300, "total_bytes": 400, "finished": False} in progress
        assert progress[-1] == {"downloaded_bytes": 400, "total_bytes": 400, "finished": code == 0}
        assert all(p["total_bytes"] == 400 for p in progress)
        __import__("shutil").rmtree(cache)


def test_windows_estimates_use_native_wheels(monkeypatch):
    from scripts import uv_sync_progress

    monkeypatch.setattr(sys, "platform", "win32")
    assert uv_sync_progress.compatible("pkg-1-py3-none-any.whl")
    assert uv_sync_progress.compatible("pkg-1-cp312-cp312-win_amd64.whl")
    assert uv_sync_progress.compatible("pkg-1-cp310-abi3-win_amd64.whl")
    assert not uv_sync_progress.compatible("pkg-1-cp312-cp312-win_arm64.whl")
    assert not uv_sync_progress.compatible(WHEEL)
    assert not uv_sync_progress.compatible(OTHER)


def test_both_launchers_use_the_same_setup_stages():
    import re

    mac = (ROOT / "native/launcher/main.swift").read_text()
    win = (ROOT / "native/windows/Setup.cs").read_text()
    labels = re.findall(r'localized\("([^"]+)", "([^"]+)"\)', next(
        line for line in mac.splitlines() if "static var stages:" in line))
    assert len(labels) == 6
    for index, name in enumerate(("ChineseStages", "EnglishStages")):
        line = next(line for line in win.splitlines() if name + " =" in line)
        assert re.findall(r'"([^"]+)"', line) == [pair[index] for pair in labels]


def test_windows_uv_tracks_mac_release_and_mirror_policy(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from native.windows import runtime_setup as setup

    mac = (ROOT / "scripts/bootstrap.sh").read_text()
    release = f"https://github.com/astral-sh/uv/releases/download/{setup.UV_VERSION}/"
    assert release in mac and setup.UV[0].startswith(release)
    monkeypatch.setenv("KARAHIME_USE_CHINA_MIRROR", "false")
    assert setup.mirror_for(*setup.UV) is None
    monkeypatch.setenv("KARAHIME_USE_CHINA_MIRROR", "true")
    assert setup.mirror_for(*setup.UV) == (
        f"https://downloads.karahime.space/dependencies/uv-{setup.UV_VERSION}-x86_64-pc-windows-msvc.zip")
