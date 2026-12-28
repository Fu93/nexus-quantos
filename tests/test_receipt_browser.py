"""Paper receipts must remain usable after a lost HTTP response, reload and export."""
from csv import DictReader
from decimal import Decimal

from playwright.sync_api import expect
import pytest


def test_confirmed_fill_with_a_lost_reply_survives_reload_and_one_retry(desk):
    path = "/api/terminal/order"
    seen = []

    def lose_first_response(route):
        seen.append(route.request.post_data_json["request_id"])
        res = route.fetch()
        assert res.ok and res.json()["status"] == "FILLED"
        if len(seen) == 1:
            route.fulfill(status=200, content_type="application/json", body="{")
        else:
            route.fulfill(response=res)

    desk.route("**" + path, lose_first_response)
    desk.goto("/terminal?view=ems&symbol=2603&lang=en")
    expect(desk.locator(".btn-buy")).to_be_enabled()
    before = desk.request.get("/api/terminal/account").json()
    desk.locator(".btn-buy").click()
    expect(desk.locator("#orderStatusBox")).to_contain_text("Receipt unconfirmed")
    expect(desk.locator("#emsBlotterTableBody tr").first).to_contain_text("FILLED")
    expect(desk.locator(".btn-buy")).to_be_enabled()
    desk.reload()
    desk.locator(".btn-buy").click()
    expect(desk.locator("#orderStatusBox")).to_contain_text("No second fill")
    assert len(seen) == 2 and seen[0] == seen[1]
    after = desk.request.get("/api/terminal/account").json()
    assert after["cash_balance_twd"] == pytest.approx(before["cash_balance_twd"] - 262224.01)
    rows = desk.request.get("/api/terminal/orders").json()["orders"]
    assert len([r for r in rows if r["request_id"] == seen[0]]) == 1
    desk.unroute("**" + path)
    desk.locator(".btn-sell").click()
    expect(desk.locator("#orderStatusBox")).to_contain_text("260,989.99")


def test_order_history_has_detail_paging_and_reconciles_all_csv_rows(desk, tmp_path):
    history = "/api/terminal/orders"
    issued = []
    # Prepare more than one page, using rejected limits that cannot move cash.
    for i in range(9):
        res = desk.request.post("/api/terminal/order", data={
            "code": "2603", "action": "BUY", "price": 250, "lots": 1, "request_id": f"limit_page_{i}",
        })
        assert res.ok and res.json()["status"] == "REJECTED"
        issued.append(res.json()["order_id"])
    desk.goto("/terminal?view=ems&symbol=2603&lang=en")
    price = desk.locator("#orderPrice")
    expect(price).to_have_value("262")
    price.fill("275")
    with desk.expect_response("**/api/terminal/order") as response:
        desk.locator(".btn-buy").click()
    buy = response.value.json()
    assert buy["price"] == 262 and buy["limit_price"] == 275
    expect(desk.locator("#emsBlotterTableBody tr").first).to_contain_text(buy["order_id"])
    desk.locator("#orderTypeSelect").select_option("MKT")
    with desk.expect_response("**/api/terminal/order") as response:
        desk.locator(".btn-sell").click()
    sell = response.value.json()
    expect(desk.locator("#emsBlotterTableBody tr").first).to_contain_text(sell["order_id"])
    orders = desk.request.get(history).json()["orders"]
    # View the SAME ledger in both layouts. Browsing must never create an order.
    for width, lang in ((1440, "en"), (320, "zh-TW")):
        desk.set_viewport_size({"width": width, "height": 860})
        if width == 320:
            desk.goto(f"/terminal?view=ems&symbol=2603&lang={lang}")
        _check_history(desk, tmp_path, orders, issued, buy, sell, width)
    assert desk.request.get(history).json()["orders"] == orders


def _check_history(desk, tmp_path, orders, issued, buy, sell, width):
    rows = desk.locator("#emsBlotterTableBody tr")
    expect(rows).to_have_count(10)
    expect(desk.locator("#orderPage")).to_have_text(f"1–10 / {len(orders)}")
    rows.nth(1).locator("td:nth-child(2) button").click()
    detail = desk.locator("#receipt")
    expect(detail).to_be_visible()
    for fragment in ("275.00", "262.00", "251.50", "224.01", "-262,224.01", buy["order_id"], "2026-12-21"):
        expect(detail).to_contain_text(fragment)
    assert detail.evaluate("d => d.scrollWidth <= d.clientWidth + 1")
    bounds = detail.bounding_box()
    assert abs(2 * bounds["x"] + bounds["width"] - width) < 3
    assert abs(2 * bounds["y"] + bounds["height"] - 860) < 3
    desk.keyboard.press("Escape")
    expect(detail).to_be_hidden()
    expect(rows.nth(1).locator("td:nth-child(2) button")).to_be_focused()
    desk.locator("#olderOrders").click()
    expect(rows.first).to_contain_text(orders[10]["order_id"])
    expect(rows.first.locator("td:nth-child(6)")).to_have_text("—")
    rows.first.locator("td:last-child button").click()
    expect(detail).to_contain_text("REJECTED")
    desk.locator("#receiptClose").click()
    with desk.expect_download() as download:
        desk.locator("#orderCsv").click()
    path = tmp_path / f"receipts-{width}.csv"
    download.value.save_as(path)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        exported = list(DictReader(stream))
    assert [r["order_id"] for r in exported] == [r["order_id"] for r in orders]
    assert exported[0]["limit_price"] == "" and exported[0]["filled_price"] == "262"
    assert exported[0]["tax_twd"] == "786" and exported[1]["limit_price"] == "275"
    assert exported[1]["filled_price"] == "262"
    assert set(issued) <= {r["order_id"] for r in exported}
    for row in exported:
        assert Decimal(row["cash_after_twd"]) - Decimal(row["cash_before_twd"]) == Decimal(row["cash_change_twd"])
        if row["status"] == "REJECTED":
            assert not row["filled_price"] and row["cash_change_twd"] == "0"
    desk.locator("#newerOrders").click()
    expect(rows.first).to_contain_text(sell["order_id"])
    assert desk.locator(".paper-log").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    if width < 500:
        assert desk.locator(".log-scroll").evaluate("e => e.scrollWidth <= e.clientWidth + 1")


def test_unverified_history_clears_export_and_stale_values_then_recovers(desk):
    desk.goto("/terminal?view=ems&symbol=2603&lang=en")
    # Make this case independent of whether an earlier browser test filled anything.
    response = desk.request.post("/api/terminal/order", data={"code": "2603", "action": "BUY", "price": 250})
    assert response.ok
    desk.locator("#orderReload").click()
    download = desk.locator("#orderCsv")
    expect(download).to_be_enabled()
    desk.route("**/api/terminal/orders", lambda r: r.fulfill(json={"status": "SUCCESS", "count": 3, "orders": []}), times=1)
    desk.locator("#orderReload").click()
    expect(download).to_be_disabled()
    expect(desk.locator("#orderSummary")).to_contain_text("History unavailable")
    expect(desk.locator("#emsBlotterTableBody tr")).to_have_count(0)
    desk.locator("#orderReload").click()
    expect(download).to_be_enabled()
    expect(desk.locator("#emsBlotterTableBody tr").first).to_contain_text(response.json()["order_id"])
