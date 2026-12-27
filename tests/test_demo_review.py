"""The disposable archive is the only automatic input to /decision."""
import json

import pytest


@pytest.mark.parametrize("demo,source", [(False, None), (True, "[]"), (True, "{")])
def test_no_automatic_substitution_after_scan_or_outside_demo(monkeypatch, tmp_path, demo, source):
    import core.paths as paths
    from api.routers import views
    from core.card_publication import SOURCE

    monkeypatch.setattr(views, "reports_dir", tmp_path)
    monkeypatch.setattr(paths, "FROZEN_DEMO", demo)
    monkeypatch.setattr(views, "_demo_review", lambda day: pytest.fail("substituted an archive"))
    if source is not None:
        (tmp_path / SOURCE).write_text(source, encoding="utf-8")
    result = views.serve_decision_dashboard("en")
    assert result.headers["Cache-Control"] == "no-store"
    assert b'id="dataset"' not in result.body


def test_historical_review_refuses_unverified_workspace(tmp_path, monkeypatch):
    import core.paths as paths
    from tools import build_decision_dashboard as dashboard

    monkeypatch.setattr(paths, "FROZEN_DEMO", False)
    monkeypatch.setattr(dashboard, "RUNTIME_ROOT", tmp_path)
    with pytest.raises(ValueError, match="NOT_FROZEN_DEMO"):
        dashboard.historical_review("2026-12-21")
    monkeypatch.setattr(paths, "FROZEN_DEMO", True)
    (tmp_path / "data").mkdir()
    for marker in [None, [], {}, {"mode": "FROZEN_HISTORICAL_DEMO_SNAPSHOT", "bars_only": True}]:
        (tmp_path / "data/DEMO_SNAPSHOT.json").write_text(json.dumps(marker), encoding="utf-8")
        with pytest.raises(ValueError, match="INVALID_DEMO_MARKER"):
            dashboard.historical_review("2026-12-21")


@pytest.mark.parametrize("width", [320, 1440])
def test_demo_explains_matching_closes_and_hands_selected_stock_to_terminal(desk, width):
    from playwright.sync_api import expect

    desk.set_viewport_size({"width": width, "height": 850})
    account = "/api/terminal/account"
    before = desk.request.get(account).json()
    result = desk.goto("/decision?lang=en#2603", timeout=60_000)
    assert result.ok and result.headers["cache-control"] == "no-store"
    expect(desk.locator("#history")).to_have_text("Demo")
    expect(desk.locator("#ticker")).to_have_text("2603")
    expect(desk.locator("#statusCode")).to_have_text("ON HOLD")
    expect(desk.locator("#home")).to_have_attribute("href", "/?lang=en")
    rows = json.loads(desk.locator("#dataset").text_content())
    assert [r["code"] for r in rows] == ["2308", "2330", "2382", "2412", "2454", "2603", "2881"]
    for r in rows:
        assert r["demo"] and r["date"] == "2026-12-21"
        assert not r["plan"]["allowed"] and r["plan"]["allocation"] == 0
        assert r["risk"]["beta_raw"] is None
    if width > 790:
        expect(desk.locator('#tape [aria-current="true"]')).to_be_in_viewport(ratio=0.98)
    desk.goto("/decision?lang=en&symbol=9999")
    expect(desk.locator("#missing")).to_contain_text("Showing 2308")
    desk.locator("#picker").click()
    desk.locator("#searchBox").fill("2603")
    desk.locator("#searchBox").press("Enter")
    expect(desk.locator("#missing")).to_be_hidden()
    desk.locator("#lang").click()
    expect(desk.locator("#ticker")).to_have_text("2603")
    assert desk.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if width > 790:
        expect(desk.locator('#tape [aria-current="true"]')).to_be_in_viewport(ratio=0.98)
    desk.locator("#workspace").click()
    expect(desk.locator("#orderCode")).to_have_value("2603")
    assert "/terminal?symbol=2603&lang=zh-TW" in desk.url
    after = desk.request.get(account).json()
    for key in ("cash_balance_twd", "positions"):
        assert before[key] == after[key]
