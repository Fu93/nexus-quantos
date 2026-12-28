"""Independent checks of the exchange lot/share conversion and daily publication."""
from datetime import datetime
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from core import margin_history as hist
from core.db_helper import db_session
from core.margin_chip_engine import sync_margin_data

DAY = "2026-12-22"


@pytest.fixture
def statements(monkeypatch):
    """One listing and one OTC stock, expressed in the boards' different column orders."""
    monkeypatch.setattr(hist, "market_now", lambda: datetime(2026, 12, 24, 17))
    date_fields = {"date": "20261222", "stat": "OK"}
    otc_table = {"date": "115/12/22", "totalCount": 1}
    lending = ["2330", "甲", "26,000", "0", "2,000", "0", "24,000", "500,000",
               "100,010", "5,000", "100", "-4", "104,906", "700", ""]
    credit = ["2330", "甲", "50", "10", "5", "65", "100", "500",
              "2", "0", "0", "26", "24", "500", "0", "O"]
    otc_credit = ["6488", "乙", "90", "16", "5", "1", "100", "0", "20", "500",
                  "2", "1", "2", "1", "0", "0", "0", "500", "0", ""]
    urls = []
    data = {
        "MI_MARGN": dict(date_fields, tables=[
            {"data": [["融資(交易單位)", *credit[2:7]], ["融券(交易單位)", *credit[8:13]]]},
            {"data": [credit], "fields": "代號 名稱 買進 賣出 現金償還 前日餘額 今日餘額 次一營業日限額 買進 賣出 現券償還 前日餘額 今日餘額 次一營業日限額 資券互抵 註記".split()},
        ]),
        "TWT93U": dict(date_fields, total=2, hints="單位：股", data=[lending, ["", "合計", *lending[2:]]],
                       fields="代號 名稱 前日餘額 賣出 買進 現券 今日餘額 次一營業日限額 前日餘額 當日賣出 當日還券 當日調整 當日餘額 次一營業日可限額 備註".split()),
        "balance": dict(date_fields, tables=[
            dict(otc_table, data=[otc_credit], summary=[["", "合計(張)", *otc_credit[2:]]],
                 fields="代號 名稱 前資餘額(張) 資買 資賣 現償 資餘額 資屬證金 資使用率(%) 資限額 前券餘額(張) 券賣 券買 券償 券餘額 券屬證金 券使用率(%) 券限額 資券相抵(張) 備註".split())
        ]),
        "sbl": dict(date_fields, tables=[
            dict(otc_table, data=[["6488", "乙", "2,000", "1,000", "2,000", "1,000", "0",
                                   "500,000", "0", "0", "0", "0", "0", "3,000", ""]],
                 fields="股票代號 股票名稱 前日餘額 賣出 買進 現券 當日餘額 限額 前日餘額 當日賣出 當日還券 當日調整數額 當日餘額 次一營業日可借券賣出限額 備註".split()),
        ]),
    }

    def read(url):
        parts = urlparse(url)
        name = parts.path.split("/")[-1]
        urls.append(name)
        if name in ("MI_MARGN", "TWT93U"):
            assert url.startswith(hist.TWSE)
            assert parse_qs(parts.query)["date"] == ["20261222"]
        else:
            assert url.startswith(hist.TPEX)
            assert parse_qs(parts.query)["date"] == ["2026/12/22"]
        return data[name]

    monkeypatch.setattr(hist, "_download", read)
    return data, urls


def stored(path):
    with db_session(path, readonly=True, row_factory=True) as db:
        return [{row["stock_id"]: dict(row) for row in db.execute(f"SELECT * FROM {table}")}
                for table in ("margin_daily", "sbl_daily")]


def test_both_markets_exact_shares_and_compatible_lot_columns(tmp_path, statements):
    from tools import backfill_macro_and_margin as legacy

    path = tmp_path / "new" / "alternate.db"
    assert sync_margin_data(path, DAY) == 2
    assert sorted(statements[1]) == sorted(statements[0])
    credit, raw = stored(path)
    assert set(credit) == set(raw) == {"2330", "6488"}
    assert raw["2330"]["balance_shares"] == 104906
    assert raw["2330"]["adjustment_shares"] == -4
    assert raw["2330"]["next_limit_shares"] == 700
    assert raw["2330"]["short_shares"] == 24000
    assert credit["2330"]["margin_diff"] == 35
    assert credit["2330"]["short_balance"] == 24
    assert credit["2330"]["short_margin_ratio"] == 24
    assert credit["2330"]["sbl_balance"] == 104.906
    assert credit["2330"]["sbl_diff"] == 4.896
    assert credit["2330"]["sbl_sell"] == 5 and credit["2330"]["sbl_limit"] == .7
    assert credit["6488"]["margin_diff"] == 10 and credit["6488"]["short_diff"] == -2
    assert raw["6488"]["balance_shares"] == credit["6488"]["sbl_balance"] == 0
    assert legacy.fetch_twse_margin_date(DAY) == [tuple(credit["2330"].values())]
    assert legacy.fetch_tpex_margin_date(DAY) == [tuple(credit["6488"].values())]
    assert sync_margin_data(path, DAY) == 2 and stored(path) == [credit, raw]


@pytest.mark.parametrize("defect", [
    "timeout", "stat", "stale", "stale_otc", "bad_units", "truncated", "total", "missing_sbl",
    "short_mismatch", "broken_lending", "bad_count", "bad_width", "invalid_session_count",
    "unusable", "negative", "missing", "fraction", "invalid_symbols", "duplicate",
    "bad_summary", "bad_units_tw", "bad_units_otc", "missing_lending_totals",
    "wrong_total", "wrong_sbl_total", "wrong_totals_shape", "credit_mismatch", "both_boards",
])
def test_never_partially_publish_on_a_bad_day(tmp_path, statements, defect, monkeypatch):
    path = tmp_path / "margin.db"
    sync_margin_data(path, DAY)
    before = stored(path)
    data, _ = statements
    tw = data["MI_MARGN"]["tables"]
    sbl = data["TWT93U"]
    otc = data["balance"]["tables"][0]
    otc_sbl = data["sbl"]["tables"][0]
    tw[1]["data"][0][-1] = "changed"
    if defect == "timeout":
        def fail(url):
            raise TimeoutError
        monkeypatch.setattr(hist, "_download", fail)
    elif defect == "stat":
        data["balance"]["stat"] = "Unavailable"
    elif defect == "stale":
        data["balance"]["date"] = "20261221"
    elif defect == "stale_otc":
        otc_sbl["date"] = "115/12/21"
    elif defect == "bad_units":
        sbl["hints"] = "單位：張"
    elif defect == "truncated":
        sbl["data"] = sbl["data"][:-1]
    elif defect == "total":
        sbl["total"] = 3
    elif defect == "missing_sbl":
        otc_sbl["data"][0][0] = "6613"
    elif defect == "short_mismatch":
        otc_sbl["data"][0][6] = "1000"
    elif defect == "broken_lending":
        otc_sbl["data"][0][12] = "1"
    elif defect == "bad_count":
        otc["totalCount"] = 0
    elif defect == "bad_width":
        otc["data"][0].pop()
    elif defect == "invalid_session_count":
        otc["fields"][0] = "公司"
    elif defect == "unusable":
        otc_sbl["data"][0][8] = "1,2,3"
    elif defect == "negative":
        otc_sbl["data"][0][8] = "-1"
    elif defect == "missing":
        tw[1]["data"][0][4] = "--"
    elif defect == "fraction":
        tw[1]["data"][0][4] = "1.9"
    elif defect == "invalid_symbols":
        otc["data"][0][0] = ""
    elif defect == "duplicate":
        otc_sbl["data"] *= 2
        otc_sbl["totalCount"] = 2
    elif defect == "bad_summary":
        otc.pop("summary")
    elif defect == "bad_units_tw":
        tw[0]["data"][0][0] = "融資(元)"
    elif defect == "bad_units_otc":
        otc["summary"][0][1] = "合計(股)"
    elif defect == "missing_lending_totals":
        sbl["data"][-1][1] = "公司"
    elif defect == "wrong_total":
        otc["summary"][0][3] = "9"
    elif defect == "wrong_sbl_total":
        sbl["data"][-1][8] = "9"
    elif defect == "wrong_totals_shape":
        tw[0]["data"] = None
    elif defect == "credit_mismatch":
        otc["data"][0][3] = otc["summary"][0][3] = "90"
    else:
        otc["data"][0][0] = otc_sbl["data"][0][0] = "2330"
    with pytest.raises((hist.MarginDataError, TimeoutError)):
        sync_margin_data(path, DAY)
    assert stored(path) == before


def test_write_failure_preserves_both_statements(tmp_path, statements):
    path = tmp_path / "statements.db"
    sync_margin_data(path, DAY)
    before = stored(path)
    statements[0]["sbl"]["tables"][0]["data"][0][13] = "65"
    with db_session(path) as db:
        db.execute("""CREATE TRIGGER reject_update BEFORE INSERT ON margin_daily
                      BEGIN SELECT RAISE(ABORT, 'failed'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        sync_margin_data(path, DAY)
    assert stored(path) == before


def test_offline_closed_day_and_board_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(hist, "market_now", lambda: datetime(2026, 12, 22, 13, 29))
    path = tmp_path / "offline.db"
    assert hist._closed_session() == "2026-12-21"
    for day in (DAY, "2026-12-20", "2026-12-30"):
        with pytest.raises(hist.MarginDataError, match="completed"):
            hist.sync_session(path, day)
    with pytest.raises(hist.MarginDataError, match="offline"):
        hist.sync_session(path)
    with pytest.raises(hist.MarginDataError, match="board"):
        hist.credit_rows("bad", "2026-12-21")
    assert not path.exists()


def test_backfill_and_cli_use_real_counts_and_requested_paths(monkeypatch, tmp_path, capsys):
    import main
    from core import margin_chip_engine
    from tools import backfill_macro_and_margin as legacy

    monkeypatch.setattr(hist, "market_now", lambda: datetime(2026, 12, 22, 18))
    monkeypatch.setattr(hist.time, "sleep", lambda seconds: None)
    got = []

    def collect(db_path, day):
        got.append((Path(db_path), str(day)))
        return 1651

    monkeypatch.setattr(hist, "sync_session", collect)
    path = tmp_path / "chosen.db"
    assert sync_margin_data(path) == 8255
    assert [row[1] for row in got] == [f"2026-12-{d}" for d in (22, 21, 18, 17, 16)]
    assert legacy.backfill_margin_recent_dates(2, path) == 3302
    assert all(row[0] == path for row in got)
    with pytest.raises(ValueError):
        hist.backfill(0, path)
    main.cmd_sync(SimpleNamespace(type="margin", date=DAY))
    assert got[-1][1] == DAY
    assert "1,651" in capsys.readouterr().out

    def fail(**kw):
        raise hist.MarginDataError("stale report")

    monkeypatch.setattr(margin_chip_engine, "sync_margin_data", fail)
    with pytest.raises(SystemExit):
        main.cmd_sync(SimpleNamespace(type="margin", date=DAY))
    assert "stale report" in capsys.readouterr().out


def test_strategy_crawler_filters_mi_margn_by_security_and_date(monkeypatch, statements):
    from core import institutional_flows as flows
    from taiwan_strategy.crawler.twse_crawler import TWSECrawler

    monkeypatch.setattr(flows, "market_now", lambda: datetime(2026, 12, 24, 17))
    crawler = TWSECrawler()

    def read(url, params):
        assert url.endswith("/MI_MARGN") and params["date"] == "20261222"
        assert params["selectType"] == "ALL"
        return statements[0]["MI_MARGN"]

    monkeypatch.setattr(crawler, "_fetch_json", read)
    try:
        frame = crawler.fetch_margin_trading("2330.TW", DAY)
        assert frame.stock_id.tolist() == ["2330"]
        row = frame.iloc[0]
        assert (row.margin_buy, row.margin_sell, row.margin_balance, row.margin_limit) == (50, 10, 100, 500)
        assert (row.short_buy, row.short_sell, row.short_balance, row.short_limit) == (2, 0, 24, 500)
        assert "sbl_balance" not in frame
        assert crawler.fetch_margin_trading("0050", DAY).empty
        assert crawler.fetch_margin_trading("2330", "2026-12-25").empty
        statements[0]["MI_MARGN"]["date"] = "20261221"
        assert crawler.fetch_margin_trading("2330", DAY).empty
    finally:
        crawler.close()
