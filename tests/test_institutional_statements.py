"""Two dated institutional statements. All integer quantities are shares."""
from datetime import datetime
from types import SimpleNamespace
import sqlite3

import pandas as pd
import pytest

from core import broker_chip, institutional_flows as flows, market_data_sync as sync
from core.db_helper import db_session
from taiwan_strategy.crawler.institutional_crawler import InstitutionalCrawler
from taiwan_strategy.crawler.twse_crawler import TWSECrawler

DAY = "2026-12-22"


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(flows, "market_now", lambda: datetime(2026, 12, 22, 17))


@pytest.fixture
def statements(monkeypatch):
    # The proprietary desk net is positive even though the three-category total is negative.
    tw = dict(stat="OK", date="20261222", total=1,
              fields=("證券代號 證券名稱 外陸資買進股數(不含外資自營商) 外陸資賣出股數(不含外資自營商) "
                      "外陸資買賣超股數(不含外資自營商) 外資自營商買進股數 外資自營商賣出股數 外資自營商買賣超股數 "
                      "投信買進股數 投信賣出股數 投信買賣超股數 自營商買賣超股數 自營商買進股數(自行買賣) "
                      "自營商賣出股數(自行買賣) 自營商買賣超股數(自行買賣) 自營商買進股數(避險) "
                      "自營商賣出股數(避險) 自營商買賣超股數(避險) 三大法人買賣超股數").split(),
              data=[["2330", "甲", "11,453,839", "18,023,764", "-6,569,925", "0", "0", "0",
                     "385,452", "41,960", "343,492", "744,831", "226,300", "64,180", "162,120",
                     "620,850", "38,139", "582,711", "-5,481,602"]])
    table = dict(title="三大法人買賣明細資訊", date="115/12/22", totalCount=1,
                 fields=["代號", "名稱"] + ["買進股數", "賣出股數", "買賣超股數"] * 7 + ["三大法人買賣超股數合計"],
                 data=[["00411A", "乙", "1,283,000", "1,704,000", "-421,000", "0", "0", "0",
                        "1,283,000", "1,704,000", "-421,000", "0", "0", "0", "0", "0", "0",
                        "6,618,122", "3,279,834", "3,338,288", "6,618,122", "3,279,834",
                        "3,338,288", "2,917,288"]])
    otc = dict(stat="ok", date="20261222", tables=[table, {}])
    calls = []

    def read(url, tpex=False):
        if tpex:
            assert "/dailyTrade?" in url and "type=Daily" in url and "date=2026/12/22" in url
        else:
            assert "/T86?" in url and "selectType=ALLBUT0999" in url and "date=20261222" in url
        calls.append("TPEx" if tpex else "TWSE")
        return otc if tpex else tw

    monkeypatch.setattr(sync, "_http_json", read)
    return tw, otc, calls


@pytest.mark.parametrize("value", [DAY, "1151222", "20261222", None])
def test_day_formats(value):
    assert flows.reporting_day(value) == DAY


@pytest.mark.parametrize("value", ["", "2026/12/22", "1151232", "20261220", "20261223", "20260230", "20261225"])
def test_invalid_or_unobservable_dates(value, statements):
    with pytest.raises(flows.InstitutionalDataError):
        flows.reporting_day(value)
    assert TWSECrawler._to_twse_date(value) is None
    assert not statements[2]


def test_market_open_uses_previous_close(monkeypatch):
    monkeypatch.setattr(flows, "market_now", lambda: datetime(2026, 12, 22, 13, 29))
    assert flows.reporting_day() == "2026-12-21"
    with pytest.raises(flows.InstitutionalDataError, match="completed"):
        flows.reporting_day(DAY)


def test_both_boards_and_the_strategy_agree_after_a_column_move(tmp_path, statements, monkeypatch):
    tw, otc, calls = statements
    tw["fields"].reverse()
    tw["data"][0].reverse()
    db_path = tmp_path / "reports.db"
    source = sync.MarketDataSync(str(db_path))
    assert source.sync_institutional_chips("1151222") == {
        "trade_date": DAY, "twse_count": 1, "tpex_count": 1, "total_updated": 2,
    }
    source.sync_institutional_chips()
    assert calls == ["TWSE", "TPEx"] * 2
    with db_session(db_path, readonly=True) as db:
        assert flows.has_both_boards(db, DAY)
        assert not flows.has_both_boards(db, "2026-12-21")
        rows = db.execute("""SELECT code, foreign_net, trust_net, dealer_net, dealer_prop_net,
                           dealer_hedge_net, total_net FROM institutional_daily ORDER BY code""").fetchall()
        assert rows == [
            ("00411A", -421000, 0, 3338288, 0, 3338288, 2917288),
            ("2330", -6569925, 343492, 744831, 162120, 582711, -5481602),
        ]

    crawler = TWSECrawler()
    monkeypatch.setattr(crawler, "_fetch_json", lambda url, params: tw if params["date"] == "20261222" else None)
    strategy = InstitutionalCrawler(twse_crawler=crawler)
    try:
        row = strategy.fetch_all_institutional("2330.TW", DAY, DAY).iloc[0]
        assert row.date == pd.Timestamp(DAY)
        assert row.dealer_prop_net == 162120 and row.dealer_hedge_net == 582711
        assert row.dealer_net == 744831 and row.total_net == -5481602
        assert strategy.fetch_dealer("2330", DAY, DAY).dealer_net.tolist() == [744831]
        assert strategy.fetch_investment_trust("2330", DAY, DAY).trust_net.tolist() == [343492]
        assert strategy.calc_foreign_net_positive("2330", DAY, DAY) is False
        assert strategy.calc_foreign_net_positive("2330", "2026-12-21", DAY) is None
        assert strategy.calc_foreign_net_positive("0050", DAY, DAY) is None
        assert crawler.fetch_institutional_daily("2026-12-23").empty
    finally:
        strategy.close()
        crawler.close()


@pytest.mark.parametrize("defect", [
    "wrong_day", "bad_roc", "error_status", "empty_table", "repeated_label", "missing_total",
    "invalid_symbol", "blank_name", "invalid_group", "negative_buy", "overflow", "missing_count",
    "fraction", "net", "dealer", "all", "duplicate", "overlap", "bad_header", "bad_otc_total",
    "bad_foreign_combo", "truncated", "bad_otc_shape", "bad_group_order",
])
def test_discard_a_bad_pair_with_no_partial_publish(tmp_path, statements, defect):
    tw, otc, _ = statements
    db_path = tmp_path / "reports.db"
    source = sync.MarketDataSync(str(db_path))
    source.sync_institutional_chips()
    t, table = tw["data"][0], otc["tables"][0]
    o = table["data"][0]
    t[0] = "2603"  # Would be newly inserted if the update weren't atomic.
    if defect == "wrong_day":
        otc["date"] = "20261221"
    elif defect == "bad_roc":
        table["date"] = "115/12/21"
    elif defect == "error_status":
        tw["stat"] = "no data"
    elif defect == "empty_table":
        otc["tables"] = []
    elif defect == "repeated_label":
        tw["fields"][3] = tw["fields"][4]
    elif defect == "missing_total":
        tw["fields"][-1] = "買進"
    elif defect == "invalid_symbol":
        o[0] = "合計"
    elif defect == "blank_name":
        t[1] = " "
    elif defect == "invalid_group":
        t[2] = "11,45,3839"
    elif defect == "negative_buy":
        o[2] = "-1"
    elif defect == "overflow":
        t[6] = 10**17
    elif defect == "missing_count":
        t[12] = "--"
    elif defect == "fraction":
        t[15] = "3.4"
    elif defect == "net":
        o[4] = "421,000"
    elif defect == "dealer":
        t[11] = "0"
    elif defect == "all":
        t[-1] = t[14]
    elif defect == "duplicate":
        tw["data"].append(t)
        tw["total"] += 1
    elif defect == "overlap":
        t[0] = o[0]
    elif defect == "bad_header":
        table["title"] = "盤後定價"
    elif defect == "bad_otc_total":
        o[-1] = "0"
    elif defect == "bad_foreign_combo":
        o[5:8] = ["5", "0", "5"]
    elif defect == "truncated":
        tw["total"] = 2
    elif defect == "bad_otc_shape":
        o.pop()
    elif defect == "bad_group_order":
        table["fields"][3] = "買進股數"
    with pytest.raises(flows.InstitutionalDataError):
        source.sync_institutional_chips(DAY)
    with db_session(db_path, readonly=True) as db:
        assert flows.has_both_boards(db, DAY)
        assert db.execute("SELECT code FROM institutional_daily ORDER BY code").fetchall() == [("00411A",), ("2330",)]


def test_delivery_receipt_needs_both_boards_and_exact_count(tmp_path, statements, monkeypatch):
    path = tmp_path / "cache.db"
    monkeypatch.setattr(broker_chip, "FROZEN_DEMO", False)
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
    manager = broker_chip.InstitutionalDataManager(str(path))
    with db_session(path) as db:
        assert not flows.has_both_boards(db, DAY)
    assert manager.fetch_and_store_twse(DAY)
    with db_session(path) as db:
        assert not flows.has_both_boards(db, DAY)
    assert manager.fetch_and_store_tpex(DAY)
    with db_session(path, readonly=True) as db:
        assert not flows.has_both_boards(db, DAY)
    manager._sync_market_if_needed(blocking=True)
    manager._sync_market_if_needed(blocking=True)
    manager._do_sync_market()
    assert statements[2] == ["TWSE", "TPEx"] * 2
    with db_session(path) as db:
        assert flows.has_both_boards(db, DAY)
        db.execute("UPDATE institutional_daily SET total_net=total_net+100 WHERE code='2330'")
        assert not flows.has_both_boards(db, DAY)
    manager._do_sync_market()
    with db_session(path) as db:
        assert flows.has_both_boards(db, DAY)
        db.execute("DELETE FROM institutional_daily WHERE code='00411A'")
        assert not flows.has_both_boards(db, DAY)
    other = broker_chip.InstitutionalDataManager(str(tmp_path / "other.db"))
    other._sync_market_if_needed(blocking=True)
    assert statements[2] == ["TWSE", "TPEx"] * 4
    statements[0]["date"] = "20260102"
    assert not manager.fetch_and_store_twse(DAY)
    manager._do_sync_market()
    with db_session(path) as db:
        assert not flows.has_both_boards(db, DAY)


def test_retain_previous_pair_on_write_error_and_add_columns_for_old_db(tmp_path, statements):
    path = tmp_path / "legacy.db"
    with db_session(path) as db:
        db.execute("""CREATE TABLE institutional_daily (
            trade_date TEXT, code TEXT, foreign_net INTEGER, trust_net INTEGER,
            dealer_net INTEGER, total_net INTEGER, PRIMARY KEY(trade_date, code))""")
    engine = sync.MarketDataSync(str(path))
    engine.sync_institutional_chips()
    with db_session(path) as db:
        db.execute("""CREATE TRIGGER block_insert BEFORE INSERT ON institutional_daily
                    WHEN NEW.code='00411A' BEGIN SELECT RAISE(ABORT, 'simulated write failure'); END""")
    statements[0]["data"][0][0] = "2603"
    with pytest.raises(sqlite3.IntegrityError, match="write failure"):
        engine.sync_institutional_chips()
    with db_session(path, readonly=True) as db:
        assert flows.has_both_boards(db, DAY)
        assert db.execute("SELECT COUNT(*) FROM institutional_daily WHERE code='2603'").fetchone()[0] == 0


def test_recheck_parsed_rows_at_transaction_boundary(tmp_path, statements):
    rows = flows.parse_twse(statements[0], DAY)
    for reports in [[], [rows, []], [rows, rows, rows], [[{**rows[0], "date": "2026-12-21"}]],
                    [[{**rows[0], "total_net": 0}]], [[{**rows[0], "dealer_net": None}]]]:
        with pytest.raises(flows.InstitutionalDataError):
            flows.publish(str(tmp_path / "unused.db"), DAY, *reports)
    assert not (tmp_path / "unused.db").exists()


@pytest.mark.parametrize("env", ["QUANTOS_FROZEN_DEMO", "QUANTOS_OFFLINE"])
def test_disabled_fetches_make_no_http_requests(tmp_path, monkeypatch, env):
    monkeypatch.setenv(env, "1")
    monkeypatch.setattr(sync.urllib.request, "urlopen", lambda *a, **k: pytest.fail("unexpected network"))
    x = TWSECrawler()
    monkeypatch.setattr(x._session, "get", lambda *a, **k: pytest.fail("unexpected HTTP"))
    try:
        assert x.fetch_institutional_daily(DAY).empty
        assert x.fetch_margin_trading("2330", DAY).empty
        assert x.fetch_daily_price("2330", DAY, DAY).empty
    finally:
        x.close()
    db_path = str(tmp_path / "disabled.db")
    manager = broker_chip.InstitutionalDataManager(db_path)
    manager._sync_market_if_needed(blocking=True)
    manager._do_sync_market()
    assert sync._http_json("https://www.twse.com.tw/") is None
    with pytest.raises(flows.InstitutionalDataError):
        sync.MarketDataSync(db_path).sync_institutional_chips()


def test_cli_exits_nonzero_with_no_false_success(statements, tmp_path, monkeypatch, capsys):
    import main

    source = sync.MarketDataSync(str(tmp_path / "reports.db"))
    monkeypatch.setattr(sync, "MarketDataSync", lambda: source)
    args = SimpleNamespace(type="chip", date=DAY)
    main.cmd_sync(args)
    out = capsys.readouterr().out
    assert DAY in out and "TWSE 1" in out and "TPEx 1" in out
    statements[1]["tables"][0]["date"] = "115/12/21"
    with pytest.raises(SystemExit) as exit_status:
        main.cmd_sync(args)
    out = capsys.readouterr().out
    assert exit_status.value.code == 1
    assert "保留既有紀錄" in out and "[OK]" not in out and "[完成]" not in out


def test_monthly_crawler_rejects_wrong_symbol_month_bad_ohlc_and_missing_volume(monkeypatch):
    doc = dict(fields="日期 成交股數 收盤價 開盤價 最高價 最低價".split(), title="115年12月 2330 甲", total=5,
               stat="OK", date="20261201", data=[
                   ["115/12/17", "500", "--", "10", "11", "9"],
                   ["115/12/18", "1.5", "9", "10", "11", "9"],
                   ["115/12/21", "500", "12", "10", "11", "9"],
                   ["115/12/22", "1,000", "9.75", "10", "11", "9"],
                   ["115/12/23", "3,000", "9.75", "10", "11", "9"],
               ])
    x = TWSECrawler()
    monkeypatch.setattr(x, "_fetch_json", lambda url, params: doc)
    try:
        df = x.fetch_daily_price("2330.tw", "2026-12-17", "2026-12-24")
        assert df.to_dict("records") == [dict(date=pd.Timestamp(DAY), stock_id="2330", volume=1000,
                                              open=10, close=9.75, high=11, low=9, max=11, min=9)]
        assert x.fetch_daily_price("2330", DAY, DAY).close.tolist() == [9.75]
        assert x.fetch_daily_price("2330.TWO", DAY, DAY).empty
        assert x.fetch_daily_price("0050", DAY, DAY).empty
        assert x.fetch_daily_price("2330", "2026-11-02", "2026-11-06").empty
        assert x.fetch_daily_price("2330", DAY, "2026-12-21").empty
        doc["data"][-1][0] = doc["data"][-2][0]
        assert x.fetch_daily_price("2330", DAY).empty
        doc["data"][-1][0] = "114/12/23"
        assert x.fetch_daily_price("2330", DAY).empty
        doc["total"] += 1
        assert x.fetch_daily_price("2330", DAY).empty
        assert x.fetch_institutional_daily(DAY).empty
    finally:
        x.close()
