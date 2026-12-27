"""Isolate command and screening interactions from account and panel workflows."""
import re

from playwright.sync_api import expect
import pytest


def open_desk(desk, lang="en"):
    desk.goto(f"/terminal?symbol=2330&lang={lang}")
    expect(desk.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    expect(desk.locator("#chartQuotePrice")).to_contain_text(re.compile("2,?195"), timeout=15000)


@pytest.mark.parametrize("lang,width", [("en", 320), ("zh-TW", 1024)])
def test_report_dialog_counts_filter_keyboard_and_drill_down(desk, lang, width):
    desk.set_viewport_size({"width": width, "height": 850})
    open_desk(desk, lang)
    cmd = desk.locator("#cmdInput")
    modal = desk.locator("#whalesScreenerModal")
    rows = modal.locator("#whalesTableBody tr")
    stats = modal.locator("#whalesScreenerStats")
    search = modal.locator("#whalesScreenerSearch")
    cmd.fill("SCREEN")
    cmd.press("Enter")
    expect(modal).to_be_visible()
    expect(rows).to_have_count(30)
    expect(stats).to_contain_text("4 / 7")
    modal.locator("#btnWhalesAcc").click()
    expect(modal.locator("#screenEmpty")).to_contain_text("consecutive" if lang == "en" else "相鄰")
    expect(stats).to_contain_text("2026-12-18")
    modal.locator("#btnWhalesSqueeze").click()
    expect(rows).to_have_count(22)
    expect(stats).to_contain_text("2,086")
    expect(stats).to_contain_text("22 / 22")
    expect(rows.first).to_contain_text("104.76%")
    modal.locator("#screenLimit").select_option("10")
    expect(rows).to_have_count(10)
    expect(stats).to_contain_text("10 / 10")
    assert modal.evaluate("""e => [e, ...e.querySelectorAll("td, button, div")].every(
        x => x.scrollWidth <= x.clientWidth + 1)""")
    modal.locator("#btnWhalesScalper").click()
    expect(modal.locator("#btnWhalesScalper")).to_have_attribute("aria-pressed", "true")
    expect(rows.first.locator("td").nth(2)).to_have_text("93.15")
    search.fill("unknown-symbol")
    expect(rows).to_have_count(0)
    expect(modal.locator("#screenEmpty")).to_contain_text("No matches" if lang == "en" else "找不到")
    search.fill("臺積電")
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("2,125.00")
    expect(rows).to_contain_text("+2,550")
    search.press("Escape")
    expect(modal).to_be_hidden()
    cmd.fill("SCREEN")
    cmd.press("Enter")
    modal.locator("#btnWhalesScalper").click()
    expect(search).to_have_value("")
    rows.locator("button", has_text="2454").click()
    expect(modal).to_be_hidden()
    expect(desk.locator("#chipSymbolBadge")).to_be_visible()
    expect(desk.locator("#chipSymbolBadge")).to_have_text("2454.TW")


def test_report_refresh_clears_visible_results_on_error_and_recovers(desk):
    open_desk(desk)
    desk.keyboard.press("F9")
    rows = desk.locator("#whalesTableBody tr")
    empty = desk.locator("#screenEmpty")
    expect(rows).to_have_count(30)
    pattern = "**/api/terminal/whales_screener*"
    desk.route(pattern, lambda route: route.fulfill(json={"status": "SUCCESS", "coverage": {}}))
    desk.locator("#screenRefresh").click()
    expect(empty).to_contain_text("Unable to load")
    expect(rows).to_have_count(0)
    desk.locator("#btnWhalesMargin").click()
    expect(rows).to_have_count(0)
    desk.unroute(pattern)
    desk.locator("#screenRefresh").click()
    expect(rows).to_have_count(30)
    expect(rows.first).to_contain_text("-8,710 lots")
    expect(empty).to_be_hidden()
    expect(desk.locator("#whalesScreenerStats")).to_contain_text("73 matched")


@pytest.mark.parametrize("width", [390, 1440])
def test_delayed_chinese_symbol_cannot_override_newer_command(desk, width):
    desk.set_viewport_size({"width": width, "height": 850})
    requests = []
    desk.on("request", lambda request: requests.append(request.url))
    open_desk(desk, "zh-TW")
    cmd = desk.locator("#cmdInput")
    held = []
    pattern = "**/api/terminal/securities/resolve/*"
    desk.route(pattern, lambda route: held.append(route))
    with desk.expect_request(pattern):
        cmd.fill("台積電 GP")
        cmd.press("Enter")
    cmd.fill("2454 CHIP")
    cmd.press("Enter")
    expect(desk.locator("#chipSymbolBadge")).to_have_text("2454.TW")
    expect(desk.locator("#panelChipView")).to_be_visible()
    expect(desk.locator("#chipReports")).to_contain_text("2,306.011")
    with desk.expect_response(pattern):
        held.pop().fulfill(json={"code": "2330", "status": "success"})
    # Let resolution and a potential switch run before asserting the active stock.
    desk.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    expect(desk.locator("#chipSymbolBadge")).to_have_text("2454.TW")
    expect(cmd).to_have_value("2454 CHIP")
    assert sum("/chip_details/2454" in url for url in requests) == 1
    assert sum("/optimize_portfolio" in url for url in requests) == 1
    assert not any("/terminal/orders" in url for url in requests)
    cmd.fill("台積電")
    suggestions = desk.locator("#cmdSuggestionsDropdown")
    expect(suggestions).to_be_visible()
    cmd.dispatch_event("keydown", {"key": "Enter", "isComposing": True})
    expect(suggestions).to_be_visible()
    expect(desk.locator("#chipSymbolBadge")).to_have_text("2454.TW")
    cmd.press("ArrowDown")
    expect(cmd).to_have_attribute("aria-activedescendant", "cmdResult0")
    cmd.press("Enter")
    expect(cmd).to_have_attribute("aria-expanded", "false")
    expect(desk.locator("#chartSymbolBadge")).to_have_text("2330.TW")
    expect(desk.locator("#tile1")).to_be_visible()


def test_search_context_and_clipboard_use_the_resolved_market(desk):
    desk.add_init_script("""Object.defineProperty(navigator, "clipboard", {value: {
      writeText: async value => { window.lastCopy = value; }
    }});""")
    open_desk(desk)
    cmd = desk.locator("#cmdInput")
    cmd.fill("8299")
    results = desk.locator("#cmdSuggestionsDropdown")
    expect(results).to_contain_text("TPEx")
    results.get_by_role("button", name=re.compile("8299 CHIP")).click()
    for badge in ("chipSymbolBadge", "chartSymbolBadge", "pitSymbolBadge", "crumbSecBadge"):
        expect(desk.locator("#" + badge)).to_have_text("8299.TWO")
    report = desk.locator("#chartReports")
    expect(report).to_contain_text("8299.TWO · History needed")
    expect(report.locator("code")).to_have_count(0)
    expect(report.get_by_role("button", name="Open 2330 chart")).to_be_visible()
    expect(desk.locator("#orderPrice")).to_have_value("")
    desk.locator("#chipSymbolBadge").click(button="right")
    expect(desk.locator("#ctxMenuSymbolBadge")).to_have_text("8299.TWO")
    desk.locator("#bbgContextMenu [onclick*='COPY_BDP']").click()
    expect(desk.locator("#bbgToast")).to_contain_text("8299.TWO")
    assert desk.evaluate("window.lastCopy") == '=BDP("8299.TWO", "PX_LAST")'
    cmd.fill("2454 GP")
    cmd.press("Enter")
    expect(desk.locator("#chipSymbolBadge")).to_have_text("2454.TW")


def test_search_cancel_drops_suggestions_and_mobile_button_is_available(desk):
    desk.set_viewport_size({"width": 320, "height": 790})
    open_desk(desk)
    cmd = desk.locator("#cmdInput")
    cmd.fill("2330")
    expect(cmd).to_have_attribute("aria-expanded", "true")
    assert desk.locator("#cmdSuggestionsDropdown").evaluate("e => e.scrollWidth <= e.clientWidth")
    cmd.press("Escape")
    expect(cmd).to_have_attribute("aria-expanded", "false")
    expect(cmd).to_have_value("2330")
    desk.locator("#compactScreen").click()
    expect(desk.locator("#whalesScreenerModal")).to_be_visible()
    desk.keyboard.press("Escape")
    expect(desk.locator("#whalesScreenerModal")).to_be_hidden()


def test_in_flight_panel_never_labels_previous_report_as_new_symbol(desk):
    open_desk(desk)
    cmd = desk.locator("#cmdInput")
    cmd.fill("2330 CHIP")
    cmd.press("Enter")
    expect(desk.locator("#chipReports")).to_contain_text("8,944.482")
    pattern = "**/api/terminal/chip_details/2454*"
    held = []
    desk.route(pattern, lambda route: held.append(route))
    with desk.expect_request(pattern):
        cmd.fill("2454 CHIP")
        cmd.press("Enter")
    panel = desk.locator("#panelChipView")
    expect(desk.locator("#chipSymbolBadge")).to_have_text("2454.TW")
    expect(panel).to_have_attribute("data-loading-symbol", "2454")
    expect(panel).to_have_attribute("aria-busy", "true")
    expect(desk.locator("#chipReports")).to_be_hidden()
    held.pop().continue_()
    expect(desk.locator("#chipReports")).to_be_visible()
    expect(desk.locator("#chipReports")).to_contain_text("2,306.011")
    expect(panel).to_have_attribute("data-panel-symbol", "2454")
    assert panel.get_attribute("aria-busy") is None
    expect(panel).not_to_contain_text("8,944.482")


@pytest.mark.parametrize("lang,width", [("en", 320), ("zh-TW", 1440)])
def test_recall_scenario_rejects_lookahead_and_resets_for_an_etf(desk, lang, width):
    desk.set_viewport_size({"width": width, "height": 915})
    open_desk(desk, lang)
    if width < 1024:
        desk.locator('.desk-nav button[data-tile="tile2"]').click()
    desk.locator("#btnTabMargin").click()
    panel = desk.locator("#recallDetails")
    panel.locator("summary").click()
    expect(desk.locator("#recallSource")).to_contain_text("2026-12-22")
    expect(desk.locator("#recallEvent")).to_have_value("")
    expect(desk.locator("#recallRun")).to_be_disabled()
    desk.locator("#recallEvent").fill("2026-06-04")
    desk.locator("#recallRun").click()
    outcome = desk.locator("#recallOutcome")
    expect(outcome).to_contain_text("2026-03-26")
    expect(outcome).to_contain_text("2026-03-31")
    expect(outcome).not_to_contain_text("24,000")
    desk.locator("#recallKind").select_option("book_closure_start")
    desk.locator("#recallEvent").fill("2027-01-06")
    desk.locator("#recallRun").click()
    expect(outcome).to_contain_text("2026-12-28")
    expect(outcome).to_contain_text("24,000")
    assert panel.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    if lang == "en":
        assert not re.search("[一-鿿]", panel.inner_text())
    desk.locator("#recallAsOf").fill("2026-12-21")
    desk.locator("#recallRun").click()
    expect(outcome).to_contain_text("2026-12-21")
    expect(outcome).not_to_contain_text("24,000")
    desk.locator("#recallReset").click()
    expect(outcome).to_have_text("")
    expect(desk.locator("#recallSource")).to_contain_text("2026-12-22")
    desk.locator("#recallEvent").fill("2027-06-04")
    cmd = desk.locator("#cmdInput")
    cmd.fill("0050 MARGIN")
    cmd.press("Enter")
    expect(desk.locator("#recallSource")).to_contain_text("0050")
    expect(desk.locator("#recallKind")).to_have_value("book_closure_start")
    expect(desk.locator("#recallKind option").first).to_be_disabled()
    expect(desk.locator("#recallEvent")).to_have_value("")
    expect(outcome).to_have_text("")


@pytest.mark.parametrize("lang,width", [("zh-TW", 390), ("en", 1440)])
def test_bare_panel_commands_and_gaps_do_not_reuse_old_quotes_or_weights(desk, lang, width):
    desk.set_viewport_size({"width": width, "height": 920})
    open_desk(desk, lang)
    expect(desk.locator("#portWeightsTableBody .bbg-ticker-link").first).to_be_attached()
    cmd = desk.locator("#cmdInput")

    def run(text):
        cmd.fill(text)
        cmd.press("Enter")

    for alias, tab in [("MMR", "Margin"), ("WHALES", "Whales"), ("FA", "Fa"), ("REV", "Rev")]:
        run(alias)
        expect(desk.locator("#btnTab" + tab)).to_have_class(re.compile(r"\bactive\b"))
        expect(desk.locator("#orderCode")).to_have_value("2330")

    reports = {
        "code": "2603", "status": "PARTIAL", "basis": "SESSION_QUOTES", "contiguous_count": 1,
        "price_unit": "TWD", "volume_unit": "shares", "data_date": "2026-12-18", "current_price": 102,
        "observations": [
            dict(time="2026-12-16", open=99, low=98, high=101, close=100, volume=172305),
            dict(time="2026-12-18", open=100, low=99, high=103, close=102, volume=111101),
        ],
    }
    desk.route("**/chart_data/2603*", lambda r: r.fulfill(json=reports))
    run("2603 GP")
    board = desk.locator("#chartReports")
    expect(board).to_be_visible()
    expect(board.locator(".report-row")).to_have_count(2)
    expect(board.locator(".report-row").first).to_contain_text("111,101")
    assert board.evaluate("e => e.scrollWidth <= e.clientWidth")
    expect(desk.locator("#chartQuotePrice")).to_have_text("102.00")
    expect(desk.locator("#chartQuoteChange")).to_have_text("—")
    expect(desk.locator("#orderPrice")).to_have_value("")
    expect(desk.locator("#orderMax")).to_be_disabled()

    coverage = {"status": "DATA_UNAVAILABLE", "reason": "INSUFFICIENT_SHARED_CLOSES",
                "common_closes": 2, "required_closes": 30, "per_symbol": {"2603": 2, "2330": 100}}
    desk.route("**/optimize_portfolio?coverage=true", lambda r: r.fulfill(json=coverage))
    run("PORT")
    desk.locator("#portSymbolsInput").fill("2330 2603")
    expect(desk.locator("#portWeightsTableBody .bbg-ticker-link")).to_have_count(0)
    desk.locator("#panelPortView button.btn-action").click()
    expect(desk.locator("#portSolverBadge")).to_contain_text("2 / 30")
    expect(desk.locator("#portHrpClusterBar")).to_contain_text("2603 (2)")
    desk.locator("#portSectorCap").select_option("0.40")
    expect(desk.locator("#portHrpClusterBar")).to_be_hidden()
    run("2330 GP")
    expect(desk.locator("#chartQuotePrice")).to_contain_text(re.compile("2,?195"))
    expect(board).to_be_empty()
    expect(board).to_be_hidden()


@pytest.mark.parametrize("lang,width", [("zh-TW", 390), ("en", 1440)])
def test_adr_and_explicit_night_scenario_never_change_the_selected_stock(desk, lang, width):
    desk.set_viewport_size({"width": width, "height": 940})
    desk.goto(f"/terminal?lang={lang}&symbol=2603")
    expect(desk.locator("#pitSymbolBadge")).to_have_text("2603.TW")
    cmd = desk.locator("#cmdInput")

    def run(text):
        cmd.fill(text)
        cmd.press("Enter")

    def fill(name, value):
        desk.locator("#mc-" + name).fill(str(value))

    run("ADR")
    board = desk.locator("#macroBoard")
    expect(board).to_be_visible()
    expect(desk.locator("#pitSymbolBadge")).to_have_text("2330.TW")
    expect(desk.locator("#mc-tsmc_close_twd")).to_have_value("2195")
    expect(desk.locator("#mc-fx")).to_have_value("")
    expect(desk.locator("#mc-tsm_adr")).to_have_value("")
    expect(desk.locator("#mcLatest")).to_be_hidden()
    desk.locator("#mcTab-history").click()
    expect(board).to_contain_text("quantos sync --type adr")
    desk.locator("#mcTab-parity").click()
    fill("tsmc_close_twd", 1000)
    fill("tsm_adr", 165)
    fill("fx", 32)
    expect(board.locator(".mc-base")).to_have_text("+5.60%")
    run("NIGHT")
    for key, value in [("night_tx", 20010), ("reference_tx", 20000), ("nasdaq_pct", 0),
                       ("structural_premium_pct", 5.6)]:
        fill(key, value)
    action = desk.locator("#mcPanel-night button")
    result = desk.locator("#mcPanel-night .mc-stats")
    action.click()
    expect(result).to_contain_text("+10.00")
    fill("reference_tx", 18000)
    expect(result).to_be_empty()
    fill("fx", 2)
    action.click()
    expect(result).to_contain_text("—")
    assert board.evaluate("e=>e.clientWidth >= e.scrollWidth")
    desk.locator("#mcClear").click()
    expect(result).to_be_empty()
    expect(desk.locator("#orderCode")).to_have_value("2603")
    run("REV")
    expect(desk.locator("#pitSymbolBadge")).to_have_text("2603.TW")


def test_adr_plot_navigation_export_and_rejected_data(desk, tmp_path):
    import csv
    rows = [dict(date="2026-12-17", adr_usd=165, usdtwd_rate=32, tw_close=1000, premium_pct=5.6,
                 sample_size=0, mean=None, std=None, z_score=None, lower_2std=None, upper_2std=None)]
    rows.append(dict(rows[0], date="2026-12-18", adr_usd=168, premium_pct=7.52, sample_size=1))
    data = dict(status="success", stock_reference={"date": "2026-12-18", "price": 1000}, history=rows)
    desk.route("**/macro_arbitrage", lambda r: r.fulfill(json=data))
    open_desk(desk)
    desk.locator("#btnTabArb").click()
    expect(desk.locator("#mcLatest")).to_be_visible()
    desk.locator("#mcTab-history").click()
    view = desk.locator("#mcPanel-history")
    expect(view.locator("svg")).to_be_visible()
    desk.locator("#mcDay").press("Home")
    expect(view).to_contain_text("2026-12-17")
    with desk.expect_download() as pending:
        desk.locator("#mcExport").click()
    pending.value.save_as(tmp_path / "adr.csv")
    with (tmp_path / "adr.csv").open(encoding="utf-8", newline="") as f:
        saved = list(csv.DictReader(f))
    assert [r["premium_pct"] for r in saved] == ["5.6", "7.52"]
    assert saved[0]["z_score"] == ""
    desk.locator("#mcCopy").click()
    expect(desk.locator("#mc-tsm_adr")).to_have_value("165")
    rows[1]["premium_pct"] = 72.5
    desk.locator("#btnTabArb").click()
    expect(desk.locator("#mcLatest")).to_be_hidden()
    desk.locator("#mcTab-history").click()
    expect(view.locator("svg")).to_have_count(0)
    expect(view).to_contain_text("quantos sync --type adr")


@pytest.mark.parametrize("lang,width", [("zh-TW", 390), ("en", 320)])
def test_tx_curve_compares_both_spreads_without_changing_the_equity(desk, tmp_path, lang, width):
    import csv

    desk.set_viewport_size({"width": width, "height": 928})
    desk.goto(f"/terminal?lang={lang}&symbol=2603")
    expect(desk.locator("#pitSymbolBadge")).to_have_text("2603.TW")
    bar = desk.locator("#cmdInput")
    bar.fill("TXF")
    bar.press("Enter")
    pane = desk.locator("#mcPanel-contracts")
    expect(pane).to_be_visible()
    expect(desk.locator("#mcTxQuote")).to_contain_text("+246.98", timeout=15_000)
    expect(desk.locator("#pitSymbolBadge")).to_have_text("TX")
    expect(desk.locator("#orderCode")).to_have_value("2603")
    assert pane.evaluate("p=>p.clientWidth===p.scrollWidth")
    expect(pane.locator(".mc-contracts button")).to_have_count(6)
    desk.locator("#mcTx-last").click()
    expect(desk.locator("#mcTxQuote")).to_contain_text("+265.98")
    expect(pane).to_contain_text("38,162")
    desk.locator("#mcTx-202712").click()
    expect(pane).to_contain_text("2027-12-15")
    expect(desk.locator("#mcTxQuote")).to_contain_text("—")
    desk.locator("#mcTx-settlement").click()
    expect(desk.locator("#mcTxQuote")).to_contain_text("+1,165.98")
    with desk.expect_download() as event:
        desk.locator("#mcTxCsv").click()
    assert event.value.suggested_filename == "TX-2026-12-24.csv"
    path = tmp_path / "export.csv"
    event.value.save_as(path)
    with path.open(encoding="utf-8", newline="") as stream:
        exported = list(csv.DictReader(stream))
    assert len(exported) == 6 and exported[0]["basis_settle"] == "246.98"
    assert exported[0]["basis_last"] == "265.98" and exported[-1]["basis_last"] == ""
    desk.locator("#mcTab-parity").click()
    expect(desk.locator("#pitSymbolBadge")).to_have_text("2330.TW")
    bar.fill("DERIV")
    bar.press("Enter")
    expect(desk.locator("#pitSymbolBadge")).to_have_text("TXO")
    expect(desk.locator("#orderCode")).to_have_value("2603")


def test_wrong_tx_basis_clears_the_display_and_export(desk):
    open_desk(desk)
    bar = desk.locator("#cmdInput")
    bar.fill("TX")
    bar.press("Enter")
    expect(desk.locator("#mcTxQuote")).to_contain_text("+246.98", timeout=15_000)

    def bad_spread(route):
        data = route.fetch().json()
        data["tx_curve"]["contracts"][0]["basis"] += 1
        route.fulfill(json=data)

    desk.route("**/macro_arbitrage", bad_spread)
    bar.fill("TXF")
    bar.press("Enter")
    expect(desk.locator("#mcPanel-contracts")).to_contain_text("quantos sync --type tx")
    expect(desk.locator("#mcTxQuote")).to_have_count(0)
    expect(desk.locator("#mcTxCsv")).to_have_count(0)


@pytest.mark.parametrize("lang,width", [("en", 1300), ("zh-TW", 320)])
def test_empty_symbol_copy_and_reload_after_import(desk, lang, width):
    desk.set_viewport_size({"width": width, "height": 850})
    desk.add_init_script("""Object.defineProperty(navigator, "clipboard", {value: {
      writeText: async value => { window.lastCopy = value; }
    }});""")
    open_desk(desk, lang)
    missing = dict(
        status="DATA_UNAVAILABLE", available=False, reason="PRICE_HISTORY_UNAVAILABLE", code="2603",
        coverage=dict(code="2603", kind="STOCK", board=".TW", frozen=False, offline=True,
                      import_type="history", minimum_bars=20),
    )
    desk.route("**/chart_data/2603*", lambda route: route.fulfill(json=missing))
    cmd = desk.locator("#cmdInput")
    cmd.fill("2603 GP")
    cmd.press("Enter")
    help_box = desk.locator("#chartReports")
    expect(help_box.locator("code")).to_have_text("quantos sync --type history --codes 2603")
    expect(help_box).not_to_contain_text("SYMBOL_NOT_IDENTIFIED")
    expect(help_box).to_contain_text("Symbol recognized" if lang == "en" else "已確認代號")
    assert help_box.evaluate("e => e.scrollWidth <= e.clientWidth")
    expect(desk.locator("#orderPrice")).to_have_value("")
    expect(desk.locator("#orderMax")).to_be_disabled()
    help_box.get_by_role("button").first.click()
    assert desk.evaluate("window.lastCopy") == "quantos sync --type history --codes 2603"
    desk.unroute("**/chart_data/2603*")
    help_box.get_by_role("button").last.click()
    expect(help_box).to_be_hidden()
    # The chart and simulated ticket share the archived bars through Dec 21.
    # A later Dec 22 closing report cannot become an executable price.
    expect(desk.locator("#chartQuotePrice")).to_have_text("262.00")
    expect(desk.locator("#chartAsOf")).to_have_text("2026-12-21")
    expect(desk.locator("#orderPrice")).to_have_value("262")


def test_chart_disables_empty_overlays_without_losing_user_choices(desk):
    open_desk(desk)
    ma60 = desk.locator("#btnTaMa60")
    ma20 = desk.locator("#btnTaMa20")
    bands = desk.locator("#btnTaBoll")
    chart = desk.locator("#quantChartCanvas")
    expect(ma60).to_have_attribute("aria-pressed", "true")
    ma20.click()
    bands.click()
    payload = desk.request.get("/api/terminal/chart_data/2603?days=58&include_plan=false").json()
    data = payload["daily"]
    data["ma60"] = []
    data["rsi"] = [{"time": "2099-11-01", "value": 80}]
    desk.route("**/chart_data/2603*", lambda r: r.fulfill(json=payload))
    cmd = desk.locator("#cmdInput")
    cmd.fill("2603 GP")
    cmd.press("Enter")
    expect(desk.locator("#chartQuotePrice")).to_have_text("262.00")
    expect(ma60).to_be_disabled()
    expect(ma60).to_have_attribute("aria-pressed", "false")
    expect(ma20).to_be_enabled()
    expect(ma20).to_have_attribute("aria-pressed", "false")
    expect(desk.locator("#btnTaRsi")).to_be_disabled()
    expect(bands).to_have_attribute("aria-pressed", "true")
    chart.hover(position={"x": chart.bounding_box()["width"] - 66, "y": 42})
    hud = desk.locator("#chartHudInfo")
    latest = data["bollinger"][-1]
    expect(hud).to_contain_text(f"BOLL {latest['lower']:.2f} – {latest['upper']:.2f}")
    expect(hud).to_contain_text(f"MA5 {data['ma5'][-1]['value']:.2f}")
    expect(hud).not_to_contain_text("MA60")
    cmd.fill("2330 GP")
    cmd.press("Enter")
    expect(ma60).to_be_enabled()
    expect(ma60).to_have_attribute("aria-pressed", "true")
    expect(ma20).to_have_attribute("aria-pressed", "false")
