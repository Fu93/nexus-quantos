"""Exercise the one-file release with no checkout, server or network."""
import csv
import json
import subprocess
import sys

import pytest
from playwright.sync_api import expect

from scripts import audit_demo_universe as universe
from scripts import build_offline_case as package


def build(tmp_path):
    path = tmp_path / "no server" / "研究.html"
    subprocess.run([sys.executable, "-I", "-S", str(package.ROOT / "scripts" / "build_offline_case.py"),
                    "--out", str(path)], cwd=tmp_path, check=True)
    return path


def test_portable_output_is_reproducible_and_preserves_unrelated_documents(tmp_path):
    path = build(tmp_path)
    assert path.read_text(encoding="utf-8") == package.build()
    path.write_text("private research")
    with pytest.raises(subprocess.CalledProcessError):
        build(tmp_path)
    assert path.read_text() == "private research"


@pytest.mark.parametrize("width,lang", [(320, "zh"), (1280, "en")])
def test_downloads_reports_and_tour_survive_offline_copy(chromium_browser, tmp_path, width, lang):
    path = build(tmp_path)
    ctx = chromium_browser.new_context(offline=True, locale=lang, viewport={"width": width, "height": 900})
    page = ctx.new_page()
    errors = []
    ctx.on("request", lambda req: errors.append(req.url[:100])
           if req.url.startswith(("http:", "https:")) or (req.url.startswith("file:") and
                                                           not req.is_navigation_request()) else None)
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        # Use only the output bytes. There is no directory to resolve relative assets against.
        page.set_content(path.read_text(encoding="utf-8"))
        expect(page.locator("#counts")).to_contain_text("333")
        for sessions, ret, index in [(30, "0.00%", "-7.47%"), (60, "+0.92%", "-17.32%"), (120, "-1.63%", "-12.18%")]:
            page.locator(f'#window [data-n="{sessions}"]').click()
            expect(page.locator("#ret")).to_have_text(ret)
            expect(page.locator("#bm")).to_have_text(index)
            matched, gap = {30: ("0.00%", "0.00"), 60: ("+0.45%", "+0.47"), 120: ("-0.46%", "-1.16")}[sessions]
            expect(page.locator("#matched")).to_have_text(matched)
            expect(page.locator("#gap")).to_contain_text(gap)
            expect(page.locator("#plot-range")).to_contain_text("2026-12-21")
        expect(page.locator("#plot-note")).to_contain_text("5.30%")
        expect(page.locator("#plot-note")).to_contain_text("88")
        with page.expect_download() as data:
            page.locator("#download").click()
        rows = list(csv.DictReader(data.value.path().read_text().splitlines()))
        assert len(rows) == 120
        wealth = 1.0
        for i, row in enumerate(rows):
            if i:
                prev = rows[i-1]
                weight = float(prev["market_value_twd"]) / float(prev["total_equity_twd"])
                wealth *= 1 + weight * (float(row["taiex_close"]) / float(prev["taiex_close"]) - 1)
            assert float(row["matched_taiex_pct"]) == pytest.approx((wealth - 1)*100, abs=1e-8)
        expect(page.locator("#study-summary")).to_contain_text("11")
        expect(page.locator("#split-result")).to_contain_text("-15.05%")
        expect(page.locator("#split-result")).to_contain_text("6.137")
        page.locator("#order-assumptions summary").click()
        study = page.locator("#order-impact")
        expect(study).to_contain_text("33,270.50")
        expect(study.locator("dd")).to_have_text(["-15.20%", "1,167", "-12.12%", "95"])
        page.locator("#opening-priority").check()
        expect(study.locator("dd").first).to_have_text("-15.27%")
        page.locator("#wait-for-open").check()
        expect(study.locator("dd")).to_have_text(["-15.21%", "1,171", "-11.79%", "97"])
        page.locator("#opening-priority").uncheck()
        expect(study.locator("dd").first).to_have_text("-15.14%")
        page.locator("#order-year").select_option("2021")
        expect(study).to_contain_text("76,803.94")
        expect(page.locator("#year-result h4")).to_contain_text("2021")
        page.locator("#order-assumptions summary").click()
        expect(page.locator("#gate-text")).to_contain_text("35%")
        page.locator("#omit-link").click()
        picker = page.locator("#omit")
        expect(picker).to_have_value("2330")
        expect(page.locator("#omit-results")).to_be_visible()
        expect(page.locator("#omit-results dd").last).to_have_text("-4,255.46")
        rows = universe._read(package.SITE / universe.SUMMARY)
        for row in rows:
            picker.select_option(row["omitted_symbol"])
            actual = page.locator("#omit-results dd").all_inner_texts()
            assert actual == [f"{float(row[k]):+,.2f}" for k in ("static_remainder_twd", "rerun_net_twd")]
            note = page.locator("#omit-note").inner_text()
            assert all(row[key] in note for key in ("omitted_symbol", "changed_reasons", "entries"))
        page.locator("#lang").click()
        expect(picker).to_have_value("2881")
        expect(page.locator("#omit-note")).to_contain_text("Without" if lang == "zh" else "排除")
        page.locator("#lang").click()
        page.locator("#tour-audit summary").click()
        expect(page.locator(".tour-table")).to_contain_text("198,352.33")
        expect(page.locator(".tour-table")).to_contain_text("8,346.70")
        page.locator("details").filter(has=page.locator("#cost-note")).locator("summary").click()
        page.locator("#auction-evidence summary").click()
        expect(page.locator("#depth-coverage tbody tr")).to_have_count(5)
        expect(page.locator("#depth-errors tbody tr")).to_have_count(4)
        # Chromium throttles bursts above ten automatic downloads per second.
        for index, name in enumerate(package.TABLES):
            if index and index % 10 == 0:
                page.wait_for_timeout(1100)
            with page.expect_download() as output:
                filename = name.replace("/", "-")
                page.locator(f'a[download="{filename}"]').click()
            assert output.value.suggested_filename == filename
            assert output.value.path().read_bytes() == (package.SITE / name).read_bytes()
        for selector in ("#chart-link", "#tsmc-chart", "#portfolio"):
            with page.expect_popup() as popup:
                page.locator(selector).click()
            report = popup.value
            if selector == "#portfolio":
                expect(report.locator("h1")).to_have_text("Portfolio risk" if lang == "en" else "持倉風險分析")
                expect(report.locator("#plot svg path")).to_have_count(3)
            else:
                expect(report.locator("canvas").first).to_be_visible()
            report.close()
        expect(page.locator(".mast nav")).to_be_visible()
        expect(page.locator("main > section").first).to_have_id("surfaces")
        expect(page.locator("h1")).to_have_count(1)
        assert page.locator("nav a").evaluate_all(
            "links => links.every(link => document.getElementById(link.hash.slice(1)))")
        assert not page.locator("#trial").evaluate("el => el.open")
        expect(page.locator("#replay-lead")).to_contain_text("35%")
        expect(page.locator("#graph polyline").first).to_have_attribute("stroke-dasharray", "6 4")
        page.locator("#terminal-link").click()
        active = page.locator('#views [aria-pressed="true"]')
        expect(active).to_have_attribute("data-src", "terminal")
        expect(page.locator('#variants [aria-pressed="true"]')).to_have_attribute(
            "data-src", "phone" if width < 556 else "terminal")
        views = {"terminal": ["terminal", "soft", "phone", "ticket"],
                 "center": ["center", "overview", "decisions"], "studio": [], "research": [],
                 "data": [], "market": []}
        expect(page.locator("#views button")).to_have_count(len(views))
        for group, variants in views.items():
            page.locator(f'#views [data-src="{group}"]').click()
            expect(active).to_have_attribute("data-src", group)
            expect(page.locator("#variants button:visible")).to_have_count(len(variants))
            for subview in variants or [None]:
                caption = active.inner_text()
                if subview:
                    selected = page.locator(f'#variants [data-src="{subview}"]')
                    selected.click()
                    caption += " · " + selected.inner_text()
                page.locator("#screen").scroll_into_view_if_needed()
                page.locator("#screen").evaluate("img=>img.decode()")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.locator("#screen-link").click()
                expect(page.locator("#full")).to_be_visible()
                expect(page.locator("#full-caption")).to_have_text(caption)
                page.keyboard.press("Escape")
                expect(page.locator("#full")).not_to_be_visible()
        page.locator('#views [data-src="studio"]').click()
        page.locator("#workspace-next").click()
        expect(page.locator("#chart-save")).to_have_attribute("download", f"2603.{lang}.png")
        expect(page.locator("#chart-guide")).to_contain_text("27")
        page.locator("#lang").click()
        page.locator("#zoom").click()
        expect(page.locator("#full button")).to_contain_text("Close" if lang == "zh" else "關閉")
        page.locator("#full button").click()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors
    finally:
        ctx.close()


@pytest.mark.parametrize("width,lang", [(320, "zh"), (1280, "en")])
def test_opt_in_task_results_stay_local(chromium_browser, width, lang):
    ctx = chromium_browser.new_context(offline=True, locale=lang, reduced_motion="reduce",
                                       viewport={"width": width, "height": 900})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda req: errors.append(req.url) if req.url.startswith("http") else None)

    def answer(value):
        page.fill("#answer", value)
        page.click('#task [type="submit"]')
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    def export():
        with page.expect_download() as result:
            page.click("#save-trial")
        return json.loads(result.value.path().read_text())

    try:
        page.set_content(package.build())
        expect(page.locator("#task")).to_be_hidden()
        expect(page.locator("#start")).to_be_hidden()
        page.click("#trial summary")
        page.click("#start")
        answer("not a number")
        expect(page.locator("#question")).to_contain_text("1 / 3")
        page.click("#end-task")
        expect(page.locator("#finish")).to_be_hidden()
        page.click("#start")
        answer("35%")
        page.click('#limits [data-value="270"]')
        page.click("#submit")
        page.click("#submit")
        answer("1,234.02")
        page.click("#lang")
        page.click('#window [data-n="60"]')
        answer("+0.45%")
        trial = export()
        assert set(trial) == {"version", "run", "results"}
        assert [r["id"] for r in trial["results"]] == ["gate", "ticket", "exposure"]
        for result in trial["results"]:
            assert set(result) == {"id", "outcome", "seconds"}
            assert result["outcome"] == "correct" and result["seconds"] >= 0
        page.click("#start")
        page.click("#skip-task")
        answer("1234.02")
        answer("0.45")
        retry = export()
        assert retry["run"] != trial["run"]
        assert [r["outcome"] for r in retry["results"]] == ["skipped", "incorrect", "incorrect"]
        assert not errors
    finally:
        ctx.close()


@pytest.mark.parametrize("width", [320, 1280])
def test_chart_studio_png_and_interactive_pairs_offline(chromium_browser, width):
    ctx = chromium_browser.new_context(offline=True, locale="en", reduced_motion="reduce",
                                       viewport={"width": width, "height": 900})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda req: errors.append(req.url) if req.url.startswith("http") else None)
    try:
        page.set_content(package.build())
        page.click('nav a[href="#charts"]')
        print_view = page.locator("#chart-print")
        for code in ("2330", "2603"):
            page.click(f'#chart-symbols [data-code="{code}"]')
            for lang in ("en", "zh"):
                if page.locator("html").get_attribute("lang")[:2] != lang:
                    page.click("#lang")
                name = f"{code}.{lang}.png"
                print_view.scroll_into_view_if_needed()
                print_view.evaluate("img => img.decode()")
                expect(page.locator("#chart-spec")).to_contain_text(code)
                expect(page.locator("#chart-spec")).to_contain_text("×")
                assert print_view.evaluate("img => img.naturalWidth") >= 2048
                page.click("#chart-zoom")
                expect(page.locator("#full-caption")).to_contain_text(code)
                assert page.locator("#full img").get_attribute("src") == print_view.get_attribute("src")
                page.keyboard.press("Escape")
                with page.expect_download() as png:
                    page.click("#chart-save")
                assert png.value.suggested_filename == name
                assert png.value.path().read_bytes() == (package.SITE / name).read_bytes()
                with page.expect_popup() as popup:
                    page.click("#chart-open")
                report = popup.value
                expect(report.locator("#hud")).to_have_attribute("data-date", "2026-12-21")
                assert report.locator("html").get_attribute("lang").startswith(lang)
                assert code in report.title()
                report.close()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors
    finally:
        ctx.close()


@pytest.mark.parametrize("readme,lang", [("README.md", "en"), ("README.zh-TW.md", "zh")])
def test_readme_opens_the_matching_workspace_and_chart(chromium_browser, readme, lang):
    source = (package.ROOT / readme).read_text(encoding="utf-8")
    base = "https://fu93.github.io/nexus-quantos/"
    assets = {"": package.SITE / "index.html", "site.css": package.SITE / "site.css"}
    assets.update({name: package.SITE / name for name in package.SCRIPTS + package.CHARTS})
    assets.update({"showcase/" + name: package.ROOT / "docs/showcase" / name for name in package.WORKSPACES})

    def serve(route):
        key = route.request.url.removeprefix(base).split("?", 1)[0]
        if key in assets:
            route.fulfill(path=assets[key])
        else:
            route.abort()

    page = chromium_browser.new_page(offline=True, locale="en" if lang == "zh" else "zh-TW")
    page.route("**/*", serve)
    try:
        assert base + f"?lang={lang}#replay" in source
        page.goto(base + f"?lang={lang}#replay")
        expect(page.locator("#replay")).to_be_in_viewport()
        expect(page.locator("#trial")).not_to_have_attribute("open", "")
        page.goto(base + f"?lang={lang}#trial")
        expect(page.locator("#start")).to_be_visible()
        for name in ("terminal", "market", "center", "studio", "research", "data"):
            link = f"?lang={lang}&view={name}#surfaces"
            assert base + link in source
            page.goto(base + link)
            expect(page.locator('#views [aria-pressed="true"]')).to_have_attribute("data-src", name)
            image = page.locator("#screen")
            filename = "command" if name == "center" else name
            assert image.get_attribute("src").endswith(f"/{filename}-{lang}.png")
            image.scroll_into_view_if_needed()
            image.evaluate("img => img.decode()")
        for code in ("2330", "2603"):
            link = f"?lang={lang}&symbol={code}#charts"
            assert base + link in source
            page.goto(base + link)
            expect(page.locator("#chart-save")).to_have_attribute("download", f"{code}.{lang}.png")
            report = "2330_interactive.html" if (code, lang) == ("2330", "zh") else f"{code}.{lang}.html"
            assert page.locator("#chart-open").get_attribute("href").endswith(report)
    finally:
        page.close()
