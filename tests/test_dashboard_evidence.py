"""Historical or denied results may contain observations but no trade ticket."""
import base64
from copy import deepcopy
from io import BytesIO
import json
import re
from types import SimpleNamespace

import pytest

from core.card_publication import CardSnapshot, DASHBOARD, ENRICHED, scan_record
from core.funnel_screener import _dates_ending
from test_scan_handoff import DAY, sample
from tools import build_decision_dashboard as dashboard


def projection(html):
    return json.loads(re.search(r'<script type="application/json" id="dataset">(.*?)</script>', html, re.S)[1])


@pytest.fixture
def desk(monkeypatch, tmp_path):
    dates = _dates_ending(DAY, 61)
    prices = [101 + i % 5 for i in range(len(dates))]
    bars = SimpleNamespace(
        code="2330", board=".TW", latest_date=DAY, latest_close=101., name="Industries",
        closes=prices, opens=prices, highs=[v + 3 for v in prices], lows=[v - 3 for v in prices],
        dates=dates, volumes=[100 + i for i in range(len(dates))],
    )
    row = json.loads(json.dumps(scan_record(sample(), DAY)))
    raw = row["decision_card"]["raw_data"]
    raw["evidence"] = {"scores": {"fundamental": 0, "chips": None}, "as_of": DAY, "observed_weight": .3}
    raw["chart_pattern"] = {"pattern_name": "Break", "points": [[1, 102], [90, 100]], "target": 9999}
    raw["funnel"] = {"as_of": DAY, "inst_5d_lots": -8.5, "momentum_score": 0}
    raw["taifex_macro"] = {"date": DAY, "foreign_tx_net_oi": -42}
    row["portfolio_weight_pct"] = 0
    requests = []
    monkeypatch.setattr(dashboard, "last_closed_session", lambda: DAY)
    monkeypatch.setattr(dashboard.DataProvider, "get_kline", lambda code, days: requests.append(code) or bars)
    monkeypatch.setattr(dashboard.DataProvider, "get_latest_market_date", lambda: DAY)
    monkeypatch.setattr(dashboard.DataProvider, "get_cached_close_series", lambda *a, **kw: (dates, prices))
    monkeypatch.setattr("core.chart_data_service.UnifiedAssetEngine", lambda *a: pytest.fail("second decision"))
    monkeypatch.setattr("core.chart_data_service.calc_anchored_vwap_profile", lambda *a: {})
    return SimpleNamespace(bars=bars, row=row, requests=requests, data=tmp_path / "reports")


def build(desk, embed=False):
    source = CardSnapshot.publish(desk.data, [desk.row])
    assert dashboard.build_snapshot(source, embed_b64=embed)
    published = source.derived(DASHBOARD).decode("utf-8")
    model, = projection(published)
    enriched, = json.loads(source.derived(ENRICHED))
    assert source.cards == [desk.row] and enriched["decision_card"] == desk.row["decision_card"]
    return model, enriched, published


def test_dated_model_reuses_single_observation_and_authorized_plan(desk):
    original = deepcopy(desk.row)
    model, enriched, html = build(desk)
    assert desk.requests == ["2330.TW"] and desk.row == original
    assert model["plan"] == {
        "allowed": True, "allocation": 5., "risk": .4, "entry": [99, 100], "stop": 95,
        "target": 118, "net_rr": original["decision_card"]["rr_limit"], "slip": .5,
        "model_weight": 0, "reasons": [], "as_of": DAY,
    }
    assert model["chart"]["candlesticks"][-1]["close"] == model["close"] == 101
    assert model["chart"]["weekly"][-1]["date"] == DAY
    assert model["chart"]["pattern"] is None and not model["chart"]["fvg_zones"]
    assert model["research"]["scores"]["fundamental"] == 0
    assert model["research"]["scores"]["chips"] is None
    assert model["research"]["screen"]["inst_5d_lots"] == -8.5
    assert model["research"]["market"]["foreign_tx_net_oi"] == -42
    assert model["risk"]["beta_raw"] == 1
    assert enriched["risk_data"]["sizing_pct"] == "5.0%"
    assert enriched["micro_data"]["vpin"] is None and enriched["micro_data"]["ofi"] is None
    assert 'src="http' not in html and "@@chart@@" not in html
    assert not re.search(r'<(?:script|img)\b[^>]*?\bsrc=', html)


@pytest.mark.parametrize("outer", ["ON-HOLD", "BLOCKED", "LOWBASE", "DEFENSIVE", "VOID_CANCELLED", None])
def test_display_cannot_convert_outer_veto_to_trade(desk, outer):
    desk.row["track_type"] = outer
    model, enriched, _ = build(desk)
    assert model["plan"]["allowed"] is False and model["plan"]["risk"] == model["plan"]["allocation"] == 0
    assert set(model["plan"]) == {"as_of", "allowed", "allocation", "reasons", "risk"}
    assert "不建倉" in enriched["risk_data"]["retail_sizing_50w"]
    assert not any(key in json.dumps(model) for key in ("entry_range", "stop_loss", "take_profit", "hedge_desc"))


@pytest.mark.parametrize("change", [
    {"entry_allowed": 1}, {"entry_allowed": False}, {"status": "DEFENSIVE"}, {"max_allocation_pct": 25},
    {"account_risk_pct": 0}, {"exit_slippage_ticks": -1}, {"net_rr_at_limit": 3.2},
    {"reasons": ["外部風控否決"]}, {"last_closed_session": "2026-12-17"},
])
def test_inner_denial_cost_changes_and_stale_permissions_disable_all_levels(desk, change):
    desk.row["decision_card"]["raw_data"]["plan"].update(change)
    model, _, _ = build(desk)
    assert model["plan"]["allowed"] is False and model["plan"]["reasons"]
    assert model["plan"]["allocation"] == model["plan"]["risk"] == 0
    assert "entry" not in model["plan"] and "target" not in model["plan"]


def test_no_fallback_prices_without_an_approved_plan(desk):
    card = desk.row["decision_card"]
    card.update(entry_range=None, stop_loss=None, take_profit=None)
    card["raw_data"].pop("plan")
    model, extra, _ = build(desk)
    assert model["plan"]["allowed"] is False and extra["risk_data"]["sizing_pct"] == "0.0%"
    assert all(not v for v in model["images"].values())
    assert not (desk.data / "charts").exists()


def test_unaligned_taiex_and_mixed_context_are_never_substituted(desk, monkeypatch):
    raw = desk.row["decision_card"]["raw_data"]
    raw["evidence"]["as_of"] = raw["taifex_macro"]["date"] = raw["funnel"]["as_of"] = "2026-12-18"
    raw["tdcc_profile"] = {"date": DAY, "stock_id": "2454", "total_shareholders": 20}
    monkeypatch.setattr(dashboard, "last_closed_session", lambda: "2026-12-22")
    monkeypatch.setattr(dashboard.DataProvider, "get_cached_close_series",
                        lambda *a, **k: (desk.bars.dates[:-1], desk.bars.closes[:-1]))
    model, extra, _ = build(desk)
    data = model["research"]
    assert model["plan"]["allowed"] is False
    assert data["screen"] is None and data["coverage"] is None
    assert data["market"]["foreign_tx_net_oi"] is None and data["holders"]["date"] is None
    assert model["risk"]["beta_raw"] is None and model["chart"]["candlesticks"][-1]["taiex"] is None
    assert extra["risk_data"]["beta_status"] == "DATA_UNAVAILABLE"


def test_untrusted_names_and_reasons_round_trip_as_json_only(desk):
    markup = '</script><div data-qos-test> & <script>@@style@@\u2028</script>'
    desk.row["name"] = markup
    desk.row["decision_card"]["raw_data"]["plan"]["reasons"] = [markup]
    model, _, html = build(desk)
    assert model["name"] == markup == model["plan"]["reasons"][0]
    assert markup not in html and "<div data-qos-test>" not in html


def test_gate_detects_modified_weekly_totals_close_and_permissions(desk):
    item, = dashboard.enrich_cards_with_kline([desk.row])
    for change in ("week", "price", "risk"):
        wrong = deepcopy(item)
        if change == "week":
            wrong["chart_data"]["weekly"][-1]["volume"] += 1
        elif change == "price":
            wrong["chart_data"]["candlesticks"][-1]["close"] = 9
        else:
            wrong["review_plan"]["allocation"] = 100.
        with pytest.raises(ValueError, match="MISMATCH"):
            dashboard.generate_html([wrong])
    with pytest.raises(ValueError, match="INVALID_CARD_LIST"):
        dashboard.generate_html([item, item])


def test_embedded_images_are_bound_to_the_displayed_history_and_never_in_terminal_json(desk):
    image = pytest.importorskip("PIL.Image")
    pytest.importorskip("matplotlib")
    desk.row["track_type"] = "ON-HOLD"
    model, extra, _ = build(desk, embed=True)
    assert not extra["chart_png_b64"] and not extra["chart_png_b64_dark"]
    assert len(desk.requests) == 1
    for payload in model["images"].values():
        with image.open(BytesIO(base64.b64decode(payload, validate=True))) as picture:
            assert picture.size == (2400, 1350)
            assert json.loads(picture.info["QuantOS"]) == {
                "subject": "2330.TW", "close": 101, "data_date": DAY,
                "bars": 61, "unit": "TWD", "trade_plan": None,
            }

@pytest.mark.parametrize("width", [320, 1440])
def test_offline_export_typing_enter_switches_once_and_preserves_veto(desk, chromium_browser, width, monkeypatch):
    import csv

    other = deepcopy(desk.row)
    value = "</script><div data-file-test>紙上測試"
    other.update(code="2603", name=value, track_type="ON-HOLD")
    other["decision_card"]["symbol"] = "2603 Example"
    bars = deepcopy(desk.bars)
    bars.code = "2603"
    monkeypatch.setattr(dashboard.DataProvider, "get_kline", lambda code, days: bars if "2603" in code else desk.bars)
    source = CardSnapshot.publish(desk.data, [desk.row, other])
    assert dashboard.build_snapshot(source)
    errors, requests = [], []
    context = chromium_browser.new_context(viewport={"width": width, "height": 850}, offline=True)
    try:
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda req: requests.append(req.url))
        page.set_default_timeout(8000)
        page.set_content(source.derived(DASHBOARD).decode())
        assert page.locator("#plot canvas").count() > 0
        assert page.locator("#statusCode").inner_text() == "PAPER"
        assert page.locator("#workspace").is_hidden()
        assert page.locator("#home").get_attribute("href") is None
        page.keyboard.press("Control+k")
        page.locator("#searchBox").fill("2603")
        page.locator("#searchBox").press("Enter")
        assert page.locator("#ticker").inner_text() == "2603"
        assert page.locator("#switcher").is_hidden()
        assert page.locator("#heading").inner_text() == value
        assert not page.locator("[data-file-test]").count()
        assert page.locator("#statusCode").inner_text() == "ON HOLD"
        assert page.locator("#budget dd").all_text_contents() == ["0%", "0%"]
        page.locator('[data-mode="weekly"]').click()
        assert page.locator('[data-mode="weekly"]').get_attribute("aria-pressed") == "true"
        page.locator('[data-mode="daily"]').click()
        page.locator("#plot").focus()
        page.keyboard.press("End")
        page.keyboard.press("ArrowLeft")
        cursor = page.locator("#cursor")
        assert desk.bars.dates[-2] in cursor.inner_text()
        # Reprojection of the old pixel position on a different chart width
        # must not change the selected day or the origin of the next arrow.
        for w in (760, width):
            page.set_viewport_size({"width": w, "height": 850})
            page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))")
            assert desk.bars.dates[-2] in cursor.inner_text()
        page.keyboard.press("ArrowLeft")
        assert desk.bars.dates[-3] in cursor.inner_text()
        page.locator("#plot").hover(position={"x": 55, "y": 54})
        page.wait_for_function("day => !document.getElementById('cursor').innerText.includes(day)", arg=desk.bars.dates[-3])
        page.locator("#layers").click()
        page.locator("#indicator").select_option("rsi")
        page.locator("#chartOptions .primary").click()
        page.locator("#lang").click()
        assert page.locator("#reasonTitle").inner_text() == "Watch only"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("#records").click()
        assert page.locator("#recordPanel tbody tr").count() == len(desk.bars.dates)
        with page.expect_download() as event:
            page.locator("#recordPanel button").click()
        with event.value.path().open(encoding="utf-8-sig") as stream:
            downloaded = list(csv.DictReader(stream))
        assert [r["session"] for r in downloaded] == desk.bars.dates
        assert [int(r["volume_shares"]) for r in downloaded] == desk.bars.volumes
        with page.expect_download() as event:
            page.locator("#save").click()
            page.locator("#downloads button").filter(has_text="HTML").click()
        reopened = context.new_page()
        reopened.on("pageerror", lambda e: errors.append(str(e)))
        reopened.on("request", lambda req: requests.append(req.url))
        reopened.set_content(event.value.path().read_text(encoding="utf-8"))
        assert reopened.locator("#ticker").inner_text() == "2603"
        assert reopened.locator("#reasonTitle").inner_text() == "Watch only"
        assert reopened.locator("#plot canvas").count() > 0
        assert not requests and not errors
    finally:
        context.close()


def _paused(desk):
    from core.decision_policy import MARKET_PAUSE
    desk.row["track_type"] = "ON-HOLD"
    raw = desk.row["decision_card"]["raw_data"]
    raw["plan"].update(status="ON-HOLD", entry_allowed=False, reasons=[MARKET_PAUSE], as_of=DAY)
    raw.update(plan_status="ON-HOLD", execution_masked=True, market_pause={
        "as_of": DAY, "close": 101., "ma20": 103., "ma60": 110., "atr_percentile": 43.,
        "volatile": True, "distance_pct": -90., "extra": "must not escape",
    })
    return raw


@pytest.mark.parametrize("changes", [
    {"as_of": "2026-12-18"}, {"close": 99.}, {"close": False}, {"ma20": 0.},
    {"ma60": "110"}, {"ma60": 105.}, {"ma20": 100.}, {"atr_percentile": 101.},
])
def test_unverified_market_context_never_explains_or_cancels_an_actual_veto(desk, changes):
    raw = _paused(desk)
    raw["market_pause"].update(changes)
    model, _, html = build(desk)
    assert model["research"]["market_pause"] is None and not model["plan"]["allowed"]
    assert "must not escape" not in html


def test_only_recomputed_triggers_reach_both_languages(desk, chromium_browser):
    from core.novice_formatter import NoviceViewFormatter
    _paused(desk)
    text = NoviceViewFormatter.format_cli_novice_card(desk.row["decision_card"])
    assert "8.18%" in text and "ATR" not in text
    model, _, html = build(desk)
    pause = model["research"]["market_pause"]
    assert pause["distance_pct"] == pytest.approx(-8.18181818)
    assert pause["deep"] and not pause["volatile"] and "extra" not in pause
    assert model["plan"]["allocation"] == 0
    page = chromium_browser.new_page(viewport={"width": 320, "height": 900})
    try:
        page.set_content(html)
        why = page.locator("#grounds")
        assert "8.18%" in why.inner_text() and "4%" in why.inner_text()
        assert "策略依大盤風控" in why.inner_text() and "ATR" not in why.inner_text()
        page.locator("#lang").click()
        assert "paper positions" in why.inner_text() and "4% threshold" in why.inner_text()
        assert "true range" not in why.inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    finally:
        page.close()


def test_an_active_label_cannot_reinstate_a_plan_with_a_recorded_pause(desk):
    desk.row["decision_card"]["raw_data"]["market_pause"] = {"as_of": DAY}
    model, _, _ = build(desk)
    assert not model["plan"]["allowed"] and model["research"]["market_pause"] is None


def with_statements(desk, monkeypatch):
    from core import mops_fundamentals as m
    from core.decision_policy import fundamental_score
    from test_quarterly_quality import table

    def fetch(code, board, y, q, kind, **kw):
        return m._verified_statement(table(kind, q, code=code), code, y, q, kind)

    monkeypatch.setattr(m, "_fetch_rows", fetch)
    reports = [m.fetch_quarter("2330", 2026, q) for q in (1, 2, 3)]
    records = m._derive_single_quarters(reports)
    records[-1]["private_notes"] = "do not copy entire records"
    raw = desk.row["decision_card"]["raw_data"]
    raw.update(fscore=5, fscore_status="MEASURED", data_date=DAY)
    measures = fundamental_score(14.4, 14.4, 5, None)
    raw["evidence"].update(
        issuer="2330", scores={"fundamental": measures["adjusted"], "revenue": 61., "sector": 66.7},
        fundamental_inputs=measures,
        quarter={"period": "2026Q3", "roe": 14.4, "previous_roe": 14.4, "statements": records},
        industry={"sample": 3, "above": 2, "period": "2026-11", "classified": "2026-12-10", "date": DAY},
        monthly={"period": "2026-11", "yoy": 15.1, "mom": -1.3, "delta_yoy": 4.5},
    )
    raw["funnel"].update(points=[15., 0., 9.52, None, 15.], possible_points=110, observed_points=90,
                         momentum_score=35.9)
    return raw


def test_only_reconciled_scores_and_dated_samples_survive(desk, monkeypatch):
    raw = with_statements(desk, monkeypatch)
    evidence = raw["evidence"]
    model, _, _ = build(desk)
    research = model["research"]
    q = research["quarter"]
    assert q["fscore"] == 5 and q["deadline"] == "2026-11-14"
    assert q["components"]["weights"]["valuation"] == 0 and q["details"]["profit"] == 18
    assert "private_notes" not in json.dumps(model)
    assert research["industry"]["above"] == 2 and research["monthly"]["mom"] == -1.3
    assert research["screen"]["points"][-2]["value"] is None
    raw["funnel"]["points"][2] = 19.52
    evidence["monthly"]["period"] = "2026-12"
    evidence["industry"]["above"] = 1
    evidence["quarter"]["statements"][-1]["code"] = "2317"
    model, _, _ = build(desk)
    research = model["research"]
    assert research["quarter"]["details"] is None and research["quarter"]["fscore"] == 5
    assert research["monthly"] is research["industry"] is research["screen"]["points"] is None
    evidence["fundamental_inputs"]["weights"]["valuation"] = 1
    research = build(desk)[0]["research"]
    assert research["quarter"] is research["fscore"] is None
    evidence["issuer"] = "2317"
    research = build(desk)[0]["research"]
    assert research["quarter"] is research["fscore"] is research["coverage"] is None


def test_subscores_rescale_then_discount_without_pretending_missing_means_zero():
    from core.decision_policy import fundamental_score
    detail = fundamental_score(18., 14., 3, None)
    assert detail["score"] == 53.2 and detail["adjusted"] == 45.2
    assert detail["observed_weight"] == .65 and detail["missing"] == ["valuation"]
    assert fundamental_score(18., 14., 3, 0)["observed_weight"] == 1
    assert fundamental_score(None, None, None, None)["adjusted"] is None
    assert "discount" not in fundamental_score(18., 14., 4, None)


def test_disclosures_both_languages_and_print_on_small_screen(desk, monkeypatch, chromium_browser):
    with_statements(desk, monkeypatch)
    page = chromium_browser.new_page(viewport={"width": 320, "height": 910}, offline=True)
    errors = []
    try:
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.set_content(build(desk)[2])
        for label in ("營業現金流為正", "Positive operating cash flow"):
            page.locator("#factors").click()
            page.locator(".quarterly summary").focus()
            page.keyboard.press("Enter")
            assert label in page.locator(".quarterly").inner_text()
            assert page.locator(".checks .pass").count() == 5 and page.locator(".checks .fail").count() == 4
            assert "14.400%" in page.locator(".quarterly").inner_text()
            page.evaluate("window.dispatchEvent(new Event('beforeprint'))")
            assert page.locator(".observations[open]").count() == 3
            assert "66.7%" in page.locator(".peers").inner_text()
            assert "39.52 ÷ 110 × 100 ≈ 35.9" in page.locator(".points").inner_text()
            assert page.locator(".points td").all_text_contents()[2::4] == ["0.00", "—"]
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.evaluate("window.dispatchEvent(new Event('afterprint'))")
            assert page.locator(".observations[open]").count() == 1
            page.locator("#lang").click()
        assert not errors
    finally:
        page.close()


def test_rounded_thresholds_cannot_misstate_an_actual_pause(desk, chromium_browser):
    raw = _paused(desk)
    raw["market_pause"].update(ma60=101 / 0.95999999, atr_percentile=92.00001)
    page = chromium_browser.new_page(offline=True)
    try:
        page.set_content(build(desk)[2])
        text = page.locator(".market-pause").inner_text()
        assert "低超過 4%" in text and "高於 92" in text
        page.locator("#lang").click()
        text = page.locator(".market-pause").inner_text()
        assert "more than 4%" in text and "above the 92nd percentile" in text
        assert "4.00%" not in text and "92.00" not in text
    finally:
        page.close()
