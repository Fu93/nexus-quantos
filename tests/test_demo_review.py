"""The disposable archive is the only automatic input to /decision."""
import json
from statistics import linear_regression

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
    assert [r["code"] for r in rows] == ["1104", "2308", "2317", "2330", "2382", "2412", "2454", "2603", "2881"]
    if width > 790:
        expect(desk.locator('#tape [aria-current="true"]')).to_be_in_viewport(ratio=0.98)
    for r in rows:
        assert r["demo"] and r["date"] == "2026-12-21"
        assert not r["plan"]["allowed"] and r["plan"]["allocation"] == 0
        bars = r["chart"]["candlesticks"]
        assert bars[-1]["taiex"] == 39520.69 and bars[-2]["taiex"] == 38437.38
        assert r["risk"]["observations"] == 60

        def returns(key):
            return [b[key] / a[key] - 1 for a, b in zip(bars[-60:-1], bars[-59:], strict=True)]

        assert r["risk"]["beta_raw"] == pytest.approx(linear_regression(returns("taiex"), returns("close")).slope)
        assert r["research"]["market"]["total_advance"] == 1459
        assert r["research"]["market"]["total_decline"] == 380
        assert r["research"]["closing_multiples"]["pe"] > 0
    insurance = next(r["research"] for r in rows if r["code"] == "2881")
    assert insurance["fscore"] is None and insurance["quarter"]["components"]["weights"]["fscore"] == 0
    assert insurance["filing"]["eps_quarter"] == 2.13
    assert insurance["filing"]["eps_ytd"] == 8.8
    assert insurance["filing"]["equity_assets_pct"] == pytest.approx(1357922307 / 14006133971 * 100)
    assert insurance["valuation"]["annualized_eps"] == 11.73
    assert insurance["valuation"]["revenue_month"] == "2026-11"
    assert insurance["valuation"]["revenue_yoy_pct"] == pytest.approx((14701265 / 50790758 - 1) * 100)
    for r in rows[:-1]:
        checks = r["research"]["quarter"]["details"]["checks"]
        assert len(checks) == 9 and sum(v[2] for v in checks.values()) == r["research"]["fscore"]
    desk.locator("#market").click()
    expect(desk.locator("#marketPanel")).to_contain_text("39,520.69")
    expect(desk.locator("#marketPanel")).to_contain_text("1,459 / 380")
    expect(desk.locator("#marketPanel")).to_contain_text("TWSE closing multiples")
    expect(desk.locator("#marketPanel")).to_contain_text("6.11%")
    expect(desk.locator("#marketPanel")).to_contain_text("Foreign net TX trading volume")
    assert desk.evaluate("document.documentElement.scrollWidth <= innerWidth")
    desk.goto("/decision?lang=en&symbol=9999")
    expect(desk.locator("#missing")).to_contain_text("Showing 1104")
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


@pytest.mark.parametrize("frozen", [True, False])
@pytest.mark.parametrize("built", [True, False])
def test_only_a_demo_without_a_build_opens_the_closing_report(tmp_path, monkeypatch, frozen, built):
    import core.paths as paths
    from api.routers import views

    monkeypatch.setattr(paths, "FROZEN_DEMO", frozen)
    monkeypatch.setattr(views, "frontend_dir", tmp_path)
    monkeypatch.setattr(views, "dist_dir", tmp_path / "dist")
    (tmp_path / "index.html").write_text("local setup")
    if built:
        (tmp_path / "dist").mkdir()
        (tmp_path / "dist/index.html").write_text("command center")
    result = views.serve_index("en", "2603")
    if frozen and not built:
        assert views.serve_index().headers["location"] == "/decision?lang=zh-TW"
        assert result.status_code == 307
        assert result.headers["location"] == "/decision?lang=en&symbol=2603"
        assert result.headers["cache-control"] == "no-store"
        bad = views.serve_index("https://external.invalid", "2330&extra=1")
        assert bad.headers["location"] == "/decision?lang=zh-TW&symbol=2330%26extra%3D1"
    else:
        assert result.status_code == 200
        assert result.body == (b"command center" if built else b"local setup")


def test_review_to_paper_and_back_keeps_symbol_and_changes_no_balance(desk):
    from playwright.sync_api import expect

    desk.set_viewport_size({"width": 375, "height": 844})
    account = "/api/terminal/account"
    initial = desk.request.get(account).json()
    desk.goto("/decision?lang=en&symbol=9999")
    expect(desk.locator("#practice")).to_be_hidden()
    assert not desk.locator("#ticket").get_attribute("href")
    desk.locator("#picker").click()
    desk.locator("#searchBox").fill("2603")
    desk.locator("#searchBox").press("Enter")
    expect(desk.locator("#practice")).to_be_visible()
    desk.locator("#ticket").click()
    expect(desk.locator("#orderCode")).to_have_value("2603")
    expect(desk.locator("#orderBand")).to_contain_text("276.50")
    expect(desk.locator("#paperOverview")).to_have_attribute("href", "/decision?lang=en&symbol=2603")
    desk.locator("#paperLanguage").click()
    expect(desk.locator("#paperOverview")).to_have_text("← 收盤研究")
    desk.locator("#paperOverview").click()
    expect(desk.locator("#ticker")).to_have_text("2603")
    expect(desk.locator("#history")).to_have_text("歷史示範")
    final = desk.request.get(account).json()
    assert initial["cash_balance_twd"] == final["cash_balance_twd"] and initial["positions"] == final["positions"]
