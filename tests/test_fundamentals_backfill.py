# -*- coding: utf-8 -*-
"""Full-universe backfill must stay merge-only and never invent a score."""
import json

import pytest

from core import fundamentals_backfill as fb


def _rows():
    fin = [
        {"date": "2026-03-31", "type": "IncomeAfterTaxes", "value": 100.0},
        {"date": "2026-03-31", "type": "Revenue", "value": 1000.0},
        {"date": "2026-03-31", "type": "GrossProfit", "value": 400.0},
        {"date": "2026-06-30", "type": "IncomeAfterTaxes", "value": 140.0},
        {"date": "2026-06-30", "type": "EquityAttributableToOwnersOfParent", "value": 120.0},
        {"date": "2026-06-30", "type": "Revenue", "value": 1100.0},
        {"date": "2026-06-30", "type": "GrossProfit", "value": 450.0},
    ]
    bal = [
        {"date": "2026-03-31", "type": "TotalAssets", "value": 5000.0},
        {"date": "2026-03-31", "type": "CurrentAssets", "value": 2000.0},
        {"date": "2026-03-31", "type": "CurrentLiabilities", "value": 1000.0},
        {"date": "2026-03-31", "type": "LongtermBorrowings", "value": 800.0},
        {"date": "2026-03-31", "type": "OrdinaryShare", "value": 500.0},
        {"date": "2026-03-31", "type": "EquityAttributableToOwnersOfParent", "value": 3000.0},
        {"date": "2026-03-31", "type": "Equity", "value": 3500.0},
        {"date": "2026-06-30", "type": "TotalAssets", "value": 5100.0},
        {"date": "2026-06-30", "type": "CurrentAssets", "value": 2100.0},
        {"date": "2026-06-30", "type": "CurrentLiabilities", "value": 1000.0},
        {"date": "2026-06-30", "type": "LongtermBorrowings", "value": 700.0},
        {"date": "2026-06-30", "type": "OrdinaryShare", "value": 500.0},
        {"date": "2026-06-30", "type": "EquityAttributableToOwnersOfParent", "value": 3100.0},
        {"date": "2026-06-30", "type": "Equity", "value": 3600.0},
    ]
    cf = [
        {"date": "2026-03-31", "type": "CashFlowsFromOperatingActivities", "value": 150.0},
        {"date": "2026-06-30", "type": "CashFlowsFromOperatingActivities", "value": 260.0},
    ]
    return fin, bal, cf


@pytest.fixture(autouse=True)
def _as_of(monkeypatch):
    from datetime import date
    monkeypatch.setattr("core.market_time.market_today", lambda: date(2026, 12, 24))


def test_build_series_uses_single_quarter_ocf_and_parent_equity():
    fin, bal, cf = _rows()
    roe, fs = fb.build_series(fin, bal, cf)
    assert roe == [("2026-08", pytest.approx(15.738, abs=0.001))]
    # OCF is 150 then 110 (260 YTD - 150), so OCF > NI is false in Q2.
    assert fs == [("2026-08", 8)]


def test_missing_long_term_borrowings_keeps_roe_but_skips_fscore():
    fin, bal, cf = _rows()
    for row in bal:
        if row["type"] == "LongtermBorrowings":
            row["value"] = None
    roe, fs = fb.build_series(fin, bal, cf)
    assert roe
    assert fs == []


def test_merge_series_never_overwrites_existing_period():
    existing = [["2026-03", 6], ["2026-05", 4]]
    merged, added = fb.merge_series(existing, [["2026-03", 9], ["2026-08", 7]])
    assert added == 1
    assert merged == [["2026-03", 6], ["2026-05", 4], ["2026-08", 7]]


def test_bulk_backfill_resumes_and_writes_only_new_periods(tmp_path, monkeypatch):
    from datetime import date
    # The simulated source covers through the Q2 deadline. This test resumes
    # in that quarter. Crossing another deadline requires a fresh download.
    monkeypatch.setattr("core.market_time.market_today", lambda: date(2026, 8, 14))
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
    roe_path = tmp_path / "roe.json"
    fs_path = tmp_path / "fs.json"
    state_path = tmp_path / "state.json"
    roe_path.write_text(json.dumps({"1101": [["2026-03", 1.0]]}), encoding="utf-8")
    fs_path.write_text(json.dumps({"1101": [["2026-03", 6]]}), encoding="utf-8")
    calls = []

    def fake_fetch(code, start_date, pause):
        calls.append(code)
        return {"code": code, "roe": [("2026-03", 9.0), ("2026-08", 2.0)],
                "fscore": [("2026-03", 9), ("2026-08", 7)]}

    monkeypatch.setattr(fb, "ROE_PATH", str(roe_path))
    monkeypatch.setattr(fb, "FS_PATH", str(fs_path))
    monkeypatch.setattr(fb, "_fetch_safe", fake_fetch)

    stats = fb.bulk_backfill(["1101", "1102"], start_date="2024-01-01",
                             workers=1, pause=0, resume_path=str(state_path))
    assert stats["with_data"] == 2
    assert stats["kept_existing"] == 2
    assert calls == ["1101", "1102"]
    roe = json.loads(roe_path.read_text(encoding="utf-8"))
    fs = json.loads(fs_path.read_text(encoding="utf-8"))
    assert roe["1101"] == [["2026-03", 1.0], ["2026-08", 2.0]]
    assert fs["1101"] == [["2026-03", 6], ["2026-08", 7]]

    calls.clear()
    stats2 = fb.bulk_backfill(["1101", "1102"], start_date="2024-01-01",
                              workers=1, pause=0, resume_path=str(state_path))
    assert stats2["todo"] == 0
    assert calls == []
