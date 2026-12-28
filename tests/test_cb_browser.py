"""The offline terminal must separate hypothetical and observed bond inputs."""
import json
from urllib.parse import urlsplit

from playwright.sync_api import expect
import pytest


def command(desk, text):
    command_bar = desk.locator("#cmdInput")
    command_bar.fill(text)
    command_bar.press("Enter")


@pytest.mark.parametrize("width,lang", [(320, "en"), (1440, "zh-TW")])
def test_cb_scenario_changes_invalidate_export(desk, tmp_path, width, lang):
    calls = []
    desk.on("request", lambda req: calls.append(req.url) if "/cb_greeks/" in req.url else None)
    desk.set_viewport_size({"width": width, "height": 920})
    desk.goto(f"/terminal?lang={lang}&symbol=2603")
    expect(desk.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    command(desk, "CB")
    board = desk.locator("#cbResearch")
    expect(board).to_contain_text("259.50")
    notice = board.locator("#cbDateCheck")
    for text in ("2026-12-21", "262.00", "2026-12-22", "259.50"):
        expect(notice).to_contain_text(text)
    expect(desk.locator("#orderPrice")).to_have_value("262")
    expect(desk.locator("#cbSource")).to_contain_text("No matched" if lang == "en" else "缺少同日")
    expect(desk.locator("#cb-conversion_price")).to_have_value("")
    assert not calls
    desk.locator("#cbExample").click()
    result = desk.locator("#cbResult")
    expect(result).to_contain_text("95.51%")
    expect(result).to_contain_text("-5,893.49")
    assert result.locator(".cb-shock").count() == 5
    expect(desk.locator("#orderPrice")).to_have_value("262")
    with desk.expect_download() as event:
        desk.locator("#cbExport").click()
    path = tmp_path / "model.json"
    event.value.save_as(path)
    data = json.loads(path.read_bytes())
    assert data["basis"] == "SCENARIO" and data["days_to_maturity"] == 365
    assert data["quote_date"] == "2026-12-22" and data["greeks_summary"]["stock_price"] == 259.5
    assert data["cb_code"] is data["greeks_summary"]["cb_market_price"] is data["scenario_price"] is None
    desk.locator("#cb-holding_cb_bonds").fill("0")
    expect(desk.locator("#cbExport")).to_have_count(0)
    desk.locator("#cbSubmit").click()
    assert len(calls) == 1
    desk.locator("#cb-holding_cb_bonds").fill("1")
    desk.locator("#cb-reference_price").fill("90")
    desk.locator("#cbSubmit").click()
    expect(result).to_contain_text("-10.00%")
    expect(result.locator(".cb-blue").last).to_have_text("0.00%")
    desk.locator("#cbGreeks summary").click()
    expect(desk.locator("#cbGreeks")).to_contain_text("Theta")
    assert board.evaluate("e => e.clientWidth >= e.scrollWidth")
    assert len(calls) == 2
    command(desk, "2330 CB")
    expect(board).to_contain_text("2,145.00")
    expect(notice).not_to_contain_text("259.50")
    expect(notice).not_to_contain_text("262.00")
    expect(desk.locator("#cb-conversion_price")).to_have_value("")
    expect(desk.locator("#cbExport")).to_have_count(0)


def test_cb_refuses_mismatched_and_late_responses(desk):
    desk.goto("/terminal?lang=en&symbol=2603")
    expect(desk.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    command(desk, "CB")
    held = []

    def mismatched(route):
        assert urlsplit(route.request.url).path == "/api/terminal/cb_greeks/2603"
        response = route.fetch()
        payload = response.json()
        payload["data"]["quote_date"] = "2026-12-21"
        route.fulfill(response=response, json=payload)
    pattern = "**/cb_greeks/2603?*"
    desk.route(pattern, mismatched)
    desk.locator("#cbExample").click()
    expect(desk.locator("#cbStatus")).to_contain_text("could not be verified")
    expect(desk.locator("#cbExport")).to_have_count(0)
    desk.unroute(pattern, mismatched)
    desk.route(pattern, lambda route: held.append(route))
    desk.locator("#cbExample").click()
    expect(desk.locator("#cbForm")).to_have_attribute("aria-busy", "true")
    desk.locator("#cb-volatility").fill("42")
    expect(desk.locator("#cbForm")).to_have_attribute("aria-busy", "false")
    with desk.expect_response(lambda r: "/cb_greeks/" in r.url):
        held[0].continue_()
    expect(desk.locator("#cbResult")).to_be_empty()
    expect(desk.locator("#cbExport")).to_have_count(0)
