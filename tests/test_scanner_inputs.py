"""The same investable set must always give the same dated shortlist."""
import os
import subprocess
import sys

import pandas as pd
import pytest

from core import data_loader, indicators
from scripts import seed_demo_snapshot as demo
from scripts.demo_runtime import demo_environment, stage_runtime
from taiwan_strategy import facade


@pytest.mark.parametrize("raw", [None, "", "   ", "2603.TW", "../2603", "23 30", False, 2330.0])
def test_unrecognized_names_do_not_turn_into_paths(raw):
    with pytest.raises(ValueError, match="security code"):
        facade._ordered_stock_ids([raw])


def test_names_are_unique_and_keep_leading_zeroes():
    assert facade._ordered_stock_ids(["2603", " 0050 ", 2603, "0050", "00631L"]) == ["0050", "00631L", "2603"]
    assert facade._ordered_stock_ids("2603") == ["2603"]


def test_offline_cache_tracks_replacement_removal_and_concurrent_updates(monkeypatch):
    version = [1]
    monkeypatch.setattr(facade.scan_market, "_indicator_cache", {}, raising=False)
    monkeypatch.setattr(data_loader, "price_revision", lambda code: (None, version[0], None))
    calls = []

    def load(code, offline):
        assert offline and code == "2603"
        calls.append(version[0])
        if version[0] is not None:
            return pd.DataFrame({"revision": version})

    def calc(frame, last_row_only):
        assert not last_row_only
        if version[0] == 3:
            version[0] = 4
        return frame

    monkeypatch.setattr(data_loader, "get_price_cached", load)
    monkeypatch.setattr(indicators, "calc_indicators", calc)

    def read():
        return facade._scan_history("2603", offline=True, historical=True)

    assert read()["revision"].iloc[0] == read()["revision"].iloc[0] == 1
    version[0] = 2
    assert read()["revision"].iloc[0] == 2
    version[0] = None
    assert read() is None
    version[0] = 3
    assert read() is None
    assert read()["revision"].iloc[0] == 4
    assert calls == [1, 2, None, 3, 4]


def test_full_history_for_past_dates_even_when_an_update_is_allowed(monkeypatch):
    monkeypatch.setattr(data_loader, "get_price_cached", lambda *a, **kw: pd.DataFrame({"value": [1]}))
    monkeypatch.setattr(indicators, "calc_indicators", lambda frame, last_row_only: last_row_only)
    assert facade._scan_history("2603", offline=False, historical=True) is False
    assert facade._scan_history("2603", offline=False, historical=False) is True


def test_reversal_duplicate_and_missing_history_in_isolated_replay(tmp_path):
    demo.stage_inputs(tmp_path, bars_only=False)
    stage_runtime(tmp_path, web=False)
    # Use a separate interpreter so runtime paths and indicator caches are
    # independent of any other user's research directory or pytest worker.
    exercise = """
from scripts.demo_runtime import offline_only
offline_only()
from pathlib import Path
from core.db_helper import db_session
from core.sector_engine import OFFICIAL_SECTOR_NAMES
from core.securities_master import SecuritiesMaster
from taiwan_strategy.facade import scan_market

codes = sorted(f.stem.split('_')[0] for f in Path('data/tw_cache').glob('*.json'))
with db_session('data/market_data.db', readonly=True) as db:
    tags = {c: str(i).zfill(2) for c, i in db.execute('SELECT code,industry FROM market')}
ref = {code: SecuritiesMaster.get().lookup(code) for code in codes}
names = {k: v.name for k, v in ref.items()}
industry = {k: 'ETF' if v.kind == 'ETF' else OFFICIAL_SECTOR_NAMES[tags[k]] for k, v in ref.items()}

def scan(day, symbols):
    return scan_market(as_of_date=day, stock_ids=symbols, offline=True, apply_risk_controls=False,
                       db_file='strategy.db', stock_reference=(names, industry))

def keys(rows):
    return [row['stock_id'] for row in rows]

for day in ['2026-05-07', '2026-05-12', '2026-06-05']:
    original = scan(day, codes)
    assert len(original) == 10 and '0050' in keys(original) and '2881' not in keys(original)
    assert keys(original) == keys(scan(day, codes[::-1])) == keys(scan(day, codes * 2))
    if day == '2026-05-07':
        assert {r['score'] for r in original} == {75, 80, 85}
        for r in original:
            assert r['fund_score'] is r['signal_details']['fund_score'] is None
            assert r['score_basis'] == r['signal_details']['score_basis'] == 'MODEL_ONLY'
            assert '無基本面評分' in r['reasons'][0]
        with db_session('strategy.db') as db:
            db.execute('CREATE TABLE factor_snapshots(stock_id, date, rev_ym, rev_yoy, eps_quarter, eps_q)')
            db.executemany('INSERT INTO factor_snapshots VALUES (?,?,?,?,?,?)', [
                ('2330', day, '2026-03', 22., '2026Q1', 15.),
                ('2603', day, '2026-04', 50., '2026Q1', 19.),
                ('1104', day, None, None, '2025Q4', 0.),
            ])
            db.commit()
        rows = {r['stock_id']: r for r in scan(day, ['2330', '2603', '1104'])}
        assert rows['2330']['fund_score'] == rows['2330']['signal_details']['fund_score'] == 83
        assert rows['2330']['score_basis'] == 'REVENUE' and rows['2330']['score'] > 83
        assert rows['2603']['fund_score'] is None and rows['2603']['score_basis'] == 'MODEL_ONLY'
        assert rows['1104']['score_basis'] == 'EPS' and rows['1104']['fund_score'] == 75
from unittest.mock import patch
from taiwan_strategy.backtest.bridge import generate_backtest_signals
with patch('taiwan_strategy.facade._resolve_position_awareness', return_value=(False, 0)) as positions:
    session = '2026-05-04'
    proposals, prices = generate_backtest_signals(session, session, universe=codes, offline=True, pit_filter=True)
    assert len(proposals) > 0 and 'TAIEX' in prices
    positions.assert_not_called()
    # A normal paper scan must still fail closed when its ledger is unreadable.
    paper = scan_market(as_of_date=session, stock_ids=codes, offline=True)
    positions.assert_called_once()
    assert any('持倉資料不可讀' in row.get('concentration_warning', '') for row in paper)
day = '2026-12-14'
single = scan(day, ['2603', '2603'])
assert keys(single) == ['2603'] and single[0]['entry_price'] == 251.5
for p in (Path('price_cache/2603.csv'), Path('data/tw_cache/2603_TW.json')):
    p.rename(p.with_suffix('.unavailable'))
assert not scan(day, ['2603'])
"""
    subprocess.run([sys.executable, "-c", exercise], cwd=tmp_path,
                   env={**os.environ, **demo_environment(tmp_path), "QUANTOS_OFFLINE": "1"},
                   check=True, timeout=100)


@pytest.mark.parametrize(("snapshot", "score", "basis"), [
    (None, None, "MODEL_ONLY"),
    ({"eps_ytd": 3.1, "pit_compliant": True}, None, "MODEL_ONLY"),
    ({"eps_q": True, "rev_yoy": float("nan")}, None, "MODEL_ONLY"),
    ({"eps_q": "inf", "rev_yoy": " "}, None, "MODEL_ONLY"),
    ({"eps_q": 0.0}, 75, "EPS"),
    ({"rev_yoy": 0, "eps_q": None}, 75, "REVENUE"),
    ({"eps_q": -1.5, "rev_yoy": -20.}, 48, "REVENUE_AND_EPS"),
    ({"eps_q": "3.5", "rev_yoy": 40}, 99, "REVENUE_AND_EPS"),
])
def test_reported_zero_differs_from_a_missing_report(snapshot, score, basis):
    actual, source, reasons = facade._financial_component(snapshot)
    assert (actual, source) == (score, basis)
    assert bool(reasons) and ("無基本面評分" in reasons[0]) == (score is None)


def test_changing_language_cannot_change_the_decision():
    from taiwan_strategy.scoring.signal import generate_signal

    frame = pd.DataFrame([{"close": 25., "low": 23., "high": 26., "atr": 1.}])

    def evaluate(copy, missing=False):
        row = generate_signal("2603", 75., [copy], frame, confidence_override=80.,
                              missing_required_data=missing, mode="backtest")
        assert row["fund_score"] is None
        return row["score"], row["conf_effective"]

    assert evaluate("缺少資料") == evaluate("尚未公告") == evaluate("Unavailable") == (75, 80)
    assert evaluate("Unavailable", True) == (55, 55)
    with pytest.raises(ValueError, match="missing_required_data"):
        evaluate("Missing", "False")


def test_signal_contract_requires_model_and_confidence_without_assigning_defaults(monkeypatch):
    def row(**fields):
        return {"stock_id": "2603", **fields}

    model = row(score=75, fund_score=None, confidence_effective=68.)
    dated = row(fund_score=80, confidence=70.)
    cases = [model, dated, row(score=None, fund_score=80, confidence=70.), row(confidence=70),
             row(score=99.), row(score=True, confidence=80), row(score=90, confidence=float("nan"))]
    monkeypatch.setattr(facade, "scan_market", lambda **kw: cases)
    assert facade.generate_signals(as_of_date="2026-05-07", offline=True) == [model, dated]
