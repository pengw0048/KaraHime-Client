from pathlib import Path

import pytest


def test_appearance_applies_live_and_survives_reload():
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    web = Path(__file__).resolve().parents[1] / "web"

    def serve(route):
        name = route.request.url.rsplit("/", 1)[-1] or "index.html"
        if name in {"index.html", "style.css", "theme.css", "theme.js"}:
            route.fulfill(path=web / name)
        else:
            route.abort()

    with sync_playwright() as playwright:
        for channel in (None, "chrome"):
            try:
                browser = playwright.chromium.launch(headless=True, channel=channel)
                break
            except Exception:
                continue
        else:
            pytest.skip("Headless Chromium unavailable")
        page = browser.new_page()
        page.route("**/*", serve)
        page.add_init_script("document.addEventListener('DOMContentLoaded', () => document.body.dataset.native = 'true')")
        page.goto("http://localhost/")
        page.evaluate("""() => {
            document.querySelector("#settings").showModal();
            document.querySelector("#settings-appearance").hidden = false;
        }""")

        def colors():
            return page.evaluate("""() => [
                ".topbar", ".nav-rail", ".search-section", ".library-section",
                ".queue-section", ".playback-bar", "#settings", "#search-button"
            ].map(selector => getComputedStyle(document.querySelector(selector)).background)""")

        def scene():
            return page.evaluate("getComputedStyle(document.body, '::before').backgroundImage")

        classic = page.locator('.theme-hue input[value="classic"]')
        initial = colors()
        assert classic.is_checked() and "scene-desktop" in scene()
        page.check('.theme-mode input[value="day"]')
        assert not classic.is_visible() and scene() == "none"
        assert page.is_checked('.theme-hue input[value="290"]')
        page.check('.theme-mode input[value="night"]')
        assert classic.is_checked() and "scene-desktop" in scene()
        page.check('.theme-hue input[value="290"]')
        assert colors() == initial and scene() == "none"
        page.check('.theme-hue input[value="250"]')
        assert all(a != b for a, b in zip(initial, colors()))
        page.check('.theme-mode input[value="day"]')
        day = colors()
        assert all(a != b for a, b in zip(initial, day))
        page.check('.theme-hue input[value="185"]')
        teal = colors()
        assert day[:-1] == teal[:-1]  # Preserve neutral surfaces in day mode.
        assert day[-1] != teal[-1]
        assert page.evaluate("getComputedStyle(document.querySelector('#settings')).backgroundColor") == "rgb(255, 255, 255)"
        assert page.evaluate("""() => {
            const results = document.querySelector('#search-results');
            results.hidden = false;
            results.replaceChildren();
            results.setAttribute('aria-busy', 'true');
            const spinner = getComputedStyle(results, '::before');
            return spinner.borderTopColor === getComputedStyle(results).color
                && spinner.borderRightColor === spinner.borderTopColor
                && spinner.borderTopColor !== getComputedStyle(document.body).backgroundColor;
        }""")
        # Day-mode accents must preserve readable labels and wallet plan selection.
        page.check('.theme-hue input[value="355"]')
        assert page.evaluate("""() => {
            const skip = document.querySelector('#skip');
            skip.disabled = false;
            const count = document.querySelector('#nav-queue-count');
            const queue = count.closest('button');
            queue.classList.add('active');
            const [monthly, yearly] = document.querySelectorAll('.subscription-plan-buttons button');
            monthly.setAttribute('aria-pressed', 'false');
            yearly.setAttribute('aria-pressed', 'true');
            return getComputedStyle(skip).color === 'rgb(255, 255, 255)'
                && getComputedStyle(count).color === getComputedStyle(queue).color
                && getComputedStyle(monthly).backgroundColor !== getComputedStyle(yearly).backgroundColor;
        }""")
        page.check('.theme-hue input[value="185"]')
        assert scene() == "none"
        page.reload()
        assert colors() == teal
        assert scene() == "none"
        page.evaluate("document.querySelector('#theme-reset').click()")
        assert colors() == initial
        assert classic.is_checked() and "scene-desktop" in scene()
        page.evaluate("""localStorage.setItem("karahime.theme", JSON.stringify({
            hue: 2, brightness: 0.8, mode: "day", backgroundImage: false
        }))""")
        page.reload()
        assert page.is_checked('.theme-hue input[value="355"]')
        assert page.is_checked('.theme-mode input[value="day"]')
        assert scene() == "none"
        # WebKit can execute deferred scripts before the linked styles are available.
        page.evaluate("""localStorage.setItem("karahime.theme", JSON.stringify({
            hue: 57, brightness: 0.82, mode: "day", backgroundImage: true
        }))""")
        html = (web / "index.html").read_text()
        for sheet, rel in (("style.css", "stylesheet"), ("theme.css", "stylesheet"), ("theme.css", "alternate")):
            late_css = html.replace(f'rel="stylesheet" href="/{sheet}"', f'rel="{rel}" data-href="/{sheet}"')
            late_css = late_css.replace("</body>", """<script>
                document.addEventListener("DOMContentLoaded", () => {
                    const link = document.querySelector("link[data-href]");
                    link.addEventListener("load", () => {
                        window.colorAtSheetLoad = document.querySelector('meta[name="theme-color"]').content;
                    });
                    link.rel = "stylesheet";
                    link.href = link.dataset.href;
                });
            </script></body>""")
            page.route("http://localhost/", lambda route: route.fulfill(content_type="text/html", body=late_css))
            page.reload()
            if rel == "stylesheet":
                assert page.evaluate("window.colorAtSheetLoad") == "#fff"
            # An initially alternate link only gets the window load fallback.
            assert page.locator('meta[name="theme-color"]').get_attribute("content") == "#fff"
        assert page.is_checked('.theme-hue input[value="65"]')
        assert page.evaluate("getComputedStyle(document.querySelector('#settings')).backgroundColor") == "rgb(255, 255, 255)"
        page.evaluate("""document.querySelector('.theme-mode input[value="night"]').click()""")
        assert all(a != b for a, b in zip(initial, colors()))
        assert scene() == "none"
        browser.close()
