"""Exercise the actual four-tile desk, data responses, and downloadable assets."""
import re
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect
import pytest


ACTIVE = re.compile(r"\bactive\b")
PANELS = {
    2: ("Whales", "Chip", "Tdcc", "Margin", "Cost", "L2", "Map", "Chain", "Vpin", "Disp", "Odd"),
    3: ("Rev", "Des", "Fa", "Arb", "Deriv", "Cb", "Anr", "Mops"),
    4: ("Port", "Ems", "Attr", "Barra", "Dsr", "StatArb", "EtfArb"),
}


def open_desk(desk, lang="en"):
    desk.goto(f"/terminal?symbol=2330&lang={lang}")
    expect(desk.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    expect(desk.locator("#chartQuotePrice")).to_contain_text(re.compile("2,?195"), timeout=15000)


def activate(desk, key, target=None):
    tab = desk.locator("#btnTab" + key)
    tab.click()
    expect(tab).to_have_class(ACTIVE)
    expect(desk.locator(target or f"#panel{key}View")).to_be_visible()


def test_all_research_panels_switch_and_clear_previous_selection(desk):
    sockets = []
    desk.on("websocket", lambda ws: sockets.append(ws.url))
    open_desk(desk)
    for tile, panels in PANELS.items():
        for key in panels:
            activate(desk, key)
            if key == "L2":
                expect(desk.locator("#l2StreamStatusBadge")).to_contain_text("not included in this snapshot")
                expect(desk.locator("#panelL2View .dom-row")).to_have_count(0)
                expect(desk.locator("#l2OfiBadge")).to_have_text("--")
                expect(desk.locator("#chartQuotePrice")).to_contain_text(re.compile("2,?195"))
            expect(desk.locator(f"#tile{tile} [id^='btnTab'].active")).to_have_count(1)
            expect(desk.locator(f"#tile{tile} [id^='panel'][id$='View']:visible")).to_have_count(1)
    for n in range(1, 5):
        desk.keyboard.press(f"F{n}")
        expect(desk.locator(f"#tile{n}")).to_have_class(re.compile("maximized"))
        desk.keyboard.press("Escape")
        expect(desk.locator(f"#tile{n}")).not_to_have_class(re.compile("maximized"))
    assert not [url for url in sockets if "/stream/mbo" in url]


def test_daily_chart_anchors_and_indicators(desk):
    open_desk(desk)
    activate(desk, "Candle", "#chartContainer")
    canvas = desk.locator("#quantChartCanvas")
    expect(canvas).to_be_visible()
    # A blank canvas has only one pixel value.
    assert canvas.evaluate("""c => {
      const rgba = c.getContext("2d").getImageData(0, 0, c.width, c.height);
      return new Set(new Uint32Array(rgba.data.buffer)).size;
    }""") > 20
    for name in ("Ma5", "Ma20", "Ma60", "Boll", "Rsi"):
        button = desk.locator("#btnTa" + name)
        before = button.get_attribute("class")
        button.click()
        expect(button).not_to_have_class(before)
        button.click()
        expect(button).to_have_class(before)
    status = desk.locator("#avwapStatus")
    field = desk.locator("#avwapCustomDate")
    before = canvas.evaluate("c => c.toDataURL()")
    for name, requested, actual in (("AvwapYtd", "2026-01-01", "2026-01-02"),
                                    ("AvwapEarn", "2026-11-14", "2026-11-16")):
        activate(desk, name, "#chartContainer")
        expect(status).to_have_attribute("data-anchor", actual)
        expect(status).to_contain_text(actual)
        expect(field).to_have_value(requested)
        pixels = canvas.evaluate("c => c.toDataURL()")
        assert before != pixels
        before = pixels
    field.fill("2027-01-01")
    desk.locator("#btnCustomAnchor").click()
    expect(status).to_have_attribute("data-state", "unavailable")
    expect(status).to_contain_text("Outside price history")
    assert status.get_attribute("data-value") is None
    assert before != canvas.evaluate("c => c.toDataURL()")
    activate(desk, "Footprint", "#chartContainer")
    activate(desk, "Heatmap", "#heatmapContainer")
    expect(desk.locator("#heatmapCanvas")).to_be_visible()
    activate(desk, "Grid", "#gridContainer")
    expect(desk.locator("#gridContainer canvas")).to_have_count(4)
    activate(desk, "Candle", "#chartContainer")


def test_2k_png_download_offline_html_and_failed_refresh(desk, tmp_path):
    open_desk(desk)
    with desk.expect_response("**/api/terminal/chart/2330?*format=png*", timeout=60000) as rendered:
        activate(desk, "Chart2k", "#chart2kContainer")
    response = rendered.value
    assert response.ok and "lang=en" in response.url and "&generation=" in response.url
    assert response.headers["content-type"] == "image/png"
    image = desk.locator("#chart2kImg")
    expect(image).to_be_visible()
    assert image.evaluate("async img => {await img.decode();return img.naturalWidth;}") >= 2000
    image.click()
    expect(desk.locator("#chart2kLightboxTitle")).to_contain_text("2330")
    desk.locator("#chart2kLightbox button[onclick^='close2kLightbox']").click()
    expect(desk.locator("#chart2kLightbox")).to_be_hidden()
    download = desk.locator("#btnDownload2kPng")
    with desk.expect_download() as save:
        download.click()
    assert save.value.suggested_filename == "2330_120d_nexus_quantos_2k.png"
    save.value.save_as(tmp_path / "chart.png")
    png = (tmp_path / "chart.png").read_bytes()
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert png == desk.request.get(response.url).body()

    # A failed refresh must not export the previous file with a new title or timeframe.
    path = "**/api/terminal/chart/2330?*days=90*format=meta*"
    desk.route(path, lambda route: route.fulfill(json={"available": False, "reason": "NO_MARKET_DATA"}))
    desk.locator("#chart2kDaysSelect").select_option("90")
    notice = desk.locator("#chart2kStatusBox")
    expect(notice).to_have_attribute("title", "NO_MARKET_DATA")
    expect(notice).to_contain_text("Sync price history")
    expect(notice.locator("a")).to_have_attribute("href", "/market?symbol=2330&lang=en")
    expect(download).to_be_disabled()
    expect(desk.locator("#btnOpen2k")).to_be_disabled()
    expect(image).to_be_hidden()
    assert image.get_attribute("src") is None
    desk.unroute(path)
    desk.locator("#btn2kTrackHtml").click()
    chart = desk.frame_locator("#chart2kIframe")
    expect(chart.locator("#overlay-canvas")).to_be_visible(timeout=60000)
    chart.locator("#btnDetails").click()
    details = chart.locator("#chartDetails")
    expect(details).to_be_visible()
    close = details.get_by_role("button", name="Close")
    expect(close).to_be_focused()
    close.press("Enter")
    expect(details).to_be_hidden()
    expect(chart.locator("#btnDetails")).to_be_focused()
    expect(desk.locator("#chart2kMetaBadge")).to_contain_text("90D")
    expect(download).to_be_enabled()


@pytest.mark.parametrize("lang,width", [("en", 1440), ("zh-TW", 390)])
def test_revenue_and_odd_lots_respect_snapshot_coverage(desk, lang, width):
    desk.set_viewport_size({"width": width, "height": 930})
    open_desk(desk, lang)
    if width < 1024:
        desk.locator('.desk-nav [data-tile="tile3"]').click()
    expect(desk.locator("#revTableBody")).to_contain_text("561,906.54")
    expect(desk.locator("#revTableBody tr")).to_have_count(1)
    expect(desk.locator("#revTableBody td").nth(4)).to_have_text("--")
    activate(desk, "Fa")
    expect(desk.locator("#faQuarterBadge")).to_contain_text("2026Q3")
    expect(desk.locator("#faPitEps")).to_have_text("78.75")
    expect(desk.locator("#faAnnualEps")).to_have_text("105.00")
    expect(desk.locator("#faTtmEps")).to_have_text("--")
    expect(desk.locator("#faClose")).to_contain_text("2145.00")
    expect(desk.locator("#faNote")).to_contain_text("2026-12-22")
    expect(desk.locator("#riverTableBody tr")).to_have_count(5)
    if lang == "en":
        expect(desk.locator("#panelFaView")).not_to_contain_text(re.compile(r"[\u3400-\u9fff]"))
    cutoff = desk.locator("#faAsOf")
    cutoff.fill("2026-11-13")
    expect(desk.locator("#faNote")).to_contain_text("2026-11-13")
    for field in ("faPitEps", "faAnnualEps", "faFairValue", "faQuarterBadge", "faPe"):
        expect(desk.locator("#" + field)).to_have_text("--")
    expect(desk.locator("#riverTableBody tr")).to_have_count(1)
    cutoff.fill("2026-11-14")
    expect(desk.locator("#faQuarterBadge")).to_contain_text("2026Q3")
    expect(desk.locator("#faFairValue")).to_have_text("--")
    cutoff.fill("2015-01-01")
    expect(desk.locator('#panelFaView .panel-unavailable')).to_be_visible()
    desk.locator("#faLatest").click()
    expect(cutoff).to_have_value("")
    expect(desk.locator("#faNote")).to_contain_text("2026-12-22")
    expect(desk.locator("#faFairValue")).not_to_have_text("--")
    expect(desk.locator('#panelFaView .panel-unavailable')).to_have_count(0)
    activate(desk, "Anr")
    expect(desk.locator("#anrNarrativeBox")).to_contain_text("561,906.54")
    expect(desk.locator("#anrRatingText")).to_have_text("—")
    expect(desk.locator("#anrRatingBadge")).not_to_have_text(re.compile("BUY|BEAT"))
    if width < 1024:
        desk.locator('.desk-nav [data-tile="tile2"]').click()
    activate(desk, "Odd")
    expect(desk.locator("#oddRadarTableBody tr")).to_have_count(8)
    expect(desk.locator("#oddRadarTableBody")).to_contain_text("3035")
    expect(desk.locator("#oddArbSignalBadge")).to_have_text("ODD_PRICE_UNAVAILABLE")
    expect(desk.locator("#panelOddView")).not_to_contain_text(re.compile("null|undefined|NaN"))
    desk.locator("#oddBoardInput").fill("100")
    desk.locator("#oddQuoteInput").fill("101")
    desk.locator("#oddCompare button[type=submit]").click()
    expect(desk.locator("#oddArbSignalBadge")).to_have_text("ODD_PREMIUM_BUY_LOT_SELL_ODD")
    expect(desk.locator("#oddNetProfitVal")).to_contain_text("616.80")
    desk.locator("#oddRefresh").click()
    expect(desk.locator("#oddArbSignalBadge")).to_have_text("ODD_PRICE_UNAVAILABLE")
    expect(desk.locator("#oddQuoteInput")).to_have_value("")


def test_context_menu_targets_clicked_stock_and_reports_blocked_clipboard(desk):
    desk.add_init_script("""Object.defineProperty(navigator, "clipboard", {value: {
      writeText: async value => {
        if (value.includes("BDP")) throw new DOMException("Denied", "NotAllowedError");
        window.lastCopy = value;
      }
    }});""")
    open_desk(desk)
    ticker = desk.locator("#portWeightsTableBody .bbg-ticker-link").filter(has_text="2603")
    ticker.click(button="right")
    expect(desk.locator("#ctxMenuSymbolBadge")).to_have_text("2603.TW")
    desk.locator("#bbgContextMenu [onclick*='COPY_CODE']").click()
    expect(desk.locator("#bbgToast")).to_contain_text("Copied symbol 2603")
    assert desk.evaluate("window.lastCopy") == "2603"
    ticker.click(button="right")
    desk.locator("#bbgContextMenu [onclick*='COPY_BDP']").click()
    expect(desk.locator("#bbgToast")).to_contain_text("Clipboard unavailable")
    expect(desk.locator("#bbgToast")).to_contain_text('=BDP("2603.TW", "PX_LAST")')
    assert desk.evaluate("window.lastCopy") == "2603"
    ticker.click(button="right")
    desk.locator("#bbgContextMenu [onclick*='MOPS']").click()
    expect(desk.locator("#panelMopsView")).to_be_visible()
    expect(desk.locator("#pitSymbolBadge")).to_have_text("2603.TW")
    expect(desk.locator("#orderCode")).to_have_value("2603")


def test_secondary_window_preserves_channel_locale_and_follows_symbols(desk):
    open_desk(desk)
    with desk.expect_popup() as event:
        desk.locator("#tile2 button[onclick^='popoutCurrentTile']").click()
    satellite = event.value
    expect(satellite.locator("body")).to_have_class(re.compile("satellite-popout-active"))
    params = parse_qs(urlsplit(satellite.url).query)
    assert params == {"popout": ["tile2"], "symbol": ["2330"], "channel": ["GREEN"], "lang": ["en"]}
    expect(satellite.locator("#tile2")).to_be_visible()
    expect(satellite.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    expect(satellite.locator("#tile1")).to_be_hidden()
    cmd = desk.locator("#cmdInput")
    cmd.fill("2454 GP")
    cmd.press("Enter")
    expect(satellite.locator("#chipSymbolBadge")).to_have_text("2454.TW")
    satellite.close()


@pytest.mark.parametrize("lang,width", [("en", 1440), ("zh-TW", 320)])
def test_basis_is_manual_only_and_editing_invalidates_prior_result(desk, lang, width):
    desk.set_viewport_size({"width": width, "height": 960})
    open_desk(desk, lang)
    if width < 1024:
        desk.locator('.desk-nav [data-tile="tile4"]').click()
    activate(desk, "EtfArb")
    form = desk.locator("#etfScenario")
    expect(desk.locator("#etfTableBody tr")).to_have_count(5)
    expect(desk.locator("#etfTableBody tr").first).to_contain_text("90.00")
    expect(desk.locator("#etfTableBody tr").first).to_contain_text("2026-12-18")
    expect(desk.locator("#etfTableBody tr").last).to_contain_text("—")
    expect(desk.locator("#basisFuture")).to_have_value("")
    expect(desk.locator("#etfBasisValue")).to_have_text("—")
    desk.locator("#basisSpot").fill("20000")
    desk.locator("#basisFuture").fill("20050")
    with desk.expect_response("**/api/terminal/statarb/etf_arbitrage_bands") as response:
        form.locator("[type=submit]").click()
    assert response.value.json()["scenario_only"] is True
    expect(desk.locator("#etfBasisValue")).to_have_text("50.00")
    expect(desk.locator("#etfCostSummary")).to_be_visible()
    expect(desk.locator("#etfCostSummary")).not_to_contain_text(re.compile("NaN|undefined|null"))
    desk.locator("#basisFuture").fill("20100")
    expect(desk.locator("#etfBasisValue")).to_have_text("—")
    expect(desk.locator("#etfCostSummary")).to_be_hidden()
    desk.locator("#basisDividends").fill("20000")
    form.locator("[type=submit]").click()
    expect(desk.locator("#etfAlertBanner")).to_contain_text("below" if lang == "en" else "須低於")
    form.locator("[type=reset]").click()
    expect(desk.locator("#basisFuture")).to_have_value("")
    expect(desk.locator("#etfBasisValue")).to_have_text("—")
    assert desk.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("lang,width", [("en", 320), ("zh-TW", 1440)])
def test_ranked_flows_reconcile_with_details_without_making_ownership_claims(desk, lang, width):
    desk.set_viewport_size({"width": width, "height": 960})
    open_desk(desk, lang)
    if width < 1024:
        desk.locator('.desk-nav [data-tile="tile2"]').click()
    expect(desk.locator("#whalesVerdictBanner")).to_contain_text("2026-12-18")
    expect(desk.locator("#whalesVerdictBanner")).to_contain_text("30")
    expect(desk.locator("#whalesSignalPills")).to_contain_text("2026-12-21")
    expect(desk.locator("#whalesTdccRatio")).to_have_text("84.08%")
    expect(desk.locator("#whales1wDiff")).to_have_text("No prior period" if lang == "en" else "缺少前期比較")
    expect(desk.locator("#whalesNetLots")).to_have_text("+2,550")
    expect(desk.locator("#whalesPairStatus")).to_contain_text("Correlation unavailable" if lang == "en" else "無法比較相關性")
    expect(desk.locator("#whalesLeaders .flows-row")).to_have_count(5)
    expect(desk.locator("#whalesLeaders")).to_contain_text("+4,219")
    assert not re.search("AAA|假外資|聯盟|無風險", desk.locator("#panelWhalesView").text_content())
    for key, expected in [
        ("Playbook", "20,823 − 18,273 = +2,550"),
        ("Winners", "Pending 30" if lang == "en" else "待觀察 30"),
        ("Gba", "+77"),
        ("Cb", "No local convertible bond quotes" if lang == "en" else "本地缺少可轉債報價"),
        ("Syn", "+4,219"),
    ]:
        btn = desk.locator("#btnWhalesDeck" + key)
        btn.click()
        expect(btn).to_have_attribute("aria-pressed", "true")
        expect(desk.locator("#deckWhales" + key)).to_contain_text(expected)
        expect(desk.locator(".flows-tabs [aria-pressed=true]")).to_have_count(1)
        assert desk.locator("#panelWhalesView").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    expect(desk.locator("#whalesWeightedClose")).to_contain_text("2,125.00")
    activate(desk, "Chip")
    expect(desk.locator("#chipHudBreadth")).to_have_text("+2,550")
    expect(desk.locator("#chipHudGrade")).to_have_text("75%")
    expect(desk.locator("#chipHudScore")).to_have_text("—")
    expect(desk.locator("#chipMatchText")).to_contain_text("2/5")
    rows = desk.locator("#chipTableBody tr")
    expect(rows).to_have_count(15)
    totals = [
        sum(int(v.replace(",", "")) for v in rows.locator(f"td:nth-child({col})").all_text_contents())
        for col in (3, 5)
    ]
    assert totals == [20823, -18273]
    first = rows.first.locator("details").first
    first.locator("summary").click()
    expect(first).to_contain_text("6,150")
    expect(first).to_contain_text("1,931")
    assert desk.locator("#panelChipView").evaluate("el => el.scrollWidth <= el.clientWidth + 1")


@pytest.mark.parametrize("lang,width", [("zh-TW", 320), ("en", 1440)])
def test_price_distribution_windows_are_independent_and_dated(desk, lang, width):
    desk.set_viewport_size({"width": width, "height": 850})
    open_desk(desk, lang)
    if width < 1024:
        desk.locator('.desk-nav [data-tile="tile2"]').click()
    activate(desk, "Cost")
    for period, portion, average in [
        ("120", "23.3%", "2,315.26"), ("20", "71.3%", "2,150.93"),
        ("60", "40.9%", "2,257.58"), ("120", "23.3%", "2,315.26"),
    ]:
        if desk.locator("#costWindow").input_value() != period:
            desk.locator("#costWindow").select_option(period)
        expect(desk.locator("#costWinnerRatioTxt")).to_have_text(portion)
        expect(desk.locator("#costAvgHolderCost")).to_have_text(average)
        expect(desk.locator("#costDecayedVwap")).to_have_text("2,168.12")
        expect(desk.locator("#costTdccBase")).to_contain_text("25,932,364")
        expect(desk.locator("#costTdccBase")).to_contain_text("2026-12-18")
        expect(desk.locator("#costMatchedReports")).to_contain_text("2026-12-18 → 2026-12-21")
        expect(desk.locator("#costGroups")).to_contain_text("2,155.66")
        expect(desk.locator("#costWindowDates")).to_contain_text("2026-12-21")
        expect(desk.locator("#costDistribution span")).to_have_count(2)
        assert desk.locator("#panelCostView").evaluate("el => el.scrollWidth <= el.clientWidth + 1")


@pytest.mark.parametrize("lang,width", [("zh-TW", 320), ("en", 1440)])
def test_disposal_terms_volume_and_list_provenance(desk, lang, width):
    desk.set_viewport_size({"width": width, "height": 850})
    open_desk(desk, lang)
    if width < 1024:
        desk.locator('.desk-nav [data-tile="tile2"]').click()
    activate(desk, "Disp")
    panel = desk.locator("#panelDispView")
    expect(desk.locator("#dispTitle")).to_have_text("2330 · 2026-12-22")
    expect(desk.locator("#dispLevelBadge")).to_have_text("Status unverified" if lang == "en" else "狀態未核實")
    expect(desk.locator("#dispSummary")).to_contain_text("Partial list" if lang == "en" else "部分清單")
    expect(panel.locator("th").nth(1)).to_have_text("Market" if lang == "en" else "市場")
    expect(desk.locator("#dispPriceDate")).to_contain_text("2026-12-21")
    expect(desk.locator(".disp-notice")).to_have_count(4)
    expect(desk.locator("#dispShare")).to_contain_text("0.026%")
    for raw in ("", "0", "2.5", "-42"):
        desk.locator("#dispLots").fill(raw)
        expect(desk.locator("#dispShare")).to_contain_text("whole number" if lang == "en" else "正整數")
    desk.locator("#dispLots").fill("100")
    expect(desk.locator("#dispShare")).to_contain_text("0.258%")
    toggle = desk.locator(".disp-notice").first
    toggle.press("Enter")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(desk.locator(".disp-source:visible")).to_have_count(1)
    assert panel.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    desk.locator("#cmdInput").fill("2454 DISP")
    desk.locator("#cmdInput").press("Enter")
    expect(desk.locator("#dispTitle")).to_have_text("2454 · 2026-12-22")
    expect(desk.locator(".disp-source:visible")).to_have_count(0)
    expect(desk.locator("#dispShare")).to_contain_text("0.928%")


@pytest.mark.parametrize("lang,width", [("zh-TW", 1440), ("en", 320)])
def test_margin_balances_are_dated_and_editable_loan_is_isolated(desk, lang, width):
    desk.set_viewport_size({"width": width, "height": 900})
    open_desk(desk, lang)
    if width < 1024:
        desk.locator('.desk-nav [data-tile="tile2"]').click()
    activate(desk, "Margin")
    expect(desk.locator("#marginAsOf")).to_contain_text("2026-12-22")
    expect(desk.locator("#marginPriceDate")).to_contain_text("2026-12-21")
    expect(desk.locator("#marginAlignment")).to_contain_text("different dates" if lang == "en" else "日期不同")
    expect(desk.locator("#marginBalanceLots")).to_have_text("27,968")
    expect(desk.locator("#marginDiff")).to_have_text("+555")
    expect(desk.locator("#marginShortLots")).to_have_text("24")
    expect(desk.locator("#marginShortRatio")).to_have_text("0.09%")
    for key in ("Diff3", "Diff5", "ShortDiff5", "SblLots", "SblLimit"):
        expect(desk.locator("#margin" + key)).to_have_text("—")
    expect(desk.locator("#marginNoteBox")).to_contain_text("SBL statement unavailable" if lang == "en" else "缺少可核對")
    expect(desk.locator("#marginAvgPeriod")).to_contain_text("241")
    expect(desk.locator("#marginAvgCost")).to_have_text("2,171.02")
    ratio = desk.locator("#marginLoanRatio")
    for choice, mmr, px in [("", "168.5%", "1,693.39"), ("0.4", "252.8%", "1,128.93"),
                            ("0.6", "168.5%", "1,693.39"), ("0.5", "202.2%", "1,411.16")]:
        ratio.select_option(choice)
        expect(desk.locator("#marginMmrBadge")).to_have_text(mmr)
        expect(desk.locator("#marginPrice130")).to_have_text(px)
    assert desk.locator("#panelMarginView").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    desk.locator("#cmdInput").fill("2454 MARGIN")
    desk.locator("#cmdInput").press("Enter")
    expect(desk.locator("#marginAsOf")).to_contain_text("2454")
    expect(desk.locator("#marginBalanceLots")).to_have_text("10,569")
    expect(ratio).to_have_value("")
    expect(desk.locator("#marginMmrBadge")).to_have_text("196.5%")


@pytest.mark.parametrize("lang,width", [("en", 320), ("zh-TW", 1440)])
def test_chip_desk_separates_the_report_after_the_last_daily_bar(desk, lang, width):
    desk.set_viewport_size({"width": width, "height": 930})
    open_desk(desk, lang)
    if width < 1024:
        desk.locator('.desk-nav [data-tile="tile2"]').click()
    activate(desk, "Chip")
    reports = desk.locator("#chipReports")
    expect(reports).to_contain_text("2026-12-21")
    expect(reports).to_contain_text("+8,944.482")
    expect(reports).to_contain_text("2026-12-22")
    expect(reports).to_contain_text("-5,481.602")
    expect(reports).to_contain_text("unscored" if lang == "en" else "未計分")
    expect(desk.locator("#chipMatchText")).to_contain_text("2/5")
    expect(desk.locator("#chipHudScore")).to_have_text("—")
    expect(desk.locator("#chipStatusBanner")).to_contain_text(
        "15 buyers / 15 sellers" if lang == "en" else "買方 15 家 ／ 賣方 15 家")
    rankings = desk.locator("#chipTableBody tr")
    expect(rankings).to_have_count(15)
    expect(rankings.first.locator("td").last).to_have_text("-8,713")
    expect(desk.locator("#chipHudBreadth")).to_have_text("+2,550")
    assert reports.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    command = desk.locator("#cmdInput")
    command.fill("2454 CHIP")
    command.press("Enter")
    expect(desk.locator("#chipSymbolBadge")).to_have_text("2454.TW")
    expect(reports).to_contain_text("+2,306.011")
    expect(reports).to_contain_text("+188.507")
    expect(reports).not_to_contain_text("8,944.482")
    expect(reports).not_to_contain_text("5,481.602")
    desk.route("**/api/terminal/chip_details/2330*", lambda route: route.fulfill(
        json={"available": False, "reason": "DATA_UNAVAILABLE"}))
    command.fill("2330 CHIP")
    command.press("Enter")
    expect(desk.locator("#panelChipView")).to_have_attribute("data-panel-state", "unavailable")
    expect(reports).not_to_contain_text("2,306.011")
    expect(reports).not_to_contain_text("188.507")


@pytest.mark.parametrize("lang,width", [("en", 320), ("zh-TW", 1024)])
def test_tdcc_single_report_never_supplies_prior_week_or_other_holders(desk, lang, width):
    desk.set_viewport_size({"width": width, "height": 930})
    open_desk(desk, lang)
    if width < 1024:
        desk.locator('.desk-nav [data-tile="tile2"]').click()
    activate(desk, "Tdcc")
    expect(desk.locator("#tdccRegimeBadge")).to_have_text("TDCC · 2330 · 2026-12-18")
    expect(desk.locator("#tdccPeopleChange")).to_have_text("—")
    expect(desk.locator("#tdccHolders")).to_have_text("3,397,562")
    expect(desk.locator("#tdccWhaleRatio")).to_have_text("84.08%")
    expect(desk.locator("#tdccLargeMeter")).to_have_attribute("value", "84.08")
    expect(desk.locator("#tdccDetails")).to_be_hidden()
    expect(desk.locator("#tdccTableBody tr")).to_have_count(1)
    assert desk.locator("#tdccTableBody td").all_text_contents() == [
        "2026-12-18", "84.08", "86.81", "6.42", "—", "—",
    ]
    assert desk.locator("#panelTdccView").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    desk.route("**/api/terminal/tdcc_history/2454*", lambda route: route.fulfill(
        json={"available": False, "reason": "TDCC_DATA_UNAVAILABLE"}))
    desk.locator("#cmdInput").fill("2454 TDCC")
    desk.locator("#cmdInput").press("Enter")
    expect(desk.locator("#panelTdccView")).to_have_attribute("data-panel-state", "unavailable")
    expect(desk.locator("#tdccLargeMeter")).to_be_hidden()
    expect(desk.locator("#panelTdccView")).not_to_contain_text("3,397,562")
    expect(desk.locator("#panelTdccView")).not_to_contain_text("84.08")


@pytest.mark.parametrize("width,lang", [(390, "zh-TW"), (1440, "en")])
def test_single_session_anchor_is_visible_and_an_old_response_cannot_replace_it(desk, width, lang):
    desk.set_viewport_size({"width": width, "height": 930})
    open_desk(desk, lang)
    url = "**/api/terminal/calc_avwap"
    delayed = []
    desk.route(url, lambda route: delayed.append(route), times=1)
    with desk.expect_request(url):
        activate(desk, "AvwapYtd", "#chartContainer")
    label = desk.locator("#avwapStatus")
    expect(label).to_have_attribute("data-state", "loading")
    desk.locator("#avwapCustomDate").fill("2026-12-21")
    desk.locator("#btnCustomAnchor").click()
    expect(label).to_have_attribute("data-anchor", "2026-12-21")
    # The final observation must leave a cyan marker even when a polyline has no segments.
    canvas = desk.locator("#quantChartCanvas")
    assert canvas.evaluate("""c => {
        const pixels = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        return pixels.some((v,i) => i%4===0 && v===165 && pixels[i+1]===243 && pixels[i+2]===252);
    }""")
    with desk.expect_response(url):
        delayed[0].continue_()
    desk.locator("#btnTaMa5").click()
    expect(label).to_have_attribute("data-anchor", "2026-12-21")
    activate(desk, "Candle", "#chartContainer")
    expect(label).to_be_hidden()


@pytest.mark.parametrize("lang,width", [("en", 1440), ("zh-TW", 390)])
def test_volume_inspector_keyboard_download_and_failed_refresh(desk, tmp_path, lang, width):
    import csv
    from collections import defaultdict

    from scripts.seed_demo_snapshot import SRC_SNAP_DIR

    with (SRC_SNAP_DIR / "price_cache" / "2330.csv").open(encoding="utf-8-sig") as f:
        source = {r["date"]: r for r in csv.DictReader(f) if float(r["volume"]) > 0}

    with (SRC_SNAP_DIR.parent / "demo_twse_shares.csv").open(encoding="utf-8-sig") as f:
        shares = {r["date"]: r["shares"] for r in csv.DictReader(f) if r["symbol"] == "2330"}
    assert shares.keys() == source.keys()
    for day, row in source.items():
        row["volume"] = shares[day]

    desk.set_viewport_size({"width": width, "height": 860})
    open_desk(desk, lang)
    for key, panel, origin, name, lookback in [
        ("Footprint", "#footprintView", "footprint", "daily", 10),
        ("Heatmap", "#heatmapContainer", "liquidity_heatmap", "distribution", 50),
    ]:
        activate(desk, key, panel)
        root = desk.locator(panel)
        readout = root.locator(".vp-readout")
        dates = list(source)[-lookback:]
        expect(readout).to_have_attribute("data-date", dates[-1])
        assert root.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
        with desk.expect_download() as download:
            root.locator(".vp-download").click()
        filename = download.value.suggested_filename
        assert filename == f"2330_{name}_{dates[-1]}.csv"
        download.value.save_as(tmp_path / filename)
        with (tmp_path / filename).open(encoding="utf-8-sig") as f:
            exported = list(csv.DictReader(f))
        assert list(dict.fromkeys(row["date"] for row in exported)) == dates
        if key == "Footprint":
            assert len(exported) == 10
            for row in exported:
                actual = source[row["date"]]
                assert float(row["volume_shares"]) == float(actual["volume"])
                for field in ("open", "high", "low", "close"):
                    assert float(row[field]) == float(actual[field])
            selected = root.locator(".vp-day[aria-pressed=true]")
            selected.press("End")
            expect(readout).to_have_attribute("data-date", dates[0])
            selected.press("ArrowUp")
        else:
            assert len(exported) == 2000
            totals = defaultdict(float)
            for row in exported:
                actual = source[row["date"]]
                assert row["method"] == "uniform_daily_range"
                assert float(row["daily_close"]) == float(actual["close"])
                assert float(row["daily_shares"]) == float(actual["volume"])
                totals[row["date"]] += float(row["estimated_shares"])
            for day, total in totals.items():
                assert total == pytest.approx(float(source[day]["volume"]), abs=0.001)
            canvas = root.locator("#heatmapCanvas")
            canvas.press("Home")
            expect(readout).to_have_attribute("data-date", dates[0])
            canvas.press("ArrowRight")
        expect(readout).to_have_attribute("data-date", dates[1])
        activate(desk, "Candle", "#chartContainer")
        desk.route(f"**/api/terminal/{origin}/2330*", lambda route: route.fulfill(
            json={"status": "DATA_UNAVAILABLE", "reason": "NO_TRADED_BARS"}
        ), times=1)
        activate(desk, key, panel)
        expect(root.locator(".panel-unavailable")).to_contain_text("NO_TRADED_BARS")
        expect(root.locator(".vp-download")).to_have_count(0)
        expect(readout).to_have_count(0)
        activate(desk, "Candle", "#chartContainer")
        activate(desk, key, panel)
        expect(readout).to_have_attribute("data-date", dates[-1])
        expect(root.locator(".panel-unavailable")).to_have_count(0)


def _public_depth(seconds=0, **changes):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    stamp = datetime(2026, 12, 24, 11, 15, seconds, tzinfo=ZoneInfo("Asia/Taipei"))
    values = {
        "code": "2330", "status": "success", "is_live": True, "is_simulated": False,
        "source": "TWSE_MIS_LIVE", "data_quality": "LIVE", "data_date": "2026-12-24",
        "quote_time": stamp.strftime("%H:%M:%S"), "timestamp_ms": int(stamp.timestamp()*1000),
        "current_price": 2120, "total_volume_lots": 13512, "spread_ticks": 1, "microprice": 2116.185,
        "ofi": None, "ofi_intervals": 0, "ofi_basis": "sampled_best_quotes",
        "bids": [{"price": 2115-i*5, "lots": qty, "level": i+1}
                 for i, qty in enumerate([95, 273, 470, 387, 287])],
        "asks": [{"price": 2120+i*5, "lots": qty, "level": i+1}
                 for i, qty in enumerate([306, 188, 487, 503, 492])],
        "recent_trades": [{"time": "11:15:00", "price": 2120, "lots": 1664, "side": None, "direction": None}],
    }
    return {**values, **changes}


@pytest.mark.parametrize("width,lang", [(320, "en"), (1440, "zh-TW")])
def test_depth_selection_only_fills_the_price_and_does_not_replace_chart(desk, width, lang):
    desk.set_viewport_size({"width": width, "height": 860})
    open_desk(desk, lang)
    if width < 1024:
        desk.locator('.desk-nav [data-tile="tile2"]').click()
    activate(desk, "L2")
    expect(desk.locator("#l2Daily")).to_be_visible()
    desk.locator("#l2Daily").click()
    expect(desk.locator("#footprintView")).to_have_attribute("data-symbol", "2330")

    submitted = []
    desk.on("request", lambda req: submitted.append(req.url) if req.method == "POST"
            and ("order" in req.url or "execute" in req.url) else None)
    desk.route("**/api/terminal/orderbook/2330", lambda route: route.fulfill(json=_public_depth()))
    if width < 1024:
        desk.locator('.desk-nav [data-tile="tile2"]').click()
    activate(desk, "L2")
    expect(desk.locator("#panelL2View .dom-row")).to_have_count(10)
    assert desk.locator("#panelL2View").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    expect(desk.locator("#l2PressureBadge")).to_contain_text("43.3%")
    expect(desk.locator("#l2MicropriceBadge")).to_have_text("2,116.185")
    expect(desk.locator("#l2TradesTableBody")).to_contain_text("1,664")
    expect(desk.locator("#l2TradesTableBody td").last).to_have_text("—")
    expect(desk.locator("#l2OfiBadge")).to_have_text("--")
    expect(desk.locator("#l2CvdBadge")).to_have_text("--")
    desk.locator("#l2AsksList button").first.press("Enter")
    expect(desk.locator("#orderPrice")).to_be_visible()
    expect(desk.locator("#orderPrice")).to_have_value("2120.00")
    expect(desk.locator("#chartQuotePrice")).to_have_text(re.compile("2,?195.*"))
    assert not submitted


def test_depth_reconnect_ignores_replay_wrong_stream_old_quotes_and_previous_subscription(desk):
    import json
    # Exercise the browser WebSocket implementation and retain the SSE callback
    # to deliver one final late event after leaving this panel.
    desk.add_init_script("""window.EventSource = class {
      constructor(url) { this.url = url; this.handlers = {}; window.fallbackSource = this; }
      addEventListener(name, cb) { this.handlers[name] = cb; }
      close() { this.closed = true; }
    }""")
    channels = []
    desk.route_web_socket("**/ws/terminal/stream/mbo/2330*", lambda channel: channels.append(channel))
    open_desk(desk)
    activate(desk, "L2")
    expect(desk.locator("#l2StreamStatusBadge")).to_contain_text("not included")
    desk.evaluate("terminalStreamClient.connect('2330')")
    expect(desk.locator("#l2ProtocolBadge")).to_contain_text("WS · MIS")
    socket = channels[0]

    def update(data, **fields):
        socket.send(json.dumps({"type": "l2_update", "symbol": "2330", "data": data, **fields}))

    update(_public_depth(5, ofi=8, ofi_intervals=1))
    expect(desk.locator("#l2OfiBadge")).to_have_text("+8 lots")
    update(_public_depth(2, ofi=3, ofi_intervals=1))
    update(_public_depth(7, ofi=1, ofi_intervals=1), symbol="2603")
    update(_public_depth(8, ofi=2, ofi_intervals=1, is_simulated=True))
    update(_public_depth(9, ofi=4, ofi_intervals=1), trigger="order_event")
    update(_public_depth(6, ofi=0, ofi_intervals=2))
    expect(desk.locator("#l2OfiBadge")).to_have_text("0 lots")
    socket.close()
    expect(desk.locator("#l2ProtocolBadge")).to_contain_text("SSE")
    expect(desk.locator(".dom-row")).to_have_count(0)
    push = "msg => window.fallbackSource.handlers.l2_update({data:JSON.stringify(msg)})"
    desk.evaluate(push, _public_depth(12))
    expect(desk.locator("#l2BidsList button")).to_have_count(5)
    desk.evaluate("window.fallbackSource.onerror()")
    expect(desk.locator(".dom-row")).to_have_count(0)
    activate(desk, "Whales")
    desk.evaluate(push, _public_depth(14))
    expect(desk.locator(".dom-row")).to_have_count(0)
    assert desk.evaluate("window.fallbackSource.closed")


@pytest.mark.parametrize("lang,width", [("en", 320), ("zh-TW", 1440)])
def test_volatility_panel_is_dated_reproducible_and_clears_on_symbol_change(desk, lang, width):
    import csv
    import math
    from statistics import stdev

    desk.set_viewport_size({"width": width, "height": 824})
    open_desk(desk, lang)
    if width < 1024:
        desk.locator('.desk-nav [data-tile="tile2"]').click()
    activate(desk, "Vpin")
    root = desk.locator("#activityPanel")
    expect(root).to_have_attribute("data-symbol", "2330")
    expect(root.locator(".hv-figures strong")).to_have_text(["53.87%", "42.13%", "0.77×"])
    expect(root.locator(".vp-readout")).to_contain_text("28,841,692")
    expect(root.locator(".hv-flow")).to_contain_text("consecutive" if lang == "en" else "連續")
    expect(root).not_to_contain_text("HIGH_TOXICITY")
    expect(root.locator(".hv-volume i")).to_have_count(21)
    slider = root.get_by_role("slider")
    slider.press("Home")
    expect(slider).to_have_attribute("aria-valuetext", re.compile("2026-11-23"))
    expect(root.locator(".vp-readout")).to_have_attribute("data-date", "2026-11-23")
    slider.press("End")
    expect(root.locator(".vp-readout")).to_have_attribute("data-date", "2026-12-21")
    root.locator("summary").press("Enter")
    expect(root.locator("details p")).to_contain_text("√252")
    assert root.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    with desk.expect_download() as save:
        root.locator(".vp-download").click()
    assert save.value.suggested_filename == "2330_volatility_2026-12-21.csv"
    with save.value.path().open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 81 and rows[0]["return_fraction"] == ""
    for n in (20, 60):
        closes = [float(row["close"]) for row in rows[-n-1:]]
        value = stdev(math.log(b / a) for a, b in zip(closes, closes[1:])) * math.sqrt(252)
        assert float(rows[-1][f"volatility_{n}"]) == pytest.approx(value)
    cmd = desk.locator("#cmdInput")
    cmd.fill("0050 HV")
    cmd.press("Enter")
    expect(root).to_have_attribute("data-symbol", "0050")
    expect(root.locator(".vp-readout")).to_have_attribute("data-date", "2026-12-21")
    expect(root).not_to_contain_text("28,841,692")
    desk.route("**/api/terminal/factors/microstructure/2454*", lambda route: route.fulfill(
        json={"status": "DATA_UNAVAILABLE", "reason": "NO_DAILY_OR_BOOK"}))
    cmd.fill("2454 OFI")
    cmd.press("Enter")
    expect(desk.locator("#panelVpinView")).to_have_attribute("data-panel-state", "unavailable")
    expect(root.locator(".vp-download")).to_have_count(0)
    expect(root.locator(".hv-figures")).to_have_count(0)


def test_volatility_panel_distinguishes_zero_flow_and_static_depth(desk):
    open_desk(desk)
    sample = dict(status="success", symbol="2330", daily=None, ofi_data_quality="LIVE",
                  best_bid_lots=90, best_ask_lots=30, top_imbalance=0.5, timestamp_ms=1798082100000,
                  ofi_available=True, ofi_basis="sampled_best_quotes", ofi_unit="lots",
                  latest_ofi=0, cum_ofi=-15, ofi_intervals=3)
    desk.route("**/api/terminal/factors/microstructure/2330*", lambda route: route.fulfill(json=sample))
    activate(desk, "Vpin")
    panel = desk.locator("#activityPanel")
    expect(panel).to_contain_text("Top imbalance +50.00%")
    expect(panel).to_contain_text("Latest OFI 0 lots")
    expect(panel).to_contain_text("Total -15 lots")
    expect(panel.locator(".vp-download")).to_have_count(0)
    activate(desk, "Whales")
    sample.update(ofi_available=False, latest_ofi=None, cum_ofi=None, ofi_intervals=0)
    activate(desk, "Vpin")
    expect(panel).to_contain_text("consecutive")
    expect(panel).not_to_contain_text("-15 lots")
    expect(panel).to_contain_text("Top imbalance +50.00%")
