"""Terminal and chart lookups must release handles even for partial snapshots."""
import io
import sqlite3
from pathlib import Path

import pytest

from core import analyst_consensus_engine as consensus
from core import data_provider, db_helper
from core.disposal_stock_engine import DisposalStockEngine
from core.funnel_screener import InstitutionalFunnelScreener
from core.lakehouse_manager import LakehouseManager
from core.regulatory_guardrail import check_regulatory_risk
from core.taifex_macro_engine import get_latest_taifex_macro


@pytest.fixture
def observed_market(tmp_path, monkeypatch):
    path = str(tmp_path / "market_data.db")
    with db_helper.db_session(path, wal_mode=False) as db:
        db.execute("CREATE TABLE unrelated (id INTEGER)")
    monkeypatch.setattr(consensus, "MARKET_DB_FILE", path)
    monkeypatch.setattr(consensus, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(consensus, "REVENUE_FILE", str(tmp_path / "revenue.json"))
    monkeypatch.setattr(data_provider, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(data_provider.UnifiedDataProvider, "_memory_cache", {})
    opened = []
    connect = db_helper.get_db_connection

    def record(filename, *args, **kwargs):
        connection = connect(filename, *args, **kwargs)
        if Path(filename).parent == tmp_path:
            opened.append((connection, kwargs.get("readonly")))
        return connection

    monkeypatch.setattr(db_helper, "get_db_connection", record)
    return path, opened


def assert_released(opened):
    assert len(opened) == 1
    connection, readonly = opened[0]
    assert readonly
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")


def test_screener_reads_only_selected_directory_and_traded_closes(observed_market, tmp_path, monkeypatch):
    _, opened = observed_market
    other = tmp_path / "empty"
    other.mkdir()

    def unavailable(*args, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr("urllib.request.urlopen", unavailable)
    with db_helper.db_session(str(tmp_path / "institutional.db")) as db:
        db.execute("CREATE TABLE daily_quotes(date TEXT, code TEXT, close REAL, volume INTEGER)")
        db.executemany("INSERT INTO daily_quotes VALUES ('2026-12-21', ?, ?, ?)", [
            ("2330", 2195, 17854161), ("2454", None, 10), ("2317", 0, 10),
            ("2603", 262, 0), ("2382", "bad", 1), ("0050", 100, 2),
        ])
    opened.clear()
    assert InstitutionalFunnelScreener(str(other)).tier1_full_market_universe() == {}
    assert not opened
    selected = InstitutionalFunnelScreener(str(tmp_path)).tier1_full_market_universe()
    assert list(selected) == ["2330"]
    assert selected["2330"].trade_value == 2195 * 17854161
    assert_released(opened)


def test_screener_missing_institutional_table_releases_handle(observed_market, tmp_path):
    _, opened = observed_market
    assert InstitutionalFunnelScreener(str(tmp_path)).tier3_alpha_momentum_trigger([]) == []
    assert_released(opened)


def test_selected_cache_cannot_replace_an_observed_traded_close(observed_market, tmp_path, monkeypatch):
    _, opened = observed_market
    with db_helper.db_session(str(tmp_path / "institutional.db")) as db:
        db.execute("CREATE TABLE daily_quotes(date TEXT, code TEXT, close REAL, volume INTEGER)")
        db.execute("INSERT INTO daily_quotes VALUES ('2026-12-18', '2330', 2125, 48984013)")
    opened.clear()

    def quote_response(req, **kwargs):
        if "tpex.org.tw" in req.full_url:
            return io.BytesIO(b'[{"SecuritiesCompanyCode":"6789","TradingShares":"1","Close":"NaN"}]')
        return io.BytesIO(b"header\n1,2330,TSMC,17854161,1,,,,2195,70\n2,2382,NA,0,0,,,,100,0\n")

    # The test exercises online precedence with mocked HTTP only.
    monkeypatch.setenv("QUANTOS_OFFLINE", "0")
    monkeypatch.setattr("urllib.request.urlopen", quote_response)
    selected = InstitutionalFunnelScreener(str(tmp_path)).tier1_full_market_universe()
    assert list(selected) == ["2330"]
    assert selected["2330"].close == 2195
    assert selected["2330"].tier_tag == "T1"
    assert selected["2330"].change_pct == 3.29
    assert selected["2330"].data_date == ""
    assert_released(opened)


@pytest.mark.parametrize("day", [None, "2026-12-18"])
@pytest.mark.parametrize("lookup", ["regulatory", "macro"])
def test_missing_market_table_raises_and_releases(observed_market, lookup, day):
    path, opened = observed_market
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        if lookup == "regulatory":
            check_regulatory_risk("2330", db_path=path, as_of_date=day)
        else:
            get_latest_taifex_macro(db_path=path, target_date=day)
    assert_released(opened)


def test_disposal_sqlite_fallback_closes_partial_snapshots(observed_market, monkeypatch):
    path, opened = observed_market
    monkeypatch.setattr(LakehouseManager, "is_regulatory_ready", lambda self: False)
    engine = DisposalStockEngine(path)
    assert engine._get_db_disposal("2330", as_of_date="2026-12-18") is None
    assert_released(opened)
    opened.clear()
    assert engine.get_all_active_disposals() == []
    assert_released(opened)


@pytest.mark.parametrize("reader", ["consensus", "financials"])
@pytest.mark.parametrize("available", [False, True])
def test_optional_valuation_releases_on_success_or_missing_table(observed_market, reader, available):
    path, opened = observed_market
    if available:
        with db_helper.db_session(path) as db:
            db.execute("CREATE TABLE market(code TEXT, pe REAL, pb REAL, yield REAL, inst_total REAL, snapshot_date TEXT)")
            db.execute("INSERT INTO market VALUES ('2330', 11, 2, 3, 7, '2026-02-02')")
        opened.clear()
    if reader == "consensus":
        metrics = consensus.AnalystConsensusEngine()._fetch_market_metrics("2330")
        assert metrics["pe"] == (11 if available else None)
    else:
        report = data_provider.UnifiedDataProvider.get_financials("2330")
        assert report.pe_ratio == (11 if available else None)
    assert_released(opened)
