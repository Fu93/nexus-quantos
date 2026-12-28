"""CLOSED_REPLAY follows one run from the terminal to both CSV exports."""
import csv
from decimal import Decimal
from urllib.parse import urlsplit

from playwright.sync_api import expect
import pytest

REPORT = "/api/terminal/portfolio_attribution"


def command(page, text):
    bar = page.locator("#cmdInput")
    bar.fill(text)
    bar.press("Enter")


def download(page, panel, path):
    with page.expect_download() as event:
        panel.get_by_role("button", name="CSV").click()
    event.value.save_as(path)
    with path.open(encoding="utf-8-sig", newline="") as src:
        return list(csv.DictReader(src))


@pytest.mark.parametrize("lang,width", [("zh-TW", 320), ("en", 1440)])
def test_partial_exits_daily_tail_and_command_shortcuts(desk, tmp_path, lang, width):
    reports = []
    desk.on("request", lambda r: reports.append(urlsplit(r.url).path)
            if urlsplit(r.url).path in (REPORT, "/api/terminal/risk_analytics") else None)
    desk.set_viewport_size({"width": width, "height": 920})
    desk.goto(f"/terminal?lang={lang}&symbol=2603")
    expect(desk.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    assert reports == []
    command(desk, "ATTR" if width == 320 else "BPORT")
    board = desk.locator("#attrBoard")
    expect(board).to_contain_text("+8,346.70", timeout=15_000)
    expect(board).to_contain_text("79.75%")
    expect(board).to_contain_text("-5,431.32")
    assert reports == [REPORT]
    assumptions = board.locator(".attr-assumptions")
    assumptions.locator("summary").click()
    for amount in ("+86,335.80", "14,020.90", "19,110.71", "11,990.61", "8,626.79", "24,240.09"):
        expect(assumptions).to_contain_text(amount)
    fits = "e => e.scrollWidth <= e.clientWidth"
    assert board.evaluate(fits)
    visible_tab = """el => {
        const b = el.getBoundingClientRect(), p = el.parentElement.getBoundingClientRect();
        return p.left <= b.left + 1 && b.right <= p.right + 1;
    }"""
    tab = desk.locator("#btnTabAttr")
    assert tab.evaluate(visible_tab)
    if width == 1440:
        # A late optimizer response must never squeeze another tab out of view.
        desk.locator("#portSolverBadge").evaluate("el => el.textContent = 'MAX_SHARPE · scipy_slsqp'")
        for size in (1032, 1100, 1280, width):
            desk.set_viewport_size({"width": size, "height": 920})
            desk.wait_for_function("() => (" + visible_tab + ")(document.getElementById('btnTabAttr'))")
            assert tab.evaluate(visible_tab)
    board.locator('[data-symbol="0050"]').click()
    symbols = board.locator("select").first
    expect(symbols).to_have_value("0050")
    expect(board.locator("details")).to_have_count(10)
    first = board.locator("details").first
    first.locator("summary").click()
    expect(first.locator(".attr-fill")).to_have_count(2)
    expect(first).to_contain_text("+3,320.42")
    assert board.evaluate(fits)
    symbols.select_option("2603")
    filtered = download(desk, board, tmp_path / "2603.csv")
    assert len(filtered) == 7 and {row["symbol"] for row in filtered} == {"2603"}
    assert sum(Decimal(row["net_twd"]) for row in filtered) == Decimal("-6977.94")
    symbols.select_option("")
    fills = download(desk, board, tmp_path / "all.csv")
    assert len(fills) == len({x["id"] for x in fills}) == 131
    assert len({(x["symbol"], x["signal_date"]) for x in fills}) == 79
    assert sum(Decimal(x["costs_twd"]) for x in fills) == Decimal("32866.88")
    assert sum(Decimal(x["net_twd"]) for x in fills) == Decimal("8346.70")
    for x in fills:
        gross = Decimal(x["reference_gross_twd"]) - sum(
            Decimal(x[k]) for k in ("foregone_gap_twd", "entry_drag_twd", "exit_drag_twd")
        )
        assert gross == Decimal(x["gross_twd"])
        assert gross - Decimal(x["entry_costs_twd"]) - Decimal(x["exit_costs_twd"]) == Decimal(x["net_twd"])
        assert Decimal(x["entry_low"]) <= Decimal(x["entry_reference"]) <= Decimal(x["entry_high"])
        assert Decimal(x["exit_low"]) <= Decimal(x["comparison_exit"]) <= Decimal(x["exit_high"])
        assert x["entry_fill"] == x["entry_reference"] and x["exit_fill"] == x["comparison_exit"]
        assert Decimal(x["reference_gross_twd"]) - sum(Decimal(x[k]) for k in (
            "foregone_gap_twd", "fixed_slippage_twd", "impact_ticks_twd", "commission_twd", "tax_twd",
        )) == Decimal(x["net_twd"])
    assert sum(x["exit_outside"] == "true" for x in fills) == 22
    assert len({(x["symbol"], x["entry_date"]) for x in fills if x["entry_outside"] == "true"}) == 15
    assert reports == [REPORT]

    command(desk, "RISK")
    board.locator('[data-date="2026-08-21"]').click()
    expect(board.locator("output")).to_contain_text("-8.12%")
    expect(board.locator("output")).to_contain_text("996,888.97")
    assert board.evaluate(fits)
    board.locator("input[type=range]").press("ArrowRight")
    expect(board.locator("output")).to_contain_text("2026-08-24")
    days = download(desk, board, tmp_path / "days.csv")
    assert len(days) == 219 and days[0]["return_pct"] == ""
    assert Decimal(days[-1]["equity_twd"]) == Decimal("1008346.70")
    for day in days:
        assert sum(Decimal(day[k]) for k in ("cash_twd", "market_value_twd", "locked_margin_twd",
                                             "short_proceeds_twd")) == Decimal(day["equity_twd"])
    assert {x["run_id"] for x in days + fills} == {fills[0]["run_id"]}
    assert reports == [REPORT, REPORT]


def test_inconsistent_or_missing_report_removes_numbers_and_downloads(desk):
    desk.goto("/terminal?lang=en")
    expect(desk.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    command(desk, "RISK")
    panel = desk.locator("#attrBoard")
    expect(panel).to_contain_text("-8.12%", timeout=15_000)
    report = desk.request.get(REPORT).json()
    for change in ("wrong run", "wrong cents", "wrong gap", "wrong bar", "wrong cash", "missing"):
        broken = desk.request.get(REPORT).json()
        if change == "wrong run":
            broken["risk"]["run_id"] += "-other"
        elif change == "wrong cents":
            broken["trades"][0]["fills"][0]["net_twd"] += .01
        elif change == "wrong gap":
            broken["execution"]["foregone_gap_twd"] -= .01
        elif change == "wrong bar":
            broken["trades"][0]["fills"][0]["exit_high"] = 0
        elif change == "wrong cash":
            broken["risk"]["timeline"][4]["cash_twd"] += .01
            broken["risk"]["timeline"][4]["market_value_twd"] -= .01
        else:
            broken = {"status": "DATA_UNAVAILABLE", "reason": "NO_SETTLED_TW_FORECASTS"}
        desk.route("**" + REPORT, lambda route: route.fulfill(json=broken))
        command(desk, "ATTR")
        expected = broken.get("reason", "INCONSISTENT_REPORT")
        expect(panel).to_contain_text(expected)
        expect(panel.locator("button,svg,output,details")).to_have_count(0)
        expect(panel).not_to_contain_text("-8.12%")
        desk.unroute("**" + REPORT)
        if change != "missing":
            command(desk, "RISK")
            expect(panel).to_contain_text("-8.12%")
    assert report["status"] == "success"


def test_forecasts_have_no_portfolio_curve_or_zero_risk(desk):
    data = {
        "status": "success", "basis": "TW_FORECASTS", "total_settled_trades": 1, "avg_return_pct": -1.25,
        "as_of": "2026-12-18", "win_rate_pct": 0, "pending_count": 2, "excluded_count": 3,
        "not_touched_count": 4, "matched_count": 0, "avg_alpha_pct": None,
        "symbol_breakdown": [{"symbol": "2603", "observations": 1, "mean_net_pct": -1.25}],
        "risk": {"basis": "FORECAST_DISTRIBUTION", "horizon": "FILL_TO_T_PLUS_FIVE", "observations": 1,
                 "status": "success", "as_of": "2026-12-18", "tail_count": 0},
    }
    desk.route("**" + REPORT, lambda route: route.fulfill(json=data))
    desk.goto("/terminal?lang=en")
    expect(desk.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    command(desk, "RISK")
    panel = desk.locator("#attrBoard")
    expect(panel).to_contain_text("Forecasts can overlap")
    expect(panel).to_contain_text("At least 20 observations")
    expect(panel).to_contain_text("-1.25%")
    expect(panel.locator("button,svg,output")).to_have_count(0)
    expect(panel).not_to_contain_text("VaR")


def test_early_attribution_command_is_not_replayed_by_symbol_resolution(desk):
    held = []
    requests = []
    desk.route("**/securities/search?q=2603&*", lambda route: held.append(route))
    desk.on("request", lambda req: requests.append(req.url) if REPORT in req.url else None)
    desk.goto("/terminal?lang=en&symbol=2603", wait_until="domcontentloaded")
    expect(desk.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    expect(desk.locator("body")).to_have_attribute("data-checking-symbol", "")
    with desk.expect_response(lambda r: REPORT in r.url):
        command(desk, "BPORT")
    assert held and len(requests) == 1
    for route in held:
        route.continue_()
    expect(desk.locator("#chartQuotePrice")).to_have_text("262.00")
    board = desk.locator("#attrBoard")
    expect(board).to_contain_text("+8,346.70")
    command(desk, "2330 GP")
    expect(desk.locator("#chartSymbolBadge")).to_have_text("2330.TW")
    expect(desk.locator("#chartQuotePrice")).to_have_text("2195.00")
    assert len(requests) == 1


@pytest.mark.parametrize("lang,width", [("zh-TW", 320), ("en", 1440)])
def test_demo_coverage_links_to_terminal_and_chart(desk, lang, width):
    desk.set_viewport_size({"width": width, "height": 920})
    desk.goto(f"/market?lang={lang}#data")
    rows = desk.locator("#overview .sample-list > div")
    expect(rows).to_have_count(12)
    expect(desk.locator("#jobs")).to_be_hidden()
    expect(desk.locator("#centerFeedTitle")).to_be_hidden()
    first = rows.first
    expect(first).to_contain_text("93.15")
    expect(first.locator("a").first).to_have_attribute("href", f"/terminal?symbol=0050&lang={lang}")
    expect(first.locator("a").last).to_have_attribute("href", f"/charts?symbol=0050&lang={lang}")
    assert desk.locator("#center").evaluate("el => el.scrollWidth <= el.clientWidth")
