"""Offline access to portfolio evidence from a single standalone document."""
import csv
import json
from pathlib import Path
import re
from types import SimpleNamespace

from playwright.sync_api import expect
import pytest

from core.portfolio_review import review
from tools.build_portfolio_report import MARKER, export, generate

PUBLISHED = Path(__file__).resolve().parents[1] / "docs" / "site" / "portfolio.html"


def scenario():
    return review("2330:0.3,2603:0.3", source="demo")


def payload(html):
    return json.loads(re.search('<script type="application/json" id="review-data">(.*?)</script>', html)[1])


def test_portfolio_page_is_a_real_export_with_the_reviewed_inputs():
    html = PUBLISHED.read_text(encoding="utf-8")
    data = payload(html)
    assert generate(data) == html
    # Some libm, statistics and BLAS implementations differ in their final bits.
    def normalized(obj):
        if isinstance(obj, float):
            return round(obj, 8)
        if isinstance(obj, dict):
            return {k: normalized(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return list(map(normalized, obj))
        return obj

    assert normalized(data) == normalized(scenario())


def test_export_is_self_contained_and_protects_existing_documents(tmp_path):
    data = scenario()
    data["holdings"][0]["sector"] = "</script><i>&'\u2028@@css@@\u2029"
    destination = tmp_path / "reports" / "risk.html"
    export(data, destination)
    assert destination.read_bytes().startswith(MARKER)
    page = destination.read_text(encoding="utf-8")
    assert "</script><i>" not in page and "default-src 'none'" in page
    assert payload(page) == data
    export(scenario(), destination)
    assert destination.read_text(encoding="utf-8") == generate(scenario())
    original = destination.read_bytes()
    with pytest.raises(ValueError, match="INCOMPLETE"):
        export(dict(data, series=data["series"][1:]), destination)
    with pytest.raises(ValueError):
        export(dict(data, capital_twd=float("nan")), destination)
    assert destination.read_bytes() == original
    with pytest.raises(ValueError, match="INVALID_REPORT_PATH"):
        export(data, tmp_path / "config.py")
    elsewhere = tmp_path / "landing.html"
    elsewhere.write_text("user file", encoding="utf-8")
    with pytest.raises(ValueError, match="REFUSING"):
        export(data, elsewhere)
    assert elsewhere.read_text(encoding="utf-8") == "user file"


def test_cli_reports_an_export_error_and_leaves_symlink_untouched(tmp_path, capsys):
    from main import cmd_risk

    path = tmp_path / "local.html"
    args = SimpleNamespace(portfolio="2603", source="demo", json=True, html=str(path))
    cmd_risk(args)
    assert payload(path.read_text(encoding="utf-8")) == json.loads(capsys.readouterr().out)
    alias = tmp_path / "other.html"
    alias.symlink_to(path)
    args.html = str(alias)
    with pytest.raises(SystemExit) as err:
        cmd_risk(args)
    assert err.value.code == 1
    assert json.loads(capsys.readouterr().out) == {"status": "EXPORT_FAILED", "error": "INVALID_REPORT_PATH"}
    assert alias.is_symlink()


@pytest.mark.parametrize("width", [1280, 375, 320])
def test_read_portfolio_without_network_and_export_each_day(chromium_browser, width):
    page = chromium_browser.new_page(viewport={"width": width, "height": 824}, accept_downloads=True)
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.on("request", lambda req: errors.append(req.url))
    page.route("**/*", lambda route: route.abort())
    try:
        data = scenario()
        page.set_content(generate(data))
        expect(page.locator("#plot svg path")).to_have_count(3)
        expect(page.locator("#point-date")).to_have_text(data["end"])
        expect(page.locator("#holdings tbody tr")).to_have_count(2)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("#trough").click()
        plot = page.locator("#plot")
        expect(plot).to_be_focused()
        expect(page.locator("#drawdown")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#point-date")).to_have_text(data["metrics"]["trough_date"])
        expect(page.locator("#pv")).to_have_text(f'{data["metrics"]["drawdown_pct"]:.2f}%')
        plot.press("Home")
        expect(page.locator("#point-date")).to_have_text(data["start"])
        plot.press("ArrowRight")
        expect(page.locator("#point-date")).to_have_text(data["series"][1]["date"])
        plot.press("End")
        expect(page.locator("#point-date")).to_have_text(data["end"])
        page.locator("#growth").click()
        plot.click(position={"x": 43, "y": 50})
        expect(page.locator("#point-date")).not_to_have_text(data["end"])
        page.locator("#shock").press("End")
        expect(page.locator("#move")).to_have_text("+10.0%")
        expect(page.locator("#delta")).to_have_text(f'NT${data["metrics"]["beta"] * 100000:,.0f}')
        page.locator("#locale").click()
        expect(page.locator("html")).to_have_attribute("lang", "en")
        expect(page.locator("h1")).to_have_text("Portfolio risk")
        page.locator("summary").nth(1).click()
        expect(page.locator("#ledger tbody tr")).to_have_count(data["sessions"] + 1)
        page.locator("summary").first.click()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        with page.expect_download() as full:
            page.locator("#json").click()
        assert json.loads(full.value.path().read_text(encoding="utf-8")) == data
        with page.expect_download() as daily:
            page.locator("#csv").click()
        assert daily.value.suggested_filename == f'QuantOS-risk-{data["end"]}.csv'
        with daily.value.path().open(encoding="utf-8-sig") as stream:
            rows = list(csv.DictReader(stream))
        assert rows[0]["portfolio_return_pct"] == rows[0]["return_2603_pct"] == ""
        for expected, actual in zip(data["series"], rows, strict=True):
            assert actual["date"] == expected["date"]
            assert float(actual["portfolio_base_100"]) == expected["portfolio"]
            assert float(actual["taiex_base_100"]) == expected["taiex"]
            for symbol, value in expected["returns_pct"].items():
                assert float(actual[f"return_{symbol}_pct"]) == value
        assert not errors
    finally:
        page.context.close()
