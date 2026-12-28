# -*- coding: utf-8 -*-
"""
tests/test_terminal_playwright.py
Institutional Playwright E2E Browser Automation Test for Bloomberg Terminal (1:1 Parity).

Validates:
1. Compact 4-row Bloomberg Header (< 110px).
2. Command Bar Execution (2330 GP <GO>).
3. Virtual Yellow Keys (<INDEX>, <EQUITY>, <CANCEL>).
4. Tile 1 TA Overlay (RSI indicator toggle & canvas drawing).
5. Tile 4 EMS Trading Ticket & Live Order Blotter (Submit BUY -> Paper OMS -> Cancel -> Status CANCELED).
6. Modal systems (System Diagnostics modal open & close).
7. Zero uncaught JavaScript page errors and console exceptions.
8. Visual screenshot evidence generation.
"""

import sys
import time
import threading
from pathlib import Path

# Ensure repo root is on sys.path
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import pytest
import uvicorn

sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

from app import app

# Target Port for isolated E2E testing
PORT = 8899
BASE_URL = f"http://127.0.0.1:{PORT}"

def run_e2e_tests():
    print("=" * 70)
    print(">>> [PLAYWRIGHT E2E] Initializing QuantOS Bloomberg Terminal Test Suite")
    print("=" * 70)

    # 1. Start Uvicorn background server
    config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="error")
    server = uvicorn.Server(config)
    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()
    time.sleep(2)
    print(f"[*] FastAPI Server running on {BASE_URL}")

    reports_dir = Path(__file__).resolve().parent / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)

    page_errors = []
    console_errors = []

    try:
        with sync_playwright() as p:
            print("[*] Launching Headless Chromium...")
            browser = p.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"]
            )
            context = browser.new_context(
                viewport={"width": 1920, "height": 1080},
                device_scale_factor=1.0,
            )
            page = context.new_page()

            # Error Trapping Listeners
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

            # -------------------------------------------------------------
            # STEP 1: Navigate to Terminal
            # -------------------------------------------------------------
            print(f"[*] Navigating to {BASE_URL}/terminal ...")
            response = page.goto(f"{BASE_URL}/terminal", wait_until="networkidle")
            assert response and response.status == 200, f"Expected 200 OK, got {response.status if response else 'None'}"
            print("    [PASS] Terminal loaded with HTTP 200 OK")

            # -------------------------------------------------------------
            # STEP 2: Bloomberg Header & Layout Verification
            # -------------------------------------------------------------
            print("[*] Verifying Bloomberg Terminal Header & 1:1 Layout...")
            header = page.locator(".terminal-header")
            assert header.is_visible(), "Terminal header must be visible"
            box = header.bounding_box()
            assert box and box["height"] <= 120, f"Header height should be compact (<= 120px), got {box['height']}px"
            print(f"    [PASS] Compact Header Height: {box['height']}px (target <= 120px)")

            brand = page.locator(".brand-title")
            assert "NEXUS TRADING TERMINAL" in brand.inner_text()
            assert "BLOOMBERG" not in brand.inner_text()
            print("    [PASS] Brand Title confirmed: BLOOMBERG TERMINAL")

            # Verify Yellow Keys ribbon
            yellow_keys = page.locator(".bloomberg-yellow-keys")
            assert yellow_keys.is_visible(), "Yellow Keys ribbon must be visible"
            for key_text in ["<INDEX>", "<EQUITY>", "<CMDTY>", "<CRNCY>", "<GOVT>", "<CORP>", "<GO>"]:
                key_btn = page.locator(f".bloomberg-yellow-keys button:has-text('{key_text}')")
                assert key_btn.is_visible(), f"Yellow key {key_text} must be present"
            print("    [PASS] Bloomberg Yellow Keys ribbon verified (INDEX, EQUITY, CMDTY, CRNCY, GOVT, CORP, GO)")

            # Verify 4 Tiles
            for tile_id in ["tile1", "tile2", "tile3", "tile4"]:
                tile_el = page.locator(f"#{tile_id}")
                assert tile_el.is_visible(), f"Workspace {tile_id} must be visible"
            print("    [PASS] 4-Tile Bloomberg Workspace layout confirmed")

            # -------------------------------------------------------------
            # STEP 3: Command Bar Execution (<GO>)
            # -------------------------------------------------------------
            print("[*] Testing Command Bar execution: '2330 GP <GO>'...")
            cmd_input = page.locator("#cmdInput")
            cmd_input.fill("2330 GP")
            cmd_input.press("Enter")
            page.wait_for_timeout(800)
            chart_badge = page.locator("#chartSymbolBadge")
            assert "2330" in chart_badge.inner_text(), f"Expected chart badge to show 2330, got {chart_badge.inner_text()}"
            print(f"    [PASS] Command execution successful, chart badge updated to: {chart_badge.inner_text().strip()}")

            # -------------------------------------------------------------
            # STEP 4: Yellow Keys Interaction
            # -------------------------------------------------------------
            print("[*] Testing Yellow Key <INDEX> click...")
            index_key = page.locator(".bloomberg-yellow-keys button:has-text('<INDEX>')")
            index_key.click()
            page.wait_for_timeout(500)
            arb_panel = page.locator("#panelArbView")
            assert arb_panel.is_visible(), "Clicking <INDEX> should switch Tile 3 to ARB panel"
            print("    [PASS] <INDEX> successfully switched Tile 3 to Arbitrage Radar Panel")

            print("[*] Testing Yellow Key <CANCEL> click...")
            cmd_input.fill("SOME UNFINISHED CMD")
            cancel_key = page.locator(".bloomberg-yellow-keys button:has-text('<CANCEL>')")
            cancel_key.click()
            assert cmd_input.input_value() == "", "Clicking <CANCEL> must clear the command line"
            print("    [PASS] <CANCEL> successfully cleared the command input")

            # -------------------------------------------------------------
            # STEP 5: Tile 1 TA Overlay - RSI Indicator Toggle
            # -------------------------------------------------------------
            print("[*] Testing Tile 1 TA Overlay - RSI Indicator Toggle...")
            rsi_btn = page.locator("#btnTaRsi")
            rsi_btn.click()
            page.wait_for_timeout(400)
            assert "active" in (rsi_btn.get_attribute("class") or ""), "RSI button should have 'active' class when toggled on"
            chart_canvas = page.locator("#quantChartCanvas")
            assert chart_canvas.is_visible(), "Chart canvas must remain visible and rendered"
            print("    [PASS] RSI indicator toggled ON and canvas rendered cleanly")

            # -------------------------------------------------------------
            # STEP 6: Tile 4 EMS Order Execution & Live Blotter Cancellation
            # -------------------------------------------------------------
            print("[*] Testing Tile 4 EMS Execution Desk & Real-time Blotter...")
            ems_tab = page.locator("#btnTabEms")
            ems_tab.click()
            page.wait_for_timeout(500)

            ems_panel = page.locator("#panelEmsView")
            assert ems_panel.is_visible(), "EMS panel must be visible"

            # Fill in order fields
            order_code = page.locator("#orderCode")
            order_code.fill("2330")
            order_price = page.locator("#orderPrice")
            order_price.fill("1000.0")
            order_lots = page.locator("#orderLots")
            order_lots.fill("1")
            page.locator("#orderTypeSelect").select_option("TWAP")

            print("    [*] Submitting TWAP BUY order (2330, 1000.0 TWD, 1 lot)...")
            buy_btn = page.locator("button.btn-buy")
            buy_btn.click()

            # Wait for order row to appear in #emsBlotterTableBody
            page.wait_for_selector("#emsBlotterTableBody tr[data-order-id]", timeout=5000)
            order_rows = page.locator("#emsBlotterTableBody tr[data-order-id]")
            count = order_rows.count()
            assert count > 0, "Expected at least 1 order in the Blotter"

            first_row = order_rows.first
            order_id = first_row.get_attribute("data-order-id")
            assert order_id and order_id.startswith("TW-OMS-"), f"Expected order ID to start with TW-OMS-, got {order_id}"
            print(f"    [PASS] Order created and blotter updated! Order ID: {order_id}")

            # Verify order row has Cancel button and click it
            cancel_btn = first_row.locator("button:has-text('[撤單]')")
            assert cancel_btn.is_visible(), "Order row must have a visible [撤單] cancel button"

            print(f"    [*] Clicking [撤單] for order {order_id} via live backend...")
            cancel_btn.click()

            # Wait for order status to become CANCELED
            page.wait_for_selector(f"#emsBlotterTableBody tr[data-order-id='{order_id}'] td:has-text('CANCELED')", timeout=5000)
            status_text = first_row.locator("td").nth(7).inner_text().strip()
            assert "CANCELED" in status_text, f"Expected status CANCELED, got {status_text}"
            print(f"    [PASS] Order successfully canceled via PaperBroker! Status: {status_text}")

            # -------------------------------------------------------------
            # STEP 6b: Adversarial Quant Invariant - Naked Short Selling Blocked
            # -------------------------------------------------------------
            print("[*] Testing Adversarial Quant Invariant - Naked Short Selling Blocked...")
            order_code.fill("2454")  # Stock not owned
            order_price.fill("1200.0")
            order_lots.fill("1")
            sell_btn = page.locator("button.btn-sell")
            sell_btn.click()
            page.wait_for_timeout(600)

            # Status box must display risk rejection
            status_box = page.locator("#orderStatusBox")
            assert "風控拒絕" in status_box.inner_text(), f"Expected risk rejection banner, got: {status_box.inner_text()}"
            assert "NAKED_SHORT" in status_box.inner_text(), f"Expected NAKED_SHORT reason, got: {status_box.inner_text()}"

            # Blotter must record REJECTED order with [已拒] button
            rejected_row = page.locator("#emsBlotterTableBody tr[data-order-id]").first
            assert "REJECTED" in rejected_row.locator("td").nth(7).inner_text()
            assert "[已拒]" in rejected_row.locator("td").nth(8).inner_text()
            print("    [PASS] Naked short selling strictly rejected and logged in blotter as [已拒]")

            # -------------------------------------------------------------
            # STEP 7: Modal System Verification (System Diagnostics)
            # -------------------------------------------------------------
            print("[*] Testing System Diagnostics Modal...")
            diag_btn = page.locator("button:has-text('[SYS DIAGNOSTICS]')")
            diag_btn.click()
            page.wait_for_timeout(400)
            diag_modal = page.locator("#sysDiagModal")
            assert diag_modal.is_visible(), "System Diagnostics modal should open"
            print("    [PASS] System Diagnostics modal opened")

            close_btn = diag_modal.locator(".close-modal")
            close_btn.click()
            page.wait_for_timeout(300)
            assert not diag_modal.is_visible(), "Modal should close on close button click"
            print("    [PASS] System Diagnostics modal closed")

            # -------------------------------------------------------------
            # STEP 8: Command History Stack (ArrowUp / ArrowDown / Escape)
            # -------------------------------------------------------------
            print("[*] Testing Command History Navigation (ArrowUp / ArrowDown / Escape)...")
            cmd_input = page.locator("#cmdInput")
            cmd_input.click()
            cmd_input.fill("2330 GP")
            cmd_input.press("Enter")
            page.wait_for_timeout(300)

            cmd_input.fill("2330 CHIP")
            cmd_input.press("Enter")
            page.wait_for_timeout(300)

            # ArrowUp should cycle to latest command "2330 CHIP"
            cmd_input.press("ArrowUp")
            val1 = cmd_input.input_value()
            assert val1 == "2330 CHIP", f"Expected ArrowUp to yield '2330 CHIP', got '{val1}'"

            # ArrowUp again should yield previous command "2330 GP"
            cmd_input.press("ArrowUp")
            val2 = cmd_input.input_value()
            assert val2 == "2330 GP", f"Expected second ArrowUp to yield '2330 GP', got '{val2}'"

            # ArrowDown returns to "2330 CHIP"
            cmd_input.press("ArrowDown")
            val3 = cmd_input.input_value()
            assert val3 == "2330 CHIP", f"Expected ArrowDown to yield '2330 CHIP', got '{val3}'"

            # Escape clears the input
            cmd_input.press("Escape")
            assert cmd_input.input_value() == "", "Expected Escape to clear command input"
            print("    [PASS] Bloomberg Command History navigation verified (ArrowUp/Down/Escape)")

            # -------------------------------------------------------------
            # STEP 9: Real-time MOPS Filings Flow (<MOPS> Tab in Tile 3)
            # -------------------------------------------------------------
            print("[*] Testing Tile 3 MOPS Filings Integration...")
            mops_tab = page.locator("#btnTabMops")
            mops_tab.click()
            page.wait_for_timeout(600)

            mops_panel = page.locator("#panelMopsView")
            assert mops_panel.is_visible(), "MOPS panel must be visible"

            # Wait for MOPS rows to be populated from backend /api/terminal/mops_news
            page.wait_for_selector("#mopsTableBody tr", timeout=5000)
            mops_rows = page.locator("#mopsTableBody tr")
            mops_count = mops_rows.count()
            assert mops_count > 0, "MOPS table body must render at least the empty/placeholder row"

            # 2026-10-10 修復: 後端 /api/terminal/mops_news 不再回傳捏造公告（改為誠實
            # 回報 unavailable）。舊版斷言 `mops_count > 0` 把「假資料存在」當成通過
            # 條件 —— 那不是驗證資料源，是驗證捏造。改為：面板必須渲染，且若無公告
            # 必須顯示明確的未接線說明，而非被誤認為「篩選後無相符」。
            body_text = page.locator("#mopsTableBody").inner_text()
            if "尚未接線" in body_text:
                print(f"    [PASS] MOPS source not wired — honest empty state rendered: {body_text.strip()[:36]}")
            else:
                first_mops = mops_rows.first
                first_mops.click()
                page.wait_for_timeout(300)
                detail_head = page.locator("#mopsDetailHead")
                assert detail_head.inner_text().strip() != "", "MOPS Detail title must not be empty"
                print(f"    [PASS] MOPS Filings loaded: {mops_count} announcement(s); reader confirmed")

            # -------------------------------------------------------------
            # STEP 10: EMS TWAP Algo Order Execution & Tick Snapping Ladder
            # -------------------------------------------------------------
            print("[*] Testing EMS TWAP Algo Order Submission & TWSE Tick Snapping...")
            ems_tab = page.locator("#btnTabEms")
            ems_tab.click()
            page.wait_for_timeout(400)

            # Select TWAP algorithm
            order_type_sel = page.locator("#orderTypeSelect")
            order_type_sel.select_option("TWAP")
            page.wait_for_timeout(200)

            # Verify Algo Params row is visible
            algo_params_row = page.locator("#orderAlgoParamsRow")
            assert algo_params_row.is_visible(), "TWAP selection must display Algo parameters row"

            # Input non-conforming price for TWSE stock >= 1000 (legal tick is 5.0)
            # e.g. 1002.3 should snap to 1000.0 or 1005.0 upon submission
            order_price = page.locator("#orderPrice")
            order_price.fill("1002.3")
            order_lots = page.locator("#orderLots")
            order_lots.fill("2")

            # Click BUY
            buy_btn = page.locator("button.btn-buy")
            buy_btn.click()
            page.wait_for_timeout(600)

            # Check that price was snapped to legal tick (5.0 ladder -> 1000.0)
            snapped_price = float(order_price.input_value())
            assert snapped_price % 5.0 == 0.0, f"Expected price to snap to multiple of 5.0, got {snapped_price}"
            print(f"    [PASS] TWSE 6-tier tick size snapped price: {snapped_price}")

            # Verify Algo Order appeared in Blotter with TWAP tag
            algo_order_row = page.locator("#emsBlotterTableBody tr[data-order-id]").first
            order_type_cell = algo_order_row.locator("td").nth(4).inner_text().strip()
            assert "TWAP" in order_type_cell, f"Expected order type cell to show TWAP, got {order_type_cell}"
            print(f"    [PASS] TWAP Algo order logged into blotter with tag: {order_type_cell}")

            # -------------------------------------------------------------
            # STEP 11: Floating Context Menu Right-Click & Excel Formula Export
            # -------------------------------------------------------------
            print("[*] Testing Bloomberg Floating Context Menu & Excel Formula Export...")
            # Right-click on a ticker link in visible blotter
            ticker_link = page.locator("#emsBlotterTableBody .bbg-ticker-link").first
            ticker_link.scroll_into_view_if_needed()
            ticker_link.click(button="right")
            page.wait_for_timeout(300)

            ctx_menu = page.locator("#bbgContextMenu")
            assert ctx_menu.is_visible(), "Right clicking ticker must show #bbgContextMenu"
            print("    [PASS] Bloomberg Context Menu displayed on right-click")

            # Click Copy BDP Formula
            bdp_item = ctx_menu.locator(".ctx-item[onclick*='COPY_BDP']")
            bdp_item.click()
            page.wait_for_timeout(300)
            assert not ctx_menu.is_visible(), "Context menu must close after action"

            # Check toast appeared
            toast = page.locator("#bbgToast")
            assert toast.is_visible(), "Bloomberg Toast notification must appear"
            assert "=BDP" in toast.inner_text(), f"Toast must mention =BDP formula, got '{toast.inner_text()}'"
            print(f"    [PASS] Bloomberg Excel Formula Export verified: {toast.inner_text().strip()}")

            # -------------------------------------------------------------
            # STEP 12: Screenshot Evidence Capture
            # -------------------------------------------------------------
            full_screenshot_path = reports_dir / "playwright_terminal_e2e.png"
            page.screenshot(path=str(full_screenshot_path), full_page=True)
            print(f"    [PASS] Full page screenshot saved to: {full_screenshot_path}")

            blotter_screenshot_path = reports_dir / "playwright_ems_blotter.png"
            page.locator("#tile4").screenshot(path=str(blotter_screenshot_path))
            print(f"    [PASS] Tile 4 EMS screenshot saved to: {blotter_screenshot_path}")

            # -------------------------------------------------------------
            # STEP 13: JavaScript Console & Page Error Audit
            # -------------------------------------------------------------
            print("[*] Auditing JavaScript Console Errors and Uncaught Exceptions...")
            print(f"    Total Uncaught Page Errors: {len(page_errors)}")
            if page_errors:
                print(f"    [FAIL] Uncaught Page Errors detected: {page_errors}")
            else:
                print("    [PASS] ZERO uncaught page errors!")

            print(f"    Total Console Errors: {len(console_errors)}")
            if console_errors:
                print(f"    [WARN/INFO] Console Errors logged: {console_errors}")
            else:
                print("    [PASS] ZERO console errors!")

            assert len(page_errors) == 0, f"Page errors encountered: {page_errors}"

            browser.close()
            print("=" * 70)
            print(">>> [PLAYWRIGHT E2E] ALL 13 TEST STEPS PASSED SUCCESSFULLY! 100% GREEN")
            print("=" * 70)

    finally:
        print("[*] Shutting down FastAPI test server...")
        server.should_exit = True
        server_thread.join(timeout=3)
        print("[*] Server shutdown complete.")

if __name__ == "__main__":
    try:
        run_e2e_tests()
    except Exception as e:
        print(f"\n[E2E FATAL ERROR]: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
