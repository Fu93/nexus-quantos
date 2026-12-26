"""Taipei settlement cut-offs apply to raw, adjusted, disk and indexed prices."""
import json
from datetime import datetime

import pytest

from core import data_router as dr, forming_bar_fix as forming

DAYS = ["2026-09-14", "2026-09-15", "2026-09-16"]


@pytest.mark.parametrize("instant,expected", [
    ("2026-09-15T08:30", "2026-09-14"),
    ("2026-09-15T09:00", "2026-09-14"),
    ("2026-09-15T13:29", "2026-09-14"),
    ("2026-09-15T13:59:59", "2026-09-14"),
    ("2026-09-15T05:59:59+00:00", "2026-09-14"),
    ("2026-09-15T06:00:00+00:00", "2026-09-15"),
    ("2026-09-15T14:00:00+08:00", "2026-09-15"),
    ("2026-09-20T21:10", "2026-09-18"),
    ("2026-01-01T14:01", "2025-12-31"),
])
def test_boundary(instant, expected):
    assert forming.settled_session(datetime.fromisoformat(instant)).isoformat() == expected


def test_legacy_helper_cannot_carry_yesterdays_volume():
    values = [34282491, None]
    result = forming.repair_forming_bar_volume(DAYS[:2], values, now=datetime(2026, 9, 15, 10))
    assert values == [34282491, None] and not result["patched"] and result["value"] is None


def test_adjusted_and_raw_history_exclude_every_bar_beyond_session(tmp_path, monkeypatch):
    monkeypatch.setattr(forming, "market_now", lambda: datetime(2026, 9, 15, 13, 59))
    monkeypatch.setattr(dr, "TW_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    data = {"dates": DAYS, "o": [100] * 3, "h": [102] * 3, "l": [99] * 3,
            "c": [100, 101, 102], "v": [100, 200, 300], "adj_factors": [0.5] * 3}
    (tmp_path / "2330_TW.json").write_text(json.dumps(data))
    router = dr.DataRouter()
    assert router.get_ohlcv("2330")[0] == DAYS[:1]
    assert router.get_ohlcv_adj("2330") == (DAYS[:1], [50.0])
    monkeypatch.setattr(forming, "market_now", lambda: datetime(2026, 9, 15, 14))
    assert router.get_ohlcv("2330")[0] == DAYS[:2]
    assert router.get_ohlcv_adj("2330") == (DAYS[:2], [50.0, 50.5])
    assert dr._settled_series((DAYS, [1, 2, 3]), False)[0] == DAYS
