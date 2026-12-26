import json
from pathlib import Path
import threading
import time

from fastapi.testclient import TestClient
import pytest
import uvicorn

from karoki.app_preferences import read_preferences, write_preferences
from karoki.controller import create_app


class _FakePipeline:
    """Minimal in-memory pipeline stub for /api/app-preferences and walkthrough E2E."""

    def __init__(self, root: Path, *, initial_prefs: dict | None = None):
        self.root = root
        self.providers = ["youtube", "youtube_music", "bilibili"]
        self.sources_configured = False
        if initial_prefs is not None:
            path = root / "data/app-preferences.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(initial_prefs), encoding="utf-8")

    async def app_preferences(self):
        return read_preferences(self.root) | {
            "providers": list(self.providers),
            "sources_configured": self.sources_configured,
        }

    async def set_app_preferences(self, language=None, providers=None, complete_onboarding=False,
                                  complete_walkthrough=False, use_china_mirror=None):
        previous = read_preferences(self.root)
        language = previous["language"] if language is None else language
        if complete_onboarding and providers is None:
            raise ValueError("Choose at least one video source before completing setup")
        if providers is not None:
            self.providers = list(providers)
            self.sources_configured = True
        write_preferences(
            self.root,
            language,
            onboarding_complete=previous["onboarding_complete"] or complete_onboarding,
            walkthrough_complete=previous["walkthrough_complete"] or complete_walkthrough,
            use_china_mirror=use_china_mirror,
        )
        return await self.app_preferences()

    async def start(self):
        pass

    async def close(self):
        pass

    async def resources(self):
        return {"status": "ready", "downloaded_bytes": 0, "total_bytes": 0, "fraction": 1}

    async def state(self):
        return {
            "current": None,
            "idle_preview": None,
            "items": [],
            "history": [],
            "player": {"status": "idle", "volume": 100, "pitch_steps": 0, "vocal_mode": "instrumental"},
        }

    async def microphone_state(self):
        return {"devices": [], "channels": [{"channel": 1}, {"channel": 2}]}

    async def recording_state(self):
        return {"recording": False}

    async def presentation(self):
        return {"mode": "split", "available": True}


def test_app_preferences_walkthrough_defaults_and_migration(tmp_path):
    # Brand-new installation without a preferences file needs both onboarding and walkthrough.
    fresh = read_preferences(tmp_path)
    assert fresh["onboarding_complete"] is False
    assert fresh["walkthrough_complete"] is False

    # Existing installation written before walkthrough tracking skips auto-launching the tour.
    prefs_file = tmp_path / "data/app-preferences.json"
    prefs_file.parent.mkdir(parents=True, exist_ok=True)
    prefs_file.write_text(json.dumps({"language": "zh", "onboarding_complete": True}), encoding="utf-8")
    existing = read_preferences(tmp_path)
    assert existing["onboarding_complete"] is True
    assert existing["walkthrough_complete"] is True

    # Fresh installer file (onboarding_complete: false, no walkthrough_complete) keeps walkthrough pending.
    prefs_file.write_text(json.dumps({"language": "zh", "onboarding_complete": False}), encoding="utf-8")
    pre_onboarding = read_preferences(tmp_path)
    assert pre_onboarding["walkthrough_complete"] is False

    # Completing onboarding keeps walkthrough_complete=False until explicitly completed.
    after_onboarding = write_preferences(tmp_path, "zh", onboarding_complete=True)
    assert after_onboarding["onboarding_complete"] is True
    assert after_onboarding["walkthrough_complete"] is False

    # Completing walkthrough persists and survives later language/mirror edits.
    after_tour = write_preferences(tmp_path, "zh", onboarding_complete=True, walkthrough_complete=True)
    assert after_tour["walkthrough_complete"] is True
    after_lang = write_preferences(tmp_path, "en", onboarding_complete=True)
    assert after_lang["language"] == "en"
    assert after_lang["walkthrough_complete"] is True


def test_app_preferences_api_rejects_remote_walkthrough_completion(tmp_path):
    pipeline = _FakePipeline(tmp_path, initial_prefs={
        "language": "zh",
        "onboarding_complete": True,
        "walkthrough_complete": False,
    })
    app = create_app(pipeline)

    # Non-local peer cannot mark host walkthrough complete.
    remote = TestClient(app, base_url="http://localhost", client=("192.168.1.50", 12345))
    response = remote.post("/api/app-preferences", json={"complete_walkthrough": True})
    assert response.status_code == 403

    # Local host can mark walkthrough complete.
    local = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 12345))
    ok = local.post("/api/app-preferences", json={"complete_walkthrough": True})
    assert ok.status_code == 200
    assert ok.json()["walkthrough_complete"] is True


def _launch_headless_browser(playwright):
    for kwargs in ({"headless": True}, {"headless": True, "channel": "chrome"}):
        try:
            return playwright.chromium.launch(**kwargs)
        except Exception:
            continue
    pytest.skip("No headless Chromium or Chrome executable available")


class _RunningServer:
    def __init__(self, app):
        self.config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error")
        self.server = uvicorn.Server(self.config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started and time.time() < deadline:
            time.sleep(0.05)
        sockets = self.server.servers[0].sockets
        port = sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}"

    def __exit__(self, *_):
        self.server.should_exit = True
        self.thread.join(timeout=5)


def test_walkthrough_e2e_new_user_existing_user_and_replay(tmp_path):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

    # 1. Brand-new user on native desktop host (390x820 narrow split-window layout).
    new_root = tmp_path / "new"
    pipeline = _FakePipeline(new_root, initial_prefs={"language": "zh", "onboarding_complete": False})
    app = create_app(pipeline)

    with _RunningServer(app) as url, sync_playwright() as p:
        browser = _launch_headless_browser(p)
        try:
            ctx = browser.new_context(viewport={"width": 390, "height": 820})
            ctx.add_init_script("Object.defineProperty(window, 'karahimeNativeWindow', { value: true });")
            page = ctx.new_page()
            # Stub discovery/library/subscription endpoints so no external network runs.
            pending = []
            page.route("**/api/discovery*", lambda r: r.fulfill(json={"results": []}))
            page.route("**/api/discovery*kind=next*", lambda route: pending.append(route), times=1)
            page.route("**/api/library", lambda r: r.fulfill(status=200, content_type="application/json", body='{"playlists":[]}'))
            page.route("**/api/subscription*", lambda r: r.fulfill(status=200, content_type="application/json", body='{"edition":"commercial","cloud_configured":false}'))

            page.goto(f"{url}/?native=1", wait_until="domcontentloaded")
            page.locator("#onboarding-continue").wait_for(state="visible")
            page.locator("#onboarding-continue").click()

            # Walkthrough auto-starts after onboarding + resources complete.
            card = page.locator("#walkthrough-card")
            card.wait_for(state="visible")
            assert card.get_attribute("data-step") == "search"
            assert page.locator(".walkthrough-step-pill").text_content() == "1 / 6"
            assert page.locator("#walkthrough-search-mock").is_visible()

            # A late first recommendation can switch the live panel to charts.
            page.wait_for_function("document.querySelector('#discovery-results').hasAttribute('aria-busy')")
            deadline = time.monotonic() + 3
            while not pending and time.monotonic() < deadline:
                page.wait_for_timeout(10)
            assert pending
            pending.pop().fulfill(json={"status": "NO_RESULTS", "results": []})
            page.locator('#search-panel[data-song-mode="charts"]').wait_for(state="attached", timeout=3000)
            assert page.locator("#discovery-content").is_hidden()
            page.keyboard.press("Tab")
            assert page.evaluate("document.activeElement.id") == "walkthrough-skip"
            page.keyboard.press("Shift+Tab")
            assert page.evaluate("document.activeElement.id") == "walkthrough-next"

            # Option A: spotlight extends up to include the .nav-rail in narrow mode.
            nav_top = page.locator(".nav-rail").bounding_box()["y"]
            spot_top = page.locator(".walkthrough-spotlight").bounding_box()["y"]
            assert spot_top <= nav_top + 1

            # Step 2: switches to queue tab & displays mock queue cards.
            page.locator("#walkthrough-next").click()
            assert card.get_attribute("data-step") == "queue"
            assert page.locator("body").get_attribute("data-view") == "queue"
            assert page.locator("#walkthrough-queue-mock .queue-card").count() == 2

            # Step 3: playback controls lit with mock playback state.
            page.locator("#walkthrough-next").click()
            assert card.get_attribute("data-step") == "playback"
            assert page.locator("body").get_attribute("data-walkthrough-mock-playback") == "true"

            # Step 4: microphones.
            page.locator("#walkthrough-next").click()
            assert card.get_attribute("data-step") == "microphones"

            # Step 5: QR code.
            page.locator("#walkthrough-next").click()
            assert card.get_attribute("data-step") == "qr"

            # Step 6: split window (final step -> 开始点歌).
            page.locator("#walkthrough-next").click()
            assert card.get_attribute("data-step") == "presentation"
            assert page.locator("#walkthrough-next").text_content() == "开始点歌"

            # Finish: overlay and all mocks removed, state restored, persisted on host.
            page.locator("#walkthrough-next").click()
            card.wait_for(state="detached")
            assert page.locator("#walkthrough-search-mock").count() == 0
            assert page.locator("#walkthrough-queue-mock").count() == 0
            assert page.locator(".walkthrough-demo-badge").count() == 0
            assert page.locator("body").get_attribute("data-walkthrough-mock-playback") is None
            assert page.locator("body").get_attribute("data-view") == "search"
            assert page.locator("#query").input_value() == ""

            assert page.locator("#search-panel").get_attribute("data-song-mode") == "charts"
            assert page.locator("#discovery-content").is_visible()
            assert not page.locator(".room, .playback-bar").evaluate_all("els => els.some(el => el.inert)")

            # Wait briefly for async POST /api/app-preferences persistence.
            deadline = time.time() + 5
            while not read_preferences(new_root)["walkthrough_complete"] and time.time() < deadline:
                time.sleep(0.05)
            assert read_preferences(new_root)["walkthrough_complete"] is True

            # Reloading does not auto-launch walkthrough again.
            page.reload(wait_until="domcontentloaded")
            page.locator("#search-button:not([disabled])").wait_for()
            page.wait_for_timeout(200)
            assert page.locator("#walkthrough-card").count() == 0

            # Manual replay from Settings -> About -> 功能导览 works and closes cleanly on Escape.
            page.locator("#settings-open").click()
            page.locator("#tab-settings-about").click()
            page.locator("#walkthrough-replay").click()
            card.wait_for(state="visible")
            assert card.get_attribute("data-step") == "search"
            page.keyboard.press("Escape")
            card.wait_for(state="detached")

            # Wide layout (1220x820): Step 2 keeps search view and highlights right-side queue directly.
            page.set_viewport_size({"width": 1220, "height": 820})
            page.evaluate("window.karahimeWalkthrough.start({ force: true })")
            card.wait_for(state="visible")
            page.locator("#walkthrough-next").click()
            assert card.get_attribute("data-step") == "queue"
            assert page.locator("body").get_attribute("data-view") == "search"
            page.keyboard.press("Escape")
            card.wait_for(state="detached")
            ctx.close()

            # 2. Existing user (legacy preferences without walkthrough_complete) skips auto-start.
            existing_root = tmp_path / "existing"
            existing_app = create_app(_FakePipeline(existing_root, initial_prefs={
                "language": "en",
                "onboarding_complete": True,
            }))
            with _RunningServer(existing_app) as existing_url:
                ctx2 = browser.new_context(viewport={"width": 390, "height": 820})
                page2 = ctx2.new_page()
                page2.route("**/api/discovery*", lambda r: r.fulfill(status=200, content_type="application/json", body='{"songs":[]}'))
                page2.route("**/api/library", lambda r: r.fulfill(status=200, content_type="application/json", body='{"playlists":[]}'))
                page2.route("**/api/subscription*", lambda r: r.fulfill(status=200, content_type="application/json", body='{"edition":"commercial","cloud_configured":false}'))
                page2.goto(f"{existing_url}/", wait_until="domcontentloaded")
                page2.locator("#search-button:not([disabled])").wait_for()
                page2.wait_for_timeout(200)
                assert page2.locator("#walkthrough-card").count() == 0

                # Non-native window manual replay omits Step 6 (5 steps total) and renders English copy.
                page2.evaluate("window.karahimeWalkthrough.start({ force: true })")
                page2.locator("#walkthrough-card").wait_for(state="visible")
                assert page2.locator(".walkthrough-step-pill").text_content() == "1 / 5"
                assert page2.locator("#walkthrough-title").text_content() == "Search for any song"
                ctx2.close()
        finally:
            browser.close()
