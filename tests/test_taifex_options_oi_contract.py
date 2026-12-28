# -*- coding: utf-8 -*-
"""TAIFEX TXO options sync must store real OI, never zero-filled pages."""
from datetime import date, datetime
import sqlite3

import pytest

from core import taifex_options_sync as sync, option_chain
from core.taifex_public import TaifexSourceError
from core.db_helper import db_session


@pytest.fixture(autouse=True)
def fixed_day(monkeypatch):
    monkeypatch.setattr(sync, "market_now", lambda: datetime(2026, 12, 27, 12))
    monkeypatch.setattr(option_chain, "settled_session", lambda: date(2026, 12, 24))


_HEADERS = (
    "契約", "到期月份(週別)", "契約到期日", "履約價", "買賣權",
    "開盤價", "最高價", "最低價", "最後成交價", "結算價",
    "漲跌價", "漲跌%", "*盤後交易時段成交量", "*一般交易時段成交量",
    "*合計成交量", "*未沖銷契約量", "最後最佳買價", "最後最佳賣價",
    "歷史最高價", "歷史最低價",
)


def _row(option_type="Call", strike="45000", volume="13", oi="801"):
    cells = [
        "TXO", "202610F3", "20261016", strike, option_type,
        "2300", "2300", "2300", "2300", "-", "+490", "+27.07%",
        "0", volume, volume, oi, "21", "-", "2300", "1370",
    ]
    assert len(cells) == 20
    return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"


def _html(rows, date="2026/10/16"):
    header = "<tr>" + "".join(f"<th>{c}</th>" for c in _HEADERS) + "</tr>"
    return f"<html><body>日期：{date}<table>{header}{''.join(rows)}</table></body></html>"


def test_regular_session_extracts_oi_not_best_bid():
    trade_date, records = sync.parse_txa_html(_html([_row()]), "test")
    assert trade_date == "2026-10-16"
    assert records[0][7] == 13          # volume, not best bid 21
    assert records[0][8] == 801         # open interest, not best ask


def test_missing_oi_is_none_and_never_treated_as_zero():
    _, records = sync.parse_txa_html(_html([_row(oi="-")]), "test")
    assert records[0][8] is None
    ok, reason = sync.taifex_options_source_valid(records, "2026-10-16")
    assert not ok
    assert reason.startswith("OI_MISSING")


def test_all_zero_oi_is_not_valid():
    records = [
        ("2026-10-16", "202610F3", "20261016", 45000.0, "Call", 1.0, 0.0, 0, 0, "t"),
        ("2026-10-16", "202610F3", "20261016", 45000.0, "Put", 1.0, 0.0, 0, 0, "t"),
    ]
    ok, reason = sync.taifex_options_source_valid(records, "2026-10-16")
    assert not ok
    assert reason.startswith("OI_NOT_POSITIVE")


def test_valid_requires_positive_call_and_put_totals():
    records = [
        ("2026-10-16", "202610F3", "20261016", 45000.0, "Call", 1.0, 0.0, 0, 801, "t"),
        ("2026-10-16", "202610F3", "20261016", 45000.0, "Put", 1.0, 0.0, 0, 500, "t"),
    ]
    assert sync.taifex_options_source_valid(records, "2026-10-16") == (True, "OK")
    assert not sync.taifex_options_source_valid(records[:1], "2026-10-16")[0]


def test_missing_page_date_raises_instead_of_using_machine_today():
    html = _html([_row()]).replace("日期：2026/10/16", "")
    with pytest.raises(RuntimeError, match="TAIFEX_OPTIONS_DATE_MISSING"):
        sync.parse_txa_html(html, "test")


def test_sync_fails_closed_without_writing_zero_oi(monkeypatch, tmp_path):
    db_path = tmp_path / "institutional.db"
    monkeypatch.setattr(sync, "_fetch_options_html", lambda _q: _html([_row(oi="0")]))
    with pytest.raises(sync.TaifexOptionsSourceError, match="OI_NOT_POSITIVE"):
        sync.fetch_and_store_taifex_options(db_path=db_path, query_date="2026-10-16")

    with db_session(str(db_path), readonly=True) as conn:
        count = conn.execute("SELECT COUNT(*) FROM taifex_options_daily").fetchone()[0]
    assert count == 0


def test_sync_replaces_old_rows_for_date_instead_of_carrying_strikes(monkeypatch, tmp_path):
    db_path = tmp_path / "institutional.db"
    sync.init_options_table(db_path)
    with db_session(str(db_path)) as conn:
        conn.execute(
            "INSERT INTO taifex_options_daily VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("2026-10-16", "202610F3", "20261016", 99999.0, "Call",
             0.0, 0.0, 0, 0, "old"),
        )
    monkeypatch.setattr(
        sync, "_fetch_options_html",
        lambda _q: _html([_row("Call", oi="801"), _row("Put", oi="500")]),
    )

    written = sync.fetch_and_store_taifex_options(
        db_path=db_path, query_date="2026-10-16"
    )
    assert written == 2
    with db_session(str(db_path), readonly=True) as conn:
        rows = conn.execute(
            "SELECT strike, option_type, open_interest FROM taifex_options_daily "
            "WHERE trade_date='2026-10-16' ORDER BY option_type"
        ).fetchall()
    assert rows == [(45000.0, "Call", 801), (45000.0, "Put", 500)]


DAY = "2026-12-24"


@pytest.fixture
def source(tmp_path, monkeypatch):
    def row(side, volume, oi, strike="38000"):
        return {
            "Date": "20261224", "Contract": "TXO", "ContractMonth(Week)": "202612F4",
            "StrikePrice": strike, "CallPut": side, "Close": "325" if volume else "-",
            "Volume": str(volume), "TradingHalt": "", "OpenInterest": str(oi),
            "SettlementPrice": "330" if oi != "-" else "-",
            "TradingSession": "一般" if oi != "-" else "盤後",
        }

    feed = {
        "options": [row("買權", 5, 15), row("賣權", 0, 10),
                    row("賣權", 0, 0, "38100"), row("買權", 0, 0, "38100"),
                    row("賣權", 8, "-"), row("買權", 5, "-"), {"Contract": "TEO"}],
        "ratio": [{"Date": "20261224", "PutOI": "10", "CallOI": "15", "PutCallOIRatio%": "66.67",
                   "PutVolume": "8", "CallVolume": "10", "PutCallVolumeRatio%": "80.00"}],
    }
    monkeypatch.setattr(sync.public, "read_report", feed.__getitem__)
    monkeypatch.setattr(sync, "_fetch_options_html", lambda _: pytest.fail("unexpected date fallback"))
    return tmp_path / "new" / "institutional.db", feed


def test_openapi_reconciles_two_sessions_preserving_untraded_prices(source):
    db, data = source
    for day in (DAY, None):
        data["options"].reverse()
        assert sync.fetch_and_store_taifex_options(db, day) == 4
    with db_session(str(db), readonly=True) as con:
        assert con.execute("""SELECT strike,option_type,close_price,settlement_price,volume,open_interest
            FROM taifex_options_daily ORDER BY strike,option_type""").fetchall() == [
            (38000, "Call", 325, 330, 10, 15), (38000, "Put", None, 330, 8, 10),
            (38100, "Call", None, 330, 0, 0), (38100, "Put", None, 330, 0, 0)]
    chain = option_chain.load_chain(db, spot=38000)
    assert chain.days == 4 and chain.expiry == "2026-12-28"
    assert chain.report["source"] == "TAIFEX_OPENAPI"
    assert (chain.report["rows"], chain.report["call_volume"], chain.report["put_oi"]) == (4, 10, 10)


@pytest.mark.parametrize("code,expected", [
    ("202612F4", "2026-12-28"), ("202612W5", "2026-12-30"), ("202701F1", "2027-01-04"),
    ("202701W1", "2027-01-06"), ("202701", "2027-01-20"), ("202709", "2027-09-16"),
])
def test_expiries_follow_exchange_rules_and_verified_closures(code, expected):
    assert sync.contract_expiry(code).isoformat() == expected


@pytest.mark.parametrize("code", ["202613", "202612W3", "202612F5", "202612W6", "209911", "", None])
def test_invalid_or_uncovered_expiries_are_rejected(code):
    with pytest.raises(sync.TaifexOptionsSourceError):
        sync.contract_expiry(code)


@pytest.mark.parametrize("idx,name,value", [
    (0, "Date", "20261223"), (1, "ContractMonth(Week)", "202612W4"), (1, "CallPut", "買權"),
    (0, "StrikePrice", "0"), (0, "StrikePrice", "-38000"), (0, "TradingSession", ""),
    (0, "Volume", "5.1"), (0, "Volume", "4"), (0, "OpenInterest", "-"),
    (0, "OpenInterest", "-15"), (0, "OpenInterest", "16"), (0, "Close", "-"),
    (1, "Close", "3"), (1, "SettlementPrice", "-"), (0, "SettlementPrice", "NaN"),
    (2, "SettlementPrice", "-50"), (3, "Contract", "OTHER"), (3, "TradingHalt", "Y"),
    (4, "OpenInterest", "0"), (4, "Volume", "9"), (4, "SettlementPrice", "NaN"),
    (4, "StrikePrice", "38100"),
])
def test_invalid_rows_cannot_replace_an_existing_session(source, idx, name, value):
    db, data = source
    sync.fetch_and_store_taifex_options(db)
    before = option_chain.load_chain(db, spot=38000)
    data["options"][idx][name] = value
    with pytest.raises(sync.TaifexOptionsSourceError):
        sync.fetch_and_store_taifex_options(db)
    assert option_chain.load_chain(db, spot=38000) == before


@pytest.mark.parametrize("idx", [0, 4])
def test_duplicate_contract_even_at_zero_volume_is_an_error(source, idx):
    db, data = source
    data["options"].append(dict(data["options"][idx], Volume="0", Close="-"))
    with pytest.raises(sync.TaifexOptionsSourceError):
        sync.fetch_and_store_taifex_options(db)


def test_missing_source_day_and_after_hours_pairs(source):
    db, data = source
    data["ratio"][0]["Date"] = "20261223"
    with pytest.raises(sync.TaifexOptionsSourceError, match="RATIO_DATE"):
        sync.fetch_and_store_taifex_options(db)
    data["ratio"][0]["Date"] = "20261224"
    for row in data["options"][4:6]:
        row["StrikePrice"] = "39000"
    with pytest.raises(sync.TaifexOptionsSourceError, match="UNMATCHED_NIGHT"):
        sync.fetch_and_store_taifex_options(db)


@pytest.mark.parametrize("change", [
    "UPDATE taifex_options_daily SET settlement_price=331 WHERE strike=38000",
    "UPDATE taifex_options_daily SET volume=2 WHERE strike=38100",
    "DELETE FROM taifex_options_daily WHERE strike=38100",
    "UPDATE taifex_options_reports SET call_oi=10",
])
def test_data_drift_even_with_matching_totals_blocks_models_and_exports(source, change):
    db, _ = source
    sync.fetch_and_store_taifex_options(db)
    with db_session(str(db)) as con:
        con.execute(change)
    with pytest.raises(option_chain.OptionDataError, match="OPTION_REPORT_MISMATCH"):
        option_chain.load_chain(db, spot=38000)


def test_failed_report_replacement_rolls_back_every_strike(source):
    db, data = source
    sync.fetch_and_store_taifex_options(db)
    before = option_chain.load_chain(db, spot=38000)
    with db_session(str(db)) as con:
        con.execute("""CREATE TRIGGER fail BEFORE INSERT ON taifex_options_reports
                     BEGIN SELECT RAISE(ABORT, 'blocked'); END""")
    data["options"][1]["SettlementPrice"] = "305"
    with pytest.raises(sqlite3.IntegrityError, match="blocked"):
        sync.fetch_and_store_taifex_options(db, DAY)
    assert option_chain.load_chain(db, spot=38000) == before


@pytest.mark.parametrize("day", ["2026-12-25", "2026-12-28", DAY, "2026-10-16"])
def test_closed_future_and_offline_requests_cannot_replace_sessions(monkeypatch, tmp_path, day):
    db = tmp_path / "db.sqlite"
    monkeypatch.setattr(sync.urllib.request, "urlopen", lambda *a, **k: pytest.fail("offline network"))
    with pytest.raises(sync.TaifexOptionsSourceError, match="OFFLINE_MARKET_DATA|NOT_SETTLED|NOT_VERIFIED"):
        sync.fetch_and_store_taifex_options(db, day)
    assert not db.exists()


@pytest.mark.parametrize("bad", [
    _row(strike="-45000"), _row(volume="-1"), _row(oi="1.1"), _row().replace("<td>13</td>", ""),
    _row(option_type="sell"), _row().replace("<td>13</td>", "<td>14</td>", 1),
])
def test_bad_html_rows_must_not_be_silently_skipped(bad):
    with pytest.raises((sync.TaifexOptionsSourceError, TaifexSourceError)):
        sync.parse_txa_html(_html([_row(), bad]), "test")
