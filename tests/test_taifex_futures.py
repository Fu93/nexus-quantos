"""Same-session TX contracts, independently sourced TAIEX close and local-only storage."""
from datetime import datetime
import json
import sqlite3

import pytest

from core import paths, taifex_futures as tx
from core.db_helper import db_session
from core.data_provider import DataProvider
from core.macro_arbitrage import MacroArbitrageEngine

DAY = "2026-12-24"


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "FROZEN_DEMO", False)

    def now():
        return datetime(2026, 12, 27, 12)

    monkeypatch.setattr(tx, "market_now", now)
    monkeypatch.setattr(tx.public, "market_now", now)
    _, rows, _ = tx._example()
    rows += [{"Contract": "MTX"}, {"Contract": "TX", "ContractMonth(Week)": "202701/202702"}]
    monkeypatch.setattr(tx.public, "read_report", lambda kind: rows if kind == "futures" else pytest.fail(kind))
    monkeypatch.setattr(DataProvider, "get_cached_close_series",
                        lambda code, **kwargs: ([DAY, "2026-12-28"], [38040.02, 41000.]) if code == "TWII" else None)
    return tmp_path / "data" / "institutional.db", rows


def test_agrees_with_a_single_frozen_exchange_session_without_borrowing_later_prices(source, monkeypatch):
    db, rows = source
    assert tx.curve(db)["reason"] == "TX_REPORT_MISSING"
    rows.reverse()
    tx.sync(db_path=db)
    tx.sync(DAY, db_path=db)
    with db_session(str(db), readonly=True) as conn:
        assert conn.execute("SELECT COUNT(*) FROM taifex_tx_reports").fetchone() == (1,)
    report = tx.curve(db)
    assert report["trade_date"] == DAY and report["spot"] == 38040.02
    assert report["source"] == "TAIFEX_OPENAPI"
    assert [q["month"] for q in report["contracts"]] == ["202701","202702","202703","202706","202709","202712"]
    near, far = report["contracts"][0], report["contracts"][-1]
    assert near["last"] == 38306 and near["settlement"] == 38287 and near["basis"] == 246.98
    assert near["night_last"] == 38162 and near["night_volume"] == 36025
    assert near["volume"] == 46609 and near["open_interest"] == 119912
    assert far["last"] is None and far["settlement"] == 39206 and far["basis"] == 1165.98
    assert far["night_last"] is None and far["night_volume"] == 0
    engine = MacroArbitrageEngine(db)
    profile = engine.get_full_macro_profile(spot_price=20000, futures_price=20010)
    assert profile["txf_basis"]["raw_basis"] == 10 and profile["tx_curve"] == report
    monkeypatch.setattr(paths, "FROZEN_DEMO", True)
    monkeypatch.setattr(DataProvider, "get_cached_close_series", lambda *a, **k: pytest.fail("portfolio price"))
    assert tx.curve(db) == {**report, "source": "TAIFEX_SNAPSHOT"}


def test_missing_spot_or_night_does_not_hide_dated_regular_quotes(source, monkeypatch):
    db, rows = source
    rows.pop(1)
    monkeypatch.setattr(DataProvider, "get_cached_close_series", lambda *a, **k: (["2026-12-23"], [38040.02]))
    tx.sync(db_path=db)
    report = tx.curve(db)
    assert report["spot"] is None
    assert all(q["basis"] is None for q in report["contracts"])
    near = report["contracts"][0]
    assert near["settlement"] == 38287 and near["night_volume"] is None


@pytest.mark.parametrize("idx,field,value", [
    (0, "Contract", "TXO"), (0, "ContractMonth(Week)", "202712"), (0, "ContractMonth(Week)", "202701W1"),
    (0, "ContractMonth(Week)", "202612"), (1, "TradingSession", "一般"), (0, "Date", "20261223"),
    (1, "Date", "20261225"), (0, "SettlementPrice", "-"), (1, "SettlementPrice", "38000"),
    (1, "OpenInterest", "0"), (0, "OpenInterest", "1.7"), (0, "Volume", "-1"), (0, "Volume", "0"),
    (0, "TradingHalt", "1"), (0, "High", "1"), (0, "Low", "nan"), (1, "Last", "0"),
    (0, "Open", "-"), (1, "TradingSession", "其他"), (11, "Last", "38500"),
])
def test_unverifiable_contract_or_session_preserves_the_prior_report(source, idx, field, value):
    db, rows = source
    tx.sync(db_path=db)
    before = tx.curve(db)
    rows[idx][field] = value
    with pytest.raises(tx.TaifexSourceError):
        tx.sync(db_path=db)
    assert tx.curve(db) == before


def test_delivery_month_rolls_only_after_expiration_including_a_holiday():
    assert next(iter(tx._months("2026-12-16"))) == "202612"
    assert next(iter(tx._months("2026-12-17"))) == "202701"
    assert tx.public.contract_expiry("202709").isoformat() == "2027-09-16"


@pytest.mark.parametrize("day", ["2026-12-23", "2026-12-25", "2026-12-28", "bad"])
def test_unavailable_targets_do_not_fetch_or_create_a_ledger(source, monkeypatch, day):
    db, _ = source
    monkeypatch.setattr(tx.public, "read_report", lambda _: pytest.fail("unexpected request"))
    with pytest.raises(tx.TaifexSourceError):
        tx.sync(day, db_path=db)
    assert not db.exists()


def test_snapshot_and_import_damage_never_seed_prices(source, monkeypatch, tmp_path):
    db, _ = source
    tx.sync(db_path=db)
    with db_session(str(db)) as con:
        con.execute("UPDATE taifex_tx_reports SET observations=replace(observations,'38287','38001')")
    assert tx.curve(db)["reason"] == "TX_INVALID_REPORT"
    monkeypatch.setattr(paths, "FROZEN_DEMO", True)
    data = json.loads(tx.REFERENCE.read_text())
    data["activity"]["row"][4] = "12345"
    file = tmp_path / "mismatch.json"
    file.write_text(json.dumps(data))
    monkeypatch.setattr(tx, "REFERENCE", file)
    assert tx.curve()["reason"] == "TX_INVALID_REPORT"
    monkeypatch.setattr(tx, "REFERENCE_DIGEST", tx._digest(data))
    assert tx.curve()["reason"] == "TX_INVALID_REPORT"


def test_write_failure_cannot_remove_the_previous_session(source):
    db, rows = source
    tx.sync(db_path=db)
    with db_session(str(db)) as con:
        con.execute("""CREATE TRIGGER fail BEFORE INSERT ON taifex_tx_reports
                     BEGIN SELECT RAISE(ABORT, 'blocked'); END""")
    rows[0]["SettlementPrice"] = "38001"
    with pytest.raises(sqlite3.IntegrityError, match="blocked"):
        tx.sync(db_path=db)
    assert tx.curve(db)["contracts"][0]["settlement"] == 38287
