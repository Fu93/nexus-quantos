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
