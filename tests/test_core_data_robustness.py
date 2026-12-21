# -*- coding: utf-8 -*-
"""迴歸測試：核心腳本髒資料 robustness（2026-10-10 修復對應）。

- core/backtest_score_validator.run_fama_macbeth_validation：損毀快取
  （首筆 0 / 含 None）曾拋 ZeroDivision/TypeError 中斷整輪驗證。
- core/unified_engine.UnifiedAssetEngine._analyze_tw_stock：全 None 報價
  曾讓 price=None 流入下游計算；現回 None（無訊號）。
- core/dividend.adjust_price_for_dividends：零開盤跳空曾把 adj_factor
  歸零，volume 靜默爆成 inf。
"""
import json
import os

import pandas as pd


def _write_cache(tmpdir, name, closes):
    n = len(closes)
    d = {
        "dates": [f"2024-01-{i + 1:02d}" for i in range(n)],
        "c": closes,
        "h": [101.0] * n,
        "l": [99.0] * n,
        "v": [1000] * n,
    }
    with open(os.path.join(str(tmpdir), name), "w", encoding="utf-8") as f:
        json.dump(d, f)


def test_validator_skips_corrupt_caches(tmp_path, monkeypatch):
    import core.backtest_score_validator as bsv

    good = [100.0 + i * 0.1 for i in range(130)]
    _write_cache(tmp_path, "2330_TW.json", good)
    _write_cache(tmp_path, "0000_TW.json", [0.0] + [100.0] * 129)
    _write_cache(tmp_path, "0001_TW.json", [None] + [100.0] * 129)
    monkeypatch.setattr(bsv, "TW_CACHE_DIR", str(tmp_path))
    out = bsv.run_fama_macbeth_validation()  # 修前：ZeroDivisionError
    assert out["stocks_count"] == 1
    assert out["avg_bnh_return_pct"] != 0.0


def test_unified_engine_all_none_quotes(monkeypatch):
    import tw_technical as ta
    from core.unified_engine import UnifiedAssetEngine

    monkeypatch.setattr(
        ta, "fetch_ohlcv",
        lambda sym, *a, **k: (["2024-01-01"] * 40, [None] * 40, [None] * 40,
                              [None] * 40, [None] * 40, [0] * 40),
    )
    assert UnifiedAssetEngine("9999").analyze() is None


def test_latest_market_date_fallback_uses_market_calendar_not_wall_clock(monkeypatch):
    from datetime import date
    from core.data_provider import DataProvider

    DataProvider._memory_cache.pop("latest_market_date", None)
    monkeypatch.setattr(DataProvider, "get_kline", classmethod(lambda cls, code, days=5: None))
    monkeypatch.setattr("core.data_provider.TW_CACHE_DIR", "/path/that/does/not/exist")
    monkeypatch.setattr("core.data_router._expected_latest_tw_bar_day", lambda: date(2026, 10, 9))

    assert DataProvider.get_latest_market_date() == "2026-10-09"


def test_latest_market_date_fallback_is_unknown_if_market_calendar_fails(monkeypatch):
    from core.data_provider import DataProvider

    DataProvider._memory_cache.pop("latest_market_date", None)
    monkeypatch.setattr(DataProvider, "get_kline", classmethod(lambda cls, code, days=5: None))
    monkeypatch.setattr("core.data_provider.TW_CACHE_DIR", "/path/that/does/not/exist")

    def fail_calendar():
        raise RuntimeError("calendar unavailable")

    monkeypatch.setattr("core.data_router._expected_latest_tw_bar_day", fail_calendar)
    assert DataProvider.get_latest_market_date() == ""


def test_yahoo_index_dates_use_taiwan_exchange_timezone(monkeypatch):
    import os
    import time
    from datetime import datetime, timezone
    import pandas as pd
    import core.data_loader as loader

    utc_epoch = int(datetime(2026, 6, 11, 16, tzinfo=timezone.utc).timestamp())
    payload = {
        "chart": {
            "result": [{"timestamp": [utc_epoch], "indicators": {"quote": [{"close": ["22832.06"]}]}}],
            "error": None,
        }
    }

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return payload

    monkeypatch.setattr(loader.requests, "get", lambda *_args, **_kwargs: Response())
    old_tz = os.environ.get("TZ")
    try:
        os.environ["TZ"] = "UTC"
        if hasattr(time, "tzset"):
            time.tzset()
        result = loader._fetch_index_from_yahoo("TAIEX", None)
    finally:
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        if hasattr(time, "tzset"):
            time.tzset()

    assert result.loc[0, "date"] == pd.Timestamp("2026-06-12")
    assert result.loc[0, "close"] == 22832.06


def test_yahoo_index_rejects_bad_payload_and_filters_invalid_prices(monkeypatch):
    import pytest
    import core.data_loader as loader

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return payload

    payload = {"chart": {"result": None, "error": None}}
    monkeypatch.setattr(loader.requests, "get", lambda *_args, **_kwargs: Response())
    with pytest.raises(ValueError, match="no usable result"):
        loader._fetch_index_from_yahoo("TAIEX", None)

    payload["chart"]["result"] = [{
        "timestamp": [1781193600, 1781280000],
        "indicators": {"quote": [{"close": [100.0]}]},
    }]
    with pytest.raises(ValueError, match="different lengths"):
        loader._fetch_index_from_yahoo("TAIEX", None)

    payload["chart"]["result"] = [{
        "timestamp": [1781193600, 1781280000, 1781366400],
        "indicators": {"quote": [{"close": [float("nan"), -1, 100.0]}]},
    }]
    result = loader._fetch_index_from_yahoo("TAIEX", None)
    assert result["close"].tolist() == [100.0]
    assert result["date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-06-14"]



def test_taiex_cache_write_is_atomic_and_keeps_existing_file_on_replace_failure(tmp_path, monkeypatch):
    import csv
    import pytest
    import tools.fetch_taiex_cache as fetcher

    target = tmp_path / "TAIEX.csv"
    target.write_text("date,close\n2026-01-01,12345.0\n", encoding="utf-8")
    monkeypatch.setattr(fetcher, "TAIEX_PATH", str(target))
    monkeypatch.setattr(fetcher, "fetch_taiex_history", lambda _days: [("2026-06-12", 22832.06)])
    monkeypatch.setattr(fetcher.sys, "argv", ["fetch_taiex_cache.py"])

    assert fetcher.main() == 0
    with target.open(encoding="utf-8", newline="") as f:
        assert list(csv.reader(f)) == [["date", "close"], ["2026-06-12", "22832.06"]]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["TAIEX.csv"]

    target.write_text("date,close\n2026-01-01,12345.0\n", encoding="utf-8")
    monkeypatch.setattr(fetcher.os, "replace", lambda *_args: (_ for _ in ()).throw(OSError("disk error")))
    with pytest.raises(OSError, match="disk error"):
        fetcher.main()
    assert target.read_text(encoding="utf-8") == "date,close\n2026-01-01,12345.0\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["TAIEX.csv"]


def test_taiex_cache_empty_fetch_does_not_overwrite_existing_file(tmp_path, monkeypatch):
    import tools.fetch_taiex_cache as fetcher

    target = tmp_path / "TAIEX.csv"
    original = "date,close\n2026-01-01,12345.0\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(fetcher, "TAIEX_PATH", str(target))
    monkeypatch.setattr(fetcher, "fetch_taiex_history", lambda _days: [])
    monkeypatch.setattr(fetcher.sys, "argv", ["fetch_taiex_cache.py"])

    assert fetcher.main() == 1
    assert target.read_text(encoding="utf-8") == original
    assert sorted(p.name for p in tmp_path.iterdir()) == ["TAIEX.csv"]


def test_yahoo_index_uses_utc_for_lookback_period(monkeypatch):
    from datetime import datetime
    import core.data_loader as loader

    captured = {}

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"chart": {"result": [{
                "timestamp": [], "indicators": {"quote": [{"close": []}]},
            }], "error": None}}

    monkeypatch.setattr(loader.requests, "get", lambda _url, **kwargs: captured.update(kwargs) or Response())
    fixed_now = 1_800_000_000
    monkeypatch.setattr(loader.time, "time", lambda: fixed_now)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(fixed_now, tz=tz)

    monkeypatch.setattr(loader, "datetime", FixedDateTime)
    result = loader._fetch_index_from_yahoo("TAIEX", None)

    assert result is None
    assert captured["params"]["period1"] == fixed_now - 520 * 24 * 60 * 60


def test_dividend_zero_open_gap_no_inf():
    from core.dividend import adjust_price_for_dividends

    df = pd.DataFrame({
        "date": pd.to_datetime([f"2024-01-0{i}" for i in range(1, 7)]),
        "open": [100, 100, 100, 0, 100, 100],
        "max": [101] * 6,
        "min": [99] * 6,
        "close": [100, 100, 100, 95, 100, 100],
        "volume": [1000] * 6,
    })
    r = adjust_price_for_dividends(df)  # 修前：adj_factor 出現 0，volume 變 inf
    assert not bool((r["adj_factor"] == 0).any())
    assert bool(((r["volume"] != float("inf")) & (~r["volume"].isna())).all())
