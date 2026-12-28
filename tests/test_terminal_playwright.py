"""Keyboard, multilingual layout and paper-account behavior on the shipped snapshot."""
import re

from playwright.sync_api import expect
import pytest


def test_commands_hotkeys_history_and_modals(desk):
    response = desk.goto("/terminal?lang=en&symbol=2330")
    assert response.ok
    expect(desk.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    expect(desk.locator(".brand-title")).to_contain_text("NEXUS QUANTOS")
    assert desk.locator("header.terminal-header").bounding_box()["height"] <= 120
    for tile in range(1, 5):
        expect(desk.locator(f"#tile{tile}")).to_be_visible()
    ribbon = desk.locator(".bloomberg-yellow-keys")
    for key in ("<GP>", "<2K>", "<WHALES>", "<REV>", "<DERIV>", "<PORT>", "<EMS>", "<STATARB>",
                "<ETFARB>", "<BARRA>", "<DSR>", "<SCREEN>", "<CANCEL>", "<HELP>", "<GO>"):
        expect(ribbon.get_by_text(key, exact=True)).to_be_visible()
    ribbon.get_by_text("<DERIV>", exact=True).click()
    expect(desk.locator("#panelDerivView")).to_be_visible()
    cmd = desk.locator("#cmdInput")
    cmd.fill("random")
    ribbon.get_by_text("<CANCEL>", exact=True).click()
    expect(cmd).to_have_value("")
    for query in ("2330 GP", "2454 CHIP"):
        cmd.fill(query)
        cmd.press("Enter")
    expect(desk.locator("#chipSymbolBadge")).to_have_text("2454.TW")
    expect(desk.locator("#panelChipView")).to_be_visible()
    for key, expected in (("ArrowUp", "2454 CHIP"), ("ArrowUp", "2330 GP"), ("ArrowDown", "2454 CHIP"), ("Escape", "")):
        cmd.press(key)
        expect(cmd).to_have_value(expected)
    cmd.fill("2330 MOPS")
    cmd.press("Enter")
    expect(desk.locator("#panelMopsView")).to_be_visible()
    expect(desk.locator("#mopsTableBody")).to_contain_text("not included in this snapshot")
    cmd.fill("2330 EMS")
    cmd.press("Enter")
    expect(desk.locator("#panelEmsView")).to_be_visible()
    expect(desk.locator("#orderCode")).to_have_value("2330")
    cmd.fill("HELP")
    cmd.press("Enter")
    expect(desk.locator("#helpModal")).to_be_visible()
    desk.locator("#helpModal .close-modal").click()
    desk.locator(".brand-title").click()
    for n in range(1, 5):
        desk.keyboard.press(f"Control+{n}")
        expect(desk.locator(f"#tile{n}")).to_have_class(re.compile("maximized"))
        desk.keyboard.press("Escape")
        expect(desk.locator(f"#tile{n}")).not_to_have_class(re.compile("maximized"))
    for method, modal in (("openSystemDiagnosticsModal", "#sysDiagModal"), ("openWhalesScreenerModal", "#whalesScreenerModal")):
        desk.locator(f"header button[onclick^='{method}']:visible").click()
        expect(desk.locator(modal)).to_be_visible()
        if modal == "#sysDiagModal":
            diagnostics = desk.locator("#sysDiagContent")
            expect(diagnostics).to_contain_text("DEMO · PAPER")
            expect(diagnostics).to_contain_text("Demo equities")
            expect(diagnostics).to_contain_text("8/9 (88.89%)")
            expect(desk.locator("#diagFilingCoverage")).to_contain_text("ROE 9/9")
            expect(desk.locator("#diagFilingCoverage")).to_contain_text("Quarterly score 8/8 · 2881")
            expect(diagnostics).not_to_contain_text(re.compile("ARMED & SAFE|32,768 slots|SHIOAJI"))
        desk.locator(modal + " .close-modal").click()
        expect(desk.locator(modal)).to_be_hidden()


@pytest.mark.parametrize("width", [320, 390, 1440])
def test_language_switch_restores_active_symbol_and_panels(desk, width):
    desk.set_viewport_size({"width": width, "height": 850})
    desk.goto("/terminal?lang=en&symbol=2454")
    expect(desk.locator("html")).to_have_attribute("lang", "en")
    expect(desk).to_have_title("Nexus Trading Terminal | Taiwan equities and paper trading")
    expect(desk.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    expect(desk.locator("#deskHome")).to_have_text("Control center")
    expect(desk.locator("#deskHome")).to_have_attribute("href", "/?lang=en")
    assert desk.locator(".header-top").evaluate("el => el.scrollWidth <= el.clientWidth")
    if width < 1000:
        desk.locator('.desk-nav [data-tile="tile3"]').click()
    desk.locator("#btnTabMops").click()
    expect(desk.locator("#panelMopsView")).to_be_visible()
    assert desk.locator("#deskLanguage").bounding_box()["x"] < width - 25
    desk.locator("#deskLanguage").click()
    expect(desk.locator("html")).to_have_attribute("lang", "zh-TW")
    expect(desk).to_have_title("Nexus Trading Terminal | 台股研究與模擬交易")
    expect(desk.locator("#pitSymbolBadge")).to_have_text("2454.TW")
    expect(desk.locator("#panelMopsView")).to_be_visible()
    expect(desk.locator("#btnTabMops")).to_contain_text("重大訊息")
    expect(desk.locator("#btnTabMops")).to_have_attribute("aria-pressed", "true")
    expect(desk.locator("#deskHome")).to_have_text("控制中心")
    assert desk.evaluate("document.documentElement.scrollWidth <= innerWidth")
    desk.goto("/terminal?lang=en&view=ems&symbol=2603")
    expect(desk.locator("#orderBand")).to_contain_text("276.50")
    expect(desk.locator("#fullDesk")).to_have_attribute("href", "/terminal?symbol=2603&lang=en")
    expect(desk.locator("#paperOverview")).to_have_attribute("href", "/?lang=en")
    assert desk.locator("#tile4 .tile-content").evaluate("el => el.scrollWidth <= el.clientWidth")
    desk.locator("#paperLanguage").click()
    expect(desk.locator("#paperOverview")).to_contain_text("返回")
    expect(desk.locator("#orderCode")).to_have_value("2603")
    expect(desk.locator("#orderBand")).to_contain_text("276.50")


@pytest.mark.parametrize("width,lang", [(320, "en"), (390, "zh-TW"), (1024, "en"), (1440, "zh-TW")])
def test_terminal_command_keys_share_the_financials_route(desk, width, lang):
    desk.set_viewport_size({"width": width, "height": 900})
    desk.goto(f"/terminal?symbol=2330&lang={lang}")
    expect(desk.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    compact = width < 1024
    key = desk.locator("#compactGo" if compact else "#btnBbgGo")
    expect(desk.locator("#btnBbgGo" if compact else "#compactGo")).to_be_hidden()
    assert desk.locator(".cmd-bar-wrapper").evaluate("el => el.scrollWidth <= el.clientWidth")
    assert desk.locator(".header-top").evaluate("el => el.scrollWidth <= el.clientWidth")
    if not compact:
        assert desk.locator(".bloomberg-yellow-keys").evaluate("el => el.scrollWidth <= el.clientWidth")
    desk.locator("#cmdInput").fill("2330 FA")
    key.click()
    expect(desk.locator("#panelFaView")).to_be_visible()
    expect(desk.locator("#btnTabFa")).to_have_attribute("aria-pressed", "true")
    expect(desk.locator("#faQuarterBadge")).to_contain_text("2026Q3")
    expect(desk.locator("#pitSymbolBadge")).to_have_text("2330.TW")
    assert desk.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_ticket_respects_price_band_capacity_and_missing_quote(desk, expected_http_errors):
    desk.goto("/terminal?lang=en&view=ems&symbol=2603")
    expect(desk.locator("#orderBand")).to_contain_text("276.50")
    expect(desk.locator("#orderTypeSelect option[value='TWAP']")).to_be_disabled()
    desk.locator("#orderMax").click()
    expect(desk.locator("#orderLots")).to_have_value("7")
    expect(desk.locator("#orderEstFee")).to_have_text("NT$ 1,568.07")
    price = desk.locator("#orderPrice")
    price.fill("260")
    expect(desk.locator("#orderCapitalCheckTag")).to_have_text("Below the close")
    desk.locator("#orderTypeSelect").select_option("MKT")
    expect(price).to_have_value("262")
    assert price.evaluate("el => el.readOnly")
    desk.locator("#orderTypeSelect").select_option("LMT")
    expect(price).to_have_value("260")
    code = desk.locator("#orderCode")
    missing = "/api/terminal/paper-quote/2882"
    expected_http_errors.add((409, missing))
    with desk.expect_response("**" + missing) as quote:
        code.fill("2882")
        code.press("Tab")
    assert quote.value.status == 409 and "DATA_UNAVAILABLE" in quote.value.json()["detail"]
    expect(desk.locator("#orderSource")).to_contain_text("Snapshot unavailable")
    expect(price).to_have_value("")
    expect(desk.locator("#orderMax")).to_be_disabled()
    expect(desk.locator(".btn-buy")).to_be_disabled()
    code.fill("2330")
    code.press("Tab")
    expect(price).to_have_value("2195")
    expect(desk.locator("#orderSource")).to_contain_text("2330")


def test_paper_round_trip_rejection_and_reload_reconcile_to_cash(desk):
    desk.goto("/terminal?view=ems&symbol=2603&lang=en")
    expect(desk.locator("#orderPrice")).to_have_value("262")
    desk.locator("#orderLots").fill("1")
    receipts = []
    for side, status in (("sell", "REJECTED"), ("buy", "FILLED"), ("sell", "FILLED")):
        with desk.expect_response("**/api/terminal/order") as submitted:
            desk.locator(f"#panelEmsView .btn-{side}").click()
        body = submitted.value.json()
        payload = submitted.value.request.post_data_json
        assert payload["quote_date"] == "2026-12-21" and payload["observed_close"] == 262
        assert body["execution_basis"] == "settled_close"
        assert body["status"] == status
        receipts.insert(0, body["order_id"])
        expect(desk.locator("#emsBlotterTableBody tr[data-order-id]")).to_have_count(len(receipts))
        message = desk.locator("#orderStatusBox")
        if status == "REJECTED":
            expect(message).to_contain_text("NAKED_SHORT")
        else:
            expect(message).to_contain_text("Paper fill")
            expect(desk.locator("#accShares")).to_contain_text("1,000" if side == "buy" else "0 shares")
    desk.reload()
    expect(desk.locator("#emsBlotterCount")).to_contain_text("3")
    expect(desk.locator("#emsBlotterTableBody tr")).to_contain_text(["FILLED", "FILLED", "REJECTED"])
    expect(desk.locator("#emsBlotterTableBody tr td:nth-child(2)")).to_have_text(receipts)
    # Both sides fill at the same verified close. Costs are the only loss.
    account = desk.request.get("/api/terminal/account").json()
    assert account["simulation"] and account["frozen_demo"]
    assert account["positions"] == {}
    assert account["cash_balance_twd"] == pytest.approx(10_000_000 - 2 * 224.01 - 786, abs=.01)


def test_ticket_changes_price_steps_across_etf_threshold_and_stock(desk):
    with desk.expect_response("**/paper-quote/0050") as quote:
        desk.goto("/terminal?lang=en&view=ems&symbol=0050")
    assert quote.value.json()["tick_size"] == 0.05
    expect(desk.locator("#paperTax")).to_have_text("NT$ 93.15")
    expect(desk.locator("#orderBand")).to_contain_text("Buy up to 21 lots")
    price = desk.locator("#orderPrice")
    expect(price).to_have_value("93.15")
    for typed, expected, step in [
        ("49.99", "49.99", "0.01"), ("50.024", "50", "0.05"), ("50.025", "50.05", "0.05"),
        ("90.05", "90.05", "0.05"), ("", "", "any")
    ]:
        price.fill(typed)
        price.press("Tab")
        expect(price).to_have_value(expected)
        expect(price).to_have_attribute("step", step)
        expect(desk.locator("#orderTickSizeTag")).to_have_text("Tick NT$ " + step if expected else "--")
    code = desk.locator("#orderCode")
    code.fill("2603")
    code.press("Tab")
    expect(price).to_have_value("262")
    expect(price).to_have_attribute("step", "0.5")
    price.fill("49.99")
    price.press("Tab")
    expect(price).to_have_value("50")
    expect(price).to_have_attribute("step", "0.1")


@pytest.mark.parametrize("width,lang,industry", [(320, "en", "Semiconductors"), (1440, "zh-TW", "半導體業")])
def test_industry_date_scope_and_peer_switch(desk, width, lang, industry):
    desk.set_viewport_size({"width": width, "height": 920})
    desk.goto(f"/terminal?lang={lang}&symbol=2330")
    expect(desk.locator("#terminalMode")).to_be_visible()

    def select(tile, key):
        if width < 700:
            desk.locator(f'.desk-nav button[data-tile="tile{tile}"]').click()
        desk.locator("#btnTab" + key).click()
        view = desk.locator("#panel" + key + "View")
        expect(view).to_be_visible()
        return view

    overview = select(3, "Des")
    expect(desk.locator("#desAnnualEps")).to_have_text("105.00")
    expect(desk.locator("#desBusinessSummary")).to_contain_text("2026-12-21")
    expect(desk.locator("#desSectorBadge")).to_have_text(industry)
    expect(desk.locator("#desLaterIndustry")).to_contain_text("2026-12-22")
    expect(desk.locator("#desBusinessSummary")).to_contain_text("2026-12-22")
    expect(desk.locator("#desThemes")).to_be_hidden()
    expect(desk.locator("#desPeVal")).to_have_text("22.34 x")
    expect(desk.locator("#desPbVal")).to_have_text("8.13 x")
    expect(desk.locator("#desDivYield")).to_have_text("1.00 %")
    expect(desk.locator("#desValuationSource")).to_have_attribute("href", re.compile(r"BWIBBU_d\?date=20261221&"))
    expect(desk.locator("#tapeSession")).to_contain_text("2026-12-21")
    for key, value in [("Taiex", "39,520.69"), ("Tpex", "304.80"), ("Txf", "202701 · 39,873"),
                       ("Adr", "US$358.04"), ("Fx", "33.1038")]:
        expect(desk.locator("#tape" + key)).to_have_text(value)
    expect(desk.locator("#desSharesOut")).to_have_text("25,932,364,000")
    assert overview.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    market = select(2, "Map")
    expect(desk.locator("#sectorScope")).to_contain_text("1940/1990")
    expect(desk.locator("#sectorHeatmapTableBody tr")).to_have_count(34)
    expect(desk.locator("#sectorHeatmapTableBody tr").first).to_contain_text(industry)
    expect(desk.locator("#sectorHeatmapTableBody tr").first).to_contain_text("37.46%")
    assert market.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    chain = select(2, "Chain")
    expect(desk.locator("#chainStockTitle")).to_contain_text("2330.TW")
    expect(desk.locator("#chainScope")).to_contain_text("2026-12-22")
    expect(desk.locator("#chainMoatBadge")).to_have_text(industry)
    row = desk.locator("#chainPeersTableBody tr").first
    expect(row).to_contain_text("3105")
    expect(row.locator("td").nth(3)).to_have_text("--")
    assert chain.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    # 3105 now leads after normalizing TPEx volume. The 12-stock demo
    # includes price history for its second peer 2454.
    desk.locator("#chainPeersTableBody tr").filter(has_text="2454").locator("button").click()
    expect(desk.locator("#chainStockTitle")).to_contain_text("2454.TW")
    expect(row).to_contain_text("2330")
    select(3, "Des")
    desk.locator("#cmdInput").fill("0050 DES")
    desk.locator("#cmdInput").press("Enter")
    expect(desk.locator("#desValuationSource")).to_be_hidden()
    for field in ("desPeVal", "desPbVal", "desDivYield"):
        expect(desk.locator("#" + field)).to_have_text("N/A" if lang == "en" else "不適用")


@pytest.mark.parametrize("width,lang,symbol,side,lots,day,price", [
    (1440, "zh-TW", "2330", "BUY", 5, "2026-12-21", 2195),
    (360, "en", "0050", "SELL", 1, "2026-12-21", 93.15),
])
def test_execution_estimate_is_read_only_and_csv_reconciles(desk, width, lang, symbol, side, lots, day, price):
    import csv
    from decimal import Decimal

    desk.set_viewport_size({"width": width, "height": 880})
    submitted = []
    desk.on("request", lambda r: submitted.append(r.url) if r.url.endswith("/api/terminal/order") else None)
    desk.goto(f"/terminal?view=ems&symbol={symbol}&lang={lang}")
    expect(desk.locator("#orderPrice")).to_have_value(str(price))
    desk.locator("#orderLots").fill(str(lots))
    desk.locator("#acPlanner > summary").click()
    desk.locator("#orderAction").select_option(side)
    expect(desk.locator("#acResults")).to_be_hidden()
    with desk.expect_response("**/execution/almgren_chriss") as projected:
        desk.locator("#acRun").click()
    data = projected.value.json()["data"]
    expect(desk.locator("#acStatus")).to_contain_text(day)
    expect(desk.locator("#acBasis")).to_contain_text("0.0855%")
    expect(desk.locator("#acScheduleTableBody tr")).to_have_count(12)
    assert data["total_shares"] == lots * 1000 and data["side"] == side
    assert data["sell_tax_rate"] == (0.001 if side == "SELL" else 0)
    if lang == "en":
        assert not re.search("[一-鿿]", desk.locator("#acPlanner").inner_text())
    assert desk.locator("#acPlanner").evaluate("el => el.scrollWidth <= el.clientWidth")
    chart = desk.locator("#acBars button")
    expect(chart).to_have_count(12)
    chart.first.focus()
    desk.keyboard.press("End")
    expect(chart.last).to_be_focused()
    expect(desk.locator("#acScheduleTableBody tr:last-child")).to_have_attribute("data-active", "")
    chart.nth(2).click()
    expect(desk.locator("#acCursor")).to_contain_text("60 ")
    desk.locator(".ac-model > summary").click()
    expect(desk.locator("#acSavingsVal")).to_contain_text("−NT$")
    with desk.expect_download() as export:
        desk.locator("#acExport").click()
    assert export.value.suggested_filename == f"quantos-estimate-{symbol}-{day}-{side}.csv"
    with export.value.path().open(encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 12 and all(r["as_of"] == day and r["symbol"] == symbol and r["side"] == side for r in rows)
    assert sum(int(r["trade_shares"]) for r in rows) == lots * 1000
    gross = sum(int(r["trade_shares"]) * Decimal(r["discrete_tick_price"]) for r in rows)
    costs = sum(Decimal(r["broker_commission"]) + Decimal(r["transaction_tax"]) for r in rows)
    sign = 1 if side == "BUY" else -1
    impact = sign * (gross - lots * 1000 * Decimal(str(price)))
    assert sum(Decimal(r["estimated_cost_twd"]) for r in rows) == impact + costs
    assert sum(Decimal(r["cash_change_twd"]) for r in rows) == -sign * gross - costs
    expect(desk.locator("#acTotal")).to_have_text(f"NT${impact + costs:,.2f}")
    desk.locator("#orderLots").fill("1.5")
    expect(desk.locator("#acRun")).to_be_disabled()
    expect(desk.locator("#acResults")).to_be_hidden()
    expect(desk.locator("#acTotal")).to_be_empty()
    expect(desk.locator("#acScheduleTableBody tr")).to_have_count(0)
    desk.locator("#orderLots").fill("1")
    desk.locator("#acRisk").select_option("0")
    desk.locator("#acIntervals").select_option("6")
    desk.locator("#acDuration").select_option("30")
    desk.locator("#acRun").click()
    expect(desk.locator("#acScheduleTableBody tr")).to_have_count(6)
    expect(desk.locator("#acSavingsVal")).to_have_text("NT$0.00")
    desk.locator("#orderCode").fill("2603")
    expect(desk.locator("#acResults")).to_be_hidden()
    assert not submitted


@pytest.mark.parametrize("symbol,lang", [("TWII", "en"), ("TAIEX", "zh-TW"), ("^TWII", "en")])
def test_index_chart_uses_points_api_rsi_and_no_equity_ticket(desk, observed_terminal_prices, symbol, lang):
    from core.chart_data_service import ChartDataService

    data = ChartDataService.get_symbol_chart_data("TWII", 180, include_plan=False)
    assert data["current_price"] == 39520.69
    assert data["daily"]["rsi"][-1]["time"] == data["data_date"]
    requests = []
    desk.on("request", lambda r: requests.append(r.url))
    desk.route("**/chart_data/*", lambda route: route.fulfill(json=data))
    desk.goto(f"/terminal?symbol={symbol}&lang={lang}")
    expect(desk.locator("#chartQuotePrice")).to_have_text("39520.69 " + ("pts" if lang == "en" else "點"))
    expect(desk.locator("#chartAsOf")).to_have_text("2026-12-21")
    expect(desk.locator("#chartVolumeLabel")).to_be_hidden()
    expect(desk.locator("#orderPrice")).to_have_value("")
    expect(desk.locator("#orderSource")).to_contain_text("Index" if lang == "en" else "指數")
    for control in ("#orderMax", ".btn-buy", ".btn-sell"):
        expect(desk.locator(control)).to_be_disabled()
    desk.locator("#btnTaRsi").click()
    chart = desk.locator("#quantChartCanvas")
    chart.hover(position={"x": chart.bounding_box()["width"] - 66, "y": 42})
    hud = desk.locator("#chartHudInfo")
    expect(hud).to_contain_text("39520.69")
    expect(hud).to_contain_text(f"RSI 14 {data['daily']['rsi'][-1]['value']:.1f}")
    expect(hud).not_to_contain_text("Shares" if lang == "en" else "股數")
    desk.locator("#btnTabAvwapYtd").click()
    expect(desk.locator("#avwapStatus")).to_have_attribute("data-state", "unavailable")
    assert not any("/paper-quote/" in url or url.endswith(("/order", "/calc_avwap")) for url in requests)


@pytest.mark.parametrize("mode", ["", "&view=ems"])
def test_clearing_symbol_clears_the_entire_ticket_and_cannot_resubmit_last_symbol(desk, mode):
    requests = []
    desk.on("request", lambda r: requests.append(r.url))
    desk.goto(f"/terminal?lang=en&symbol=2603{mode}")
    if not mode:
        desk.locator("#btnTabEms").click()
    expect(desk.locator("#orderBand")).to_contain_text("Buy up to")
    code = desk.locator("#orderCode")
    code.fill("")
    expect(desk.locator("#orderPrice")).to_have_value("")
    expect(desk.locator("#orderTotalValue")).to_have_text("--")
    expect(desk.locator("#orderMax")).to_be_disabled()
    expect(desk.locator(".btn-buy")).to_be_disabled()
    code.press("Tab")
    expect(code).to_have_value("")
    expect(desk.locator("#orderSource")).to_contain_text("Enter a Taiwan equity symbol")
    expect(desk.locator("#orderBand")).to_be_hidden()
    assert not any(url.endswith("/order") or "/paper-quote/2330" in url for url in requests)
    code.fill("2603")
    code.press("Tab")
    expect(desk.locator("#orderBand")).to_contain_text("Buy up to")
    expect(desk.locator(".btn-buy")).to_be_enabled()


@pytest.mark.parametrize("field,bad", [("code", "2603"), ("data_date", "2026-12-22"),
                                       ("volume_unit", "lots"), ("board", ".TWO"), ("current_price", 2.0)])
def test_mismatched_chart_never_prices_a_ticket(desk, field, bad):
    data = desk.request.get("/api/terminal/chart_data/2330?days=180&include_plan=false").json()
    assert data[field] != bad
    data[field] = bad
    desk.route("**/chart_data/*", lambda route: route.fulfill(json=data))
    with desk.expect_response("**/chart_data/*"):
        desk.goto("/terminal?symbol=2330&lang=en")
    expect(desk.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    expect(desk.locator("#chartQuotePrice")).to_have_text("--")
    expect(desk.locator("#orderPrice")).to_have_value("")
    expect(desk.locator("#orderMax")).to_be_disabled()
    expect(desk.locator(".btn-buy")).to_be_disabled()


@pytest.mark.parametrize("token", ["", "undefined", "null", "23%2730"])
def test_bad_deep_link_never_selects_a_default_security(desk, token):
    requests = []
    desk.on("request", lambda r: requests.append(r.url))
    desk.goto(f"/terminal?lang=en&symbol={token}")
    expect(desk.locator("#tile1 .symbol-unknown-overlay")).to_be_visible()
    expect(desk.locator("#orderPrice")).to_have_value("")
    expect(desk.locator(".btn-buy")).to_be_disabled()
    assert not any("/paper-quote/" in url or "/chart_data/" in url for url in requests)


def test_unknown_registry_state_never_loads_a_company_ticket(desk):
    requests = []
    desk.on("request", lambda r: requests.append(r.url))
    desk.route("**/securities/search?*", lambda route: route.fulfill(status=200, body="{}broken"))
    desk.goto("/terminal?lang=en&symbol=2603")
    expect(desk.locator("#tile1 .symbol-unknown-overlay")).to_contain_text("instrument register")
    expect(desk.locator(".btn-buy")).to_be_disabled()
    assert not any("/paper-quote/" in url or "/chart_data/" in url for url in requests)


@pytest.mark.parametrize("stale", [False, True])
def test_regular_workspace_quotes_respect_settled_date_and_server_capacity(desk, stale):
    account = desk.request.get("/api/terminal/account").json()
    account.update(frozen_demo=False, settled_date="2026-12-22" if stale else "2026-12-21")
    desk.route("**/api/terminal/account", lambda route: route.fulfill(json=account))
    seen = []
    desk.on("request", lambda r: seen.append(r.url))
    desk.goto("/terminal?lang=en&symbol=2603&view=ems")
    expect(desk.locator("#terminalMode")).to_have_text("PAPER")
    price = desk.locator("#orderPrice")
    expect(price).to_have_value("262")
    if stale:
        expect(desk.locator("#orderSource")).to_contain_text("Latest settled close missing")
        expect(desk.locator(".btn-buy")).to_be_disabled()
        expect(desk.locator("#orderMax")).to_be_disabled()
        expect(desk.locator("#paperCash")).to_be_hidden()
        assert not any("/paper-quote/" in url for url in seen)
        return
    expect(desk.locator("#orderBand")).to_contain_text("Buy up to 7 lots")
    expect(desk.locator("#paperPolicy")).to_contain_text("settled close")
    price.fill("275")
    desk.locator("#orderMax").click()
    expect(desk.locator("#orderLots")).to_have_value("7")
    expect(desk.locator("#paperDebit")).to_have_text("NT$ 1,835,568.07")
    expect(desk.locator("#paperCredit")).to_have_text("NT$ 1,826,929.93")
    expect(desk.locator("#paperTax")).to_have_text("NT$ 5,502.00")
    kind = desk.locator("#orderTypeSelect")
    for _ in range(2):
        kind.select_option("MKT")
        expect(price).to_have_value("262")
        assert price.evaluate("node => node.readOnly")
        kind.select_option("LMT")
        expect(price).to_have_value("275")
    kind.select_option("TWAP")
    expect(desk.locator("#orderMax")).to_be_disabled()
    expect(desk.locator("#orderBasis")).to_have_text("At limit")
    expect(desk.locator("#orderTotalValue")).to_have_text("NT$ 1,925,000.00")
    expect(desk.locator("#paperCash")).to_be_hidden()
    kind.select_option("LMT")
    expect(desk.locator("#paperCash")).to_be_visible()
    desk.locator("#orderLots").fill("0")
    expect(desk.locator("#paperCash")).to_be_hidden()
    expect(desk.locator("#paperCredit")).to_be_empty()
    assert not any(url.endswith("/order") for url in seen)

def test_small_industry_view_exposes_both_column_sets_and_clears_on_peer_change(desk):
    def heat(route):
        route.fulfill(json={
            "status": "success", "covered": 2, "classified": 3, "date": "2026-12-22",
            "basis": "REPORTED_TURNOVER", "sectors": [{
                "name": "半導體業", "observed": 2, "members": 3, "total_val_億": 123.45,
                "classification_period": "2026-11", "turnover_share_pct": 27.36,
                "return_samples": 2, "avg_pct": 1.1, "breadth_pct": 50,
            }]
        })

    def chain(route):
        route.fulfill(json={
            "status": "success", "code": "2330", "profile": {
                "symbol": "2330.TW", "name": "台積電", "sector_code": "24",
                "classification_period": "2026-11", "sector_name": "半導體業",
                "peer_date": "2026-12-22", "peer_candidates": 8,
                "peers_matrix": [{"code": "2603", "name": "Test peer", "close": 100, "pct": 0.0}],
            }, "industry": {
                "date": "2026-12-22", "sector_code": "24", "ma20_samples": 4,
                "ma20_above_count": 1, "ma20_breadth_pct": 25, "rs_5d": 0,
                "rs_5d_samples": 3, "rs_20d": -1.123, "rs_20d_samples": 4,
            },
        })

    desk.route("**/api/terminal/sector_heatmap?summary=true", heat)
    desk.route("**/api/terminal/stock_chain/2330", chain)
    desk.set_viewport_size({"width": 320, "height": 920})
    desk.goto("/terminal?symbol=2330&lang=en")
    desk.locator('.desk-nav button[data-tile="tile2"]').click()
    desk.locator("#btnTabMap").click()
    wrap = desk.locator("#sectorTableWrap")
    expect(wrap).to_contain_text("123.45")
    assert wrap.evaluate("e=>e.scrollWidth <= e.clientWidth+1")
    desk.locator('[data-sector-view="move"]').click()
    assert wrap.evaluate("e=>e.scrollWidth <= e.clientWidth+1")
    assert "+1.10%" in wrap.inner_text() and "123.45" not in wrap.inner_text()
    desk.locator('[data-sector-view="value"]').click()
    assert "+1.10%" not in wrap.inner_text() and "123.45" in wrap.inner_text()
    desk.locator("#btnTabChain").click()
    comparison = desk.locator("#chainComparison")
    expect(comparison).to_contain_text("1 / 4")
    expect(comparison).to_contain_text("0.000")
    expect(comparison).to_contain_text("-1.123")
    expect(desk.locator("#chainNodeDetail")).to_be_hidden()
    expect(desk.locator("#chainPipeline")).to_be_hidden()
    desk.locator("#chainPeersTableBody button").first.click()
    expect(desk.locator("#chainStockTitle")).to_contain_text("2603.TW")
    expect(comparison).to_be_empty()


@pytest.mark.parametrize("width,lang", [(320, "en"), (740, "zh-TW"), (1440, "en")])
def test_market_map_rendering_respects_both_boards_and_the_card_limit(desk, width, lang):
    # One-decimal binary rounding would make the badge disagree with the banner.
    data = dict(date="2026-12-24", adr_pct=64.35, risk_multiplier=1., card_breadth_multiplier=1.,
                breadth_regime="BREADTH_NEUTRAL", total_advance=1128, total_decline=625,
                twse_advance=651, twse_decline=321, twse_flat=105, twse_excluded=14,
                tpex_advance=477, tpex_decline=304, tpex_flat=89, tpex_excluded=30,
                limit_up_count=18, limit_down_count=1, tsmc_change_pct=None, large_cap_divergence=None)
    desk.route("**/api/terminal/market_breadth", lambda route: route.fulfill(json={"status": "success", "data": data}))
    desk.set_viewport_size({"width": width, "height": 920})
    desk.goto(f"/terminal?symbol=2330&lang={lang}")
    if desk.locator(".desk-nav").is_visible():
        desk.locator('.desk-nav button[data-tile="tile2"]').click()
    desk.locator("#btnTabMap").click()
    expect(desk.locator("#breadthAdrVal")).to_have_text("64.35%")
    expect(desk.locator("#breadthNarrativeBanner")).to_contain_text("64.35%")
    expect(desk.locator("#breadthNarrativeBanner")).to_contain_text("2026-12-24")
    expect(desk.locator("#breadthRiskMul")).to_have_text("1.00×")
    expect(desk.locator("#tsmcCamoTag")).to_be_hidden()
    expect(desk.locator("#breadthBoardRows td")).to_have_text(["651","321","105","14","477","304","89","30"])
    assert desk.locator("#breadthOverview").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    if lang == "en":
        assert not re.search(r"[一-鿿]", desk.locator("#breadthOverview").inner_text())
    desk.unroute("**/api/terminal/market_breadth")
    desk.route("**/api/terminal/market_breadth", lambda r: r.fulfill(json={"status": "DATA_UNAVAILABLE"}))
    desk.locator("#btnTabMap").click()
    expect(desk.locator("#breadthNarrativeBanner")).to_contain_text("quantos sync --type breadth")
    expect(desk.locator("#breadthOverview")).to_be_hidden()
    expect(desk.locator("#breadthBoardRows td")).to_have_count(0)
    expect(desk.locator("#sectorHeatmapTableBody tr")).to_have_count(34)

@pytest.mark.parametrize("width,lang,label", [(320, "en", "Annualized ROE"), (1440, "zh-TW", "單季年化 ROE")])
def test_quarterly_checks_show_comparisons_and_never_move_to_another_issuer(desk, width, lang, label):
    desk.set_viewport_size({"width": width, "height": 920})
    data = desk.request.get("/api/terminal/description/2330").json()
    data.update(roe_pct=14.4, roe_month="2026-11", quarterly_quality={
        "issuer": "2330", "as_of": data["price_date"], "period": "2026Q3",
        "roe": 14.4, "previous_roe": 14.4, "checks": 5,
        "details": {"source": "MOPS", "basis": "parent", "unit": "TWD_THOUSANDS",
                    "profit": 18, "beginning": 500, "ending": 500,
                    "checks": {"positive_roa": [0.025, 0, True], "positive_ocf": [30, 0, True],
                               "roa_improving": [0.025, 0.025, False], "accruals_quality": [30, 25, True],
                               "lower_leverage": [37, 38, True], "higher_liquidity": [2, 2, False],
                               "no_dilution": [50, 50, True], "higher_gross_margin": [0.6, 0.6, False],
                               "higher_asset_turnover": [0.2, 0.2, False]}},
    })
    desk.route("**/api/terminal/description/2330", lambda route: route.fulfill(json=data))
    other = {**data, "code": "2454", "symbol": "2454.TW", "name": "MediaTek"}
    desk.route("**/api/terminal/description/2454", lambda route: route.fulfill(json=other))
    desk.goto(f"/terminal?lang={lang}&symbol=2330")
    expect(desk.locator("#terminalMode")).to_be_visible()
    if width < 700:
        desk.locator('.desk-nav button[data-tile="tile3"]').click()
    desk.locator("#btnTabDes").click()
    expect(desk.locator("#desRoeLabel")).to_have_text(label)
    expect(desk.locator("#desBusinessSummary")).to_contain_text("2026-11")
    summary = desk.locator("#desQuality summary")
    expect(summary).to_contain_text("5/9")
    summary.press("Enter")
    expect(desk.locator("#desQuality li")).to_have_count(9)
    expect(desk.locator("#desQuality .des-pass")).to_have_count(5)
    expect(desk.locator("#desQuality .des-fail")).to_have_count(4)
    expect(desk.locator("#desQuality .des-pair").nth(6)).to_have_text("50 = 50")
    assert desk.locator("#panelDesView").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    desk.locator("#cmdInput").fill("2454 DES")
    desk.locator("#cmdInput").press("Enter")
    expect(desk.locator("#desSymbolTitle")).to_contain_text("2454")
    expect(desk.locator("#desQuality")).to_be_hidden()
    expect(summary).to_have_count(0)


def test_terminal_palette_preserves_the_active_study_and_survives_reload(desk):
    desk.goto("/terminal?lang=en&symbol=2603")
    soft = desk.locator('#tones [value="soft"]')
    classic = desk.locator('#tones [value="classic"]')
    expect(soft).to_have_text("Soft")
    expect(soft).to_have_attribute("aria-pressed", "true")
    desk.fill("#cmdInput", "2603 FA")
    desk.keyboard.press("Enter")
    expect(desk.locator("#faQuarterBadge")).to_contain_text("2026Q3")
    desk.locator("#btnTaMa5").click()
    expect(desk.locator("#btnTaMa5")).to_have_attribute("aria-pressed", "false")
    canvas = desk.locator("#quantChartCanvas")
    original = canvas.evaluate("e => e.toDataURL()")
    classic.click()
    expect(classic).to_have_attribute("aria-pressed", "true")
    expect(desk.locator("#btnTaMa5")).to_have_attribute("aria-pressed", "false")
    expect(desk.locator("#btnTabFa")).to_have_attribute("aria-pressed", "true")
    expect(desk.locator("#cmdInput")).to_have_value("2603 FA")
    expect(desk.locator("#chartSymbolBadge")).to_contain_text("2603")
    assert original != canvas.evaluate("e => e.toDataURL()")
    classic.press("ArrowLeft")
    assert original == canvas.evaluate("e => e.toDataURL()")
    classic.click()
    desk.reload()
    expect(classic).to_have_attribute("aria-pressed", "true")


def test_compact_terminal_keeps_overflow_functions_and_tolerates_bad_preference(desk):
    desk.add_init_script("if (window === top) localStorage.setItem('quantos.terminal.tone', 'invalid')")
    desk.set_viewport_size({"width": 390, "height": 844})
    desk.goto("/terminal?lang=zh-TW&symbol=2330")
    expect(desk.locator('#tones [value="soft"]')).to_have_attribute("aria-pressed", "true")
    desk.locator('#tones [value="classic"]').click()
    expect(desk.locator("html")).to_have_attribute("data-tone", "classic")
    expect(desk.locator(".cmd-hints + .more-tabs")).to_be_hidden()
    desk.locator('.desk-nav [data-tile="tile3"]').click()
    desk.locator("#tile3 .more-tabs").click()
    desk.locator("#tile3-overflow button").filter(has_text="重大訊息").click()
    expect(desk.locator("#panelMopsView")).to_be_visible()
    expect(desk.locator("#btnTabMops")).to_have_attribute("aria-pressed", "true")
    assert desk.locator("#btnTabMops").evaluate("""el => {
        const rect = el.getBoundingClientRect(), parent = el.parentElement.getBoundingClientRect();
        return rect.left >= parent.left - 1 && rect.right <= parent.right + 1;
    }""")
