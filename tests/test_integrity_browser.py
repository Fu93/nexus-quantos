"""User-visible recovery on the regular EMS and command center routes."""
import re

from playwright.sync_api import expect


def test_trail_success_failure_and_recovery(desk, expected_http_errors):
    path = "/api/terminal/position/trailing_stop"
    expected_http_errors.add((422, path))
    desk.goto("/terminal?symbol=2330&lang=en")
    expect(desk.locator("#chartQuotePrice")).to_contain_text(re.compile("2,?195"), timeout=15000)
    cmd = desk.locator("#cmdInput")
    cmd.fill("TRAIL")
    cmd.press("Enter")
    button = desk.locator('[onclick="calcTrailingStopLadder()"]')
    desk.locator("#orderPrice").fill("1100")
    button.click()
    expect(desk.locator("#trailBreakEvenVal")).to_have_text("$1115.00")
    expect(desk.locator("#trailStatus")).to_contain_text("ATR(14)")
    expect(desk.locator("#trailStatus")).to_contain_text("−5%")
    desk.route("**" + path, lambda r: r.fulfill(status=422, json={"detail": "ATR_14_UNAVAILABLE"}))
    button.click()
    expect(desk.locator("#trailStatus")).to_contain_text("DATA_UNAVAILABLE")
    for name in ("BreakEven", "Atr", "LockIn"):
        expect(desk.locator(f"#trail{name}Val")).to_have_text("--")
    desk.unroute("**" + path)
    button.click()
    expect(desk.locator("#trailBreakEvenVal")).to_have_text("$1115.00")
    desk.locator("#orderPrice").fill("1200")
    expect(desk.locator("#trailStopResults")).to_be_hidden()
