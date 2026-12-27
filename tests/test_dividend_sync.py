"""Only confirmed TWD distributions and complete session years can form yields."""
from datetime import date, datetime
import json
from types import SimpleNamespace

import pandas as pd
import pytest

from core import data_loader, market_data_sync as sync
from core.db_helper import db_session
from core.trading_calendar import get_trading_days


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(sync, "TW_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(sync, "market_today", lambda: date(2026, 12, 24))
    service = sync.MarketDataSync(str(tmp_path / "reports.db"), str(tmp_path / "market.db"))
    monkeypatch.setattr(sync, "MarketDataSync", lambda: service)
    monkeypatch.setattr(service, "_tracked_codes", lambda: {"2330": ".TW", "6488": ".TWO"})
    monkeypatch.setattr(data_loader, "read_exchange_history", lambda code: None)
    for name in ("sync_institutional_chips", "sync_daily_quotes", "sync_official_eps", "sync_monthly_revenue"):
        monkeypatch.setattr(service, name, lambda **kw: {})
    return service


def stamp(day):
    return int(datetime.fromisoformat(f"{day}T00:30:00+08:00").timestamp())


def record(symbol="2330.TW", payouts=True):
    days = [stamp(s) for s in ("2018-12-28", "2024-03-11", "2025-01-01", "2025-09-15", "2026-12-24")]
    return {
        "meta": {"symbol": symbol, "currency": "TWD", "exchangeName": "TWO" if symbol.endswith(".TWO") else "TAI",
                 "exchangeTimezoneName": "Asia/Taipei", "range": "8y"},
        "timestamp": days,
        "events": {"dividends": {str(t): {"date": t, "amount": 2.5} for t in days}} if payouts else {},
    }


def response(result):
    return {"chart": {"error": None, "result": [result]}}


def cli(codes, limit=None):
    from main import cmd_sync
    cmd_sync(SimpleNamespace(type="dividend", date=None, codes=codes, limit=limit))


@pytest.mark.parametrize("wrong", [
    {}, {"currency": "USD"}, {"symbol": "2454.TW"}, {"exchangeName": "TWO"},
    {"exchangeTimezoneName": "UTC"}, {"range": "1y"}, "empty", "late", "events", "mismatch", "unknown",
    "zero", "nan", "bool", "nonnumeric", "split",
])
def test_bad_data_cannot_become_a_confirmed_empty_result(source, monkeypatch, wrong):
    r = record()
    event = next(iter(r["events"]["dividends"].values()))
    if isinstance(wrong, dict):
        if not wrong:
            r = {}
        else:
            r["meta"].update(wrong)
    elif wrong == "empty":
        r["timestamp"] = []
    elif wrong == "late":
        r["timestamp"].pop()
    elif wrong == "events":
        r["events"] = []
    elif wrong == "split":
        r["events"]["splits"] = {"bad": {}}
    elif wrong == "mismatch":
        event["date"] += 1
    elif wrong == "unknown":
        event["date"] = stamp("2025-04-11")
        r["events"]["dividends"] = {str(event["date"]): event}
    else:
        event["amount"] = {"zero": 0, "nan": float("nan"), "bool": True, "nonnumeric": "2?"}[wrong]
    monkeypatch.setattr(sync, "_http_json", lambda url: response(r))
    assert source._fetch_dividend_events("2330.TW") is None
    assert source.auto_sync_if_needed()["dividends"] == -1
    with db_session(source.db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM sync_log").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM dividends").fetchone()[0] == 0


@pytest.mark.parametrize("codes,limit", [
    ("00687C", None), ("2330.TWO", None), ("2330,2330", None), ("", None), ("2330", 0), ("2330", -1),
])
def test_ambiguous_request_never_downloads(source, monkeypatch, codes, limit):
    monkeypatch.setattr(sync, "_http_json", lambda url: pytest.fail(url))
    with pytest.raises(SystemExit) as failed:
        cli(codes, limit)
    assert failed.value.code == 1


def test_no_target_never_means_all_symbols(source, monkeypatch, capsys):
    monkeypatch.setattr(sync, "_http_json", lambda url: pytest.fail(url))
    assert source.sync_dividends(codes=[])["attempted"] == 0
    monkeypatch.setattr(source, "_tracked_codes", lambda: {})
    with pytest.raises(SystemExit):
        cli(None)
    assert "--codes" in capsys.readouterr().out
    assert source.auto_sync_if_needed()["dividends"] == 0


def test_confirmed_no_events_and_latest_year_only_are_not_failures(source, monkeypatch, capsys):
    def fetch(url):
        r = record("6488.TWO" if "6488" in url else "2330.TW", False)
        if "2330" in url:
            last = r["timestamp"][-1]
            r["events"] = {"dividends": {str(last): {"date": last, "amount": 6}}}
        return response(r)
    monkeypatch.setattr(sync, "_http_json", fetch)
    cli("2330,6488")
    assert "[OK] 核對 2 檔 · 完整年度現金股利入庫 0 檔" in capsys.readouterr().out
    assert source.auto_sync_if_needed()["dividends"] == 0
    with db_session(source.db_path) as db:
        assert db.execute("SELECT * FROM sync_log WHERE task='dividends'").fetchone()
        assert not db.execute("SELECT * FROM dividends").fetchone()


def test_partial_timeout_is_reported_and_does_not_block_a_retry(source, monkeypatch, capsys):
    monkeypatch.setattr(sync, "_http_json", lambda url: response(record()) if "2330" in url else None)
    with pytest.raises(SystemExit) as failed:
        cli("2330,6488")
    out = capsys.readouterr().out
    assert failed.value.code == 1 and "DIVIDEND_SOURCE_ERROR" in out and "6488" in out and "[OK]" not in out
    assert source.auto_sync_if_needed()["dividends"] == -1
    report = source.sync_dividends(codes=["2330", "6488"], time_budget_s=0)
    assert report["total_updated"] == 1 and report["processed"] == 1
    assert sync.dividend_error(report) == "DIVIDEND_SYNC_INCOMPLETE"
    monkeypatch.setattr(source, "sync_dividends", lambda **kw: report)
    assert source.auto_sync_if_needed()["dividends"] == -1


@pytest.mark.parametrize("broken", ["dividend", "divyield", "syntax", "type"])
def test_never_marks_damaged_or_unwritable_rollups_as_fresh(source, tmp_path, monkeypatch, capsys, broken):
    monkeypatch.setattr(sync, "_http_json", lambda url: response(record()))
    filename = tmp_path / "dividend_monthly.json"
    if broken in ("syntax", "type"):
        original = b"{" if broken == "syntax" else b'{"2330":[]}'
        filename.write_bytes(original)
    else:
        write = sync._atomic_write_json
        monkeypatch.setattr(sync, "_atomic_write_json", lambda path, obj: broken not in path.split("/")[-1]
                            and write(path, obj))
    monkeypatch.setattr(source, "_dividend_priority_codes", lambda n: ["2330"])
    with pytest.raises(SystemExit):
        cli("2330")
    assert "PROJECTION_WRITE_FAILED" in capsys.readouterr().out
    assert source.auto_sync_if_needed()["dividends"] == -1
    if broken in ("syntax", "type"):
        assert filename.read_bytes() == original


def test_split_adjusted_older_payouts_are_excluded(source, monkeypatch):
    r = record()
    stamp_ = stamp("2024-10-14")
    r["events"]["splits"] = {str(stamp_): {"date": stamp_}}
    monkeypatch.setattr(sync, "_http_json", lambda url: response(r))
    assert source._fetch_dividend_events("2330.TW") == [("2025-01-01", 2.5), ("2025-09-15", 2.5)]


@pytest.mark.parametrize("missing", [None, 0, 43, -1])
def test_annual_yield_needs_every_exchange_close_and_keeps_old_years(source, monkeypatch, tmp_path, missing):
    monkeypatch.setattr(sync, "_http_json", lambda url: response(record()))
    days = get_trading_days("2025-01-01", "2025-12-31")
    assert len(days) > 210
    if missing is not None:
        days.pop(missing)
    frame = pd.DataFrame({"date": pd.to_datetime(days), "close": [200.] * len(days)})
    monkeypatch.setattr(data_loader, "read_exchange_history", lambda code: frame)
    cash = tmp_path / "dividend_monthly.json"
    yields = tmp_path / "divyield_monthly.json"
    cash.write_text('{"2330":{"2017":3}}')
    yields.write_text('{"2330":{"2017":1,"2025":9}}')
    report = source.sync_dividends(["2330"])
    assert sync.dividend_error(report) is None
    assert report["total_updated"] == 1 and report["yield_updated"] == (missing is None)
    assert json.loads(cash.read_text()) == {"2330": {"2017": 3, "2024": 2.5, "2025": 5}}
    assert json.loads(yields.read_text())["2330"] == ({"2017": 1} if missing is not None else {"2017": 1, "2025": 2.5})
    with db_session(source.db_path) as db:
        assert [tuple(row) for row in db.execute("SELECT year, cash_dividend FROM dividends ORDER BY year")] == [
            (2024, 2.5), (2025, 5.0),
        ]
