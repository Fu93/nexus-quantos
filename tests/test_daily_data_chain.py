# -*- coding: utf-8 -*-
"""
Daily data chain contracts:
- A failed/empty official source is an error, never a fresh success.
- A successful source with an old latest date is stale, not ok.
- Low coverage on the latest date is an error.
- Market snapshot UPSERT preserves inst_total and never NULLs old values.
- Expected monthly revenue / EPS periods follow the legal publication calendar.
"""
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from core import daily_data_chain as chain
from core.market_data_sync import MarketDataSync


class _FakeSyncer:
    def __init__(self, db_path, market_db_path=None):
        self.db_path = str(db_path)
        self.market_db_path = str(market_db_path or db_path)

    def _tracked_codes(self):
        return {"2330": ".TW", "2317": ".TW", "0050": ".TW"}


def _init_inst(path):
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE daily_quotes (
            code TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume INTEGER
        );
        CREATE TABLE institutional_daily (
            trade_date TEXT, code TEXT, foreign_net INTEGER, trust_net INTEGER,
            dealer_net INTEGER, total_net INTEGER, fetched_at TEXT
        );
        CREATE TABLE monthly_revenue (
            code TEXT, year_month TEXT, revenue REAL, mom_pct REAL, yoy_pct REAL
        );
        CREATE TABLE eps_quarterly (
            code TEXT, year INTEGER, season INTEGER, eps REAL,
            op_income REAL, non_op_income REAL, pre_tax_income REAL, eps_annualized REAL
        );
        CREATE TABLE sync_log (task TEXT PRIMARY KEY, last_sync TEXT);
        """
    )
    return con


def test_expected_revenue_month_follows_publication_deadline():
    assert chain.expected_revenue_month(date(2026, 10, 18)) == "2026-09"
    assert chain.expected_revenue_month(date(2026, 11, 5)) == "2026-09"
    assert chain.expected_revenue_month(date(2026, 11, 11)) == "2026-10"
    assert chain.expected_revenue_month(date(2026, 1, 5)) == "2025-11"
    assert chain.expected_revenue_month(date(2026, 1, 9)) == "2025-11"
    assert chain.expected_revenue_month(date(2026, 1, 10)) == "2025-12"
    assert chain.expected_revenue_month(date(2026, 1, 11)) == "2025-12"


def test_expected_eps_period_uses_annual_and_interim_filing_windows():
    assert chain.expected_eps_period(date(2026, 10, 18)) == "2026Q2"
    assert chain.expected_eps_period(date(2026, 11, 20)) == "2026Q3"
    assert chain.expected_eps_period(date(2026, 5, 20)) == "2026Q1"
    assert chain.expected_eps_period(date(2026, 3, 1)) == "2025Q3"
    assert chain.expected_eps_period(date(2026, 3, 30)) == "2025Q3"
    assert chain.expected_eps_period(date(2026, 3, 31)) == "2025Q4"
    for month, day, before, after in [(5, 15, "2025Q4", "2026Q1"), (8, 14, "2026Q1", "2026Q2"),
                                      (11, 14, "2026Q2", "2026Q3")]:
        assert chain.expected_eps_period(date(2026, month, day - 1)) == before
        assert chain.expected_eps_period(date(2026, month, day)) == after


def test_empty_sources_are_error_even_if_old_rows_exist(tmp_path):
    db = tmp_path / "institutional.db"
    con = _init_inst(db)
    con.execute("INSERT INTO daily_quotes VALUES ('2330','2026-10-05',1,1,1,1,1)")
    con.commit()
    con.close()
    syncer = _FakeSyncer(db)
    syncer.sync_daily_quotes = lambda target: {
        "twse_count": 0, "tpex_count": 0, "total_updated": 0, "trade_date": "2026-10-16"
    }
    rep = chain._sync_daily_quotes(syncer, "2026-10-16", "2026-10-16")
    assert rep["status"] == "error"
    assert rep["error"] == "BOTH_SOURCES_EMPTY"
    assert rep["latest"] == "2026-10-05"


def test_one_side_empty_is_error_not_partial_success(tmp_path):
    db = tmp_path / "institutional.db"
    con = _init_inst(db)
    con.commit()
    con.close()
    syncer = _FakeSyncer(db)
    syncer.sync_daily_quotes = lambda target: {
        "twse_count": 100, "tpex_count": 0, "total_updated": 100, "trade_date": "2026-10-16"
    }
    rep = chain._sync_daily_quotes(syncer, "2026-10-16", "2026-10-16")
    assert rep["status"] == "error"
    assert rep["error"] == "TPEX_EMPTY"


def test_successful_source_with_old_latest_is_stale(tmp_path):
    db = tmp_path / "institutional.db"
    con = _init_inst(db)
    con.execute("INSERT INTO daily_quotes VALUES ('2330','2026-10-05',1,1,1,1,1)")
    con.commit()
    con.close()
    syncer = _FakeSyncer(db)
    syncer.sync_daily_quotes = lambda target: {
        "twse_count": 2, "tpex_count": 1, "total_updated": 3, "trade_date": "2026-10-05"
    }
    rep = chain._sync_daily_quotes(syncer, "2026-10-16", "2026-10-16")
    assert rep["status"] == "stale"
    assert rep["latest"] == "2026-10-05"
    assert "BEHIND_EXPECTED" in rep["error"]


def test_latest_date_with_low_coverage_is_error(tmp_path):
    db = tmp_path / "institutional.db"
    con = _init_inst(db)
    con.execute("INSERT INTO daily_quotes VALUES ('2330','2026-10-16',1,1,1,1,1)")
    con.commit()
    con.close()
    syncer = _FakeSyncer(db)
    syncer.sync_daily_quotes = lambda target: {
        "twse_count": 1, "tpex_count": 1, "total_updated": 1, "trade_date": "2026-10-16"
    }
    rep = chain._sync_daily_quotes(syncer, "2026-10-16", "2026-10-16")
    assert rep["status"] == "error"
    assert rep["error"].startswith("COVERAGE_LOW:")
    assert rep["coverage"]["latest_rows"] == 1
    assert rep["coverage"]["universe"] == 3


def test_monthly_revenue_source_success_but_old_month_is_stale(tmp_path):
    db = tmp_path / "institutional.db"
    con = _init_inst(db)
    con.execute("INSERT INTO monthly_revenue VALUES ('2330','2026-08',100,0,0)")
    con.commit()
    con.close()
    syncer = _FakeSyncer(db)
    syncer.sync_monthly_revenue = lambda: {
        "twse_count": 2, "tpex_count": 1, "total_updated": 3, "latest_ym": "2026-08"
    }
    rep = chain._sync_monthly_revenue(syncer, "2026-09")
    assert rep["status"] == "stale"
    assert rep["latest"] == "2026-08"
    assert rep["expected"] == "2026-09"


def test_market_snapshot_write_does_not_leak_old_values_into_new_snapshot(tmp_path):
    db = tmp_path / "market_data.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE market (code TEXT PRIMARY KEY, board TEXT, pe REAL, yield REAL, pb REAL,"
        " industry TEXT, inst_total REAL, fetched_at TEXT, snapshot_date TEXT)"
    )
    con.execute(
        "INSERT INTO market VALUES ('2330','.TW',10.0,2.0,3.0,'99',12345,'2026-10-05','2026-10-05')"
    )
    con.commit()
    con.close()

    syncer = MarketDataSync(db_path=str(tmp_path / "institutional.db"), market_db_path=str(db))
    n = syncer._write_market_snapshot(
        {"2330": {"board": ".TW", "pe": 20.0, "yield": 4.0, "pb": None, "industry": "31"}},
        "2026-10-16",
    )
    assert n == 1
    con = sqlite3.connect(db)
    row = con.execute(
        "SELECT pe, yield, pb, industry, inst_total, snapshot_date FROM market WHERE code='2330'"
    ).fetchone()
    assert row[0] == 20.0
    assert row[1] == 4.0
    assert row[2] is None         # NULL from this run must not reuse old PB under a new date
    assert row[3] == "31"
    assert row[4] == 12345        # _write alone does not touch inst_total (sync refreshes it separately)
    assert row[5] == "2026-10-16"

    # A later snapshot with all-None values must clear the fields, not carry old ones forward.
    syncer._write_market_snapshot(
        {"2330": {"board": ".TW", "pe": None, "yield": None, "pb": None, "industry": None}},
        "2026-10-17",
    )
    row2 = con.execute(
        "SELECT pe, yield, pb, industry, inst_total, snapshot_date FROM market WHERE code='2330'"
    ).fetchone()
    assert row2[:4] == (None, None, None, None)
    assert row2[4] == 12345
    assert row2[5] == "2026-10-17"
    con.close()


def test_explicit_non_trading_date_is_rejected_before_network(tmp_path):
    syncer = MarketDataSync(db_path=str(tmp_path / "institutional.db"),
                            market_db_path=str(tmp_path / "market_data.db"))
    with pytest.raises(ValueError, match="NOT_A_TRADING_DAY:2026-10-17"):
        syncer.sync_daily_quotes("2026-10-17")


def test_market_snapshot_rejects_non_latest_target_date(tmp_path):
    syncer = MarketDataSync(db_path=str(tmp_path / "institutional.db"),
                            market_db_path=str(tmp_path / "market_data.db"))
    with pytest.raises(ValueError, match="MARKET_SNAPSHOT_ONLY_LATEST"):
        syncer.sync_market_snapshot("2026-10-15")


def test_market_snapshot_industry_source_failure_is_error(tmp_path):
    db = tmp_path / "institutional.db"
    con = _init_inst(db)
    con.commit()
    con.close()
    syncer = _FakeSyncer(db)
    syncer.sync_market_snapshot = lambda target: {
        "twse_count": 10, "tpex_count": 5, "total_updated": 15,
        "snapshot_date": "2026-10-16", "twse_industry": 0, "tpex_industry": 5,
    }
    rep = chain._sync_market_snapshot(syncer, "2026-10-16", "2026-10-16")
    assert rep["status"] == "error"
    assert rep["error"] == "TWSE_INDUSTRY_EMPTY"


def test_market_snapshot_empty_rows_does_not_write(tmp_path):
    db = tmp_path / "market_data.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE market (code TEXT PRIMARY KEY, board TEXT, pe REAL, yield REAL, pb REAL,"
        " industry TEXT, inst_total REAL, fetched_at TEXT, snapshot_date TEXT)"
    )
    con.commit()
    con.close()
    syncer = MarketDataSync(db_path=str(tmp_path / "institutional.db"), market_db_path=str(db))
    assert syncer._write_market_snapshot({}, "2026-10-16") == 0
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM market").fetchone()[0] == 0
    con.close()


def test_taifex_missing_futures_source_writes_nothing(tmp_path, monkeypatch):
    from core import taifex_macro_engine as tx

    monkeypatch.setattr(tx, "fetch_taifex_pc_ratio", lambda *a, **k: {
        "2026-10-16": {"pc_ratio": 67.6, "put_oi": 1, "call_oi": 2}
    })
    monkeypatch.setattr(tx, "fetch_taifex_futures_oi", lambda *a, **k: {})

    db = tmp_path / "institutional.db"
    stats = tx.sync_taifex_macro_report(str(db))
    assert stats["written"] == 0
    assert "FUTURES_OI_EMPTY" in stats["error"]
    assert not db.exists()  # fail closed: no partial PC-only row


def test_taifex_zero_futures_fields_are_rejected(tmp_path, monkeypatch):
    from core import taifex_macro_engine as tx

    monkeypatch.setattr(tx, "fetch_taifex_pc_ratio", lambda *a, **k: {
        "2026-10-16": {"pc_ratio": 67.6, "put_oi": 1, "call_oi": 2}
    })
    monkeypatch.setattr(tx, "fetch_taifex_futures_oi", lambda *a, **k: {
        "2026-10-16": {
            "foreign_tx_net_oi": 0, "foreign_tx_long_oi": 0,
            "foreign_tx_short_oi": 0, "foreign_tx_daily_diff": 0,
            "foreign_mtx_net_oi": 0, "itrust_tx_net_oi": 0, "dealer_tx_net_oi": 0,
        }
    })
    db = tmp_path / "institutional.db"
    stats = tx.sync_taifex_macro_report(str(db))
    assert stats["written"] == 0
    assert stats["error"] == "FUTURES_FIELDS_ZERO"
    assert not db.exists()


def test_taifex_writes_only_dates_with_both_sources(tmp_path, monkeypatch):
    from core import taifex_macro_engine as tx

    monkeypatch.setattr(tx, "fetch_taifex_pc_ratio", lambda *a, **k: {
        "2026-10-16": {"pc_ratio": 67.6, "put_oi": 169, "call_oi": 250},
        "2026-10-17": {"pc_ratio": 70.0, "put_oi": 7, "call_oi": 10},
    })
    monkeypatch.setattr(tx, "fetch_taifex_futures_oi", lambda *a, **k: {
        "2026-10-16": {
            "foreign_tx_net_oi": -100, "foreign_tx_long_oi": 10,
            "foreign_tx_short_oi": 110, "foreign_tx_daily_diff": 5,
            "foreign_mtx_net_oi": 1, "itrust_tx_net_oi": 2, "dealer_tx_net_oi": 3,
        }
    })
    db = tmp_path / "institutional.db"
    stats = tx.sync_taifex_macro_report(str(db))
    assert stats["written"] == 1
    assert stats["error"] is None
    assert stats["skipped_dates"] == []
    con = sqlite3.connect(db)
    assert con.execute("SELECT date, foreign_tx_long_oi, foreign_tx_short_oi FROM taifex_macro_daily").fetchall() == [
        ("2026-10-16", 10, 110)
    ]
    con.close()


def test_taifex_futures_parser_uses_exact_small_contract():
    """小型臺指期貨 必須精確匹配，不能被小型電子/金融覆寫。

    Fixture 取自官方 2026-10-16 futContractsDateDown CSV：
      小型臺指期貨 外資淨 OI = -751
      小型電子期貨 = +15、小型金融期貨 = +37（必須忽略）
    """
    from core import taifex_macro_engine as tx

    fixture = Path(__file__).parent / "fixtures" / "taifex_fut_contracts_2026-10-16.csv"
    row = tx.parse_futures_oi_csv(fixture.read_text(encoding="utf-8"))["2026-10-16"]

    assert tx.MTX_NAME != "小"
    assert row["foreign_mtx_net_oi"] == -751
    assert row["foreign_mtx_net_oi"] not in (15, 37)
    assert (
        row["foreign_tx_net_oi"], row["foreign_tx_long_oi"],
        row["foreign_tx_short_oi"], row["foreign_tx_daily_diff"],
    ) == (-93675, 9812, 103487, 3841)
    assert row["itrust_tx_net_oi"] == 82464
    assert row["dealer_tx_net_oi"] == 3197


def test_taifex_missing_mtx_field_is_not_zero_filled():
    """官方 CSV 沒有小型臺指列時不可用 0 冒充；真實淨持平 (0) 仍有效。"""
    from core import taifex_macro_engine as tx

    pc = {"pc_ratio": 67.6}
    tx_only = {"foreign_tx_long_oi": 9812, "foreign_tx_short_oi": 103487}
    assert tx.taifex_source_valid(pc, tx_only) is False
    assert tx.taifex_source_valid(pc, {**tx_only, "foreign_mtx_net_oi": 0}) is True


def test_taifex_backfill_does_not_write_zero_rows(tmp_path, monkeypatch):
    """回補缺 futures 時必須跳過，不得用 0 補出一列。"""
    import sqlite3 as _sqlite3
    from core import taifex_macro_engine as tx
    from tools import backfill_macro_and_margin as bf

    db = tmp_path / "institutional.db"
    con = _sqlite3.connect(db)
    tx._init_taifex_db(con)
    con.close()

    monkeypatch.setattr(bf, "DB_PATH", str(db))
    monkeypatch.setattr(bf, "fetch_taifex_pc_month", lambda s, e: {
        "2026-10-16": {"pc_ratio": 67.6, "put_oi": 1, "call_oi": 2}
    })
    monkeypatch.setattr(bf, "fetch_taifex_futures_month", lambda s, e: {})

    bf.backfill_taifex_history(2026, 2026)

    con = _sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM taifex_macro_daily").fetchone()[0] == 0
    con.close()


def test_taifex_futures_parser_is_shared_with_backfill():
    """回補與日線同步必須用同一個契約→欄位 parser，不得各寫一份。"""
    from core import taifex_macro_engine as tx
    from tools import backfill_macro_and_margin as bf

    assert bf.parse_futures_oi_csv is tx.parse_futures_oi_csv
    assert bf.compute_macro_bias is tx.compute_macro_bias


def test_taifex_query_window_clamps_to_trading_days(monkeypatch):
    """預設區間兩端必須是交易日，否則官方回 HTML 錯誤頁 → 永遠 0 列。"""
    from datetime import datetime as _dt
    from core import taifex_macro_engine as tx

    monkeypatch.setattr(tx, "market_now", lambda: _dt(2026, 10, 18, 16, 0, 0))
    start_d, end_d = tx._query_window(None)
    assert end_d.strftime("%Y-%m-%d") == "2026-10-16"
    assert start_d.strftime("%Y-%m-%d") == "2026-10-12"


def test_taifex_html_error_page_is_a_source_error(tmp_path, monkeypatch):
    """HTTP 200 + HTML 錯誤頁不是空資料，必須保留來源/請求/回應證據並 fail closed。"""
    from core import taifex_macro_engine as tx

    # Exercise the mocked HTTP response rather than the offline guard.
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)

    class _HtmlResponse:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"<!DOCTYPE HTML PUBLIC \"-//W3C//DTD HTML 4.01//EN\">ERROR"

    monkeypatch.setattr(tx.urllib.request, "urlopen", lambda *a, **k: _HtmlResponse())
    monkeypatch.setattr(tx, "fetch_taifex_pc_ratio", lambda *a, **k: {
        "2026-10-16": {"pc_ratio": 67.6, "put_oi": 1, "call_oi": 2}
    })
    with pytest.raises(tx.TaifexSourceError, match="FUTURES_OI_NOT_CSV"):
        tx.fetch_taifex_futures_oi("2026-10-16")

    db = tmp_path / "institutional.db"
    stats = tx.sync_taifex_macro_report(str(db))
    assert stats["written"] == 0
    assert stats["error"].startswith("FUTURES_OI_SOURCE_ERROR:")
    assert "futContractsDateDown" in stats["error"]
    assert not db.exists()


def test_chain_reports_taifex_source_failure_as_error(tmp_path, monkeypatch):
    from core import taifex_macro_engine as tx

    db = tmp_path / "institutional.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE taifex_macro_daily (date TEXT PRIMARY KEY, foreign_tx_net_oi INTEGER,"
        " foreign_tx_long_oi INTEGER, foreign_tx_short_oi INTEGER, foreign_tx_daily_diff INTEGER,"
        " foreign_mtx_net_oi INTEGER, itrust_tx_net_oi INTEGER, dealer_tx_net_oi INTEGER,"
        " pc_ratio REAL, put_oi INTEGER, call_oi INTEGER, macro_bias TEXT,"
        " macro_risk_multiplier REAL, updated_at TEXT)"
    )
    con.execute("INSERT INTO taifex_macro_daily VALUES ('2026-10-16',0,0,0,0,0,0,0,67.6,1,2,'X',1,'old')")
    con.commit()
    con.close()
    monkeypatch.setattr(tx, "sync_taifex_macro_report", lambda path: {
        "written": 0, "pc_dates": 1, "futures_dates": 0,
        "complete_dates": 0, "skipped_dates": [], "error": "FUTURES_OI_EMPTY",
    })
    rep = chain._sync_taifex(str(db), "2026-10-16")
    assert rep["status"] == "error"
    assert rep["error"] == "FUTURES_OI_EMPTY"
    assert rep["coverage"]["pct"] == 0.0


def test_latest_taifex_macro_rejects_zero_futures_row(tmp_path):
    from core import taifex_macro_engine as tx

    db = tmp_path / "institutional.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE taifex_macro_daily (date TEXT PRIMARY KEY, foreign_tx_net_oi INTEGER,"
        " foreign_tx_long_oi INTEGER, foreign_tx_short_oi INTEGER, foreign_tx_daily_diff INTEGER,"
        " foreign_mtx_net_oi INTEGER, itrust_tx_net_oi INTEGER, dealer_tx_net_oi INTEGER,"
        " pc_ratio REAL, put_oi INTEGER, call_oi INTEGER, macro_bias TEXT,"
        " macro_risk_multiplier REAL, updated_at TEXT)"
    )
    con.execute("INSERT INTO taifex_macro_daily VALUES ('2026-10-16',0,0,0,0,0,0,0,67.6,1,2,'X',1,'old')")
    con.commit()
    con.close()
    assert tx.get_latest_taifex_macro(str(db)) is None


def test_chain_runs_in_required_order(tmp_path, monkeypatch):
    calls = []

    class OrderSyncer(_FakeSyncer):
        def sync_daily_quotes(self, target):
            calls.append("daily_quotes")
            return {"twse_count": 0, "tpex_count": 0, "total_updated": 0, "trade_date": target}

        def sync_institutional_chips(self, target):
            calls.append("institutional_daily")
            return {"twse_count": 0, "tpex_count": 0, "total_updated": 0, "trade_date": target}

        def sync_market_snapshot(self, target):
            calls.append("market_snapshot")
            return {"twse_count": 0, "tpex_count": 0, "total_updated": 0, "snapshot_date": target}

        def sync_monthly_revenue(self):
            calls.append("monthly_revenue")
            return {"twse_count": 0, "tpex_count": 0, "total_updated": 0, "latest_ym": ""}

        def sync_official_eps(self):
            calls.append("eps")
            return {"twse_count": 0, "tpex_count": 0, "total_updated": 0, "latest_period": ""}

    monkeypatch.setattr(chain, "_sync_calendar", lambda log_fn=None: (
        calls.append("calendar") or chain._report(
            "calendar", "fake", "2026-10-16", "2026-10-16", chain._coverage(None, None),
            "now", min_coverage_pct=None)))
    monkeypatch.setattr(chain, "_sync_breadth", lambda db_path, expected: (
        calls.append("market_breadth") or chain._report(
            "market_breadth", "fake", "2026-10-16", "2026-10-16", chain._coverage(1, 1), "now")))
    monkeypatch.setattr(chain, "_sync_taifex", lambda db_path, expected: (
        calls.append("taifex") or chain._report(
            "taifex", "fake", "2026-10-16", "2026-10-16", chain._coverage(1, 1), "now")))

    syncer = OrderSyncer(tmp_path / "institutional.db", tmp_path / "market_data.db")
    report = chain.run_daily_chain(
        "2026-10-16", db_path=syncer.db_path, market_db_path=syncer.market_db_path,
        report_path=str(tmp_path / "report.json"), syncer=syncer,
    )
    assert calls == ["calendar", "daily_quotes", "market_breadth", "institutional_daily",
                     "market_snapshot", "monthly_revenue", "eps", "taifex"]
    assert report["overall_status"] == "error"
    assert set(report["summary"]["hard_error_domains"]) >= {
        "daily_quotes", "institutional_daily", "market_snapshot", "monthly_revenue", "eps"
    }
    assert (tmp_path / "report.json").exists()
