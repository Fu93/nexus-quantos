"""Compare both sides of a half-cent fee against the actual cash ledger in two tabs."""
from playwright.sync_api import expect


def test_reconciled_costs_match_cash_and_refuse_incomplete_history(desk):
    page = "/terminal?view=ems&symbol=2382&lang=en"
    desk.goto(page)
    card = desk.locator("#paperStatement")
    export = desk.locator("#orderCsv")
    refresh = desk.locator("#orderReload")
    expect(card).to_have_attribute("data-state", "preview")
    desk.locator("#orderLots").fill("2")
    expect(card).to_contain_text("2,689.42")
    expect(desk.locator("#paperDebit")).to_have_text("NT$ 571,488.21")
    expect(desk.locator("#paperCredit")).to_have_text("NT$ 568,798.79")
    desk.locator(".btn-buy").click()
    expect(card).to_have_attribute("data-state", "matched")
    expect(card).to_contain_text("9,428,511.79")
    first = desk.request.get("/api/terminal/orders").json()
    assert first["count"] == 1
    other = desk.context.new_page()
    try:
        other.goto(page)
        other.locator("#orderLots").fill("2")
        other.locator(".btn-sell").click()
        expect(other.locator("#paperStatement")).to_contain_text("9,997,310.58")
    finally:
        other.close()

    # A complete, internally consistent response from the previous revision.
    desk.route("**/api/terminal/orders", lambda r: r.fulfill(json=first), times=1)
    refresh.click()
    expect(card).to_have_attribute("data-state", "stale")
    expect(card).to_contain_text("Cash is unverified")
    expect(card).not_to_contain_text("9,428,511.79")
    expect(export).to_be_disabled()
    refresh.click()
    expect(card).to_have_attribute("data-state", "matched")
    expect(export).to_be_enabled()
    expect(card).to_contain_text("9,997,310.58")
    expect(card).to_contain_text("-2,689.42")
    expect(card).to_contain_text("-976.42")
    expect(card).to_contain_text("-1,713.00")
    desk.set_viewport_size({"width": 320, "height": 860})
    desk.locator("#paperLanguage").click()
    expect(card).to_contain_text("已核對餘額")
    expect(card).to_contain_text("9,997,310.58")
    assert card.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert desk.locator("#accCashBalance").evaluate("el => el.offsetHeight < 25")
    assert desk.locator("#emsBlotterTableBody td:first-child").first.evaluate(
        "el => el.getBoundingClientRect().height < 25"
    )
