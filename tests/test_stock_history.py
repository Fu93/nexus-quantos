"""Completed, exchange-specific OHLCV without extrapolation or destructive splices."""
from datetime import datetime, date
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from core import exchange_quotes, market_data_sync as sync, stock_history as stocks
from core.trading_calendar import get_trading_days

END = "2026-12-02"


def listed(code="2330", month="202612"):
    last = "2026-12-04" if month == "202612" else "2026-11-30"
    days = get_trading_days(last[:8] + "01", last)
    year, m = int(month[:4]) - 1911, month[4:]
    return {
        "stat": "OK", "date": month + "01", "total": len(days),
        "title": f"{year}年{m}月 {code} issuer 各日成交資訊",
        "fields": stocks.FIELDS.copy(),
        "data": [[f"{year}/{m}/{d.day:02}", "10,001", "1,003,050", "100", "102",
                  "99", "101", "1", "21", ""] for d in days],
    }


def otc(day):
    stamp = date.fromisoformat(day)
    return {
        "date": day.replace("-", ""), "stat": "ok",
        "tables": [{
            "title": "上櫃股票行情", "date": f"{stamp.year - 1911}/{stamp:%m/%d}",
            "fields": exchange_quotes.TPEX_FIELDS.copy(), "totalCount": 2,
            "totalTradingShares": "3,080,435", "totalTranscations": "5,832",
            "data": [
                ["6488", "環球晶", "524", "8", "538", "538", "516", "526", "3,079,434", "1,619,375,112", "5,831"],
                ["8299", "群聯", "500", "5", "495", "501", "492", "498", "1,001", "498,498", "1"],
            ],
        }],
    }


@pytest.fixture
def transport(tmp_path, monkeypatch):
    from core import data_provider

    calls = []
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
    monkeypatch.setattr(exchange_quotes, "market_now", lambda: datetime(2026, 12, 24, 14))
    monkeypatch.setattr(stocks.time, "sleep", lambda n: None)
    for module in (sync, data_provider):
        monkeypatch.setattr(module, "TW_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(data_provider.UnifiedDataProvider, "_expected_latest_bar_date", staticmethod(lambda: END))
    monkeypatch.setattr("core.forming_bar_fix.settled_session", lambda: date.fromisoformat(END))

    def fetch(url, *, tpex=False, timeout=None):
        calls.append(url)
        params = parse_qs(urlparse(url).query)
        day = params["date"][0]
        if tpex:
            return otc(day.replace("/", "-"))
        return listed(params["stockNo"][0], day[:6])

    monkeypatch.setattr(sync, "_http_json", fetch)
    return calls


def test_single_download_per_otc_day_and_real_volume_precision(transport, tmp_path):
    steps = []
    rows = stocks.update("2330.tw, 6488.TWO,8299", END, months=1, progress=lambda *args: steps.append(args))
    assert [r["symbol"] for r in rows] == ["2330.TW", "6488.TWO", "8299.TWO"]
    assert [r["last_shares"] for r in rows] == [10001, 3079434, 1001]
    assert [r["last_close"] for r in rows] == [101, 524, 500]
    assert all(r["end"] == END and r["sessions"] == 2 for r in rows)
    assert len(transport) == 3 and steps[-1][:2] == (3, 3)
    assert sum("dailyQuotes" in url for url in transport) == 2
    assert sum("STOCK_DAY" in url for url in transport) == 1
    obj = json.loads((tmp_path / "6488_TWO.json").read_bytes())
    assert obj["sym"] == "6488.TWO" and obj["v"] == [3079434, 3079434]
    assert obj["volume_unit"] == "shares" and obj["volume_basis"] == "exchange"


def test_historical_date_does_not_depend_on_a_later_price():
    report = listed()
    report["data"][-1][3] = "--"
    bars = stocks.parse_month(report, "2330", "202612", through=END)
    assert list(bars) == ["2026-12-01", END]


def test_preserve_both_ends_when_backfilling_and_read_real_cache(transport, tmp_path, monkeypatch):
    from core.data_provider import UnifiedDataProvider
    from core.chart_data_service import ChartDataService

    stocks.update("2330", END, months=1)
    r = stocks.update("2330", "2026-11-30", months=1)[0]
    assert r["latest"] == END and r["end"] == "2026-11-30" and r["total"] == 23
    assert r["start"] == "2026-11-02"
    assert stocks.update("2330", END, months=2)[0]["total"] == r["total"]
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    monkeypatch.setattr("core.lakehouse_manager.LakehouseManager.get_instance",
                        lambda: SimpleNamespace(is_healthy=lambda: False))
    kline = UnifiedDataProvider.get_kline("2330.TW")
    assert (kline.latest_close, kline.latest_date, kline.board) == (101, END, ".TW")
    result = ChartDataService.from_kline("2330", kline, days=180)
    assert len(result["daily"]["candles"]) == 23
    assert result["daily"]["candles"][-1]["volume"] == 10001
    assert result["trade_plan"] is None


@pytest.mark.parametrize("bad", [
    None, "2330,", "2330,2330.tw", "TWII", "2330.TWO", "6488.TW", "0000", "X:2330",
    "../2330", "２３３０", "00687C", "00625K", "2330?stockNo=2603", "2330, 0050, 0050.tw",
])
def test_refuse_ambiguous_venues_currency_or_identity_before_download(bad, transport):
    with pytest.raises(ValueError):
        stocks.update(bad, END)
    assert not transport


@pytest.mark.parametrize("months", [True, 0, 1.5, 15])
def test_no_unbounded_duration(transport, months):
    with pytest.raises(ValueError):
        stocks.update("2330", months=months)
    assert not transport


@pytest.mark.parametrize("date_key", ["2026-12-25", "2026-12-28", "2026-12-06", "2026-02-30"])
def test_invalid_cutoff_never_opens_transport(transport, date_key):
    with pytest.raises(ValueError):
        stocks.update("2330", date_key)
    assert not transport


@pytest.mark.parametrize("mode", ["QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO"])
def test_honor_offline_even_when_request_is_explicit(mode, transport, monkeypatch):
    monkeypatch.setenv(mode, "1")
    with pytest.raises(ValueError, match="離線"):
        stocks.update("2330", END)
    assert not transport


@pytest.mark.parametrize("defect", ["missing", "trade", "share", "unit", "identity", "order", "no_response"])
def test_reject_one_bad_observation_before_writing_any_symbol(defect, transport, monkeypatch, tmp_path):
    original = sync._http_json

    def broken(url, **kw):
        doc = original(url, **kw)
        if "0050" in url:
            if defect == "missing":
                doc["data"].pop(1)
                doc["total"] -= 1
            elif defect == "trade":
                doc["data"][0][8] = "10,002"
            elif defect == "share":
                doc["data"][0][1] = "1.5"
            elif defect == "unit":
                doc["fields"][1] = "成交張數"
            elif defect == "identity":
                doc["title"] = "115年12月 00500 wrong"
            elif defect == "order":
                doc["data"].reverse()
            else:
                return None
        return doc

    monkeypatch.setattr(sync, "_http_json", broken)
    with pytest.raises(ValueError):
        stocks.update("2330,0050", END, months=1)
    assert not list(tmp_path.glob("*.json"))


@pytest.mark.parametrize("issue", ["missing", "total", "lot", "day"])
def test_refuse_unverifiable_otc_series(issue, transport, monkeypatch, tmp_path):
    doc = otc(END)
    table = doc["tables"][0]
    if issue == "missing":
        table["data"][0][0] = "8155"
    elif issue == "total":
        table["totalTradingShares"] = "3,080,000"
    elif issue == "lot":
        table["fields"][8] = "成交張數"
    else:
        doc["date"] = "20261201"
    monkeypatch.setattr(sync, "_http_json", lambda *a, **kw: doc)
    with pytest.raises(ValueError):
        stocks.update("6488", END, months=1)
    assert not list(tmp_path.glob("*.json"))


@pytest.mark.parametrize("delta", [
    dict(board=".TWO"), dict(sym="2603.TW"), dict(price_basis="adjusted"), dict(volume_basis="provider"),
    dict(volume_unit="lots"), dict(adj_factor=2), dict(dates=["2026-12-01"] * 2),
    dict(split={}), dict(o=[]), dict(extra=[1, 2]), dict(n=0),
])
def test_never_overwrite_unverified_files(delta, transport, tmp_path):
    stocks.update("2330", END, months=1)
    path = tmp_path / "2330_TW.json"
    bad = json.dumps({**json.loads(path.read_bytes()), **delta})
    path.write_text(bad)
    with pytest.raises(ValueError):
        stocks.update("2330", END, months=2)
    assert path.read_text() == bad and len(transport) == 1


def test_no_gap_link_or_hidden_partial_write(transport, monkeypatch, tmp_path):
    path = tmp_path / "2330_TW.json"
    stocks.update("2330", "2026-11-26", months=1)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="連續"):
        stocks.update("2330", END, months=1)
    assert path.read_bytes() == before
    (tmp_path / "0050_TW.json").symlink_to(path)
    with pytest.raises(ValueError, match="符號連結"):
        stocks.update("0050", END, months=1)
    monkeypatch.setattr(sync, "_atomic_write_json", lambda *a, **kw: False)
    with pytest.raises(OSError, match="2330"):
        stocks.update("2330", END, months=2)
    assert path.read_bytes() == before


def test_cli_reports_source_dates_and_insufficient_history(transport, capsys):
    from main import cmd_sync

    cmd_sync(SimpleNamespace(type="history", codes="6488.TWO", date=END, limit=None, months=1))
    text = capsys.readouterr().out
    assert "6488.TWO" in text and "3,079,434 股" in text and "不足 20" in text
    with pytest.raises(SystemExit, match="2"):
        cmd_sync(SimpleNamespace(type="history", codes="", date=END, limit=None, months=1))
    with pytest.raises(SystemExit, match="2"):
        cmd_sync(SimpleNamespace(type="quote", months=1))


@pytest.mark.parametrize("state", ["clean", "truncated", "wrong_day", "wrong_shares", "expired"])
def test_interrupted_batch_revalidates_and_resumes_only_same_day(transport, tmp_path, monkeypatch, state):
    import gzip

    original = sync._http_json

    def interrupted(url, **kw):
        return None if "2026/12/01" in url else original(url, **kw)

    monkeypatch.setattr(sync, "_http_json", interrupted)
    with pytest.raises(ValueError, match="接續核對"):
        stocks.update("2330,6488", END, months=1)
    assert not list(tmp_path.glob("*.json"))
    pending = tmp_path / ".history-pending"
    assert len(list(pending.glob("*.json.gz"))) == 2
    file = next(pending.glob("TPEx*.json.gz"))
    data = json.loads(gzip.decompress(file.read_bytes()))
    if state == "wrong_day":
        data["report"]["date"] = "20261201"
    elif state == "wrong_shares":
        data["report"]["tables"][0]["totalTradingShares"] = "1"
    elif state == "expired":
        data["saved"] = "2024-01-02"
    file.write_bytes(b"bad" if state == "truncated" else gzip.compress(json.dumps(data).encode()))
    monkeypatch.setattr(sync, "_http_json", original)
    transport.clear()
    steps = []
    bars = stocks.update("2330,6488", END, months=1, progress=lambda *args: steps.append(args))
    assert bars[1]["last_shares"] == 3079434
    assert len(transport) == (1 if state == "clean" else 2)
    assert "暫存" in steps[0][-1]
    assert not list(pending.iterdir())
    transport.clear()
    stocks.update("2330,6488", END, months=1)
    assert len(transport) == 3


def test_never_follow_checkpoint_links(transport, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (tmp_path / ".history-pending").symlink_to(other, target_is_directory=True)
    with pytest.raises(ValueError, match="符號連結"):
        stocks.update("2330", END, months=1)
    assert not list(other.iterdir()) and not transport


def test_local_names_do_not_hide_verified_types_or_override_conflicting_boards(tmp_path, monkeypatch):
    from core import securities_master as securities
    monkeypatch.setattr(securities, "DATA_DIR", tmp_path)
    (tmp_path / "stock_official_sectors.json").write_text(
        json.dumps({"2330": {"name": "Local TSMC", "board": ".TW", "sector_name": "Foundry"}}))
    (tmp_path / "name_map.json").write_text(json.dumps({
        "6488": {"name": "Local Wafers"}, "8299": {"name": "Wrong venue", "board": ".TW"},
        "00687C": {"name": "USD listing", "board": ".TW"},
    }))
    master = securities.SecuritiesMaster()
    monkeypatch.setattr(securities.SecuritiesMaster, "_instance", master)
    verified = stocks.resolve_codes("2330,6488")
    assert verified["2330"].name == "Local TSMC" and verified["2330"].sector == "Foundry"
    assert verified["2330"].kind == "STOCK" and verified["6488"].board == ".TWO"
    for code in ("8299", "00687C"):
        with pytest.raises(ValueError):
            stocks.resolve_codes(code)


def market_workspace(folder, *, legacy=False):
    from core.db_helper import db_session

    database = folder / "institutional.db"
    with db_session(database) as db:
        db.execute("""CREATE TABLE daily_quotes(
            code TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume INTEGER, PRIMARY KEY(code,date)
        )""")
        if legacy:
            db.execute("""CREATE TABLE daily_quote_details (
                date TEXT, code TEXT, board TEXT, name TEXT, amount INTEGER, close REAL, volume INTEGER,
                observed_at TEXT, PRIMARY KEY(date,code))""")
    for day in ("2026-12-01", END):
        exchange_quotes.publish(database, day, {
            "2330": dict(board=".TW", name="台積電", amount=50000, o=500, h=500, l=500, c=500, v=100),
        }, exchange_quotes.parse_tpex(otc(day), day, details=True))
    return database


@pytest.mark.parametrize("legacy", [True, False])
def test_screen_can_reuse_certified_otc_bars_but_explicit_history_still_refreshes(transport, tmp_path, legacy):
    db = market_workspace(tmp_path, legacy=legacy)
    steps = []
    rows = stocks.update("6488,8299", END, months=1, progress=lambda *a: steps.append(a), screen_database=db)
    assert not transport and [(s[0], s[1]) for s in steps] == [(1, 2), (2, 2)]
    assert all("已核對本機兩市場日報" in s[-1] for s in steps)
    assert rows[0]["last_shares"] == 3079434 and rows[1]["last_shares"] == 1001
    assert stocks.update("6488,8299", END, months=1) == rows
    assert len(transport) == 2


@pytest.mark.parametrize("change", [
    "UPDATE daily_quotes SET open=530 WHERE code='6488' AND date=?",
    "UPDATE daily_quote_details SET high=550 WHERE code='6488' AND date=?",
    "UPDATE daily_quote_details SET low=NULL WHERE code='6488' AND date=?",
    "UPDATE daily_quotes SET volume=3079 WHERE code='8299' AND date=?",
    "UPDATE daily_quote_details SET observed_at='stale' WHERE code='2330' AND date=?",
    "UPDATE daily_quote_details SET board='.TW' WHERE code='6488' AND date=?",
    "UPDATE daily_quote_sessions SET volume_unit='lots' WHERE date=?",
    "DELETE FROM daily_quotes WHERE code='2330' AND date=?",
])
def test_mismatched_otc_day_refreshes_the_entire_session(transport, tmp_path, change):
    from core.db_helper import db_session

    db = market_workspace(tmp_path)
    with db_session(db) as connection:
        connection.execute(change, (END,))
    steps = []
    rows = stocks.update("6488,8299", END, months=1, screen_database=db, progress=lambda *a: steps.append(a))
    assert len(transport) == 1 and "2026/12/02" in transport[0]
    assert "本機" not in steps[0][-1] and "本機" in steps[1][-1]
    assert rows[0]["last_shares"] == 3079434
    assert json.loads((tmp_path / "6488_TWO.json").read_text())["o"][-1] == 538


def test_screen_never_uses_a_corrupt_or_unverified_market_database(transport, tmp_path):
    path = tmp_path / "old.db"
    path.write_text("bad")
    recent = stocks.update("6488", END, months=1, screen_database=path)
    assert recent[0]["last_shares"] == 3079434 and len(transport) == 2 and path.read_text() == "bad"


def test_cli_resume_after_screening_checks_both_the_database_and_files(transport, tmp_path, monkeypatch, capsys):
    import main

    db = market_workspace(tmp_path)
    monkeypatch.setattr(sync, "DB_PATH", str(db))
    main.cmd_sync(SimpleNamespace(type="history", codes="6488", date=END, months=1, limit=None, reuse_reports=True))
    out = capsys.readouterr().out
    assert out.count("已核對本機兩市場日報") == 2
    assert "3,079,434 股" in out and not transport
    with pytest.raises(SystemExit, match="2"):
        main.cmd_sync(SimpleNamespace(type="quote", date=END, reuse_reports=True))
