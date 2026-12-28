# -*- coding: utf-8 -*-
"""Fundamental coverage must be measured against the full tracked universe.

These tests pin the 2026-10-18 contract:
- ``universe_100`` is a fast daily scope, never the denominator for coverage.
- Missing credentials/data make the status ``partial``/``unavailable`` with a
  named reason; they never make a run look complete.
- The daily refresh report reads the same status instead of printing
  "資料庫完整" after only covering universe_100.
"""
from datetime import date
import json
import sys
from types import SimpleNamespace

import pytest

from core import fundamental_coverage as fc


@pytest.fixture(autouse=True)
def fixed_filing_calendar(monkeypatch):
    monkeypatch.setattr("core.market_time.market_today", lambda: date(2026, 11, 13))


def _write_json(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return str(path)


def _sources(yfinance=False, finmind=False):
    return {"yfinance": yfinance, "yfinance_module": yfinance, "uv": False,
            "finmind_token": finmind}


def test_full_scope_uses_name_map_not_universe_100(tmp_path, monkeypatch):
    name_map = _write_json(tmp_path / "name_map.json", {
        "2330": "台積電", "2454": "聯發科", "2317": "鴻海",
    })
    universe_100 = _write_json(tmp_path / "universe_100.json", [{"code": "2330"}])

    monkeypatch.delenv("QUANTOS_EXTRA_UNIVERSE_CODES", raising=False)
    assert fc.select_codes(full=True, name_map_path=name_map,
                           universe_100_path=universe_100) == ["2330", "2454", "2317"]
    assert fc.select_codes(full=False, name_map_path=name_map,
                           universe_100_path=universe_100) == ["2330"]
    monkeypatch.setenv("QUANTOS_EXTRA_UNIVERSE_CODES", "0050")
    assert fc.select_codes(full=False, name_map_path=name_map,
                           universe_100_path=universe_100) == ["2330", "0050"]
    assert fc.select_codes(full=True, codes=["1101", "1101", "2330"],
                           name_map_path=name_map,
                           universe_100_path=universe_100) == ["1101", "2330"]


def test_partial_coverage_has_missing_counts_and_reason(tmp_path):
    roe = _write_json(tmp_path / "roe.json", {"2330": [["2026-08", 25.0]],
                                               "2454": [["2026-08", 20.0]]})
    fs = _write_json(tmp_path / "fs.json", {"2330": [["2026-08", 8]]})

    st = fc.compute_status(["2330", "2454", "2317"], roe_path=roe, fs_path=fs,
                           sources=_sources(), run_scope="full",
                           scope_codes=["2330", "2454", "2317"],
                           scanned=3, attempted=3, fetched=1)

    assert st["status"] == "partial"
    assert st["universe_size"] == 3
    assert st["both_covered"] == 1
    assert st["missing_both"] == 2
    assert st["missing_roe"] == 1
    assert st["missing_fscore"] == 2
    assert st["run_scope_missing"] == 2
    assert st["coverage_pct"] == pytest.approx(33.33)
    assert "PARTIAL_COVERAGE:1/3" in st["reason"]
    assert "YFINANCE_UNAVAILABLE" in st["reason"]
    assert "FINMIND_TOKEN_MISSING" in st["reason"]
    assert fc.format_status(st).startswith("[PARTIAL]")
    assert not fc.is_complete(st)


def test_complete_requires_every_tracked_code_to_have_both_series(tmp_path):
    roe = _write_json(tmp_path / "roe.json", {"2330": [["2026-08", 25.0]]})
    fs = _write_json(tmp_path / "fs.json", {"2330": [["2026-08", 8]]})

    st = fc.compute_status(["2330"], roe_path=roe, fs_path=fs,
                           sources=_sources(finmind=True), run_scope="full")
    assert st["status"] == "complete"
    assert st["missing_both"] == 0
    assert fc.is_complete(st)

    # An empty series is not coverage; do not count the key alone.
    with open(fs, "w", encoding="utf-8") as f:
        json.dump({"2330": []}, f)
    st = fc.compute_status(["2330"], roe_path=roe, fs_path=fs,
                           sources=_sources(finmind=True), run_scope="full")
    assert st["status"] == "partial"
    assert st["both_covered"] == 0
    assert "PARTIAL_COVERAGE:0/1" in st["reason"]


def test_no_fundamentals_is_unavailable_not_complete(tmp_path):
    roe = _write_json(tmp_path / "roe.json", {})
    fs = _write_json(tmp_path / "fs.json", {})
    st = fc.compute_status(["2330", "2454"], roe_path=roe, fs_path=fs,
                           sources=_sources(), run_scope="full")
    assert st["status"] == "unavailable"
    assert st["both_covered"] == 0
    assert "NO_FUNDAMENTALS" in st["reason"]
    assert not fc.is_complete(st)


def test_empty_universe_is_unavailable(tmp_path):
    roe = _write_json(tmp_path / "roe.json", {"2330": [["2026-08", 25.0]]})
    fs = _write_json(tmp_path / "fs.json", {"2330": [["2026-08", 8]]})
    st = fc.compute_status([], roe_path=roe, fs_path=fs,
                           sources=_sources(), run_scope="full")
    assert st["status"] == "unavailable"
    assert "UNIVERSE_EMPTY" in st["reason"]


def test_status_file_round_trip(tmp_path):
    status = {"schema_version": fc.SCHEMA_VERSION, "status": "partial",
              "universe_size": 1997, "both_covered": 108}
    path = fc.write_status(status, str(tmp_path / "status.json"))
    assert fc.read_status(path) == status


def test_yfinance_payload_is_field_to_date_not_date_to_field(monkeypatch):
    """The yfinance subprocess rotates fields to {field: {date: value}}.

    A previous shape passed ``"Net Income" not in inc`` only because ``inc``
    was keyed by date, so every yfinance code silently looked empty.
    """
    import daily_refresh_fund as drf

    payload = {
        "inc": {
            "Net Income": {"2025-12-31": 100.0, "2026-03-31": 120.0},
            "Total Revenue": {"2025-12-31": 400.0, "2026-03-31": 500.0},
            "Gross Profit": {"2025-12-31": 150.0, "2026-03-31": 200.0},
        },
        "bal": {
            "Stockholders Equity": {"2025-12-31": 900.0, "2026-03-31": 1000.0},
            "Total Assets": {"2025-12-31": 1800.0, "2026-03-31": 2000.0},
            "Ordinary Shares Number": {"2025-12-31": 100.0, "2026-03-31": 100.0},
        },
        "cf": {"Operating Cash Flow": {"2025-12-31": 120.0, "2026-03-31": 150.0}},
    }
    # Exercise the mocked online importer. The suite itself runs offline.
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
    monkeypatch.setattr(drf, "_YF_MODULE", True)
    monkeypatch.setattr(drf.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout=json.dumps(payload), stderr=""))

    fin = drf._yf_fetch("2330")
    assert fin is not None
    assert fin["inc"]["Net Income"]["2026-03-31"] == 120.0
    roe, fs = drf._compute(fin)
    assert roe and roe[-1][0] == "2026-05"
    assert roe == [("2026-05", 50.526)]
    # The legacy seven-item sum lacked borrowing and liquidity data.
    assert fs == []
    dates = ("2025-12-31", "2026-03-31")
    fin["inc"]["Net Income Including Noncontrolling Interests"] = dict(zip(dates, [110, 130]))
    for field, values in (("Current Assets", [400, 500]), ("Current Liabilities", [100, 100]),
                          ("Long Term Borrowings", [100, 90]), ("Common Stock", [50, 50])):
        fin["bal"][field] = dict(zip(dates, values))
    assert drf._compute(fin) == (roe, [("2026-05", 9)])


def test_daily_refresh_without_sources_passes_full_scope(monkeypatch, capsys):
    import daily_refresh_fund as drf

    captured = {}

    def fake_status(**kwargs):
        captured.update(kwargs)
        return {
            "status": "partial", "reason": "FINMIND_TOKEN_MISSING",
            "universe_size": 1997, "roe_covered": 108, "fscore_covered": 108,
            "both_covered": 108, "coverage_pct": 5.41, "missing_both": 1889,
        }

    monkeypatch.setattr(drf, "select_codes",
                        lambda full=False, codes=None: ["9999", "9998"])
    monkeypatch.setattr(drf, "source_capabilities", lambda: _sources())
    monkeypatch.setattr(drf, "compute_and_write_status", fake_status)
    monkeypatch.setattr(sys, "argv", ["daily_refresh_fund.py", "--full"])

    assert drf.main() == 0
    out = capsys.readouterr().out
    assert "scope=full" in out
    assert "掃描 2 檔" in out
    assert "[PARTIAL]" in out
    assert captured["run_scope"] == "full"
    assert captured["scope_codes"] == ["9999", "9998"]
    assert captured["scanned"] == 2
    assert captured["attempted"] == 0


def test_refresh_report_never_claims_complete_on_partial(monkeypatch, capsys):
    import refresh_fund_daily as rv

    partial = {
        "status": "partial",
        "reason": "YFINANCE_UNAVAILABLE(no yfinance module and no uv); "
                  "FINMIND_TOKEN_MISSING; PARTIAL_COVERAGE:108/1997",
        "universe_size": 1997, "roe_covered": 108, "fscore_covered": 108,
        "both_covered": 108, "coverage_pct": 5.41, "missing_both": 1889,
    }
    monkeypatch.setattr(rv, "compute_and_write_status", lambda **kw: partial)
    monkeypatch.setattr(rv, "run", lambda cmd, timeout=600: "fake refresh output")
    monkeypatch.setattr(rv, "notify_line", lambda text: True)

    assert rv.main() == 0
    out = capsys.readouterr().out
    assert "[PARTIAL]" in out
    assert "1889 檔缺基本面" in out
    assert "FINMIND_TOKEN_MISSING" in out
    assert "資料庫完整" not in out
    assert "0缺檔" not in out
    assert "所有股票可估值" not in out


def test_filing_cutoff_changes_coverage_even_with_unchanged_files(tmp_path):
    roe = _write_json(tmp_path / "roe.json", {
        "2330": [["2026-08", 3]], "2454": [["2026-11", 12]], "2603": [["2027-03", 34]],
        "2317": [["2026-11", 0]], "1101": [["2026-11", 6], ["2026-11", 8]],
    })
    fs = _write_json(tmp_path / "fs.json", {
        "2330": [["2026-08", 4]], "2454": [["2026-11", 10]], "2603": [["2027-03", 5]],
        "2317": [["2026-11", 0]], "1101": [["2026-11", 3]],
    })
    path = tmp_path / "status.json"
    args = dict(universe_codes=["2330", "2454", "2603", "2317", "1101"],
                roe_path=roe, fs_path=fs, path=path, sources=_sources())
    before = fc.get_status(**args, as_of="2026-11-13")
    after = fc.get_status(**args, as_of="2026-11-14")
    assert before["required_filing_month"] == "2026-08" and "2330" not in before["missing_codes"]
    assert after["required_filing_month"] == "2026-11"
    assert after["missing_codes"] == ["2330", "2454", "2603", "1101"]
    assert after["coverage_pct"] == 20 and after["both_covered"] == 1
    assert after["roe_covered"] == after["fscore_covered"] == 2
    assert "2026-11" in fc.format_status(after)
    assert json.loads(path.read_text()) == after


@pytest.mark.parametrize("value", [False, None, -1, 10, 4.5, "3", float("inf")])
def test_bad_scores_do_not_count_toward_filing_coverage(value):
    assert fc.coverage_flags({"2317": [["2026-11", 0]]}, {"2317": [["2026-11", value]]},
                             "2317", "2026-11") == (True, False)


@pytest.mark.parametrize("flag", ["QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO"])
def test_coverage_does_not_open_credentials_while_offline(flag, monkeypatch, tmp_path):
    monkeypatch.setenv(flag, "1")
    monkeypatch.setattr(fc, "_read_env_token", lambda: pytest.fail("credential lookup"))
    status = fc.compute_status(["2317"], roe_path=tmp_path / "missing", fs_path=tmp_path / "missing2")
    assert status["status"] == "unavailable" and "OFFLINE" in status["reason"]
