"""One TXO expiry from the command line to the downloadable chain."""
import csv
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect
import pytest


def open_options(page, command="DERIV", lang="en"):
    page.goto(f"/terminal?lang={lang}&symbol=2603")
    expect(page.locator("#terminalMode")).to_have_text("DEMO · PAPER")
    bar = page.locator("#cmdInput")
    bar.fill(command)
    bar.press("Enter")
    expect(page.locator("#derivPcRatioText")).to_have_text("55.56%", timeout=15_000)
    return page.locator("#txoBoard")


@pytest.mark.parametrize("lang,width", [("zh-TW", 320), ("en", 1440)])
def test_ladder_smile_and_export(desk, tmp_path, lang, width):
    desk.set_viewport_size({"width": width, "height": 920})
    panel = open_options(desk, lang=lang)
    fits_panel = "e => e.scrollWidth <= e.clientWidth"
    assert panel.evaluate(fits_panel)
    choose = desk.locator("#txoSeries")
    expect(choose.locator("option")).to_have_count(9)
    expect(choose).to_have_value("202612W4")
    expect(desk.locator("#txoSource")).to_contain_text("38,667.49")
    ladder = desk.locator("#derivStrikeTableBody")
    expect(ladder.locator("tr")).to_have_count(169)
    selected = ladder.locator("tr[data-selected]")
    for button, strike in [
        ("derivCallWallStrikeJump", "42900"), ("derivPutWallStrikeJump", "38000"),
        ("derivMaxPainPointJump", "38000"), ("txoNearest", "38700"),
    ]:
        desk.locator("#" + button).click()
        expect(selected).to_have_attribute("data-strike", strike)
        expect(selected.locator("td").first).to_be_in_viewport()

    desk.locator("#btnDerivViewSVI").click()
    expect(desk.locator("#sviAtmVolVal")).to_have_text("40.29%", timeout=15_000)
    expect(desk.locator("#txoCurve svg circle")).to_have_count(31)
    expect(desk.locator("#derivSviTableBody tr")).to_have_count(31)
    assert panel.evaluate(fits_panel)
    desk.locator("#btnDerivViewGreeks").click()
    expect(desk.locator("#derivGreeksTableBody tr")).to_have_count(31)
    choose.select_option("202706")
    expect(panel).to_contain_text("NO_VERIFIED_FORWARD", timeout=15_000)
    expect(desk.locator("#derivGreeksTableBody")).to_have_count(0)
    desk.locator("#btnDerivViewOI").click()
    expect(ladder.locator("tr")).to_have_count(156)
    with desk.expect_download() as download:
        desk.locator("#txoCsv").click()
    name = "TXO-2026-12-22-202706.csv"
    assert download.value.suggested_filename == name
    download.value.save_as(tmp_path / name)
    with (tmp_path / name).open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == len({r["strike"] for r in rows}) == 156
    assert {r["contract_month"] for r in rows} == {"202706"}
    for field in ("call_iv_pct", "put_iv_pct", "call_delta", "put_delta", "forward_price"):
        assert {r[field] for r in rows} == {""}


def test_late_chain_and_wrong_model_never_replace_the_selected_expiry(desk):
    panel = open_options(desk, "GREEKS")
    expect(desk.locator("#derivGreeksTableBody tr")).to_have_count(31, timeout=15_000)
    choose = desk.locator("#txoSeries")
    # Hold the actual HTTP response until the next selection finishes.
    desk.evaluate("""() => {
        const normal = window.fetch.bind(window);
        const barrier = new Promise(resolve => { window.releaseJune = resolve; });
        window.fetch = async (url, ...args) => {
            const response = await normal(url, ...args);
            if (!String(url).includes("derivatives_surface?expiry=202706")) return response;
            const json = await response.json();
            await barrier;
            window.juneReleased = true;
            return {ok: response.ok, json: async () => json};
        };
    }""")
    with desk.expect_request("**/derivatives_surface?*"):
        choose.select_option("202706")
    expect(desk.locator("#txoCsv")).to_be_disabled()
    expect(desk.locator("#derivGreeksTableBody")).to_have_count(0)
    desk.route("**/derivatives/svi_surface?*", lambda route: route.fulfill(
        json={"status": "success", "trade_date": "2026-12-21", "contract_month": "202612W4"}
    ), times=1)
    with desk.expect_request("**/derivatives_surface?*") as request:
        choose.select_option("202612W4")
    assert parse_qs(urlsplit(request.value.url).query) == {
        "as_of_date": ["2026-12-22"], "expiry": ["202612W4"],
    }
    expect(panel).to_contain_text("UNVERIFIED_MODEL")
    desk.evaluate("window.releaseJune()")
    desk.wait_for_function("window.juneReleased === true")
    expect(choose).to_have_value("202612W4")
    expect(panel).to_contain_text("UNVERIFIED_MODEL")
    expect(desk.locator("#txoCurve svg")).to_have_count(0)
    desk.locator("#btnDerivViewOI").click()
    expect(desk.locator("#derivStrikeTableBody tr")).to_have_count(169)
    expect(desk.locator("#txoCsv")).to_be_enabled()

    def wrong_total(route):
        data = route.fetch().json()
        data["data"]["total_put_oi"] += 1
        route.fulfill(json=data)

    desk.route("**/derivatives_surface", wrong_total, times=1)
    desk.locator("#txoReload").click()
    expect(panel).to_contain_text("UNVERIFIED_CHAIN")
    expect(desk.locator("#derivStrikeTableBody")).to_have_count(0)
    expect(desk.locator("#txoCsv")).to_be_disabled()


def test_a_reconciled_snapshot_must_have_matching_report_totals(desk):
    panel = open_options(desk, "DERIV")
    expect(desk.locator("#derivPcRatioText")).to_have_text("55.56%")

    def mark_verified(route):
        payload = route.fetch().json()
        data = payload["data"]
        data["report_source"] = "TAIFEX_OPENAPI"
        data["session_report"] = {
            "source": "TAIFEX_OPENAPI", "chain_digest": "a" * 64, "rows": 338, "call_volume": 154404,
            "put_volume": 127586, "call_oi": 77219, "put_oi": 42904,
        }
        route.fulfill(json=payload)

    desk.route("**/derivatives_surface", mark_verified, times=1)
    desk.locator("#txoReload").click()
    expect(panel).to_contain_text("UNVERIFIED_CHAIN")
    expect(panel).to_contain_text("quantos sync --type options")
    expect(desk.locator("#txoSeries")).to_be_disabled()
    expect(desk.locator("#txoCsv")).to_be_disabled()
    expect(desk.locator("#derivStrikeTableBody")).to_have_count(0)
    desk.locator("#txoReload").click()
    expect(desk.locator("#derivPcRatioText")).to_have_text("55.56%")
    expect(desk.locator("#txoCsv")).to_be_enabled()


def test_a_fit_from_a_different_import_cannot_replace_current_values(desk):
    def changed(route):
        payload = route.fetch().json()
        payload["session_report"] = {"chain_digest": "a" * 64}
        route.fulfill(json=payload)

    desk.route("**/derivatives/svi_surface?*", changed, times=1)
    panel = open_options(desk, "GREEKS")
    expect(panel).to_contain_text("UNVERIFIED_MODEL", timeout=15_000)
    expect(desk.locator("#derivGreeksTableBody")).to_have_count(0)
    expect(desk.locator("#txoCsv")).to_be_enabled()
