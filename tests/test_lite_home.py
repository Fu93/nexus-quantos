"""No-build first run should support a real exchange import without any broker session."""

import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from api.routers import health, views
from test_offline_workspace import cache, daily, publish  # noqa: F401


@pytest.fixture
def home(cache, monkeypatch, tmp_path):
    from core import paths

    monkeypatch.setattr(paths, "FROZEN_DEMO", False)
    monkeypatch.setattr(health, "FROZEN_DEMO", False)
    monkeypatch.setattr(views, "dist_dir", tmp_path / "no-build")
    monkeypatch.setattr(views, "frontend_dir", Path(__file__).resolve().parents[1] / "frontend")
    return cache


def test_lite_workspace_keeps_preferred_code_first_and_validates_the_listing(home, monkeypatch):
    for code in ("2330", "0050", "2303", "2603", "2317", "2454"):
        publish(home, daily(24, code + ".TW"), code + "_TW.json")
    response = health.local_history("2603.TW")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    report = json.loads(response.body)["data"]
    assert report["preferred"] == "2603" and report["items"][0]["code"] == "2603"
    assert len(report["items"]) == 4 and report["partial"]
    assert str(home) not in response.body.decode()
    for value in ("2330\n", "2330,0050", "2603.TWO", "1234&&pwd", "00687C", ""):
        assert health.local_history(value).status_code == 400
    monkeypatch.setattr(health, "FROZEN_DEMO", True)
    assert health.local_history().status_code == 409


def setup(page, *, remote=False):
    origin = "https://desk.invalid" if remote else "http://127.0.0.1:8502"
    unexpected = []
    failures = []
    page.on("pageerror", lambda exc: unexpected.append(str(exc)))
    page.set_default_timeout(6000)

    def dispatch(route):
        address = urlparse(route.request.url)
        query = parse_qs(address.query)
        if not route.request.url.startswith(origin + "/") or route.request.method != "GET":
            unexpected.append(route.request.url)
            return route.abort()
        if address.path == "/":
            result = views.serve_index(query.get("lang", ["zh-TW"])[0])
            return route.fulfill(body=result.body, status=result.status_code, content_type="text/html; charset=utf-8")
        if address.path == "/api/local/history":
            if failures:
                return route.fulfill(status=503)
            result = health.local_history(query.get("symbol", [None])[0])
            return route.fulfill(body=result.body, status=result.status_code, content_type="application/json")
        unexpected.append(address.path)
        route.abort()

    page.route("**/*", dispatch)
    return origin, unexpected, failures


@pytest.mark.parametrize("width,language", [(320, "zh-TW"), (390, "en"), (1440, "en")])
def test_lite_page_can_import_refresh_copy_and_switch_to_the_right_instrument(home, chromium_browser, width, language):
    from playwright.sync_api import expect

    page = chromium_browser.new_page(viewport={"width": width, "height": 880})
    try:
        origin, unexpected, failures = setup(page)
        page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=origin)
        page.goto(origin + "/?symbol=6488.TWO&lang=" + language)
        refresh = page.locator("#refresh")
        expect(refresh).to_be_enabled()
        assert page.locator("#history").inner_text() == "quantos sync --type history --codes 6488"
        assert page.locator("#desk").get_attribute("href") == f"/terminal?symbol=6488&lang={language}"
        assert page.locator("#try").get_attribute("href") == f"http://127.0.0.1:8503/?lang={language}"
        assert page.locator("#intro").is_visible() and page.locator("#quotes").is_hidden()
        page.locator("#history + button").click()
        assert page.evaluate("navigator.clipboard.readText()") == "quantos sync --type history --codes 6488"
        publish(home, daily(24, "6488.TWO"), "6488_TWO.json")
        publish(home, daily(2, "2330.TW"), "2330_TW.json")
        refresh.click()
        expect(page.locator("#quotes .row")).to_have_count(2)
        assert page.locator("#intro").is_hidden() and page.locator("#notice").is_visible()
        assert "NT$20,023.00" in page.locator("#quotes a").inner_text()
        assert page.locator("#quotes a").get_attribute("href") == f"/terminal?symbol=6488&lang={language}"
        assert page.locator("#quotes polyline").count() == 2
        page.locator("#screen summary").click()
        assert page.locator("#summary").get_attribute("href") == f"/decision?summary=1&lang={language}"
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        page.locator("#lang").click()
        expect(refresh).to_be_enabled()
        assert page.locator("html").get_attribute("lang") != language
        assert page.locator("#history").inner_text().endswith("--codes 6488")
        failures.append(True)
        refresh.click()
        expect(refresh).to_be_enabled()
        assert page.locator("#quotes .row").count() == 0 and page.locator("#intro").is_visible()
        assert not unexpected
    finally:
        page.close()


@pytest.mark.parametrize("query", ["2330%3Bpwd", "2330%0A", "2603.TWO", "00687C", "2330%2C0050"])
def test_remote_home_hides_loopback_and_never_copies_query_text(home, chromium_browser, query):
    from playwright.sync_api import expect

    page = chromium_browser.new_page(viewport={"width": 320, "height": 800})
    try:
        origin, unexpected, _ = setup(page, remote=True)
        page.add_init_script("Object.defineProperty(navigator, 'clipboard', {value: undefined})")
        page.goto(origin + "/?lang=en&symbol=" + query)
        expect(page.locator("#refresh")).to_be_enabled()
        assert page.locator("#try").is_hidden()
        assert page.locator("#try").get_attribute("href") is None
        assert "could not be verified" in page.locator("#notice").inner_text()
        assert page.locator("#history").inner_text() == "quantos sync --type history --codes 2330,0050"
        page.locator("#history + button").click()
        assert page.evaluate("window.getSelection().toString()") == page.locator("#history").inner_text()
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        assert not unexpected
    finally:
        page.close()
