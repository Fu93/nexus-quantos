"""Reproduce the public charts from the derived records without network access."""
import csv
from functools import partial
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Thread
from urllib.parse import urlsplit

import pytest

from scripts.run_holdout import canonical, summarize
from scripts.verify_holdout import FILES, RULES, check_fills, verify

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "docs/site"


def test_derived_ledger_and_paired_intervals_are_reproducible(tmp_path):
    result = verify(SITE)
    assert result["summary"] == summarize(result["blocks"])
    assert (result["draws"], result["seed"], result["fit_sessions"]) == (10_000, 20261226, 120)
    for block in result["blocks"]:
        fit = block["fit"]
        assert fit["stop"] in (1.5, 2, 2.5, 3) and fit["hold"] in (10, 20, 30, 40)
        assert block["primary"]["signals"] == block["double_slip"]["signals"] == block["rolling"]["signals"]
    # A visitor with only Python (no pip dependencies) can audit the daily files.
    check = subprocess.run(
        [sys.executable, "-I", "-S", str(ROOT / "scripts/verify_holdout.py")],
        cwd=tmp_path, text=True, capture_output=True, check=True, timeout=30,
    )
    assert str(result["test_sessions"]) in check.stdout and not list(tmp_path.iterdir())


def test_checks_balances_even_if_someone_recomputes_fingerprints(tmp_path):
    for file in (*FILES, "holdout.js"):
        shutil.copyfile(SITE / file, tmp_path / file)
    name = "holdout_daily.csv"
    ledger = tmp_path / name
    with ledger.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    rows[1]["cash_cents"] = str(int(rows[1]["cash_cents"]) + 1)
    with ledger.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    with pytest.raises(ValueError, match="Content changed"):
        verify(tmp_path)
    target = tmp_path / "holdout.js"
    prefix = "window.QUANTOS_HOLDOUT = "
    report = json.loads(target.read_text().removeprefix(prefix).removesuffix(";\n"))
    report["files"][name] = hashlib.sha256(ledger.read_bytes()).hexdigest()
    target.write_text(prefix + canonical(report) + ";\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Bad balance"):
        verify(tmp_path)


@pytest.mark.parametrize("change,reason", [
    ({"symbol": "0000"}, "roster"),
    ({"shares": "0"}, "Invalid shares"),
    ({"entry_drag_cents": "-1"}, "Invalid shares"),
    ({"reference_cents": "0"}, "Unreconciled fill"),
])
def test_bad_exit_cannot_hide_behind_correct_annual_totals(change, reason):
    with (SITE / "holdout_fills.csv").open(encoding="utf-8", newline="") as stream:
        fill = next(csv.DictReader(stream))
    dates = sorted({fill[k] for k in ("signal_date", "entry_date", "exit_date")})
    with pytest.raises(ValueError, match=reason):
        check_fills([fill | change], [{"date": d} for d in dates], [fill["symbol"]], {})


@pytest.fixture(scope="module")
def pages_origin(tmp_path_factory):
    """Match the Pages workflow, with only static assets on a private port."""
    staging = tmp_path_factory.mktemp("pages")
    shutil.copytree(SITE, staging, dirs_exist_ok=True)
    (staging / "assets").mkdir()
    for image in (ROOT / "docs/assets").glob("*.png"):
        shutil.copyfile(image, staging / "assets" / image.name)
    handler = partial(SimpleHTTPRequestHandler, directory=str(staging))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join(timeout=5)


@pytest.mark.parametrize("asset,code", [("auction.js", "window.QUANTOS_AUCTION = {protocol: 3}"), ("depth.js", "")])
def test_mixed_page_revisions_cannot_publish_old_data_under_new_labels(chromium_browser, pages_origin, asset, code):
    from playwright.sync_api import expect

    page = chromium_browser.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.route(f"{pages_origin}/auction/{asset}",
                   lambda route: route.fulfill(status=200, body=code, content_type="text/javascript"))
        page.goto(f"{pages_origin}/?lang=en#study")
        expect(page.locator("#research-refresh")).to_be_visible()
        expect(page.locator("#study-summary")).to_contain_text("-15.21%")
        if asset == "auction.js":
            expect(page.locator("#auction")).to_be_hidden()
            expect(page.locator("#auction-plot")).to_be_hidden()
        else:
            expect(page.locator("#auction-arm option")).to_have_count(24)
            page.locator("#auction-evidence summary").click()
            expect(page.locator("#depth-diagnostic")).to_be_hidden()
            expect(page.locator('a[href="auction/claims.csv"]')).to_be_visible()
        assert not errors
    finally:
        page.close()


@pytest.mark.parametrize("width,lang", [(1440, "en"), (320, "zh")])
def test_offline_research_controls_match_all_reported_years(chromium_browser, pages_origin, width, lang, tmp_path):
    data = verify(SITE)
    context = chromium_browser.new_context(
        viewport={"width": width, "height": 900}, reduced_motion="reduce", service_workers="block",
    )
    errors = []

    def local_only(route):
        if urlsplit(route.request.url).netloc != urlsplit(pages_origin).netloc:
            errors.append("External request")
            route.abort()
        else:
            route.continue_()

    try:
        context.route("**/*", local_only)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("requestfailed", lambda req: errors.append(req.url))
        page.set_default_timeout(10_000)
        page.goto(f"{pages_origin}/?lang={lang}#study")
        scenarios = page.evaluate("window.QUANTOS_AUCTION.comparison")
        assert len(scenarios) == page.locator("#auction-arm option").count() == 24
        for key, scenario in scenarios.items():
            page.locator("#auction-arm").select_option(key)
            assert f"{scenario['mean']:+.2f}%" in page.locator("#auction-mean").inner_text()
            values = page.locator("#auction-years div span:last-child").all_text_contents()
            assert values == [f"{value:+.2f}%" for value in scenario["annual"]]
            assert f"{scenario['zero_mean']:+.2f}%" in page.locator("#auction-stress").inner_text()
            assert f"{scenario['max_participation_pct']:.2f}%" in page.locator("#auction-stress").inner_text()
            assert f"{scenario['over_10pct']:,} / {scenario['sides']:,}" in page.locator("#auction-stress").inner_text()
        fixed = scenarios["primary"]
        assert f"{fixed['mean']:+.2f}%" in page.locator("#auction-result").inner_text()
        assert f"{100 * fixed['first10']/fixed['entries']:.2f}%" in page.locator("#auction-bias").inner_text()
        page.locator("#auction-evidence summary").click()
        snapshots = page.evaluate("window.QUANTOS_DEPTH")
        assert len(snapshots) == page.locator("#depth-session option").count() >= 2
        assert page.locator("#depth-session").input_value() == snapshots[-1]["session"]
        for row in snapshots[::-1]:
            page.locator("#depth-session").select_option(row["session"])
            assert f"{row['test_samples']:,}" in page.locator("#depth-note").inner_text()
            assert f"{row['depth']['1']['sides']//2:,} / {row['roster']:,}" in page.locator("#depth-note").inner_text()
            assert f"{row['depth']['50']['unfilled_pct']:.2f}%" in page.locator("#depth-coverage").inner_text()
            for key in ("zero", "unit", "median", "fitted"):
                assert f"{row[key]['mae_bp']:.2f}" in page.locator("#depth-errors").inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        years = page.locator("#years button")
        assert years.count() == 11
        assert str(data["symbols"]) in page.locator("#study-method").inner_text()
        page.locator("#friction summary").click()
        for rule in RULES:
            page.locator(f'#rules button[data-rule="{rule}"]').click()
            stats = data["summary"][rule]
            assert page.locator("#study-summary strong").inner_text() == f"{stats['return_pct']['mean']:+.2f}%"
            breakdown = page.locator("#cost-breakdown dd").all_inner_texts()
            assert len(breakdown) == 5 and breakdown[-1] == f"{stats['return_pct']['mean']:+.2f}%"
            assert sum(float(v[:-1]) for v in breakdown[:-1]) == pytest.approx(float(breakdown[-1][:-1]), abs=.025)
            for option, metric in (("taiex", "vs_taiex_pp"), ("scaled", "vs_scaled_pp"), ("cash", "return_pct")):
                page.select_option("#control", option)
                assert page.locator("#years button b").all_inner_texts() == [
                    f"{b[rule][metric]:+.2f}" for b in data["blocks"]
                ]
                assert f"{stats[metric]['low']:+.2f}" in page.locator("#study-summary").inner_text()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        years.first.focus()
        page.keyboard.press("Enter")
        assert years.first.get_attribute("aria-pressed") == "true"
        first = data["blocks"][0]
        assert first["fit_end"] in page.locator("#year-result").inner_text()
        assert f"{first['rolling']['closed_cost_cents'] / 100:,.2f}" in page.locator("#year-result").inner_text()
        page.locator("#lang").click()
        assert page.locator("html").get_attribute("lang") == ("zh-Hant" if lang == "en" else "en")
        assert page.locator("#control").input_value() == "cash"
        assert page.locator("#depth-session").input_value() == snapshots[0]["session"]
        assert first["start"] in page.locator("#year-result").inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        for file in FILES:
            with page.expect_download() as download:
                page.locator(f'#study a[download][href="{file}"]').click()
            download.value.save_as(tmp_path / file)
            assert (tmp_path / file).read_bytes() == (SITE / file).read_bytes()
        assert not errors
    finally:
        context.close()


def test_opening_assumption_is_separate_and_matches_all_original_primary_blocks():
    with (SITE / "holdout_opening.csv").open(encoding="utf-8") as f:
        comparisons = list(csv.DictReader(f))
    published = verify(SITE)
    assert len(comparisons) == len(published["blocks"]) == 11
    for row, block in zip(comparisons, published["blocks"], strict=True):
        assert int(row["year"]) == block["year"]
        for key in ("entries", "exits", "closed_cost_cents", "net_cents", "return_pct"):
            assert float(row["original_" + key]) == block["primary"][key]
        assert int(row["no_priority_net_cents"]) - int(row["original_net_cents"]) == int(row["delta_cents"])
        assert int(row["no_priority_net_cents"]) < 0
        assert int(row["original_delayed_entries"]) == block["primary"]["delayed_entries"]
        for arm, before, change in (
            ("expiry_only", "original", "expiry_delta_cents"),
            ("day_order", "no_priority", "day_order_delta_cents"),
        ):
            cents = int(row[arm + "_net_cents"])
            assert cents < 0 and int(row[arm + "_delayed_entries"]) == 0
            assert cents - int(row[before + "_net_cents"]) == int(row[change])
            assert float(row[arm + "_return_pct"]) == pytest.approx(cents / published["initial_twd"])
        assert float(row["no_priority_return_pct"]) == pytest.approx(
            int(row["no_priority_net_cents"]) / published["initial_twd"]
        )
    assert [(r["year"], r["delta_cents"]) for r in comparisons if int(r["delta_cents"])] == [("2021", "7680394")]
    assert sum(int(r["queue_rejections"]) for r in comparisons) == 27
    assert sum(int(r["day_order_queue_rejections"]) for r in comparisons) == 26
    assert sum(int(r["day_order_expired"]) for r in comparisons) == 6
    assert sum(int(r["day_order_entries"]) for r in comparisons) == 1167
    assert sum(int(r["original_delayed_entries"]) for r in comparisons) == 3
    assert [(r["year"], r["day_order_delta_cents"]) for r in comparisons if int(r["day_order_delta_cents"])] == [
        ("2022", "-2946197"), ("2025", "-3327050"),
    ]


def test_2025_correction_keeps_preselected_parameters_and_excludes_the_nonpositive_stop():
    data = verify(SITE)
    last = data["blocks"][-1]
    assert (last["year"], last["fit"]["stop"], last["fit"]["hold"]) == (2025, 3., 10)
    assert last["rolling"]["entry_decisions"]["bad_stop"] == 1
    assert last["rolling"]["net_cents"] == -67_282_587
    with (SITE / "holdout_fills.csv").open(encoding="utf-8") as f:
        delayed = [r for r in csv.DictReader(f) if r["symbol"] == "6919" and r["signal_date"] == "2025-07-11"]
    # The unadjusted historical protocol retains the two-ATR sensitivity.
    # The three-ATR rolling alternative implied a negative stop on resumption.
    assert {leg["rule"] for leg in delayed} == {"primary", "double_slip"}
    assert all(leg["entry_date"] == "2025-07-21" for leg in delayed)


def test_opening_comparison_rejects_modified_cents_and_retries_without_replacing_the_study(
    chromium_browser, pages_origin,
):
    from playwright.sync_api import expect

    context = chromium_browser.new_context(viewport={"width": 390, "height": 900}, reduced_motion="reduce")
    page = context.new_page()
    try:
        url = f"{pages_origin}/holdout_opening.csv"
        original = (SITE / "holdout_opening.csv").read_text(encoding="utf-8")
        changed = original.replace("-3327050", "-3327049")
        assert changed != original
        page.route(url, lambda route: route.fulfill(status=200, body=changed, content_type="text/csv"))
        page.goto(f"{pages_origin}/?lang=en#study")
        toggle = page.locator("#order-assumptions summary")
        toggle.click()
        impact = page.locator("#order-impact")
        expect(impact).to_contain_text("unavailable")
        expect(impact.locator("dd")).to_have_count(0)
        expect(page.locator("#study-summary")).to_contain_text("-15.21%")

        page.unroute(url)
        toggle.click()
        toggle.click()
        expect(impact).to_contain_text("33,270.50")
        page.locator("#years button").nth(7).click()
        expect(page.locator("#order-year")).to_have_value("2022")
        expect(impact).to_contain_text("29,461.97")
        page.locator("#rules button[data-rule=rolling]").click()
        expect(impact).to_be_hidden()
        page.locator("#years button").last.click()
        expect(page.locator("#year-result")).to_contain_text("6919")
        expect(page.locator("#study-summary")).to_contain_text("-7.19%")
    finally:
        context.close()


def test_opening_snapshot_matches_published_bytes():
    html = (SITE / "index.html").read_text(encoding="utf-8")
    snapshot = html.split('<script id="opening-data" type="text/csv">', 1)[1].split("</script>", 1)[0]
    assert snapshot.encode("ascii") == (SITE / "holdout_opening.csv").read_bytes()


@pytest.mark.parametrize("changed", [False, True])
def test_first_expansion_after_disconnect_keeps_integrity(chromium_browser, pages_origin, changed):
    from playwright.sync_api import expect

    context = chromium_browser.new_context(viewport={"width": 360, "height": 800}, reduced_motion="reduce")
    page = context.new_page()
    try:
        page.goto(f"{pages_origin}/?lang=en#study")
        context.set_offline(True)
        attempted = []
        page.on("request", lambda req: attempted.append(req.url) if req.url.startswith("http") else None)
        if changed:
            page.locator("#opening-data").evaluate(
                "node => node.textContent = node.textContent.replace('-3327050', '-3327049')"
            )
        page.locator("#order-assumptions summary").click()
        impact = page.locator("#order-impact")
        if changed:
            expect(impact).to_contain_text("unavailable")
            expect(impact.locator("dd")).to_have_count(0)
        else:
            expect(impact).to_contain_text("33,270.50")
            page.locator("#order-year").select_option("2022")
            expect(impact).to_contain_text("29,461.97")
            with page.expect_download() as download:
                page.locator('a[download="holdout_opening.csv"]').click()
            assert download.value.path().read_bytes() == (SITE / "holdout_opening.csv").read_bytes()
        assert not [url for url in attempted if "holdout_opening.csv" in url]
    finally:
        context.close()
