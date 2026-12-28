"""Verify the historic portfolio, the market sample and the two export formats in Chromium."""
import csv
import json
import math
import re
from statistics import stdev
from urllib.parse import urlsplit

from playwright.sync_api import expect
import pytest

REPORT = "/api/terminal/risk/barra_decomposition"
CHECK = "/api/terminal/factors/orthogonalization"


def open_desk(page, width=1366, language="en"):
    page.set_viewport_size({"width": width, "height": 944})
    page.goto(f"/terminal?lang={language}&symbol=2603")
    expect(page.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    bar = page.locator("#cmdInput")
    bar.fill("BARRA")
    bar.press("Enter")
    board = page.locator("#riskBoard")
    expect(board).to_be_visible()
    expect(board).to_contain_text("42.87%", timeout=12000)
    return board


def export(page, board, kind, path):
    with page.expect_download() as event:
        board.get_by_role("button", name=re.compile(kind)).click()
    assert event.value.suggested_filename.startswith("quantos-")
    event.value.save_as(path)


@pytest.mark.parametrize("width,language", [(320, "en"), (1350, "zh-TW")])
def test_dual_models_and_daily_exports_reconcile(desk, tmp_path, width, language):
    requests = []
    desk.on("request", lambda req: requests.append(urlsplit(req.url).path))
    board = open_desk(desk, width, language)
    assert requests.count(REPORT) == 1 and CHECK not in requests
    expect(board).to_contain_text("R² 91.11%")
    expect(board).to_contain_text("2026-09-21 → 2026-12-21")
    board.locator("select").nth(1).select_option("spreads")
    expect(board).to_contain_text("R² 91.13%")
    expect(board).to_contain_text("0.02")
    board.locator(".rk-keys button").click()
    expect(board.locator("output")).to_contain_text("2026-11-25")
    board.get_by_role("slider").press("Home")
    expect(board.locator("output")).to_contain_text("2026-09-22")
    assert board.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    if language == "en":
        assert not re.search(r"[\u3400-\u9fff]", board.inner_text())
    export(desk, board, "CSV", tmp_path / "daily.csv")
    export(desk, board, "JSON", tmp_path / "all.json")
    report = json.loads((tmp_path / "all.json").read_text(encoding="utf-8"))
    with (tmp_path / "daily.csv").open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == report["sessions"] == 60
    actual = []
    for rec, obs in zip(rows, report["observations"], strict=True):
        assert rec["end"] == obs["end"] and rec["start"] == obs["start"]
        ret = math.fsum(float(rec[code + "_pct"]) * float(rec[code + "_weight"]) for code in report["symbols"])
        fit = float(rec["daily_intercept_pct"]) + math.fsum(
            float(rec[f["name"] + "_pct"]) * float(rec[f["name"] + "_beta"]) for f in report["factors"]
        )
        assert fit == pytest.approx(float(rec["fitted_pct"]))
        assert ret == pytest.approx(fit + float(rec["residual_pct"]))
        actual.append(ret)
    assert stdev(actual) * math.sqrt(252) == pytest.approx(report["risk_decomposition"]["total_volatility_pct"])
    field = board.locator("#barraSymbolsInput")
    field.fill("2330:30%,2603:10%")
    expect(board.locator(".rk-output :is(table,button,svg)")).to_have_count(0)
    field.press("Enter")
    expect(board).to_contain_text("60.00%")
    field.fill("2330,2330")
    field.press("Enter")
    expect(board.locator(".rk-issue")).to_be_visible()
    expect(board.locator(".rk-output :is(table,button,svg)")).to_have_count(0)
    assert CHECK not in requests
    board.locator(".rk-nav button").last.click()
    expect(board).to_contain_text("220.00")
    expect(board).to_contain_text("38.85")
    assert requests.count(CHECK) == 1
    assert board.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    if language == "en":
        assert not re.search(r"[\u3400-\u9fff]", board.inner_text())
    board.locator(".rk-section select").select_option("lowdin_scores")
    export(desk, board, "JSON", tmp_path / "sample.json")
    sample = json.loads((tmp_path / "sample.json").read_text(encoding="utf-8"))
    assert sample["requested_size"] == 20 and sample["universe_size"] == 9
    assert sample["start"] == "2026-11-23" and len(sample["dates"]) == 21
    key = sample["tickers"][0]
    row = board.locator(".rk-values tbody tr").first
    expect(row).to_contain_text(key)
    expect(row).to_contain_text(f"{sample['lowdin_scores'][key]['RETURN_5D_PCT']:.2f}")
    board.locator(".rk-nav button").first.click()
    expect(board.locator(".rk-issue")).to_be_visible()
    expect(field).to_have_value("2330,2330")


def test_changing_the_form_discards_old_inflight_results(desk):
    board = open_desk(desk)
    field = board.locator("#barraSymbolsInput")
    # Intercept only this page's next read and resolve it after an edit.
    desk.evaluate("""url => {
        const base = window.fetch;
        window.fetch = async (...args) => {
          const res = await base(...args);
          if (String(args[0]).includes(url)) {
            await new Promise(resolve => {
              window.restoreRisk = resolve;
              document.documentElement.dataset.riskTest = "held";
            });
            window.fetch = base;
            document.documentElement.dataset.riskTest = "released";
          }
          return res;
        };
    }""", REPORT)
    board.locator("select").first.select_option("20")
    expect(desk.locator("html")).to_have_attribute("data-risk-test", "held")
    field.fill("2603")
    desk.evaluate("window.restoreRisk()")
    expect(desk.locator("html")).to_have_attribute("data-risk-test", "released")
    expect(board.locator(".rk-output :is(button,table,svg)")).to_have_count(0)
    expect(board).to_contain_text("Basket changed")
    field.press("Enter")
    expect(board).to_contain_text("20 returns")
    expect(board.locator(".rk-output")).not_to_contain_text("2317")
    board.locator("select").first.select_option("120")
    expect(board).to_contain_text("120 returns")


def test_a_mismatched_or_missing_statement_is_never_downloadable(desk):
    board = open_desk(desk)
    url = "**" + REPORT + "*"
    for failed in ("wrong model", "old summary", "missing"):
        report = desk.request.get(REPORT).json()
        if failed == "wrong model":
            report["model"] = "spreads"
        elif failed == "old summary":
            report["risk_decomposition"]["total_volatility_pct"] += 10
            report["holdings"][0]["risk_contribution_pp"] += 10
        else:
            report = {"status": "DATA_UNAVAILABLE", "reason": "MISSING_PRICE_HISTORY", "symbols": ["2330"]}
        desk.route(url, lambda route: route.fulfill(json=report))
        board.locator(".rk-primary:visible").click()
        expect(board.locator(".rk-issue")).to_be_visible()
        expect(board.locator(".rk-output :is(button,table,svg)")).to_have_count(0)
        expect(board).not_to_contain_text("42.87%")
        if failed == "missing":
            expect(board).to_contain_text("quantos sync --type history --codes 2330 --months 5")
        desk.unroute(url)


def test_absent_module_is_explained_without_submitting_a_request(desk):
    seen = []
    desk.on("request", lambda req: seen.append(urlsplit(req.url).path))
    desk.route("**/static/terminal_risk.js", lambda r: r.fulfill(body="", content_type="application/javascript"))
    desk.goto("/terminal?lang=en&symbol=2603")
    field = desk.locator("#cmdInput")
    field.fill("BARRA")
    field.press("Enter")
    expect(desk.locator("#riskBoard")).to_have_text("Risk module unavailable.")
    assert REPORT not in seen and CHECK not in seen
    field.fill("ATTR")
    field.press("Enter")
    expect(desk.locator("#attrBoard")).to_contain_text("+1,999.63", timeout=15000)
