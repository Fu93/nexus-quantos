"""Regression tests for TPEx outright transactions and convertible terms."""
import csv
from datetime import date
from decimal import Decimal
import io
import json

import pytest

from core import convertible_quotes as feed
from core import convertible_bond_engine as engine
from core.db_helper import db_session

DAY = "2026-12-24"
TICKER = "1101"
BASE = ["11011", "台泥一永", "2025/03/11", "2029/12/10", "34.0000", "2026/07/07",
        "", "", "0.0000", "", "", "0.0000", "", "8,000,000,000", "8,000,000,000",
        "103.95", "24.25", "", "", "0.00000"]
SALE = ["11011", "台泥一永", "等價", "103.95", "+0.95", "103.95", "103.95", "103.95",
        "1", "1", "103,950", "103.95", "103.95", "114.30", "93.60"]
ISSUE = {
    "Date": "20261227", "IssuerCode": "1101", "ShortName": "台泥一永", "IssuerName": "台泥",
    "BondType": "5", "Currency": "1", "BondCode": "11011", "SeriesNumber": "1",
    "IssueDate": "20241210", "MaturityDate": "20291210", "Conversion/ExchangePriceAtIssuance": "36.5000",
    "Conversion/ExchangePeriodStartDate": "20250311", "Conversion/ExchangePeriodEndDate": "20291210",
}


def report(header, rows, title="日期:115年12月24日"):
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerows([["TITLE", "TPEx"], ["DATADATE", title], ["ALIGN"], ["HEADER", *header]])
    writer.writerows([["BODY", *row] for row in rows])
    return text.getvalue().encode("cp950")


def documents(board=None, sales=None, issues=None, cash="203,950"):
    board = [BASE] if board is None else board
    sales = [SALE] if sales is None else sales
    # Negotiated print counts toward the report totals, never toward parity.
    negotiated = ["", "", "議價", "100", "", "", "", "", "1", "1", "100,000", "100", "", "", ""]
    total = ["合計"] + [""] * 7 + ["2", "2", cash] + [""] * 4
    return dict(board=report(feed.BOARD, board), trades=report(feed.TRADES, [*sales, negotiated, total]),
                issues=json.dumps([ISSUE] if issues is None else issues).encode())


@pytest.fixture(autouse=True)
def clocks(monkeypatch):
    monkeypatch.setattr(feed, "market_today", lambda: date(2026, 12, 27))
    monkeypatch.setattr(engine, "reporting_day", lambda: DAY)


def build(documents, spot="24.25"):
    return feed.build(DAY, closes={TICKER: Decimal(spot)}, **documents)


def test_effective_conversion_reconciles_auction_and_ignores_issuance_price():
    r = build(documents())
    row, = r["bonds"]
    assert r["totals"] == dict(transactions=2, units=2, turnover_twd=203950)
    assert row["conversion_price"] == 34 and row["cb_market_price"] == 103.95
    assert row["effective_date"] == "2026-07-07" and row["quote_date"] == DAY
    assert row["registry_date"] == "2026-12-27" and row["conversion_start"] == "2025-03-11"
    assert row["reported_spot"] == 24.25 and row["put_price"] is None
    assert all(len(digest) == 64 for digest in r["sha256"].values())


@pytest.mark.parametrize("idx,value", [
    (0, "99999"), (1, "另一檔"), (4, "0"), (4, "NaN"), (4, "1,23"),
    (5, "2027/01/05"), (5, "2026/02/30"), (6, "2026/12/21"), (12, "2026/12/24"),
    (15, "104"), (16, "25"), (16, "0"), (17, "2026/12/23"),
])
def test_stale_or_ambiguous_terms_cannot_publish(idx, value):
    row = BASE.copy()
    row[idx] = value
    with pytest.raises(ValueError):
        build(documents(board=[row]))


@pytest.mark.parametrize("idx,value", [
    (0, "99999"), (2, "議價"), (3, ""), (3, "0"), (5, "100"), (7, "108"),
    (8, "0"), (9, "0"), (10, "104,000"), (10, "103950.5"),
])
def test_missing_close_or_inconsistent_report_fails(idx, value):
    row = SALE.copy()
    row[idx] = value
    with pytest.raises(ValueError):
        build(documents(sales=[row]))


@pytest.mark.parametrize("fields", [
    {"IssuerCode": "2330"}, {"SeriesNumber": "12"}, {"BondType": "1"}, {"Currency": "2"},
    {"Date": "20261219"}, {"Date": "20270101"}, {"IssueDate": "20261225"},
    {"MaturityDate": "20291209"}, {"Conversion/ExchangePeriodStartDate": "20250310"},
])
def test_registry_identity_and_terms_are_independently_checked(fields):
    with pytest.raises(ValueError):
        build(documents(issues=[{**ISSUE, **fields}]))


def test_no_exchangeable_even_when_prices_coincide():
    board, sale = BASE.copy(), SALE.copy()
    board[1] = sale[1] = "測試E1"
    with pytest.raises(ValueError):
        build(documents(board=[board], sales=[sale], issues=[dict(ISSUE, ShortName=board[1])]))


def test_no_print_is_not_a_quote():
    no_sale = SALE.copy()
    no_sale[3:12] = [""] * 9
    no_sale[0] = "11012"
    rows = [SALE, ["", "", "議價", *([""] * 12)], no_sale]
    r = build(documents(board=[BASE, ["11012", *BASE[1:]]], sales=rows))
    assert r["rejected"] == {"NO_AUCTION_CLOSE": 1}
    assert r["paired_count"] == 1 and r["board_count"] == 2


def test_report_day_counts_and_duplicates_fail_closed():
    for broken in (documents(cash="203,951"), documents(issues=[ISSUE, ISSUE]),
                   documents(board=[BASE, BASE]), documents(issues=[]),
                   dict(documents(), board=report(feed.BOARD, [BASE], title="日期:115年12月23日")),
                   dict(documents(), board=report(list(reversed(feed.BOARD)), [BASE]))):
        with pytest.raises(ValueError):
            build(broken)

@pytest.mark.parametrize("flag", ["QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO"])
def test_no_downloads_or_db_creation_in_demo(tmp_path, monkeypatch, flag):
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.setenv(flag, "1")
    monkeypatch.setattr(feed, "urlopen", lambda *a, **k: pytest.fail("outbound"))
    with pytest.raises(ValueError, match="offline"):
        feed.sync(DAY, tmp_path)
    assert not list(tmp_path.iterdir())


def test_published_snapshot_is_atomic_and_reread_for_revisions(tmp_path, monkeypatch):
    from core import whales_screener as screens
    from api.services.terminal_cb_service import TerminalCBService
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.setattr(feed, "quote_day", lambda value: value)
    monkeypatch.setattr(screens, "reporting_day", lambda: DAY)
    files = documents()
    by_url = {v: k for k, v in feed.urls(DAY).items()}
    monkeypatch.setattr(feed, "_fetch", lambda url: files[by_url[url]])
    db = tmp_path / "institutional.db"
    user_path = tmp_path / "taiwan_convertible_bonds.json"
    monkeypatch.setattr(engine, "INST_DB_PATH", db)
    monkeypatch.setattr(engine, "CB_FILE", user_path)
    monkeypatch.setattr(screens, "INST_DB_PATH", db)
    with pytest.raises(ValueError, match="quote"):
        feed.sync(DAY, tmp_path)
    assert not db.exists()
    with db_session(db) as con:
        con.execute("CREATE TABLE daily_quotes(code TEXT, date TEXT, close REAL)")
        con.execute("INSERT INTO daily_quotes VALUES(?,?,?)", (TICKER, DAY, 24.25))
    receipt = feed.sync(DAY, tmp_path)
    path = tmp_path / "convertible_quotes" / (DAY + ".json")
    original = path.read_bytes()
    assert json.loads(original) == receipt
    observed = TerminalCBService.compute_cb_greeks(TICKER, "11011")["data"]["observation"]
    assert observed["registry_date"] == "2026-12-27" and observed["effective_date"] == "2026-07-07"
    row, = screens.WhalesScreenerEngine().scan_cb_synergy()
    assert row["cpr_pct"] == round(observed["premium_pct"], 2)
    with pytest.raises(FileNotFoundError):
        engine.read_registry(user_path, "2026-12-23")
    files.update(documents(cash="3"))
    with pytest.raises(ValueError):
        feed.sync(DAY, tmp_path)
    assert path.read_bytes() == original
    with db_session(db) as con:
        con.execute("UPDATE daily_quotes SET close=24.30")
    assert not engine.ConvertibleBondEngine().get_cbs_for_underlying(TICKER)
    assert not screens.WhalesScreenerEngine().scan_cb_synergy()
    assert path.read_bytes() == original
    user_path.write_text("{}")
    assert engine.ConvertibleBondEngine().reason == "INVALID_REPORT"
