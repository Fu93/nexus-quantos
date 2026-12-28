"""The global derivatives panel cannot infer capital or beta from the active symbol."""
from playwright.sync_api import expect
import pytest


@pytest.mark.parametrize("lang,width", [("en", 1440), ("zh-TW", 320)])
def test_explicit_hedge_scenario_then_edit_and_refresh(desk, lang, width):
    desk.set_viewport_size({"width": width, "height": 920})
    calls = []
    path = "/api/terminal/macro_hedge_plan"
    desk.on("request", lambda req: calls.append(req.url) if path in req.url or "/api/terminal/order" in req.url else None)
    desk.goto(f"/terminal?lang={lang}&symbol=2603")
    expect(desk.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    cmd = desk.locator("#cmdInput")
    cmd.fill("HEDGE")
    cmd.press("Enter")
    capital = desk.locator("#hedgeCapital")
    beta = desk.locator("#hedgeBeta")
    submit = desk.locator("#hedgeRun")
    results = desk.locator("#hedgeNumbers")
    summary = desk.locator("#hedgeActionPlanText")
    expect(capital).to_be_focused()
    expect(capital).to_have_value("")
    expect(beta).to_have_value("")
    expect(submit).to_be_disabled()
    expect(results).to_be_hidden()
    capital.fill("500000")
    expect(submit).to_be_disabled()
    beta.fill("1")
    expect(submit).to_be_enabled()
    assert not calls
    submit.click()
    expect(summary).to_contain_text("2026-12-21")
    expect(summary).to_contain_text("39,520.69")
    expect(summary).to_contain_text("unchanged" if lang == "en" else "維持原值")
    expect(desk.locator("#hedgeTxfContracts")).to_have_text("0")
    expect(desk.locator("#hedgeMtxContracts")).to_have_text("0")
    expect(desk.locator("#hedgeAfter")).to_have_text("1.0000")

    capital.fill("10000000")
    expect(results).to_be_hidden()
    expect(summary).to_be_empty()
    beta.fill("1.15")
    beta.press("Enter")
    expect(desk.locator("#hedgeTxfContracts")).to_have_text("1")
    expect(desk.locator("#hedgeMtxContracts")).to_have_text("2")
    expect(desk.locator("#hedgeAfter")).to_have_text("-0.0356")
    expect(desk.locator("#hedgeMarginVal")).to_have_text("450,000.00")
    expect(desk.locator("#hedgeGap")).to_have_text("-356,207.00")
    expect(summary).to_contain_text("negative" if lang == "en" else "轉負")
    assert desk.locator("#hedgePanel").evaluate("el => el.scrollWidth <= el.clientWidth")

    desk.route("**" + path + "?*", lambda r: r.fulfill(json={
        "status": "DATA_UNAVAILABLE", "reason": "MISSING_SAME_DAY_TAIFEX",
    }), times=1)
    submit.click()
    expect(summary).to_contain_text("MISSING_SAME_DAY_TAIFEX")
    expect(results).to_be_hidden()
    expect(desk.locator("#hedgeAfter")).to_be_empty()
    expect(desk.locator("#hedgeRegimeBadge")).to_be_empty()
    assert len(calls) == 3 and all(path in url for url in calls)


@pytest.mark.parametrize("edit", [False, True])
def test_hedge_keyboard_focus_waits_for_initial_security_and_respects_new_input(desk, edit):
    # The account can be ready while the security lookup still hides the tiles.
    held = []
    desk.route("**/securities/search?q=2603&*", lambda route: held.append(route))
    desk.goto("/terminal?lang=en&symbol=2603", wait_until="domcontentloaded")
    expect(desk.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    expect(desk.locator("body")).to_have_attribute("data-checking-symbol", "")
    cmd = desk.locator("#cmdInput")
    cmd.fill("HEDGE")
    cmd.press("Enter")
    expect(desk.locator("#btnTabDeriv")).to_have_class("btn-tab active")
    desk.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    if edit:
        cmd.fill("2330")
    assert held
    for route in held:
        route.continue_()
    expect(desk.locator("#hedgeCapital")).to_be_visible()
    if edit:
        expect(cmd).to_be_focused()
        expect(cmd).to_have_value("2330")
    else:
        expect(desk.locator("#hedgeCapital")).to_be_focused()
