"""Headless Windows and Mac checks with no access to real subscription accounts."""

import os
import uuid

from fastapi.testclient import TestClient
import numpy as np
import pytest

from karoki.controller import create_app
from karoki.file_lock import lock_exclusive
from karoki.live_pitch import PitchStream, SAMPLE_RATE
from karoki.subscription_client import SubscriptionClient, WindowsCredentialStore
from karoki.version import APP_VERSION


def test_lock_contention_and_release(tmp_path):
    path = tmp_path / "launcher.lock"
    path.write_bytes(b"existing")
    with path.open("a") as second:
        with path.open("a") as first:
            lock_exclusive(first)
            second.seek(0)
            with pytest.raises(BlockingIOError):
                lock_exclusive(second, blocking=False)
        lock_exclusive(second, blocking=False)


@pytest.mark.skipif(os.name != "nt", reason="Uses the real Windows Credential Manager")
def test_windows_origin_isolation_and_deletion():
    origin = f"https://{uuid.uuid4().hex}.example.test"
    store = SubscriptionClient(origin).store
    assert isinstance(store, WindowsCredentialStore)
    try:
        assert store.load() is None
        store.save("first" * 10)
        assert SubscriptionClient(origin).store.load() == "first" * 10
        assert SubscriptionClient(origin + ".test").store.load() is None
        store.save("second" * 10)
        assert store.load() == "second" * 10
    finally:
        store.delete()
    store.delete()
    assert store.load() is None


def test_controller_routes_without_starting_media():
    from karoki.pipeline import Pipeline  # noqa: F401 - check platform imports

    client = TestClient(create_app(object()), base_url="http://localhost")
    assert client.get("/api/health").json() == {"status": "ready", "version": APP_VERSION}
    assert APP_VERSION in client.get("/").text


def test_windows_installer_and_client_share_api_version(tmp_path, monkeypatch):
    from karoki import controller

    monkeypatch.syspath_prepend(str(controller.ROOT / "scripts"))
    import package_windows as package

    monkeypatch.setattr(package, "WORK", tmp_path)
    monkeypatch.setattr(package, "APP", tmp_path / "app")
    package.sources()
    assert (package.APP / "karoki/windows_desktop.py").is_file()
    assert not (package.APP / "karoki/launcher.py").exists()
    assert (package.APP / "LICENSE").is_file()
    assert (package.APP / "windows-version.txt").read_text() == APP_VERSION
    assert f'#define ReleaseVersion "{APP_VERSION}"' in (tmp_path / "credential.iss").read_text()
    monkeypatch.setattr(controller, "WEB", package.APP / "web")
    client = TestClient(create_app(object()), base_url="http://localhost")
    assert f'id="app-version">{APP_VERSION}</span>' in client.get("/").text
    assert client.get("/api/health").json()["version"] == APP_VERSION


def test_live_pitch_with_bundled_detector():
    stream = PitchStream()
    t = np.arange(SAMPLE_RATE) / SAMPLE_RATE
    stream.add(0, 0.5 * np.sin(2 * np.pi * 440 * t) + 0.1 * np.sin(2 * np.pi * 880 * t))
    notes = np.array([midi for _, midi in stream.frames()])
    assert np.count_nonzero(np.abs(notes - 69) < 0.5) > 30


@pytest.mark.skipif(os.name != "nt", reason="Windows job object ownership")
def test_windows_child_teardown():
    import subprocess
    import sys
    from karoki.windows_runtime import ProcessJob

    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"]) as child:
        try:
            job = ProcessJob(child.pid)
            job.stop()
            child.wait(timeout=5)
        finally:
            if child.poll() is None:
                child.kill()


def test_shortcut_availability_follows_host_not_browser(monkeypatch):
    from karoki import controller

    for supported in (True, False):
        monkeypatch.setattr(controller, "_can_sign_shortcut", lambda: supported)
        client = TestClient(create_app(object()), base_url="http://localhost")
        page = client.get("/").text
        assert ('id="iphone-share" hidden' in page) is not supported
        assert 'id="join-qr"' in page
        if not supported:
            assert client.get("/api/iphone-shortcut").status_code == 501


@pytest.mark.skipif(os.name != "nt", reason="Windows launcher pipe")
def test_first_lyrics_with_launcher_pipe_open(tmp_path):
    import subprocess
    import sys

    # Exercise the first language model load while the launcher keeps stdin open.
    with subprocess.Popen([sys.executable, "-u", "-c", """
import asyncio, faulthandler, json, sys
from types import SimpleNamespace
from karoki.windows_desktop import watch_launcher
from pathlib import Path
from karoki.pipeline import Pipeline
from karoki.cache import CacheManager
faulthandler.dump_traceback_later(8, exit=True)
async def publish():
    server = SimpleNamespace(should_exit=False)
    watch_launcher(server)
    await asyncio.sleep(.3)
    assert not server.should_exit
    assert Pipeline._display_document(path)['language'] == 'en'
    assert CacheManager(Path(sys.argv[1])).touch([path]) == 1


path = Path(sys.argv[1]) / 'data/assets/cloud/fixture/lyrics.json'
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(json.dumps({'source': {'kind': 'provider_subtitle'},
                            'lines': [{'text': 'I will always remember how we used to sing together'}]}))
asyncio.run(publish())
""", str(tmp_path)], stdin=subprocess.PIPE) as child:
        try:
            assert child.wait(timeout=15) == 0
        finally:
            child.kill()
