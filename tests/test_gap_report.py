"""The exported gap ledger is verifiable, offline, and contains no forward estimates."""
from argparse import Namespace
import csv
from datetime import date, timedelta
import json
from statistics import fmean
from types import SimpleNamespace

from playwright.sync_api import expect
import pytest

from core import macro_cross_asset
from tools.build_gap_report import MARKER, export, generate


@pytest.fixture
def audit():
    # The 60 known outcomes include a large miss and an alternating baseline win.
    first = date(2026, 5, 1)
    sessions = [first + timedelta(days=i) for i in range(300) if (first + timedelta(days=i)).weekday() < 5]
    entries = []
    for i in range(120, 180):
        prior = sessions[i].isoformat()
        actual = 50 if i % 2 else -20
        estimate = -100 if i == 165 else 45 if i % 2 else 10
        entries.append({
            "first_training_open": sessions[i-119].isoformat(), "last_training_open": prior,
            "feature_date": prior, "target_date": sessions[i+1].isoformat(),
            "index_close": 20000, "index_open": 20000 + 2*actual,
            "estimate_bps": estimate, "actual_bps": actual, "absolute_error_bps": abs(estimate - actual),
            "unchanged_error_bps": abs(actual),
        })
    return {"training": 120, "holdouts": 60, "observations": entries, "features": ["TSM","SOXX","QQQ"],
            "mae_bps": fmean(r["absolute_error_bps"] for r in entries),
            "unchanged_mae_bps": fmean(r["unchanged_error_bps"] for r in entries),
            "target_date": "2099-01-01", "estimate_points": 99.99}


@pytest.mark.parametrize("field,value", [
    ("last_training_open", "2099-01-01"), ("target_date", "2026-01-10"),
    ("feature_date", "</script>"), ("index_open", float("nan")), ("index_close", 0),
    ("estimate_bps", -100), ("actual_bps", 0), ("absolute_error_bps", -5),
    ("unchanged_error_bps", 1),
])
def test_reject_an_inconsistent_observation_without_overwriting(audit, field, value, tmp_path):
    file = tmp_path / "reports" / "audit.html"
    export(audit, file)
    original = file.read_bytes()
    assert original.startswith(MARKER) and b"2099-01-01" not in original and b"estimate_points" not in original
    audit["observations"][2][field] = value
    with pytest.raises(ValueError):
        export(audit, file)
    assert file.read_bytes() == original


def test_cli_requires_complete_rows_and_a_dedicated_destination(monkeypatch, audit, capsys, tmp_path):
    from main import cmd_macro

    file = tmp_path / "gap.html"
    result = SimpleNamespace(gap_audit=audit, source="OFFLINE_CACHE", status="OK", to_dict=lambda: {"gap_audit":audit})
    monkeypatch.setattr(macro_cross_asset.MacroCrossAssetEngine, "analyze", lambda *a,**k: result)
    args = Namespace(html=str(file), json=True, offline=True)
    cmd_macro(args)
    assert json.loads(capsys.readouterr().out)["gap_audit"] == audit
    assert file.read_bytes().startswith(MARKER)
    file.write_text("my data")
    with pytest.raises(SystemExit):
        cmd_macro(args)
    assert json.loads(capsys.readouterr().out)["status"] == "EXPORT_FAILED"
    assert file.read_text() == "my data"
    with pytest.raises(ValueError):
        export({**audit, "observations": audit["observations"][:-1]}, tmp_path / "incomplete.html")
    with pytest.raises(ValueError):
        generate({**audit, "mae_bps": 0})


@pytest.mark.parametrize("width", [320, 1280])
def test_compare_opens_in_both_languages_and_export(chromium_browser, tmp_path, audit, width):
    page = chromium_browser.new_page(viewport={"width":width,"height":910})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda req: errors.append(req.url))
    page.context.set_offline(True)
    try:
        page.set_content(generate(audit))
        expect(page.locator("#plot polyline")).to_have_count(2)
        expect(page.locator("#day")).to_have_text(audit["observations"][45]["target_date"])
        expect(page.locator("#worst")).to_have_text("1.50%")
        expect(page.locator("#wins")).to_have_text("29 / 60")
        page.locator("#lang").click()
        expect(page.locator("h1")).to_have_text("Taiwan opening gaps")
        page.locator("#errors").click()
        expect(page.locator("#plot rect")).to_have_count(120)
        page.locator("#session").press("End")
        expect(page.locator("#day")).to_have_text(audit["observations"][-1]["target_date"])
        page.locator("summary").click()
        page.locator("#misses").check()
        expect(page.locator("#rows tr")).to_have_count(31)
        page.locator("#rows button").first.click()
        expect(page.locator("#day")).to_have_text(audit["observations"][-2]["target_date"])
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        with page.expect_download() as downloaded:
            page.locator("#csv").click()
        target = tmp_path / "audit.csv"
        downloaded.value.save_as(target)
        with target.open(encoding="utf-8",newline="") as handle:
            rows = list(csv.DictReader(handle))
        assert len(rows) == 60 and rows[45]["absolute_error_bps"] == "150"
        assert not errors
    finally:
        page.close()
