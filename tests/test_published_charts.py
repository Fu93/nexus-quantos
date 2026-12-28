"""Use the files a visitor receives with the network disabled."""
import json
from pathlib import Path

from PIL import Image
import pytest


@pytest.mark.parametrize("code", ["2330", "2603"])
def test_chart_pairs_share_the_pattern_and_indicator_series(code):
    folder = Path(__file__).resolve().parents[1] / "docs/site"
    series = []
    for lang in ("en", "zh"):
        report = "2330_interactive.html" if (code, lang) == ("2330", "zh") else f"{code}.{lang}.html"
        source = (folder / report).read_text(encoding="utf-8")
        with Image.open(folder / f"{code}.{lang}.png") as png:
            metadata = json.loads(png.info["QuantOS"])
        pattern = json.loads(source.split("const xabcd = ")[1].split(";")[0])
        assert pattern == metadata["harmonic"]
        assert bool(pattern) == (code == "2603")
        series.append({key: json.loads(source.split(f"const {key}Data = ")[1].split(";")[0])
                       for key in ("ma20", "ma60", "ma120", "rsi", "macdHist")})
        assert all(rows and rows[-1]["time"] == metadata["data_date"] for rows in series[-1].values())
    assert series[0] == series[1]


@pytest.mark.parametrize("width,lang", [(320, "zh"), (1280, "en")])
def test_offline_weekly_keyboard_reanchor_and_export(chromium_browser, tmp_path, width, lang):
    from playwright.sync_api import expect

    path = Path(__file__).resolve().parents[1] / "docs/site" / f"2603.{lang}.html"
    ctx = chromium_browser.new_context(
        viewport={"width": width, "height": 840}, device_scale_factor=2 if width == 320 else 1,
        is_mobile=width == 320, has_touch=width == 320, offline=True,
    )
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.on("request", lambda req: errors.append(req.url) if req.url.startswith(("https:", "http:")) else None)
    try:
        page.set_content(path.read_text(encoding="utf-8"))
        wrapper = page.locator("#chart-wrapper")
        hud = page.locator("#hud")
        expect(hud).to_have_attribute("data-date", "2026-12-21")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        assert hud.bounding_box()["y"] + hud.bounding_box()["height"] <= wrapper.bounding_box()["y"] + 1
        assert page.evaluate("candleSeries.data().length") == 120
        assert page.evaluate("chart.options().localization.locale") == ("en-US" if lang == "en" else "zh-TW")
        if width == 320:
            assert page.evaluate("dailySeries.every(item => !item.options().lastValueVisible && !item.options().title)")
            assert page.evaluate("[...planPriceLines,...fairPriceLines].every(l => !l.options().axisLabelVisible)")
        assert page.evaluate("ma120Data.length > 0 && ma120Series.data().length === ma120Data.length")
        assert page.evaluate("xabcd.pattern === 'Butterfly' && harmonicSeries.data().length === 5")
        expect(hud).to_contain_text("MA120")
        page.locator("#btnMa").click()
        assert page.evaluate("[ma20Series,ma60Series,ma120Series].every(s => !s.options().visible)")
        page.locator("#btnMa").click()
        page.locator("#btnDetails").click()
        dialog = page.locator("#chartDetails")
        expect(dialog).to_be_visible()
        for token in ("Butterfly", "2026-10-27", "2026Q3", "43.69", "18.0", "14–18", "2026-11", "253.51"):
            expect(dialog).to_contain_text(token)
        page.keyboard.press("Escape")
        expect(dialog).not_to_be_visible()

        wrapper.focus()
        page.keyboard.press("Home")
        expect(hud).to_have_attribute("data-date", page.evaluate("dailyCandleData[0].time"))
        page.keyboard.press("End")
        expect(hud).to_have_attribute("data-date", "2026-12-21")
        # A resize or a programmatic crosshair movement has no pointer source.
        # The previous screen coordinate must not replace the keyboard selection.
        page.evaluate("""async () => {
          const old = dailyCandleData[49];
          chart.setCrosshairPosition(old.close, old.time, candleSeries);
          await new Promise(requestAnimationFrame);
        }""")
        expect(hud).to_have_attribute("data-date", "2026-12-21")
        page.locator("#btnAnchorMode").click()
        wrapper.focus()
        page.keyboard.press("ArrowLeft")
        expect(hud).to_have_attribute("data-date", page.evaluate("dailyCandleData.at(-2).time"))
        page.keyboard.press("Enter")
        expect(page.locator("#btnAnchorMode")).to_have_attribute("aria-pressed", "false")
        assert page.evaluate("avwapSeries.data().length") == 2
        page.locator("#tfWeekly").click()
        expect(page.locator("#btnCvd")).to_be_disabled()
        assert page.evaluate("dailySeries.every(s => !s.data().length)")
        assert page.evaluate("candleSeries.data().at(-1).time") == "2026-12-21"
        assert page.evaluate("volumeSeries.data().at(-1).value") == 10891691
        page.locator("#tfDaily").click()
        expect(page.locator("#btnCvd")).to_be_enabled()
        assert page.evaluate("avwapSeries.data().length") == 2
        assert page.evaluate("dailyCandleData.length === volumeSeries.data().length")
        assert page.evaluate("ma120Series.data().length === ma120Data.length && harmonicSeries.data().length === 5")
        page.locator("#btnFit").click()
        page.locator(".btn-export").scroll_into_view_if_needed()
        before = page.evaluate("chart.timeScale().getVisibleLogicalRange()")
        with page.expect_download() as event:
            page.locator(".btn-export").click()
        target = tmp_path / "chart.png"
        event.value.save_as(target)
        assert "2603" in event.value.suggested_filename
        with Image.open(target) as chart:
            assert chart.size == (3840, 2160)
            assert chart.getpixel((2, 2))[:3] == (255, 200, 87)
        after = page.evaluate("chart.timeScale().getVisibleLogicalRange()")
        assert before == pytest.approx(after, abs=0.1)
        assert not errors
    finally:
        ctx.close()
