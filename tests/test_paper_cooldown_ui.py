"""The loss gate must explain changes in the ticket and preserve exits."""
import re
from datetime import datetime, timedelta

from playwright.sync_api import expect
import pytest


def test_entry_reduction_and_cooldown_survive_reload_and_allow_sales(desk):
    buy = desk.locator("#panelEmsView .btn-buy")
    sell = desk.locator("#panelEmsView .btn-sell")
    note = desk.locator("#lossControl")
    capacity = desk.locator("#orderBand")

    def ticket(symbol):
        desk.goto(f"/terminal?view=ems&symbol={symbol}&lang=en")
        expect(desk.locator("#orderSource")).to_contain_text(symbol)
        desk.locator("#orderLots").fill("1")
        expect(capacity).to_be_visible()

    def fill(button):
        with desk.expect_response("**/api/terminal/order") as submitted:
            button.click()
        assert submitted.value.json()["status"] == "FILLED"
        expect(desk.locator("#accShares")).to_contain_text("1,000" if button is buy else "· 0 ")
        return submitted.value.request.post_data_json

    ticket("0050")
    fill(buy)
    ticket("2603")
    expect(capacity).to_contain_text("Buy up to 7 lots")
    expect(note).to_be_hidden()
    for _ in range(2):
        fill(buy)
        fill(sell)
    expect(capacity).to_contain_text("Buy up to 4 lots")
    expect(note).to_contain_text("2 consecutive losses")
    expect(note).to_contain_text("60%")
    order = fill(buy)
    fill(sell)
    expect(note).to_contain_text("Entry cooldown until")
    expect(capacity).to_contain_text("Buy up to 0 lots")
    expect(buy).to_be_disabled()
    expect(desk.locator("#orderMax")).to_be_disabled()
    expect(sell).to_be_enabled()
    account = desk.request.get("/api/terminal/account").json()
    gate = account["loss_control"]
    assert gate["entry_size_multiplier"] == 0 and gate["consecutive_losses"] == 3
    deadline = datetime.fromisoformat(gate["entry_locked_until"])
    assert deadline.utcoffset() == timedelta(hours=8)
    expect(note).to_contain_text(deadline.strftime("%Y-%m-%d %H:%M:%S"))

    # Check a stale tab submitting another request independently of browser controls.
    rejected = desk.request.post("/api/terminal/order", data={**order, "request_id": "after_three_losses"})
    assert rejected.ok
    assert rejected.json()["status"] == "REJECTED"
    assert rejected.json()["error_reason"].startswith("CONSECUTIVE_LOSS_LOCKOUT")
    assert desk.request.get("/api/terminal/account").json()["cash_balance_twd"] == account["cash_balance_twd"]

    desk.set_viewport_size({"width": 320, "height": 800})
    ticket("0050")
    expect(buy).to_be_disabled()
    expect(note).to_contain_text("Taipei time")
    desk.locator("#paperLanguage").click()
    expect(note).to_contain_text(re.compile("連虧冷卻至.*台北時間.*僅可減倉或平倉"))
    assert note.evaluate("el => el.scrollWidth <= el.clientWidth")
    expect(buy).to_be_disabled()
    fill(sell)
    after = desk.request.get("/api/terminal/account").json()
    assert after["positions"] == {}
    assert after["cash_balance_twd"] == pytest.approx(10_000_000 - 3 * 1234.02 - 2 * 79.64 - 93.15, abs=.01)
    expect(buy).to_be_disabled()
