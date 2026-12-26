"""Terminal and chart lookups must release handles even for partial snapshots."""
import sqlite3

import pytest

from core import analyst_consensus_engine as consensus
from core import data_provider, db_helper
from core.disposal_stock_engine import DisposalStockEngine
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
        if str(filename) == path:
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
            db.execute("CREATE TABLE market(code TEXT, pe REAL, pb REAL, yield REAL, inst_total REAL)")
            db.execute("INSERT INTO market VALUES ('TEST', 11, 2, 3, 7)")
        opened.clear()
    if reader == "consensus":
        metrics = consensus.AnalystConsensusEngine()._fetch_market_metrics("TEST")
        assert metrics["pe"] == (11 if available else None)
    else:
        report = data_provider.UnifiedDataProvider.get_financials("TEST")
        assert report.pe_ratio == (11 if available else 0)
    assert_released(opened)
