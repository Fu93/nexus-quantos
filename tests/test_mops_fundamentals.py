# -*- coding: utf-8 -*-
"""MOPS statement parsing must use real amounts, never percentage columns or YTD-as-quarter."""
import sys

import pytest

from core import mops_fundamentals as mops


def _income_rows_q2():
    return [
        ["會計項目", "115年第2季", "114年第2季", "115年01月01日至115年06月30日",
         "114年01月01日至114年06月30日"],
        ["", "金額", "%", "金額", "%", "金額", "%", "金額", "%"],
        ["營業收入合計", "1,270", "100.00", "933", "100.00", "2,404", "100.00", "1,773", "100.00"],
        ["營業毛利（毛損）", "860", "67.72", "547", "58.62", "1,611", "67.03", "1,040", "58.70"],
        ["本期淨利（淨損）", "706", "55.59", "361", "38.68", "1,142", "47.50", "721", "40.69"],
    ]


def test_income_parser_uses_ytd_amount_not_single_quarter_or_percent():
    parsed = mops._parse_statement(_income_rows_q2(), 2026, "income")
    assert parsed == {"revenue": 2404.0, "gross_profit": 1611.0, "net_income": 1142.0}


def test_income_parser_q1_skips_percentage_column():
    rows = [
        ["會計項目", "115年01月01日至115年03月31日", "115年第1季",
         "114年01月01日至114年03月31日", "114年第1季"],
        ["", "金額", "%", "金額", "%", "金額", "%", "金額", "%"],
        ["營業收入合計", "1,134", "100.00", "1,134", "100.00", "839", "100.00", "839", "100.00"],
        ["營業毛利（毛損）", "751", "66.25", "751", "66.25", "493", "58.79", "493", "58.79"],
        ["本期淨利（淨損）", "572", "50.51", "572", "50.51", "360", "43.00", "360", "43.00"],
    ]
    parsed = mops._parse_statement(rows, 2026, "income")
    assert parsed == {"revenue": 1134.0, "gross_profit": 751.0, "net_income": 572.0}


def test_q2_ytd_is_converted_to_single_quarter_before_scoring():
    quarters = [
        {"year": 2025, "season": 1,
         "balance": {"assets": 1000.0, "current_assets": 400.0,
                     "current_liabilities": 200.0, "long_term_borrowings": 100.0,
                     "shares": 50.0, "equity": 500.0},
         "income": {"revenue": 100.0, "gross_profit": 40.0, "net_income": 10.0},
         "cashflow": {"operating_cash_flow": 12.0}},
        {"year": 2025, "season": 2,
         "balance": {"assets": 1100.0, "current_assets": 450.0,
                     "current_liabilities": 210.0, "long_term_borrowings": 90.0,
                     "shares": 50.0, "equity": 550.0},
         "income": {"revenue": 220.0, "gross_profit": 90.0, "net_income": 24.0},
         "cashflow": {"operating_cash_flow": 30.0}},
    ]
    derived = mops._derive_single_quarters(quarters)
    assert derived[1]["income"] == {"revenue": 120.0, "gross_profit": 50.0, "net_income": 14.0}
    assert derived[1]["cashflow"]["operating_cash_flow"] == 18.0

    roe, fs = mops.build_records(quarters)
    assert roe == [("2025-08", pytest.approx(10.667, abs=0.01))]
    assert fs == [("2025-08", 9)]


def test_missing_balance_field_skips_fscore_without_fabricating():
    quarters = [
        {"year": 2025, "season": 1,
         "balance": {"assets": 1000.0, "current_assets": 400.0,
                     "current_liabilities": 200.0, "long_term_borrowings": None,
                     "shares": 50.0, "equity": 500.0},
         "income": {"revenue": 100.0, "gross_profit": 40.0, "net_income": 10.0},
         "cashflow": {"operating_cash_flow": 12.0}},
        {"year": 2025, "season": 2,
         "balance": {"assets": 1100.0, "current_assets": 450.0,
                     "current_liabilities": 210.0, "long_term_borrowings": None,
                     "shares": 50.0, "equity": 550.0},
         "income": {"revenue": 220.0, "gross_profit": 90.0, "net_income": 24.0},
         "cashflow": {"operating_cash_flow": 30.0}},
    ]
    roe, fs = mops.build_records(quarters)
    assert roe
    assert fs == []


def test_merge_series_never_overwrites_existing_period():
    existing = [["2025-08", 6], ["2026-03", 5]]
    merged, added = mops.merge_series(existing, [["2025-08", 9], ["2026-05", 7]])
    assert added == 1
    assert merged == [["2025-08", 6], ["2026-03", 5], ["2026-05", 7]]


def test_daily_refresh_mops_prefers_symbols_missing_both(monkeypatch, capsys):
    import daily_refresh_fund as drf

    seen = {}

    monkeypatch.setattr(drf, "required_month", lambda: "2026-08")

    def fake_load(path):
        if str(path).endswith("roe_monthly.json"):
            return {"1101": [["2026-08", 1.0]]}
        return {}

    def fake_backfill(codes, **kwargs):
        seen["codes"] = list(codes)
        return {"codes": len(codes), "codes_with_data": len(codes),
                "quarters_fetched": 0, "roe_added": 1, "fscore_added": 1,
                "failed": [], "latest": {}}

    monkeypatch.setattr(drf, "select_codes", lambda **kw: ["1101", "1102"])
    monkeypatch.setattr(drf, "source_capabilities",
                        lambda: {"yfinance": False, "finmind_token": False, "mops": True})
    monkeypatch.setattr(drf, "_load_json", fake_load)
    monkeypatch.setattr(drf, "compute_and_write_status", lambda **kw: {
        "status": "partial", "reason": "PARTIAL_COVERAGE:0/2",
        "universe_size": 2, "roe_covered": 0, "fscore_covered": 0,
        "both_covered": 0, "coverage_pct": 0.0, "missing_both": 2,
    })
    monkeypatch.setattr(mops, "backfill", fake_backfill)
    monkeypatch.setattr(sys, "argv", ["daily_refresh_fund.py", "--full", "--mops-limit", "1"])

    assert drf.main() == 0
    assert seen["codes"] == ["1102"]


def test_daily_refresh_mops_limit_skips_etfs(monkeypatch, capsys):
    import daily_refresh_fund as drf

    seen = {}

    def fake_backfill(codes, **kwargs):
        seen["codes"] = list(codes)
        return {"codes": len(codes), "codes_with_data": len(codes),
                "quarters_fetched": 0, "roe_added": 1, "fscore_added": 1,
                "failed": [], "latest": {}}

    monkeypatch.setattr(drf, "select_codes", lambda **kw: ["0050", "1101", "2454"])
    monkeypatch.setattr(drf, "source_capabilities",
                        lambda: {"yfinance": False, "finmind_token": False, "mops": True})
    monkeypatch.setattr(drf, "_load_json", lambda path: {})
    monkeypatch.setattr(drf, "compute_and_write_status", lambda **kw: {
        "status": "partial", "reason": "PARTIAL_COVERAGE:0/3",
        "universe_size": 3, "roe_covered": 0, "fscore_covered": 0,
        "both_covered": 0, "coverage_pct": 0.0, "missing_both": 3,
    })
    monkeypatch.setattr(mops, "backfill", fake_backfill)
    monkeypatch.setattr(sys, "argv", ["daily_refresh_fund.py", "--full", "--mops-limit", "1"])

    assert drf.main() == 0
    assert seen["codes"] == ["1101"]
    assert "MOPS" in capsys.readouterr().out
