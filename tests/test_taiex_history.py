"""An index candle needs the price range and that session's market activity."""
from datetime import date, datetime
import json

import pytest

from core import exchange_quotes, market_data_sync as sync, taiex_history as history
from core.trading_calendar import get_trading_days

END = date(2026, 12, 2)


def reports(through=END):
    days = get_trading_days(through.replace(day=1).isoformat(), through.isoformat())
    tags = [f"{d.year - 1911}/{d.month:02}/{d.day:02}" for d in days]
    header = {"stat": "OK", "date": through.strftime("%Y%m01"), "total": len(tags)}
    price = {**header, "fields": ["日期", "開盤指數", "最高指數", "最低指數", "收盤指數"],
             "data": [[tag, "2,005", "2,020", "1,995", "2,010.05"] for tag in tags]}
    volume = {**header, "fields": ["日期", "成交股數", "成交金額", "成交筆數", "發行量加權股價指數", "漲跌點數"],
              "data": [[tag, "2,007", "4,500", "100", "2,010.05", "5.00"] for tag in tags]}
    return price, volume


@pytest.fixture
def transport(monkeypatch):
    calls = []
    monkeypatch.delenv("QUANTOS_OFFLINE")
    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
    monkeypatch.setattr(exchange_quotes, "market_now", lambda: datetime(2026, 12, 24, 16))
    monkeypatch.setattr(history.time, "sleep", lambda n: None)

    def fetch(url):
        calls.append(url)
        cutoff = END if "date=20261201" in url else date(2026, 11, 30)
        return reports(cutoff)[int("FMTQIK" in url)]

    monkeypatch.setattr(sync, "_http_json", fetch)
    return calls


def test_historical_cutoff_excludes_every_later_observation():
    prices, activity = reports(date(2026, 12, 4))
    prices["data"][-1][-1] = "1"
    actual = history.parse_month(prices, activity, END)
    assert list(actual) == ["2026-12-01", "2026-12-02"]
    assert actual["2026-12-02"] == (2005, 2020, 1995, 2010.05, 2007)


@pytest.mark.parametrize("idx,key,value", [
    (0, "stat", "failed"), (1, "total", 0), (0, "date", "20261101"), (1, "fields", []),
    (0, "data", []), (1, "data", "missing"),
])
def test_bad_month_header(idx, key, value):
    docs = reports()
    docs[idx][key] = value
    with pytest.raises(ValueError):
        history.parse_month(*docs, END)


@pytest.mark.parametrize("idx,column,value", [
    (0, 0, "115/11/01"), (1, 0, "115/12/+1"), (0, 0, "115/12/02"),
    (1, 4, "2010.04"), (1, 1, "0"), (1, 3, "2008"), (1, 3, "0"),
    (0, 1, "--"), (0, 2, "1,994"), (0, 3, "NaN"), (0, 4, "3,000"),
])
def test_bad_range_close_or_turnover(idx, column, value):
    docs = reports()
    docs[idx]["data"][0][column] = value
    with pytest.raises(ValueError):
        history.parse_month(*docs, END)


def test_calendar_missing_duplicate_flat_and_incomplete_bars():
    for mutate in ("missing", "duplicate", "flat", "truncated"):
        price, volume = reports()
        if mutate == "missing":
            volume["data"].pop()
            volume["total"] = 1
        elif mutate == "duplicate":
            price["data"][1][0] = price["data"][0][0]
        elif mutate == "flat":
            price["data"][1][1:] = ["2010.05"] * 4
        else:
            volume["data"][1].pop()
        with pytest.raises(ValueError):
            history.parse_month(price, volume, END)


def test_two_month_replay_preserves_later_legacy_bars_without_relabelling_them(tmp_path, transport):
    path = tmp_path / "TWII_index.json"
    other = {"dates": ["2026-12-03"], "o": [1], "h": [3], "l": [1], "c": [2], "v": [45]}
    path.write_text(json.dumps(other))
    stats = history.update(path, END.isoformat(), months=2, expected_close=2010.05)
    assert stats == {"start": "2026-11-02", "end": "2026-12-02", "sessions": 23}
    assert len(transport) == 4 and all("date=20261101" in x for x in transport[2:])
    new = json.loads(path.read_text())
    assert new["n"] == 24 and new["v"] == [2007] * 23 + [45]
    assert new["twse_sessions"] == new["dates"][:-1]
    assert new["twse_volume_basis"] == "FMTQIK_MARKET_SHARES"
    history.update(path, END.isoformat())
    assert json.loads(path.read_text()) == new


def test_refuse_unverified_cache_dates_and_parallel_arrays():
    old = history._merge(None, {"2026-12-01": (10, 11, 9, 11, 2200)})
    for changes in [{"sym": "2330"}, {"dates": ["a", "a"]}, {"v": []}, {"h": [9]},
                    {"twse_sessions": "yes"}, {"v": [0]}, {"adj_factors": [1.0]}]:
        with pytest.raises(ValueError):
            history._merge({**old, **changes}, {})
    recovered = history._merge({**old, "v": [0]}, {"2026-12-01": (10, 11, 9, 11, 121)})
    assert recovered["v"] == [121]


def test_any_month_or_write_failure_preserves_previous_file(monkeypatch, tmp_path, transport):
    path = tmp_path / "TWII_index.json"
    path.write_text("{}")
    for count in (0, True, 61):
        with pytest.raises(ValueError):
            history.update(path, END.isoformat(), months=count)
    assert transport == []
    with pytest.raises(ValueError, match="differs"):
        history.update(path, END.isoformat(), expected_close=2010.04)
    monkeypatch.setattr(sync, "_atomic_write_json", lambda *a, **kw: False)
    with pytest.raises(OSError):
        history.update(path, END.isoformat())
    original = sync._http_json
    monkeypatch.setattr(sync, "_http_json", lambda url: None if "202611" in url else original(url))
    with pytest.raises(ValueError, match="2026-11"):
        history.update(path, END.isoformat(), months=2)
    assert path.read_text() == "{}"


def test_offline_mode_never_requests_a_repair(monkeypatch, tmp_path):
    from core.regime_sizing_engine import RegimeSizingEngine
    monkeypatch.setattr(sync, "_http_json", lambda url: pytest.fail("network attempt"))
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    engine = RegimeSizingEngine(str(tmp_path / "TWII_index.json"))
    assert not engine.allow_network_heal and not engine.ensure_twii_history()
    with pytest.raises(ValueError, match="offline"):
        history.update(tmp_path / "TWII_index.json", END.isoformat())
    service = sync.MarketDataSync(str(tmp_path / "quotes.db"), str(tmp_path / "market.db"))
    assert service._heal_twii_index() is False
    with pytest.raises(ValueError, match="offline"):
        service._sync_twii_index(120)
    with pytest.raises(ValueError, match="window"):
        service._sync_twii_index(-1)


def test_index_update_refuses_linked_destination(tmp_path, transport):
    target = tmp_path / "unrelated"
    target.write_text("{}")
    path = tmp_path / "TWII_index.json"
    path.symlink_to(target)
    with pytest.raises(ValueError, match="symbolic link"):
        history.update(path, END.isoformat())
    assert path.is_symlink() and target.read_text() == "{}"
