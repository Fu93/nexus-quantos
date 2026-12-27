"""Exercise the one-file release with no checkout, server or network."""
import subprocess
import sys

from playwright.sync_api import expect
import pytest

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
        expect(page.locator("#counts")).to_contain_text("329")
        expect(page.locator("#study-summary")).to_contain_text("11")
        page.locator("#tour-audit summary").click()
        expect(page.locator(".tour-table")).to_contain_text("200,603.58")
        expect(page.locator(".tour-table")).to_contain_text("1,999.63")
        page.locator("details").filter(has=page.locator("#cost-note")).locator("summary").click()
        for name in package.TABLES:
            with page.expect_download() as output:
                page.locator(f'a[download="{name}"]').click()
            assert output.value.suggested_filename == name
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
        for index in range(3):
            page.locator("#views button").nth(index).click()
            page.locator("#screen").scroll_into_view_if_needed()
            page.locator("#screen").evaluate("img=>img.decode()")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors
    finally:
        ctx.close()
