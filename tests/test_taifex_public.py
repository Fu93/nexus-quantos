"""Only publish dated TAIFEX reports that reconcile across totals and sides."""
from datetime import datetime
import sqlite3

import pytest

from core import taifex_public as api, taifex_macro_engine as tx
from core.db_helper import db_session
from core.macro_arbitrage import MacroArbitrageEngine
from core.derivatives_engine import DerivativesEngine

DAY = "2026-12-24"


def pc():
    return {"Date": "20261224", "PutVolume": "133483", "CallVolume": "106583",
            "PutCallVolumeRatio%": "125.24", "PutOI": "57700", "CallOI": "96253", "PutCallOIRatio%": "59.95"}


def party(name, long, short, bought=0, sold=0, code="臺股期貨"):
    return {"Date": "20261224", "ContractCode": code, "Item": name, "TradingVolume(Long)": str(bought),
            "TradingVolume(Short)": str(sold), "TradingVolume(Net)": str(bought - sold),
            "OpenInterest(Long)": str(long), "OpenInterest(Short)": str(short), "OpenInterest(Net)": str(long - short)}


def positions():
    return [party("外資及陸資", 6071, 105555, 0, 1467), party("自營商", 1749, 4420),
            party("投信", 102353, 3736), party("外資及陸資", 1387, 0, code="小型臺指期貨")]


@pytest.fixture
def daily(tmp_path, monkeypatch):
    monkeypatch.setattr(tx, "market_now", lambda: datetime(2026, 12, 27, 12))
    data = {"ratio": [pc()], "positions": positions()}
    monkeypatch.setattr(api, "read_report", data.__getitem__)
    monkeypatch.setattr(tx, "_fetch_taifex_csv", lambda *args: pytest.fail("unexpected CSV fallback"))
    return tmp_path / "test" / "institutional.db", data


def test_contract_flows_and_open_interest_have_independent_denominators(daily):
    db, _ = daily
    for _ in range(2):
        stats = tx.sync_taifex_macro_report(db, DAY)
        assert stats["error"] is None and stats["written"] == 1 and stats["dates"] == [DAY]
    assert tx.get_latest_taifex_macro(db, "2026-12-23") is None
    latest = tx.get_latest_taifex_macro(db, DAY)
    assert latest["pc_ratio"] == 59.95 and latest["volume_ratio"] == 125.24
    assert latest["foreign_tx_net_volume"] == -1467 and latest["foreign_tx_net_oi"] == -99484
    assert latest["foreign_mtx_net_oi"] == 1387
    assert latest["itrust_tx_net_oi"] == 98617 and latest["dealer_tx_net_oi"] == -2671
    assert latest["macro_risk_multiplier"] == 0.75
    with db_session(db) as conn:
        conn.execute("UPDATE taifex_macro_daily SET macro_risk_multiplier=9")
        assert conn.execute("SELECT count(*) FROM taifex_macro_daily").fetchone() == (1,)
    assert tx.get_latest_taifex_macro(db, DAY)["macro_risk_multiplier"] == 0.75
    with db_session(db) as conn:
        conn.execute("UPDATE taifex_macro_daily SET foreign_tx_net_oi=0")
    assert tx.get_latest_taifex_macro(db, DAY) is None


@pytest.mark.parametrize("bad", [None, "N/A", "", "-1", "-", True, "NaN", "inf", "3,9", "4.5", 10**18])
def test_bad_counts_never_turn_into_holdings_or_an_empty_trade(bad):
    with pytest.raises(api.TaifexSourceError):
        api.count(bad)
    assert api.count("0") == 0 and api.count("-99,484", signed=True) == -99484


@pytest.mark.parametrize("field,bad", [
    ("CallOI", "0"), ("CallVolume", "1"), ("PutCallOIRatio%", "125.24"), ("PutCallVolumeRatio%", "59.95"),
    ("Date", "20261225"), ("Date", "20260230"), ("PutVolume", "200.2"), ("PutOI", None),
])
def test_volume_is_not_open_interest(field, bad):
    with pytest.raises(api.TaifexSourceError):
        api.put_call([{**pc(), field: bad}])


@pytest.mark.parametrize("field,bad", [
    ("TradingVolume(Net)", "-99484"), ("OpenInterest(Net)", "-1467"), ("OpenInterest(Short)", "10555"),
    ("OpenInterest(Long)", ""), ("Date", "not-a-day"),
])
def test_unequal_or_missing_futures_sides_abort_the_report(field, bad):
    rows = positions()
    rows[0][field] = bad
    with pytest.raises(api.TaifexSourceError):
        api.positions(rows)


def test_paired_report_requires_all_institutional_rows_and_one_session(daily):
    path, data = daily
    data["positions"][-1]["Date"] = "20261223"
    result = tx.sync_taifex_macro_report(path)
    assert result["written"] == 0 and result["error"] and not path.exists()
    data["positions"] = positions()
    data["positions"][2]["Item"] = "非投信"
    assert tx.sync_taifex_macro_report(path)["written"] == 0
    assert not path.exists()


def test_ambiguous_report_or_header_is_rejected():
    with pytest.raises(api.TaifexSourceError, match="DUPLICATE"):
        api.positions(positions() + positions()[:1])
    with pytest.raises(api.TaifexSourceError, match="DUPLICATE"):
        api.put_call([pc(), pc()])
    with pytest.raises(api.TaifexSourceError, match="HEADER"):
        tx.parse_futures_oi_csv("date,invalid")
    with pytest.raises(api.TaifexSourceError, match="HEADER"):
        tx.parse_pc_ratio_csv("date,volume,oi")
    body = "日期,賣權成交量,買權成交量,買賣權成交量比率%,賣權未平倉量,買權未平倉量,買賣權未平倉量比率%\n"
    assert tx.parse_pc_ratio_csv(body + "2026/12/24,133483,106583,125.24,57700,96253,59.95") == api.put_call([pc()])


def test_rollback_across_position_and_ratio_tables(daily):
    db, data = daily
    tx.sync_taifex_macro_report(db)
    before = tx.get_latest_taifex_macro(db, DAY)
    with db_session(db) as conn:
        conn.execute("""CREATE TRIGGER fail BEFORE INSERT ON taifex_put_call_volume
                        BEGIN SELECT RAISE(ABORT,'volume insert blocked'); END;""")
    data["positions"][0] = party("外資", 1100, 1200)
    with pytest.raises(sqlite3.IntegrityError, match="volume insert blocked"):
        tx.sync_taifex_macro_report(db)
    assert tx.get_latest_taifex_macro(db, DAY) == before


def test_missing_db_or_unsettled_report_cannot_be_called_neutral(daily):
    path, _ = daily
    with pytest.raises(api.TaifexSourceError):
        tx.sync_taifex_macro_report(path, "2026-12-28")
    with pytest.raises(api.TaifexSourceError):
        api.settled_date(DAY, now=datetime(2026, 12, 24, 14, 59))
    for report in (DerivativesEngine(str(path)).get_latest_taifex_macro(),
                   MacroArbitrageEngine(str(path)).get_institutional_futures_flow()):
        assert report["foreign_tx_net_oi"] is report["pc_ratio"] is None
    assert not path.exists()


def test_offline_stops_before_http_and_zero_publications_exit_nonzero(tmp_path, monkeypatch, capsys):
    import main
    from types import SimpleNamespace
    from core import market_data_sync

    monkeypatch.setattr(market_data_sync, "MarketDataSync", lambda: None)
    monkeypatch.setattr(tx.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("offline HTTP"))
    result = tx.sync_taifex_macro_report(tmp_path / "missing.db")
    assert "OFFLINE" in result["error"]
    with pytest.raises(SystemExit) as exc:
        main.cmd_sync(SimpleNamespace(type="macro", date=None))
    assert exc.value.code == 1 and "[OK]" not in capsys.readouterr().out
