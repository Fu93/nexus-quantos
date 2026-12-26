# -*- coding: utf-8 -*-
"""TAIFEX TXO options sync must store real OI, never zero-filled pages."""
import pytest

from core import taifex_options_sync as sync
from core.db_helper import db_session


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
        "0", "0", volume, oi, "21", "-", "2300", "1370",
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
